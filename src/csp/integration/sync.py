"""Checkpointed batch sync and reconciliation (guide Phase 3).

Sync (per object):

* `sync_checkpoints` holds, per object, a lease, the watermark of the last complete
  pass and, while a pass is under way, its cursor. The cursor is saved after every
  page, so a pass that fails or is killed resumes from the last saved page.
* A new pass reads from the last watermark minus 60 seconds (overlap; the cache's
  version check makes re-reads harmless). The first pass reads everything.
* An expired cursor (410) restarts the pass from the watermark.
* `sync_runs` records each pass; `sync_errors` records records that could not be stored.

Reconciliation (per object) compares the CRM's full id/version list with the cache,
fetches what is missing or older, tombstones what the CRM no longer has, and raises
an alert in `integration_alerts` if more than 1% of records drifted.

Account types (contract 1.6.0, CSP-D-180): every call asks for customers and former customers
only (`cache.KEPT_ACCOUNT_TYPES`), with their sites, so prospects never reach the CSP; an
account whose type changes out of the list leaves the CRM's filtered id list and reconciliation
tombstones it. A CRM cursor is bound to its filter too, so a cursor from before the filter is
refused once and the pass restarts from the watermark.

Regional cells (contract 1.4.0, CSP-D-125): in a cell (`residency.cell()`) every call asks
the CRM for the cell's region only. The cache still discards another region's records
(`residency.decide`) as a safety net. A CRM cursor is bound to its region, so a checkpoint
records the region it was made for (`region`, None for every region): a cursor made for
another region is dropped, and so is a watermark made for another single region (one made
for every region covers this region too and is kept). Account pages also carry accounts
that have left the region, with their new `data_region`, so the cache drops its copy;
their other records are no longer in the region's id list, so reconciliation tombstones
them. A record the region's id list holds but the cache keeps as a tombstone (an account
that moved back) is fetched again.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pymongo import ReturnDocument
from pymongo.database import Database

from .. import log, residency
from ..crm_client import CrmClient, CrmCursorExpired, CrmError, CrmRejected, integration
from ..db import new_id, utcnow
from . import cache

OBJECTS = ("user", "account", "hierarchy_edge", "contact", "product", "contract", "subscription", "renewal",
           "arr_movement", "opportunity", "usage_summary", "support_summary", "onboarding_project")
OVERLAP = timedelta(seconds=60)
LEASE = timedelta(minutes=10)
PAGE_SIZE = 200
DRIFT_ALERT_PCT = 1.0
ERROR_TTL = timedelta(days=30)
logger = log.get_logger("crm_sync")


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


class LeaseHeld(Exception):
    """Another worker is syncing this object."""


def _acquire(db: Database, obj: str, worker: str, now: datetime) -> dict:
    db.sync_checkpoints.update_one({"_id": obj}, {"$setOnInsert": {
        "watermark": None, "cursor": None, "pass_since": None, "lease_owner": None, "lease_expires_at": None,
        "last_success_at": None, "last_error": None, "region": residency.cell()}}, upsert=True)
    cp = db.sync_checkpoints.find_one_and_update(
        {"_id": obj, "$or": [{"lease_owner": None}, {"lease_expires_at": {"$lt": now}}, {"lease_owner": worker}]},
        {"$set": {"lease_owner": worker, "lease_expires_at": now + LEASE}}, return_document=ReturnDocument.AFTER)
    if cp is None:
        raise LeaseHeld(obj)
    return cp


def _release(db: Database, obj: str, worker: str, fields: dict) -> None:
    db.sync_checkpoints.update_one({"_id": obj, "lease_owner": worker},
                                   {"$set": {**fields, "lease_owner": None, "lease_expires_at": None}})


def _start_run(db: Database, kind: str, obj: str, now: datetime, **extra) -> str:
    run_id = new_id("run")
    db.sync_runs.insert_one({"_id": run_id, "kind": kind, "object": obj, "status": "running", "started_at": now,
                             "finished_at": None, "pages": 0, "items": 0, "inserted": 0, "updated": 0, "stale": 0,
                             "deleted": 0, "errors": 0, "error": None, **extra})
    return run_id


def _for_region(cp: dict, region: str | None) -> dict:
    """The checkpoint as far as it holds for `region`: a cursor only for the region it was issued for, a
    watermark for that region or for every region (a pass over every region covered this one too)."""
    made_for = cp.get("region")  # None: every region (also every checkpoint from before contract 1.4.0)
    if made_for == region:
        return cp
    cp = {**cp, "cursor": None, "pass_since": None}
    if made_for is not None:
        cp["watermark"] = None
    return cp


def _cursor_refused(exc: CrmError) -> bool:
    """410, or a 400 for a cursor the CRM does not accept for this query: start the pass again."""
    return isinstance(exc, CrmCursorExpired) or (isinstance(exc, CrmRejected) and exc.code == "cursor_invalid")


def sync_object(db: Database, crm: CrmClient, obj: str, worker: str = "worker", now_fn=utcnow,
                max_pages: int | None = None) -> dict:
    """One sync pass (or the rest of an interrupted one) for `obj`. Returns the run document."""
    now = now_fn()
    region = residency.cell()
    held = _acquire(db, obj, worker, now)
    cp = _for_region(held, region)
    if cp is not held:  # made for another region: never sent back to the CRM
        db.sync_checkpoints.update_one({"_id": obj, "lease_owner": worker}, {"$set": {
            "cursor": None, "pass_since": None, "watermark": cp.get("watermark"), "region": region}})
        logger.info("crm_sync_checkpoint_reset", extra={"object": obj, "region": region})
    resumed = bool(cp.get("cursor"))
    if resumed:
        since, cursor = cp.get("pass_since"), cp["cursor"]
    else:
        wm = _parse(cp.get("watermark"))
        since, cursor = (_iso(wm - OVERLAP) if wm else None), None
    run_id = _start_run(db, "sync", obj, now, resumed_from_cursor=resumed, updated_since=since, region=region)
    totals = {"pages": 0, "items": 0, "inserted": 0, "updated": 0, "stale": 0, "deleted": 0, "errors": 0,
              "other_region": 0, "account_unknown": 0,  # guide Phase 10: records a regional cell does not store
              cache.NOT_KEPT: 0}  # CSP-D-180: accounts of a type the CSP does not keep
    restarted = False
    acting = integration()
    try:
        while True:
            try:
                page = crm.sync_page(acting, obj, updated_since=since, cursor=cursor, limit=PAGE_SIZE, region=region,
                                     account_types=cache.KEPT_ACCOUNT_TYPES)
            except (CrmCursorExpired, CrmRejected) as exc:
                if restarted or not cursor or not _cursor_refused(exc):
                    raise
                restarted, cursor = True, None
                wm = _parse(cp.get("watermark"))
                since = _iso(wm - OVERLAP) if wm else None
                continue
            totals["pages"] += 1
            for item in page["items"]:
                totals["items"] += 1
                try:
                    outcome = cache.upsert(db, obj, item, "sync")
                except Exception as exc:  # noqa: BLE001 - one bad record must not stop the pass
                    totals["errors"] += 1
                    db.sync_errors.insert_one({"_id": new_id("serr"), "run_id": run_id, "object": obj,
                                               "record_id": str(item.get("id"))[:64], "error": type(exc).__name__,
                                               "at": now_fn(), "expires_at": now_fn() + ERROR_TTL})
                    continue
                totals[outcome] += 1
                if item.get("deleted") and outcome not in ("stale", "other_region", "account_unknown", cache.NOT_KEPT):
                    totals["deleted"] += 1
            cursor = page.get("next_cursor")
            if cursor is None:
                _release(db, obj, worker, {"watermark": page.get("high_watermark") or cp.get("watermark"),
                                           "cursor": None, "pass_since": None, "last_success_at": now_fn(),
                                           "last_error": None, "last_run_id": run_id, "region": region})
                status = "succeeded"
                break
            # checkpoint after every page: a crash from here resumes at `cursor`
            db.sync_checkpoints.update_one({"_id": obj, "lease_owner": worker}, {"$set": {
                "cursor": cursor, "pass_since": since, "lease_expires_at": now_fn() + LEASE, "last_run_id": run_id,
                "region": region}})
            db.sync_runs.update_one({"_id": run_id}, {"$set": totals})
            if max_pages and totals["pages"] >= max_pages:
                _release(db, obj, worker, {})
                status = "paused"
                break
    except CrmError as exc:
        _release(db, obj, worker, {"last_error": exc.message})
        db.sync_runs.update_one({"_id": run_id}, {"$set": {**totals, "status": "failed", "error": exc.message,
                                                         "finished_at": now_fn()}})
        logger.warning("crm_sync_failed", extra={"object": obj, "run_id": run_id, "error": exc.message})
        return db.sync_runs.find_one({"_id": run_id})
    except Exception:
        _release(db, obj, worker, {"last_error": "internal error"})
        db.sync_runs.update_one({"_id": run_id}, {"$set": {**totals, "status": "failed", "error": "internal error",
                                                         "finished_at": now_fn()}})
        raise
    db.sync_runs.update_one({"_id": run_id}, {"$set": {**totals, "status": status, "finished_at": now_fn()}})
    logger.info("crm_sync_done", extra={"object": obj, "run_id": run_id, "count": totals["items"]})
    return db.sync_runs.find_one({"_id": run_id})


def sync_all(db: Database, crm: CrmClient, worker: str = "worker", now_fn=utcnow,
             objects: tuple[str, ...] = OBJECTS) -> dict[str, str]:
    out = {}
    for obj in objects:
        try:
            out[obj] = sync_object(db, crm, obj, worker, now_fn)["status"]
        except LeaseHeld:
            out[obj] = "skipped (another worker holds the lease)"
    return out


def reconcile_object(db: Database, crm: CrmClient, obj: str, worker: str = "worker", now_fn=utcnow) -> dict:
    now = now_fn()
    _acquire(db, obj, worker, now)
    region = residency.cell()
    run_id = _start_run(db, "reconcile", obj, now, region=region)
    acting = integration()
    try:
        crm_versions: dict[str, int] = {}
        cursor = None
        while True:
            page = crm.sync_ids(acting, obj, cursor=cursor, region=region, account_types=cache.KEPT_ACCOUNT_TYPES)
            crm_versions.update({i["id"]: int(i["version"]) for i in page["items"]})
            cursor = page.get("next_cursor")
            if not cursor:
                break
        cached = {d["_id"]: d["version"] for d in db[cache.CACHE[obj]].find({"deleted": False}, {"version": 1})}
        missing = [i for i, v in crm_versions.items() if cached.get(i, -1) < v]
        extra = [i for i in cached if i not in crm_versions]
        # The CRM lists these as live, but the cache keeps a tombstone that would refuse them as stale: one written
        # when the record left this region (its account moved away and has now moved back) or by an earlier
        # reconcile. The fetch below stores the CRM's current record, or its tombstone if it was deleted since.
        db[cache.CACHE[obj]].delete_many({"_id": {"$in": missing}, "deleted": True})
        repaired = other_region = unknown = 0
        for start in range(0, len(missing), 100):
            page = crm.sync_page(acting, obj, ids=missing[start:start + 100], region=region,
                                 account_types=cache.KEPT_ACCOUNT_TYPES)
            for item in page["items"]:
                outcome = cache.upsert(db, obj, item, "reconcile")
                if outcome in ("other_region", cache.NOT_KEPT):
                    other_region += 1  # belongs to another regional cell: not drift
                elif outcome == "account_unknown":
                    unknown += 1  # its account is not in this cell yet: still drift, so a failed sync shows
                elif outcome != "stale":
                    repaired += 1
        for rid in extra:
            cache.mark_deleted(db, obj, rid, source="reconcile")
        drift = len(missing) - other_region + len(extra)
        pct = round(100.0 * drift / max(len(crm_versions) - other_region, 1), 2)
        result = {"crm_records": len(crm_versions), "cached_records": len(cached), "other_region": other_region,
                  "account_unknown": unknown, "missing_or_older": len(missing) - other_region,
                  "extra_in_cache": len(extra), "repaired": repaired + len(extra), "drift_pct": pct}
        if pct > DRIFT_ALERT_PCT:
            db.integration_alerts.insert_one({"_id": new_id("alr"), "at": now_fn(), "kind": "reconcile_drift",
                                              "object": obj, "run_id": run_id, "drift_pct": pct, "resolved": False,
                                              "detail": f"{drift} of {len(crm_versions)} {obj} records drifted"})
            logger.warning("crm_reconcile_drift", extra={"object": obj, "run_id": run_id, "count": drift})
        db.sync_runs.update_one({"_id": run_id}, {"$set": {"status": "succeeded", "finished_at": now_fn(),
                                                         "items": len(crm_versions), "reconcile": result}})
    except CrmError as exc:
        db.sync_runs.update_one({"_id": run_id}, {"$set": {"status": "failed", "error": exc.message,
                                                         "finished_at": now_fn()}})
    finally:
        _release(db, obj, worker, {})
    return db.sync_runs.find_one({"_id": run_id})


def reconcile_all(db: Database, crm: CrmClient, worker: str = "worker", now_fn=utcnow,
                  objects: tuple[str, ...] = OBJECTS) -> dict[str, str]:
    out = {}
    for obj in objects:
        try:
            out[obj] = reconcile_object(db, crm, obj, worker, now_fn)["status"]
        except LeaseHeld:
            out[obj] = "skipped (another worker holds the lease)"
    return out
