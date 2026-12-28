"""Live contract and end-to-end tests: the CSP's real HTTP client and event receiver
against Fake-CRM's real service API, both running in this process (guide Phase 3 gate).

Needs a Fake-CRM checkout: FAKE_CRM_SRC=<path to Fake-CRM/src>, or Fake-CRM next to
this repository. Skipped otherwise (CI checks out only this repository).
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

CRM_SRC = Path(os.environ.get("FAKE_CRM_SRC") or Path(__file__).resolve().parents[2] / "Fake-CRM" / "src")
if not (CRM_SRC / "crm" / "service_auth.py").exists():
    pytest.skip("Fake-CRM checkout not found (set FAKE_CRM_SRC)", allow_module_level=True)
sys.path.insert(0, str(CRM_SRC))

import crm.db as crm_db  # noqa: E402
import mongomock  # noqa: E402
from crm import seed as crm_seed  # noqa: E402
from crm import service_auth  # noqa: E402
from crm.config import Settings as CrmSettings  # noqa: E402
from crm.security import CurrentUser as CrmUser  # noqa: E402
from crm.services import accounts as crm_accounts  # noqa: E402
from crm.services import config_store, csp_events  # noqa: E402
from crm.versioning import stamp_now  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import (  # noqa: E402
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi.testclient import TestClient  # noqa: E402

from csp.crm_client import (  # noqa: E402
    RESTRICTED_FIELDS,
    Acting,
    CrmConflict,
    CrmForbidden,
    CrmNotFound,
    CrmRejected,
    CrmUnavailable,
    integration,
)
from csp.crm_client.http import HttpCrmClient  # noqa: E402
from csp.db import utcnow  # noqa: E402
from csp.integration import cache, inbox, outbox, sync  # noqa: E402

from .conftest import TEST_SIGNING_KEY as TEST_KEY  # noqa: E402

SERVICE_KEY = "svc-" + uuid.uuid4().hex  # generated per run; never a real key
EVENT_SECRET = "evt-" + uuid.uuid4().hex


def _b64(raw: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture(scope="module")
def crm_seed_base():
    base = crm_db.connect(None, "crm_live_seed")
    crm_seed.run(base, force=True, on=date(2026, 12, 8))
    return base


@pytest.fixture
def live(crm_seed_base, db, app_factory, monkeypatch):
    """Fake-CRM app on a fresh copy of its seed, a CSP HttpCrmClient pointed at it, and the CSP app."""
    from crm.web.app import create_app as create_crm_app
    crm_store = crm_db.versioned(mongomock.MongoClient(tz_aware=True)["crm_live"])
    crm_db.ensure_schema(crm_store, real=False)
    for name in crm_seed_base.list_collection_names():
        docs = list(crm_seed_base[name].find())
        if docs:
            crm_store[name].insert_many(docs)
    key = Ed25519PrivateKey.generate()
    seed_b64 = _b64(key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()))
    pub_b64 = _b64(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    crm_settings = CrmSettings(
        env="test", mongodb_uri=None, db_name="crm_live", secret_key="crm-test", auth_mode="dev",
        google_client_id=None, google_client_secret=None, google_allowed_domain=None, session_idle_minutes=30,
        seed_on_start=False, allow_synthetic=True, webhook_secret="whsec-test", default_timezone="America/New_York",
        csp_service_key_hashes=service_auth.hash_key(SERVICE_KEY), csp_assertion_public_keys=f"live1:{pub_b64}",
        csp_events_url="http://testserver/integrations/crm/events", csp_event_secret=EVENT_SECRET)
    crm_app = create_crm_app(crm_settings)
    crm_db._db = crm_store
    monkeypatch.setattr(service_auth.RATE_LIMITER, "allow", lambda key, now=None: (True, 0))
    client = HttpCrmClient("http://testserver/api/service/v1", SERVICE_KEY, seed_b64, kid="live1",
                           http=TestClient(crm_app), sleep=lambda s: None)
    csp_app = app_factory(crm_event_secret=EVENT_SECRET)
    db.users.update_many({}, [{"$set": {"crm_user_id": None}}])
    for csp_id, crm_id in (("csu_vpcx", "usr_vpcx"), ("csu_csm1", "usr_csm1"), ("csu_csm2", "usr_csm2")):
        db.users.update_one({"_id": csp_id}, {"$set": {"crm_user_id": crm_id}})

    class Live:
        crm = client
        store = crm_store
        settings = crm_settings
        csp = TestClient(csp_app)
        csp_db = db

        @staticmethod
        def as_user(crm_id: str) -> Acting:
            return Acting(crm_id, crm_store.users.find_one({"_id": crm_id})["email"])

        @staticmethod
        def give_csp(*caps: str) -> None:
            config_store.set_value(crm_store, None, "csp_ownership", {c: "csp" for c in caps})

        @staticmethod
        def post(url, content, headers, timeout):
            return Live.csp.post("/integrations/crm/events", content=content, headers=headers)

    return Live


def _keys(value, found=None):
    found = set() if found is None else found
    if isinstance(value, dict):
        for k, v in value.items():
            found.add(k)
            _keys(v, found)
    elif isinstance(value, list):
        for v in value:
            _keys(v, found)
    return found


def _customer_of(live, csm: str) -> dict:
    return live.store.accounts.find_one({"csm_id": csm, "account_type": "Customer", "status": "active"})


# ---- contract: every read the CSP uses, validated against openapi.yaml by the client ------------

def test_every_read_matches_the_contract(live):
    meta = live.crm.get_meta()
    assert meta["contract_version"] == "1.6.0"
    csm = live.as_user("usr_csm1")
    access = live.crm.get_access(csm)
    page = live.crm.list_accounts(csm, limit=50)
    assert page["items"]
    acc = _customer_of(live, "usr_csm1")["_id"]
    reads = [live.crm.get_account(csm, acc), live.crm.list_contacts(csm, acc), live.crm.list_renewals(csm, acc),
             live.crm.list_subscriptions(csm, acc), live.crm.list_hierarchy(csm, acc), live.crm.list_contracts(csm, acc),
             live.crm.list_arr_movements(csm, acc), live.crm.get_support_summary(csm, acc),
             live.crm.list_onboarding(csm, acc), live.crm.list_products(csm), live.crm.list_users(integration())]
    usage = live.store.usage_summaries.find_one({"account_id": acc}) if "usage_summaries" in \
        live.store.list_collection_names() else None
    if usage:
        reads.append(live.crm.get_usage(csm, acc))
    keys = _keys([meta, access, page, *reads])
    assert not keys & set(RESTRICTED_FIELDS)


@pytest.mark.parametrize("obj", sync.OBJECTS)
def test_every_sync_object_matches_the_contract(live, obj):
    page = live.crm.sync_page(integration(), obj, limit=50)  # records validated per object schema
    ids = live.crm.sync_ids(integration(), obj, limit=50)
    assert page["object"] == obj and ids["object"] == obj
    assert not _keys(page) & set(RESTRICTED_FIELDS)


# ---- authorization: hidden records and restricted fields -------------------------------------

def test_a_csm_sees_only_their_accounts(live):
    csm1 = live.as_user("usr_csm1")
    visible = set()
    cursor = None
    while True:
        page = live.crm.list_accounts(csm1, cursor=cursor, limit=100)
        visible |= {a["id"] for a in page["items"]}
        cursor = page.get("next_cursor")
        if not cursor:
            break
    other = _customer_of(live, "usr_csm2")["_id"]
    assert other not in visible
    with pytest.raises(CrmNotFound):
        live.crm.get_account(csm1, other)
    with pytest.raises(CrmNotFound):
        live.crm.list_contacts(csm1, other)


def test_sync_is_for_the_integration_context_only(live):
    with pytest.raises(CrmForbidden):
        live.crm.sync_page(live.as_user("usr_vpcx"), "account")


def test_unknown_user_and_bad_credentials_are_refused(live):
    with pytest.raises(CrmForbidden):
        live.crm.get_access(Acting("usr_nobody", "nobody@example.com"))
    bad = HttpCrmClient(live.crm.base_url, "wrong-key", TEST_KEY, kid="live1", http=live.crm._http,
                        sleep=lambda s: None, max_retries=0)
    with pytest.raises(CrmUnavailable):
        bad.get_meta()


# ---- writes: refused when invalid or unauthorized ----------------------------------------------

def _csm_body(live, primary="usr_csm2", version=1, **over):
    return {"primary_csm_id": primary, "backup_csm_id": None, "cs_team": None, "effective_at": "2026-12-09T15:00:00Z",
            "reason": "Territory rebalance", "assigned_by": "usr_vpcx", "assignment_version": version, **over}


def test_crm_refuses_invalid_or_unauthorized_writes(live):
    acc = _customer_of(live, "usr_csm1")["_id"]
    with pytest.raises(CrmForbidden):  # a person's context may not project
        live.crm.put_csm_assignment(live.as_user("usr_vpcx"), acc, _csm_body(live), "key-00000001")
    with pytest.raises(CrmConflict) as info:  # the CRM still owns assignment
        live.crm.put_csm_assignment(integration(), acc, _csm_body(live), "key-00000002")
    assert info.value.code == "not_owner"
    live.give_csp("csm_assignment", "health")
    with pytest.raises(CrmRejected):  # not an active CSM
        live.crm.put_csm_assignment(integration(), acc, _csm_body(live, primary="usr_ae1"), "key-00000003")
    with pytest.raises(CrmRejected):  # extra field, sent past the client's own check
        live.crm._request("PUT", f"/accounts/{acc}/csm-assignment", integration(),
                          body={**_csm_body(live), "arr_usd": 1}, idempotency_key="key-00000004")
    health = {"score": 80, "status": "Healthy", "crm_status": "Red", "computed_at": "2026-12-09T06:00:00Z",
              "model_id": "hmd_1", "model_version": 1, "summary_version": 1}
    with pytest.raises(CrmRejected):  # colour does not follow the mapping
        live.crm.put_health_summary(integration(), acc, health, "key-00000005")
    assert live.store.accounts.find_one({"_id": acc})["csm_id"] == "usr_csm1"


# ---- write-backs: audited on both sides; versions; CSQL idempotency ---------------------------

def test_csm_assignment_write_back_is_audited_in_both_systems(live, user):
    live.give_csp("csm_assignment", "health")
    acc = _customer_of(live, "usr_csm1")["_id"]
    vp = user("csu_vpcx")
    entry = outbox.queue_csm_assignment(live.csp_db, vp, acc, "usr_csm2", "Territory rebalance")
    assert outbox.deliver(live.csp_db, live.crm) == {"sent": 1}
    assert live.store.accounts.find_one({"_id": acc})["csm_id"] == "usr_csm2"
    crm_audit = live.store.audit_log.find_one({"action": "csm_assignment_projection", "record_id": acc})
    assert crm_audit["detail"]["act"]["csp_user_id"] == "csu_vpcx"
    assert live.csp_db.audit_log.find_one({"action": "csm_assignment_writeback_queued", "record_id": acc})
    assert live.csp_db.audit_log.find_one({"action": "csm_assignment_writeback_sent", "record_id": acc})
    # delivering the same entry again (lost response) is a replay, not a second change
    live.csp_db.crm_outbox.update_one({"_id": entry["_id"]}, {"$set": {"status": "pending",
                                                                       "next_attempt_at": utcnow()}})
    assert outbox.deliver(live.csp_db, live.crm) == {"sent": 1}
    assert live.csp_db.crm_outbox.find_one({"_id": entry["_id"]})["result"]["replayed"] is True
    assert live.store.audit_log.count_documents({"action": "csm_assignment_projection", "record_id": acc}) == 1


def test_health_write_back_is_versioned_and_audited(live, user):
    live.give_csp("csm_assignment", "health")
    acc = _customer_of(live, "usr_csm1")["_id"]
    vp = user("csu_vpcx")
    old = outbox.queue_health_summary(live.csp_db, vp, acc, 70, "Monitor", utcnow(), "hmd_1", 2)
    new = outbox.queue_health_summary(live.csp_db, vp, acc, 52, "At Risk", utcnow(), "hmd_1", 2, trend="down")
    live.csp_db.crm_outbox.update_one({"_id": old["_id"]}, {"$set": {"next_attempt_at": utcnow() + timedelta(hours=1)}})
    assert outbox.deliver(live.csp_db, live.crm) == {"sent": 1}
    live.csp_db.crm_outbox.update_one({"_id": old["_id"]}, {"$set": {"next_attempt_at": utcnow()}})
    assert outbox.deliver(live.csp_db, live.crm) == {"superseded": 1}
    health = live.store.accounts.find_one({"_id": acc})["health"]
    assert health["score"] == 52 and health["source"] == "csp"
    assert live.store.audit_log.find_one({"action": "health_summary_projection", "record_id": acc})
    assert live.csp_db.audit_log.find_one({"action": "health_summary_writeback_superseded", "record_id": acc})
    assert new["body"]["summary_version"] == 2


def test_csql_creation_is_idempotent(live, user):
    acc = _customer_of(live, "usr_csm1")["_id"]
    csql_id = "csq_" + uuid.uuid4().hex[:26].upper()
    body = {"account_id": acc, "csql_id": csql_id, "name": "Add 50 clinician seats", "expansion_type":
            "Additional users", "additional_units": 50, "estimated_arr_usd": 30000, "expected_close_date":
            "2027-03-31", "business_need": "Second hospital site going live", "originator_id": "usr_csm1"}
    csm = user("csu_csm1")
    first = outbox.queue_csql(live.csp_db, csm, body)
    assert outbox.queue_csql(live.csp_db, csm, body)["_id"] == first["_id"]
    assert outbox.deliver(live.csp_db, live.crm) == {"sent": 1}
    opp = live.csp_db.crm_outbox.find_one({"_id": first["_id"]})["result"]["opportunity_id"]
    live.csp_db.crm_outbox.update_one({"_id": first["_id"]}, {"$set": {"status": "pending", "next_attempt_at": utcnow()}})
    assert outbox.deliver(live.csp_db, live.crm) == {"sent": 1}
    again = live.csp_db.crm_outbox.find_one({"_id": first["_id"]})["result"]
    assert again["opportunity_id"] == opp and again["replayed"] is True
    assert live.store.opportunities.count_documents({"csql_id": csql_id}) == 1
    assert live.store.audit_log.count_documents({"action": "csql_create"}) == 1
    with pytest.raises(CrmConflict) as info:  # the same CSQL id with a different body
        live.crm.create_expansion(integration(), {**body, "estimated_arr_usd": 99})
    assert info.value.code == "idempotency_mismatch"


# ---- events: signed delivery, durable inbox, duplicates -----------------------------------------

def _emit_account_change(live) -> str:
    csp_events.scan(live.store, now=stamp_now() + csp_events.SETTLE)  # prime the cursors
    acc = _customer_of(live, "usr_csm1")["_id"]
    vp = CrmUser.from_doc(live.store.users.find_one({"_id": "usr_vpcx"}))
    crm_accounts.update_account(live.store, vp, acc, {"website": "https://changed.example"})
    assert csp_events.scan(live.store, now=stamp_now() + timedelta(seconds=5)) >= 1
    return acc


def _due():
    return stamp_now() + timedelta(seconds=6)  # past the scan's settle window; inside the CSP's 5-minute check


def test_crm_events_reach_the_cache_once(live):
    acc = _emit_account_change(live)
    sent = csp_events.deliver_due(live.store, live.settings, post=live.post, now=_due())
    assert sent["sent"] >= 1 and sent["retry"] == 0 and sent["failed"] == 0
    ev = live.store.sync_events.find_one({"connector": "csp", "external_id": acc})
    assert ev["last_status_code"] == 202
    # at-least-once: the CRM sends it again (it never recorded the 202); the CSP answers 200 duplicate
    live.store.sync_events.update_one({"_id": ev["_id"]}, {"$set": {"status": "pending"}})
    again = csp_events.deliver_due(live.store, live.settings, post=live.post, now=_due())
    assert again["sent"] >= 1
    assert live.store.sync_events.find_one({"_id": ev["_id"]})["last_status_code"] == 200
    assert live.csp_db.event_inbox.count_documents({"_id": ev["event_id"]}) == 1
    out = inbox.run(live.csp_db, live.crm)
    assert out.get("processed", 0) >= 1 and "dead_letter" not in out and "retry_wait" not in out
    cached = cache.get(live.csp_db, "account", acc)
    assert cached["version"] == live.store.accounts.find_one({"_id": acc})["version"]
    assert cached["record"]["website"] == "https://changed.example"
    assert inbox.run(live.csp_db, live.crm) == {}


def test_tampered_or_stale_crm_event_is_refused(live):
    _emit_account_change(live)
    ev = live.store.sync_events.find_one({"connector": "csp", "status": "pending"})
    body = json.dumps(ev["payload"], separators=(",", ":")).encode()
    now = int(_due().timestamp())
    headers = csp_events.signed_headers(live.settings, ev["event_id"], body, now)
    tampered = body.replace(b'"version":', b'"version":1', 1)
    assert live.csp.post("/integrations/crm/events", content=tampered, headers=headers).status_code == 401
    stale = csp_events.signed_headers(live.settings, ev["event_id"], body, now - 600)
    assert live.csp.post("/integrations/crm/events", content=body, headers=stale).status_code == 401
    assert live.csp_db.event_inbox.count_documents({}) == 0


# ---- batch sync: resume after failure, reconcile ------------------------------------------------

class FailingAfter:
    def __init__(self, real, ok):
        self.real, self.ok, self.calls = real, ok, 0

    def sync_page(self, *a, **kw):
        self.calls += 1
        if self.calls > self.ok:
            raise CrmUnavailable("CRM went away")
        return self.real.sync_page(*a, **kw)


def test_batch_sync_resumes_after_failure_and_reconciles_clean(live, monkeypatch):
    monkeypatch.setattr(sync, "PAGE_SIZE", 7)
    live.csp_db.sync_checkpoints.delete_one({"_id": "account"})  # a full pass, not one since the fixture's watermark
    first = sync.sync_object(live.csp_db, FailingAfter(live.crm, ok=2), "account")
    assert first["status"] == "failed" and first["items"] == 14
    cp = live.csp_db.sync_checkpoints.find_one({"_id": "account"})
    assert cp["cursor"] and cp["lease_owner"] is None
    second = sync.sync_object(live.csp_db, live.crm, "account")
    assert second["status"] == "succeeded" and second["resumed_from_cursor"] is True
    crm_ids, cursor = set(), None
    while True:
        page = live.crm.sync_ids(integration(), "account", cursor=cursor, account_types=cache.KEPT_ACCOUNT_TYPES)
        crm_ids |= {i["id"] for i in page["items"]}
        cursor = page.get("next_cursor")
        if not cursor:
            break
    cached = {d["_id"] for d in live.csp_db.crm_accounts.find({"deleted": False})}
    assert cached == crm_ids == _kept(live.store)
    rec = sync.reconcile_object(live.csp_db, live.crm, "account")
    assert rec["reconcile"]["drift_pct"] == 0
    assert not live.csp_db.integration_alerts.find_one()


def test_fake_crm_publishes_this_exact_contract():
    here = Path(__file__).resolve().parents[1] / "contracts"
    there = CRM_SRC.parent / "contracts" / "csp-service-api"
    def text(path):  # read_text normalizes line endings, which may differ by checkout; content may not
        return path.read_text(encoding="utf-8")
    assert text(there / "openapi.yaml") == text(here / "crm-api" / "openapi.yaml")
    assert text(there / "crm-change-event.schema.json") == text(here / "events" / "crm-change-event.schema.json")


# ---- contract 1.4.0: a regional cell syncs only its own region (CSP-D-125) --------------------------------

def _kept(store, region: str | None = None) -> set[str]:
    """What the CSP keeps (CSP-D-180, CSP-D-195), worked out from the CRM's own records: customers and former
    customers, and the Site accounts under them or linked to them as a sponsor's research sites."""
    kept = set(store.accounts.distinct("_id", {"account_type": {"$in": list(cache.KEPT_ACCOUNT_TYPES)}}))
    linked = set(store.hierarchy_edges.distinct("child_id", {"parent_id": {"$in": sorted(kept)}}))
    linked |= set(store.sponsor_site_links.distinct("site_id", {"sponsor_id": {"$in": sorted(kept)}}))
    kept |= set(store.accounts.distinct("_id", {"_id": {"$in": sorted(linked)}, "org_role": "Site"}))
    if region:
        kept &= set(store.accounts.distinct("_id", {"data_region": region}))
    assert not store.accounts.find_one({"_id": {"$in": sorted(kept)}, "account_type": "Prospect",
                                        "org_role": {"$ne": "Site"}})
    return kept


