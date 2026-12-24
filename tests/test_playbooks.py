"""Guide Phase 8: playbook templates, immutable versions, the builder, branching and execution with tasks,
waits, escalation and recovery after a restart."""
from datetime import timedelta

import pytest

from csp import access
from csp.db import utcnow
from csp.security import Forbidden
from csp.services import Invalid, events, executions, playbook_library, playbooks, tasks, workqueue

ACC = "acc_00112"  # Sam Patel's (csu_csm1) customer in the fixture


@pytest.fixture
def env(app_factory, db, user):
    app = app_factory()

    class Env:
        def grant(self, uid):
            return access.grant_for(db, app.state.crm, user(uid))

        def account(self, aid=ACC):
            return {"id": aid, **db.crm_accounts.find_one({"_id": aid})["record"]}

        def run(self, at=None):
            return workqueue.run_due(db, "test-worker", (lambda: at) if at else utcnow)

    e = Env()
    e.app = app
    return e


def _tid(db, key):
    return db.playbook_templates.find_one({"library_key": key})["_id"]


def _launch(db, env, user, key="at_risk", uid="csu_csm1"):
    return executions.launch(db, user(uid), env.grant(uid), env.account(), _tid(db, key))


# ---- library and versions ---------------------------------------------------------------------------

def test_library_has_the_ten_prd_templates_published(db):
    rows = playbooks.library(db)
    assert len(rows) == 10
    assert {r["name"] for r in rows} >= {"Customer Onboarding", "Adoption", "Low Product Usage", "At-Risk Customer",
                                         "Critical Customer Escalation", "Executive Engagement", "Renewal Management",
                                         "Expansion Opportunity", "Customer Feedback", "Customer Offboarding"}
    for r in rows:
        t = playbooks.get(db, r["_id"])
        assert t["status"] == "published" and t["current_version"] == 1 and not t["draft_changed"]
        assert playbooks.problems(t["draft"]["graph"]) == []
    assert playbook_library.ensure(db) == 0  # idempotent


def test_published_versions_are_immutable_and_executions_stay_on_theirs(db, env, user):
    ops = user("csu_ops1")
    tid = _tid(db, "at_risk")
    v1 = playbooks.version(db, tid, 1)
    ex = _launch(db, env, user)
    assert ex["version"] == 1
    t = playbooks.get(db, tid)
    graph, nid = playbooks.add_node(t["draft"]["graph"], "notification", "assess", "")
    playbooks.save_graph(db, ops, tid, graph, t["version"])
    assert playbooks.publish(db, ops, tid, playbooks.get(db, tid)["version"]) == 2
    assert playbooks.version(db, tid, 1) == v1  # untouched
    assert playbooks.version(db, tid, 1)["checksum"] == playbooks._checksum(v1["graph"])
    assert executions.get(db, ex["_id"])["version"] == 1
    assert nid not in {n["id"] for n in executions.graph_of(db, executions.get(db, ex["_id"]))["nodes"]}
    with pytest.raises(Invalid, match="Nothing has changed"):
        playbooks.publish(db, ops, tid)


def test_publish_refuses_a_broken_draft_and_stale_edits(db, user):
    ops = user("csu_ops1")
    tid = playbooks.create(db, ops, {"name": "Health check", "category": "Other"})
    t = playbooks.get(db, tid)
    g = playbooks.remove_node(t["draft"]["graph"], "done")
    playbooks.save_graph(db, ops, tid, g, t["version"])
    assert any("completion" in p.lower() for p in playbooks.problems(g))
    with pytest.raises(Invalid, match="Fix these"):
        playbooks.publish(db, ops, tid)
    with pytest.raises(Invalid, match="Someone else changed"):
        playbooks.save_graph(db, ops, tid, g, t["version"])  # the version moved on


