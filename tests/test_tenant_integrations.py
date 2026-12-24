"""V2 Phase 8: tenant integrations. Tenants' own email providers and AI engines, credentials in the secret store.

Gate: credentials stay in the secret store and never appear in pages, logs, audit entries, exports or configuration
packages; one tenant's provider or engine is never used for another tenant; every request to a tenant's engine passes
the approved sources, data classes and regional checks; a failing provider or engine fails safe and visibly; the
built-in engine and the outbox keep working for tenants that connect nothing. No request leaves the test process:
every adapter runs against a mock transport.
"""
from __future__ import annotations

import copy
import json
import logging
import re
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from csp import config as csp_config
from csp.config_studio import packages
from csp.db import migrations, new_id, utcnow
from csp.integration import cache
from csp.security import CurrentUser, Forbidden
from csp.services import ai, ai_engines, demo, integrations, intelligence, prompts, survey_mail, survey_sends, workqueue
from csp.tenancy import secrets

from .conftest import csrf_of, make_settings, make_tenant

ADMIN, OPS, CSM = "csu_admin", "csu_ops1", "csu_csm1"
NOVAGEN = "acc_00001"
SECRET = "S3cret-Test-Credential-9f2c"  # synthetic; must never appear anywhere but the secret store


def _user(db, uid) -> CurrentUser:
    return CurrentUser.from_doc(db.users.find_one({"_id": uid}))


class Recorder:
    """A mock HTTP transport: records each request and answers with `respond(request)`."""

    def __init__(self, respond=None):
        self.requests: list[httpx.Request] = []
        self.respond = respond or (lambda req: httpx.Response(202, json={}))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


class FakeSMTP:
    sent: list = []
    logins: list = []

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        pass

    def login(self, u, p):
        FakeSMTP.logins.append(u)

    def noop(self):
        pass

    def send_message(self, em):
        FakeSMTP.sent.append(em)


@pytest.fixture(autouse=True)
def store():
    saved = dict(secrets._STATE)
    s = secrets.MemoryStore()
    secrets._STATE.update(store=s, production=False)
    yield s
    secrets._STATE.clear()
    secrets._STATE.update(saved)


@pytest.fixture
def http():
    rec = Recorder()
    integrations.set_transports(http=rec.client(), smtp=FakeSMTP)
    FakeSMTP.sent, FakeSMTP.logins = [], []
    yield rec
    integrations.set_transports()


@pytest.fixture(autouse=True)
def outbox():
    saved = dict(survey_mail._STATE)
    survey_mail._STATE.update(sender=survey_mail.OutboxSender(), keep_links=True)
    yield
    survey_mail._STATE.clear()
    survey_mail._STATE.update(saved)


def _connect(db, type_key="sendgrid", **form):
    base = {"sendgrid": {"name": "Our SendGrid", "from_address": "surveys@tenant.example.com", "api_key": SECRET},
            "smtp": {"name": "Our SMTP", "host": "smtp.tenant.example.com", "port": "587", "username": "svc",
                     "from_address": "surveys@tenant.example.com", "password": SECRET},
            "anthropic": {"name": "Our Claude", "model": "claude-sonnet-5-5", "processing_region": "us-east-1",
                          "api_key": SECRET},
            "openai_compatible": {"name": "Self-hosted", "base_url": "https://models.tenant.example.com/v1",
                                  "model": "local-model-1", "processing_region": "us-east-1", "api_key": SECRET}}
    return integrations.connect(db, _user(db, ADMIN), type_key, {**base[type_key], **form})


def _ready(db, doc):
    admin = _user(db, ADMIN)
    assert integrations.test(db, admin, doc["_id"])["ok"]
    if doc["kind"] == "ai":
        integrations.approve(db, admin, doc["_id"], {"confirm": "1"})
    return integrations.activate(db, admin, doc["_id"])


def _message(db, to="pat@customer.example.com") -> dict:
    now = utcnow()
    dist = {"_id": new_id("sdist"), "status": "pending", "account_id": NOVAGEN, "survey_id": "sv_x",
            "expires_at": now + timedelta(days=7)}
    db.survey_distributions.insert_one(dist)
    msg = {"_id": new_id("smsg"), "distribution_id": dist["_id"], "kind": "invite", "to": to, "subject": "How are we?",
           "body": "Please answer: https://csp.example.com/s/tok", "link": "https://csp.example.com/s/tok",
           "from_name": "Acme Success", "reply_to": "cs@tenant.example.com", "status": "queued", "account_id": NOVAGEN,
           "survey_id": "sv_x", "created_at": now}
    db.survey_messages.insert_one(msg)
    return msg


