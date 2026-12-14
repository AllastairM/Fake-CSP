"""Guide Phase 10: US and Ireland data residency (PRD 15.3; P1-AD-17).

Each regional cell (CSP_CELL_REGION) must store and process only its own region's customer data. These tests
build a cell from the fake CRM, which holds accounts in both regions, and check what lands in its database.
What they cannot show is the AWS side (stack placement, Atlas region, KMS); the release readiness report lists
that as not verified.
"""
from __future__ import annotations

import mongomock
import pytest

import csp.db as csp_db
from csp import residency, seed
from csp.config import ConfigError, validate
from csp.crm_client import make_client
from csp.crm_client.fake import FakeCrmClient
from csp.db import utcnow
from csp.integration import cache, receiver, worker
from csp.integration.cache import CACHE
from csp.services import health

from .conftest import TEST_SIGNING_KEY, make_settings
from .test_integration import SECRET, SETTINGS, event, signed


def _cell_db(region: str):
    residency.set_cell(region)
    db = mongomock.MongoClient(tz_aware=True)[f"cell_{region}"]
    csp_db.ensure_schema(db, real=False)
    seed.run(db, force=True)  # configuration only (models, users); it writes no account-scoped records
    csp_db._db = db
    from csp.web.app import bootstrap_fake_cache
    crm = make_client(make_settings())
    bootstrap_fake_cache(db, crm)
    return db, crm


@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
def test_a_cell_stores_only_its_own_regions_crm_records(region):
    db, _ = _cell_db(region)
    accounts = list(db.crm_accounts.find())
    assert accounts and {a["record"]["data_region"] for a in accounts} == {region}
    ids = {a["_id"] for a in accounts}
    for obj, coll in CACHE.items():
        if obj in ("account", "product", "user", "contact"):
            continue
        for d in db[coll].find({"deleted": False}):
            assert d["account_id"] in ids, (coll, d["_id"])
    for c in db.crm_contacts.find():
        links = {link["account_id"] for link in c["record"]["accounts"]}
        assert links and links <= ids  # links to the other region's accounts are dropped
    assert residency.check(db)["ok"]


def test_the_two_cells_split_the_crm_without_overlap_or_loss():
    us, _ = _cell_db("us-east-1")
    eu, _ = _cell_db("eu-west-1")
    total = len(FakeCrmClient()._data["accounts"])
    us_ids = {a["_id"] for a in us.crm_accounts.find()}
    eu_ids = {a["_id"] for a in eu.crm_accounts.find()}
    assert not us_ids & eu_ids and len(us_ids | eu_ids) == total


def test_csp_data_computed_in_a_cell_stays_in_region():
    db, crm = _cell_db("eu-west-1")
    health.run_daily(db, crm, utcnow)
    assert db.health_current.count_documents({}) > 0
    assert set(db.health_current.distinct("data_region")) == {"eu-west-1"}
    assert residency.check(db)["ok"]


def test_the_check_finds_a_planted_leak_and_the_worker_alerts():
    db, crm = _cell_db("eu-west-1")
    db.crm_subscriptions.insert_one({"_id": "sub_leak", "deleted": False, "account_id": "acc_us_only",
                                     "record": {"id": "sub_leak"}, "version": 1})
    db.health_scores.insert_one({"_id": "hs_leak", "account_id": "acc_00001", "data_region": "us-east-1"})
    result = residency.check(db)
    assert not result["ok"]
    assert result["counts"] == {"crm_subscriptions": 1, "health_scores": 1}
    worker.run_job(db, crm, "residency", force=True)
    alert = db.integration_alerts.find_one({"kind": "residency", "resolved": False})
    assert alert and "eu-west-1" in alert["detail"]
    assert db.meta.find_one({"_id": "residency_check"})["ok"] is False


def test_anonymous_survey_responses_are_not_findings():
    db, _ = _cell_db("eu-west-1")
    db.survey_responses.insert_one({"_id": "sr_anon", "account_id": None, "anonymity": "anonymous"})
    assert residency.check(db)["ok"]


def test_without_a_cell_everything_is_stored_and_the_check_says_so(db):
    assert residency.cell() is None
    assert residency.allows(db, "account", {"data_region": "eu-west-1"}, "acc_x")
    assert residency.check(db)["note"].startswith("No cell region")


def test_a_cell_refuses_records_of_unknown_accounts_until_the_account_syncs():
    db, _ = _cell_db("eu-west-1")
    item = {"id": "sub_new", "version": 1, "updated_at": None, "deleted": False,
            "record": {"id": "sub_new", "account_id": "acc_unknown"}}
    assert cache.upsert(db, "subscription", item, "event") == "other_region"
    assert db.crm_subscriptions.count_documents({"_id": "sub_new"}) == 0


def test_events_about_another_region_are_dropped_before_storage():
    db, _ = _cell_db("eu-west-1")
    ev = event("acc_00001", 9)  # data_region us-east-1
    headers, body = signed(ev)
    assert receiver.receive(db, SETTINGS, headers, body) == (200, {"ignored": "other_region"})
    assert db.event_inbox.count_documents({}) == 0
    eu = {**event("acc_eu", 9, n=2), "data_region": "eu-west-1"}
    headers, body = signed(eu, secret=SECRET)
    assert receiver.receive(db, SETTINGS, headers, body)[0] == 202


def test_bad_signatures_are_refused_before_the_region_is_looked_at():
    db, _ = _cell_db("eu-west-1")
    headers, body = signed(event("acc_00001", 9), secret="wrong")
    assert receiver.receive(db, SETTINGS, headers, body)[0] == 401


@pytest.mark.parametrize("kw, message", [
    ({"cell_region": "ap-south-1"}, "CSP_CELL_REGION must be one of"),
    ({"cell_region": "eu-west-1", "aws_region": "us-east-1"}, "must be stored and processed in its own region"),
])
def test_config_refuses_a_wrong_cell(kw, message):
    with pytest.raises(ConfigError, match=message):
        validate(make_settings(**kw))


def test_production_requires_a_cell():
    s = make_settings(env="production", auth_mode="google", google_client_id="x", google_client_secret="y",
                      mongodb_uri="mongodb://db", seed_on_start=False, allow_synthetic=False, crm_mode="http",
                      crm_base_url="https://crm", crm_service_key="k", crm_assertion_key=TEST_SIGNING_KEY,
                      crm_event_secret="s", demo_activities=False)
    with pytest.raises(ConfigError, match="CSP_CELL_REGION"):
        validate(s)
