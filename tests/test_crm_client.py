"""The fake CRM client applies the CRM's rules for the acting user, and pages respect them."""
import pytest

from csp.crm_client import RESTRICTED_FIELDS, CrmForbidden, CrmNotFound, CrmNotLinked, CrmUnavailable
from csp.crm_client.fake import FakeCrmClient
from csp.crm_client.http import HttpCrmClient

crm = FakeCrmClient()


def all_ids(acting):
    return {a["id"] for a in crm.list_accounts(acting, limit=200)["items"]}


def test_csm_sees_only_assigned_accounts_and_their_child_sites():
    mine = all_ids("usr_csm1")
    data = crm._data["accounts"]
    owned = {a["id"] for a in data if a["csm_id"] == "usr_csm1"}
    assert owned and owned <= mine
    assert all(a["csm_id"] == "usr_csm1" or a["parent_id"] in owned for a in data if a["id"] in mine)
    assert mine < all_ids("usr_vpcx")


def test_csm_cannot_open_another_csms_account():
    other = next(a["id"] for a in crm._data["accounts"] if a["csm_id"] == "usr_csm2" and not a["parent_id"])
    with pytest.raises(CrmForbidden):
        crm.get_account("usr_csm1", other)


def test_roles_without_crm_account_access_see_nothing():
    assert crm.list_accounts("usr_hr1")["items"] == []


def test_commercial_fields_are_redacted_for_non_commercial_roles():
    acc = crm.list_accounts("usr_sup1", limit=1)["items"][0]
    assert acc["arr_usd"] is None and acc["billing_status"] is None
    assert set(acc["redacted_fields"]) == {"arr_usd", "billing_status"}
    full = crm.get_account("usr_vpcx", acc["id"])
    assert full["redacted_fields"] == [] and full["arr_usd"] is not None


def test_support_sees_accounts_but_not_renewals():
    acc = next(a for a in crm._data["accounts"] if any(r["account_id"] == a["id"] for r in crm._data["renewals"]))
    assert crm.list_renewals("usr_sup1", acc["id"]) == []
    assert crm.list_renewals("usr_vpcx", acc["id"])


def test_unlinked_and_unknown_users_are_refused():
    with pytest.raises(CrmNotLinked):
        crm.list_accounts(None)
    with pytest.raises(CrmForbidden):
        crm.list_accounts("usr_nobody")
    with pytest.raises(CrmNotFound):
        crm.get_account("usr_vpcx", "acc_99999")


def test_paging_search_and_updated_since():
    first = crm.list_accounts("usr_vpcx", limit=10)
    second = crm.list_accounts("usr_vpcx", limit=10, cursor=first["next_cursor"])
    assert len(first["items"]) == 10 and not {a["id"] for a in first["items"]} & {a["id"] for a in second["items"]}
    name = first["items"][0]["display_name"]
    assert any(a["display_name"] == name for a in crm.list_accounts("usr_vpcx", q=name[:5].lower())["items"])
    assert crm.list_accounts("usr_vpcx", updated_since="2999-01-01T00:00:00Z")["items"] == []


def test_restricted_fields_are_stripped_even_if_present():
    data = {"as_of": "x", "users": [{"id": "usr_x", "email": "x@example.com", "name": "X", "role": "vp_cx",
                                     "active": True, "quota_usd": 5}],
            "accounts": [{"id": "acc_x", "display_name": "X", "account_type": "Customer", "csm_id": None,
                          "parent_id": None, "updated_at": "2026-01-01T00:00:00Z", "phi_notes": "synthetic"}],
            "contacts": [], "renewals": [], "subscriptions": []}
    c = FakeCrmClient(data)
    assert not RESTRICTED_FIELDS & set(c.get_account("usr_x", "acc_x"))
    assert not RESTRICTED_FIELDS & set(c.list_users("usr_x")[0])


def test_http_client_is_a_stub_until_the_crm_api_exists():
    c = HttpCrmClient("http://localhost:8000", "tok")
    assert c.status()["ok"] is False
    with pytest.raises(CrmUnavailable):
        c.list_accounts("usr_csm1")
    assert c.headers("usr_csm1")["X-Acting-User"] == "usr_csm1"


# ---- pages ---------------------------------------------------------------------------

def test_accounts_page_shows_only_the_crm_scope(client_for):
    html = client_for("csu_csm1").get("/accounts").text
    other = next(a for a in crm._data["accounts"] if a["csm_id"] == "usr_csm2" and not a["parent_id"])
    mine = next(a for a in crm._data["accounts"] if a["csm_id"] == "usr_csm1")
    assert mine["display_name"].replace("&", "&amp;") in html
    assert other["display_name"].replace("&", "&amp;") not in html


def test_account_page_refused_by_crm_is_403_and_audited(client_for, db):
    other = next(a for a in crm._data["accounts"] if a["csm_id"] == "usr_csm2" and not a["parent_id"])
    r = client_for("csu_csm1").get(f"/accounts/{other['id']}")
    assert r.status_code == 403 and "Access denied by the CRM" in r.text
    entry = db.audit_log.find_one({"action": "crm_denied", "actor_id": "csu_csm1"})
    assert entry["detail"]["path"] == f"/accounts/{other['id']}"


def test_unlinked_admin_gets_a_clear_message(client_for):
    c = client_for("csu_admin")
    assert "not linked to a CRM user" in c.get("/").text
    assert c.get("/accounts").status_code == 403


def test_redacted_fields_are_marked_in_the_ui(client_for):
    html = client_for("csu_sup1").get("/accounts").text
    assert "Hidden by CRM" in html


def test_http_mode_shows_crm_unavailable(app_factory):
    from fastapi.testclient import TestClient

    from .conftest import csrf_of
    c = TestClient(app_factory(crm_mode="http", crm_base_url="http://localhost:8000", crm_service_token="t"))
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_csm1"})
    assert c.get("/accounts").status_code == 503
    assert "not available yet" in c.get("/").text