def _send(db, msg):
    survey_sends._send_message(db, {"args": {"message_id": msg["_id"]}}, utcnow())
    return db.survey_messages.find_one({"_id": msg["_id"]})


def _everything_stored(db) -> str:
    out = []
    for name in db.list_collection_names():
        out.extend(json.dumps(d, default=str) for d in db[name].find())
    return "\n".join(out)


# ---- the secret store ------------------------------------------------------------------------------------------

def test_tenant_secrets_are_bound_to_their_tenant(store):
    ref = secrets.put("tnt_a", "intg_1", "api_key", SECRET)
    assert ref.startswith("mem:") and SECRET not in ref
    assert secrets.resolve(ref, "tnt_a") == SECRET
    for other in ("tnt_b", None):
        with pytest.raises(secrets.SecretError) as exc:
            secrets.resolve(ref, other)
        assert SECRET not in str(exc.value) and ref not in str(exc.value)
    with pytest.raises(secrets.SecretError):
        secrets.delete(ref, "tnt_b")
    secrets.delete(ref, "tnt_a")
    with pytest.raises(secrets.SecretError):
        secrets.resolve(ref, "tnt_a")


def test_secret_references_refuse_unknown_schemes_and_platform_secrets_in_a_tenant(monkeypatch):
    monkeypatch.setenv("CSP_TEST_ENV_SECRET", "x")
    assert secrets.resolve("env:CSP_TEST_ENV_SECRET") == "x"
    for bad in ("vault:abc", SECRET, "aws-sm:somewhere-else/x", "mem:t/../x/y"):
        assert not secrets.valid_ref(bad)
        with pytest.raises(secrets.SecretError) as exc:
            secrets.resolve(bad, "tnt_a")
        assert SECRET not in str(exc.value)
    with pytest.raises(secrets.SecretError):
        secrets.resolve("aws-sm:fake-csp/platform/gmail", "tnt_a")


def test_memory_secrets_are_refused_in_production(store):
    ref = secrets.put("tnt_a", "intg_1", "api_key", SECRET)
    secrets._STATE["production"] = True
    with pytest.raises(secrets.SecretError):
        secrets.resolve(ref, "tnt_a")


def test_aws_secrets_manager_store_tags_the_tenant_and_keeps_deletions_recoverable():
    class NotFound(Exception):
        pass

    class FakeSM:
        exceptions = type("E", (), {"ResourceNotFoundException": NotFound})

        def __init__(self):
            self.values, self.calls = {}, []

        def put_secret_value(self, SecretId, SecretString):  # noqa: N803 - boto3's names
            if SecretId not in self.values:
                raise NotFound()
            self.values[SecretId] = SecretString

        def create_secret(self, Name, SecretString, Tags, Description):  # noqa: N803
            self.calls.append(("create", Name, Tags))
            self.values[Name] = SecretString

        def get_secret_value(self, SecretId):  # noqa: N803
            return {"SecretString": self.values[SecretId]}

        def delete_secret(self, SecretId, RecoveryWindowInDays):  # noqa: N803
            self.calls.append(("delete", SecretId, RecoveryWindowInDays))
            self.values.pop(SecretId)

    sm = FakeSM()
    secrets.set_store(secrets.AwsSecretsManagerStore("us-east-2", client=sm))
    ref = secrets.put("tnt_a", "intg_1", "api_key", SECRET)
    assert ref == "aws-sm:fake-csp/t/tnt_a/intg_1/api_key"
    assert sm.calls[0][2] == [{"Key": "app", "Value": "fake-csp"}, {"Key": "tenant", "Value": "tnt_a"}]
    secrets.put("tnt_a", "intg_1", "api_key", "rotated")  # an existing secret gets a new value, not a new secret
    assert secrets.resolve(ref, "tnt_a") == "rotated" and len([c for c in sm.calls if c[0] == "create"]) == 1
    secrets.delete(ref, "tnt_a")
    assert sm.calls[-1] == ("delete", "fake-csp/t/tnt_a/intg_1/api_key", 7)