def _cell_cache(live, region):
    from csp import residency
    db = live.csp_db
    for name in [*cache.CACHE.values(), "sync_checkpoints", "sync_runs", "residency_foreign_accounts"]:
        db[name].delete_many({})
    residency.set_cell(region)
    assert set(sync.sync_all(db, live.crm, "live").values()) == {"succeeded"}
    return db


def _crm_cache_findings(db) -> dict:
    from csp import residency
    return {c: n for c, n in residency.check(db)["counts"].items() if c in cache.CACHE.values()}


@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
def test_a_regional_cell_syncs_only_its_region_from_the_real_crm(live, region):
    db = _cell_cache(live, region)
    here = _kept(live.store, region)
    assert here and {d["_id"] for d in db.crm_accounts.find({"deleted": False})} == here
    runs = {r["object"]: r for r in db.sync_runs.find({"kind": "sync"})}
    assert all(r["region"] == region and r["account_unknown"] == 0 for r in runs.values())
    # an edge is sent to the region of either account; one whose child is another region's is not stored
    assert all(r["other_region"] == 0 for obj, r in runs.items() if obj != "hierarchy_edge")
    for edge in db.crm_hierarchy_edges.find({"deleted": False}):
        assert edge["record"]["child_id"] in here
    assert db.residency_foreign_accounts.count_documents({}) == 0  # no other region's account was sent
    assert {cp["region"] for cp in db.sync_checkpoints.find()} == {region}
    assert not _crm_cache_findings(db)
    for obj in sync.OBJECTS:
        rec = sync.reconcile_object(db, live.crm, obj, "live")
        assert rec["status"] == "succeeded" and rec["reconcile"]["drift_pct"] == 0, (obj, rec["reconcile"])
    with pytest.raises(CrmRejected) as bad:
        live.crm.sync_ids(integration(), "account", region="ap-south-1")
    assert bad.value.code == "invalid_parameter"


