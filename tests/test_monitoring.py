"""Guide Phase 10: monitoring and alerting (PRD 15.4). /readyz, the ops_metrics line and operational alerts."""
from __future__ import annotations

import json
import logging
from datetime import timedelta

from fastapi.testclient import TestClient

from csp.db import utcnow
from csp.integration import monitoring, worker
from csp.integration.worker import JOBS


def _all_jobs_ran(db, when):
    for name in JOBS:
        db.jobs.update_one({"_id": name}, {"$set": {"last_finished_at": when, "last_status": "succeeded"}},
                           upsert=True)


def test_readyz_fails_until_the_worker_has_run_then_passes(db, app_factory):
    c = TestClient(app_factory())
    r = c.get("/readyz")
    assert r.status_code == 503
    names = {x["name"]: x["ok"] for x in r.json()["checks"]}
    assert names["database"] and not names["worker_jobs"]
    _all_jobs_ran(db, utcnow())
    r = c.get("/readyz")
    assert r.status_code == 200 and r.json()["status"] == "ready"
    assert set(r.json()) == {"status", "version", "cell", "checks"}  # no record data


def test_readyz_without_a_worker_expected(app_factory):
    assert TestClient(app_factory(worker_expected=False)).get("/readyz").status_code == 200


def test_stale_jobs_and_stuck_queues_fail_readiness(db):
    now = utcnow()
    _all_jobs_ran(db, now)
    assert monitoring.readiness(db, now)["ok"]
    db.jobs.update_one({"_id": "inbox"}, {"$set": {"last_finished_at": now - timedelta(hours=1)}})
    r = monitoring.readiness(db, now)
    assert not r["ok"] and [c for c in r["checks"] if c["name"] == "worker_jobs"][0]["detail"] == "inbox"
    _all_jobs_ran(db, now)
    db.work_items.insert_one({"_id": "wi_dead", "status": "dead"})
    assert not monitoring.readiness(db, now)["ok"]
    db.work_items.delete_one({"_id": "wi_dead"})
    db.event_inbox.insert_one({"_id": "evt_old", "status": "received", "received_at": now - timedelta(hours=2)})
    r = monitoring.readiness(db, now)
    assert not [c for c in r["checks"] if c["name"] == "inbox_oldest_minutes"][0]["ok"]


def test_a_job_that_fails_every_run_fails_readiness_but_one_failure_does_not(db, monkeypatch):
    now = utcnow()
    _all_jobs_ran(db, now)

    def broken(*_):
        raise RuntimeError("synthetic failure")

    interval, _, about = JOBS["residency"]
    monkeypatch.setitem(JOBS, "residency", (interval, broken, about))
    db.jobs.update_one({"_id": "residency"}, {"$set": {"last_succeeded_at": now - timedelta(days=4)}})
    job = worker.run_job(db, None, "residency", force=True, now_fn=lambda: now)
    assert job["last_status"] == "failed"  # it still "finished", just now
    assert abs(job["last_finished_at"] - now) < timedelta(seconds=1)
    r = monitoring.readiness(db, now)
    assert not r["ok"] and [c for c in r["checks"] if c["name"] == "worker_jobs"][0]["detail"] == "residency"
    db.jobs.update_one({"_id": "residency"}, {"$set": {"last_succeeded_at": now - timedelta(days=1)}})
    assert monitoring.readiness(db, now)["ok"]  # one failure since a recent success is not stale


def test_a_failed_residency_check_fails_readiness(db):
    now = utcnow()
    _all_jobs_ran(db, now)
    db.meta.insert_one({"_id": "residency_check", "ok": False})
    assert not monitoring.readiness(db, now)["ok"]


def test_the_ops_metrics_line_has_counts_only(db):
    import io

    from csp.log import JsonFormatter
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(JsonFormatter())
    ops = logging.getLogger("csp.ops")
    ops.addHandler(handler)
    try:
        worker.run_job(db, None, "ops_metrics", force=True)
    finally:
        ops.removeHandler(handler)
    line = json.loads([x for x in out.getvalue().splitlines() if '"ops_metrics"' in x][-1])
    for key in ("inbox_backlog", "inbox_oldest_minutes", "dead_letters", "outbox_failed", "work_queued",
                "dead_work_items", "open_alerts", "region"):
        assert key in line, key
    assert all(isinstance(line[k], (int, float)) for k in ("dead_work_items", "inbox_backlog"))


def test_alerts_are_raised_once_per_kind_and_logged(db, caplog):
    now = utcnow()
    with caplog.at_level(logging.ERROR, logger="csp.ops"):
        monitoring.raise_alert(db, "residency", "first", now)
        monitoring.raise_alert(db, "residency", "second", now)
    assert db.integration_alerts.count_documents({"kind": "residency", "resolved": False}) == 1
    assert db.integration_alerts.find_one({"kind": "residency"})["detail"] == "second"
    assert [r for r in caplog.records if r.getMessage() == "ops_alert"]


def test_every_job_has_a_staleness_limit(db):
    assert "ops_metrics" in JOBS and "residency" in JOBS
    assert monitoring.stale_jobs(db, utcnow()) == list(JOBS)  # nothing has run yet