def test_configuration_requires_aws_secrets_manager_in_production_and_a_reference_for_gmail():
    with pytest.raises(csp_config.ConfigError, match="SECRET_STORE=aws-sm"):
        csp_config.validate(make_settings(env="production", mongodb_uri="mongodb://db.example.com",
                                          cell_region="us-east-1", auth_mode="google", google_client_id="x",
                                          google_client_secret="y"))
    with pytest.raises(csp_config.ConfigError, match="approved provider"):
        csp_config.validate(make_settings(email_sender="gmail", gmail_address="csp@example.com",
                                          gmail_password_ref="env:GMAIL_PW"))
    for ref in (SECRET, "mem:t/tnt_a/intg_1/password", None):
        with pytest.raises(csp_config.ConfigError, match="GMAIL_APP_PASSWORD_REF"):
            csp_config.validate(make_settings(email_sender="gmail", email_provider_approved=True,
                                              gmail_address="csp@example.com", gmail_password_ref=ref))
    csp_config.validate(make_settings(email_sender="gmail", email_provider_approved=True,
                                      gmail_address="csp@example.com", gmail_password_ref="env:GMAIL_PW"))


def test_the_platform_gmail_sender_reads_its_password_from_the_store_and_fails_safe(monkeypatch):
    s = survey_mail._LazyGmail("csp-platform@example.com", "env:CSP_TEST_GMAIL_PW")
    with pytest.raises(survey_mail.DeliveryFailed, match="not in the secret store"):
        s.send(survey_mail.Message("pat@example.com", "Hi", "Body", "m1"))
    monkeypatch.setenv("CSP_TEST_GMAIL_PW", "app-password")
    monkeypatch.setattr(survey_mail.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    assert s.send(survey_mail.Message("pat@example.com", "Hi", "Body", "m1", "Acme", "cs@acme.example.com")) == "sent"
    em = FakeSMTP.sent[0]
    assert em["From"] == "Acme <csp-platform@example.com>" and em["Reply-To"] == "cs@acme.example.com"


# ---- connecting ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("field,value", [
    ("host", "localhost"), ("host", "169.254.169.254"), ("host", "10.0.0.5"), ("host", "mail.corp.internal"),
    ("host", "https://smtp.example.com"), ("port", "465"), ("from_address", "a@b"),
    ("from_address", "x@example.com\nBcc: y@example.com"), ("name", "<script>"),
])
def test_connect_refuses_unsafe_settings(db, field, value):
    with pytest.raises(integrations.Invalid) as exc:
        _connect(db, "smtp", **{field: value})
    assert field in exc.value.errors
    assert db.integrations.count_documents({}) == 0


@pytest.mark.parametrize("url", ["http://models.example.com/v1", "https://127.0.0.1/v1", "https://u:p@models.example.com",
                                 "https://models.example.com/v1?x=1", "https://localhost/v1"])
def test_connect_refuses_engine_endpoints_that_are_not_public_https(db, url):
    with pytest.raises(integrations.Invalid):
        _connect(db, "openai_compatible", base_url=url)


def test_only_administrators_manage_integrations(db, app_factory):
    with pytest.raises(Forbidden):  # CS Ops without the administrator flag
        integrations.connect(db, _user(db, OPS), "sendgrid", {"name": "x", "from_address": "a@example.com",
                                                              "api_key": SECRET})
    app = app_factory()
    for uid in (OPS, CSM):
        c = TestClient(app)
        assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False)
        assert c.get("/admin/integrations").status_code == 403
        r = c.post("/admin/integrations/new/sendgrid", data={"csrf_token": csrf_of(c, "/"), "name": "x",
                                                             "from_address": "a@example.com", "api_key": SECRET})
        assert r.status_code == 403
    assert db.integrations.count_documents({}) == 0
    assert db.audit_log.count_documents({"action": "permission_denied"}) >= 3


