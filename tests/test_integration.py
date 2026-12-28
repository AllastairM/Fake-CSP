"""CRM integration (guide Phase 3) against the fake CRM client: signed event receiver,
durable inbox, resumable sync, reconciliation, write-back outbox, scheduler and the
Integration health page. Live tests against Fake-CRM itself are in test_live_crm.py."""
from __future__ import annotations

import base64
import json
import time
from datetime import timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from csp.crm_client import (
    CrmConflict,
    CrmContractError,
    CrmCursorExpired,
    CrmForbidden,
    CrmRejected,
    CrmUnavailable,
    integration,
)
from csp.crm_client.fake import FakeCrmClient
from csp.crm_client.http import HttpCrmClient, load_signing_key
from csp.db import utcnow
from csp.integration import cache, inbox, outbox, receiver, sync, worker

from .conftest import TEST_SIGNING_KEY, csrf_of, make_settings

SECRET, OLD_SECRET = "evt-secret-test", "evt-secret-old"
SETTINGS = make_settings(crm_event_secret=SECRET, crm_event_secret_previous=OLD_SECRET)


@pytest.fixture
def crm():
    return FakeCrmClient()


def account(crm, n=0):
    return crm._data["accounts"][n]


def event(rid: str, version: int, obj: str = "account", etype: str = "account.updated", n: int = 1) -> dict:
    return {"id": f"evt_01JF3Q8T6M2Y9W4K7B5N1C{n:04d}", "type": etype, "occurred_at": "2026-12-09T14:05:00Z",
            "source": "fake-crm", "schema_version": "1.0",
            "record": {"object": obj, "id": rid, "account_id": rid if obj == "account" else None, "version": version},
            "changed_fields": ["website"], "data_region": "us-east-1", "synthetic": True}


def signed(ev: dict, secret: str = SECRET, ts: int | None = None, body: bytes | None = None):
    body = body if body is not None else json.dumps(ev).encode()
    ts = str(int(time.time()) if ts is None else ts)
    return {"x-crm-event-id": ev["id"], "x-crm-timestamp": ts,
            "x-crm-signature": receiver.sign(secret, ts, body)}, body


# ---- receiver ------------------------------------------------------------------------------

def test_valid_event_is_stored_once(db, crm):
    ev = event(account(crm)["id"], 2)
    headers, body = signed(ev)
    assert receiver.receive(db, SETTINGS, headers, body) == (202, {"accepted": True, "id": ev["id"]})
    assert receiver.receive(db, SETTINGS, headers, body) == (200, {"duplicate": True})
    assert db.event_inbox.count_documents({}) == 1
    stored = db.event_inbox.find_one()
    assert stored["status"] == "received" and stored["record"]["version"] == 2


def test_previous_secret_is_accepted_during_rotation(db, crm):
    headers, body = signed(event(account(crm)["id"], 2), secret=OLD_SECRET)
    assert receiver.receive(db, SETTINGS, headers, body)[0] == 202


@pytest.mark.parametrize("change, status", [
    ({"secret": "wrong"}, 401),
    ({"skew": -301}, 401),
    ({"skew": 301}, 401),
])
def test_bad_signature_or_timestamp_is_refused(db, crm, change, status):
    ts = int(time.time()) + change["skew"] if "skew" in change else None  # computed when the test runs
    headers, body = signed(event(account(crm)["id"], 2), secret=change.get("secret", SECRET), ts=ts)
    assert receiver.receive(db, SETTINGS, headers, body)[0] == status
    assert db.event_inbox.count_documents({}) == 0


def test_tampered_body_is_refused(db, crm):
    ev = event(account(crm)["id"], 2)
    headers, _ = signed(ev)
    tampered = json.dumps({**ev, "record": {**ev["record"], "version": 99}}).encode()
    assert receiver.receive(db, SETTINGS, headers, tampered)[0] == 401


def test_malformed_events_are_refused(db, crm):
    ev = event(account(crm)["id"], 2)
    headers, body = signed(ev, body=b"x" * (64 * 1024 + 1))
    assert receiver.receive(db, SETTINGS, headers, body)[0] == 400
    headers, body = signed(ev, body=b"not json")
    assert receiver.receive(db, SETTINGS, headers, body)[0] == 400
    headers, body = signed(ev)
    assert receiver.receive(db, SETTINGS, {**headers, "x-crm-event-id": "evt_other"}, body)[0] == 400
    bad = {**ev, "record": {**ev["record"], "email": "x@example.com"}}  # field values are never allowed
    headers, body = signed(bad)
    code, payload = receiver.receive(db, SETTINGS, headers, body)
    assert code == 422 and payload["errors"]
    rejection = db.event_rejections.find_one()
    assert rejection["event_id"] == ev["id"] and "x@example.com" not in json.dumps(rejection, default=str)
    assert db.event_inbox.count_documents({}) == 0


