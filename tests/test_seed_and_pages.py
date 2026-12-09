"""Seed integrity, identity matching with the CRM, and every phase 1 page renders."""
import pytest

from csp import seed
from csp.crm_client.fake import FakeCrmClient


def test_seed_is_synthetic_idempotent_and_versioned(db):
    assert seed.run(db) is False  # already loaded at this version
    assert db.users.count_documents({}) == len(seed.USERS)
    assert all(u["synthetic"] and u["email"].endswith("@example.com") for u in db.users.find())
    assert seed.run(db, force=True) is True
    assert db.users.count_documents({}) == len(seed.USERS)


def test_linked_users_match_crm_users_by_id_and_email(db):
    crm_users = {u["id"]: u for u in FakeCrmClient().list_users("usr_vpcx")}
    for u in db.users.find({"crm_user_id": {"$ne": None}}):
        crm_user = crm_users[u["crm_user_id"]]
        assert crm_user["email"] == u["email"] and crm_user["active"]


def test_exactly_one_admin_and_it_has_no_crm_identity(db):
    admins = list(db.users.find({"is_admin": True}))
    assert len(admins) == 1 and admins[0]["crm_user_id"] is None


@pytest.mark.parametrize("uid", ["csu_csm1", "csu_vpcx", "csu_ceo", "csu_sup1", "csu_onb1", "csu_vps"])
def test_core_pages_render_for_each_role(client_for, uid):
    c = client_for(uid)
    for path in ["/", "/accounts", "/api/v1/me", "/healthz"]:
        assert c.get(path).status_code == 200, path


def test_account_360_tabs_render(client_for):
    c = client_for("csu_vpcx")
    acc = FakeCrmClient().list_accounts("usr_vpcx", limit=1)["items"][0]["id"]
    for tab in ["overview", "health", "success-plan", "playbooks", "timeline", "bogus"]:
        r = c.get(f"/accounts/{acc}?tab={tab}")
        assert r.status_code == 200, tab
    assert "Arrives in phase 4" in c.get(f"/accounts/{acc}?tab=health").text


def test_unknown_account_is_404(client_for):
    assert client_for("csu_vpcx").get("/accounts/acc_99999").status_code == 404


def test_bad_cursor_is_ignored(client_for):
    assert client_for("csu_vpcx").get("/accounts?cursor=abc").status_code == 200


def test_healthz_reports_modes(client_for):
    assert client_for(None).get("/healthz").json() == {"status": "ok", "database": "mock", "crm_mode": "fake"}