def test_credentials_never_appear_in_pages_logs_audit_exports_or_packages(db, app_factory, http, store, caplog):
    """Gate: credentials stay in the secret store."""
    caplog.set_level(logging.DEBUG)
    app = app_factory()
    c = TestClient(app)
    assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": ADMIN}, follow_redirects=False)
    tok = csrf_of(c, "/admin/integrations")
    # a form error is shown again without the credential
    r = c.post("/admin/integrations/new/sendgrid", data={"csrf_token": tok, "name": "Ours", "from_address": "bad",
                                                         "api_key": SECRET})
    assert r.status_code == 400 and SECRET not in r.text
    r = c.post("/admin/integrations/new/sendgrid", data={"csrf_token": tok, "name": "Ours",
                                                         "from_address": "surveys@tenant.example.com",
                                                         "api_key": SECRET}, follow_redirects=False)
    assert r.status_code == 303
    doc = db.integrations.find_one({})
    for action in ("test", "activate", "credentials"):
        data = {"csrf_token": tok, **({"api_key": SECRET + "-new"} if action == "credentials" else {})}
        c.post(f"/admin/integrations/{doc['_id']}/{action}", data=data, follow_redirects=False)
    page = c.get("/admin/integrations").text
    assert "Set (stored in the secret store)" in page and SECRET not in page and "mem:" not in page
    for path in ("/admin", "/surveys?view=outbox", "/audit", "/config"):
        assert SECRET not in c.get(path).text
    assert SECRET not in _everything_stored(db)
    assert SECRET not in caplog.text
    # configuration packages: a prompt that chose a tenant engine carries only the engine's id
    eng = _connect(db, "anthropic")
    key = prompts.CAPABILITIES["account_summary"].config_key
    from csp.config_studio import lifecycle
    p = copy.deepcopy(prompts.default_payload(prompts.CAPABILITIES["account_summary"]))
    p.update(provider=f"engine:{eng['_id']}", model="claude-sonnet-5-5")
    lifecycle.save_draft(db, _user(db, OPS), key, payload=p)
    lifecycle.test(db, _user(db, OPS), key)
    lifecycle.publish(db, _user(db, OPS), key)
    pkg = json.dumps(packages.export_package(db, _user(db, ADMIN), key), default=str)
    assert SECRET not in pkg and eng["_id"] in pkg
    assert sorted(store.names()) and all(SECRET not in n for n in store.names())


def test_disconnect_deletes_the_credentials_and_keeps_the_record(db, http, store):
    doc = _connect(db, "sendgrid")
    assert len(store.names()) == 1
    integrations.disconnect(db, _user(db, ADMIN), doc["_id"])
    after = db.integrations.find_one({"_id": doc["_id"]})
    assert store.names() == [] and after["status"] == "disconnected" and after["secret_refs"] == {}
    assert [a["action"] for a in db.audit_log.find({"record_id": doc["_id"]}).sort("at", 1)] == \
        ["integration_connected", "integration_disconnected"]


# ---- email -----------------------------------------------------------------------------------------------------

def test_outbox_keeps_working_when_nothing_is_connected(db, http):
    msg = _send(db, _message(db))
    assert msg["status"] == "delivered" and msg["sender"] == "outbox" and msg["integration_id"] is None
    assert http.requests == []


def test_a_provider_is_switched_on_only_after_a_successful_test(db, http):
    doc = _connect(db, "sendgrid")
    with pytest.raises(integrations.Invalid, match="Test the connection"):
        integrations.activate(db, _user(db, ADMIN), doc["_id"])
    http.respond = lambda req: httpx.Response(401)
    res = integrations.test(db, _user(db, ADMIN), doc["_id"])
    assert not res["ok"] and "refused the credentials" in res["reason"]
    with pytest.raises(integrations.Invalid):
        integrations.activate(db, _user(db, ADMIN), doc["_id"])


def test_survey_email_goes_through_the_tenants_provider_with_its_branding(db, http):
    doc = _ready(db, _connect(db, "sendgrid"))
    http.requests.clear()
    msg = _send(db, _message(db))
    assert msg["status"] == "sent" and msg["sender"] == "sendgrid" and msg["integration_id"] == doc["_id"]
    req = http.requests[0]
    assert str(req.url) == "https://api.sendgrid.com/v3/mail/send" and req.headers["authorization"] == f"Bearer {SECRET}"
    body = json.loads(req.content)
    assert body["from"] == {"email": "surveys@tenant.example.com", "name": "Acme Success"}
    assert body["reply_to"] == {"email": "cs@tenant.example.com"}
    assert integrations.health(db.integrations.find_one({"_id": doc["_id"]}))["word"] == "Working"


def test_switching_off_returns_survey_email_to_the_platform_sender(db, http):
    doc = _ready(db, _connect(db, "sendgrid"))
    integrations.deactivate(db, _user(db, ADMIN), doc["_id"])
    assert survey_mail.describe(db)["name"] == "outbox"
    http.requests.clear()
    assert _send(db, _message(db))["sender"] == "outbox" and http.requests == []