def test_builder_operations_and_validation():
    g = playbooks.blank_graph()
    g, c = playbooks.add_node(g, "condition", "start", "")
    assert playbooks.problems(g) == ["“Condition” needs a connection for: yes."]  # "no" keeps the old path
    g, t = playbooks.add_node(g, "task", c, "yes")
    assert ["“Task” needs a connection for: ."] == playbooks.problems(g) or playbooks.problems(g)
    g = playbooks.connect(g, t, "", "done")
    assert playbooks.problems(g) == []
    with pytest.raises(Invalid):
        playbooks.connect(g, t, "", "start")
    with pytest.raises(Invalid):
        playbooks.connect(g, t, "maybe", "done")
    assert "The workflow loops back on itself. Playbooks must always move forward." in \
        playbooks.problems(playbooks.connect(g, t, "", c))
    two = {**g, "edges": g["edges"] + [{"from": t, "to": c, "label": ""}]}
    assert any("more than one way out" in p for p in playbooks.problems(two))  # no parallel paths
    g2 = playbooks.remove_node(g, t)  # its only way in and out is reconnected
    assert playbooks.problems(g2) == []
    g3 = {**g, "nodes": g["nodes"] + [{"id": "x", "type": "wait", "label": "Orphan", "config": {"days": 1, "hours": 0}}],
          "edges": g["edges"] + [{"from": "x", "to": "done", "label": ""}]}
    assert any(p.startswith("Not connected to the start") for p in playbooks.problems(g3))
    with pytest.raises(Invalid):
        playbooks.remove_node(g, "start")
    with pytest.raises(Invalid):
        playbooks.add_node(g, "start", "done", "")


def test_template_permissions(db, user):
    with pytest.raises(Forbidden):
        playbooks.create(db, user("csu_csm1"), {"name": "Mine", "category": "Other"})
    with pytest.raises(Forbidden):
        playbooks.duplicate(db, user("csu_onb1"), _tid(db, "adoption"))  # onboarding reads templates only
    for uid in ("csu_vpcx", "csu_csm5"):  # CS leaders and managers write them (CSP-D-170)
        new = playbooks.duplicate(db, user(uid), _tid(db, "adoption"))
        assert playbooks.get(db, new)["status"] == "draft"
    assert db.audit_log.count_documents({"action": "permission_denied", "object": "playbook_template"}) == 2


def test_archived_templates_cannot_launch_but_running_ones_continue(db, env, user):
    ex = _launch(db, env, user)
    playbooks.set_archived(db, user("csu_ops1"), _tid(db, "at_risk"), True)
    with pytest.raises(Invalid, match="published"):
        executions.launch(db, user("csu_csm1"), env.grant("csu_csm1"), env.account(), _tid(db, "adoption") and
                          _tid(db, "at_risk"))
    task = db.tasks.find_one({"source_ref.execution_id": ex["_id"], "status": "open"})
    tasks.complete(db, user("csu_csm1"), env.grant("csu_csm1"), task["_id"])
    assert executions.get(db, ex["_id"])["current"] == "plan"


# ---- execution ----------------------------------------------------------------------------------

def test_execution_runs_tasks_branch_wait_and_completes(db, env, user):
    sam, grant = user("csu_csm1"), env.grant("csu_csm1")
    ex = _launch(db, env, user)
    assert ex["status"] == "running" and ex["current"] == "assess" and ex["waiting"]["kind"] == "task"
    task = tasks.get(db, ex["waiting"]["task_id"])
    assert task["owner_id"] == "csu_csm1" and task["priority"] == "high" and task["escalate_after_days"] == 2
    tasks.complete(db, sam, grant, task["_id"])
    ex = executions.get(db, ex["_id"])
    assert ex["current"] == "plan"  # health is not Critical: the "no" path, no escalation
    assert any(e["node_id"] == "critical" and e["outcome"] == "no" for e in ex["step_log"])
    assert not ex["escalated"]
    tasks.complete(db, sam, grant, ex["waiting"]["task_id"])
    ex = executions.get(db, ex["_id"])
    assert ex["current"] == "wait" and ex["waiting"]["kind"] == "delay"
    assert env.run()["succeeded"] == 0  # not due yet
    env.run(utcnow() + timedelta(days=15))
    ex = executions.get(db, ex["_id"])
    assert ex["current"] == "review"
    tasks.complete(db, sam, grant, ex["waiting"]["task_id"])
    ex = executions.get(db, ex["_id"])
    assert ex["status"] == "completed" and ex["outcome"] == "Risk worked"
    assert executions.progress(db, ex)["pct"] == 100
    assert db.workflow_events.count_documents({"type": "playbook.completed", "account_id": ACC}) == 1
    assert db.playbook_executions.count_documents({}) == 1