def test_receiver_needs_a_secret(db, crm):
    headers, body = signed(event(account(crm)["id"], 2))
    assert receiver.receive(db, make_settings(), headers, body)[0] == 503


def test_endpoint_needs_no_session_or_csrf(app_factory, db, crm):
    from fastapi.testclient import TestClient
    c = TestClient(app_factory(crm_event_secret=SECRET))
    ev = event(account(crm)["id"], 2)
    headers, body = signed(ev)
    r = c.post("/integrations/crm/events", content=body, headers=headers)
    assert r.status_code == 202 and r.json()["id"] == ev["id"]
    assert c.post("/integrations/crm/events", content=body, headers=headers).json() == {"duplicate": True}
    assert c.post("/integrations/crm/events", content=body, headers={**headers, "x-crm-signature": "v1=00"}
                  ).status_code == 401


# ---- inbox -----------------------------------------------------------------------------------

def _inbox_event(db, ev):
    headers, body = signed(ev)
    assert receiver.receive(db, SETTINGS, headers, body)[0] == 202


def test_event_refreshes_the_cache_and_duplicates_do_no_work(db, crm):
    acc = account(crm)
    _inbox_event(db, event(acc["id"], acc["version"], n=1))
    _inbox_event(db, event(acc["id"], acc["version"], n=2))  # a second event for the same version
    out = inbox.run(db, crm)
    assert out == {"processed": 1, "ignored_stale": 1}
    cached = cache.get(db, "account", acc["id"])
    assert cached["version"] == acc["version"] and cached["record"]["display_name"] == acc["display_name"]
    assert "phi_notes" not in json.dumps(cached, default=str)
    done = db.event_inbox.find_one({"_id": event(acc["id"], 1, n=1)["id"]})
    assert done["status"] == "processed" and done["expires_at"] > utcnow() + timedelta(days=6)


def test_older_data_never_overwrites_newer(db, crm):
    acc = account(crm)
    cache.upsert(db, "account", {"id": acc["id"], "version": acc["version"] + 5, "updated_at": None,
                                 "record": {"id": acc["id"], "display_name": "newer"}}, "sync")
    _inbox_event(db, event(acc["id"], acc["version"]))
    assert inbox.run(db, crm) == {"ignored_stale": 1}
    assert cache.get(db, "account", acc["id"])["record"]["display_name"] == "newer"


def test_record_gone_from_crm_becomes_a_tombstone(db, crm):
    _inbox_event(db, event("acc_99999", 3, etype="account.archived"))
    assert inbox.run(db, crm) == {"processed": 1}
    tomb = cache.get(db, "account", "acc_99999")
    assert tomb["deleted"] is True and tomb["record"] is None


class Down(FakeCrmClient):
    def sync_page(self, *a, **kw):
        raise CrmUnavailable("down")


def test_crm_outage_is_retried_then_dead_lettered_then_retried_by_ops(db, crm, user):
    acc = account(crm)
    _inbox_event(db, event(acc["id"], acc["version"]))
    clock = [(utcnow() + timedelta(seconds=1)).replace(microsecond=0)]
    assert inbox.run(db, Down(), now_fn=lambda: clock[0]) == {"retry_wait": 1}
    ev = db.event_inbox.find_one()
    assert ev["status"] == "retry_wait" and ev["next_attempt_at"] - clock[0] == timedelta(seconds=30)
    assert inbox.run(db, Down(), now_fn=lambda: clock[0]) == {}  # not due yet
    for _ in range(9):
        clock[0] += timedelta(hours=2)
        inbox.run(db, Down(), now_fn=lambda: clock[0])
    ev = db.event_inbox.find_one()
    assert ev["status"] == "dead_letter" and ev["attempts"] == 10
    inbox.retry_dead_letter(db, user("csu_ops1"), ev["_id"])
    assert db.audit_log.find_one({"action": "integration_retry", "record_id": ev["_id"]})
    assert inbox.run(db, crm) == {"processed": 1}