def test_only_one_provider_is_active(db, http):
    a = _ready(db, _connect(db, "sendgrid"))
    b = _ready(db, _connect(db, "smtp"))
    assert not db.integrations.find_one({"_id": a["_id"]})["active"] and integrations.active_email(db)["_id"] == b["_id"]
    _send(db, _message(db))
    assert FakeSMTP.sent and FakeSMTP.sent[-1]["From"] == "Acme Success <surveys@tenant.example.com>"


def test_a_failing_provider_keeps_the_message_queued_and_retries_it(db, http):
    """Gate: mail stays queued and is retried; the failure shows on the message and on the integration."""
    doc = _ready(db, _connect(db, "sendgrid"))
    http.respond = lambda req: httpx.Response(503)
    msg = _message(db)
    item_id = workqueue.enqueue(db, "survey.message", {"message_id": msg["_id"]}, max_attempts=2)
    item = workqueue.claim(db, "test", utcnow(), item_id)
    assert workqueue.run_one(db, item, "test") == "queued"
    m = db.survey_messages.find_one({"_id": msg["_id"]})
    assert m["status"] == "queued" and m["attempts"] == 1 and "answered 503" in m["error"]
    assert db.work_items.find_one({"_id": item_id})["run_after"] > utcnow()
    assert integrations.health(db.integrations.find_one({"_id": doc["_id"]}))["word"] == "Failing"
    # the next attempt succeeds
    http.respond = lambda req: httpx.Response(202)
    item = workqueue.claim(db, "test", utcnow() + timedelta(hours=2), item_id)
    assert workqueue.run_one(db, item, "test") == "succeeded"
    assert db.survey_messages.find_one({"_id": msg["_id"]})["status"] == "sent"
    assert integrations.health(db.integrations.find_one({"_id": doc["_id"]}))["word"] == "Working"


def test_a_message_that_never_gets_through_is_marked_failed_visibly(db, http):
    _ready(db, _connect(db, "sendgrid"))
    http.respond = lambda req: httpx.Response(500)
    msg = _message(db)
    item_id = workqueue.enqueue(db, "survey.message", {"message_id": msg["_id"]}, max_attempts=1)
    assert workqueue.run_one(db, workqueue.claim(db, "test", utcnow(), item_id), "test") == "dead"
    m = db.survey_messages.find_one({"_id": msg["_id"]})
    assert m["status"] == "failed" and "answered 500" in m["error"]
    assert db.survey_distributions.find_one({"_id": m["distribution_id"]})["status"] == "failed"


def test_missing_credentials_fail_safe_and_never_fall_back_to_another_sender(db, http, store):
    class Spy(survey_mail.OutboxSender):
        used = 0

        def send(self, msg):
            Spy.used += 1
            return "delivered"
    survey_mail.set_sender(Spy())
    doc = _ready(db, _connect(db, "sendgrid"))
    for name in store.names():
        store.delete(name)
    http.requests.clear()
    msg = _message(db)
    with pytest.raises(survey_mail.DeliveryFailed, match="credentials"):
        _send(db, msg)
    assert Spy.used == 0 and http.requests == []
    m = db.survey_messages.find_one({"_id": msg["_id"]})
    assert m["status"] == "queued" and m["integration_id"] is None
    assert db.integrations.find_one({"_id": doc["_id"]})["last_failure"]["reason"].startswith("The provider's")


def test_one_tenants_provider_is_never_used_for_another_tenant(platform, db, http):
    """Gate: cross-tenant isolation, including a provider record copied into another tenant's database."""
    other = make_tenant(platform, "Other Tenant")
    doc = _ready(db, _connect(db, "sendgrid"))
    http.requests.clear()
    assert _send(other, _message(other))["sender"] == "outbox" and http.requests == []
    assert survey_mail.describe(other)["own"] is False
    other.integrations.insert_one(db.integrations.find_one({"_id": doc["_id"]}))  # a copied record and reference
    msg = _message(other)
    with pytest.raises(survey_mail.DeliveryFailed):
        _send(other, msg)
    assert http.requests == [] and other.survey_messages.find_one({"_id": msg["_id"]})["status"] == "queued"


