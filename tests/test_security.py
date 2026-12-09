"""CSP role permissions, admin-only pages, audit of denials, security headers."""
import pytest

from csp.audit import audit
from csp.security import ROLES, Forbidden, can, require


@pytest.mark.parametrize("uid, obj, action, allowed", [
    ("csu_csm1", "health", "write", True),
    ("csu_csm1", "success_plan", "write", True),
    ("csu_csm1", "playbook", "write", False),
    ("csu_vpcx", "playbook", "write", True),
    ("csu_sup1", "success_plan", "read", False),
    ("csu_sup1", "health", "read", True),
    ("csu_vps", "health", "write", False),
    ("csu_ceo", "success_plan", "write", False),
    ("csu_csm1", "account", "write", True),  # CSP-D-014: field allow-list still to be decided
    ("csu_vpcx", "account", "write", True),
    ("csu_onb1", "account", "write", True),
    ("csu_sup1", "account", "write", False),
    ("csu_vps", "account", "write", False),
    ("csu_ceo", "account", "write", False),
    ("csu_csm1", "audit", "read", False),
    ("csu_admin", "audit", "read", True),
    ("csu_admin", "config", "read", True),
])
def test_permission_matrix(user, uid, obj, action, allowed):
    assert can(user(uid), obj, action) is allowed


def test_every_seeded_role_is_defined(db):
    assert {u["role"] for u in db.users.find()} <= set(ROLES)


def test_denials_are_audited(db, user):
    with pytest.raises(Forbidden):
        require(db, user("csu_sup1"), "success_plan", "write", record_id="acc_00001")
    entry = db.audit_log.find_one({"action": "permission_denied", "actor_id": "csu_sup1"})
    assert entry["object"] == "success_plan" and entry["record_id"] == "acc_00001"


@pytest.mark.parametrize("path", ["/admin", "/audit"])
def test_admin_pages_are_admin_only(client_for, db, path):
    assert client_for("csu_vpcx").get(path).status_code == 403
    assert db.audit_log.find_one({"action": "permission_denied", "actor_id": "csu_vpcx"})
    assert client_for("csu_admin").get(path).status_code == 200


def test_admin_page_never_shows_secret_values(app_factory):
    from fastapi.testclient import TestClient

    from .conftest import csrf_of
    app = app_factory(crm_mode="http", crm_base_url="http://localhost:8000", crm_service_token="tok-SECRET-123",
                      crm_event_secret="evt-SECRET-456")
    c = TestClient(app)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_admin"})
    html = c.get("/admin").text
    assert "SECRET" not in html and "set" in html


def test_audit_redacts_restricted_values(db):
    audit(db, None, "test", "account", "acc_1", detail={"phi_notes": "synthetic", "crm_service_token": "x", "ok": 1})
    entry = db.audit_log.find_one({"action": "test"})
    assert entry["detail"] == {"phi_notes": "[redacted]", "crm_service_token": "[redacted]", "ok": 1}


def test_security_headers(client_for):
    r = client_for("csu_csm1").get("/accounts")
    assert r.headers["content-security-policy"].startswith("default-src 'self'")
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-robots-tag"] == "noindex, nofollow"
    assert "strict-transport-security" not in r.headers
