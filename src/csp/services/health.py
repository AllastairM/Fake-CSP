"""Health scoring service (PRD 7.5-7.7): scores, history, recalculation, overrides, CRM summary.

All calculation runs here, in the backend (PRD 7.5), as the system: inputs come from the
integration-scope cache, so a score never depends on who is looking. What a person sees of the
explanation is cut down to their CRM access grant (`explain`).

* `score_account` scores one account with the model assigned to it, appends to `health_scores`
  when something changed (or once a day, for trends), updates `health_current`, raises alerts
  and, once the CRM has handed health to the CSP, queues the read-only summary for the CRM.
* Recalculation is scheduled (`run_daily`), event-driven (`enqueue` from CRM change events and
  CSP activity, worked off by `process_queue`) or manual. The queue is a collection, so it
  survives restarts (guide rule 13).
* Published model versions and stored scores are never rewritten (PRD 7.1, 7.6). Each stored score names the exact
  version (`model_id`, `model_version` and, from V2 Phase 7, `model_version_id`) and the inputs it read, so `replay`
  recomputes it from the record alone.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from pymongo.database import Database

from .. import residency
from ..access import Grant
from ..audit import audit
from ..crm_client import CrmClient, integration
from ..db import as_utc, new_id, utcnow
from ..integration import cache
from ..integration.cache import CACHE, KEPT_ACCOUNT_TYPES
from ..security import CurrentUser, Forbidden
from . import Invalid
from .assignments import may_write, ownership
from .health_engine import STATUSES, Input, changes, evaluate, factors
from .health_models import active_models, model_for
from .health_models import version as model_version
from .health_signals import SIGNALS, collect, display, unavailable

HISTORY_EVERY = timedelta(hours=24)       # store a point at least daily, for trends
RESCORE_AFTER = timedelta(hours=24)       # scheduled recalculation
HEARTBEAT = timedelta(hours=24)           # resend the CRM summary at least daily (ownership plan 3.2)
TREND_WINDOW = timedelta(days=7)
TREND_DEADBAND = 3
OVERRIDE_MAX_DAYS = 90
# CRM objects whose change can move a score (event-driven recalculation)
TRIGGER_OBJECTS = {"account", "usage_summary", "support_summary", "renewal", "subscription", "contract"}
ELIGIBLE = {"deleted": False, "record.account_type": "Customer", "record.status": "active",
            "record.org_role": {"$ne": "Site"}}


# ---- queue --------------------------------------------------------------------------------------

def eligible(doc: dict | None) -> bool:
    r = (doc or {}).get("record") or {}
    return bool(doc) and not doc.get("deleted") and r.get("account_type") == "Customer" \
        and r.get("status") == "active" and r.get("org_role") != "Site"


QUEUE_LEASE = timedelta(minutes=5)


def enqueue(db: Database, account_id: str, reason: str, now: datetime | None = None) -> None:
    now = now or utcnow()
    db.health_queue.update_one({"_id": account_id}, {"$setOnInsert": {"queued_at": now, "lease_until": None},
                                                     "$addToSet": {"reasons": reason[:80]}, "$inc": {"gen": 1}},
                               upsert=True)


def enqueue_all(db: Database, reason: str, now: datetime | None = None) -> int:
    now = now or utcnow()
    ids = [d["_id"] for d in db[CACHE["account"]].find(ELIGIBLE, {"_id": 1})]
    for aid in ids:
        enqueue(db, aid, reason, now)
    return len(ids)


def on_crm_change(db: Database, obj: str, record_id: str) -> None:
    """Called by the inbox after a CRM change event is applied."""
    if obj not in TRIGGER_OBJECTS:
        return
    doc = cache.get(db, obj, record_id)
    account_id = record_id if obj == "account" else (doc or {}).get("account_id")
    if account_id:
        enqueue(db, account_id, f"crm {obj} changed")


def process_queue(db: Database, crm: CrmClient, now_fn=utcnow, limit: int = 200) -> dict:
    """Work off queued recalculations. Each item is leased first and deleted only after it is
    scored, so a crash leaves it to be picked up again when the lease runs out (guide rule 13)."""
    done = {"scored": 0, "skipped": 0}
    for _ in range(limit):
        now = now_fn()
        item = db.health_queue.find_one_and_update(
            {"$or": [{"lease_until": None}, {"lease_until": {"$lt": now}}]},
            {"$set": {"lease_until": now + QUEUE_LEASE}}, sort=[("queued_at", 1)])
        if item is None:
            break
        res = score_account(db, crm, item["_id"], "event", now=now, reasons=item.get("reasons"))
        # a reason added while it was being scored keeps the item queued for one more pass
        db.health_queue.delete_one({"_id": item["_id"], "gen": item.get("gen")})
        db.health_queue.update_one({"_id": item["_id"]}, {"$set": {"lease_until": None}})
        done["scored" if res else "skipped"] += 1
    return done


def run_daily(db: Database, crm: CrmClient, now_fn=utcnow, limit: int = 500) -> dict:
    """Scheduled recalculation: accounts never scored or last scored over a day ago; CRM heartbeat."""
    now = now_fn()
    fresh = {d["_id"] for d in db.health_current.find({"calculated_at": {"$gte": now - RESCORE_AFTER}}, {"_id": 1})}
    out = {"scored": 0, "skipped": 0, "heartbeats": 0}
    for d in db[CACHE["account"]].find(ELIGIBLE, {"_id": 1}).sort("_id", 1):
        if d["_id"] in fresh:
            continue
        if out["scored"] + out["skipped"] >= limit:
            break
        out["scored" if score_account(db, crm, d["_id"], "scheduled", now=now) else "skipped"] += 1
    if ownership(db, crm, now, "health") == "csp":
        for cur in db.health_current.find({"scored": True, "$or": [
                {"projection.projected_at": {"$lt": now - HEARTBEAT}}, {"projection": None},
                {"projection.projected_at": {"$exists": False}}]}).limit(limit):
            if _project(db, cur, now, force=True):
                out["heartbeats"] += 1
    return out


# ---- scoring ------------------------------------------------------------------------------------

def _products(db: Database, account_id: str) -> set[str]:
    return {d["record"].get("product_id") for d in db[CACHE["subscription"]].find(
        {"account_id": account_id, "deleted": False, "record.status": "Active"}, {"record.product_id": 1})} - {None}


def _last_inputs(score_doc: dict | None) -> dict[str, Input]:
    out = {}
    for c in (score_doc or {}).get("category_scores") or []:
        for k in c.get("criteria") or []:
            if k.get("value") is not None and not k.get("note"):
                out[k["signal"]] = Input(k["value"], as_utc(k.get("as_of")), k.get("source") or "", k.get("ref"))
    return out


def _trend(db: Database, account_id: str, score: int | None, now: datetime) -> str | None:
    if score is None:
        return None
    old = db.health_scores.find_one({"account_id": account_id, "scored": True,
                                     "calculated_at": {"$lte": now - TREND_WINDOW}}, sort=[("calculated_at", -1)])
    if old is None:
        old = db.health_scores.find_one({"account_id": account_id, "scored": True}, sort=[("calculated_at", 1)])
    if old is None or old["score"] is None:
        return None
    diff = score - old["score"]
    return "up" if diff >= TREND_DEADBAND else "down" if diff <= -TREND_DEADBAND else "flat"


def _effective(cur: dict, now: datetime) -> tuple[int | None, str | None, dict | None]:
    ov = cur.get("override")
    if ov and as_utc(ov["expires_at"]) > now:
        return (ov["score"] if ov.get("score") is not None else cur.get("score")), ov["status"], ov
    return cur.get("score"), cur.get("status"), None


def score_account(db: Database, crm: CrmClient | None, account_id: str, trigger: str, by: str | None = None,
                  now: datetime | None = None, reasons: list[str] | None = None) -> dict | None:
    """Score one account. Returns the `health_current` document, or None if it is not scored."""
    now = now or utcnow()
    acc = cache.get(db, "account", account_id)
    if not eligible(acc):
        return None
    model = model_for(db, acc["record"], _products(db, account_id))
    if model is None:
        return None
    ver = model_version(db, model["_id"], model["current_version"])
    prev_doc = db.health_scores.find_one({"account_id": account_id}, sort=[("calculated_at", -1)])
    prev_cur = db.health_current.find_one({"_id": account_id}) or {}
    inputs = collect(db, acc, now)
    gone = unavailable(db)
    result = evaluate(ver["spec"], inputs, now, SIGNALS, _last_inputs(prev_doc), gone)
    prev_score = prev_cur.get("score")
    change = result["score"] - prev_score if result["score"] is not None and prev_score is not None else None
    cats = [{**c, "criteria": [{**k, "as_of": k["as_of"]} for k in c["criteria"]]} for c in result["categories"]]
    as_ofs = [k["as_of"] for c in cats for k in c["criteria"] if k["as_of"] is not None and k["score"] is not None]
    record = {"account_id": account_id, "model_id": model["_id"], "model_name": model["name"],
              "model_version": ver["version"], "model_version_id": ver["_id"], "scored": result["scored"], "score": result["score"],
              "status": result["status"], "coverage_pct": result["coverage_pct"], "category_scores": cats,
              "missing": result["missing"], "factors": factors(result),
              "changes": changes((prev_doc or {}).get("category_scores"), cats),
              "previous_score": prev_score, "score_change": change, "calculated_at": now, "trigger": trigger,
              "triggered_by": by, "reasons": (reasons or [])[:10], "inputs_as_of": min(as_ofs) if as_ofs else None,
              "data_region": acc["record"].get("data_region")}
    changed = (prev_doc is None or prev_doc.get("score") != record["score"] or prev_doc.get("status") != record["status"]
               or prev_doc.get("model_id") != record["model_id"] or prev_doc.get("model_version") != ver["version"]
               or [c["score"] for c in prev_doc.get("category_scores") or []] != [c["score"] for c in cats]
               or now - as_utc(prev_doc["calculated_at"]) >= HISTORY_EVERY or trigger in ("manual", "override"))
    score_id = (prev_doc or {}).get("_id")
    if changed:
        score_id = new_id("hsc")
        db.health_scores.insert_one({"_id": score_id, **record})
    critical_missing = sorted(f"{m['category']}.{m['criterion']}" for m in result["missing"]
                              if m["critical"] and not m.get("covered_by") and m["problem"] != "unavailable")
    cur = {"_id": account_id, "score_id": score_id, "account_id": account_id, "scored": result["scored"], "score": result["score"],
           "status": result["status"], "trend": _trend(db, account_id, result["score"], now), "score_change": change,
           "model_id": model["_id"], "model_name": model["name"], "model_version": ver["version"],
           "model_version_id": ver["_id"], "coverage_pct": result["coverage_pct"], "calculated_at": now, "trigger": trigger, "critical_missing": critical_missing,
           "override": prev_cur.get("override"), "projection": prev_cur.get("projection"),
           "data_region": record["data_region"]}
    eff_score, eff_status, ov = _effective(cur, now)
    if prev_cur.get("override") and ov is None:
        cur["override"] = None  # expired
        audit(db, None, "health_override_expired", "account", account_id)
    cur.update(effective_score=eff_score, effective_status=eff_status)
    db.health_current.replace_one({"_id": account_id}, cur, upsert=True)
    from .health_alerts import evaluate as evaluate_alerts
    evaluate_alerts(db, acc, prev_cur, cur, result, now)
    if (prev_cur.get("effective_status"), prev_cur.get("effective_score")) != (eff_status, eff_score):
        from .intelligence import enqueue as refresh_intelligence
        refresh_intelligence(db, account_id, "health changed")
    if prev_cur.get("effective_status") and eff_status and prev_cur.get("effective_status") != eff_status:
        from . import events  # guide Phase 8: playbooks and automations react to status changes
        events.emit(db, "health.status_changed", account_id,
                    {"status": eff_status, "previous_status": prev_cur.get("effective_status"), "score": eff_score},
                    f"health.status_changed:{account_id}:{score_id}:{eff_status}", at=now)
    if crm is not None and result["scored"] and ownership(db, crm, now, "health") == "csp":
        _project(db, cur, now)
    return cur


# ---- CRM summary projection ---------------------------------------------------------------------

def _project(db: Database, cur: dict, now: datetime, force: bool = False) -> bool:
    """Queue the read-only summary when what the CRM shows would change, or as the daily heartbeat."""
    from ..integration.outbox import queue_health_summary
    score, status, _ = _effective(cur, now)
    if score is None or status is None:
        return False
    last = cur.get("projection") or {}
    same = (last.get("score"), last.get("status"), last.get("trend")) == (score, status, cur.get("trend"))
    if same and not force:
        return False
    entry = queue_health_summary(db, None, cur["_id"], score, status, now, cur["model_id"], cur["model_version"],
                                 trend=cur.get("trend"), score_change=cur.get("score_change"),
                                 csp_url=_csp_url(cur["_id"]))
    db.health_current.update_one({"_id": cur["_id"]}, {"$set": {"projection": {
        "score": score, "status": status, "trend": cur.get("trend"), "projected_at": now, "status_sent": "pending",
        "version": entry["body"]["summary_version"], "outbox_id": entry["_id"]}}})
    return True


def _csp_url(account_id: str) -> str | None:
    """Link the CRM shows back to the health tab; None (allowed by the contract) when not configured."""
    import os
    base = (os.environ.get("CSP_PUBLIC_URL") or "").rstrip("/")
    return f"{base}/accounts/{account_id}?tab=health" if base.startswith(("http://", "https://")) else None


def on_projection(db: Database, entry: dict, status: str) -> None:
    """The outbox closed a health summary: record what the CRM has."""
    version = entry["body"].get("summary_version")
    db.health_current.update_one({"_id": entry["account_id"], "projection.version": version},
                                 {"$set": {"projection.status_sent": status, "projection.closed_at": utcnow()}})


# ---- manual actions -----------------------------------------------------------------------------

def _check(db: Database, user: CurrentUser, grant: Grant, obj: str, account: dict) -> None:
    if not grant.sees(account["id"]):
        raise Forbidden("The CRM does not let you see this account.")
    if not may_write(db, user, obj, account):
        audit(db, user, "permission_denied", obj, account["id"], detail={"action": "write"})
        raise Forbidden("You cannot do this on this account.")


def recalculate(db: Database, crm: CrmClient, user: CurrentUser, grant: Grant, account: dict) -> dict:
    _check(db, user, grant, "health_recalculate", account)
    cur = score_account(db, crm, account["id"], "manual", by=user.id)
    if cur is None:
        raise Invalid("This account is not scored: only active customer accounts (not sites) with a model are.")
    audit(db, user, "health_recalculated", "account", account["id"],
          detail={"score": cur["score"], "status": cur["status"], "model_version": cur["model_version"]})
    return cur


def recalculate_all(db: Database, user: CurrentUser) -> int:
    from ..security import write_scope
    if write_scope(user, "health_recalculate") != "all":
        audit(db, user, "permission_denied", "health_recalculate", None, detail={"action": "all"})
        raise Forbidden("Only CS leaders, CS managers and CS Ops can recalculate every account.")
    n = enqueue_all(db, f"recalculate all by {user.id}")
    audit(db, user, "health_recalculate_all", "health", None, detail={"queued": n})
    return n


def set_override(db: Database, crm: CrmClient, user: CurrentUser, grant: Grant, account: dict, status: str,
                 score, reason: str, days) -> dict:
    """An authorised manual override (ROLE_MAPPING: leaders, and managers for their team), with a
    reason and an expiry. The computed score stays visible and keeps being calculated."""
    _check(db, user, grant, "health_override", account)
    cur = db.health_current.find_one({"_id": account["id"]})
    if not cur or not cur.get("scored"):
        raise Invalid("Only a scored account can be overridden.")
    if status not in STATUSES:
        raise Invalid("Choose a health status.")
    reason = (reason or "").strip()
    if not 5 <= len(reason) <= 500:
        raise Invalid("Give a reason of 5 to 500 characters.")
    try:
        days = int(days)
        score = None if score in (None, "") else int(score)
    except (TypeError, ValueError):
        raise Invalid("Score and days must be whole numbers.") from None
    if not 1 <= days <= OVERRIDE_MAX_DAYS:
        raise Invalid(f"An override lasts 1 to {OVERRIDE_MAX_DAYS} days.")
    if score is not None and not 0 <= score <= 100:
        raise Invalid("The score must be 0 to 100.")
    now = utcnow()
    ov = {"status": status, "score": score, "reason": reason, "by": user.id, "at": now,
          "expires_at": now + timedelta(days=days)}
    db.health_current.update_one({"_id": account["id"]}, {"$set": {"override": ov}})
    audit(db, user, "health_override", "account", account["id"],
          changes={"health.status": {"from": cur.get("effective_status"), "to": status}},
          detail={"days": days, "score": score})  # the reason is shown on the account, not copied to the audit
    return score_account(db, crm, account["id"], "override", by=user.id)


def clear_override(db: Database, crm: CrmClient, user: CurrentUser, grant: Grant, account: dict) -> None:
    _check(db, user, grant, "health_override", account)
    db.health_current.update_one({"_id": account["id"]}, {"$set": {"override": None}})
    audit(db, user, "health_override_cleared", "account", account["id"])
    score_account(db, crm, account["id"], "override", by=user.id)


# ---- legacy CRM history (migration, ownership plan 4.1) -----------------------------------------

def import_legacy(db: Database, crm: CrmClient, user: CurrentUser | None) -> dict:
    """Copy the CRM's health history into `health_legacy_history` (read-only, `source: crm`)."""
    from ..security import write_scope
    if user is not None and write_scope(user, "health_model") != "all":
        audit(db, user, "permission_denied", "health_model", None, detail={"action": "import_legacy"})
        raise Forbidden("Only CS leaders, CS managers and CS Ops can import the CRM's health history.")
    acting, cursor, n = integration(getattr(user, "id", None)), None, 0
    while True:
        page = crm.sync_page(acting, "health_history", cursor=cursor, limit=200, region=residency.cell(),
                             account_types=KEPT_ACCOUNT_TYPES)
        for i in page["items"]:
            if i.get("deleted"):
                continue
            db.health_legacy_history.update_one({"_id": i["id"]}, {"$set": {
                "account_id": i["record"]["account_id"], "at": as_utc(_parse(i["record"].get("at"))),
                "score": i["record"].get("score"), "status": i["record"].get("status"), "source": "crm",
                "imported_at": utcnow()}}, upsert=True)
            n += 1
        cursor = page.get("next_cursor")
        if not cursor:
            break
    db.meta.replace_one({"_id": "health_legacy_import"}, {"_id": "health_legacy_import", "at": utcnow(), "rows": n,
                                                          "by": getattr(user, "id", None)}, upsert=True)
    audit(db, user, "health_legacy_imported", "health", None, detail={"rows": n})
    return {"rows": n}


