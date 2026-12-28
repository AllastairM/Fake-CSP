"""V2 Phase 11, CSP-D-180 (contract 1.6.0): the CSP keeps customers and former customers, never prospects.

The fake CRM imitates Fake-CRM's account type filter (its T-33): only accounts of the listed types, with their sites,
and the records that belong to them; contacts' links trimmed to those accounts; cursors bound to the filter. The cache
refuses any other account again as a safety net, and tenant migration step 12 removes prospects cached before.
Former customers stay for history and revenue but are not scored or put in portfolios.
"""
from __future__ import annotations

import copy

import pytest

from csp import access
from csp.crm_client import integration
from csp.crm_client.fake import FakeCrmClient, fixture
from csp.db import migrations
from csp.integration import cache, inbox, sync
from csp.services import Invalid, assignments, customers, health
from csp.web.app import bootstrap_fake_cache

from .test_integration import _inbox_event, event
from .test_sync_regions import Recording

PROSPECT, PARTNER, FORMER = "acc_90001", "acc_90002", "acc_00142"


def _with_prospects() -> dict:
    """The default fixture plus a prospect and a partner, each with a contract, a contact of its own and a contact it
    shares with a customer."""
    data = copy.deepcopy(fixture())
    base = data["accounts"][0]
    for aid, kind in ((PROSPECT, "Prospect"), (PARTNER, "Partner")):
        data["accounts"].append({**base, "id": aid, "display_name": f"{kind} Example", "legal_name": f"{kind} Inc.",
                                 "account_type": kind, "org_role": "Other", "parent_id": None,
                                 "domain": f"{aid}.example", "website": f"https://{aid}.example",
                                 "customer_since": None, "arr_usd": 0.0})
        data["contracts"].append({**data["contracts"][0], "id": f"ctr_{aid}", "account_id": aid})
        data["contacts"].append({**data["contacts"][0], "id": f"con_{aid}", "email": f"only.{aid}@example.com",
                                 "accounts": [{"account_id": aid, "stakeholder_role": "Champion", "is_primary": True}]})
    shared = data["contacts"][0]
    shared["accounts"] = shared["accounts"] + [{"account_id": PROSPECT, "stakeholder_role": "User", "is_primary": False}]
    return data


@pytest.fixture
def crm():
    return FakeCrmClient(data=_with_prospects())


def _sync(db, crm) -> None:
    for obj in sync.OBJECTS:
        sync.sync_object(db, crm, obj)


def test_sync_stores_customers_former_customers_and_sites_but_never_prospects(db, crm):
    _sync(db, crm)
    live = {d["_id"]: d["record"] for d in db.crm_accounts.find({"deleted": False})}
    assert PROSPECT not in live and PARTNER not in live and not db.crm_accounts.find_one({"_id": PROSPECT})
    assert live[FORMER]["account_type"] == "Former Customer"
    assert {r["account_type"] for r in live.values()} == {"Customer", "Former Customer"}
    assert any(r["org_role"] == "Site" for r in live.values())
    assert not db.crm_contracts.find_one({"account_id": {"$in": [PROSPECT, PARTNER]}})
    assert not db.crm_contacts.find_one({"_id": {"$in": [f"con_{PROSPECT}", f"con_{PARTNER}"]}})
    shared = db.crm_contacts.find_one({"_id": "con_00001"})["record"]
    assert [link["account_id"] for link in shared["accounts"]] == ["acc_00001"]


def test_every_sync_call_asks_for_customers_and_former_customers_only(db):
    crm = Recording()
    crm._data = _with_prospects()
    crm._accounts = {a["id"]: a for a in crm._data["accounts"]}
    _sync(db, crm)
    for obj in sync.OBJECTS:
        sync.reconcile_object(db, crm, obj)
    assert crm.types and set(crm.types) == {cache.KEPT_ACCOUNT_TYPES}