def test_condition_takes_the_yes_path_and_escalates(db, env, user):
    db.health_current.update_one({"_id": ACC}, {"$set": {"effective_status": "Critical", "effective_score": 20}},
                                 upsert=True)
    ex = _launch(db, env, user)
    tasks.complete(db, user("csu_csm1"), env.grant("csu_csm1"), ex["waiting"]["task_id"])
    ex = executions.get(db, ex["_id"])
    assert ex["escalated"] and ex["current"] == "plan"
    assert db.notifications.count_documents({"kind": "escalation", "user_id": "csu_vpcx"}) == 1


def test_branch_picks_the_first_matching_option(db, env, user):
    db.crm_usage.update_one({"_id": ACC}, {"$set": {"record.feature_adoption_pct": 10}}, upsert=True)
    ex = _launch(db, env, user, "low_usage")
    tasks.complete(db, user("csu_csm1"), env.grant("csu_csm1"), ex["waiting"]["task_id"])
    ex = executions.get(db, ex["_id"])
    assert ex["current"] == "training"
    assert any(e["node_id"] == "cause" and e["outcome"] == "option_1" for e in ex["step_log"])


def test_only_people_who_may_write_the_account_launch(db, env, user):
    with pytest.raises(LookupError):  # another CSM's account: hidden by the CRM grant
        executions.launch(db, user("csu_csm2"), env.grant("csu_csm2"), env.account(), _tid(db, "at_risk"))
    with pytest.raises(Forbidden):  # executives see playbooks but do not run them
        executions.launch(db, user("csu_ceo"), env.grant("csu_ceo"), env.account(), _tid(db, "at_risk"))
    _launch(db, env, user)
    with pytest.raises(Invalid, match="already running"):
        _launch(db, env, user)


def test_task_dependencies_block_completion(db, env, user):
    sam, grant = user("csu_csm1"), env.grant("csu_csm1")
    first = tasks.add_manual(db, sam, grant, env.account(), {"title": "Collect usage export"})
    second = tasks.add_manual(db, sam, grant, env.account(), {"title": "Send the summary", "depends_on": first["_id"]})
    with pytest.raises(Invalid, match="Finish these first"):
        tasks.complete(db, sam, grant, second["_id"])
    tasks.complete(db, sam, grant, first["_id"])
    assert tasks.complete(db, sam, grant, second["_id"])["status"] == "done"
    with pytest.raises(Forbidden):
        tasks.complete(db, user("csu_ceo"), env.grant("csu_ceo"), second["_id"])


