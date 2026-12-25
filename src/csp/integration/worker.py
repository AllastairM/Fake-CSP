"""Job scheduler for the integration (guide Phase 3).

Job state lives in the `jobs` collection (next run, lease, last result), so any
number of workers can run and a restart picks up where it left off. Each job is
claimed with a lease before it runs, so two workers never run the same job at once.

Run it:
* inside the web process: WORKER_ENABLED=true (a daemon thread);
* on its own: `python -m csp.integration.worker loop`;
* once, or one job: `python -m csp.integration.worker once` / `... job sync`.
"""
from __future__ import annotations

import argparse
import os
import socket
import threading
from collections.abc import Callable
from datetime import datetime, timedelta

from pymongo import ReturnDocument
from pymongo.database import Database

from .. import log
from ..crm_client import CrmClient
from ..db import utcnow
from . import inbox, outbox, sync

logger = log.get_logger("csp_worker")


def _inbox(db, crm, worker, now_fn):
    return dict(inbox.run(db, crm, worker, now_fn))


def _outbox(db, crm, worker, now_fn):
    return outbox.deliver(db, crm, worker, now_fn)


def _sync(db, crm, worker, now_fn):
    return sync.sync_all(db, crm, worker, now_fn)


def _reconcile(db, crm, worker, now_fn):
    return sync.reconcile_all(db, crm, worker, now_fn)


def _assignments(db, crm, worker, now_fn):
    """While the CRM still owns CSM assignment, keep the CSP copy in step with it (shadow)."""
    from ..services import assignments
    owner = assignments.ownership(db, crm)
    if owner != "crm":
        return {"skipped": f"owner is {owner}"}
    return assignments.import_from_crm(db, crm, None, owner)


def _health_events(db, crm, worker, now_fn):
    from ..services import health
    return health.process_queue(db, crm, now_fn)


def _intelligence_events(db, crm, worker, now_fn):
    from ..services import intelligence
    return intelligence.process_queue(db, now_fn)


def _intelligence_daily(db, crm, worker, now_fn):
    from ..services import intelligence
    return intelligence.run_daily(db, now_fn)


def _revenue(db, crm, worker, now_fn):
    from ..services import revenue
    return revenue.run(db, now_fn)


def _region_aggregates(db, crm, worker, now_fn):
    from ..db import migrations
    from ..services import region_aggregates
    if migrations.version(db) < 5:  # a V1 database (no V2 schema) keeps no aggregates
        return {"skipped": "no V2 schema"}
    return region_aggregates.refresh(db, now_fn())


def _automation(db, crm, worker, now_fn):
    """Guide Phase 8: workflow events into automation runs and playbook launches, then due work."""
    from ..services import events, executions, workqueue
    from ..services.assignments import ownership
    ownership(db, crm, capability="success_plans")  # refresh the cached CRM owner flags the steps read
    out = events.consume(db, worker, now_fn)
    out.update(workqueue.run_due(db, worker, now_fn))
    out["repaired"] = executions.repair(db, now_fn())
    return out


def _automation_hourly(db, crm, worker, now_fn):
    from ..services import automations, events, playbook_library, survey_library, survey_sends, surveys, tasks
    cfg = automations.settings(db)
    return {"library_added": playbook_library.ensure(db), "surveys_added": survey_library.ensure(db),
            "survey_invitations_expired": survey_sends.expire_due(db, now_fn()),
            "survey_retired_closed": surveys.close_retired(db, now=now_fn()),
            "survey_schedules": survey_sends.run_schedules(db, now_fn()),
            "renewal_events": events.renewal_scan(db, cfg["renewal_thresholds"], now_fn().date()),
            "scheduled_automation_runs": automations.run_schedules(db, now_fn()),
            "tasks_escalated": tasks.escalate_overdue(db, cfg["overdue_escalation_days"], now_fn())}


def _survey_projection(db, crm, worker, now_fn):
    from ..services import survey_projection
    return survey_projection.run(db, now_fn())


