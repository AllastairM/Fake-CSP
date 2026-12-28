"""V2 Phase 2: moving a V1 database into a V2 tenant (migration plan §4-§9, guide Phase 2 gate).

The sources are synthetic V1 baselines built by `scripts/v1_baseline.py` the way V1 built its data (a V1 without a
cell holding both regions, two V1 regional cells, and `synthetic_volume` output), each built once and cloned.
"""
from __future__ import annotations

import base64
import copy
import json
import sys
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import mongomock
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from csp.db import INDEXES, as_utc, utcnow
from csp.migration import plan, reconcile, v1
from csp.migration.v1 import MigrationRefused
from csp.tenancy.provider import TenantUnavailable

from .conftest import app_for, csrf_of, make_platform, make_settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import v1_baseline  # noqa: E402

CRM = {"mode": "fake", "fixture": "default"}
US, EU = v1_baseline.US, v1_baseline.EU
_BUILT: dict[str, tuple[dict, dict]] = {}


def _baseline(kind: str) -> tuple[dict, dict]:
    if kind not in _BUILT:
        db = mongomock.MongoClient(tz_aware=True)[f"csp_v1_baseline_{kind}_test"]
        cell = {"eu": "eu-west-1", "us": "us-east-1"}.get(kind)
        result = v1_baseline.build(db, cell=cell, factor=3 if kind == "volume" else 0)
        assert set(result["steps"].values()) == {"ok"}
        _BUILT[kind] = ({c: list(db[c].find()) for c in db.list_collection_names()}, result)
    return _BUILT[kind]


def source(client, kind: str = "mixed"):
    """A fresh copy of a frozen V1 baseline in `client`."""
    docs, _ = _baseline(kind)
    db = client[f"csp_v1_{kind}_baseline_test"]
    for coll, rows in docs.items():
        if rows:
            db[coll].insert_many(copy.deepcopy(rows))
        else:
            db.create_collection(coll)
    return db


@pytest.fixture
def client():
    return mongomock.MongoClient(tz_aware=True)


@pytest.fixture
def plat(client):
    return make_platform(client)


def migrate(plat, src, **kw):
    kw.setdefault("tenant_name", "Migrated Co")
    kw.setdefault("home_region", "us-east-1")
    kw.setdefault("crm", CRM)
    report = v1.run(plat, src, **kw)
    return report, plat.control.db.migration_jobs.find_one({"source.db": src.name, "status": {"$ne": "rolled_back"}})


def failing(report) -> list[str]:
    return [c["name"] for c in report["checks"] if not c["ok"]]


def targets(plat, job) -> dict:
    tenant = plat.control.tenant(job["tenant_id"])
    return {r: plat.provider.client("default")[route["db_name"]] for r, route in tenant["regions"].items()}


def region_accounts(src, region: str) -> set[str]:
    return {a["_id"] for a in src.crm_accounts.find({"record.data_region": region})}


# ---- the plan -------------------------------------------------------------------------------------------------------

def test_the_plan_covers_every_v1_collection_and_every_queue_is_frozen(client):
    assert not plan.check_plan(list(INDEXES))
    assert not plan.check_plan(source(client).list_collection_names())
    assert {p for p, _, _ in plan.PLAN.values()} <= {plan.ACCOUNT, plan.EVERY, plan.HOME, plan.SPLIT,
                                                     plan.REBUILD, plan.DROP}
    drained = {c for c, (_, action, _) in plan.PLAN.items() if action == "drain"}
    assert drained == {"crm_outbox", "email_outbox", "event_inbox", "health_queue", "intelligence_queue",
                       "work_items", "workflow_events"}  # migration plan §5 copy+drain


# ---- split by region (a V1 without a cell) -------------------------------------------------------------------------

