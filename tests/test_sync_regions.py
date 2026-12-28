"""CSP-D-125 (contract 1.4.0): a regional cell's CRM batch sync asks only for its own region.

The fake CRM imitates Fake-CRM's region filter (its T-31): records of the region only, contacts' links trimmed to
it, accounts that left the region sent once more with their new region, cursors bound to their region. The cache's
own residency filter stays as a safety net and is covered by test_residency.py.
"""
from __future__ import annotations

from datetime import timedelta

import mongomock
import pytest

import csp.db as csp_db
from csp import residency
from csp.crm_client.fake import FakeCrmClient
from csp.db import migrations, utcnow
from csp.integration import inbox, sync
from csp.integration.cache import CACHE

from .test_integration import SETTINGS as EVENT_SETTINGS
from .test_integration import event, signed


class Recording(FakeCrmClient):
    """The fake CRM, noting the region of every sync call."""

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, str, str | None]] = []
        self.types: list[tuple[str, ...] | None] = []  # contract 1.6.0: the account types of every call

    def sync_page(self, acting, obj, updated_since=None, cursor=None, ids=None, limit=200, region=None,
                  account_types=None):
        self.calls.append(("page" if not ids else "ids_fetch", obj, region))
        self.types.append(account_types)
        return super().sync_page(acting, obj, updated_since, cursor, ids, limit, region, account_types)

    def sync_ids(self, acting, obj, cursor=None, limit=1000, region=None, account_types=None):
        self.calls.append(("ids", obj, region))
        self.types.append(account_types)
        return super().sync_ids(acting, obj, cursor, limit, region, account_types)


def _cell(region: str | None):
    residency.set_cell(region)
    db = mongomock.MongoClient(tz_aware=True)[f"cell_{region or 'none'}"]
    csp_db.ensure_schema(db, real=False)
    return db, Recording()


def _live(db, obj: str) -> set[str]:
    return {d["_id"] for d in db[CACHE[obj]].find({"deleted": False})}


@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
def test_a_cell_asks_the_crm_for_its_region_only(region):
    db, crm = _cell(region)
    out = sync.sync_all(db, crm, "w")
    assert set(out.values()) == {"succeeded"}
    assert crm.calls and {r for _, _, r in crm.calls} == {region}
    runs = list(db.sync_runs.find({"kind": "sync"}))
    assert all(r["region"] == region and r["other_region"] == 0 and r["account_unknown"] == 0 for r in runs)
    here = {a["id"] for a in crm._data["accounts"] if a["data_region"] == region}
    assert _live(db, "account") == here
    assert all(cp["region"] == region for cp in db.sync_checkpoints.find())
    assert residency.check(db)["ok"]
    for obj in sync.OBJECTS:  # the region's id list and the cache agree: no drift
        run = sync.reconcile_object(db, crm, obj)
        assert run["status"] == "succeeded" and run["reconcile"]["drift_pct"] == 0, obj
    assert {r for kind, _, r in crm.calls if kind == "ids"} == {region}
    assert not db.integration_alerts.find_one()


def test_the_two_cells_split_the_crm_and_share_only_the_global_records():
    us, us_crm = _cell("us-east-1")
    sync.sync_all(us, us_crm, "w")
    eu, eu_crm = _cell("eu-west-1")
    sync.sync_all(eu, eu_crm, "w")
    assert not _live(us, "account") & _live(eu, "account")
    assert len(_live(us, "account") | _live(eu, "account")) == len(FakeCrmClient()._data["accounts"])
    assert not _live(us, "subscription") & _live(eu, "subscription")
    for obj in ("product", "user"):
        assert _live(us, obj) == _live(eu, obj) and _live(us, obj)


def test_without_a_cell_sync_asks_for_every_region():
    db, crm = _cell(None)
    sync.sync_all(db, crm, "w", objects=("account", "subscription"))
    assert {r for _, _, r in crm.calls} == {None}
    assert len(_live(db, "account")) == len(crm._data["accounts"])
    assert db.sync_checkpoints.find_one({"_id": "account"})["region"] is None