def test_an_account_moved_out_of_the_cell_by_the_real_crm_leaves_it(live):
    db = _cell_cache(live, "eu-west-1")
    acc = live.store.accounts.find_one({"data_region": "eu-west-1", "account_type": "Customer", "status": "active",
                                        "_id": {"$in": live.store.subscriptions.distinct("account_id")}})
    subs = {s["_id"] for s in db.crm_subscriptions.find({"account_id": acc["_id"], "deleted": False})}
    assert subs
    vp = CrmUser.from_doc(live.store.users.find_one({"_id": "usr_vpcx"}))
    crm_accounts.update_account(live.store, vp, acc["_id"], {"region": "US"})  # the CRM records the region it left
    run = sync.sync_object(db, live.crm, "account", "live")
    assert run["status"] == "succeeded" and run["other_region"] == 1
    gone = db.crm_accounts.find_one({"_id": acc["_id"]})
    assert gone["deleted"] is True and gone["record"] is None
    rec = sync.reconcile_object(db, live.crm, "subscription", "live")["reconcile"]
    assert rec["extra_in_cache"] >= len(subs)
    assert not {d["_id"] for d in db.crm_subscriptions.find({"deleted": False})} & subs
    sync.reconcile_all(db, live.crm, "live")
    assert not _crm_cache_findings(db)
    # and back again: the account and its records return
    crm_accounts.update_account(live.store, vp, acc["_id"], {"region": "UK"})
    sync.sync_all(db, live.crm, "live")
    assert db.crm_accounts.find_one({"_id": acc["_id"]})["deleted"] is False
    sync.reconcile_object(db, live.crm, "subscription", "live")
    assert subs <= {d["_id"] for d in db.crm_subscriptions.find({"deleted": False})}
    assert sync.reconcile_object(db, live.crm, "subscription", "live")["reconcile"]["drift_pct"] == 0


