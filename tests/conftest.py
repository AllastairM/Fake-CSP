"""Shared fixtures. Tests run against mongomock, the CSP seed and the fake CRM client.

V2 Phase 1: every test runs inside a provisioned tenant ("Test Tenant") on a shared mock MongoClient, through the
same control plane, provider and CRM registry as production code. `db` is that tenant's database; the V1 tests use
it exactly as they used the old global database. `app.state.crm` is a test-only alias for the tenant's CRM client
(application code reads the CRM from the request's tenant context, never from app.state).
"""
from __future__ import annotations

import os
import re

import authlib.deprecate  # noqa: F401  # sets Authlib's "always" filter now, so pyproject's httpx ignore can win
import mongomock
import pytest

from csp import seed
from csp.config import Settings
from csp.security import CurrentUser


def _test_signing_key() -> str:
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
    raw = Ed25519PrivateKey.generate().private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


TEST_SIGNING_KEY = _test_signing_key()  # generated per test run; never a real key


def make_settings(**kw) -> Settings:
    base = dict(env="test", mongodb_uri=None, db_name="csp_web_test", secret_key="test-secret", auth_mode="dev",
                google_client_id=None, google_client_secret=None, google_allowed_domain=None, session_idle_minutes=30,
                seed_on_start=False, allow_synthetic=True, default_timezone="America/New_York", crm_mode="fake",
                crm_base_url=None, crm_service_key=None, crm_assertion_key=None, crm_event_secret=None)
    base.update(kw)
    return Settings(**base)


TEST_TENANT = "Test Tenant"


def make_platform(client=None, **settings_kw):
    from csp.tenancy.platform import Platform
    return Platform.from_settings(make_settings(**settings_kw), client=client or mongomock.MongoClient(tz_aware=True))


def make_tenant(platform, name: str = TEST_TENANT, fixture: str = "default", members=None, region: str = "local"):
    """Provision a synthetic tenant, run the V1 seed in it and give the seed users memberships. Returns its db."""
    from csp.tenancy import dev
    from csp.tenancy.provisioning import provision
    if VIA_MIGRATION:
        return _migrated_tenant(platform, name, fixture, members, region)
    tenant = provision(platform, name, regions=[region], home_region=region,
                       crm={"mode": "fake", "fixture": fixture}, synthetic=True, starter=False)
    tdb = platform.context_for_background(tenant["_id"]).db
    seed.run(tdb, force=True)
    if members is not None:
        keep = [m[0] for m in members]
        tdb.users.delete_many({"_id": {"$nin": keep}})
    dev.seed_members(platform, tenant["_id"], tdb, members)
    return tdb


# CSP_TEST_VIA_MIGRATION=1: every fixture tenant is made the V1 way (a seeded V1 database) and moved into V2 by the
# Phase 2 migration (start, copy, reconcile, switch), so the whole V1 suite runs against migrated tenant databases
# (migration plan §7 step 7).
VIA_MIGRATION = os.environ.get("CSP_TEST_VIA_MIGRATION") == "1"


def _migrated_tenant(platform, name, fixture, members, region):
    from csp.migration import v1
    from csp.tenancy import dev
    client = platform.provider.client("default")
    src = client[f"csp_v1src_{re.sub(r'\W+', '_', name.lower())}_test"]
    client.drop_database(src.name)
    seed.run(src, force=True)
    if members is not None:
        src.users.delete_many({"_id": {"$nin": [m[0] for m in members]}})
    report = v1.run(platform, src, tenant_name=name, home_region=region, regions=[region],
                    crm={"mode": "fake", "fixture": fixture})
    assert report["ok"], [c for c in report["checks"] if not c["ok"]]
    job = platform.control.db.migration_jobs.find_one({"source.db": src.name, "status": "reconciled"})
    v1.switch(platform, src, job["_id"])
    client.drop_database(src.name)  # V1 is retired for the test; the tenant is the only copy
    tdb = platform.context_for_background(job["tenant_id"]).db
    dev.seed_members(platform, job["tenant_id"], tdb, members)
    return tdb


@pytest.fixture
def platform():
    return make_platform()


@pytest.fixture
def db(platform):
    return make_tenant(platform)


@pytest.fixture
def tenant_id(db):
    return db.meta.find_one({"_id": "tenant"})["tenant_id"]


@pytest.fixture
def user(db):
    def _user(uid: str) -> CurrentUser:
        return CurrentUser.from_doc(db.users.find_one({"_id": uid}))
    return _user


def csrf_of(client, path: str = "/login") -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text).group(1)


def attach_tenant(app, platform, db, monkeypatch=None):
    """Give `app` the tenant `db` as its development default, with a fresh CRM client built from the settings
    (fake or http, as V1's create_app did) and the event secrets the settings name."""
    from csp.crm_client import make_client
    from csp.tenancy import crm as tenant_crm
    settings = app.state.settings
    marker = db.meta.find_one({"_id": "tenant"})
    crm = make_client(settings)
    platform.crm.pin(marker["tenant_id"], marker["region"], crm)
    if settings.crm_event_secret or settings.crm_event_secret_previous:
        assert monkeypatch is not None
        refs = {}
        for env, value, key in (("CSP_TEST_CRM_EVENT_SECRET", settings.crm_event_secret, "event_secret_ref"),
                                ("CSP_TEST_CRM_EVENT_SECRET_PREVIOUS", settings.crm_event_secret_previous,
                                 "event_secret_previous_ref")):
            if value:
                monkeypatch.setenv(env, value)
                refs[key] = f"env:{env}"
        tenant_crm.set_connection(db, **refs)
    app.state.default_tenant_id = marker["tenant_id"]
    app.state.crm = crm  # test-only alias
    return crm


def app_for(platform, db, monkeypatch=None, sync_cache: bool = True, csp_owns: tuple[str, ...] = (), **settings_kw):
    """A web app over `platform` whose development default tenant is the one `db` belongs to."""
    from csp.web.app import bootstrap_fake_cache, create_app
    tid = db.meta.find_one({"_id": "tenant"})["tenant_id"]
    settings_kw.setdefault("legacy_tenant_id", tid)  # V1 tests use the pre-tenancy public paths
    app = create_app(make_settings(**settings_kw), platform=platform)
    crm = attach_tenant(app, platform, db, monkeypatch)
    for capability in csp_owns:
        crm.ownership[capability] = "csp"
    if sync_cache and app.state.settings.crm_mode == "fake":
        bootstrap_fake_cache(db, crm)  # what SEED_ON_START does in development
    return app


@pytest.fixture
def app_factory(db, platform, monkeypatch):
    def _make(**kw):
        return app_for(platform, db, monkeypatch, **kw)
    return _make


@pytest.fixture
def client_for(app_factory):
    """Log in through the real dev sign-in form (with CSRF) and return a TestClient."""
    from fastapi.testclient import TestClient

    app = app_factory()

    def _login(uid: str | None):
        c = TestClient(app)
        if uid:
            tok = csrf_of(c)
            r = c.post("/auth/dev", data={"csrf_token": tok, "user_id": uid}, follow_redirects=False)
            assert r.status_code == 303, r.text[:500]
        return c
    return _login


@pytest.fixture(autouse=True)
def _no_cell():
    """Guide Phase 10: tests run outside a regional cell unless they choose one (csp.residency.set_cell)."""
    from csp import residency
    residency.set_cell(None)
    yield
    residency.set_cell(None)