def _survey_reconcile(db, crm, worker, now_fn):
    from ..services import survey_projection
    return survey_projection.reconcile(db, crm, now_fn())


def _ops_metrics(db, crm, worker, now_fn):
    from . import monitoring
    return monitoring.log_metrics(db, now_fn())


def _residency(db, crm, worker, now_fn):
    from .. import residency
    return residency.run_check(db, now_fn())


def _health_daily(db, crm, worker, now_fn):
    from ..services import health
    return health.run_daily(db, crm, now_fn)


# name: (interval, function, what the health page calls it)
JOBS: dict[str, tuple[timedelta, Callable, str]] = {
    "inbox": (timedelta(seconds=10), _inbox, "Process CRM change events"),
    "outbox": (timedelta(seconds=10), _outbox, "Deliver write-backs to the CRM"),
    "sync": (timedelta(minutes=15), _sync, "Incremental sync from the CRM"),
    "reconcile": (timedelta(hours=24), _reconcile, "Reconcile the cache with the CRM"),
    "assignments": (timedelta(minutes=15), _assignments, "Mirror CRM CSM assignments until cutover"),
    "health_events": (timedelta(seconds=30), _health_events, "Recalculate health after changes"),
    "health_daily": (timedelta(hours=1), _health_daily, "Daily health recalculation and CRM heartbeat"),
    "intelligence_events": (timedelta(minutes=1), _intelligence_events, "Refresh customer intelligence after changes"),
    "intelligence_daily": (timedelta(hours=1), _intelligence_daily, "Daily customer intelligence refresh"),
    "revenue": (timedelta(minutes=15), _revenue, "Revenue snapshots, period close and CSQL status"),
    "region_aggregates": (timedelta(minutes=15), _region_aggregates,
                          "Aggregate-only figures for combined cross-region dashboards"),
    "automation": (timedelta(seconds=10), _automation, "Playbooks and automations: events, steps and retries"),
    "automation_hourly": (timedelta(hours=1), _automation_hourly,
                          "Renewal-approaching events, scheduled automations, overdue task escalation, survey expiry and schedules"),
    "survey_projection": (timedelta(minutes=5), _survey_projection,
                          "Send changed survey results to the CRM (hidden respondents after their day)"),
    "survey_reconcile": (timedelta(hours=6), _survey_reconcile,
                         "Re-send survey results the CRM is missing, holds older, or asked for"),
    "ops_metrics": (timedelta(minutes=1), _ops_metrics, "Operational metrics for monitoring and alarms"),
    "residency": (timedelta(hours=24), _residency, "Data residency check of this regional cell"),
}
LEASE = timedelta(minutes=30)


def worker_name() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


def _ensure(db: Database, now: datetime) -> None:
    for name in JOBS:
        db.jobs.update_one({"_id": name}, {"$setOnInsert": {
            "next_run_at": now, "lease_owner": None, "lease_expires_at": None, "last_status": None,
            "last_started_at": None, "last_finished_at": None, "last_error": None, "last_result": None}}, upsert=True)


def run_job(db: Database, crm: CrmClient, name: str, worker: str | None = None, now_fn=utcnow,
            force: bool = False) -> dict | None:
    """Run job `name` if it is due (or `force`) and no other worker holds it. Returns the job document."""
    worker = worker or worker_name()
    interval, fn, _ = JOBS[name]
    now = now_fn()
    _ensure(db, now)
    due = {} if force else {"next_run_at": {"$lte": now}}
    job = db.jobs.find_one_and_update(
        {"_id": name, **due, "$or": [{"lease_owner": None}, {"lease_expires_at": {"$lt": now}}]},
        {"$set": {"lease_owner": worker, "lease_expires_at": now + LEASE, "last_started_at": now}},
        return_document=ReturnDocument.AFTER)
    if job is None:
        return None
    status, error, result = "succeeded", None, None
    try:
        result = fn(db, crm, worker, now_fn)
    except Exception as exc:  # noqa: BLE001 - a failed job is recorded and tried again next interval
        logger.exception("job_failed", extra={"event": name})
        status, error = "failed", type(exc).__name__
    finished = now_fn()
    done = {"lease_owner": None, "lease_expires_at": None, "last_status": status, "last_error": error,
            "last_result": {str(k): str(v) for k, v in (result or {}).items()}, "last_finished_at": finished,
            "next_run_at": finished + interval}
    if status == "succeeded":
        done["last_succeeded_at"] = finished  # readiness looks at this (integration/monitoring.stale_jobs)
    return db.jobs.find_one_and_update({"_id": name, "lease_owner": worker}, {"$set": done},
                                       return_document=ReturnDocument.AFTER)