def test_a_leased_event_is_not_claimed_twice(db, crm):
    _inbox_event(db, event(account(crm)["id"], 1))
    now = utcnow()
    assert inbox.claim(db, "w1", now) is not None
    assert inbox.claim(db, "w2", now) is None
    assert inbox.claim(db, "w2", now + inbox.LEASE + timedelta(seconds=1)) is not None  # w1 died


# ---- sync and reconciliation -----------------------------------------------------------------

class FailsAfter(FakeCrmClient):
    """Fails every sync call after `ok` successful pages."""

    def __init__(self, ok: int):
        super().__init__()
        self.ok, self.calls = ok, 0

    def sync_page(self, *a, **kw):
        self.calls += 1
        if self.calls > self.ok:
            raise CrmUnavailable("down mid-pass")
        return super().sync_page(*a, **kw)


def test_full_sync_fills_the_cache(db, crm):
    run = sync.sync_object(db, crm, "account")
    assert run["status"] == "succeeded" and run["inserted"] == len(crm._data["accounts"])
    cp = db.sync_checkpoints.find_one({"_id": "account"})
    assert cp["watermark"] and cp["cursor"] is None and cp["lease_owner"] is None
    again = sync.sync_object(db, crm, "account")  # overlap re-reads are harmless
    assert again["updated_since"] and again["inserted"] == 0 and again["updated"] == 0


KEPT = "Customer,Former Customer"  # contract 1.6.0: the fake CRM binds a cursor to its account types


def test_failed_sync_resumes_from_its_last_page(db, monkeypatch):
    monkeypatch.setattr(sync, "PAGE_SIZE", 5)
    flaky = FailsAfter(ok=2)
    first = sync.sync_object(db, flaky, "account")
    assert first["status"] == "failed" and first["items"] == 10
    cp = db.sync_checkpoints.find_one({"_id": "account"})
    assert cp["cursor"] == f"{KEPT}:10" and cp["lease_owner"] is None and cp["last_error"] == "down mid-pass"
    second = sync.sync_object(db, FakeCrmClient(), "account")
    assert second["status"] == "succeeded" and second["resumed_from_cursor"] is True
    assert second["items"] == len(flaky._data["accounts"]) - 10
    assert db.crm_accounts.count_documents({}) == len(flaky._data["accounts"])


def test_expired_cursor_restarts_the_pass(db, monkeypatch):
    monkeypatch.setattr(sync, "PAGE_SIZE", 5)

    class Expired(FakeCrmClient):
        def sync_page(self, acting, obj, updated_since=None, cursor=None, ids=None, limit=200, region=None,
                      account_types=None):
            if cursor == f"{KEPT}:10":
                raise CrmCursorExpired("old cursor")
            return super().sync_page(acting, obj, updated_since, cursor, ids, limit, region, account_types)

    db.sync_checkpoints.insert_one({"_id": "account", "watermark": None, "cursor": f"{KEPT}:10", "pass_since": None,
                                    "lease_owner": None, "lease_expires_at": None})
    run = sync.sync_object(db, Expired(), "account")
    assert run["status"] == "failed"  # the restarted pass reaches cursor 10 again and it is still refused
    run = sync.sync_object(db, FakeCrmClient(), "account")
    assert run["status"] == "succeeded"


def test_a_held_lease_blocks_a_second_worker(db, crm):
    db.sync_checkpoints.insert_one({"_id": "account", "lease_owner": "other", "lease_expires_at":
                                    utcnow() + timedelta(minutes=5)})
    with pytest.raises(sync.LeaseHeld):
        sync.sync_object(db, crm, "account")
    assert sync.sync_all(db, crm, objects=("account",)) == {"account": "skipped (another worker holds the lease)"}


def test_reconciliation_repairs_drift_and_alerts(db, crm):
    sync.sync_object(db, crm, "account")
    gone = account(crm, 0)["id"]
    db.crm_accounts.delete_one({"_id": gone})
    db.crm_accounts.insert_one({"_id": "acc_ghost", "version": 1, "deleted": False, "record": {}, "account_id": None})
    run = sync.reconcile_object(db, crm, "account")
    assert run["status"] == "succeeded"
    assert run["reconcile"]["missing_or_older"] == 1 and run["reconcile"]["extra_in_cache"] == 1
    assert cache.get(db, "account", gone)["deleted"] is False
    assert cache.get(db, "account", "acc_ghost")["deleted"] is True
    assert db.integration_alerts.find_one({"kind": "reconcile_drift", "object": "account"})
    clean = sync.reconcile_object(db, crm, "account")
    assert clean["reconcile"]["drift_pct"] == 0


