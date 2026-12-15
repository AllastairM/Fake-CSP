"""Structured logs with request ids, and the Google OIDC callback in a configured environment."""
import json
import logging

import pytest
from fastapi.testclient import TestClient

from csp.log import JsonFormatter, new_request_id


def test_every_response_has_a_request_id_and_audit_entries_carry_it(client_for, db):
    c = client_for("csu_csm1")
    r = c.get("/admin")  # denied, so it writes an audit entry
    rid = r.headers["x-request-id"]
    assert len(rid) >= 8
    assert db.audit_log.find_one({"action": "permission_denied", "actor_id": "csu_csm1"})["request_id"] == rid


def test_well_formed_incoming_request_ids_are_kept_and_bad_ones_replaced(client_for):
    c = client_for(None)
    assert c.get("/healthz", headers={"X-Request-Id": "trace-1234abcd"}).headers["x-request-id"] == "trace-1234abcd"
    assert c.get("/healthz", headers={"X-Request-Id": "<script>"}).headers["x-request-id"] != "<script>"
    assert new_request_id("x" * 200) != "x" * 200


def test_log_lines_are_json_with_only_allowed_fields():
    rec = logging.LogRecord("csp.web", logging.INFO, __file__, 1, "request", None, None)
    rec.path, rec.status, rec.body = "/accounts", 200, "SECRET BODY"
    line = json.loads(JsonFormatter().format(rec))
    assert line["msg"] == "request" and line["path"] == "/accounts" and line["status"] == 200
    assert "body" not in line and "SECRET" not in json.dumps(line)


def test_request_log_line_is_emitted(client_for, caplog):
    caplog.set_level(logging.INFO, logger="csp")
    client_for(None).get("/healthz")
    lines = [json.loads(JsonFormatter().format(r)) for r in caplog.records if r.name == "csp.web"]
    assert any(x["msg"] == "request" and x["path"] == "/healthz" and x["status"] == 200 and x["duration_ms"] >= 0
               for x in lines)


# ---- Google OIDC -----------------------------------------------------------------------

@pytest.fixture
def google_client(app_factory, monkeypatch):
    """A Google-configured app whose token exchange returns the given userinfo (no network)."""
    from authlib.integrations.starlette_client import StarletteOAuth2App

    def _make(userinfo: dict, allowed_domain: str | None = None):
        async def fake_token(self, request, **kw):
            return {"userinfo": userinfo}
        monkeypatch.setattr(StarletteOAuth2App, "authorize_access_token", fake_token)
        app = app_factory(auth_mode="google", google_client_id="id", google_client_secret="secret",
                          google_allowed_domain=allowed_domain)
        return TestClient(app)
    return _make


def test_google_sign_in_with_verified_email_links_the_crm_user(google_client, db):
    c = google_client({"email": "Sam.Patel@example.com", "email_verified": True})
    r = c.get("/auth/callback", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert c.get("/api/v1/me").json()["crm_user_id"] == "usr_csm1"
    assert db.audit_log.find_one({"action": "login", "actor_id": "csu_csm1", "detail.method": "google"})


def test_google_unverified_email_is_refused(google_client):
    c = google_client({"email": "sam.patel@example.com", "email_verified": False})
    assert c.get("/auth/callback").status_code == 403
    assert c.get("/api/v1/me").status_code == 401


def test_google_wrong_workspace_domain_is_refused(google_client):
    c = google_client({"email": "sam.patel@example.com", "email_verified": True, "hd": "other.example"},
                      allowed_domain="example.com")
    assert c.get("/auth/callback").status_code == 403


def test_google_unprovisioned_user_is_refused_and_audited(google_client, db, platform):
    c = google_client({"email": "stranger@example.com", "email_verified": True})
    assert c.get("/auth/callback").status_code == 403
    # V2: a stranger belongs to no tenant, so the denial is a platform audit event (no email stored)
    denied = platform.control.db.platform_audit.find_one({"action": "login_denied"})
    assert denied and "stranger" not in str(denied)