def test_email_adapters_send_what_each_provider_expects(http):
    m = survey_mail.Message("pat@example.com", "Subject", "Body", "m1", "Acme", "cs@acme.example.com")

    class FakeSes:
        def __init__(self):
            self.calls = []

        def send_email(self, **kw):
            self.calls.append(kw)

        def get_account(self):
            return {}
    ses = FakeSes()
    assert survey_mail.SesSender("eu-west-1", "AKIA", SECRET, "surveys@acme.example.com", client=ses).send(m) == "sent"
    assert ses.calls[0]["FromEmailAddress"] == "Acme <surveys@acme.example.com>"
    assert ses.calls[0]["ReplyToAddresses"] == ["cs@acme.example.com"]
    rec = Recorder(lambda req: httpx.Response(200, json={"access_token": "tok"}) if "oauth2" in str(req.url)
                   else httpx.Response(202))
    survey_mail.GraphSender("dir-1", "client-1", SECRET, "surveys@acme.example.com", http=rec.client()).send(m)
    token, send = rec.requests
    assert "dir-1/oauth2/v2.0/token" in str(token.url) and SECRET in token.content.decode()
    assert str(send.url).endswith("/users/surveys@acme.example.com/sendMail")
    assert send.headers["authorization"] == "Bearer tok" and SECRET not in send.content.decode()
    body = json.loads(send.content)["message"]
    assert body["from"]["emailAddress"] == {"address": "surveys@acme.example.com", "name": "Acme"}


# ---- AI engines ------------------------------------------------------------------------------------------------

def _anthropic_answer(out: dict):
    return lambda req: httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps(out)}]})


def _engine_payload(doc, cap="account_summary", **changes):
    p = copy.deepcopy(prompts.default_payload(prompts.CAPABILITIES[cap]))
    p.update(provider=f"engine:{doc['_id']}", model=doc["settings"]["model"], **changes)
    return p


def _run(db, configs, account=NOVAGEN):
    acc = cache.get(db, "account", account)
    st = intelligence.settings(db)
    now = utcnow()
    facts, docs = intelligence.gather(db, acc, now, int(st["period_days"]))
    out = prompts.run(db, intelligence._provider(db), account, acc["record"]["data_region"], facts, docs, st,
                      configs, now)
    return out, facts, docs


@pytest.fixture
def novagen(app_factory, db):
    app_factory()
    demo.add_activities(db)
    return cache.get(db, "account", NOVAGEN)["record"]["data_region"]


def test_an_engine_needs_a_test_and_a_processing_approval(db, http, novagen):
    doc = _connect(db, "anthropic", processing_region=novagen)
    http.respond = _anthropic_answer({"ok": True})
    admin = _user(db, ADMIN)
    assert integrations.test(db, admin, doc["_id"])["ok"]
    with pytest.raises(integrations.Invalid, match="approval"):
        integrations.activate(db, admin, doc["_id"])
    with pytest.raises(integrations.Invalid, match="Confirm"):
        integrations.approve(db, admin, doc["_id"], {})
    integrations.approve(db, admin, doc["_id"], {"confirm": "1"})
    assert integrations.activate(db, admin, doc["_id"])["active"]
    assert (f"engine:{doc['_id']}", "claude-sonnet-5-5") in prompts.provider_options(db)
    test_req = json.loads(http.requests[0].content)["messages"][0]["content"]
    assert test_req == ai_engines.CHECK_PROMPT  # the test sends synthetic text only


def test_engine_requests_carry_only_approved_sources_and_external_classes(db, http, novagen):
    """Gate: every request to a tenant's engine passes the approved sources, data classes and regional checks."""
    http.respond = _anthropic_answer({"ok": True})
    doc = _ready(db, _connect(db, "anthropic", processing_region=novagen))
    http.respond = _anthropic_answer({"summary": [], "objectives": []})
    http.requests.clear()
    sources = ["account_profile", "usage", "activity_notes"]
    out, facts, docs = _run(db, {"account_summary": {"payload": _engine_payload(doc, sources=sources),
                                                     "version": None},
                                 "sentiment": {"payload": copy.deepcopy(prompts.default_payload(
                                     prompts.CAPABILITIES["sentiment"])), "version": None}})
    recs = {r["capability"]: r for r in out.prompts}
    assert recs["account_summary"]["status"] == "ok" and recs["account_summary"]["provider"] == f"engine:{doc['_id']}"
    assert recs["sentiment"]["status"] == "ok" and recs["sentiment"]["provider"] == "csp-local-rules"  # built-in
    assert len(http.requests) == 1
    req = json.loads(http.requests[0].content)
    assert req["model"] == "claude-sonnet-5-5" and http.requests[0].headers["x-api-key"] == SECRET
    prompt = req["messages"][0]["content"]
    assert prompt.startswith("<platform_rules>")
    data = json.loads(re.search(r"<source_data>\n(.*)\n</source_data>", prompt, re.S).group(1))
    assert docs and data["documents"] == []  # CS notes are CS_INTERNAL: never sent to an external engine
    for d in docs:
        assert d.text[:40] not in prompt
    sent_facts = {f.key: f for f in facts if f.key in data["facts"]}
    assert sent_facts and all(f.cls in ai.EXTERNAL_CLASSES for f in sent_facts.values())
    assert {prompts.fact_source(f) for f in sent_facts.values()} <= set(sources)
    log = db.ai_requests.find_one({"provider": f"engine:{doc['_id']}"})
    assert log["external"] and set(log["field_classes_sent"]) <= set(ai.EXTERNAL_CLASSES)
    assert log["region"] == novagen and "prompt" not in json.dumps(log, default=str).lower().replace("prompt_versions", "")