def test_a_v1_without_a_cell_is_split_by_each_accounts_region(plat, client):
    src = source(client)
    before = v1.fingerprint(src)
    report, job = migrate(plat, src)
    assert report["ok"], failing(report)
    dbs = targets(plat, job)
    us, eu = dbs["us-east-1"], dbs["eu-west-1"]
    eu_ids, us_ids = region_accounts(src, "eu-west-1"), region_accounts(src, "us-east-1")
    assert {a["_id"] for a in eu.crm_accounts.find()} == eu_ids and EU in eu_ids
    assert {a["_id"] for a in us.crm_accounts.find()} == us_ids and US in us_ids
    for coll in ("tasks", "playbook_executions", "success_plans", "csqls", "activities", "health_scores",
                 "renewal_assessments", "intelligence_corrections", "csm_assignment_history"):
        assert {d["account_id"] for d in eu[coll].find()} <= eu_ids, coll
        assert {d["account_id"] for d in us[coll].find()} <= us_ids, coll
    assert eu.tasks.count_documents({"account_id": EU}) == src.tasks.count_documents({"account_id": EU}) > 0
    # contacts: one copy per region of their accounts, links trimmed to that region
    for c in eu.crm_contacts.find():
        assert {link["account_id"] for link in c["record"]["accounts"]} <= eu_ids
    # configuration and people in every region (CSP-D-113, CSP-D-116); people get memberships (CSP-D-114)
    for db in (us, eu):
        assert db.surveys.count_documents({}) == src.surveys.count_documents({})
        assert db.playbook_versions.count_documents({}) == src.playbook_versions.count_documents({})
        assert {u["_id"] for u in db.users.find()} == {u["_id"] for u in src.users.find()}
        assert all(u.get("platform_user_id") for u in db.users.find())
    assert len(plat.control.members(job["tenant_id"])) == src.users.count_documents({})
    # D-06: a fully anonymous response goes to the tenant home region
    anon = src.survey_responses.find_one({"account_id": None, "distribution_id": None})
    if anon:
        assert us.survey_responses.find_one({"_id": anon["_id"]}) and not eu.survey_responses.find_one(
            {"_id": anon["_id"]})
    # the audit trail stays whole in the home region
    assert us.audit_log.count_documents({}) == src.audit_log.count_documents({}) and not eu.audit_log.count_documents(
        {})
    # dropped, rebuilt and transformed (plan §5)
    for db in (us, eu):
        assert not db.survey_apps.find_one({"demo": True}) and db.survey_apps.count_documents({}) == 1
        assert {m["_id"] for m in db.meta.find()} >= {"tenant", "crm_connection", "seed", "crm_ownership"}
        assert not db.meta.find_one({"_id": {"$in": ["survey_inapp_demo", "v1_baseline", "residency_check"]}})
        assert not db.access_grants.count_documents({}) and not db.crm_users.count_documents({})
        assert not db.survey_api_nonces.count_documents({})
        assert not db.jobs.find_one({"lease_owner": {"$ne": None}})
    assert {d["_id"] for d in us.residency_foreign_accounts.find()} == eu_ids
    assert all(set(d) == {"_id", "region"} for d in us.residency_foreign_accounts.find())  # ids and a region only
    # the tenant waits in `provisioning` until the switch; the source was never written
    assert plat.control.tenant(job["tenant_id"])["status"] == "provisioning" and job["status"] == "reconciled"
    assert v1.fingerprint(src) == before


def test_synthetic_volume_output_migrates_and_reconciles(plat, client):
    src = source(client, "volume")
    report, job = migrate(plat, src)
    assert report["ok"], failing(report)
    dbs = targets(plat, job)
    assert sum(db.crm_accounts.count_documents({}) for db in dbs.values()) == src.crm_accounts.count_documents({})
    assert src.crm_accounts.count_documents({"_id": {"$regex": "_s3$"}}) > 0
    assert sum(db.health_scores.count_documents({}) for db in dbs.values()) == src.health_scores.count_documents({})


# ---- resumable and idempotent ---------------------------------------------------------------------------------------

def test_a_rerun_copies_nothing_new_and_reuses_the_tenant(plat, client):
    src = source(client)
    report, job = migrate(plat, src)
    assert report["ok"]
    again = v1.start(plat, src, tenant_name="Migrated Co", home_region="us-east-1", crm=CRM)
    assert again["_id"] == job["_id"] and plat.control.db.tenants.count_documents({}) == 1
    plat.control.db.migration_jobs.update_one({"_id": job["_id"]}, {"$set": {"collections": {}, "status": "copying"}})
    rerun = v1.copy(plat, src, job["_id"])
    assert rerun["status"] == "copied"
    assert sum(s.get("copied", 0) for s in rerun["collections"].values()) == 0
    assert sum(s.get("skipped", 0) for s in rerun["collections"].values()) > 1000
    assert reconcile.run(plat, src, job["_id"])["ok"]


