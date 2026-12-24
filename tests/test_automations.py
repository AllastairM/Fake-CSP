"""Guide Phase 8: automations (PRD 11) on the durable work queue: create, test, activate, run, retry, cancel,
deduplicate, permissions at run time, and the worker jobs."""
from datetime import timedelta

import pytest

from csp import access
from csp.db import utcnow
from csp.integration import worker
from csp.security import Forbidden
from csp.services import Invalid, automations, events, playbooks, workqueue

ACC = "acc_00112"


@pytest.fixture
def app(app_factory):
    return app_factory()


def _form(**extra):
    form = {"name": "Critical health follow-up", "description": "When health turns Critical",
            "trigger": "health.status_changed", "c_match": "all", "c_field_1": "event.status", "c_op_1": "eq",
            "c_value_1": "Critical",
            "a_type_1": "create_task", "a_1_create_task_title": "Call the sponsor", "a_1_create_task_owner": "account_csm",
            "a_1_create_task_due_in_days": "2", "a_1_create_task_priority": "high",
            "a_type_2": "send_notification", "a_2_send_notification_recipients": ["team_manager", "cs_leaders"],
            "a_2_send_notification_message": "Health is Critical",
            "a_type_3": "send_email", "a_3_send_email_recipients": "account_csm",
            "a_3_send_email_subject": "Critical health", "a_3_send_email_body": "Please act today.",
            "a_type_4": "escalate_account", "a_4_escalate_account_recipients": "cs_leaders",
            "a_4_escalate_account_reason": "Critical health"}
    form.update(extra)
    return form


def _survey_id(db, key):
    return db.surveys.find_one({"library_key": key})["_id"]


def _active(db, user, **extra):
    ops = user("csu_ops1")
    aid = automations.save(db, ops, _form(**extra))
    automations.activate(db, ops, aid)
    return aid


def _fire(db, status="Critical", key="e1", acc=ACC):
    events.emit(db, "health.status_changed", acc, {"status": status, "previous_status": "Monitor"}, key)
    return events.consume(db, "w")


def test_only_cs_leaders_managers_and_ops_change_automations(db, user, app):
    for uid in ("csu_csm1", "csu_onb1", "csu_ceo"):
        with pytest.raises(Forbidden):
            automations.save(db, user(uid), _form())
    assert db.audit_log.count_documents({"action": "permission_denied", "object": "automation"}) == 3
    for uid in ("csu_csm5", "csu_vpcx"):  # CSP-D-170
        assert automations.save(db, user(uid), _form(name=f"Rule by {uid}"))


def test_definition_is_validated(db, user, app):
    ops = user("csu_ops1")
    with pytest.raises(Invalid):
        automations.save(db, ops, _form(trigger="nope"))
    with pytest.raises(Invalid):
        automations.save(db, ops, _form(a_1_create_task_title=""))
    with pytest.raises(Invalid):
        automations.save(db, ops, _form(c_op_1="regex"))
    with pytest.raises(Invalid):
        automations.save(db, ops, _form(a_4_escalate_account_reason="SSN 123-45-6789"))
    aid = automations.save(db, ops, _form())
    with pytest.raises(Invalid, match="already has this name"):
        automations.save(db, ops, _form())
    a = automations.get(db, aid)
    assert [x["type"] for x in a["actions"]] == ["create_task", "send_notification", "send_email", "escalate_account"]
    assert a["status"] == "draft" and a["run_as"] is None


def test_survey_triggers_are_available_from_phase_9(db, user, app):
    aid = automations.save(db, user("csu_ops1"), _form(trigger="survey.negative"))
    automations.activate(db, user("csu_ops1"), aid)
    assert automations.get(db, aid)["status"] == "active"
    assert events.TRIGGERS["survey.completed"][2] and events.TRIGGERS["survey.negative"][2]


def test_a_matching_event_runs_every_action_once(db, user, app):
    aid = _active(db, user)
    assert _fire(db)["automation_runs"] == 1
    workqueue.run_due(db, "w")
    run = db.automation_runs.find_one({"automation_id": aid})
    assert run["status"] == "succeeded" and run["matched"] is True
    assert [a["status"] for a in run["actions"]] == ["done"] * 4
    task = db.tasks.find_one({"source": "automation"})
    assert task["owner_id"] == "csu_csm1" and task["priority"] == "high"
    assert db.notifications.count_documents({"kind": "automation"}) >= 1
    assert db.email_outbox.find_one({"source.automation_run_id": run["_id"]}) or db.email_outbox.count_documents({}) == 1
    assert db.escalations.count_documents({"account_id": ACC}) == 1
    # the same event consumed again (say, after a crash) runs nothing again
    db.workflow_events.update_many({}, {"$set": {"processed_at": None}})
    assert events.consume(db, "w")["automation_runs"] == 0
    workqueue.run_due(db, "w")
    assert db.tasks.count_documents({"source": "automation"}) == 1


