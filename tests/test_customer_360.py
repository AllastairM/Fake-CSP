"""Guide Phase 4: access grants, the cached customer list, Customer 360, hierarchy, freshness,
timeline, contact relationships, activities and products."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from csp import access
from csp.crm_client import CrmForbidden, CrmUnavailable
from csp.crm_client.fake import FakeCrmClient
from csp.db import utcnow
from csp.integration import inbox
from csp.services import customers, timeline
from csp.web.app import bootstrap_fake_cache

from .conftest import csrf_of


def _login(app, uid):
    c = TestClient(app)
    r = c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False)
    assert r.status_code == 303
    return c


@pytest.fixture
def synced(db):
    crm = FakeCrmClient()
    bootstrap_fake_cache(db, crm)
    return crm


# ---- access grants --------------------------------------------------------------------------

def test_grant_follows_the_crm_and_is_stored_for_15_minutes(db, user, synced):
    g = access.grant_for(db, synced, user("csu_csm1"))
    assert g.scope == "assigned" and g.commercial
    assert set(g.account_ids) == {a["id"] for a in synced._data["accounts"] if a["csm_id"] == "usr_csm1"}
    assert g.object_scope("renewal") == "assigned" and g.object_scope("product") == "all"
    doc = db.access_grants.find_one({"_id": "csu_csm1"})
    assert doc["expires_at"] - utcnow() <= timedelta(minutes=15, seconds=5)

    calls = []
    orig = synced.get_access
    synced.get_access = lambda acting: calls.append(1) or orig(acting)
    access.grant_for(db, synced, user("csu_csm1"))
    assert calls == []  # reused while fresh
    access.expire(db, ["usr_csm1"])
    access.grant_for(db, synced, user("csu_csm1"))
    assert calls == [1]


def test_support_grant_hides_commercial_objects(db, user, synced):
    g = access.grant_for(db, synced, user("csu_sup1"))
    assert g.scope == "all" and not g.commercial
    assert g.object_scope("renewal") == "none" and g.object_scope("subscription") == "none"
    assert g.object_scope("support_summary") == "all"
    acc = customers.get_account(db, g, "acc_00001")
    assert acc["arr_usd"] is None and "arr_usd" in acc["redacted_fields"]
    assert customers.records(db, g, "renewal", "acc_00001") is None


def test_unlinked_user_gets_no_grant(db, user, synced):
    g = access.grant_for(db, synced, user("csu_admin"))
    assert g.reason == "not_linked" and not g.sees("acc_00001")


def test_crm_refusal_clears_the_stored_grant(db, user, synced, monkeypatch):
    access.grant_for(db, synced, user("csu_csm1"))

    def refuse(acting):
        raise CrmForbidden("deactivated")
    monkeypatch.setattr(synced, "get_access", refuse)
    access.expire(db, ["usr_csm1"])
    g = access.grant_for(db, synced, user("csu_csm1"))
    assert g.reason == "crm_denied" and not db.access_grants.find_one({"_id": "csu_csm1"})


def test_grant_fails_closed_when_the_crm_is_down(db, user, synced, monkeypatch):
    def down(acting):
        raise CrmUnavailable("down")
    monkeypatch.setattr(synced, "get_access", down)
    with pytest.raises(CrmUnavailable):
        access.grant_for(db, synced, user("csu_csm1"))


def test_access_events_expire_grants(db, user, synced):
    access.grant_for(db, synced, user("csu_csm1"))
    access.grant_for(db, synced, user("csu_vpcx"))
    inbox._expire_grants(db, "access.changed", "user", "usr_csm1")
    assert db.access_grants.find_one({"_id": "csu_csm1"})["stale"]
    assert not db.access_grants.find_one({"_id": "csu_vpcx"})["stale"]
    inbox._expire_grants(db, "account.owners_changed", "account", "acc_00001")
    assert db.access_grants.find_one({"_id": "csu_csm1"})["stale"]  # assigned-scope grants only
    assert not db.access_grants.find_one({"_id": "csu_vpcx"})["stale"]


# ---- customers list -------------------------------------------------------------------------

def test_list_shows_only_the_grant_and_pages(client_for, db):
    html = client_for("csu_csm1").get("/accounts").text
    assert "Novagen Biosciences" in html and "Quantia Therapeutics" not in html
    leader = client_for("csu_vpcx")
    first = leader.get("/accounts").text
    assert "page 1 of 2" in first and "33 accounts" in first
    assert "page 2 of 2" in leader.get("/accounts?page=2").text


def test_list_search_and_filters(client_for):
    c = client_for("csu_vpcx")
    html = c.get("/accounts?q=halcyon").text
    assert "Halcyon Biologics" in html and "Novagen" not in html
    html = c.get("/accounts?region=CA&level=top").text
    assert "Pioneer Wealth Partners" in html and "Research" not in html.split("<tbody>")[1].split("</tbody>")[0]
    # health is the CSP's own status since guide Phase 5 (the default model on the fixture's data)
    html = c.get("/accounts?csm=csu_csm5&health=Critical").text
    assert "Highland Insurance" in html and "Lakeside Financial Group" not in html and "Novagen" not in html
    assert "Lakeside Financial Group" in c.get("/accounts?csm=csu_csm5&health=Monitor").text
    assert "No customers match" in c.get("/accounts?unassigned=1").text


def test_arr_sort_and_amounts_need_the_commercial_class(client_for):
    sup = client_for("csu_sup1").get("/accounts?sort=arr").text
    assert "Hidden by CRM" in sup and 'value="arr"' not in sup
    assert 'value="arr"' in client_for("csu_vpcx").get("/accounts").text


def test_no_grant_messages(client_for):
    r = client_for("csu_admin").get("/accounts")
    assert r.status_code == 403 and "not linked" in r.text
    assert "not linked to a CRM user" in client_for("csu_admin").get("/").text


def test_dashboard_from_the_cache(client_for):
    html = client_for("csu_csm1").get("/").text
    assert "Silverline Regional Health" in html and "Renewals in 90 days" in html and "Accounts synced" in html
    assert "The CRM does not show you renewals" in client_for("csu_sup1").get("/").text


# ---- Customer 360 ---------------------------------------------------------------------------

def test_detail_hidden_accounts_are_404(client_for):
    c = client_for("csu_csm1")
    assert c.get("/accounts/acc_00004").status_code == 404
    assert c.get("/accounts/acc_00001").status_code == 200


def test_hierarchy_navigation(client_for):
    c = client_for("csu_csm1")
    parent = c.get("/accounts/acc_00001").text
    assert "Account hierarchy" in parent and 'href="/accounts/acc_00002"' in parent
    assert "Across this account and its visible sites" in parent
    child = c.get("/accounts/acc_00002").text
    assert 'href="/accounts/acc_00001"' in child  # breadcrumb back to the parent


def test_hierarchy_hides_what_the_grant_hides(app_factory, db, user):
    app = app_factory(sync_cache=False)
    crm = app.state.crm
    for a in crm._data["accounts"]:
        if a["id"] == "acc_00002":
            a["csm_id"] = "usr_csm2"  # the child site is looked after by someone without the parent
    bootstrap_fake_cache(db, crm)
    other = _login(app, "csu_csm2")
    html = other.get("/accounts/acc_00002").text
    assert "parent account (not visible to you)" in html and "Novagen Biosciences</a>" not in html
    # a grant that includes the parent but not the child (the CRM decides; here built by hand)
    g = access.Grant("csu_csm1", "assigned", frozenset({"acc_00001"}), frozenset({"COMMERCIAL"}),
                     {"hierarchy_edge": "assigned"})
    tree = customers.hierarchy(db, g, customers.get_account(db, g, "acc_00001"))
    assert tree["children"] == [] and tree["hidden_children"] == 1


def test_tabs_respect_object_scopes(client_for):
    sup = client_for("csu_sup1")
    assert "The CRM does not let you see renewals" in sup.get("/accounts/acc_00001?tab=revenue").text
    assert "The CRM does not let you see subscriptions" in sup.get("/accounts/acc_00001?tab=products").text
    tl = sup.get("/accounts/acc_00001?tab=timeline").text
    assert "The CRM does not let you see:" in tl and "renewal" in tl
    csm = client_for("csu_csm1")
    rev = csm.get("/accounts/acc_00001?tab=revenue").text
    assert "Renewals" in rev and "does not let you see renewals" not in rev


def _age(db, account_id, delta=timedelta(hours=2)):
    """Make the cached account (and the last account sync) older than the 15-minute target."""
    db.crm_accounts.update_one({"_id": account_id}, {"$set": {"synced_at": utcnow() - delta}})
    db.sync_checkpoints.update_one({"_id": "account"}, {"$set": {"last_success_at": utcnow() - delta}})


def test_stale_account_is_read_live(app_factory, db):
    app = app_factory()
    _age(db, "acc_00001")
    for a in app.state.crm._data["accounts"]:
        if a["id"] == "acc_00001":
            a["display_name"] = "Novagen Biosciences Renamed"
    html = _login(app, "csu_csm1").get("/accounts/acc_00001").text
    assert "Novagen Biosciences Renamed" in html and "Read live from the CRM" in html


def test_stale_account_falls_back_to_cache_when_the_crm_is_down(app_factory, db, monkeypatch):
    app = app_factory()
    c = _login(app, "csu_csm1")
    c.get("/accounts")  # store the grant
    _age(db, "acc_00001")

    def down(*a, **k):
        raise CrmUnavailable("down")
    monkeypatch.setattr(app.state.crm, "get_account", down)
    html = c.get("/accounts/acc_00001").text
    assert "Novagen Biosciences" in html and "last synced copy" in html


def test_crm_refusal_on_live_read_is_404_and_expires_the_grant(app_factory, db):
    app = app_factory()
    c = _login(app, "csu_csm1")
    c.get("/accounts")
    _age(db, "acc_00001")
    for a in app.state.crm._data["accounts"]:
        if a["id"] == "acc_00001":
            a["csm_id"] = a["owner_id"] = "usr_csm2"  # reassigned in the CRM since the grant was issued
    assert c.get("/accounts/acc_00001").status_code == 404
    assert db.audit_log.find_one({"action": "crm_denied", "record_id": "acc_00001"})
    assert db.access_grants.find_one({"_id": "csu_csm1"})["stale"]


def test_freshness_limits(db, synced):
    """Data is as current as the last successful sync of its object (BATCH_SYNC_CONTRACT section 6)."""
    later = utcnow().__add__
    assert customers.freshness(db, "account", now=later(timedelta(minutes=10)))["stale"] is False
    assert customers.freshness(db, "account", now=later(timedelta(minutes=20)))["stale"] is True
    assert customers.freshness(db, "renewal", now=later(timedelta(minutes=50)))["stale"] is False
    assert customers.freshness(db, "renewal", now=later(timedelta(minutes=70)))["stale"] is True
    assert customers.freshness(db, "usage_summary", now=later(timedelta(hours=20)))["stale"] is False
    assert customers.freshness(db, "usage_summary", now=later(timedelta(hours=25)))["stale"] is True
    db.sync_checkpoints.delete_many({})
    db.crm_accounts.update_many({}, {"$set": {"synced_at": None}})
    assert customers.freshness(db, "account")["never"] is True


# ---- timeline and activities ----------------------------------------------------------------

def test_activity_is_logged_and_shown(client_for, db):
    c = client_for("csu_csm1")
    r = c.post("/accounts/acc_00001/activities", data={"csrf_token": csrf_of(c, "/accounts"), "type": "meeting",
                                                      "subject": "Quarterly review", "body": "Agreed next steps."},
               follow_redirects=False)
    assert r.status_code == 303
    html = c.get("/accounts/acc_00001?tab=timeline").text
    assert "Meeting: Quarterly review" in html
    log = db.audit_log.find_one({"action": "activity_created"})
    assert log["record_id"] == "acc_00001" and "Agreed" not in str(log)  # the body is never audited
    only_crm = c.get("/accounts/acc_00001?tab=timeline&source=CRM").text
    assert "Quarterly review" not in only_crm


@pytest.mark.parametrize("data,message", [
    ({"type": "note", "subject": ""}, "Give the activity a subject"),
    ({"type": "fax", "subject": "x"}, "Choose an activity type"),
    ({"type": "note", "subject": "x", "occurred_on": "2999-01-01"}, "Log activities that have happened"),
    ({"type": "note", "subject": "x", "body": "y" * 5001}, "under 5,000"),
])
def test_activity_validation(client_for, data, message):
    c = client_for("csu_csm1")
    r = c.post("/accounts/acc_00001/activities", data={"csrf_token": csrf_of(c, "/accounts"), **data})
    assert message in r.text


def test_activity_needs_write_rights_and_the_account(client_for, db):
    sup = client_for("csu_sup1")
    r = sup.post("/accounts/acc_00001/activities", data={"csrf_token": csrf_of(sup, "/accounts"), "type": "note",
                                                         "subject": "x"}, follow_redirects=False)
    assert r.status_code == 403
    csm = client_for("csu_csm1")
    r = csm.post("/accounts/acc_00004/activities", data={"csrf_token": csrf_of(csm, "/accounts"), "type": "note",
                                                         "subject": "x"}, follow_redirects=False)
    assert r.status_code == 404 and db.activities.count_documents({}) == 0


def test_timeline_merges_sources_and_filters(db, user, synced):
    g = access.grant_for(db, synced, user("csu_vpcx"))
    acc = customers.get_account(db, g, "acc_00001")
    feed = timeline.build(db, g, acc)
    kinds = {e["kind"] for e in feed["entries"]}
    assert {"assignment", "lifecycle", "renewal", "subscription"} <= kinds
    assert all(a["at"] >= b["at"] for a, b in zip(feed["entries"], feed["entries"][1:], strict=False))
    only = timeline.build(db, g, acc, kinds={"renewal"})
    assert only["entries"] and {e["kind"] for e in only["entries"]} == {"renewal"}
    sup = access.grant_for(db, synced, user("csu_sup1"))
    hidden = timeline.build(db, sup, customers.get_account(db, sup, "acc_00001"))
    assert "renewal" in hidden["hidden"] and not [e for e in hidden["entries"] if e["kind"] == "renewal"]


def test_timeline_shows_crm_calendar_days_unshifted(client_for, db):
    """A CRM date such as a renewal date is a calendar day: no time-zone shift (viewer is in New York)."""
    r = db.crm_renewals.find_one({"account_id": "acc_00001"})["record"]
    shown = date.fromisoformat(r["renewal_date"]).strftime("%d %b %Y")
    html = client_for("csu_csm1").get("/accounts/acc_00001?tab=timeline&kind=renewal").text
    assert shown in html


# ---- contacts -------------------------------------------------------------------------------

def test_relationship_context_is_saved_beside_the_crm_contact(client_for, db):
    c = client_for("csu_csm1")
    contact = next(x for x in db.crm_contacts.find() if any(link["account_id"] == "acc_00001"
                                                              for link in x["record"]["accounts"]))
    r = c.post(f"/accounts/acc_00001/contacts/{contact['_id']}/relationship",
               data={"csrf_token": csrf_of(c, "/accounts"), "roles": ["champion", "executive_sponsor"],
                     "relationship_status": "strong", "last_engagement_on": "2026-11-30"}, follow_redirects=False)
    assert r.status_code == 303
    rel = db.contact_relationships.find_one({"account_id": "acc_00001", "contact_id": contact["_id"]})
    assert rel["roles"] == ["champion", "executive_sponsor"] and rel["relationship_status"] == "strong"
    assert db.crm_contacts.find_one({"_id": contact["_id"]})["record"] == contact["record"]  # CRM data untouched
    html = c.get("/accounts/acc_00001?tab=contacts").text
    assert "Champion" in html and "Executive sponsor" in html


def test_relationship_rejects_bad_input_and_foreign_contacts(client_for, db):
    c = client_for("csu_csm1")
    tok = csrf_of(c, "/accounts")
    contact = next(x for x in db.crm_contacts.find() if any(link["account_id"] == "acc_00001"
                                                              for link in x["record"]["accounts"]))
    r = c.post(f"/accounts/acc_00001/contacts/{contact['_id']}/relationship",
               data={"csrf_token": tok, "roles": ["boss"], "relationship_status": "strong"})
    assert "Unknown relationship role" in r.text
    other = next(x for x in db.crm_contacts.find() if not any(link["account_id"] == "acc_00001"
                                                                for link in x["record"]["accounts"]))
    r = c.post(f"/accounts/acc_00001/contacts/{other['_id']}/relationship",
               data={"csrf_token": tok, "relationship_status": "strong"})
    assert "not linked to this account" in r.text
    assert db.contact_relationships.count_documents({}) == 0


# ---- products -------------------------------------------------------------------------------

def test_products_catalog_and_detail(client_for, db):
    c = client_for("csu_csm1")
    html = c.get("/products").text
    product = db.crm_products.find_one()
    assert product["record"]["name"] in html
    detail = c.get(f"/products/{product['_id']}").text
    assert "Subscriptions on accounts you can see" in detail
    sup = client_for("csu_sup1")
    assert "The CRM does not let you see subscriptions" in sup.get("/products").text
    assert "The CRM does not let you see subscriptions" in sup.get(f"/products/{product['_id']}").text
    assert c.get("/products/prd_nope").status_code == 404