def test_an_interrupted_copy_resumes_where_it_stopped(plat, client, monkeypatch):
    src = source(client)
    total = src.health_scores.count_documents({})
    assert total > 20
    job = v1.start(plat, src, tenant_name="Migrated Co", home_region="us-east-1", crm=CRM)
    monkeypatch.setattr(v1, "BATCH", 5)
    real = v1.Router.transform
    seen = {"n": 0}

    def killed(self, coll, doc, region):
        if coll == "health_scores":
            seen["n"] += 1
            if seen["n"] == 13:
                raise RuntimeError("worker stopped")
        return real(self, coll, doc, region)

    monkeypatch.setattr(v1.Router, "transform", killed)
    with pytest.raises(RuntimeError):
        v1.copy(plat, src, job["_id"])
    state = v1.job(plat, job["_id"])
    assert state["status"] == "copying" and not (state["collections"].get("health_scores") or {}).get("done")
    assert any(s["done"] for s in state["collections"].values())
    partial = sum(db.health_scores.count_documents({}) for db in targets(plat, job).values())
    assert 0 < partial < total
    monkeypatch.setattr(v1.Router, "transform", real)
    assert v1.start(plat, src, tenant_name="Migrated Co", home_region="us-east-1", crm=CRM)["_id"] == job["_id"]
    resumed = v1.copy(plat, src, job["_id"])
    stats = resumed["collections"]["health_scores"]
    assert stats["skipped"] == partial and stats["copied"] == total - partial
    assert reconcile.run(plat, src, job["_id"])["ok"]


# ---- what the migration refuses ------------------------------------------------------------------------------------

def test_the_freeze_is_required_but_delayed_work_may_wait(plat, client):
    src = source(client)
    src.event_inbox.insert_one({"_id": "evt_pending", "status": "received", "account_id": US})
    with pytest.raises(MigrationRefused, match="not frozen"):
        v1.start(plat, src, tenant_name="Migrated Co", home_region="us-east-1", crm=CRM)
    src.event_inbox.delete_one({"_id": "evt_pending"})
    src.jobs.update_one({}, {"$set": {"lease_owner": "v1-worker", "lease_expires_at": utcnow() + timedelta(minutes=5)}})
    with pytest.raises(MigrationRefused, match="jobs 1"):
        v1.start(plat, src, tenant_name="Migrated Co", home_region="us-east-1", crm=CRM)
    src.jobs.update_many({}, {"$set": {"lease_owner": None, "lease_expires_at": None}})
    src.work_items.insert_one({"_id": "wrk_later", "kind": "playbook.step", "status": "queued", "account_id": EU,
                               "run_after": utcnow() + timedelta(days=3), "lease_owner": None, "args": {}, "ref": {}})
    report, job = migrate(plat, src)
    assert report["ok"], failing(report)
    later = targets(plat, job)["eu-west-1"].work_items.find_one({"_id": "wrk_later"})
    assert later and later["status"] == "queued"  # D-08: delayed work is copied, in its account's region


def test_it_refuses_a_v2_database_and_collections_the_plan_does_not_cover(plat, client):
    src = source(client)
    src.mystery.insert_one({"_id": "x"})
    with pytest.raises(MigrationRefused, match="does not cover: mystery"):
        v1.start(plat, src, tenant_name="Migrated Co", home_region="us-east-1", crm=CRM)
    src.drop_collection("mystery")
    src.meta.insert_one({"_id": "tenant", "tenant_id": "tnt_x"})
    with pytest.raises(MigrationRefused, match="already a V2"):
        v1.start(plat, src, tenant_name="Migrated Co", home_region="us-east-1", crm=CRM)
    assert not plat.control.db.tenants.count_documents({})