def test_conditions_that_do_not_hold_skip_the_run(db, user, app):
    aid = _active(db, user)
    _fire(db, status="At Risk")
    workqueue.run_due(db, "w")
    run = db.automation_runs.find_one({"automation_id": aid})
    assert run["status"] == "skipped" and run["matched"] is False
    assert run["explain"][0]["holds"] is False and run["explain"][0]["seen"] == "At Risk"
    assert db.tasks.count_documents({"source": "automation"}) == 0


def test_active_automations_cannot_be_edited_and_deactivating_cancels_queued_runs(db, user, app):
    ops = user("csu_ops1")
    aid = _active(db, user)
    with pytest.raises(Invalid, match="Deactivate"):
        automations.save(db, ops, {**_form(), "lock": automations.get(db, aid)["lock"]}, aid)
    _fire(db)
    assert automations.deactivate(db, ops, aid) == 1
    assert db.automation_runs.find_one({"automation_id": aid})["status"] == "cancelled"
    assert db.work_items.find_one({"kind": "automation.run"})["status"] == "cancelled"
    workqueue.run_due(db, "w")  # the At-Risk playbook the same event started still runs
    assert db.tasks.count_documents({"source": "automation"}) == 0
    a = automations.get(db, aid)
    automations.save(db, ops, {**_form(name="Renamed"), "lock": a["lock"]}, aid)
    automations.activate(db, ops, aid)
    assert automations.get(db, aid)["version"] == 2
    assert db.automation_versions.count_documents({"automation_id": aid}) == 2


def test_runs_use_the_version_active_when_the_event_came(db, user, app):
    ops = user("csu_ops1")
    aid = _active(db, user)
    _fire(db)
    automations.deactivate(db, ops, aid)
    # the queued run was cancelled with the deactivation; activate again and fire: version 1 is reused
    automations.activate(db, ops, aid)
    _fire(db, key="e2")
    workqueue.run_due(db, "w")
    runs = list(db.automation_runs.find({"automation_id": aid}).sort("created_at", 1))
    assert [r["status"] for r in runs] == ["cancelled", "succeeded"] and runs[1]["version"] == 1


def test_permission_is_checked_when_the_run_runs(db, user, app):
    aid = _active(db, user)
    _fire(db)
    db.users.update_one({"_id": "csu_ops1"}, {"$set": {"role": "csm"}})  # Tessa moves to a CSM role
    workqueue.run_due(db, "w")
    run = db.automation_runs.find_one({"automation_id": aid})
    assert run["status"] == "failed" and "permission_revoked" in run["error"]
    assert db.tasks.count_documents({"source": "automation"}) == 0


def test_a_failing_action_is_retried_without_repeating_the_others(db, user, app, monkeypatch):
    aid = _active(db, user)
    _fire(db)
    real = automations._do
    calls = {"n": 0}

    def flaky(db_, run, i, action, u, now):
        if action["type"] == "send_email" and calls["n"] == 0:
            calls["n"] += 1
            raise ConnectionError("mail relay down")
        return real(db_, run, i, action, u, now)

    monkeypatch.setattr(automations, "_do", flaky)
    workqueue.run_due(db, "w")
    run = db.automation_runs.find_one({"automation_id": aid})
    assert run["actions"][2]["status"] == "failed" and "mail relay" in run["actions"][2]["error"]
    item = db.work_items.find_one({"kind": "automation.run"})
    assert item["status"] == "queued" and item["attempts"] == 1
    workqueue.run_due(db, "w", lambda: utcnow() + timedelta(minutes=1))
    run = db.automation_runs.find_one({"automation_id": aid})
    assert run["status"] == "succeeded" and [a["status"] for a in run["actions"]] == ["done"] * 4
    assert db.tasks.count_documents({"source": "automation"}) == 1
    assert db.escalations.count_documents({}) == 1


def test_failed_runs_can_be_retried_and_queued_runs_cancelled(db, user, app):
    ops = user("csu_ops1")
    aid = _active(db, user)
    _fire(db)
    run = db.automation_runs.find_one({"automation_id": aid})
    automations.cancel_run(db, ops, run["_id"])
    assert db.automation_runs.find_one({"_id": run["_id"]})["status"] == "cancelled"
    with pytest.raises(Invalid):
        automations.cancel_run(db, ops, run["_id"])
    _fire(db, key="e2")
    run2 = db.automation_runs.find_one({"automation_id": aid, "status": "queued"})
    db.users.update_one({"_id": "csu_ops1"}, {"$set": {"active": False}})
    workqueue.run_due(db, "w")
    assert db.automation_runs.find_one({"_id": run2["_id"]})["status"] == "failed"
    db.users.update_one({"_id": "csu_ops1"}, {"$set": {"active": True}})
    with pytest.raises(Forbidden):
        automations.retry_run(db, user("csu_csm1"), run2["_id"])
    automations.retry_run(db, ops, run2["_id"])
    workqueue.run_due(db, "w")
    assert db.automation_runs.find_one({"_id": run2["_id"]})["status"] == "succeeded"
    assert {"work_cancelled", "work_retried", "work_dead"} <= {a["action"] for a in db.audit_log.find()}