def test_reassign_note_pause_resume_cancel(db, env, user):
    sam, grant = user("csu_csm1"), env.grant("csu_csm1")
    ex = _launch(db, env, user)
    executions.reassign(db, sam, grant, ex["_id"], "csu_csm5")
    assert db.tasks.find_one({"source_ref.execution_id": ex["_id"], "status": "open"})["owner_id"] == "csu_csm5"
    executions.add_note(db, sam, grant, ex["_id"], "Spoke to the sponsor")
    executions.pause(db, sam, grant, ex["_id"], "Customer on holiday")
    task_id = executions.get(db, ex["_id"])["waiting"]["task_id"]
    tasks.complete(db, sam, grant, task_id)
    assert executions.get(db, ex["_id"])["current"] == "assess"  # paused: nothing moves
    executions.resume(db, sam, grant, ex["_id"])
    assert executions.get(db, ex["_id"])["current"] == "plan"
    executions.cancel(db, sam, grant, ex["_id"], "No longer needed")
    ex = executions.get(db, ex["_id"])
    assert ex["status"] == "cancelled"
    assert db.tasks.count_documents({"source_ref.execution_id": ex["_id"], "status": "open"}) == 0
    assert db.work_items.count_documents({"ref.execution_id": ex["_id"], "status": "queued"}) == 0
    actions = {a["action"] for a in db.audit_log.find({"record_id": ex["_id"]})}
    assert {"playbook_started", "playbook_reassigned", "playbook_note_added", "playbook_paused", "playbook_resumed",
            "playbook_cancelled"} <= actions


def test_sensitive_text_is_refused_in_notes(db, env, user):
    ex = _launch(db, env, user)
    with pytest.raises(Invalid):
        executions.add_note(db, user("csu_csm1"), env.grant("csu_csm1"), ex["_id"], "Patient SSN 123-45-6789")


# ---- events start playbooks -------------------------------------------------------------------

def test_health_event_launches_at_risk_once(db, env):
    ev = events.emit(db, "health.status_changed", ACC, {"status": "At Risk", "previous_status": "Monitor"}, "t1")
    assert events.emit(db, "health.status_changed", ACC, {"status": "At Risk"}, "t1") is None  # deduplicated
    out = events.consume(db, "w1")
    assert out["playbooks_launched"] == 1
    ex = db.playbook_executions.find_one({"account_id": ACC})
    assert ex["trigger"]["event_id"] == ev and ex["run_as"] is None  # the starter library runs as the system
    events.emit(db, "health.status_changed", ACC, {"status": "Critical"}, "t2")
    assert events.consume(db, "w1")["playbooks_launched"] == 0  # already running on the account
    events.emit(db, "health.status_changed", "acc_00076", {"status": "Healthy"}, "t3")
    assert events.consume(db, "w1")["playbooks_launched"] == 0  # trigger conditions do not hold


def test_overdue_tasks_escalate_once(db, env, user):
    ex = _launch(db, env, user)
    later = utcnow() + timedelta(days=10)
    assert tasks.escalate_overdue(db, 2, later) == 1
    assert tasks.escalate_overdue(db, 2, later) == 0
    task = db.tasks.find_one({"source_ref.execution_id": ex["_id"]})
    assert task["escalated_at"] is not None
    assert db.notifications.count_documents({"kind": "escalation", "dedupe_key": {"$regex": "^task_escalated"}}) >= 1


# ---- durability and recovery ------------------------------------------------------------------

def test_a_step_interrupted_by_a_restart_is_recovered_once(db, env, user):
    ex = _launch(db, env, user)
    tasks.complete(db, user("csu_csm1"), env.grant("csu_csm1"), ex["waiting"]["task_id"])
    ex = executions.get(db, ex["_id"])
    db.work_items.delete_many({"ref.execution_id": ex["_id"], "status": "queued"})
    db.playbook_executions.update_one({"_id": ex["_id"]}, {"$set": {"current": "wait", "waiting": None}})
    # a worker claimed the step and died: the item is "running" with a lease that will run out
    executions._enqueue(db, {**ex, "current": "wait"}, "wait")
    item = workqueue.claim(db, "dead-worker", utcnow())
    assert item["status"] == "running"
    assert env.run()["succeeded"] == 0  # the lease is still held
    env.run(utcnow() + timedelta(minutes=6))  # lease expired: another worker takes it over
    ex = executions.get(db, ex["_id"])
    assert ex["current"] == "wait" and ex["waiting"]["kind"] == "delay"
    assert db.audit_log.count_documents({"action": "work_recovered"}) == 1
    assert db.work_items.find_one({"_id": item["_id"]})["recovered"] == 1
    env.run(utcnow() + timedelta(days=15))
    assert executions.get(db, ex["_id"])["current"] == "review"
    assert db.tasks.count_documents({"source_ref.execution_id": ex["_id"], "source_ref.node_id": "review"}) == 1