# ---- guide Phase 4: grants, Customer 360 and assignment on real CRM data ---------------------

def test_grant_object_scopes_match_the_fake_crm(live):
    """Contract 1.1.0: the CRM's object_scopes, and the fake's imitation of them, agree role by role."""
    from csp.crm_client.fake import FakeCrmClient
    fake = FakeCrmClient()
    for crm_id in ("usr_csm1", "usr_sup1", "usr_vpcx", "usr_onb1", "usr_ae1"):
        real = live.crm.get_access(live.as_user(crm_id))
        imitation = fake.get_access(Acting(crm_id, next(u["email"] for u in fake._data["users"] if u["id"] == crm_id)))
        assert real["account_scope"] == imitation["account_scope"], crm_id
        assert real["object_scopes"] == imitation["object_scopes"], crm_id
        assert real["field_classes"] == imitation["field_classes"], crm_id


def _fresh_cache(live):
    from csp.services import assignments
    db = live.csp_db
    for name in [*cache.CACHE.values(), "sync_checkpoints", "sync_runs", "csm_assignments", "csm_assignment_history",
                 "projection_versions", "access_grants", "meta"]:
        db[name].delete_many({})
    sync.sync_all(db, live.crm, "live")
    return assignments.import_from_crm(db, live.crm, None, assignments.ownership(db, live.crm))


