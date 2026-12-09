"""The fake CRM client applies the CRM's rules for the acting user, and pages respect them."""
import pytest

from csp.crm_client import (
    RESTRICTED_FIELDS,
    Acting,
    CrmForbidden,
    CrmNotFound,
    CrmNotLinked,
    CrmUnavailable,
    integration,
)
from csp.crm_client.fake import FakeCrmClient
from csp.crm_client.http import HttpCrmClient

from .conftest import TEST_SIGNING_KEY

crm = FakeCrmClient()
EMAILS = {u["id"]: u["email"] for u in crm._data["users"]}


def as_user(crm_user_id: str) -> Acting:
    return Acting(crm_user_id, EMAILS.get(crm_user_id, "nobody@example.com"))


def all_ids(crm_user_id):
    return {a["id"] for a in crm.list_accounts(as_user(crm_user_id), limit=200)["items"]}


def other_csms_account():
    return next(a["id"] for a in crm._data["accounts"] if a["csm_id"] == "usr_csm2" and not a["parent_id"])


def test_csm_sees_only_assigned_accounts_and_their_child_sites():
    mine = all_ids("usr_csm1")
    data = crm._data["accounts"]
    owned = {a["id"] for a in data if a["csm_id"] == "usr_csm1"}
    assert owned and owned <= mine
    assert all(a["csm_id"] == "usr_csm1" or a["parent_id"] in owned for a in data if a["id"] in mine)
    assert mine < all_ids("usr_vpcx")


def test_hidden_records_are_404_not_403():
    """Contract: a record the user may not see is indistinguishable from a missing one."""
    with pytest.raises(CrmNotFound):
        crm.get_account(as_user("usr_csm1"), other_csms_account())
    with pytest.raises(CrmNotFound):
        crm.list_renewals(as_user("usr_csm1"), other_csms_account())
    with pytest.raises(CrmNotFound):
        crm.get_account(as_user("usr_vpcx"), "acc_99999")


def test_roles_without_crm_account_access_see_nothing():
    assert crm.list_accounts(as_user("usr_hr1"))["items"] == []
    grant = crm.get_access(as_user("usr_hr1"))
    assert grant["account_scope"] == "none" and grant["account_ids"] == []


def test_access_grant_reflects_scope():
    csm = crm.get_access(as_user("usr_csm1"))
    assert csm["account_scope"] == "assigned" and set(csm["account_ids"]) == all_ids("usr_csm1")
    assert csm["field_classes"] == ["COMMERCIAL"]
    sup = crm.get_access(as_user("usr_sup1"))
    assert sup["account_scope"] == "all" and sup["field_classes"] == []


def test_commercial_fields_are_redacted_for_non_commercial_roles():
    acc = crm.list_accounts(as_user("usr_sup1"), limit=1)["items"][0]
    assert acc["arr_usd"] is None and acc["billing_status"] is None
    assert set(acc["redacted_fields"]) == {"arr_usd", "billing_status"}
    full = crm.get_account(as_user("usr_vpcx"), acc["id"])
    assert full["redacted_fields"] == [] and full["arr_usd"] is not None


def test_support_sees_accounts_but_not_renewals():
    acc = next(a for a in crm._data["accounts"] if any(r["account_id"] == a["id"] for r in crm._data["renewals"]))
    assert crm.list_renewals(as_user("usr_sup1"), acc["id"]) == []
    assert crm.list_renewals(as_user("usr_vpcx"), acc["id"])


def test_acting_identity_is_checked():
    with pytest.raises(CrmNotLinked):
        crm.list_accounts(None)
    with pytest.raises(CrmForbidden):
        crm.list_accounts(as_user("usr_nobody"))
    with pytest.raises(CrmForbidden):  # the email must match the CRM user, not just the id
        crm.list_accounts(Acting("usr_csm1", "laura.jensen@example.com"))
    with pytest.raises(CrmForbidden):  # only the CSP integration user may act in integration context
        crm.list_accounts(Acting("usr_vpcx", EMAILS["usr_vpcx"], "integration"))
    with pytest.raises(ValueError):
        Acting("usr_csm1", EMAILS["usr_csm1"], "admin")


