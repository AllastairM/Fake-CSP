"""The durable work queue behind playbooks and automations (PRD 11.4, guide Phase 8).

Every piece of background work is a document in `work_items`, never a sleeping thread or an in-memory
task, so a restart loses nothing:

* **Delays** are items with a future `run_after`. A playbook waiting three days is one queued item.
* **Leases.** A worker claims an item by setting `lease_owner` and `lease_expires_at`. If the process dies
  mid-step, the lease runs out and the next worker claims the item again (`recovered` is counted).
  Handlers are written so that running a step twice has the same effect as running it once.
* **Retries.** A failed item is queued again with exponential backoff until `max_attempts`, then it is
  `dead` and shows on the Automation page with its error, where CS Ops can retry it.
* **Permanent errors** (`Permanent`, for example `permission_revoked`) are not retried automatically.
* **Duplicates.** An optional unique `dedupe_key` makes enqueueing the same work twice a no-op.
* **Cancellation.** Queued items can be cancelled; a cancelled item never runs.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from pymongo import ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from .. import log
from ..audit import audit
from ..db import as_utc, new_id, utcnow
from ..security import CurrentUser, Forbidden, can

logger = log.get_logger("csp_work")

LEASE = timedelta(minutes=5)
MAX_ATTEMPTS = 5
BACKOFF_BASE = timedelta(seconds=30)
BACKOFF_CAP = timedelta(hours=1)
STATUSES = ("queued", "running", "succeeded", "dead", "cancelled")
OPEN = ("queued", "running")

HANDLERS: dict[str, tuple[Callable, str]] = {}  # kind: (handler(db, item, now), label)


class Permanent(Exception):
    """A failure that retrying cannot fix. `code` is shown with the message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def handler(kind: str, label: str):
    def wrap(fn):
        HANDLERS[kind] = (fn, label)
        return fn
    return wrap


def backoff(attempts: int) -> timedelta:
    return min(BACKOFF_BASE * (2 ** max(attempts - 1, 0)), BACKOFF_CAP)


def enqueue(db: Database, kind: str, args: dict, run_after: datetime | None = None, dedupe_key: str | None = None,
            run_as: str | None = None, account_id: str | None = None, ref: dict | None = None,
            max_attempts: int = MAX_ATTEMPTS, now: datetime | None = None) -> str:
    """Queue work. Returns the item id, or the existing one when `dedupe_key` was already queued."""
    now = now or utcnow()
    doc = {"_id": new_id("wrk"), "kind": kind, "args": args, "run_after": run_after or now, "status": "queued",
           "attempts": 0, "max_attempts": max_attempts, "lease_owner": None, "lease_expires_at": None,
           "last_error": None, "created_at": now, "finished_at": None, "run_as": run_as, "account_id": account_id,
           "ref": ref or {}, "recovered": 0}
    if dedupe_key:
        doc["dedupe_key"] = dedupe_key
    try:
        db.work_items.insert_one(doc)
    except DuplicateKeyError:
        return db.work_items.find_one({"dedupe_key": dedupe_key}, {"_id": 1})["_id"]
    return doc["_id"]


def claim(db: Database, worker: str, now: datetime, item_id: str | None = None) -> dict | None:
    """Lease the next due item: a queued one, or a running one whose lease ran out (the worker died)."""
    due = {"$or": [{"status": "queued", "run_after": {"$lte": now}},
                   {"status": "running", "lease_expires_at": {"$lt": now}}]}
    if item_id:
        due = {"_id": item_id, **due}
    item = db.work_items.find_one({**due}, sort=[("run_after", 1)])
    if item is None:
        return None
    recovered = item["status"] == "running"
    got = db.work_items.find_one_and_update(
        {"_id": item["_id"], "status": item["status"], "lease_owner": item.get("lease_owner")},
        {"$set": {"status": "running", "lease_owner": worker, "lease_expires_at": now + LEASE, "started_at": now},
         "$inc": {"attempts": 1, "recovered": 1 if recovered else 0}},
        return_document=ReturnDocument.AFTER)
    if got is not None and recovered:
        logger.warning("work_recovered", extra={"event": got["kind"]})
        audit(db, None, "work_recovered", "work_item", got["_id"], detail={"kind": got["kind"]})
    return got


def _finish(db: Database, item: dict, worker: str, update: dict) -> bool:
    res = db.work_items.update_one({"_id": item["_id"], "lease_owner": worker, "status": "running"},
                                   {"$set": {"lease_owner": None, "lease_expires_at": None, **update}})
    return bool(res.modified_count)


def load_handlers() -> None:
    """Import every module that registers a handler, so a fresh process (say, after a restart) can run any
    work it finds queued."""
    from . import automations, executions, survey_sends, workflow  # noqa: F401