def run_due(db: Database, crm: CrmClient, worker: str | None = None, now_fn=utcnow) -> list[str]:
    ran = []
    for name in JOBS:
        if run_job(db, crm, name, worker, now_fn) is not None:
            ran.append(name)
    return ran


def run_due_all(platform, worker: str | None = None, now_fn=utcnow) -> dict[str, list[str]]:
    """One pass over every active tenant this cell serves (V2 architecture §7). Each tenant is re-resolved from
    the control plane on every pass, so a suspended tenant's jobs stop at the next pass, and a job only ever sees
    the database and CRM connection of the tenant it runs for: job state lives in that tenant's `jobs`."""
    from ..config_studio import fanout
    from ..services import region_aggregates
    out: dict[str, list[str]] = {}
    for ctx in platform.background_contexts():
        try:
            out[ctx.tenant_id] = run_due(ctx.db, ctx.crm, worker, now_fn)
            region_aggregates.deliver(platform, ctx.tenant_id, ctx.db, now_fn())  # D-11 aggregates (CSP-D-137)
        except Exception:  # noqa: BLE001 - one tenant's failure must not stop the others
            logger.exception("worker_tenant_error", extra={"tenant_id": ctx.tenant_id})
    fanout.deliver_all(platform, now_fn())  # published configuration still to reach other regions (CSP-D-113)
    return out


def start_background(platform, every_s: float = 5.0) -> threading.Event:
    """Daemon thread for WORKER_ENABLED=true. Set the returned event to stop it."""
    stop = threading.Event()

    def loop():
        name = worker_name()
        while not stop.is_set():
            try:
                run_due_all(platform, name)
            except Exception:  # noqa: BLE001 - keep the loop alive; each job records its own failure
                logger.exception("worker_loop_error")
            stop.wait(every_s)

    threading.Thread(target=loop, name="csp-integration-worker", daemon=True).start()
    return stop


def main(argv: list[str] | None = None) -> None:
    from ..config import load_settings
    from ..tenancy.platform import Platform
    parser = argparse.ArgumentParser(prog="python -m csp.integration.worker")
    parser.add_argument("command", choices=["loop", "once", "job"])
    parser.add_argument("name", nargs="?", choices=sorted(JOBS))
    parser.add_argument("--tenant", help="tenant id (once and job); default: every tenant this cell serves")
    args = parser.parse_args(argv)
    settings = load_settings()
    log.configure(settings.log_level)
    from .. import residency
    from ..services import integrations, intelligence, survey_mail
    from ..tenancy import secrets as secret_store
    intelligence.configure(settings.ai_provider)
    survey_mail.configure(settings)
    secret_store.configure(settings)
    integrations.configure(settings)
    residency.configure(settings)
    platform = Platform.from_settings(settings)
    contexts = ([platform.context_for_background(args.tenant)] if args.tenant else platform.background_contexts())
    if args.command == "job":
        if not args.name:
            parser.error("job needs a name")
        for ctx in contexts:
            print(ctx.tenant_id, run_job(ctx.db, ctx.crm, args.name, force=True))  # noqa: T201 - CLI output
    elif args.command == "once":
        for ctx in contexts:
            print(ctx.tenant_id, run_due(ctx.db, ctx.crm))  # noqa: T201 - CLI output
    else:
        stop = start_background(platform)
        try:
            stop.wait()
        except KeyboardInterrupt:
            stop.set()


if __name__ == "__main__":
    main()