def test_an_account_that_leaves_the_cell_is_dropped_and_reconciliation_removes_its_records():
    db, crm = _cell("eu-west-1")
    eu = [a["id"] for a in crm._data["accounts"] if a["data_region"] == "eu-west-1"]
    contact = next(c for c in crm._data["contacts"] if [link["account_id"] for link in c["accounts"]] == [eu[0]])
    contact["accounts"].append({"account_id": eu[1], "stakeholder_role": None, "is_primary": False})
    only_here = next(c for c in crm._data["contacts"] if c is not contact
                     and [link["account_id"] for link in c["accounts"]] == [eu[0]])
    sync.sync_all(db, crm, "w")
    acc_id = eu[0]
    subs = {s["_id"] for s in db.crm_subscriptions.find({"account_id": acc_id, "deleted": False})}
    assert subs
    crm.move_account(acc_id, "us-east-1")

    run = sync.sync_object(db, crm, "account", "w")  # the page sends it once more, with its new region
    assert run["status"] == "succeeded" and run["other_region"] == 1
    gone = db.crm_accounts.find_one({"_id": acc_id})
    assert gone["deleted"] is True and gone["record"] is None
    assert db.residency_foreign_accounts.find_one({"_id": acc_id})["region"] == "us-east-1"
    kept = db.crm_contacts.find_one({"_id": contact["id"]})
    assert [link["account_id"] for link in kept["record"]["accounts"]] == [eu[1]]  # trimmed as the CRM now does
    assert kept["deleted"] is False

    # its subscriptions did not change, so no page sends them: the region's id list no longer has them
    rec = sync.reconcile_object(db, crm, "subscription", "w")["reconcile"]
    assert rec["extra_in_cache"] == len(subs) and rec["other_region"] == 0
    assert not _live(db, "subscription") & subs
    sync.reconcile_all(db, crm, "w")
    assert residency.check(db)["ok"]
    assert db.crm_contacts.find_one({"_id": only_here["id"]})["deleted"] is True  # no link to this region left
    assert db.crm_contacts.find_one({"_id": contact["id"]})["deleted"] is False
    assert {r for _, _, r in crm.calls} == {"eu-west-1"}


def test_an_account_that_moves_back_is_restored_by_sync_and_reconciliation():
    db, crm = _cell("eu-west-1")
    sync.sync_all(db, crm, "w")
    acc_id = db.crm_subscriptions.find_one({"deleted": False})["account_id"]
    subs = {s["_id"] for s in db.crm_subscriptions.find({"account_id": acc_id, "deleted": False})}
    crm.move_account(acc_id, "us-east-1")
    sync.sync_all(db, crm, "w")
    sync.reconcile_all(db, crm, "w")
    assert acc_id not in _live(db, "account") and not _live(db, "subscription") & subs

    crm.move_account(acc_id, "eu-west-1")
    assert sync.sync_object(db, crm, "account", "w")["updated"] == 1  # newer than the tombstone it replaces
    assert acc_id in _live(db, "account")
    assert db.residency_foreign_accounts.find_one({"_id": acc_id}) is None
    # the subscriptions held as tombstones are listed by the region again, so the reconcile fetches them
    run = sync.reconcile_object(db, crm, "subscription", "w")
    assert run["reconcile"]["repaired"] == len(subs)
    assert subs <= _live(db, "subscription")
    again = sync.reconcile_object(db, crm, "subscription", "w")
    assert again["reconcile"]["drift_pct"] == 0
    assert residency.check(db)["ok"]


def test_the_reconciliation_fetch_asks_for_the_cells_region():
    db, crm = _cell("us-east-1")
    sync.sync_all(db, crm, "w", objects=("account", "renewal"))
    sample = list(db.crm_renewals.find({}, {"_id": 1}).limit(3))
    db.crm_renewals.delete_many({"_id": {"$in": [d["_id"] for d in sample]}})
    crm.calls.clear()
    rec = sync.reconcile_object(db, crm, "renewal", "w")["reconcile"]
    assert rec["missing_or_older"] == 3 and rec["repaired"] == 3
    assert ("ids", "renewal", "us-east-1") in crm.calls and ("ids_fetch", "renewal", "us-east-1") in crm.calls
    assert {r for _, _, r in crm.calls} == {"us-east-1"}


# ---- checkpoints: a CRM cursor is bound to its region ------------------------------------------------------

def _checkpoint(db, **fields):
    db.sync_checkpoints.insert_one({"_id": "account", "watermark": None, "cursor": None, "pass_since": None,
                                    "lease_owner": None, "lease_expires_at": None, **fields})


def test_a_checkpoint_from_before_the_region_filter_keeps_its_watermark_and_drops_its_cursor(monkeypatch):
    monkeypatch.setattr(sync, "PAGE_SIZE", 5)
    db, crm = _cell("eu-west-1")
    watermark = "2026-01-01T00:00:00.000Z"
    _checkpoint(db, watermark=watermark, cursor="10", pass_since=watermark)  # no region: every region
    run = sync.sync_object(db, crm, "account", "w")
    assert run["status"] == "succeeded" and run["resumed_from_cursor"] is False
    assert run["updated_since"] == sync._iso(sync._parse(watermark) - sync.OVERLAP)  # still covers this region
    cp = db.sync_checkpoints.find_one({"_id": "account"})
    assert cp["region"] == "eu-west-1" and cp["cursor"] is None and cp["watermark"] != watermark


