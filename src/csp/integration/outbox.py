"""Outbox for the CSP -> CRM write-backs (guide Phase 3; CRM API contract section 5; V2 Phase 10).

A CSP action never calls the CRM inline. It records the intended write in
`crm_outbox` (with an audit entry) and returns; the worker delivers it.

* CSM assignment and health summary carry a per-account version from
  `projection_versions`, and an Idempotency-Key derived from it, so a retried
  delivery is a replay and an older write can never overwrite a newer one.
* A CSQL is keyed by its `csql_id`: queuing the same CSQL twice returns the first
  entry, and the CRM creates at most one opportunity for it.
* Survey headers and survey results (contract 1.5.0) carry a per-record version the
  same way; `record_id` is the CRM path id (survey, invitation or response id). They
  are queued by `services.survey_projection` only.

Outcomes: sent; superseded (409 version_conflict: the CRM already holds a newer
version); failed (other 409s, 400/422, 403/404, or 8 attempts used up). CRM outages are
retried from 30 seconds, doubling, capped at 1 hour. Every outcome is audited.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from pymongo import ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from .. import log
from ..audit import audit
from ..crm_client import CrmClient, CrmConflict, CrmError, CrmRejected, CrmUnavailable, integration
from ..db import new_id, utcnow

KINDS = ("csm_assignment", "health_summary", "csql", "survey", "survey_result")
SURVEY_KINDS = ("survey", "survey_result")
MAX_ATTEMPTS = 8
LEASE = timedelta(minutes=2)
FIRST_BACKOFF_S, MAX_BACKOFF_S = 30, 3600
STATUS_COLOUR = {"Healthy": "Green", "Monitor": "Yellow", "At Risk": "Red", "Critical": "Red"}  # P1-AD-16
logger = log.get_logger("crm_outbox")


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _next_version(db: Database, kind: str, account_id: str) -> int:
    doc = db.projection_versions.find_one_and_update({"_id": f"{kind}:{account_id}"}, {"$inc": {"seq": 1}},
                                                      upsert=True, return_document=ReturnDocument.AFTER)
    return int(doc["seq"])


def _queue(db: Database, user, kind: str, account_id: str | None, body: dict, key: str,
           record_id: str | None = None) -> dict:
    now = utcnow()
    doc = {"_id": new_id("obx"), "kind": kind, "account_id": account_id, "record_id": record_id, "body": body,
           "idempotency_key": key,
           "status": "pending", "attempts": 0, "next_attempt_at": now, "lease_owner": None, "lease_expires_at": None,
           "last_error": None, "result": None, "created_at": now, "created_by": getattr(user, "id", None),
           "created_by_crm_user_id": getattr(user, "crm_user_id", None)}
    try:
        db.crm_outbox.insert_one(doc)
    except DuplicateKeyError:
        return db.crm_outbox.find_one({"kind": kind, "idempotency_key": key})
    obj, rid = _audit_target(doc)
    audit(db, user, f"{kind}_writeback_queued", obj, rid, detail={"outbox_id": doc["_id"], "idempotency_key": key})
    return doc


def _audit_target(entry: dict) -> tuple[str, str | None]:
    """Account write-backs are audited on the account; survey projections on the survey (never on a response,
    whose id must not be tied to a time: CSP-D-148)."""
    if entry["kind"] in SURVEY_KINDS:
        return "survey", entry["body"].get("survey_id") or entry.get("record_id")
    return "account", entry["account_id"]


def queue_survey(db: Database, kind: str, record_id: str, account_id: str | None, body: dict, version: int) -> dict:
    """Used by services.survey_projection, which builds the body and takes the version."""
    prefix = "srv" if kind == "survey" else "sres"
    return _queue(db, None, kind, account_id, body, f"{prefix}-{record_id}-v{version}", record_id=record_id)


def queue_csm_assignment(db: Database, user, account_id: str, primary_csm_id: str | None, reason: str,
                         backup_csm_id: str | None = None, cs_team: str | None = None) -> dict:
    """`user.crm_user_id` is recorded as `assigned_by`; the CRM checks the CSMs are active CS staff."""
    if not getattr(user, "crm_user_id", None):
        raise ValueError("Only a user linked to a CRM identity can change a CSM assignment")
    version = _next_version(db, "csm_assignment", account_id)
    body = {"primary_csm_id": primary_csm_id, "backup_csm_id": backup_csm_id, "cs_team": cs_team,
            "effective_at": _iso(utcnow()), "reason": reason, "assigned_by": user.crm_user_id,
            "assignment_version": version}
    return _queue(db, user, "csm_assignment", account_id, body, f"csm-{account_id}-v{version}")


def queue_health_summary(db: Database, user, account_id: str, score: int, status: str, computed_at: datetime,
                         model_id: str, model_version: int, trend: str | None = None, score_change: int | None = None,
                         csp_url: str | None = None) -> dict:
    version = _next_version(db, "health_summary", account_id)
    body = {"score": score, "status": status, "crm_status": STATUS_COLOUR[status], "trend": trend,
            "score_change": score_change, "computed_at": _iso(computed_at), "model_id": model_id,
            "model_version": model_version, "csp_url": csp_url, "summary_version": version}
    return _queue(db, user, "health_summary", account_id, body, f"hs-{account_id}-v{version}")


def queue_csql(db: Database, user, body: dict) -> dict:
    """`body` follows ExpansionOpportunityCreate; its csql_id is the idempotency key."""
    return _queue(db, user, "csql", body["account_id"], dict(body), body["csql_id"])


def claim(db: Database, worker: str, now: datetime) -> dict | None:
    return db.crm_outbox.find_one_and_update(
        {"status": {"$in": ["pending", "retry_wait", "sending"]}, "next_attempt_at": {"$lte": now},
         "$or": [{"lease_expires_at": None}, {"lease_expires_at": {"$lt": now}}]},
        {"$set": {"status": "sending", "lease_owner": worker, "lease_expires_at": now + LEASE},
         "$inc": {"attempts": 1}},
        sort=[("next_attempt_at", 1), ("created_at", 1)], return_document=ReturnDocument.AFTER)


def _send(crm: CrmClient, entry: dict) -> dict:
    acting = integration(on_behalf_of=entry.get("created_by"), crm_user_id=entry.get("created_by_crm_user_id"))
    if entry["kind"] == "csm_assignment":
        return crm.put_csm_assignment(acting, entry["account_id"], entry["body"], entry["idempotency_key"])
    if entry["kind"] == "health_summary":
        return crm.put_health_summary(acting, entry["account_id"], entry["body"], entry["idempotency_key"])
    if entry["kind"] == "survey":
        return crm.put_survey(acting, entry["record_id"], entry["body"], entry["idempotency_key"])
    if entry["kind"] == "survey_result":
        return crm.put_survey_result(acting, entry["record_id"], entry["body"], entry["idempotency_key"])
    return crm.create_expansion(acting, entry["body"])


def _close(db: Database, entry: dict, status: str, now: datetime, error: str | None = None,
           result: dict | None = None, error_kind: str | None = None) -> None:
    """`error_kind`: rejected (the CRM refused the content), conflict, refused (forbidden, not found) or
    unavailable (attempts used up). A CSQL goes back to draft only when rejected."""
    db.crm_outbox.update_one({"_id": entry["_id"], "lease_owner": entry["lease_owner"]}, {"$set": {
        "status": status, "lease_owner": None, "lease_expires_at": None, "last_error": error, "result": result,
        "error_kind": error_kind, "finished_at": now}})
    detail = {"outbox_id": entry["_id"], "attempts": entry["attempts"], "idempotency_key": entry["idempotency_key"]}
    if error:
        detail["error"] = error[:300]
    if result:
        detail.update({k: result[k] for k in ("stored_version", "opportunity_id", "replayed") if k in result})
    obj, rid = _audit_target(entry)
    audit(db, None, f"{entry['kind']}_writeback_{status}", obj, rid, detail=detail)
    if entry["kind"] == "csm_assignment":  # guide Phase 4: the assignment shows whether the CRM has it
        from ..services.assignments import on_projection
        on_projection(db, entry, status)
    elif entry["kind"] == "health_summary":  # guide Phase 5: the health tab shows whether the CRM has it
        from ..services.health import on_projection as on_health_projection
        on_health_projection(db, entry, status)
    elif entry["kind"] == "csql":  # guide Phase 7: the CSQL follows its CRM opportunity
        from ..services.expansion import on_outbox
        on_outbox(db, entry, status)
    elif entry["kind"] in SURVEY_KINDS:  # V2 Phase 10: the survey's CRM sync status
        from ..services.survey_projection import on_outbox as on_survey_outbox
        on_survey_outbox(db, entry, status)


def deliver(db: Database, crm: CrmClient, worker: str = "worker", now_fn=utcnow, limit: int = 50) -> dict[str, int]:
    outcomes: dict[str, int] = {}
    for _ in range(limit):
        entry = claim(db, worker, now_fn())
        if entry is None:
            break
        try:
            result = _send(crm, entry)
            status = "sent"
            _close(db, entry, status, now_fn(), result=result)
        except CrmConflict as exc:
            status = "superseded" if exc.code == "version_conflict" else "failed"
            _close(db, entry, status, now_fn(), error=f"{exc.code}: {exc.message}", error_kind="conflict")
        except CrmUnavailable as exc:
            if entry["attempts"] >= MAX_ATTEMPTS:
                status = "failed"
                _close(db, entry, status, now_fn(), error=f"gave up after {entry['attempts']} attempts: {exc.message}",
                       error_kind="unavailable")
            else:
                status = "retry_wait"
                delay = min(FIRST_BACKOFF_S * 2 ** (entry["attempts"] - 1), MAX_BACKOFF_S)
                db.crm_outbox.update_one({"_id": entry["_id"], "lease_owner": entry["lease_owner"]}, {"$set": {
                    "status": status, "next_attempt_at": now_fn() + timedelta(seconds=delay), "lease_owner": None,
                    "lease_expires_at": None, "last_error": exc.message}})
        except CrmError as exc:  # rejected (400/422), forbidden, not found: retrying will not help
            status = "failed"
            errors = getattr(exc, "errors", None)
            _close(db, entry, status, now_fn(), error=exc.message + (f" ({'; '.join(errors[:3])})" if errors else ""),
                   error_kind="rejected" if isinstance(exc, CrmRejected) else "refused")
        outcomes[status] = outcomes.get(status, 0) + 1
    return outcomes


def retry_failed(db: Database, user, outbox_id: str) -> None:
    """An operator sends a failed write-back again. Same body and key, so the CRM treats it as one write."""
    res = db.crm_outbox.update_one({"_id": outbox_id, "status": "failed"}, {"$set": {
        "status": "pending", "attempts": 0, "next_attempt_at": utcnow(), "last_error": None}})
    if not res.matched_count:
        raise LookupError("No failed write-back with that id")
    audit(db, user, "integration_retry", "crm_outbox", outbox_id)


def counts(db: Database) -> dict[str, int]:
    return {row["_id"]: row["n"] for row in db.crm_outbox.aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