def test_the_cache_refuses_a_prospect_even_if_the_crm_sends_one(db):
    item = {"id": PROSPECT, "version": 3, "updated_at": None, "deleted": False,
            "record": {"id": PROSPECT, "display_name": "Prospect Example", "account_type": "Prospect", "org_role": "Other"}}
    assert cache.upsert(db, "account", item, "sync") == cache.NOT_KEPT
    assert db.crm_accounts.find_one({"_id": PROSPECT}) is None
    db.crm_accounts.insert_one({"_id": PROSPECT, "version": 1, "deleted": False, "record": {"account_type": "Customer"},
                                "account_id": PROSPECT})
    assert cache.upsert(db, "account", item, "sync") == cache.NOT_KEPT  # it was a customer, now a prospect
    tomb = db.crm_accounts.find_one({"_id": PROSPECT})
    assert tomb["deleted"] is True and tomb["record"] is None and tomb["version"] == 3


def test_an_account_that_becomes_a_prospect_is_removed_by_reconciliation_and_events(db, crm):
    _sync(db, crm)
    first, second = [a["id"] for a in crm._accounts.values()
                     if a["account_type"] == "Customer" and a["org_role"] not in ("Site",) and not any(
                         s.get("parent_id") == a["id"] for s in crm._accounts.values())][:2]
    crm._accounts[first]["account_type"] = "Prospect"
    crm._accounts[first]["version"] += 1
    sync.reconcile_object(db, crm, "account")
    assert db.crm_accounts.find_one({"_id": first})["deleted"] is True
    assert db.crm_accounts.find_one({"_id": second})["deleted"] is False
    crm._accounts[second]["account_type"] = "Prospect"  # the CRM announces the change: the filtered fetch finds nothing
    crm._accounts[second]["version"] += 1
    _inbox_event(db, event(second, crm._accounts[second]["version"]))
    inbox.run(db, crm)
    assert db.crm_accounts.find_one({"_id": second})["deleted"] is True


def test_migration_step_12_removes_prospects_cached_before_the_filter(db, crm):
    unfiltered = FakeCrmClient(data=_with_prospects())
    acting = integration()
    for obj in ("account", "contract", "contact"):  # what a CSP before contract 1.6.0 stored, prospects included
        for item in unfiltered.sync_page(acting, obj, limit=500)["items"]:
            db[cache.CACHE[obj]].update_one({"_id": item["id"]}, {"$set": {
                "version": item["version"], "deleted": False, "record": item["record"],
                "account_id": cache.account_of(obj, item["record"], item["id"])}}, upsert=True)
    assert db.crm_accounts.find_one({"_id": PROSPECT, "deleted": False})
    db.schema_migrations.delete_many({"_id": {"$gte": 12}})
    migrations.migrate(db)
    for aid in (PROSPECT, PARTNER):
        assert db.crm_accounts.find_one({"_id": aid})["record"] is None
        assert db.crm_contracts.find_one({"account_id": aid})["deleted"] is True
        assert db.crm_contacts.find_one({"_id": f"con_{aid}"})["record"] is None
    shared = db.crm_contacts.find_one({"_id": "con_00001"})
    assert shared["deleted"] is False and [a["account_id"] for a in shared["record"]["accounts"]] == ["acc_00001"]
    assert db.crm_accounts.find_one({"_id": FORMER, "deleted": False})
    assert cache.drop_not_kept(db) == {"accounts": 0, "records": 0, "contacts": 0}  # idempotent


def test_former_customers_are_not_scored_or_put_in_portfolios(db, user):
    crm = FakeCrmClient()
    bootstrap_fake_cache(db, crm)
    assert not db.health_current.find_one({"_id": FORMER, "scored": True})
    assert not db.crm_accounts.find_one({"_id": FORMER, **health.ELIGIBLE})
    assert not db.csm_assignments.find_one({"_id": FORMER, "primary_csm_id": {"$ne": None}})  # not imported
    crm.ownership["csm_assignment"] = "csp"
    lead = user("csu_vpcx")
    g = access.Grant(lead.id, "all", frozenset(), frozenset({"COMMERCIAL"}), {})
    acc = {"id": FORMER, "display_name": "Summit Insurance", "account_type": "Former Customer", "data_region": "US"}
    with pytest.raises(Invalid, match="Former customers"):
        assignments.change(db, crm, lead, g, acc, "csu_csm1", None, None, "history")
    found = customers.search(db, g, filters={"unassigned": "1"}, page=1)
    assert FORMER not in {i["id"] for i in found["items"]}
    found = customers.search(db, g, filters={"type": "Former Customer"})
    assert [i["id"] for i in found["items"]] == [FORMER] or FORMER in {i["id"] for i in found["items"]}