def test_customer_360_reads_match_the_crm(live, user):
    from csp import access
    from csp.services import customers, timeline
    counts = _fresh_cache(live)
    assert counts["unmatched"] == 0 and counts["imported"] > 0
    db = live.csp_db
    sam = user("csu_csm1")
    grant = access.grant_for(db, live.crm, sam)
    crm_ids, cursor = set(), None
    while True:
        page = live.crm.list_accounts(live.as_user("usr_csm1"), cursor=cursor, limit=100)
        crm_ids |= {a["id"] for a in page["items"]}
        if not (cursor := page.get("next_cursor")):
            break
    listed = customers.search(db, grant, page=1)
    assert listed["total"] == len(crm_ids)
    acc_id = _customer_of(live, "usr_csm1")["_id"]
    cached = customers.get_account(db, grant, acc_id)
    assert cached["display_name"] == live.crm.get_account(live.as_user("usr_csm1"), acc_id)["display_name"]
    assert customers.get_account(db, grant, _customer_of(live, "usr_csm2")["_id"]) is None
    feed = timeline.build(db, grant, cached)
    assert {"assignment", "subscription", "contract"} <= {e["kind"] for e in feed["entries"]}
    sup = access.grant_for(db, live.crm, user("csu_sup1"))
    assert customers.records(db, sup, "renewal", acc_id) is None and not sup.commercial
    assert customers.get_account(db, sup, acc_id)["arr_usd"] is None


def test_csp_assignment_change_reaches_the_crm_and_moves_access(live, user):
    from csp import access
    from csp.services import assignments, customers
    _fresh_cache(live)
    live.give_csp("csm_assignment")
    db = live.csp_db
    db.meta.delete_one({"_id": "crm_ownership"})
    vp = user("csu_vpcx")
    acc = _customer_of(live, "usr_csm1")
    acc_id = acc["_id"]
    # The CRM seed makes the CSM the account owner too; the projection moves the owner with the CSM (CRM T-26)
    assert acc["owner_id"] == "usr_csm1"
    grant = access.grant_for(db, live.crm, vp)
    sam_grant = access.grant_for(db, live.crm, user("csu_csm1"))
    assert sam_grant.sees(acc_id)
    assignments.change(db, live.crm, vp, grant, customers.get_account(db, grant, acc_id), "csu_csm2", None, None,
                       "Territory rebalance")
    assert outbox.deliver(db, live.crm) == {"sent": 1}
    crm_doc = live.store.accounts.find_one({"_id": acc_id})
    assert crm_doc["csm_id"] == "usr_csm2" and crm_doc["owner_id"] == "usr_csm2"
    assert db.csm_assignments.find_one({"_id": acc_id})["projection_status"] == "synced"
    # Sam's grant was expired by the confirmation; the CRM no longer lists the account for him
    assert live.csp_db.access_grants.find_one({"_id": "csu_csm1"})["stale"]
    assert not access.grant_for(db, live.crm, user("csu_csm1")).sees(acc_id)
    assert access.grant_for(db, live.crm, user("csu_csm2")).sees(acc_id)


# ---- guide Phase 5: health scoring against the real CRM ----------------------------------------