# ---- write-back outbox ---------------------------------------------------------------------

def _owned(crm):
    crm.ownership.update({"csm_assignment": "csp", "health": "csp"})
    return crm


def test_csm_assignment_is_queued_audited_and_delivered(db, crm, user):
    vp = user("csu_vpcx")
    db.users.update_one({"_id": "csu_vpcx"}, {"$set": {"crm_user_id": "usr_vpcx"}})
    vp = user("csu_vpcx")
    acc = account(crm)["id"]
    entry = outbox.queue_csm_assignment(db, vp, acc, "usr_csm2", "Territory rebalance", backup_csm_id="usr_csm3")
    assert entry["body"]["assignment_version"] == 1 and entry["body"]["assigned_by"] == "usr_vpcx"
    assert db.audit_log.find_one({"action": "csm_assignment_writeback_queued", "record_id": acc})
    assert outbox.deliver(db, _owned(crm)) == {"sent": 1}
    sent = db.crm_outbox.find_one({"_id": entry["_id"]})
    assert sent["status"] == "sent" and sent["result"]["stored_version"] == 1
    assert db.audit_log.find_one({"action": "csm_assignment_writeback_sent", "record_id": acc})


def test_unlinked_user_cannot_queue_an_assignment(db, crm, user):
    with pytest.raises(ValueError):
        outbox.queue_csm_assignment(db, user("csu_ops1"), account(crm)["id"], "usr_csm2", "x")


def test_write_while_crm_owns_the_capability_fails_and_is_audited(db, crm, user):
    acc = account(crm)["id"]
    outbox.queue_health_summary(db, user("csu_vpcx"), acc, 54, "At Risk", utcnow(), "hmd_1", 3)
    assert outbox.deliver(db, crm) == {"failed": 1}
    entry = db.crm_outbox.find_one()
    assert entry["last_error"].startswith("not_owner")
    assert db.audit_log.find_one({"action": "health_summary_writeback_failed"})
    _owned(crm)
    outbox.retry_failed(db, user("csu_ops1"), entry["_id"])
    assert outbox.deliver(db, crm) == {"sent": 1}


def test_an_older_write_is_superseded(db, crm, user):
    acc = account(crm)["id"]
    first = outbox.queue_health_summary(db, user("csu_vpcx"), acc, 60, "Monitor", utcnow(), "hmd_1", 3)
    second = outbox.queue_health_summary(db, user("csu_vpcx"), acc, 55, "At Risk", utcnow(), "hmd_1", 3)
    assert second["body"]["summary_version"] == first["body"]["summary_version"] + 1
    assert second["body"]["crm_status"] == "Red"
    db.crm_outbox.update_one({"_id": first["_id"]}, {"$set": {"next_attempt_at": utcnow() + timedelta(hours=1)}})
    assert outbox.deliver(db, _owned(crm)) == {"sent": 1}  # the newer one lands first
    db.crm_outbox.update_one({"_id": first["_id"]}, {"$set": {"next_attempt_at": utcnow()}})
    assert outbox.deliver(db, crm) == {"superseded": 1}


def test_csql_is_created_once(db, crm, user):
    body = {"account_id": next(a["id"] for a in crm._data["accounts"] if a["account_type"] == "Customer"),
            "csql_id": "csq_01JF3Q8T6M2Y9W4K7B5N1C0D2E", "name": "Add 50 seats", "expansion_type": "Additional users",
            "estimated_arr_usd": 25000, "expected_close_date": "2027-03-31", "business_need": "More clinicians",
            "originator_id": "usr_csm1"}
    first = outbox.queue_csql(db, user("csu_csm1"), body)
    again = outbox.queue_csql(db, user("csu_csm1"), body)
    assert first["_id"] == again["_id"] and db.crm_outbox.count_documents({}) == 1
    assert outbox.deliver(db, crm) == {"sent": 1}
    opp = db.crm_outbox.find_one()["result"]["opportunity_id"]
    # the response was lost: the same request again is a replay, not a second opportunity
    db.crm_outbox.update_one({}, {"$set": {"status": "pending", "next_attempt_at": utcnow()}})
    assert outbox.deliver(db, crm) == {"sent": 1}
    result = db.crm_outbox.find_one()["result"]
    assert result["opportunity_id"] == opp and result["replayed"] is True
    assert len(crm._writes["csql"]) == 1