def test_a_record_without_a_known_account_blocks_the_switch(plat, client):
    src = source(client)
    src.activities.insert_one({"_id": "act_orphan", "account_id": "acc_99999", "kind": "note"})
    report, job = migrate(plat, src)
    assert not report["ok"] and "copy_complete" in failing(report)
    assert job["unroutable"]["activities"] == {"count": 1, "ids": ["act_orphan"]}
    assert not any(db.activities.find_one({"_id": "act_orphan"}) for db in targets(plat, job).values())
    with pytest.raises(MigrationRefused, match="Reconcile first"):
        v1.switch(plat, src, job["_id"])
    assert plat.control.tenant(job["tenant_id"])["status"] == "provisioning"


def test_reconciliation_finds_changed_missing_misplaced_records_and_a_changed_source(plat, client):
    src = source(client)
    report, job = migrate(plat, src)
    assert report["ok"]
    dbs = targets(plat, job)
    us, eu = dbs["us-east-1"], dbs["eu-west-1"]
    us.tasks.update_one({"account_id": US}, {"$set": {"title": "Changed in V2"}})
    gone = eu.health_scores.find_one({"account_id": EU})
    eu.health_scores.delete_one({"_id": gone["_id"]})
    us.success_plans.insert_one({**eu.success_plans.find_one({"account_id": EU}), "_id": "spl_misplaced"})
    bad = reconcile.run(plat, src, job["_id"])
    assert {"content_hashes", "record_ids", "counts_per_account", "residency"} <= set(failing(bad))
    assert EU in next(c for c in bad["checks"] if c["name"] == "counts_per_account")["differing"]
    assert v1.job(plat, job["_id"])["status"] == "reconcile_failed"
    with pytest.raises(MigrationRefused):
        v1.switch(plat, src, job["_id"])
    src.activities.insert_one({"_id": "act_after_freeze", "account_id": US})
    assert "source_unchanged" in failing(reconcile.run(plat, src, job["_id"]))


def test_the_migration_job_keeps_no_business_data(plat, client):
    src = source(client)
    report, job = migrate(plat, src)
    assert next(c for c in report["checks"] if c["name"] == "business_totals")["figures"]["arr_usd"] > 0
    stored = json.dumps(v1.job(plat, job["_id"]), default=str)
    assert "arr_usd" not in stored and "figures" not in stored
    for account in src.crm_accounts.find().limit(20):
        assert account["record"]["display_name"] not in stored
    assert set(plat.control.db.list_collection_names()) <= {"tenants", "platform_users", "tenant_memberships",
                                                            "platform_audit", "migration_jobs", "api_keys"}


# ---- after the switch: V1 links, in-app apps and CRM idempotency ----------------------------------------------------

def _inapp_request(c, path, key_b64, app_id, payload):
    raw = base64.urlsafe_b64decode(key_b64 + "=" * (-len(key_b64) % 4))
    key = Ed25519PrivateKey.from_private_bytes(raw)
    body = json.dumps(payload).encode()
    ts = str(int(utcnow().timestamp()))
    sig = base64.urlsafe_b64encode(key.sign(ts.encode() + b"." + body)).rstrip(b"=").decode()
    return c.post(path, content=body, headers={"X-CSP-App": app_id, "X-CSP-Timestamp": ts, "X-CSP-Signature": sig,
                                               "Content-Type": "application/json"})