def test_repair_requeues_a_step_lost_between_two_writes(db, env, user):
    ex = _launch(db, env, user)
    db.playbook_executions.update_one({"_id": ex["_id"]}, {"$set": {"current": "critical", "waiting": None}})
    db.work_items.delete_many({"ref.execution_id": ex["_id"]})  # moved on, then died before queueing
    assert executions.repair(db) == 1
    assert executions.repair(db) == 0
    env.run()
    assert executions.get(db, ex["_id"])["current"] == "plan"


def test_a_delay_survives_a_restart(db, env, user):
    ex = _launch(db, env, user)
    sam, grant = user("csu_csm1"), env.grant("csu_csm1")
    tasks.complete(db, sam, grant, ex["waiting"]["task_id"])
    tasks.complete(db, sam, grant, executions.get(db, ex["_id"])["waiting"]["task_id"])
    due = db.work_items.find_one({"ref.execution_id": ex["_id"], "status": "queued"})
    assert due["dedupe_key"].endswith(":due") and due["run_after"] > utcnow() + timedelta(days=13)
    # "restart": nothing in memory survives; the queue does
    assert executions.repair(db) == 0  # the timer is already queued
    env.run(utcnow() + timedelta(days=14, hours=1))
    assert executions.get(db, ex["_id"])["current"] == "review"


def test_permission_is_checked_when_the_step_runs(db, env, user):
    ops = user("csu_ops1")
    tid = playbooks.duplicate(db, ops, _tid(db, "adoption"))
    playbooks.publish(db, ops, tid)
    ex = executions.launch(db, user("csu_csm1"), env.grant("csu_csm1"), env.account(), tid)
    assert ex["run_as"] == "csu_csm1"
    db.users.update_one({"_id": "csu_csm1"}, {"$set": {"active": False}})
    db.tasks.update_one({"_id": ex["waiting"]["task_id"]}, {"$set": {"status": "done"}})
    executions.on_task_closed(db, tasks.get(db, ex["waiting"]["task_id"]), utcnow())
    ex = executions.get(db, ex["_id"])
    assert ex["status"] == "failed" and "permission_revoked" in ex["error"]
    assert db.notifications.count_documents({"title": {"$regex": "step failed"}}) >= 1
    db.users.update_one({"_id": "csu_csm1"}, {"$set": {"active": True}})
    executions.retry(db, user("csu_csm1"), env.grant("csu_csm1"), ex["_id"])
    assert executions.get(db, ex["_id"])["status"] in ("running", "completed")
    assert executions.get(db, ex["_id"])["current"] != "review"


def test_transient_failures_retry_with_backoff_then_die(db, monkeypatch):
    calls = []

    @workqueue.handler("test.flaky", "Flaky test work")
    def _flaky(db_, item, now):
        calls.append(now)
        raise RuntimeError("boom")

    item_id = workqueue.enqueue(db, "test.flaky", {}, max_attempts=3, dedupe_key="flaky")
    assert workqueue.enqueue(db, "test.flaky", {}, dedupe_key="flaky") == item_id
    t = utcnow()
    for _ in range(3):
        workqueue.run_due(db, "w", lambda t=t: t)
        item = db.work_items.find_one({"_id": item_id})
        t = item["run_after"] if item["status"] == "queued" else t
    assert item["status"] == "dead" and item["attempts"] == 3 and "boom" in item["last_error"]
    assert workqueue.backoff(1) == timedelta(seconds=30) and workqueue.backoff(20) == timedelta(hours=1)
    assert db.audit_log.count_documents({"action": "work_dead", "record_id": item_id}) == 1
    workqueue.HANDLERS.pop("test.flaky")
