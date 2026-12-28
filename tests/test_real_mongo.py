"""Guide Phase 10: the CSP against a real MongoDB server instead of the in-memory mock.

mongomock does not enforce everything a server does (validators, TTL indexes, operator corner cases). These
tests run the same flows on a real server. They need CSP_TEST_MONGODB_URI (CI starts a MongoDB service for
them; locally, see docs/phase-10/BACKUP_AND_RECOVERY.md) and skip without it. Each test uses its own
database and drops it afterwards.
"""
from __future__ import annotations

import os
import uuid
from datetime import timedelta

import pymongo
import pytest
from pymongo.errors import DuplicateKeyError, WriteError

import csp.db as csp_db
from csp import residency
from csp.access import grant_for
from csp.crm_client import make_client
from csp.db import utcnow
from csp.integration import cache, monitoring, worker
from csp.security import CurrentUser, can
from csp.services import reports, saved_views

from .conftest import app_for, csrf_of, make_platform, make_settings, make_tenant

URI = os.environ.get("CSP_TEST_MONGODB_URI")
pytestmark = [pytest.mark.real_mongo,
              pytest.mark.skipif(not URI, reason="CSP_TEST_MONGODB_URI is not set (no real MongoDB server)")]


@pytest.fixture
def rdb():
    client = pymongo.MongoClient(URI, tz_aware=True, serverSelectionTimeoutMS=3000)
    control = f"csp_ctl_{uuid.uuid4().hex[:10]}"
    platform = make_platform(client, mongodb_uri=URI, control_db_name=control)
    db = make_tenant(platform, name=f"Real Mongo {control[-6:]}")
    db.platform = platform  # for the web test below
    from csp.web.app import bootstrap_fake_cache
    bootstrap_fake_cache(db, make_client(make_settings()))
    yield db
    client.drop_database(db.name)
    client.drop_database(control)


def test_server_version_and_indexes(rdb):
    major = int(rdb.client.server_info()["version"].split(".")[0])
    assert major >= 7
    for coll, specs in csp_db.INDEXES.items():
        names = {tuple(ix["key"].items()) for ix in rdb[coll].list_indexes()}
        for keys, _ in specs:
            assert tuple(keys) in names, (coll, keys)


def test_ttl_indexes_exist_on_the_server(rdb):
    ttl = {ix["name"] for ix in rdb.survey_api_nonces.list_indexes() if "expireAfterSeconds" in ix}
    assert ttl


def test_validators_reject_bad_documents(rdb):
    if not csp_db.VALIDATORS:
        pytest.skip("no validators defined")
    coll = next(iter(csp_db.VALIDATORS))
    with pytest.raises(WriteError):
        rdb[coll].insert_one({"_id": "bad", "this": "document breaks the validator"})


def test_unique_saved_view_names_are_enforced_by_the_server(rdb):
    doc = {"owner_id": "csu_csm1", "target": "dashboard", "name": "Mine"}
    rdb.saved_views.insert_one({"_id": "v1", **doc})
    with pytest.raises(DuplicateKeyError):
        rdb.saved_views.insert_one({"_id": "v2", **doc})


def test_every_report_runs_on_the_server_for_every_role(rdb):
    crm = make_client(make_settings())
    f = reports.parse_filters({})
    for uid in ("csu_ceo", "csu_vpcx", "csu_csm1", "csu_ops1", "csu_sup1"):
        user = CurrentUser.from_doc(rdb.users.find_one({"_id": uid}))
        grant = grant_for(rdb, crm, user)
        reports.dashboard(rdb, user, grant, f)
        for rep in reports.REPORTS:
            if can(user, rep.permission):
                try:
                    reports.run(rdb, user, grant, rep.key, f)
                except reports.ReportDenied:
                    pass


def test_saved_views_and_defaults_on_the_server(rdb):
    user = CurrentUser.from_doc(rdb.users.find_one({"_id": "csu_csm1"}))
    v = saved_views.save(rdb, user, "dashboard", "EU", {"data_region": "eu-west-1"}, make_default=True)
    f, view = saved_views.filters_for(rdb, user, "dashboard", {})
    assert view["_id"] == v["_id"] and f["data_region"] == "eu-west-1"


def test_cache_upsert_is_idempotent_and_ignores_older_versions(rdb):
    acc = rdb.crm_accounts.find_one()
    item = {"id": acc["_id"], "version": acc["version"] + 1, "updated_at": None, "deleted": False,
            "record": {**acc["record"], "website": "https://example.test"}}
    assert cache.upsert(rdb, "account", item, "event") == "updated"
    assert cache.upsert(rdb, "account", item, "event") == "stale"
    assert cache.upsert(rdb, "account", {**item, "version": acc["version"]}, "event") == "stale"


def test_external_ids_are_unique_only_where_given_on_the_server(rdb):
    """V2 Phase 11 (CSP-D-190): the sparse unique index lets any number of records have no external id, refuses a
    repeated one, and an edit with an empty external id never stores a null that would collide."""
    from csp.access import Grant
    from csp.security import CurrentUser
    from csp.services import data_management as dm
    user = CurrentUser.from_doc(rdb.users.find_one({"_id": "csu_ops1"}))
    a = dm.Actor(rdb, user, Grant(user_id=user.id, scope="all", object_scopes={"account": "all", "contact": "all"}))
    s = dm.spec("tasks")
    acc = rdb.crm_accounts.find_one({"deleted": False, "record.account_type": "Customer"})["_id"]
    one = dm.create(a, s, {"account_id": acc, "title": "Real one"})
    two = dm.create(a, s, {"account_id": acc, "title": "Real two"})
    for t in (one, two):
        dm.update(a, s, t["_id"], {"title": t["title"] + " edited", "external_id": ""})
    assert rdb.tasks.count_documents({"external_id": {"$exists": True}, "_id": {"$in": [one["_id"], two["_id"]]}}) == 0
    dm.create(a, s, {"account_id": acc, "title": "Keyed", "external_id": "REAL-1"})
    with pytest.raises(dm.Conflict) as dup:
        dm.create(a, s, {"account_id": acc, "title": "Keyed again", "external_id": "REAL-1"})
    assert dup.value.code == "duplicate"


def test_residency_check_queries_work_on_the_server(rdb):
    result = residency.check(rdb, "eu-west-1")
    assert not result["ok"] and result["counts"]["crm_accounts"] > 0  # the dev database holds both regions


def test_worker_jobs_and_readiness_on_the_server(rdb):
    crm = make_client(make_settings())
    for name in worker.JOBS:
        job = worker.run_job(rdb, crm, name, force=True)
        assert job["last_status"] == "succeeded", (name, job.get("last_error"))
    assert monitoring.readiness(rdb, utcnow())["ok"]
    assert not monitoring.readiness(rdb, utcnow() + timedelta(days=2))["ok"]


def test_the_web_app_serves_from_the_server(rdb):
    from fastapi.testclient import TestClient
    app = app_for(rdb.platform, rdb, sync_cache=False)
    c = TestClient(app)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_ceo"})
    for path in ("/", "/reports", "/reports/portfolio", "/accounts", "/health", "/revenue", "/surveys"):
        assert c.get(path).status_code == 200, path
    assert c.get("/reports/portfolio/export?format=xlsx").status_code == 200