def test_health_scoring_shadow_cutover_and_read_only_summary(live, user):
    """Score from real CRM data, shadow-compare, import the CRM's history, cut over, project the
    summary through the contract, and check the CRM shows only the read-only summary."""
    import re

    from csp.access import Grant
    from csp.services import health
    _fresh_cache(live)
    db = live.csp_db
    for name in ("health_current", "health_scores", "health_queue", "health_alerts", "notifications",
                 "workflow_events", "crm_outbox"):
        db[name].delete_many({})
    # shadow stage: the CRM owns health, the CSP scores and sends nothing
    health.run_daily(db, live.crm)
    eligible = live.store.accounts.count_documents({"account_type": "Customer", "status": "active",
                                                    "org_role": {"$ne": "Site"}})
    assert db.health_current.count_documents({}) == eligible
    assert db.health_current.count_documents({"scored": True}) == eligible
    assert db.crm_outbox.count_documents({"kind": "health_summary"}) == 0
    assert any(c["key"] == "support" and c["score"] is not None
               for s in db.health_scores.find() for c in s["category_scores"])  # real support summaries
    assert health.shadow_compare(db, Grant("x", "all"))
    assert health.import_legacy(db, live.crm, user("csu_ops1"))["rows"] > 0  # /sync/health_history
    # cutover: the CRM hands health to the CSP
    live.give_csp("health")
    db.meta.delete_one({"_id": "crm_ownership"})
    later = utcnow() + timedelta(hours=25)
    health.run_daily(db, live.crm, now_fn=lambda: later)
    assert outbox.deliver(db, live.crm, limit=500) == {"sent": eligible}  # each body checked against the contract
    acc = _customer_of(live, "usr_csm1")["_id"]
    cur = health.current(db, acc)
    stored = live.store.accounts.find_one({"_id": acc})["health"]
    assert (stored["source"], stored["score"], stored["csp_status"], stored["model_version"]) == \
        ("csp", cur["effective_score"], cur["effective_status"], cur["model_version"])
    assert "components" not in stored
    view = live.crm.get_account(live.as_user("usr_vpcx"), acc)["health"]
    assert view["source"] == "csp" and view["status"] == cur["effective_status"]
    assert db.health_current.find_one({"_id": acc})["projection"]["status_sent"] == "sent"
    # the CRM's own page shows the summary read-only
    crm_ui = TestClient(live.crm._http.app)
    tok = re.search(r'name="csrf_token" value="([^"]+)"', crm_ui.get("/login").text).group(1)
    crm_ui.post("/auth/dev", data={"csrf_token": tok, "user_id": "usr_vpcx"}, follow_redirects=False)
    page = crm_ui.get(f"/accounts/{acc}?tab=success").text
    assert "Managed in the Customer Success Platform" in page
    assert "Recompute now" not in page and "Override health" not in page and "Contributing signals" not in page
    # nothing changed: no second summary; the heartbeat resends a day later
    health.score_account(db, live.crm, acc, "event", now=later)
    assert db.crm_outbox.count_documents({"kind": "health_summary", "account_id": acc}) == 1


def test_intelligence_reads_real_crm_data_and_writes_nothing_back(live, user):
    """Guide Phase 6 against the real Fake-CRM: facts come from data synced through the contract, every eligible
    account is processed in its own region, and nothing goes back to the CRM."""
    import json

    from csp import access
    from csp.services import health, intelligence
    _fresh_cache(live)
    db = live.csp_db
    for name in ("health_current", "health_scores", "health_queue", "crm_outbox", "intelligence_current",
                 "intelligence_runs", "intelligence_insights", "intelligence_queue", "ai_requests"):
        db[name].delete_many({})
    health.run_daily(db, live.crm)
    crm_before = {n: json.dumps(list(live.store[n].find()), default=str, sort_keys=True)
                  for n in ("accounts", "renewals", "contacts", "audit_log")}
    eligible = live.store.accounts.count_documents({"account_type": "Customer", "status": "active",
                                                    "org_role": {"$ne": "Site"}})
    assert intelligence.run_daily(db)["generated"] == eligible
    assert db.intelligence_current.count_documents({"status": "ok"}) == eligible
    assert db.crm_outbox.count_documents({}) == 0
    for n, before in crm_before.items():
        assert json.dumps(list(live.store[n].find()), default=str, sort_keys=True) == before, n
    acc = _customer_of(live, "usr_csm1")
    run = db.intelligence_runs.find_one({"account_id": acc["_id"]})
    assert run["region"] == acc["data_region"]
    sources = {f["ref"]["collection"] for r in db.intelligence_runs.find() for f in r["facts"]}
    assert {"crm_accounts", "crm_usage", "crm_support_summaries", "crm_renewals", "health_current"} <= sources
    # a CSM's live CRM grant limits the portfolio to their accounts
    grant = access.grant_for(db, live.crm, user("csu_csm1"))
    rows = intelligence.portfolio(db, grant)["rows"]
    assert rows and {r["id"] for r in rows} <= {a["_id"] for a in live.store.accounts.find({"csm_id": "usr_csm1"})}


def test_a_csql_creates_exactly_one_crm_opportunity_and_follows_it(live, user):
    """Guide Phase 7 gate against the real Fake-CRM: a CSQL submitted twice and delivered twice is one Expansion
    opportunity; its outcome comes back through sync."""
    from crm.services import opportunities as crm_opps

    from csp import access
    from csp.services import customers, expansion
    _fresh_cache(live)
    db = live.csp_db
    csm = user("csu_csm1")
    grant = access.grant_for(db, live.crm, csm)
    acc_id = _customer_of(live, "usr_csm1")["_id"]
    account = customers.get_account(db, grant, acc_id)
    product = db.crm_products.find_one({"deleted": False})["_id"]
    form = {"name": "Live CSQL - extra seats", "type": "additional users", "estimated_arr_usd": "24000",
            "expected_close_date": (date.today() + timedelta(days=60)).isoformat(), "additional_units": "40",
            "product_ids": [product], "business_need": "A second department goes live",
            "m_identify_pain": "validated", "m_champion": "identified", "m_economic_buyer": "identified",
            "m_metrics": "identified", "m_metrics_evidence": "Hours saved per month"}
    q = expansion.create(db, csm, grant, account, form, {product})
    expansion.submit(db, csm, grant, account, q["_id"])
    with pytest.raises(Exception, match="already been submitted"):
        expansion.submit(db, csm, grant, account, q["_id"])
    assert outbox.deliver(db, live.crm) == {"sent": 1}
    entry = db.crm_outbox.find_one({"idempotency_key": q["_id"]})
    db.crm_outbox.update_one({"_id": entry["_id"]}, {"$set": {"status": "pending", "next_attempt_at": utcnow()}})
    assert outbox.deliver(db, live.crm) == {"sent": 1}  # replayed after a crash: still one opportunity
    opps = list(live.store.opportunities.find({"csql_id": q["_id"]}))
    assert len(opps) == 1 and opps[0]["opp_type"] == "Expansion" and opps[0]["account_id"] == acc_id
    got = db.csqls.find_one({"_id": q["_id"]})
    assert got["status"] == "created" and got["crm_opportunity_id"] == opps[0]["_id"]
    assert live.store.audit_log.count_documents({"action": "csql_create", "record_id": opps[0]["_id"]}) <= 1
    # the seller closes it in the CRM; sync and the revenue job's catch-up bring the outcome back
    ae = CrmUser.from_doc(live.store.users.find_one({"_id": opps[0]["owner_id"]}))
    crm_opps.change_stage(live.store, ae, opps[0]["_id"], "Closed Lost", loss_reason="Budget")
    sync.sync_object(db, live.crm, "opportunity", "live")
    expansion.reconcile(db)
    got = db.csqls.find_one({"_id": q["_id"]})
    assert got["status"] == "lost" and got["crm"]["loss_reason"] == "Budget"


