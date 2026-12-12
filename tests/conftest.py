"""Shared fixtures. Tests run against mongomock, the CSP seed and the fake CRM client."""
from __future__ import annotations

import re

import mongomock
import pytest

import csp.db as csp_db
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


@pytest.fixture
def db():
    fresh = mongomock.MongoClient(tz_aware=True)["csp_test"]
    csp_db.ensure_schema(fresh, real=False)
    seed.run(fresh, force=True)
    csp_db._db = fresh
    return fresh


@pytest.fixture
def user(db):
    def _user(uid: str) -> CurrentUser:
        return CurrentUser.from_doc(db.users.find_one({"_id": uid}))
    return _user


def csrf_of(client, path: str = "/login") -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text).group(1)


@pytest.fixture
def app_factory(db):
    from csp.web.app import bootstrap_fake_cache, create_app

    def _make(sync_cache: bool = True, csp_owns: tuple[str, ...] = (), **settings_kw):
        app = create_app(make_settings(**settings_kw))
        csp_db._db = db  # create_app connects its own empty DB; point routes at the test copy
        for capability in csp_owns:
            app.state.crm.ownership[capability] = "csp"
        if sync_cache and app.state.settings.crm_mode == "fake":
            bootstrap_fake_cache(db, app.state.crm)  # what SEED_ON_START does in development
        return app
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