def test_contract_invalid_write_is_never_sent(db, crm, user):
    body = {"account_id": account(crm)["id"], "csql_id": "csq_01JF3Q8T6M2Y9W4K7B5N1C0D2F", "name": "x",
            "expansion_type": "Upsell", "estimated_arr_usd": 1, "expected_close_date": "2027-03-31",
            "business_need": "x", "originator_id": "usr_csm1", "discount_pct": 50}
    outbox.queue_csql(db, user("csu_csm1"), body)
    client = HttpCrmClient("http://crm.invalid/api/service/v1", "k", TEST_SIGNING_KEY,
                           http=httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail("sent"))))
    assert outbox.deliver(db, client) == {"failed": 1}
    assert "additionalProperties" in db.crm_outbox.find_one()["last_error"]


def test_outage_is_retried_with_backoff_then_given_up(db, crm, user):
    class Unreachable(FakeCrmClient):
        def put_health_summary(self, *a, **kw):
            raise CrmUnavailable("down")

    outbox.queue_health_summary(db, user("csu_vpcx"), account(crm)["id"], 90, "Healthy", utcnow(), "hmd_1", 3)
    clock = [(utcnow() + timedelta(seconds=1)).replace(microsecond=0)]
    for attempt in range(1, outbox.MAX_ATTEMPTS + 1):
        out = outbox.deliver(db, Unreachable(), now_fn=lambda: clock[0])
        assert out == ({"retry_wait": 1} if attempt < outbox.MAX_ATTEMPTS else {"failed": 1})
        clock[0] += timedelta(hours=2)
    assert db.crm_outbox.find_one()["last_error"].startswith("gave up after 8 attempts")


# ---- scheduler -----------------------------------------------------------------------------

def test_jobs_run_when_due_and_only_once(db, crm):
    assert sorted(worker.run_due(db, crm, "w1")) == sorted(worker.JOBS)
    assert worker.run_due(db, crm, "w1") == []
    job = db.jobs.find_one({"_id": "sync"})
    assert job["last_status"] == "succeeded" and job["next_run_at"] > utcnow() + timedelta(minutes=14)
    assert worker.run_job(db, crm, "sync", "w1", force=True)["last_status"] == "succeeded"
    db.jobs.update_one({"_id": "sync"}, {"$set": {"lease_owner": "w2", "lease_expires_at": utcnow() + timedelta(minutes=5)}})
    assert worker.run_job(db, crm, "sync", "w1", force=True) is None


def test_failed_job_is_recorded(db, crm, monkeypatch):
    def boom(*a):
        raise RuntimeError("bug")
    monkeypatch.setitem(worker.JOBS, "sync", (timedelta(minutes=15), boom, "Incremental sync from the CRM"))
    job = worker.run_job(db, crm, "sync", "w1", force=True)
    assert job["last_status"] == "failed" and job["last_error"] == "RuntimeError" and job["lease_owner"] is None


# ---- integration health page ---------------------------------------------------------------

def test_ops_can_see_and_run_jobs(client_for, db):
    c = client_for("csu_ops1")
    html = c.get("/integration-health").text
    assert "Integration health" in html and "Run now" in html
    before = db.sync_runs.count_documents({"kind": "sync"})  # the test app's startup sync
    r = c.post("/integration-health/jobs/sync", data={"csrf_token": csrf_of(c, "/integration-health")},
               follow_redirects=False)
    assert r.status_code == 303
    assert db.audit_log.find_one({"action": "integration_job_run", "record_id": "sync"})
    assert db.sync_runs.count_documents({"kind": "sync"}) == before + len(sync.OBJECTS)
    assert "account" in c.get("/integration-health").text


def test_leaders_and_managers_can_run_jobs(client_for):  # CSP-D-170
    for uid in ("csu_vpcx", "csu_csm5"):
        c = client_for(uid)
        html = c.get("/integration-health").text
        assert "Integration health" in html and "Run now" in html


def test_csm_cannot_see_the_page(client_for):
    c = client_for("csu_csm1")
    assert c.get("/integration-health").status_code == 403
    assert "Integration health" not in c.get("/").text


