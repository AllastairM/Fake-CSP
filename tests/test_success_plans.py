"""Guide Phase 8: success plans and the migration of the CRM's success plans and risk plays
(OWNERSHIP_AND_MIGRATION_PLAN 4.1)."""
from datetime import date, timedelta

import pytest

from csp import access
from csp.db import utcnow
from csp.security import Forbidden
from csp.services import Invalid, executions, risk_plays, success_plans, tasks
from csp.services.assignments import ownership

ACC = "acc_00112"  # Sam Patel's customer; the fixture has a CRM success plan and an open risk play for it


def _env(app_factory, db, user, owns=()):
    app = app_factory(csp_owns=owns)
    crm = app.state.crm
    flag = ownership(db, crm, capability="success_plans")

    def grant(uid):
        return access.grant_for(db, crm, user(uid))

    def account(aid=ACC):
        return {"id": aid, **db.crm_accounts.find_one({"_id": aid})["record"]}
    return crm, flag, grant, account


OBJ = {"objective": "Cut policy review time by 40%", "outcome": "Faster audits", "metric": "Review cycle days",
       "baseline": "30", "target": "18", "current": "26", "owner_id": "csu_csm1", "target_date": "2027-03-31",
       "status": "on_track", "progress_pct": "30", "evidence": "QBR deck, slide 4"}


def test_plans_are_read_only_until_the_cutover(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user)
    assert flag == "crm"
    with pytest.raises(Invalid, match="CRM still owns success plans"):
        success_plans.save_objective(db, user("csu_csm1"), grant("csu_csm1"), account(), OBJ, flag)


def test_plan_objectives_milestones_progress_and_history(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user, ("success_plans",))
    sam, g = user("csu_csm1"), grant("csu_csm1")
    plan = success_plans.save_plan(db, sam, g, account(), {"status": "active", "summary": "FY27 goals"}, flag)
    plan = success_plans.save_objective(db, sam, g, account(), {**OBJ, "version": plan["version"]}, flag)
    obj = plan["objectives"][0]
    assert obj["metric"] == "Review cycle days" and obj["progress_pct"] == 30
    plan = success_plans.save_milestone(db, sam, g, account(), {
        "title": "Pilot site live", "objective_id": obj["id"], "target_date": "2027-01-15", "status": "done",
        "evidence": "Go-live email", "version": plan["version"]}, flag)
    assert plan["milestones"][0]["completed_at"] is not None
    assert success_plans.progress(plan) == round((30 + 100) / 2)
    with pytest.raises(Invalid, match="Someone else changed"):
        success_plans.save_plan(db, sam, g, account(), {"status": "at_risk", "version": 1}, flag)
    with pytest.raises(Invalid):
        success_plans.save_objective(db, sam, g, account(), {**OBJ, "evidence": "SSN 123-45-6789"}, flag)
    with pytest.raises(Invalid):
        success_plans.save_objective(db, sam, g, account(), {**OBJ, "progress_pct": "140"}, flag)
    plan = success_plans.remove_objective(db, sam, g, account(), obj["id"], flag, plan["version"])
    assert plan["objectives"] == [] and plan["milestones"][0]["objective_id"] is None
    assert [h["version"] for h in success_plans.history(db, plan["_id"])] == [4, 3, 2, 1]
    assert db.audit_log.count_documents({"object": "success_plan", "action": {"$regex": "^success_plan_"}}) == 4


def test_only_people_who_may_write_the_account_change_its_plan(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user, ("success_plans",))
    with pytest.raises(Forbidden):  # executives read plans only
        success_plans.save_plan(db, user("csu_ceo"), grant("csu_ceo"), account(), {"status": "active"}, flag)
    with pytest.raises(LookupError):
        success_plans.save_plan(db, user("csu_csm2"), grant("csu_csm2"), account(), {"status": "active"}, flag)
    # a CS leader may; a CS manager is limited to the accounts the CRM shows them
    assert success_plans.save_plan(db, user("csu_vpcx"), grant("csu_vpcx"), account(), {"status": "active"}, flag)


def test_playbook_milestones_land_on_the_plan_once(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user, ("success_plans",))
    now = utcnow()
    args = (db, ACC, "Customer objectives agreed", date(2027, 1, 31), "csu_csm1", {"execution_id": "pbx_x"}, "k1", now)
    assert "added" in success_plans.milestone_from_playbook(*args)
    assert "already" in success_plans.milestone_from_playbook(*args)
    assert len(success_plans.get(db, ACC)["milestones"]) == 1


def test_playbook_milestones_are_skipped_before_the_cutover(app_factory, db, user):
    _env(app_factory, db, user)
    out = success_plans.milestone_from_playbook(db, ACC, "Goals", date(2027, 1, 31), "csu_csm1", {}, "k", utcnow())
    assert out.startswith("Skipped") and success_plans.get(db, ACC) is None


