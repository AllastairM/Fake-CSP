"""Operational monitoring (guide Phase 10; PRD 15.4).

Three things feed alerting in production (deploy/cloudformation/csp-cell.yaml):

* `/readyz` answers 200 only when the cell can serve and process work: the database answers, the worker's jobs
  ran recently, and nothing is stuck. The load balancer and the Route 53 health check call it; a failing check
  raises a CloudWatch alarm. It shows check names and pass or fail only, never record data.
* The worker logs one `ops_metrics` line a minute (JSON) with queue depths and ages. CloudWatch metric filters
  turn those fields into metrics, and alarms watch them (docs/phase-10/MONITORING.md lists each one).
* `raise_alert` records an integration alert (shown on Integration health) and logs `ops_alert` at ERROR, which
  an alarm also watches.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from pymongo.database import Database

from ..db import as_utc, new_id

logger = logging.getLogger("csp.ops")

# A job is stale when it has not finished for this many of its own intervals (and at least 5 minutes).
STALE_FACTOR = 3
LIMITS = {"inbox_oldest_minutes": 30, "dead_work_items": 0, "dead_letters": 0, "outbox_failed": 0}


def raise_alert(db: Database, kind: str, detail: str, now: datetime) -> None:
    """Record an unresolved integration alert once per kind (repeats update the open one)."""
    db.integration_alerts.update_one({"kind": kind, "resolved": False},
                                     {"$set": {"detail": detail[:500], "at": now},
                                      "$setOnInsert": {"_id": new_id("alr"), "resolved": False}}, upsert=True)
    logger.error("ops_alert", extra={"event": kind, "detail": detail[:200]})


def metrics(db: Database, now: datetime) -> dict:
    """Counts and ages for the ops_metrics log line and the readiness check. No record content."""
    oldest = db.event_inbox.find_one({"status": {"$in": ["received", "retry_wait"]}}, {"received_at": 1},
                                     sort=[("received_at", 1)])
    age = (now - as_utc(oldest["received_at"])).total_seconds() / 60 if oldest else 0.0
    return {
        "inbox_backlog": db.event_inbox.count_documents({"status": {"$in": ["received", "retry_wait"]}}),
        "inbox_oldest_minutes": round(age, 1),
        "dead_letters": db.event_inbox.count_documents({"status": "dead_letter"}),
        "outbox_failed": db.crm_outbox.count_documents({"status": "failed"}),
        "work_queued": db.work_items.count_documents({"status": {"$in": ["queued", "retry"]}}),
        "dead_work_items": db.work_items.count_documents({"status": "dead"}),
        "open_alerts": db.integration_alerts.count_documents({"resolved": False}),
        "survey_bounces_24h": db.survey_messages.count_documents({"status": "bounced",
                                                                   "sent_at": {"$gte": now - timedelta(days=1)}}),
    }


def last_success(job: dict | None) -> datetime | None:
    """When the job last succeeded. A run that raised still finishes, so finishing is not enough. Job
    documents written before `last_succeeded_at` existed count their last run only if it succeeded."""
    job = job or {}
    if job.get("last_succeeded_at"):
        return job["last_succeeded_at"]
    return job.get("last_finished_at") if job.get("last_status") == "succeeded" else None


def stale_jobs(db: Database, now: datetime) -> list[str]:
    """Jobs that have not succeeded within STALE_FACTOR of their interval (at least 5 minutes): stopped, or
    failing on every run. One failed run between successes does not count."""
    from .worker import JOBS
    out = []
    for name, (interval, _, _) in JOBS.items():
        job = db.jobs.find_one({"_id": name}, {"last_finished_at": 1, "last_status": 1, "last_succeeded_at": 1})
        limit = max(interval * STALE_FACTOR, timedelta(minutes=5))
        last = last_success(job)
        if last is None or now - as_utc(last) > limit:
            out.append(name)
    return out


def readiness(db: Database, now: datetime, worker_expected: bool = True) -> dict:
    """{ok, checks: [{name, ok}]} for /readyz. A cell whose worker runs elsewhere still checks the jobs, because
    the jobs collection is shared; `worker_expected=False` (tests, a web-only demo) skips that check."""
    checks = []
    try:
        db.command("ping")
        checks.append({"name": "database", "ok": True})
    except Exception:  # noqa: BLE001 - any driver error means the database is not usable
        logger.exception("readyz_database")
        return {"ok": False, "checks": [{"name": "database", "ok": False}]}
    m = metrics(db, now)
    if worker_expected:
        stale = stale_jobs(db, now)
        checks.append({"name": "worker_jobs", "ok": not stale, "detail": ", ".join(stale) if stale else None})
    for key, limit in LIMITS.items():
        checks.append({"name": key, "ok": m[key] <= limit})
    residency = db.meta.find_one({"_id": "residency_check"}) or {}
    checks.append({"name": "residency", "ok": residency.get("ok", True)})
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def log_metrics(db: Database, now: datetime) -> dict:
    from .. import residency
    m = metrics(db, now)
    logger.info("ops_metrics", extra={"event": "ops_metrics", "region": residency.cell() or "none", **m})
    return m
