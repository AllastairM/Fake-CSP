"""Guide Phase 4: CSM assignment import (migration and shadow), changes after cutover,
team scope, bulk and child-site changes, history, projection status and differences."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from csp import access
from csp.crm_client.fake import FakeCrmClient
from csp.integration import outbox, worker
from csp.security import Forbidden
from csp.services import assignments
from csp.web.app import bootstrap_fake_cache

from .conftest import csrf_of


def _login(app, uid):
    c = TestClient(app)
    assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False).status_code == 303
    return c


def _post(c, path, **data):
    return c.post(path, data={"csrf_token": csrf_of(c, "/accounts"), **data}, follow_redirects=False)


@pytest.fixture
def owned(app_factory):
    """An app whose fake CRM has cut CSM assignment over to the CSP."""
    return app_factory(csp_owns=("csm_assignment",))


# ---- import and shadow ----------------------------------------------------------------------

def test_import_mirrors_the_crm_with_history_and_version_floor(db):
    crm = FakeCrmClient()
    bootstrap_fake_cache(db, crm)  # syncs, then imports while the CRM owns assignment
    # 39 CRM assignments, less the two on former customers, which are not put in portfolios (CSP-D-180, CSP-D-195)
    former = {d["_id"] for d in db.crm_accounts.find({"record.account_type": "Former Customer"}, {"_id": 1})}
    assert db.csm_assignments.count_documents({}) == 37
    assert not db.csm_assignments.find_one({"_id": {"$in": sorted(former)}})
    a = db.csm_assignments.find_one({"_id": "acc_00001"})
    assert a["primary_csm_id"] == "csu_csm1" and a["source"] == "migration" and a["assigned_by"] == "migration"
    assert db.csm_assignment_history.count_documents({"source": "migration"}) == 37
    # CSMs who never signed in are still matched (directory link by email)
    assert db.users.find_one({"_id": "csu_csm3"})["crm_user_id"] == "usr_csm3"
    again = assignments.import_from_crm(db, crm, None, "crm")
    assert again["unchanged"] == 37 and again["imported"] == again["updated"] == 0


def test_shadow_import_overwrites_with_the_crm_value(db):
    crm = FakeCrmClient()
    bootstrap_fake_cache(db, crm)
    db.csm_assignments.update_one({"_id": "acc_00001"}, {"$set": {"primary_csm_id": "csu_csm2"}})
    assert assignments.import_from_crm(db, crm, None, "crm")["updated"] == 1
    assert db.csm_assignments.find_one({"_id": "acc_00001"})["primary_csm_id"] == "csu_csm1"


def test_import_after_cutover_never_replaces_csp_decisions(db):
    crm = FakeCrmClient()
    bootstrap_fake_cache(db, crm)
    db.csm_assignments.update_one({"_id": "acc_00001"}, {"$set": {"primary_csm_id": "csu_csm2"}})
    db.csm_assignments.delete_one({"_id": "acc_00004"})
    counts = assignments.import_from_crm(db, crm, None, "csp")
    assert counts["imported"] == 1 and counts["skipped"] == 36  # the two former customers are not imported at all
    assert db.csm_assignments.find_one({"_id": "acc_00001"})["primary_csm_id"] == "csu_csm2"


def test_import_raises_the_projection_version_floor(db):
    crm = FakeCrmClient()
    for a in crm._data["accounts"]:
        if a["id"] == "acc_00001":
            a["cs_assignment"] = {"primary_csm_id": "usr_csm1", "assignment_version": 7}
    bootstrap_fake_cache(db, crm)
    assert db.projection_versions.find_one({"_id": "csm_assignment:acc_00001"})["seq"] == 7
    assert db.csm_assignments.find_one({"_id": "acc_00001"})["projection_status"] == "synced"


def test_unmatched_crm_people_are_reported(db, user):
    crm = FakeCrmClient()
    for a in crm._data["accounts"]:
        if a["id"] == "acc_00001":
            a["csm_id"] = "usr_nobody"
    bootstrap_fake_cache(db, crm)
    assert db.csm_assignments.find_one({"_id": "acc_00001"})["primary_csm_id"] is None
    g = access.grant_for(db, crm, user("csu_vpcx"))
    diff = [d for d in assignments.differences(db, g) if d["account_id"] == "acc_00001"]
    assert diff and diff[0]["unmatched"]


def test_worker_mirrors_only_while_the_crm_owns(db):
    crm = FakeCrmClient()
    bootstrap_fake_cache(db, crm)
    job = worker.run_job(db, crm, "assignments", "w1", force=True)
    assert job["last_status"] == "succeeded"
    crm.ownership["csm_assignment"] = "csp"
    db.meta.delete_one({"_id": "crm_ownership"})
    assert worker.JOBS["assignments"][1](db, crm, "w1", None) == {"skipped": "owner is csp"}


# ---- changes --------------------------------------------------------------------------------

def test_changes_are_refused_while_the_crm_owns(client_for, db):
    c = client_for("csu_vpcx")
    r = c.post("/accounts/acc_00001/assignment", data={"csrf_token": csrf_of(c, "/accounts"),
                                                       "primary_csm_id": "csu_csm2", "reason": "Rebalance"})
    assert "The CRM still owns CSM assignment" in r.text
    assert db.crm_outbox.count_documents({}) == 0
    assert "Reassign selected" not in c.get("/accounts").text


def test_leader_changes_an_assignment_end_to_end(owned, db, user):
    c = _login(owned, "csu_vpcx")
    assert "Change assignment" in c.get("/accounts/acc_00001").text
    r = _post(c, "/accounts/acc_00001/assignment", primary_csm_id="csu_csm2", backup_csm_id="csu_csm3",
              cs_team_id="cst_growth", reason="Coverage while Sam is on leave")
    assert r.status_code == 303
    a = db.csm_assignments.find_one({"_id": "acc_00001"})
    assert (a["primary_csm_id"], a["backup_csm_id"], a["source"], a["projection_status"]) == \
        ("csu_csm2", "csu_csm3", "csp", "pending")
    entry = db.crm_outbox.find_one({"_id": a["outbox_id"]})
    assert entry["body"]["primary_csm_id"] == "usr_csm2" and entry["body"]["cs_team"] == "Growth"
    assert entry["idempotency_key"] == f"csm-acc_00001-v{a['version']}"
    h = db.csm_assignment_history.find_one({"account_id": "acc_00001", "source": "csp"})
    assert h["from"]["primary_csm_id"] == "csu_csm1" and h["to"]["primary_csm_id"] == "csu_csm2"
    assert db.audit_log.find_one({"action": "csm_assignment_changed", "record_id": "acc_00001"})

    access.grant_for(db, owned.state.crm, user("csu_csm1"))  # Sam's stored grant still lists the account
    assert outbox.deliver(db, owned.state.crm) == {"sent": 1}
    a = db.csm_assignments.find_one({"_id": "acc_00001"})
    assert a["projection_status"] == "synced" and a["projected_version"] == a["version"]
    assert owned.state.crm._accounts["acc_00001"]["csm_id"] == "usr_csm2"
    assert db.access_grants.find_one({"_id": "csu_csm1"})["stale"]  # access follows at once
    assert "Up to date" in c.get("/accounts/acc_00001").text


@pytest.mark.parametrize("data,message", [
    ({"primary_csm_id": "csu_csm2", "reason": ""}, "Give a reason"),
    ({"primary_csm_id": "csu_csm2", "backup_csm_id": "csu_csm2", "reason": "x"}, "must be different"),
    ({"backup_csm_id": "csu_csm2", "reason": "x"}, "backup CSM needs a primary"),
    ({"primary_csm_id": "csu_sup1", "reason": "x"}, "choose an active CSM"),
    ({"primary_csm_id": "csu_csm2", "cs_team_id": "cst_nope", "reason": "x"}, "Choose an active CS team"),
    ({"primary_csm_id": "csu_csm1", "reason": "x"}, "Nothing changed"),
])
def test_change_validation(owned, db, data, message):
    c = _login(owned, "csu_vpcx")
    r = c.post("/accounts/acc_00001/assignment", data={"csrf_token": csrf_of(c, "/accounts"), **data})
    assert message in r.text
    assert db.crm_outbox.count_documents({}) == 0


def test_csm_cannot_change_assignments(owned, db):
    c = _login(owned, "csu_csm1")
    assert _post(c, "/accounts/acc_00001/assignment", primary_csm_id="csu_csm2", reason="x").status_code == 403
    assert "Change assignment" not in c.get("/accounts/acc_00001").text
    assert db.audit_log.find_one({"action": "permission_denied", "object": "csm_assignment"})


def test_cs_manager_assigns_any_csm_on_the_accounts_the_crm_shows(owned, db):
    """CSP-D-170: a CS manager writes on every account, no longer only the team's; the CRM still decides which
    accounts he sees."""
    c = _login(owned, "csu_csm5")  # Erik Lund, cs_manager, leads Enterprise (csm3, csm4)
    html = c.get("/accounts/acc_00016").text
    assert "Change assignment" in html and "Diego Santos" in html and "Sam Patel</option>" in html
    assert _post(c, "/accounts/acc_00016/assignment", primary_csm_id="csu_csm1",
                 reason="Sam takes Halcyon").status_code == 303
    assert db.csm_assignments.find_one({"_id": "acc_00016"})["primary_csm_id"] == "csu_csm1"
    # the CRM does not let him see Sam's accounts, so he cannot reassign them either
    assert _post(c, "/accounts/acc_00001/assignment", primary_csm_id="csu_csm3", reason="x").status_code == 404


def test_a_cs_manager_is_not_limited_to_the_team(db, user):
    crm = FakeCrmClient()
    crm.ownership["csm_assignment"] = "csp"
    bootstrap_fake_cache(db, crm)
    erik = user("csu_csm5")
    g = access.Grant(erik.id, "all", frozenset(), frozenset({"COMMERCIAL"}), {})
    acc = {"id": "acc_00001", "display_name": "Novagen", "data_region": "US"}
    assignments.change(db, crm, erik, g, acc, "csu_csm3", None, None, "x")  # CSP-D-170
    assert db.csm_assignments.find_one({"_id": "acc_00001"})["primary_csm_id"] == "csu_csm3"
    with pytest.raises(Forbidden):
        assignments.change(db, crm, user("csu_csm1"), g, acc, "csu_csm2", None, None, "x")


def test_admin_without_crm_identity_cannot_change(owned):
    c = _login(owned, "csu_admin")
    assert _post(c, "/accounts/acc_00001/assignment", primary_csm_id="csu_csm2", reason="x").status_code == 403


# ---- bulk and child sites -------------------------------------------------------------------

def test_bulk_reassign_reports_each_account(owned, db):
    c = _login(owned, "csu_ops1")
    assert "Reassign selected" in c.get("/accounts").text
    r = c.post("/accounts/assign", data={"csrf_token": csrf_of(c, "/accounts"),
                                         "account_ids": ["acc_00001", "acc_00020", "acc_99999"],
                                         "primary_csm_id": "csu_csm4", "reason": "Territory change"})
    assert r.status_code == 200 and "Reassigned 2 accounts" in r.text and "acc_99999: Not found" in r.text
    assert db.crm_outbox.count_documents({}) == 2
    assert db.csm_assignments.count_documents({"primary_csm_id": "csu_csm4", "source": "csp"}) == 2


def test_bulk_limits(owned):
    c = _login(owned, "csu_ops1")
    r = c.post("/accounts/assign", data={"csrf_token": csrf_of(c, "/accounts"), "primary_csm_id": "csu_csm4",
                                         "reason": "x"})
    assert "Select at least one account" in r.text
    ids = [f"acc_{i:05d}" for i in range(assignments.MAX_BULK + 1)]
    r = c.post("/accounts/assign", data={"csrf_token": csrf_of(c, "/accounts"), "account_ids": ids,
                                         "primary_csm_id": "csu_csm4", "reason": "x"})
    assert f"at most {assignments.MAX_BULK}" in r.text


def test_apply_to_child_sites(owned, db):
    c = _login(owned, "csu_vpcx")
    _post(c, "/accounts/acc_00001/assignment", primary_csm_id="csu_csm2", reason="New owner")
    r = c.post("/accounts/acc_00001/assignment/children", data={"csrf_token": csrf_of(c, "/accounts"),
                                                                "reason": "Sites follow the parent"})
    assert "Reassigned 1 account" in r.text
    assert db.csm_assignments.find_one({"_id": "acc_00002"})["primary_csm_id"] == "csu_csm2"


# ---- projection outcomes and the assignments page -------------------------------------------

def test_projection_outcomes_are_recorded(db):
    db.csm_assignments.insert_one({"_id": "acc_x", "version": 3, "projection_status": "pending"})
    entry = {"account_id": "acc_x", "body": {"assignment_version": 3}}
    assignments.on_projection(db, entry, "failed")
    assert db.csm_assignments.find_one({"_id": "acc_x"})["projection_status"] == "failed"
    assignments.on_projection(db, entry, "superseded")
    assert db.csm_assignments.find_one({"_id": "acc_x"})["projection_status"] == "superseded"
    assignments.on_projection(db, {"account_id": "acc_x", "body": {"assignment_version": 2}}, "sent")
    assert db.csm_assignments.find_one({"_id": "acc_x"})["projection_status"] == "superseded"  # older: ignored


def test_assignments_page(client_for, owned, db):
    shadow = client_for("csu_ops1").get("/assignments").text
    assert "CRM owns CSM assignment" in shadow and "Import from CRM now" in shadow
    assert "agree on every account" in shadow
    c = _login(owned, "csu_vpcx")
    db.meta.delete_one({"_id": "crm_ownership"})
    _post(c, "/accounts/acc_00001/assignment", primary_csm_id="csu_csm2", reason="Rebalance")
    html = c.get("/assignments").text
    assert "CSP owns CSM assignment" in html and "Rebalance" in html and "not yet confirmed by the CRM" in html
    assert ">Novagen Biosciences</a>: Sam Patel → Laura Jensen" in html
    sup = client_for("csu_sup1").get("/assignments")  # support may read assignments (security matrix)
    assert sup.status_code == 200 and "Import from CRM" not in sup.text


def test_import_button_is_for_leaders_managers_and_ops_only(owned):
    c = _login(owned, "csu_csm1")
    assert "Import from CRM" not in c.get("/assignments").text
    assert _post(c, "/assignments/import").status_code == 403