def test_an_engine_does_not_process_accounts_of_another_region(db, http, novagen):
    other = next(r for r in ai.REGIONS if r != novagen)
    http.respond = _anthropic_answer({"ok": True})
    doc = _ready(db, _connect(db, "anthropic", processing_region=other))
    http.requests.clear()
    out, _, _ = _run(db, {"account_summary": {"payload": _engine_payload(doc), "version": None}})
    assert out.prompts[0]["status"] == "ai_off" and "no processing in" in out.prompts[0]["reason"]
    assert http.requests == []


def test_engines_that_are_off_unapproved_or_of_another_tenant_are_never_used(platform, db, http, novagen):
    http.respond = _anthropic_answer({"ok": True})
    doc = _connect(db, "anthropic", processing_region=novagen)
    integrations.test(db, _user(db, ADMIN), doc["_id"])
    cfg = {"account_summary": {"payload": _engine_payload(doc), "version": None}}
    http.requests.clear()
    out, _, _ = _run(db, cfg)  # tested but neither approved nor switched on
    assert out.prompts[0]["status"] == "ai_off" and http.requests == []
    # another tenant's prompt naming this engine
    other = make_tenant(platform, "Other Tenant")
    from csp.web.app import bootstrap_fake_cache
    _ready(db, db.integrations.find_one({"_id": doc["_id"]}))
    bootstrap_fake_cache(other, platform.crm.client(other.meta.find_one({"_id": "tenant"})["tenant_id"],
                                                    other.meta.find_one({"_id": "tenant"})["region"], other))
    http.requests.clear()
    out, _, _ = _run(other, cfg)
    assert out.prompts[0]["status"] == "ai_off" and http.requests == []
    # and a copied record still cannot read this tenant's credentials
    other.integrations.insert_one(db.integrations.find_one({"_id": doc["_id"]}))
    out, _, _ = _run(other, cfg)
    assert out.prompts[0]["status"] == "failed" and http.requests == []


@pytest.mark.parametrize("respond,status", [
    (lambda req: httpx.Response(500), "failed"),
    (lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=req)), "timeout"),
    (lambda req: httpx.Response(200, json={"content": [{"type": "text", "text": "Sure! Here is a summary."}]}),
     "invalid_output"),
    (lambda req: httpx.Response(200, json={"content": [{"type": "text", "text": '{"summary": "not a list"}'}]}),
     "invalid_output"),
])
def test_a_failing_engine_fails_safe_and_visibly(db, http, novagen, respond, status):
    """Gate: an AI request fails as in CSP-D-142; the built-in capabilities in the same run still work."""
    http.respond = _anthropic_answer({"ok": True})
    doc = _ready(db, _connect(db, "anthropic", processing_region=novagen))
    http.respond = respond
    out, _, _ = _run(db, {"account_summary": {"payload": _engine_payload(doc), "version": None},
                          "topics": {"payload": copy.deepcopy(prompts.default_payload(prompts.CAPABILITIES["topics"])),
                                     "version": None}})
    recs = {r["capability"]: r for r in out.prompts}
    assert recs["account_summary"]["status"] == status and recs["topics"]["status"] == "ok"
    assert out.status == "ok" and "Not produced" in out.reason
    log = db.ai_requests.find_one({"provider": f"engine:{doc['_id']}"})
    assert log["status"] == status and SECRET not in json.dumps(log, default=str)
    assert integrations.health(db.integrations.find_one({"_id": doc["_id"]}))["word"] == "Failing"