def run_one(db: Database, item: dict, worker: str, now_fn=utcnow) -> str:
    """Run a claimed item and record the outcome: succeeded, queued (to retry) or dead."""
    load_handlers()
    fn, _ = HANDLERS.get(item["kind"], (None, None))
    now = now_fn()
    if fn is None:
        _finish(db, item, worker, {"status": "dead", "last_error": f"unknown_kind: no handler for {item['kind']}",
                                   "finished_at": now})
        return "dead"
    try:
        fn(db, item, now)
    except Permanent as exc:
        _finish(db, item, worker, {"status": "dead", "last_error": f"{exc.code}: {exc.message}", "finished_at": now})
        _on_dead(db, item, f"{exc.code}: {exc.message}", now)
        return "dead"
    except Exception as exc:  # noqa: BLE001 - recorded, then retried with backoff
        logger.exception("work_failed", extra={"event": item["kind"]})
        error = f"{type(exc).__name__}: {str(exc)[:200]}"
        if item["attempts"] >= item.get("max_attempts", MAX_ATTEMPTS):
            _finish(db, item, worker, {"status": "dead", "last_error": error, "finished_at": now})
            _on_dead(db, item, error, now)
            return "dead"
        _finish(db, item, worker, {"status": "queued", "last_error": error,
                                   "run_after": now + backoff(item["attempts"])})
        return "queued"
    _finish(db, item, worker, {"status": "succeeded", "last_error": None, "finished_at": now})
    return "succeeded"


DEAD_HOOKS: list[Callable] = []  # called as hook(db, item, error, now) when an item dies


def _on_dead(db: Database, item: dict, error: str, now: datetime) -> None:
    audit(db, None, "work_dead", "work_item", item["_id"], detail={"kind": item["kind"], "error": error})
    for hook in DEAD_HOOKS:
        hook(db, item, error, now)


def run_due(db: Database, worker: str, now_fn=utcnow, limit: int = 200) -> dict:
    out = {"succeeded": 0, "queued": 0, "dead": 0}
    for _ in range(limit):
        item = claim(db, worker, now_fn())
        if item is None:
            break
        out[run_one(db, item, worker, now_fn)] += 1
    return out


def run_now(db: Database, item_id: str, worker: str = "inline", now_fn=utcnow) -> str | None:
    """Run one item straight away if it is due (used after a person launches a playbook, so its first steps
    appear at once). The item stays durable: if this fails, the worker picks it up."""
    item = claim(db, worker, now_fn(), item_id)
    return run_one(db, item, worker, now_fn) if item else None


# ---- operator controls ----------------------------------------------------------------------------

def _operator(db: Database, user: CurrentUser, item_id: str, action: str) -> dict:
    if not can(user, "automation", "write"):
        audit(db, user, "permission_denied", "work_item", item_id, detail={"action": action})
        raise Forbidden("Only CS leaders, CS managers and CS Ops can manage queued work.")
    item = db.work_items.find_one({"_id": item_id})
    if item is None:
        raise LookupError(item_id)
    return item


def cancel(db: Database, user: CurrentUser, item_id: str, reason: str = "") -> bool:
    """Cancel queued work. Running work finishes its current step; it cannot be cancelled here."""
    from . import Invalid
    item = _operator(db, user, item_id, "cancel")
    res = db.work_items.update_one({"_id": item_id, "status": "queued"},
                                   {"$set": {"status": "cancelled", "finished_at": utcnow(),
                                             "cancelled_by": user.id, "last_error": reason[:200] or None}})
    if not res.modified_count:
        raise Invalid("Only queued work can be cancelled.")
    audit(db, user, "work_cancelled", "work_item", item_id, detail={"kind": item["kind"]})
    for hook in CANCEL_HOOKS:
        hook(db, item, user)
    return True


CANCEL_HOOKS: list[Callable] = []


def retry(db: Database, user: CurrentUser, item_id: str) -> bool:
    """Queue dead work again from a clean attempt count. Handlers are idempotent, so steps that already
    succeeded are not repeated."""
    from . import Invalid
    item = _operator(db, user, item_id, "retry")
    res = db.work_items.update_one({"_id": item_id, "status": "dead"},
                                   {"$set": {"status": "queued", "attempts": 0, "run_after": utcnow(),
                                             "retried_by": user.id, "finished_at": None}})
    if not res.modified_count:
        raise Invalid("Only failed work can be retried.")
    audit(db, user, "work_retried", "work_item", item_id, detail={"kind": item["kind"]})
    for hook in RETRY_HOOKS:
        hook(db, item, user)
    return True


RETRY_HOOKS: list[Callable] = []


def listing(db: Database, status: str = "", kind: str = "", limit: int = 200) -> list[dict]:
    q: dict = {}
    if status in STATUSES:
        q["status"] = status
    if kind:
        q["kind"] = kind
    return list(db.work_items.find(q).sort("run_after", -1).limit(limit))


def summary(db: Database, now: datetime | None = None) -> dict:
    now = now or utcnow()
    counts = {s: db.work_items.count_documents({"status": s}) for s in STATUSES}
    counts["overdue"] = db.work_items.count_documents({"status": "queued", "run_after": {"$lt": now - timedelta(minutes=5)}})
    counts["stuck"] = db.work_items.count_documents({"status": "running", "lease_expires_at": {"$lt": now}})
    return counts


def is_due(item: dict, now: datetime) -> bool:
    return item["status"] == "queued" and as_utc(item["run_after"]) <= now