def test_run_needs_csrf(client_for, db):
    c = client_for("csu_ops1")
    before = db.sync_runs.count_documents({})
    r = c.post("/integration-health/jobs/sync", data={"csrf_token": "wrong"}, follow_redirects=False)
    assert r.status_code == 303 and db.sync_runs.count_documents({}) == before


# ---- HTTP client (mock transport) ----------------------------------------------------------

def _client(handler, **kw):
    return HttpCrmClient("https://crm.example/api/service/v1", "svc-key", TEST_SIGNING_KEY, kid="k9",
                         http=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None, **kw)


META = {"contract_version": "1.4.0", "server_time": "2026-12-09T10:00:00Z",
        "ownership": {"csm_assignment": "crm", "health": "crm", "success_plans": "crm", "risk_plays": "crm"}}


def _b64d(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def test_every_request_has_a_fresh_signed_assertion(monkeypatch):
    from csp import log
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=META)

    token = log.REQUEST_ID.set("req-123")
    try:
        c = _client(handler)
        c.get_meta()
        c.get_meta()
    finally:
        log.REQUEST_ID.reset(token)
    assert {r.headers["authorization"] for r in seen} == {"Bearer svc-key"}
    assert seen[0].headers["x-request-id"] == "req-123"
    a, b = (r.headers["x-csp-assertion"] for r in seen)
    assert a != b
    header, claims, sig = a.split(".")
    assert json.loads(_b64d(header)) == {"alg": "EdDSA", "typ": "JWT", "kid": "k9"}
    c = json.loads(_b64d(claims))
    assert c["iss"] == "fake-csp" and c["aud"] == "fake-crm-service-api" and c["ctx"] == "integration"
    assert c["htm"] == "GET" and c["htu"] == "/api/service/v1/meta" and 0 < c["exp"] - c["iat"] <= 60
    public = load_signing_key(TEST_SIGNING_KEY).public_key()
    public.verify(_b64d(sig), f"{header}.{claims}".encode())  # raises if the signature is wrong
    assert public.public_bytes(Encoding.Raw, PublicFormat.Raw)


def test_act_claim_names_the_csp_user():
    seen = []
    c = _client(lambda r: seen.append(r) or httpx.Response(200, json=META))
    c._request("GET", "/meta", integration(on_behalf_of="csu_vpcx", crm_user_id="usr_vpcx"))
    claims = json.loads(_b64d(seen[0].headers["x-csp-assertion"].split(".")[1]))
    assert claims["act"] == {"csp_user_id": "csu_vpcx", "crm_user_id": "usr_vpcx"}


def test_retries_honour_retry_after_then_succeed():
    calls, sleeps = [], []
    responses = [httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(503), httpx.Response(200, json=META)]

    def handler(request):
        calls.append(request)
        return responses[len(calls) - 1]

    c = HttpCrmClient("https://crm.example/api/service/v1", "k", TEST_SIGNING_KEY,
                      http=httpx.Client(transport=httpx.MockTransport(handler)), sleep=sleeps.append)
    assert c.get_meta()["contract_version"] == "1.4.0"
    assert sleeps == [2.0, 1.0] and len({r.headers["x-csp-assertion"] for r in calls}) == 3


@pytest.mark.parametrize("status, body, exc", [
    (409, {"code": "version_conflict", "detail": "newer", "current_version": 7}, CrmConflict),
    (410, {"code": "cursor_expired", "detail": "old"}, CrmCursorExpired),
    (422, {"code": "validation_failed", "detail": "bad", "errors": ["x"]}, CrmRejected),
    (401, {"code": "assertion_user", "detail": "no such user"}, CrmForbidden),
    (401, {"code": "service_key", "detail": "bad key"}, CrmUnavailable),
    (500, {"code": "internal"}, CrmUnavailable),
])
def test_error_mapping(status, body, exc):
    c = _client(lambda r: httpx.Response(status, json=body), max_retries=0)
    with pytest.raises(exc) as info:
        c.get_meta()
    if exc is CrmConflict:
        assert info.value.code == "version_conflict" and info.value.current_version == 7


def test_off_contract_response_is_refused():
    c = _client(lambda r: httpx.Response(200, json={**META, "contract_version": 1}))
    with pytest.raises(CrmContractError):
        c.get_meta()
    assert c.status()["ok"] is False
