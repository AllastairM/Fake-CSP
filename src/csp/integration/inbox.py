"""Processes CRM change events from the durable `event_inbox`.

States: received -> processing -> processed | ignored_stale | ignored_out_of_scope,
or retry_wait -> ... -> dead_letter. A worker claims one event at a time with a
2-minute lease; a crashed worker's events are claimed again when the lease runs out.

Processing re-reads the record through the service API as the integration user
(events carry references only) and stores it in the cache if its version is newer.
CRM outages are retried from 30 seconds, doubling, capped at 1 hour, for 10
attempts; then the event is dead-lettered for an operator to retry. Processed ids
are kept for 7 days so late duplicates are recognised.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta

from pymongo import ReturnDocument
from pymongo.database import Database

from .. import access, log, residency
from ..audit import audit
from ..crm_client import CrmClient, CrmError, CrmUnavailable, integration
from ..db import utcnow
from . import cache

LEASE = timedelta(minutes=2)
MAX_ATTEMPTS = 10
FIRST_BACKOFF_S, MAX_BACKOFF_S = 30, 3600
KEEP_PROCESSED = timedelta(days=7)
DONE = ("processed", "ignored_stale", "ignored_out_of_scope")
REFRESH_ALWAYS = {"account.hierarchy_changed", "access.changed"}  # side effects beyond the record itself
logger = log.get_logger("crm_inbox")


class _NotYet(Exception):
    """The CRM returned an older version than the event announced (read lag): retry later."""


def claim(db: Database, worker: str, now: datetime) -> dict | None:
    return db.event_inbox.find_one_and_update(
        {"status": {"$in": ["received", "retry_wait", "processing"]}, "next_attempt_at": {"$lte": now},
         "$or": [{"lease_expires_at": None}, {"lease_expires_at": {"$lt": now}}]},
        {"$set": {"status": "processing", "lease_owner": worker, "lease_expires_at": now + LEASE},
         "$inc": {"attempts": 1}},
        sort=[("next_attempt_at", 1), ("received_at", 1)], return_document=ReturnDocument.AFTER)


def _finish(db: Database, event: dict, status: str, now: datetime, error: str | None = None) -> None:
    upd = {"status": status, "lease_owner": None, "lease_expires_at": None, "last_error": error, "finished_at": now}
    if status in DONE or status == "dead_letter":
        upd["expires_at"] = now + KEEP_PROCESSED if status in DONE else None
    db.event_inbox.update_one({"_id": event["_id"], "lease_owner": event["lease_owner"]}, {"$set": upd})


def _retry_later(db: Database, event: dict, now: datetime, error: str) -> str:
    if event["attempts"] >= MAX_ATTEMPTS:
        _finish(db, event, "dead_letter", now, error)
        return "dead_letter"
    delay = min(FIRST_BACKOFF_S * 2 ** (event["attempts"] - 1), MAX_BACKOFF_S)
    db.event_inbox.update_one({"_id": event["_id"], "lease_owner": event["lease_owner"]}, {"$set": {
        "status": "retry_wait", "next_attempt_at": now + timedelta(seconds=delay), "lease_owner": None,
        "lease_expires_at": None, "last_error": error}})
    return "retry_wait"


def process(db: Database, crm: CrmClient, event: dict) -> str:
    """Apply one event. Returns the outcome status (raises for retryable problems)."""
    rec = event["record"]
    obj, rid, version = rec["object"], rec["id"], int(rec["version"])
    if obj not in cache.CACHE:
        return "ignored_out_of_scope"
    cached = cache.get(db, obj, rid)
    if cached and cached["version"] >= version and event["type"] not in REFRESH_ALWAYS:
        return "ignored_stale"
    acting = integration()
    # contract 1.4.0: this cell's region; 1.6.0: kept account types only, so a record that has left them is gone here
    page = crm.sync_page(acting, obj, ids=[rid], region=residency.cell(), account_types=cache.KEPT_ACCOUNT_TYPES)
    items = [i for i in page["items"] if i["id"] == rid]
    if not items:  # the CRM no longer has it
        cache.mark_deleted(db, obj, rid, version)
        outcome = "processed"
    else:
        item = items[0]
        if not item.get("deleted") and int(item["version"]) < version:
            raise _NotYet(f"CRM returned version {item['version']}, event announced {version}")
        outcome = "processed" if cache.upsert(db, obj, item, "event") != "stale" else "ignored_stale"
    if event["type"] == "account.hierarchy_changed":
        for edge in crm.list_hierarchy(acting, rid):
            cache.upsert(db, "hierarchy_edge", {"id": edge["id"], "version": edge["version"],
                                                "updated_at": edge["updated_at"], "deleted": False, "record": edge},
                         "event")
        outcome = "processed"
    if event["type"] == "access.changed":
        outcome = "processed"  # the user record was refreshed above
    _expire_grants(db, event["type"], obj, rid)
    from ..services.health import on_crm_change  # guide Phase 5: event-driven recalculation
    on_crm_change(db, obj, rid)
    from ..services.revenue import on_crm_change as on_revenue_change  # guide Phase 7
    on_revenue_change(db, obj, rid)
    return outcome


def _expire_grants(db: Database, kind: str, obj: str, rid: str) -> None:
    """Changes that can alter who sees what end the affected access grants at once (guide Phase 4)."""
    if kind in ("user.updated", "access.changed") and obj == "user":
        access.expire(db, [rid])
    elif kind in ("account.owners_changed", "account.hierarchy_changed", "account.created", "account.archived"):
        access.expire(db, assigned_only=True)


def run(db: Database, crm: CrmClient, worker: str = "worker", now_fn=utcnow, limit: int = 100) -> Counter:
    outcomes: Counter = Counter()
    for _ in range(limit):
        event = claim(db, worker, now_fn())
        if event is None:
            break
        try:
            status = process(db, crm, event)
            _finish(db, event, status, now_fn())
        except (CrmUnavailable, _NotYet) as exc:
            status = _retry_later(db, event, now_fn(), getattr(exc, "message", None) or str(exc))
        except CrmError as exc:  # the CRM refused for good (403, 4xx): retrying will not help
            status = "dead_letter"
            _finish(db, event, status, now_fn(), exc.message)
        except Exception as exc:  # a CSP bug: keep the event and retry with backoff
            logger.exception("crm_event_failed", extra={"event_id": event["_id"]})
            status = _retry_later(db, event, now_fn(), f"{type(exc).__name__}")
        outcomes[status] += 1
    return outcomes


def retry_dead_letter(db: Database, user, event_id: str) -> None:
    """An operator sends a dead-lettered event round again (permission checked by the route)."""
    res = db.event_inbox.update_one({"_id": event_id, "status": "dead_letter"}, {"$set": {
        "status": "received", "attempts": 0, "next_attempt_at": utcnow(), "last_error": None}})
    if not res.matched_count:
        raise LookupError("No dead-lettered event with that id")
    audit(db, user, "integration_retry", "event_inbox", event_id)


def counts(db: Database) -> dict[str, int]:
    return {row["_id"]: row["n"] for row in db.event_inbox.aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