def test_after_the_switch_v1_links_inapp_apps_and_crm_idempotency_keep_working(plat, client):
    from csp.integration import outbox, receiver
    from csp.web.app import create_app
    src = source(client)
    _, built = _baseline("mixed")
    report, job = migrate(plat, src)
    assert report["ok"]
    switched = v1.switch(plat, src, job["_id"])
    tid = job["tenant_id"]
    tenant = plat.control.tenant(tid)
    assert switched["status"] == "switched" and tenant["status"] == "active"
    last = max(as_utc(d["expires_at"]) for d in src.survey_distributions.find({"expires_at": {"$ne": None}}))
    assert as_utc(tenant["legacy_links_until"]) == last  # D-07
    dbs = targets(plat, job)
    us, eu = dbs["us-east-1"], dbs["eu-west-1"]
    c = TestClient(create_app(make_settings(legacy_tenant_id=tid), platform=plat))

    # survey links V1 emailed: the bare path and the tenant path, for both regions and the "anyone" link
    for name, token in built["links"].items():
        assert c.get(f"/s/{token}").status_code == 200, name
        assert c.get(f"/t/{tid}/s/{token}").status_code == 200, name
    before = eu.survey_responses.count_documents({"account_id": EU})
    r = c.post(f"/s/{built['links'][EU]}", data={"a_q1": "5"})
    assert r.status_code == 200 and "Thank you" in r.text
    assert eu.survey_responses.count_documents({"account_id": EU}) == before + 1
    assert not us.survey_responses.find_one({"account_id": EU})

    # the registered in-app application, with the key its owner kept, on the old and the tenant path
    app_id, key = built["inapp"]["app_id"], built["inapp"]["private_key"]
    contact = eu.crm_contacts.find_one({"record.accounts.account_id": EU, "deleted": False})
    payload = {"account_id": EU, "contact_id": contact["_id"], "context": "ticket_closed"}
    r = _inapp_request(c, "/api/inapp/v1/survey", key, app_id, payload)
    assert r.status_code == 200, r.text
    survey = r.json()["survey"]
    assert survey and f"/t/{tid}/s/" in survey["url"]
    url = urlsplit(survey["url"])
    assert c.get(f"{url.path}?{url.query}").status_code == 200  # the embed link, served from the EU database
    assert _inapp_request(c, f"/api/inapp/v1/t/{tid}/survey", key, app_id, {**payload, "context": "nothing"}
                          ).status_code == 200
    assert _inapp_request(c, f"/api/inapp/v1/t/{tid}/survey", key, "sap_unknown", payload).status_code == 401

    # CRM idempotency: a write V1 already sent keeps its key; projection versions continue; a redelivered event
    # is recognised
    sent = us.crm_outbox.find_one({"status": "sent"})
    count = us.crm_outbox.count_documents({})
    again = outbox._queue(us, None, sent["kind"], sent["account_id"], sent["body"], sent["idempotency_key"])
    assert again["_id"] == sent["_id"] and us.crm_outbox.count_documents({}) == count
    for pv in src.projection_versions.find():
        kind, ref = pv["_id"].split(":", 1)
        aid = ref
        if kind == "survey_result":  # V2 Phase 10: keyed by the invitation or response, which names the account
            owner = src.survey_distributions.find_one({"_id": ref}) or src.survey_responses.find_one({"_id": ref})
            aid = owner["account_id"]
        db = eu if kind != "survey" and aid in region_accounts(src, "eu-west-1") else us
        assert outbox._next_version(db, kind, ref) == pv["seq"] + 1
    ev = src.event_inbox.find_one()
    home = us if ev["account_id"] in region_accounts(src, "us-east-1") else eu
    body = json.dumps({"id": ev["_id"], "type": "account.updated", "occurred_at": "2026-12-09T14:05:00Z",
                       "source": "fake-crm", "schema_version": "1.0",
                       "record": {"object": "account", "id": ev["account_id"], "account_id": ev["account_id"],
                                  "version": 1}, "changed_fields": ["website"],
                       "data_region": ev.get("data_region"), "synthetic": True}).encode()
    ts = str(int(utcnow().timestamp()))
    secret = v1_baseline.EVENT_SECRET
    settings = type("S", (), {"crm_event_secret": secret, "crm_event_secret_previous": None})()
    status, out = receiver.receive(home, settings, {"x-crm-event-id": ev["_id"], "x-crm-timestamp": ts,
                                                    "x-crm-signature": receiver.sign(secret, ts, body)}, body)
    assert (status, out) == (200, {"duplicate": True})

    # D-07: once the last V1 link has expired the bare path stops; the tenant path does not
    plat.control.db.tenants.update_one({"_id": tid}, {"$set": {"legacy_links_until": utcnow() - timedelta(days=1)}})
    assert c.get(f"/s/{built['links'][US]}").status_code == 404
    assert c.get(f"/t/{tid}/s/{built['links'][US]}").status_code == 200


# ---- rollback (plan §9) ---------------------------------------------------------------------------------------------