def test_intelligence_runs_on_a_published_engine_prompt(db, http, novagen):
    http.respond = _anthropic_answer({"ok": True})
    doc = _ready(db, _connect(db, "anthropic", processing_region=novagen))
    from csp.config_studio import lifecycle
    key = prompts.CAPABILITIES["account_summary"].config_key
    lifecycle.save_draft(db, _user(db, OPS), key, payload=_engine_payload(doc))
    lifecycle.test(db, _user(db, OPS), key)
    lifecycle.publish(db, _user(db, OPS), key)
    http.respond = _anthropic_answer({"summary": [], "objectives": []})
    run = intelligence.generate(db, NOVAGEN, "test")
    rec = next(p for p in run["prompts"] if p["capability"] == "account_summary")
    assert rec["status"] == "ok" and rec["provider"] == f"engine:{doc['_id']}"


def test_prompt_validation_accepts_only_well_formed_engine_names():
    cap = prompts.CAPABILITIES["account_summary"]
    check = prompts.validate(cap)
    base = prompts.default_payload(cap)
    for provider, model, ok in (("engine:intg_abc123", "claude-sonnet-5-5", True), ("engine:../x", "m", False),
                                ("engine:intg_abc", "model with spaces", False), ("openai", "gpt", False)):
        errors, _ = check({**base, "provider": provider, "model": model})
        assert (not any(e["field"] == "provider" for e in errors)) is ok, (provider, model)


def test_engine_adapters_send_what_each_service_expects(db, http):
    for type_key, extra in (("openai_compatible", {}),):
        doc = _connect(db, type_key, **extra)
        http.respond = lambda req: httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})
        http.requests.clear()
        assert integrations.test(db, _user(db, ADMIN), doc["_id"])["ok"]
        req = http.requests[0]
        assert str(req.url) == "https://models.tenant.example.com/v1/chat/completions"
        assert req.headers["authorization"] == f"Bearer {SECRET}" and json.loads(req.content)["model"] == "local-model-1"
    az = integrations.connect(db, _user(db, ADMIN), "azure_openai", {
        "name": "Azure", "endpoint": "https://acme.openai.azure.com", "deployment": "gpt-x", "api_version": "2024-10-21",
        "processing_region": "eu-west-1", "api_key": SECRET})
    http.requests.clear()
    assert integrations.test(db, _user(db, ADMIN), az["_id"])["ok"]
    req = http.requests[0]
    assert str(req.url) == ("https://acme.openai.azure.com/openai/deployments/gpt-x/chat/completions"
                            "?api-version=2024-10-21") and req.headers["api-key"] == SECRET

    class FakeBedrock:
        def converse(self, **kw):
            self.kw = kw
            return {"output": {"message": {"content": [{"text": '{"ok": true}'}]}}}
    fake = FakeBedrock()
    integrations.set_transports(http=http.client(), boto=lambda service, region: fake)
    br = integrations.connect(db, _user(db, ADMIN), "bedrock", {
        "name": "Bedrock", "aws_region": "us-east-1", "model": "anthropic.claude-x-v1:0",
        "access_key_id": "AKIAEXAMPLEKEY12", "secret_access_key": SECRET})
    assert integrations.test(db, _user(db, ADMIN), br["_id"])["ok"]
    assert fake.kw["modelId"] == "anthropic.claude-x-v1:0"
    engine = ai_engines.build(db, db.integrations.find_one({"_id": br["_id"]}))
    assert engine.regions == ("us-east-1",) and engine.external and not engine.combined
    assert ai.provider_classes(engine) == ai.EXTERNAL_CLASSES


def test_migration_step_9_indexes_integrations(db):
    assert migrations.LATEST >= 9
    migrations.migrate(db)
    assert [("kind", 1), ("status", 1), ("active", 1)] in [ix["key"] for ix in
                                                           db.integrations.index_information().values()]


def test_the_integrations_page_shows_health_with_icon_and_word(db, app_factory, http):
    app = app_factory()
    doc = _connect(db, "sendgrid")
    c = TestClient(app)
    assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": ADMIN}, follow_redirects=False)
    page = c.get("/admin/integrations").text
    assert "Not tested" in page and 'aria-hidden="true">?</span> Not tested' in page
    assert doc["name"] in page and "None connected: prompts use the built-in rules engine." in page
    assert c.get("/admin/integrations/new/sendgrid").status_code == 200
    assert c.get("/admin/integrations/new/nothing").status_code == 404