def test_user_directory_is_integration_only():
    assert len(crm.list_users(integration())) == len(crm._data["users"])
    with pytest.raises(CrmForbidden):
        crm.list_users(as_user("usr_vpcx"))
    with pytest.raises(CrmForbidden):
        crm.get_access(integration())


def test_paging_search_and_updated_since():
    vpcx = as_user("usr_vpcx")
    first = crm.list_accounts(vpcx, limit=10)
    second = crm.list_accounts(vpcx, limit=10, cursor=first["next_cursor"])
    assert len(first["items"]) == 10 and not {a["id"] for a in first["items"]} & {a["id"] for a in second["items"]}
    name = first["items"][0]["display_name"]
    assert any(a["display_name"] == name for a in crm.list_accounts(vpcx, q=name[:5].lower())["items"])
    assert crm.list_accounts(vpcx, updated_since="2999-01-01T00:00:00Z")["items"] == []


def test_restricted_fields_are_stripped_even_if_present():
    data = {"as_of": "x", "users": [{"id": "usr_x", "email": "x@example.com", "name": "X", "role": "vp_cx",
                                     "active": True, "quota_usd": 5}],
            "accounts": [{"id": "acc_x", "display_name": "X", "account_type": "Customer", "csm_id": None,
                          "parent_id": None, "updated_at": "2026-01-01T00:00:00Z", "phi_notes": "synthetic",
                          "redacted_fields": []}],
            "contacts": [], "renewals": [], "subscriptions": []}
    c = FakeCrmClient(data)
    assert not RESTRICTED_FIELDS & set(c.get_account(Acting("usr_x", "x@example.com"), "acc_x"))
    assert not RESTRICTED_FIELDS & set(c.list_users(integration())[0])


def test_http_client_without_a_reachable_crm_is_unavailable():
    c = HttpCrmClient("http://127.0.0.1:9/api/service/v1", "key", TEST_SIGNING_KEY, max_retries=0)
    assert c.status()["ok"] is False
    for call in (c.list_accounts, c.get_access, c.list_users):
        with pytest.raises(CrmUnavailable):
            call(as_user("usr_csm1"))
    assert not hasattr(c, "headers")  # no plain acting-user header is ever built
    bad_key = HttpCrmClient("http://127.0.0.1:9/api/service/v1", "key", "not-a-key", max_retries=0)
    with pytest.raises(CrmUnavailable):
        bad_key.list_accounts(as_user("usr_csm1"))


# ---- pages ---------------------------------------------------------------------------

def test_accounts_page_shows_only_the_crm_scope(client_for):
    html = client_for("csu_csm1").get("/accounts").text
    other = next(a for a in crm._data["accounts"] if a["csm_id"] == "usr_csm2" and not a["parent_id"])
    mine = next(a for a in crm._data["accounts"] if a["csm_id"] == "usr_csm1")
    assert mine["display_name"].replace("&", "&amp;") in html
    assert other["display_name"].replace("&", "&amp;") not in html


def test_account_hidden_by_crm_is_404(client_for):
    r = client_for("csu_csm1").get(f"/accounts/{other_csms_account()}")
    assert r.status_code == 404 and "does not exist" in r.text


def test_unlinked_admin_gets_a_clear_message(client_for):
    c = client_for("csu_admin")
    assert "not linked to a CRM user" in c.get("/").text
    assert c.get("/accounts").status_code == 403


def test_redacted_fields_are_marked_in_the_ui(client_for):
    html = client_for("csu_sup1").get("/accounts").text
    assert "Hidden by CRM" in html


def test_http_mode_shows_crm_unavailable(app_factory, db):
    from fastapi.testclient import TestClient

    from .conftest import csrf_of
    db.users.update_one({"_id": "csu_csm1"}, {"$set": {"crm_user_id": "usr_csm1"}})  # linked at an earlier sign-in
    c = TestClient(app_factory(crm_mode="http", crm_base_url="http://127.0.0.1:9/api/service/v1", crm_service_key="k",
                               crm_assertion_key=TEST_SIGNING_KEY))
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_csm1"})
    assert c.get("/accounts").status_code == 503
    assert "cannot be reached" in c.get("/").text
    assert db.users.find_one({"_id": "csu_csm1"})["crm_user_id"] == "usr_csm1"  # the CRM outage kept the link