def test_rollback_before_the_switch_discards_the_tenant_and_v1_resumes(plat, client):
    src = source(client)
    before = v1.fingerprint(src)
    report, job = migrate(plat, src)
    assert report["ok"]
    names = {route["db_name"] for route in plat.control.tenant(job["tenant_id"])["regions"].values()}
    assert names <= set(client.list_database_names())
    assert v1.rollback(plat, job["_id"]) == {"status": "rolled_back"}
    tenant = plat.control.tenant(job["tenant_id"])
    assert tenant["status"] == "deleted" and tenant["name"] != "Migrated Co"
    assert not names & set(client.list_database_names())
    assert not plat.control.members(job["tenant_id"])
    assert v1.fingerprint(src) == before  # V1 is exactly as it was
    report, job2 = migrate(plat, src)  # and the rehearsal can run again
    assert report["ok"] and job2["tenant_id"] != job["tenant_id"]


def test_rollback_after_the_switch_suspends_the_tenant_and_lists_what_v2_changed(plat, client):
    from csp.audit import audit
    from csp.web.app import create_app
    src = source(client)
    _, built = _baseline("mixed")
    report, job = migrate(plat, src)
    v1.switch(plat, src, job["_id"])
    dbs = targets(plat, job)
    audit(dbs["eu-west-1"], None, "task_created", "task", "tsk_after_switch")
    out = v1.rollback(plat, job["_id"])
    assert out["status"] == "rolled_back_after_switch" and out["changes_since_switch"] == 1
    assert out["changes"][0]["record_id"] == "tsk_after_switch" and out["changes"][0]["region"] == "eu-west-1"
    assert plat.control.tenant(job["tenant_id"])["status"] == "suspended"
    with pytest.raises(TenantUnavailable):
        plat.context_for_background(job["tenant_id"])
    c = TestClient(create_app(make_settings(legacy_tenant_id=job["tenant_id"]), platform=plat))
    assert c.get(f"/s/{built['links'][US]}").status_code == 404  # V1 serves its links again
    assert dbs["eu-west-1"].tasks.count_documents({})  # nothing is deleted after a switch


# ---- V1 regional cells into one tenant -----------------------------------------------------------------------------

def test_two_v1_cells_become_one_tenant_and_switch_together(plat, client):
    eu_src, us_src = source(client, "eu"), source(client, "us")
    regions = ["us-east-1", "eu-west-1"]
    eu_report, eu_job = migrate(plat, eu_src, cell="eu-west-1", regions=regions)
    assert eu_report["ok"], failing(eu_report)
    us_job = v1.start(plat, us_src, tenant_name="Migrated Co", home_region="us-east-1", regions=regions, crm=CRM,
                      cell="us-east-1")
    assert us_job["tenant_id"] == eu_job["tenant_id"]
    with pytest.raises(MigrationRefused, match="Another V1 cell"):
        v1.switch(plat, eu_src, eu_job["_id"])
    v1.copy(plat, us_src, us_job["_id"])
    us_report = reconcile.run(plat, us_src, us_job["_id"])
    assert us_report["ok"], failing(us_report)
    assert reconcile.run(plat, eu_src, eu_job["_id"])["ok"]  # the US copy disturbed nothing in the EU region
    v1.switch(plat, us_src, us_job["_id"])
    assert {j["status"] for j in plat.control.db.migration_jobs.find()} == {"switched"}
    dbs = targets(plat, eu_job)
    assert {a["_id"] for a in dbs["eu-west-1"].crm_accounts.find()} == {a["_id"] for a in eu_src.crm_accounts.find()}
    assert {a["_id"] for a in dbs["us-east-1"].crm_accounts.find()} == {a["_id"] for a in us_src.crm_accounts.find()}
    assert len(plat.control.members(eu_job["tenant_id"])) == eu_src.users.count_documents({})  # one per person


def test_a_cell_record_of_another_region_is_a_finding(plat, client):
    src = source(client, "us")
    src.tasks.insert_one({"_id": "tsk_foreign", "account_id": EU, "title": "wrong cell"})
    report, job = migrate(plat, src, cell="us-east-1", regions=["us-east-1", "eu-west-1"])
    assert not report["ok"] and job["unroutable"]["tasks"]["ids"] == ["tsk_foreign"]