def _all_grant(db, live):
    from csp import access
    from csp.security import CurrentUser
    db.users.update_one({"_id": "csu_vpcx"}, {"$set": {"crm_user_id": "usr_vpcx"}})
    return access.grant_for(db, live.crm, CurrentUser.from_doc(db.users.find_one({"_id": "csu_vpcx"})))


def test_revenue_from_the_real_crm_ledger_matches_its_report_and_writes_nothing(live):
    """Guide Phase 7: ARR, movements and retention from the ARR movements synced through the contract agree with
    the CRM's own retention report; the CSP writes nothing back."""
    from crm.services import reporting

    from csp.services import revenue
    _fresh_cache(live)
    db = live.csp_db
    for name in ("revenue_periods", "revenue_snapshots", "revenue_adjustments", "revenue_state"):
        db[name].delete_many({})  # the app's start-up built these from the fake fixture
    before = {n: json.dumps(list(live.store[n].find()), default=str, sort_keys=True)
              for n in ("arr_movements", "subscriptions", "accounts", "audit_log")}
    revenue.run(db)
    revenue.run(db)
    assert revenue.refresh(db)["written"] == 0  # stable
    for n, text in before.items():
        assert json.dumps(list(live.store[n].find()), default=str, sort_keys=True) == text, n
    assert db.crm_outbox.count_documents({}) == 0
    year = str(date.today().year)
    snap = db.revenue_snapshots.find_one({"_id": f"year:{year}:company:all"})
    crm = reporting.retention(live.store, date(int(year), 1, 1), date.today())
    # The CRM's ledger agrees with its subscriptions, overall and per product (Fake-CRM T-29), so nothing is
    # flagged or unexplained and the CSP's company figures equal the CRM report's
    inp = revenue._inputs(db, "employee_band")
    assert inp["issues"] == []
    assert snap["starting_arr"] == pytest.approx(crm["start_arr"], abs=0.02)
    assert snap["ending_arr"] == pytest.approx(crm["end_arr"], abs=0.02)
    assert snap["unexplained_arr"] == pytest.approx(0, abs=0.02)
    for kind, sign in (("new", 1), ("expansion", 1), ("contraction", -1), ("churn", -1)):
        assert snap[f"{kind}_arr"] == pytest.approx(sign * crm["movements"][kind], abs=0.02), kind
    lost = snap["contraction_arr"] + snap["churn_arr"]
    assert snap["cohort_lost_arr"] == pytest.approx(lost)  # every loss in this seed is on a starting customer
    base = snap["cohort_starting_arr"]
    assert base == pytest.approx(crm["start_arr"], abs=0.02)
    assert snap["grr"] == pytest.approx(crm["grr"], abs=1e-6)
    # NRR: the CRM report counts all expansion; the CSP only the cohort's (customers that started the year)
    assert crm["nrr"] == pytest.approx((base - lost + snap["expansion_arr"]) / base, abs=1e-6)
    assert snap["nrr"] == pytest.approx((base - lost + snap["cohort_expansion_arr"]) / base, abs=1e-6)
    # by product: every movement carries its split, so the products add up to the company with nothing unassigned
    rows = list(db.revenue_snapshots.find({"kind": "year", "period": year, "scope": "product"}))
    assert rows and revenue.UNASSIGNED not in {r["scope_id"] for r in rows}
    for k in ("starting_arr", "new_arr", "expansion_arr", "contraction_arr", "churn_arr", "ending_arr"):
        assert sum(r[k] for r in rows) == pytest.approx(snap[k], abs=0.05), k
    names = {d["_id"]: d["name"] for d in live.store.products.find()}
    assert all(r["scope_name"] == names[r["scope_id"]] for r in rows)


def test_success_plans_and_risk_plays_move_from_the_real_crm(live, user):
    """Guide Phase 8 against the real Fake-CRM (contract 1.3.0): import its success plans and risk plays
    through the migration sync, keep evidence and updates, keep open plays open, then cut over and check
    the CRM refuses changes and shows the open count read-only."""
    import re

    from crm.services import ValidationError as CrmValidationError
    from crm.services import health as crm_health

    from csp import access
    from csp.services import Invalid, executions, risk_plays, success_plans, tasks
    from csp.services.assignments import ownership
    _fresh_cache(live)
    db = live.csp_db
    play = live.store.risk_plays.find_one({"status": "Open", "owner_id": "usr_csm1"}) or \
        live.store.risk_plays.find_one({"status": "Open"})
    live.store.risk_plays.update_one({"_id": play["_id"]}, {"$push": {"updates": {
        "at": utcnow(), "by": "usr_csm1", "note": "Sponsor agreed a recovery plan", "status": "Open"}}})
    plan = live.store.success_plans.find_one({})
    objectives = plan["objectives"]
    objectives[0]["evidence"] = "QBR deck, slide 4"
    live.store.success_plans.update_one({"_id": plan["_id"]}, {"$set": {"objectives": objectives}})
    # import (every record checked against contract 1.3.0 by the HTTP client)
    ops = user("csu_ops1")
    out = success_plans.import_from_crm(db, live.crm, ops)
    assert out["imported"] == live.store.success_plans.count_documents({})
    copied = success_plans.get(db, plan["account_id"])
    assert copied["crm_id"] == plan["_id"] and copied["objectives"][0]["evidence"] == "QBR deck, slide 4"
    out = risk_plays.import_from_crm(db, live.crm, ops)
    assert out["imported"] == live.store.risk_plays.count_documents({})
    assert out["open"] == live.store.risk_plays.count_documents({"status": "Open"})
    ex = db.playbook_executions.find_one({"crm_risk_play_id": play["_id"]})
    assert ex["status"] == "running" and ex["waiting"]["kind"] == "task"
    assert any(e.get("detail") == "Sponsor agreed a recovery plan" for e in ex["step_log"])
    escalated = live.store.risk_plays.find_one({"escalated": True})
    if escalated:
        assert db.playbook_executions.find_one({"crm_risk_play_id": escalated["_id"]})["escalated_to"]
    assert risk_plays.import_from_crm(db, live.crm, ops)["already"] == out["imported"]
    # before the cutover the CSP copies are read-only
    sam = user("csu_csm1")
    grant = access.grant_for(db, live.crm, sam)
    if play["owner_id"] == "usr_csm1":
        with pytest.raises(Invalid, match="CRM still owns risk plays"):
            tasks.complete(db, sam, grant, ex["waiting"]["task_id"])
    # cutover: the CRM hands both to the CSP and refuses its own changes from then on
    live.give_csp("success_plans", "risk_plays")
    db.meta.delete_one({"_id": "crm_ownership"})
    assert ownership(db, live.crm, capability="risk_plays") == "csp"
    vp = live.store.users.find_one({"_id": "usr_vpcx"})
    crm_vp = CrmUser(id=vp["_id"], email=vp["email"], name=vp["name"], role=vp["role"])
    with pytest.raises(CrmValidationError, match="managed in the CSP"):
        crm_health.update_risk_play(live.store, crm_vp, play["_id"], "x", "Resolved", None)
    with pytest.raises(CrmValidationError, match="managed in the CSP"):
        crm_health.save_success_plan(live.store, crm_vp, plan["account_id"], {"objective": "New"})
    if play["owner_id"] == "usr_csm1":
        tasks.complete(db, sam, grant, ex["waiting"]["task_id"])
        assert executions.get(db, ex["_id"])["status"] == "completed"
    # the CRM page shows its history read-only with the open count
    crm_ui = TestClient(live.crm._http.app)
    tok = re.search(r'name="csrf_token" value="([^"]+)"', crm_ui.get("/login").text).group(1)
    crm_ui.post("/auth/dev", data={"csrf_token": tok, "user_id": "usr_vpcx"}, follow_redirects=False)
    page = crm_ui.get(f"/accounts/{play['account_id']}?tab=success").text
    assert "open playbook" in page and "moved to the CSP" in page
    assert "Open at-risk playbook" not in page and 'value="risk_update"' not in page