def test_launch_playbook_follow_up_survey_and_record_update(db, user, app):
    ops = user("csu_ops1")
    tid = db.playbook_templates.find_one({"library_key": "adoption"})["_id"]
    aid = automations.save(db, ops, {
        "name": "Usage drop", "trigger": "usage.declined", "c_match": "all",
        "a_type_1": "launch_playbook", "a_1_launch_playbook_template_id": tid, "a_1_launch_playbook_owner": "account_csm",
        "a_type_2": "schedule_follow_up", "a_2_schedule_follow_up_title": "Check usage again",
        "a_2_schedule_follow_up_in_days": "7", "a_2_schedule_follow_up_owner": "account_csm",
        "a_type_3": "request_survey", "a_3_request_survey_survey_id": _survey_id(db, "relationship_nps"),
        "a_3_request_survey_audience": "all",
        "a_type_4": "update_record", "a_4_update_record_target": "open_tasks_priority", "a_4_update_record_value": "high"})
    automations.activate(db, ops, aid)
    events.emit(db, "usage.declined", ACC, {"kind": "decline"}, "u1")
    events.consume(db, "w")
    workqueue.run_due(db, "w")
    ex = db.playbook_executions.find_one({"account_id": ACC, "template_id": tid})
    assert ex and ex["trigger"]["kind"] == "automation" and ex["run_as"] == "csu_ops1"
    send = db.survey_sends.find_one({"account_ids": ACC, "source.kind": "automation"})
    assert send and send["invited"] >= 1 and send["source"]["automation_id"] == aid
    assert db.survey_messages.count_documents({"send_id": send["_id"]}) == send["invited"]
    run = db.automation_runs.find_one({"automation_id": aid})
    assert [a["status"] for a in run["actions"]] == ["done"] * 4 and run["actions"][3]["result"].endswith("tasks updated")
    assert db.tasks.count_documents({"title": "Check usage again"}) == 0  # not yet
    workqueue.run_due(db, "w", lambda: utcnow() + timedelta(days=8))
    assert db.tasks.count_documents({"title": "Check usage again"}) == 1


def test_a_test_run_changes_nothing(db, user, app):
    aid = _active(db, user)
    grant = access.grant_for(db, app.state.crm, user("csu_ops1"))
    before = {c: db[c].count_documents({}) for c in ("tasks", "notifications", "automation_runs", "work_items")}
    out = automations.test(db, user("csu_ops1"), grant, aid, ACC)
    assert out["matched"] is False  # a test has no event: event.status is empty
    assert before == {c: db[c].count_documents({}) for c in before}
    assert db.audit_log.count_documents({"action": "automation_tested"}) == 1


def test_settings_drive_renewal_events_and_escalation(db, user, app):
    with pytest.raises(Invalid):
        automations.save_settings(db, user("csu_ops1"), {"renewal_thresholds": "0, 30", "overdue_escalation_days": "2"})
    automations.save_settings(db, user("csu_ops1"), {"renewal_thresholds": "120, 60", "overdue_escalation_days": "4"})
    assert automations.settings(db) == {"renewal_thresholds": [60, 120], "overdue_escalation_days": 4}
    out = worker.JOBS["automation_hourly"][1](db, app.state.crm, "w", utcnow)
    assert out["library_added"] == 0 and out["renewal_events"] >= 1
    assert worker.JOBS["automation_hourly"][1](db, app.state.crm, "w", utcnow)["renewal_events"] == 0  # once each


def test_the_worker_job_drives_events_work_and_repair(db, user, app):
    _active(db, user)
    events.emit(db, "health.status_changed", ACC, {"status": "Critical"}, "j1")
    out = worker.JOBS["automation"][1](db, app.state.crm, "w", utcnow)
    assert out["events"] >= 1 and out["automation_runs"] == 1 and out["playbooks_launched"] == 1
    assert out["succeeded"] >= 2  # the run and the playbook's first steps
    assert db.meta.find_one({"_id": "crm_ownership"})  # the owner flags the steps read are fresh


def test_unknown_or_permanently_failing_work_is_not_retried(db):
    item = workqueue.enqueue(db, "no.such.kind", {})
    workqueue.run_due(db, "w")
    assert db.work_items.find_one({"_id": item})["status"] == "dead"


def test_library_triggers_reference_published_templates(db):
    triggered = [t for t in playbooks.library(db) if t.get("trigger")]
    assert {t["trigger"]["event"] for t in triggered} == {"account.created", "usage.declined", "health.status_changed",
                                                           "support.escalated", "renewal.approaching", "csql.created"}