def test_the_v2_app_in_a_cell_shows_the_same_dashboard_figures_as_the_v1_cell(client, monkeypatch):
    """Plan §7 step 7: a read-only smoke check through the V2 app, in the EU cell, against V1's own figures."""
    from csp import access, residency
    from csp.crm_client.fake import FakeCrmClient
    from csp.security import CurrentUser
    from csp.services import customers, reports
    plat = make_platform(client)
    src = source(client, "eu")
    report, job = migrate(plat, src, cell="eu-west-1", home_region="eu-west-1")
    assert report["ok"], failing(report)
    v1.switch(plat, src, job["_id"])
    target = targets(plat, job)["eu-west-1"]

    def figures(db):
        crm = FakeCrmClient()
        user = CurrentUser.from_doc(db.users.find_one({"_id": "csu_vpcx"}))
        grant = access.grant_for(db, crm, user)
        f = reports.parse_filters({})
        portfolio = customers.portfolio(db, grant)
        return {k: v for k, v in portfolio.items() if isinstance(v, int | float | str)}, reports.dashboard(
            db, user, grant, f)

    residency.set_cell("eu-west-1")
    v1_figures = figures(src)
    v2_figures = figures(target)
    assert v1_figures == v2_figures
    cell = make_platform(client, cell_region="eu-west-1")
    app = app_for(cell, target, monkeypatch, sync_cache=False, cell_region="eu-west-1")
    c = TestClient(app)
    r = c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_vpcx"}, follow_redirects=False)
    assert r.status_code == 303
    page = c.get("/")
    assert page.status_code == 200 and "Quantia" in c.get("/accounts").text
    assert "Silverline" not in c.get("/accounts").text  # the EU cell shows EU accounts only


def test_the_command_line_runs_the_procedure_and_prints_no_records(plat, client, monkeypatch, capsys):
    from csp.migration import __main__ as cli
    src = source(client)
    monkeypatch.setattr(cli, "MongoClient", lambda *a, **k: client)
    monkeypatch.setattr(cli.Platform, "from_settings", classmethod(lambda cls, settings, client=None: plat))
    args = ["--source-uri", "mongodb://unused.example", "--source-db", src.name]
    assert cli.main(["check", *args]) == 0
    assert json.loads(capsys.readouterr().out) == {"uncovered": [], "pending": {}}
    assert cli.main(["copy", *args, "--tenant", "Cli Co", "--home", "us-east-1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "copied" and out["regions"] == ["eu-west-1", "us-east-1"]
    assert cli.main(["reconcile", *args, "--job", out["job"]]) == 0
    printed = capsys.readouterr().out
    assert json.loads(printed)["ok"] is True
    assert cli.main(["switch", *args, "--job", out["job"]]) == 0
    printed += capsys.readouterr().out
    assert cli.main(["status"]) == 0
    printed += capsys.readouterr().out
    for account in src.crm_accounts.find():
        assert account["record"]["display_name"] not in printed
    assert "arr_usd" not in printed and "private_key" not in printed
    assert cli.main(["switch", *args, "--job", "mig_missing"]) == 2
    assert "refused" in capsys.readouterr().out


def test_a_prepared_tenant_is_activated_only_from_provisioning(plat):
    from csp.tenancy import provisioning
    t = provisioning.provision(plat, "Prepared Co", regions=["us-east-1"], home_region="us-east-1", crm=CRM,
                               starter=False, activate=False)
    assert t["status"] == "provisioning" and provisioning._done(plat.control, t["_id"], "prepared")
    with pytest.raises(TenantUnavailable):
        plat.context_for_background(t["_id"])  # nothing serves a tenant that is still being filled
    assert provisioning.activate_tenant(plat, t["_id"])["status"] == "active"
    assert provisioning.activate_tenant(plat, t["_id"])["status"] == "active"  # idempotent
    plat.control.set_status(t["_id"], "suspended", None)
    with pytest.raises(provisioning.ProvisioningError):
        provisioning.activate_tenant(plat, t["_id"])
    with pytest.raises(provisioning.ProvisioningError):
        provisioning.activate_tenant(plat, "tnt_missing")