# ---- V2 Phase 10: survey results (contract 1.5.0, CSP-D-188, Fake-CRM T-32) ---------------------------------

def _live_result(live, rid: str, anonymity: str = "none", **over) -> dict:
    acc = _customer_of(live, "usr_csm1")["_id"]
    con = live.store.account_contacts.find_one({"account_id": acc})["contact_id"]
    named = anonymity == "none"
    body = {"survey_id": "srv_LIVE0001", "survey_version_id": "srvv_LIVE0001", "survey_version": 1,
            "anonymity": anonymity, "account_id": acc, "site_id": None, "contact_id": con if named else None,
            "invitation": {"invitation_id": rid, "channel": "email", "status": "responded",
                           "sent_at": "2026-12-01T15:00:00Z", "opened_at": None,
                           "responded_at": "2026-12-02T09:15:00Z", "expires_at": None} if named else None,
            "response": {"response_id": "srr_LIVE0001" if named else rid, "completed_on": "2026-12-02",
                         "completed_at": "2026-12-02T09:15:00Z" if named else None, "score": 9,
                         "category": "Promoter",
                         "answers": [{"question_key": "q2", "question_text": "Main reason for your score",
                                      "kind": "text", "value": "Synthetic live comment"}]},
            "csp_url": None}
    body.update(over)
    return body


def test_survey_results_reach_the_real_crm_once_and_read_only(live):
    from csp.services import survey_projection
    db = live.csp_db
    sid = db.surveys.find_one({"status": "published"})["_id"]
    assert survey_projection.project_survey(db, sid)
    assert survey_projection._offer(db, "survey_result", "sdi_LIVE0001", _live_result(live, "sdi_LIVE0001"))
    assert survey_projection._offer(db, "survey_result", "srr_HIDE0001", _live_result(live, "srr_HIDE0001",
                                                                                      "hide_person"))
    assert not survey_projection._offer(db, "survey_result", "sdi_LIVE0001", _live_result(live, "sdi_LIVE0001"))
    assert outbox.deliver(db, live.crm) == {"sent": 3}
    stored = live.store.survey_results.find_one({"_id": "sdi_LIVE0001"})
    assert stored["contact_id"] and stored["response"]["answers"][0]["value"] == "Synthetic live comment"
    hidden = live.store.survey_results.find_one({"_id": "srr_HIDE0001"})
    assert hidden["contact_id"] is None and hidden["invitation"] is None
    assert live.store.survey_projections.find_one({"_id": sid})
    # a body that would identify a hidden respondent is refused by the CRM and shows as failed in both systems
    bad = _live_result(live, "srr_HIDE0002", "hide_person")
    bad["contact_id"] = _live_result(live, "x")["contact_id"]
    survey_projection._offer(db, "survey_result", "srr_HIDE0002", bad)
    assert outbox.deliver(db, live.crm) == {"failed": 1}
    assert db.survey_projection_state.find_one({"_id": "srr_HIDE0002"})["status"] == "failed"
    assert live.store.sync_events.find_one({"connector": "csp_surveys", "external_id": "srr_HIDE0002",
                                            "status": "failed"})
    # the reconciliation read lists what the CRM holds, and what a CRM administrator asked to have re-sent
    page = live.crm.survey_versions(integration(), "survey_result")
    assert page["items"] == [{"id": "sdi_LIVE0001", "version": 1}, {"id": "srr_HIDE0001", "version": 1}]
    assert page["resend"] == [] and page["next_after"] is None
    from crm.services import integrations as crm_integrations
    event = live.store.sync_events.find_one({"connector": "csp_surveys", "status": "failed"})
    admin = CrmUser.from_doc(live.store.users.find_one({"_id": "usr_admin"}))
    crm_integrations.retry(live.store, admin, event["_id"])
    assert live.crm.survey_versions(integration(), "survey_result")["resend"] == ["srr_HIDE0002"]
    assert live.crm.survey_versions(integration(), "survey")["items"][0]["id"] == sid
    assert live.store.audit_log.count_documents({"action": "survey_result_projection"}) == 2
