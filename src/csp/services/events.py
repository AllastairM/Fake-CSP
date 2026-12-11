"""Workflow events: what playbooks and automations react to (PRD 11.1, guide Phase 8).

Producers call `emit`. An event is a document in `workflow_events` with an optional unique `dedupe_key`,
so the same change reported twice (a CRM event and a sync page, say) is one event. The `automation` worker
job calls `consume`, which leases each new event, starts a run for every active automation whose trigger
matches and launches every published playbook whose automatic trigger matches. Both starts are deduplicated
on the event id, so consuming an event twice (after a crash) starts nothing twice.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from pymongo import ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from .. import log
from ..db import new_id, utcnow

logger = log.get_logger("csp_events")

# type: (label, where it comes from, available in this release)
TRIGGERS: dict[str, tuple[str, str, bool]] = {
    "account.created": ("Account synchronized or created", "CRM sync", True),
    "subscription.changed": ("Product or subscription change", "CRM sync", True),
    "usage.declined": ("Product usage decline", "CRM usage summary", True),
    "health.status_changed": ("Health status change", "CSP health score", True),
    "health.alert_raised": ("Health alert raised", "CSP health alerts", True),
    "renewal.approaching": ("Renewal approaching", "CRM renewals, checked hourly", True),
    "support.escalated": ("Support escalation or summary change", "CRM support summary", True),
    "playbook.completed": ("Playbook completed", "CSP playbooks", True),
    "csql.created": ("CSQL created", "CSP expansion", True),
    "csql.updated": ("CSQL updated", "CSP expansion", True),
    "survey.completed": ("Survey completed", "CSP surveys (attributed responses)", True),
    "survey.negative": ("Negative survey response", "CSP surveys (attributed responses)", True),
}
USAGE_DECLINE_PCT = -10  # usage trend at or below this is a decline
LEASE = timedelta(minutes=5)
KEEP = timedelta(days=90)


def emit(db: Database, type_: str, account_id: str | None, data: dict | None = None, dedupe_key: str | None = None,
         at: datetime | None = None) -> str | None:
    """Record an event. Returns its id, or None when `dedupe_key` was already recorded."""
    if type_ not in TRIGGERS:
        raise ValueError(f"unknown workflow event {type_}")
    at = at or utcnow()
    doc = {"_id": new_id("wfe"), "type": type_, "account_id": account_id, **(data or {}), "at": at,
           "processed_at": None, "lease_owner": None, "lease_expires_at": None, "expires_at": at + KEEP}
    if dedupe_key:
        doc["dedupe_key"] = dedupe_key
    try:
        db.workflow_events.insert_one(doc)
    except DuplicateKeyError:
        return None
    return doc["_id"]


# ---- producers ------------------------------------------------------------------------------------

def on_cache_change(db: Database, obj: str, before: dict | None, after: dict, outcome: str) -> None:
    """Called by the CRM cache after a newer record landed. Initial loads (before the object's first
    completed sync) emit nothing, so a new installation does not fire every automation at once."""
    if outcome == "stale" or after.get("deleted"):
        return
    cp = db.sync_checkpoints.find_one({"_id": obj}, {"last_success_at": 1})
    if not (cp and cp.get("last_success_at")):
        return
    rec, old = after.get("record") or {}, (before or {}).get("record") or {}
    rid, version = after["_id"], after.get("version")
    if obj == "account" and before is None:
        emit(db, "account.created", rid, {"display_name": rec.get("display_name")}, f"account.created:{rid}")
    elif obj == "subscription":
        fields = ("status", "quantity", "product_id", "end_date")
        if before is None or any(rec.get(f) != old.get(f) for f in fields):
            emit(db, "subscription.changed", after.get("account_id"),
                 {"subscription_id": rid, "status": rec.get("status"), "product_id": rec.get("product_id"),
                  "previous_status": old.get("status")}, f"subscription.changed:{rid}:{version}")
    elif obj == "usage_summary":
        new_t, old_t = rec.get("trend_pct"), old.get("trend_pct")
        if isinstance(new_t, (int, float)) and new_t <= USAGE_DECLINE_PCT and not (
                isinstance(old_t, (int, float)) and old_t <= USAGE_DECLINE_PCT):
            emit(db, "usage.declined", after.get("account_id"), {"score": new_t, "kind": "usage"},
                 f"usage.declined:{rid}:{version}")
    elif obj == "support_summary":
        new_e, old_e = rec.get("escalations_open") or 0, old.get("escalations_open") or 0
        crit = lambda r: ((r.get("open_by_severity") or {}).get("Critical") or 0) + (  # noqa: E731
            (r.get("open_by_severity") or {}).get("Urgent") or 0)
        if new_e > old_e or crit(rec) > crit(old):
            emit(db, "support.escalated", after.get("account_id"),
                 {"score": new_e, "kind": "escalation" if new_e > old_e else "critical_ticket"},
                 f"support.escalated:{rid}:{version}")


def renewal_scan(db: Database, thresholds: list[int], today: date | None = None) -> int:
    """`renewal.approaching` once per open renewal per threshold (for example 90, 60 and 30 days)."""
    today = today or date.today()
    n = 0
    for r in db.crm_renewals.find({"deleted": {"$ne": True}}):
        rec = r.get("record") or {}
        if rec.get("outcome") not in ("Open", "Delayed") or not rec.get("renewal_date"):
            continue
        try:
            days = (date.fromisoformat(str(rec["renewal_date"])[:10]) - today).days
        except ValueError:
            continue
        crossed = [t for t in sorted(thresholds) if 0 <= days <= t]
        if not crossed:
            continue
        t = crossed[0]
        if emit(db, "renewal.approaching", r.get("account_id"),
                {"renewal_id": r["_id"], "score": days, "kind": f"{t}_days", "status": rec.get("outcome")},
                f"renewal.approaching:{r['_id']}:{rec['renewal_date']}:{t}"):
            n += 1
    return n


# ---- consumer -------------------------------------------------------------------------------------

def consume(db: Database, worker: str, now_fn=utcnow, limit: int = 500) -> dict:
    from . import automations, executions
    out = {"events": 0, "automation_runs": 0, "playbooks_launched": 0}
    for _ in range(limit):
        now = now_fn()
        ev = db.workflow_events.find_one_and_update(
            {"processed_at": None, "$or": [{"lease_owner": None}, {"lease_expires_at": {"$lt": now}}]},
            {"$set": {"lease_owner": worker, "lease_expires_at": now + LEASE}}, sort=[("at", 1)],
            return_document=ReturnDocument.AFTER)
        if ev is None:
            break
        runs = automations.start_for_event(db, ev, now)
        launched = executions.launch_for_event(db, ev, now)
        db.workflow_events.update_one({"_id": ev["_id"], "lease_owner": worker}, {"$set": {
            "processed_at": now_fn(), "lease_owner": None, "lease_expires_at": None,
            "result": {"automation_runs": runs, "playbooks_launched": launched}}})
        out["events"] += 1
        out["automation_runs"] += runs
        out["playbooks_launched"] += launched
    return out


def recent(db: Database, limit: int = 50) -> list[dict]:
    return list(db.workflow_events.find().sort("at", -1).limit(limit))