def test_import_copies_crm_plans_and_never_overwrites_csp_changes(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user)
    with pytest.raises(Forbidden):
        success_plans.import_from_crm(db, crm, user("csu_csm1"))
    out = success_plans.import_from_crm(db, crm, user("csu_ops1"))
    assert out["imported"] == 13 and out["kept"] == 0
    plan = success_plans.get(db, "acc_00072")  # Sam's customer with a CRM plan
    assert plan["source"] == "migration" and plan["owner_id"] == "csu_csm1" and plan["crm_id"].startswith("spl_")
    assert all(o["status"] in success_plans.OBJECTIVE_STATUSES for o in plan["objectives"])
    again = success_plans.import_from_crm(db, crm, user("csu_ops1"))
    assert again == {"imported": 0, "updated": 13, "kept": 0}
    # after the cutover a CSM edits the plan; a later import leaves it alone
    crm.ownership["success_plans"] = "csp"
    db.meta.delete_one({"_id": "crm_ownership"})
    flag = ownership(db, crm, capability="success_plans")
    success_plans.save_plan(db, user("csu_csm1"), grant("csu_csm1"), account("acc_00072"), {"status": "at_risk"}, flag)
    assert success_plans.import_from_crm(db, crm, user("csu_ops1"))["kept"] == 1
    assert success_plans.get(db, "acc_00072")["status"] == "at_risk"


# ---- risk plays ---------------------------------------------------------------------------------

def test_risk_play_import_keeps_open_plays_open_and_is_idempotent(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user)
    out = risk_plays.import_from_crm(db, crm, user("csu_ops1"))
    assert out == {"imported": 5, "already": 0, "open": 5}
    assert risk_plays.import_from_crm(db, crm, user("csu_ops1"))["already"] == 5
    ex = db.playbook_executions.find_one({"account_id": ACC, "source": "migration"})
    assert ex["status"] == "running" and ex["current"] == "work" and ex["template_name"] == "At-Risk Customer (imported)"
    assert ex["crm_risk_play_id"].startswith("rsk_") and ex["owner_id"] == "csu_csm1"
    task = tasks.get(db, ex["waiting"]["task_id"])
    assert task["due_date"] == "2026-12-18"  # the play's next review date
    escalated = db.playbook_executions.find_one({"source": "migration", "escalated": True})
    assert escalated["account_id"] == "acc_00120" and escalated["escalated_to"]  # who it went to is kept
    assert any(e["type"] == "escalation" for e in escalated["step_log"])
    with pytest.raises(Forbidden):
        risk_plays.import_from_crm(db, crm, user("csu_csm1"))


def test_imported_plays_are_read_only_until_the_risk_play_cutover(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user)
    risk_plays.import_from_crm(db, crm, user("csu_ops1"))
    ex = db.playbook_executions.find_one({"account_id": ACC, "source": "migration"})
    sam, g = user("csu_csm1"), grant("csu_csm1")
    with pytest.raises(Invalid, match="CRM still owns risk plays"):
        executions.pause(db, sam, g, ex["_id"])
    with pytest.raises(Invalid, match="CRM still owns risk plays"):
        tasks.complete(db, sam, g, ex["waiting"]["task_id"])
    crm.ownership["risk_plays"] = "csp"
    db.meta.delete_one({"_id": "crm_ownership"})
    ownership(db, crm, capability="risk_plays")
    tasks.complete(db, sam, g, ex["waiting"]["task_id"])
    ex = executions.get(db, ex["_id"])
    assert ex["status"] == "completed" and ex["outcome"] == "Resolved"


def test_closed_plays_import_as_completed_with_updates_in_the_log(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user)
    play = crm._data["risk_plays"][0]
    crm._data["risk_plays"].append({**play, "id": "rsk_99999", "status": "Churn risk accepted", "updates": [
        {"at": "2026-12-01T10:00:00+00:00", "by": "usr_csm1", "note": "Sponsor left", "status": "Open"},
        {"at": "2026-12-05T10:00:00+00:00", "by": "usr_csm1", "note": "Call 555-0100 re SSN 123-45-6789",
         "status": "Churn risk accepted"}]})
    risk_plays.import_from_crm(db, crm, user("csu_ops1"))
    ex = db.playbook_executions.find_one({"crm_risk_play_id": "rsk_99999"})
    assert ex["status"] == "completed" and ex["outcome"] == "Churn risk accepted"
    notes = [e["detail"] for e in ex["step_log"] if e["type"] == "update"]
    assert notes[0] == "Sponsor left" and "withheld" in notes[1]
    assert db.tasks.count_documents({"source_ref.execution_id": ex["_id"]}) == 0
    assert executions.progress(db, ex)["pct"] == 100


def test_cutover_gates_follow_the_crm_flag(app_factory, db, user):
    crm, flag, grant, account = _env(app_factory, db, user)
    assert flag == "crm"
    crm.ownership["success_plans"] = "csp"
    assert ownership(db, crm, utcnow() + timedelta(minutes=2), capability="success_plans") == "csp"