def _parse(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


# ---- reading ------------------------------------------------------------------------------------

def current(db: Database, account_id: str, now: datetime | None = None) -> dict | None:
    cur = db.health_current.find_one({"_id": account_id})
    if cur:
        cur["effective_score"], cur["effective_status"], cur["active_override"] = _effective(cur, now or utcnow())
    return cur


def current_for(db: Database, account_ids: list[str]) -> dict[str, dict]:
    now = utcnow()
    out = {}
    for cur in db.health_current.find({"_id": {"$in": account_ids}}):
        cur["effective_score"], cur["effective_status"], cur["active_override"] = _effective(cur, now)
        out[cur["_id"]] = cur
    return out


def badge(cur: dict | None) -> dict | None:
    """The shape the `health` template macro shows."""
    if not cur or not cur.get("scored"):
        return None
    return {"score": cur.get("effective_score", cur.get("score")), "status": cur.get("effective_status",
                                                                                    cur.get("status")),
            "trend": cur.get("trend"), "source": "csp", "overridden": bool(cur.get("active_override"))}


def history(db: Database, account_id: str, limit: int = 90) -> list[dict]:
    return list(db.health_scores.find({"account_id": account_id}, {"category_scores.criteria": 0})
                .sort("calculated_at", -1).limit(limit))


def latest(db: Database, account_id: str) -> dict | None:
    return db.health_scores.find_one({"account_id": account_id}, sort=[("calculated_at", -1)])


def replay(db: Database, score_doc: dict) -> dict:
    """Recompute a stored score from the record alone: the version it names and the inputs it kept (V2 Phase 7
    gate). Same version, same inputs, same moment: the same score, status and category scores."""
    ver = model_version(db, score_doc["model_id"], score_doc["model_version"])
    if ver is None:
        raise LookupError("The model version this score names is missing.")
    inputs, last, gone = {}, {}, set()
    for c in score_doc.get("category_scores") or []:
        for k in c.get("criteria") or []:
            if k.get("problem") == "unavailable":
                gone.add(k["signal"])
                continue
            if k.get("value") is None:
                continue
            inp = Input(k["value"], as_utc(k.get("as_of")), k.get("source") or "", k.get("ref"))
            if k.get("note") == "last known value":
                last[k["signal"]] = inp
            else:
                inputs[k["signal"]] = inp
    return evaluate(ver["spec"], inputs, as_utc(score_doc["calculated_at"]), SIGNALS, last, frozenset(gone))


def legacy(db: Database, account_id: str, limit: int = 90) -> list[dict]:
    return list(db.health_legacy_history.find({"account_id": account_id}).sort("at", -1).limit(limit))


def explain(score_doc: dict | None, grant: Grant) -> dict | None:
    """The stored explanation with values the person may not see hidden (COMMERCIAL class and
    CRM object scopes). Category scores stay: they are CSP results, not CRM values."""
    if not score_doc:
        return None
    aid = score_doc["account_id"]
    cats = []
    for c in score_doc.get("category_scores") or []:
        rows = []
        for k in c.get("criteria") or []:
            sig = SIGNALS.get(k["signal"])
            hidden = bool(sig and ((sig.field_class == "COMMERCIAL" and not grant.commercial)
                                   or (sig.object and not grant.sees(aid, sig.object))))
            rows.append({**k, "hidden": hidden, "label": sig.label if sig else k["signal"],
                         "value_text": "Hidden by CRM" if hidden else display(k["signal"], k.get("value")),
                         "rule": None if hidden else k.get("rule"), "score": None if hidden else k.get("score")})
        cats.append({**c, "criteria": rows})
    hidden_signals = {k["signal"] for c in cats for k in c["criteria"] if k["hidden"]}
    return {**score_doc, "category_scores": cats,
            "factors": [f for f in score_doc.get("factors") or [] if f["signal"] not in hidden_signals]}


def portfolio(db: Database, grant: Grant, status: str = "", model_id: str = "", sort: str = "score") -> dict:
    """Scored accounts the person can see, with the status distribution (PRD 13, customer health)."""
    flt = grant.account_filter("account", "_id")
    if flt is None:
        return {"rows": [], "counts": {}, "total": 0, "unscored": 0}
    accounts = {d["_id"]: d["record"] for d in db[CACHE["account"]].find({**ELIGIBLE, **flt},
                                                                         {"record.display_name": 1})}
    cur = current_for(db, list(accounts))
    counts = {s: 0 for s in STATUSES}
    rows = []
    for aid, c in cur.items():
        if not c.get("scored"):
            continue
        counts[c["effective_status"]] = counts.get(c["effective_status"], 0) + 1
        if status and c["effective_status"] != status:
            continue
        if model_id and c["model_id"] != model_id:
            continue
        rows.append({**c, "name": accounts[aid].get("display_name")})
    keyf = {"score": lambda r: (r["effective_score"], r["name"] or ""),
            "change": lambda r: (r.get("score_change") or 0, r["name"] or ""),
            "name": lambda r: (r["name"] or "")}.get(sort, lambda r: (r["effective_score"], r["name"] or ""))
    rows.sort(key=keyf)
    unscored = sum(1 for aid in accounts if not (cur.get(aid) or {}).get("scored"))
    return {"rows": rows, "counts": counts, "total": len(accounts), "unscored": unscored}


def model_counts(db: Database) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in db.health_current.find({"scored": True}, {"model_id": 1}):
        out[c["model_id"]] = out.get(c["model_id"], 0) + 1
    return out


def preview(db: Database, grant: Grant, spec: dict, account_ids: list[str], now: datetime | None = None) -> list[dict]:
    """Score sample accounts with a draft, storing nothing (PRD 7.1 'preview models')."""
    from .health_engine import validate
    now = now or utcnow()
    if validate(spec, SIGNALS):
        return []
    rows = []
    cur = current_for(db, account_ids)
    gone = unavailable(db)
    for aid in account_ids:
        acc = cache.get(db, "account", aid)
        if not eligible(acc) or not grant.sees(aid):
            continue
        prev_doc = latest(db, aid)
        result = evaluate(spec, collect(db, acc, now), now, SIGNALS, _last_inputs(prev_doc), gone)
        c = cur.get(aid) or {}
        crm_h = acc["record"].get("health") or {}
        rows.append({"id": aid, "name": acc["record"].get("display_name"), "score": result["score"],
                     "status": result["status"], "coverage_pct": result["coverage_pct"],
                     "categories": {x["key"]: x["score"] for x in result["categories"]},
                     "current_score": c.get("score"), "current_status": c.get("status"),
                     "current_model": c.get("model_name"), "crm_score": crm_h.get("score"),
                     "crm_status": crm_h.get("crm_status")})
    return rows


def sample_accounts(db: Database, grant: Grant, limit: int = 12) -> list[str]:
    flt = grant.account_filter("account", "_id")
    if flt is None:
        return []
    return [d["_id"] for d in db[CACHE["account"]].find({**ELIGIBLE, **flt}, {"_id": 1}).sort("_id", 1).limit(limit)]


def shadow_compare(db: Database, grant: Grant) -> list[dict]:
    """Before cutover: the CSP's score beside the CRM's own (ownership plan 4.1, shadow step)."""
    flt = grant.account_filter("account", "_id")
    if flt is None:
        return []
    out = []
    accounts = {d["_id"]: d["record"] for d in db[CACHE["account"]].find({**ELIGIBLE, **flt})}
    for aid, c in current_for(db, list(accounts)).items():
        crm_h = accounts[aid].get("health") or {}
        if not c.get("scored") or crm_h.get("source") == "csp" or crm_h.get("score") is None:
            continue
        out.append({"id": aid, "name": accounts[aid].get("display_name"), "csp_score": c["score"],
                    "csp_status": c["status"], "crm_score": crm_h["score"], "crm_colour": crm_h.get("crm_status"),
                    "difference": c["score"] - crm_h["score"]})
    out.sort(key=lambda r: -abs(r["difference"]))
    return out


def active_model_list(db: Database) -> list[dict]:
    return active_models(db)


def chart(history_rows: list[dict], thresholds: dict | None, width: int = 640, height: int = 180) -> dict | None:
    """Geometry for the score history line (server-rendered SVG, no chart library)."""
    pts = [h for h in history_rows if h.get("scored") and h.get("score") is not None]
    if len(pts) < 2:
        return None
    left, right, top, bottom = 34, 10, 10, 24
    t0, t1 = as_utc(pts[0]["calculated_at"]), as_utc(pts[-1]["calculated_at"])
    span = max((t1 - t0).total_seconds(), 1)

    def x(t):
        return round(left + (as_utc(t) - t0).total_seconds() / span * (width - left - right), 1)

    def y(v):
        return round(top + (100 - v) / 100 * (height - top - bottom), 1)

    points = [{"x": x(p["calculated_at"]), "y": y(p["score"]), "score": p["score"], "status": p["status"],
               "at": p["calculated_at"], "version": p.get("model_version")} for p in pts]
    lines = [{"y": y(v), "label": f"{name} {v}"} for name, v in (thresholds or {}).items()]
    return {"width": width, "height": height, "points": points, "lines": lines, "left": left,
            "right": width - right, "base": y(0), "top": y(100),
            "path": " ".join(f"{'M' if i == 0 else 'L'}{p['x']},{p['y']}" for i, p in enumerate(points)),
            "first": pts[0]["calculated_at"], "last": pts[-1]["calculated_at"]}
