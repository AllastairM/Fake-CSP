"""Health alerts and health-triggered workflow events (PRD 7.7).

Rules are configuration (`health_alert_rules`), edited by CS leaders, CS managers and CS Ops. Each scoring run
checks every active rule against the change from the previous score to the new one:

* `status_entered`  - the account enters one of the chosen statuses (e.g. At Risk, Critical);
* `threshold_below` - the score falls below a number it was at or above;
* `decline`         - the score fell by at least N points against the best score in the last D days;
* `critical_input`  - a criterion marked critical has missing or stale data.

An alert fires on the transition only: while an alert for the same rule and account is open, it
is not raised again. It resolves itself when the condition clears. Each alert notifies the chosen
people (`notifications`) and emits a `health.alert_raised` workflow event that automations and
playbooks consume (guide Phase 8). Notifications are shown only where the recipient's CRM grant shows the account.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from pymongo.database import Database

from ..access import Grant
from ..audit import audit
from ..db import as_utc, new_id, utcnow
from ..security import FULL_ACCESS_ROLES, CurrentUser, require
from . import Invalid
from .health_engine import STATUSES

KINDS = {"status_entered": "Enters a status", "threshold_below": "Falls below a score",
         "decline": "Declines by a number of points", "critical_input": "Critical input missing or stale"}
RECIPIENTS = {"primary_csm": "Primary CSM", "backup_csm": "Backup CSM", "team_manager": "CS team manager"}
ROLES = ("cs_leader", "cs_manager", "cs_ops", "executive")
SEVERITIES = ("info", "warning", "critical")


def default_rules() -> list[dict]:
    return [
        {"name": "Entered At Risk or Critical", "kind": "status_entered", "params": {"statuses": ["At Risk", "Critical"]},
         "recipients": {"primary_csm": True, "backup_csm": False, "team_manager": True, "roles": [], "user_ids": []},
         "severity": "critical"},
        {"name": "Dropped 10 points in 30 days", "kind": "decline", "params": {"points": 10, "days": 30},
         "recipients": {"primary_csm": True, "backup_csm": False, "team_manager": False, "roles": [], "user_ids": []},
         "severity": "warning"},
        {"name": "Critical input missing or stale", "kind": "critical_input", "params": {},
         "recipients": {"primary_csm": True, "backup_csm": False, "team_manager": False, "roles": [], "user_ids": []},
         "severity": "info"},
    ]


def ensure_defaults(db: Database) -> None:
    if db.health_alert_rules.count_documents({}):
        return
    now = utcnow()
    for r in default_rules():
        db.health_alert_rules.insert_one({"_id": new_id("har"), **r, "active": True, "created_at": now,
                                          "created_by": None, "synthetic": True})


def rules(db: Database, active_only: bool = False) -> list[dict]:
    return list(db.health_alert_rules.find({"active": True} if active_only else {}).sort("name", 1))


# ---- rule administration ------------------------------------------------------------------------

def _parse(form: dict) -> dict:
    name = (form.get("name") or "").strip()
    if not 1 <= len(name) <= 80:
        raise Invalid("Give the rule a name of up to 80 characters.")
    kind = form.get("kind")
    if kind not in KINDS:
        raise Invalid("Choose what the rule watches for.")
    params: dict = {}

    def num(key, label, lo, hi):
        try:
            n = int(str(form.get(key)).strip())
        except (TypeError, ValueError):
            raise Invalid(f"{label} must be a whole number.") from None
        if not lo <= n <= hi:
            raise Invalid(f"{label} must be {lo} to {hi}.")
        return n

    if kind == "status_entered":
        params["statuses"] = [s for s in STATUSES if s in (form.get("statuses") or [])]
        if not params["statuses"]:
            raise Invalid("Choose at least one status.")
    elif kind == "threshold_below":
        params["threshold"] = num("threshold", "Score", 1, 100)
    elif kind == "decline":
        params["points"] = num("points", "Points", 1, 100)
        params["days"] = num("days", "Days", 1, 365)
    severity = form.get("severity") if form.get("severity") in SEVERITIES else "warning"
    recipients = {k: bool(form.get(k)) for k in RECIPIENTS}
    recipients["roles"] = [r for r in ROLES if r in (form.get("roles") or [])]
    recipients["user_ids"] = [u for u in (form.get("user_ids") or []) if u][:20]
    if not any(recipients[k] for k in RECIPIENTS) and not recipients["roles"] and not recipients["user_ids"]:
        raise Invalid("Choose who is told.")
    return {"name": name, "kind": kind, "params": params, "recipients": recipients, "severity": severity}


def save_rule(db: Database, user: CurrentUser, form: dict, rule_id: str | None = None) -> str:
    require(db, user, "health_alert", "write", rule_id)
    doc = _parse(form)
    if rule_id:
        old = db.health_alert_rules.find_one({"_id": rule_id})
        if not old:
            raise LookupError("No such alert rule.")
        db.health_alert_rules.update_one({"_id": rule_id}, {"$set": {**doc, "updated_at": utcnow(),
                                                                     "updated_by": user.id}})
        audit(db, user, "health_alert_rule_changed", "health_alert_rule", rule_id, detail={"kind": doc["kind"]})
        return rule_id
    rid = new_id("har")
    db.health_alert_rules.insert_one({"_id": rid, **doc, "active": True, "created_at": utcnow(), "created_by": user.id})
    audit(db, user, "health_alert_rule_created", "health_alert_rule", rid, detail={"kind": doc["kind"]})
    return rid


def set_active(db: Database, user: CurrentUser, rule_id: str, active: bool) -> None:
    require(db, user, "health_alert", "write", rule_id)
    if not db.health_alert_rules.update_one({"_id": rule_id}, {"$set": {"active": active}}).matched_count:
        raise LookupError("No such alert rule.")
    audit(db, user, "health_alert_rule_active" if active else "health_alert_rule_paused", "health_alert_rule", rule_id)


# ---- evaluation (called by scoring) --------------------------------------------------------------

def _fires(db: Database, rule: dict, account_id: str, prev: dict, cur: dict, now: datetime) -> tuple[bool, str] | None:
    """(firing, detail) or None when the rule does not apply to this result."""
    p, kind = rule.get("params") or {}, rule["kind"]
    status, score = cur.get("effective_status"), cur.get("effective_score")
    if kind == "critical_input":
        missing = cur.get("critical_missing") or []
        return bool(missing), "Missing or stale: " + ", ".join(missing) if missing else ""
    if score is None:
        return None
    if kind == "status_entered":
        return status in p["statuses"], f"Health is {status} ({score})."
    if kind == "threshold_below":
        return score < p["threshold"], f"Score {score} is below {p['threshold']}."
    if kind == "decline":
        best = db.health_scores.find_one({"account_id": account_id, "scored": True,
                                          "calculated_at": {"$gte": now - timedelta(days=p["days"])}},
                                         sort=[("score", -1)])
        top = max(best["score"] if best else score, prev.get("effective_score") or score)
        return top - score >= p["points"], f"Score fell from {top} to {score} within {p['days']} days."
    return None


def evaluate(db: Database, account_doc: dict, prev: dict, cur: dict, result: dict, now: datetime) -> list[str]:
    """Raise or resolve alerts for one scoring run. Returns new alert ids."""
    raised = []
    aid = account_doc["_id"]
    for rule in rules(db, active_only=True):
        outcome = _fires(db, rule, aid, prev, cur, now)
        if outcome is None:
            continue
        firing, detail = outcome
        open_alert = db.health_alerts.find_one({"rule_id": rule["_id"], "account_id": aid, "status": "open"})
        if firing and open_alert is None:
            raised.append(_raise(db, rule, account_doc, cur, detail, now))
        elif not firing and open_alert is not None:
            db.health_alerts.update_one({"_id": open_alert["_id"]}, {"$set": {
                "status": "resolved", "resolved_at": now, "resolved_by": None, "resolution": "condition cleared"}})
    return raised


def _recipients(db: Database, rule: dict, account_id: str) -> list[str]:
    r = rule.get("recipients") or {}
    a = db.csm_assignments.find_one({"_id": account_id}) or {}
    ids = set(r.get("user_ids") or [])
    if r.get("primary_csm") and a.get("primary_csm_id"):
        ids.add(a["primary_csm_id"])
    if r.get("backup_csm") and a.get("backup_csm_id"):
        ids.add(a["backup_csm_id"])
    if r.get("team_manager") and a.get("cs_team_id"):
        mgr = (db.cs_teams.find_one({"_id": a["cs_team_id"]}) or {}).get("manager_id")
        if mgr:
            ids.add(mgr)
    if r.get("roles"):
        ids.update(u["_id"] for u in db.users.find({"role": {"$in": r["roles"]}, "active": True}, {"_id": 1}))
    active = {u["_id"] for u in db.users.find({"_id": {"$in": sorted(ids)}, "active": True}, {"_id": 1})}
    return sorted(active)


def _raise(db: Database, rule: dict, account_doc: dict, cur: dict, detail: str, now: datetime) -> str:
    aid = account_doc["_id"]
    alert_id = new_id("hal")
    recipients = _recipients(db, rule, aid)
    title = f"{rule['name']}: {account_doc['record'].get('display_name') or aid}"
    db.health_alerts.insert_one({
        "_id": alert_id, "rule_id": rule["_id"], "rule_name": rule["name"], "kind": rule["kind"],
        "severity": rule.get("severity", "warning"), "account_id": aid, "title": title, "detail": detail,
        "score": cur.get("effective_score"), "status_at_raise": cur.get("effective_status"),
        "score_id": cur.get("score_id"), "model_id": cur.get("model_id"), "model_version": cur.get("model_version"),
        "recipients": recipients, "status": "open", "raised_at": now,
        "data_region": account_doc["record"].get("data_region")})
    for uid in recipients:
        db.notifications.insert_one({"_id": new_id("ntf"), "user_id": uid, "kind": "health_alert",
                                     "alert_id": alert_id, "account_id": aid, "title": title, "detail": detail,
                                     "severity": rule.get("severity", "warning"), "at": now, "read_at": None})
    from . import events  # playbooks and automations react to alerts (guide Phase 8)
    events.emit(db, "health.alert_raised", aid, {"alert_id": alert_id, "rule_id": rule["_id"], "kind": rule["kind"],
                                                 "status": cur.get("effective_status"),
                                                 "score": cur.get("effective_score")},
                f"health.alert_raised:{alert_id}", at=now)
    audit(db, None, "health_alert_raised", "account", aid,
          detail={"alert_id": alert_id, "rule_id": rule["_id"], "recipients": len(recipients)})
    return alert_id


# ---- people's alerts ----------------------------------------------------------------------------

def visible(db: Database, grant: Grant, user: CurrentUser, mine_only: bool = True, status: str = "open",
            limit: int = 100) -> list[dict]:
    q: dict = {}
    if status:
        q["status"] = status
    if mine_only:
        q["recipients"] = user.id
    flt = grant.account_filter("account")
    if flt is None:
        return []
    q.update(flt)
    return list(db.health_alerts.find(q).sort("raised_at", -1).limit(limit))


def unread_count(db: Database, grant: Grant, user: CurrentUser) -> int:
    flt = grant.account_filter("account")
    if flt is None:
        return 0
    return db.notifications.count_documents({"user_id": user.id, "read_at": None, **flt})


def acknowledge(db: Database, grant: Grant, user: CurrentUser, alert_id: str, close: bool = False) -> None:
    alert = db.health_alerts.find_one({"_id": alert_id})
    if not alert or not grant.sees(alert["account_id"]):
        raise LookupError("No such alert.")
    if user.id not in alert["recipients"] and user.role not in FULL_ACCESS_ROLES:
        raise Invalid("Only the people the alert went to can act on it.")
    now = utcnow()
    upd = {"acknowledged_at": alert.get("acknowledged_at") or now, "acknowledged_by": alert.get("acknowledged_by")
           or user.id}
    if close:
        upd.update(status="dismissed", resolved_at=now, resolved_by=user.id, resolution="dismissed")
    db.health_alerts.update_one({"_id": alert_id}, {"$set": upd})
    db.notifications.update_many({"alert_id": alert_id, "user_id": user.id, "read_at": None}, {"$set": {"read_at": now}})
    audit(db, user, "health_alert_dismissed" if close else "health_alert_acknowledged", "account", alert["account_id"],
          detail={"alert_id": alert_id})


def for_account(db: Database, account_id: str, limit: int = 20) -> list[dict]:
    return list(db.health_alerts.find({"account_id": account_id}).sort("raised_at", -1).limit(limit))


def is_stale(alert: dict, now: datetime | None = None) -> bool:
    return (now or utcnow()) - as_utc(alert["raised_at"]) > timedelta(days=30)
