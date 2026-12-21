"""Unsafe configurations are refused before the app starts."""
import pytest

from csp.config import ConfigError, load_settings, validate

from .conftest import TEST_SIGNING_KEY, make_settings

PROD_OK = dict(env="production", auth_mode="google", google_client_id="id", google_client_secret="secret",
               mongodb_uri="mongodb://db.example:27017", seed_on_start=False, allow_synthetic=False, crm_mode="http",
               crm_base_url="https://crm.example/api/service/v1", crm_service_key="key", crm_assertion_key=TEST_SIGNING_KEY,
               crm_event_secret="evt", cell_region="us-east-1", credential_store="aws-sm",
               credential_store_region="us-east-1")


def test_valid_production_settings_pass():
    validate(make_settings(**PROD_OK))


@pytest.mark.parametrize("override, message", [
    ({"auth_mode": "dev", "google_client_id": None, "google_client_secret": None}, "Google authentication"),
    ({"mongodb_uri": None}, "MONGODB_URI"),
    ({"seed_on_start": True}, "Synthetic seed"),
    ({"crm_mode": "fake"}, "CRM_MODE=http"),
    ({"crm_base_url": "http://crm.example"}, "https://"),
    ({"crm_event_secret": None}, "CRM_EVENT_SECRET"),
    ({"demo_activities": True}, "CSP_DEMO_ACTIVITIES"),
    ({"cell_region": None}, "CSP_CELL_REGION"),
    ({"ai_provider": "openai"}, "OI-06"),
])
def test_production_refuses_unsafe_settings(override, message):
    with pytest.raises(ConfigError, match=message):
        validate(make_settings(**{**PROD_OK, **override}))


def test_production_requires_explicit_secret_key():
    with pytest.raises(ConfigError, match="SECRET_KEY"):
        validate(make_settings(**PROD_OK), secret_provided=False)


def test_http_crm_mode_needs_url_service_key_and_assertion_key():
    with pytest.raises(ConfigError, match="CRM_ASSERTION_PRIVATE_KEY"):
        validate(make_settings(crm_mode="http"))
    with pytest.raises(ConfigError, match="CRM_ASSERTION_PRIVATE_KEY"):
        validate(make_settings(crm_mode="http", crm_base_url="http://localhost:8000", crm_service_key="k"))
    validate(make_settings(crm_mode="http", crm_base_url="http://localhost:8000", crm_service_key="k",
                           crm_assertion_key=TEST_SIGNING_KEY))


def test_log_level_is_validated():
    with pytest.raises(ConfigError, match="LOG_LEVEL"):
        validate(make_settings(log_level="CHATTY"))


def test_unknown_modes_are_refused():
    with pytest.raises(ConfigError):
        validate(make_settings(crm_mode="database"))
    with pytest.raises(ConfigError):
        validate(make_settings(auth_mode="none"))


def test_defaults_are_safe_for_development(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no .env
    for key in ("CSP_ENV", "AUTH_MODE", "GOOGLE_CLIENT_ID", "CRM_MODE", "MONGODB_URI", "SEED_ON_START"):
        monkeypatch.delenv(key, raising=False)
    s = load_settings()
    assert (s.env, s.auth_mode, s.crm_mode, s.uses_mock_db, s.seed_on_start) == ("development", "dev", "fake", True, True)


def test_unusable_assertion_key_is_refused():
    with pytest.raises(ConfigError, match="Ed25519"):
        validate(make_settings(**{**PROD_OK, "crm_assertion_key": "not-a-key"}))


def test_fake_crm_csp_owns_is_checked(monkeypatch):
    validate(make_settings(fake_crm_csp_owns=("csm_assignment",)))
    with pytest.raises(ConfigError, match="unknown capabilities"):
        validate(make_settings(fake_crm_csp_owns=("everything",)))
    with pytest.raises(ConfigError, match="only applies to CRM_MODE=fake"):
        validate(make_settings(fake_crm_csp_owns=("csm_assignment",), crm_mode="http", crm_base_url="http://crm",
                               crm_service_key="k", crm_assertion_key=TEST_SIGNING_KEY))
    monkeypatch.setenv("FAKE_CRM_CSP_OWNS", "csm_assignment, health")
    monkeypatch.setenv("CRM_MODE", "fake")
    assert load_settings().fake_crm_csp_owns == ("csm_assignment", "health")


def test_fake_ownership_setting_reaches_the_fake_crm(db):
    """V2: the setting reaches the development tenants' fake CRM connections (CSP-D-121)."""
    from csp.web.app import create_app
    app = create_app(make_settings(fake_crm_csp_owns=("csm_assignment",), seed_on_start=True))
    crm = app.state.platform.context_for_background(app.state.default_tenant_id).crm
    assert crm.ownership["csm_assignment"] == "csp"


def test_only_approved_ai_providers_are_accepted():
    validate(make_settings(ai_provider="local"))
    validate(make_settings(ai_provider="off"))
    with pytest.raises(ConfigError, match="OI-06"):
        validate(make_settings(ai_provider="some-cloud-llm"))