def test_a_checkpoint_of_another_region_starts_a_full_pass():
    db, crm = _cell("eu-west-1")
    _checkpoint(db, watermark="2099-01-01T00:00:00.000Z", cursor="us-east-1:5", region="us-east-1")
    run = sync.sync_object(db, crm, "account", "w")
    assert run["status"] == "succeeded" and run["updated_since"] is None and not run["resumed_from_cursor"]
    assert _live(db, "account") == {a["id"] for a in crm._data["accounts"] if a["data_region"] == "eu-west-1"}


def test_a_cursor_of_the_same_region_resumes_and_one_the_crm_refuses_restarts_the_pass(monkeypatch):
    monkeypatch.setattr(sync, "PAGE_SIZE", 5)
    db, crm = _cell("eu-west-1")
    _checkpoint(db, cursor="eu-west-1:5", region="eu-west-1")
    run = sync.sync_object(db, crm, "account", "w")
    assert run["status"] == "succeeded" and run["resumed_from_cursor"] is True
    db.sync_checkpoints.update_one({"_id": "account"}, {"$set": {"cursor": "5", "watermark": None}})
    run = sync.sync_object(db, crm, "account", "w")  # the CRM refuses a cursor made without a region
    assert run["status"] == "succeeded"
    assert db.sync_checkpoints.find_one({"_id": "account"})["cursor"] is None


def test_a_paused_pass_saves_the_region_with_its_cursor(monkeypatch):
    monkeypatch.setattr(sync, "PAGE_SIZE", 5)
    db, crm = _cell("us-east-1")
    run = sync.sync_object(db, crm, "account", "w", max_pages=1)
    assert run["status"] == "paused"
    cp = db.sync_checkpoints.find_one({"_id": "account"})
    assert cp["cursor"].startswith("us-east-1|Customer,Former Customer:") and cp["region"] == "us-east-1"


def test_migration_step_records_that_old_checkpoints_cover_every_region():
    db = mongomock.MongoClient(tz_aware=True)["mig"]
    migrations.migrate(db, target=3)
    db.sync_checkpoints.insert_many([{"_id": "account", "cursor": "10"}, {"_id": "contact", "region": "eu-west-1"}])
    assert migrations.migrate(db, target=4) == [4]
    assert db.sync_checkpoints.find_one({"_id": "account"})["region"] is None
    assert db.sync_checkpoints.find_one({"_id": "contact"})["region"] == "eu-west-1"
    assert migrations.migrate(db, target=4) == []


# ---- the other sync reads -----------------------------------------------------------------------------------

def test_an_event_fetch_in_a_cell_asks_for_its_region(monkeypatch):
    from csp.integration import receiver
    db, crm = _cell("eu-west-1")
    sync.sync_object(db, crm, "account", "w")
    acc = next(a for a in crm._data["accounts"] if a["data_region"] == "eu-west-1")
    crm.calls.clear()
    ev = event(acc["id"], acc["version"] + 1)
    ev["data_region"] = "eu-west-1"
    headers, body = signed(ev)
    assert receiver.receive(db, EVENT_SETTINGS, headers, body)[0] == 202
    acc["version"] += 1
    acc["updated_at"] = (utcnow() + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    assert inbox.run(db, crm) == {"processed": 1}
    assert crm.calls == [("ids_fetch", "account", "eu-west-1")]


def test_the_migration_reads_ask_for_the_cells_region(db):
    from csp.services import health
    crm = Recording()
    residency.set_cell("us-east-1")
    health.import_legacy(db, crm, None)
    assert crm.calls and {r for _, _, r in crm.calls} == {"us-east-1"}
    us = {a["id"] for a in crm._data["accounts"] if a["data_region"] == "us-east-1"}
    assert set(db.health_legacy_history.distinct("account_id")) <= us


def test_an_edge_sent_for_its_parent_is_another_regions_not_an_unknown_account():
    from csp.integration import cache
    db, crm = _cell("us-east-1")
    sync.sync_object(db, crm, "account", "w")
    us = next(a["id"] for a in crm._data["accounts"] if a["data_region"] == "us-east-1")
    edge = {"id": "hie_cross", "parent_id": us, "child_id": "acc_in_ireland", "type": "Site",
            "effective_from": None, "effective_to": None, "version": 1, "updated_at": None}
    item = {"id": edge["id"], "version": 1, "updated_at": None, "deleted": False, "record": edge}
    assert cache.upsert(db, "hierarchy_edge", item, "sync") == "other_region"
    orphan = {**item, "id": "hie_orphan", "record": {**edge, "id": "hie_orphan", "parent_id": "acc_nowhere"}}
    assert cache.upsert(db, "hierarchy_edge", orphan, "sync") == "account_unknown"  # still drift if accounts fail
    assert db.crm_hierarchy_edges.count_documents({}) == 0
