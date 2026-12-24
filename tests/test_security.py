"""CSP role permissions, admin-only pages, audit of denials, security headers."""
import pytest

from csp.audit import audit
from csp.security import ROLES, Forbidden, can, in_scope, require, write_scope


@pytest.mark.parametrize("uid, obj, action, allowed", [
    # CRM-owned data: everyone reads, nobody writes (P1-AD-21 replaces CSP-D-014's broad account write)
    ("csu_csm1", "crm_account_fields", "write", False),
    ("csu_vpcx", "crm_account_fields", "write", False),
    ("csu_onb1", "crm_account_fields", "write", False),
    ("csu_sup1", "crm_data", "read", True),
    # CSM assignment: CS leader and CS ops for all, CS manager for the team, read for others
    ("csu_vpcx", "csm_assignment", "write", True),
    ("csu_ops1", "csm_assignment", "write", True),
    ("csu_csm5", "csm_assignment", "write", True),
    ("csu_csm1", "csm_assignment", "write", False),
    ("csu_ceo", "csm_assignment", "write", False),
    # Health: everyone reads, only leaders override, CS ops owns the model
    ("csu_sup1", "health", "read", True),
    ("csu_csm1", "health_override", "write", False),
    ("csu_vpcx", "health_override", "write", True),
    ("csu_ops1", "health_model", "write", True),
    ("csu_vpcx", "health_model", "write", True),  # CSP-D-170
    ("csu_csm1", "health_model", "write", False),
    # CSP work objects
    ("csu_csm1", "success_plan", "write", True),
    ("csu_sup1", "success_plan", "read", False),
    ("csu_ceo", "success_plan", "write", False),
    ("csu_ceo", "renewal_assessment", "read", True),
    ("csu_ceo", "renewal_assessment", "write", False),
    ("csu_csm5", "playbook_template", "write", True),  # CSP-D-170: CS managers write every CSP object
    ("csu_ops1", "health_override", "write", True),
    ("csu_vpcx", "automation", "write", True),
    ("csu_onb1", "revenue", "read", False),
    ("csu_csm1", "playbook_template", "write", False),
    ("csu_vpcx", "playbook_template", "write", True),
    ("csu_sup1", "saved_view", "write", True),
    # Admin-only objects need the flag whatever the role
    ("csu_ops1", "audit", "read", False),
    ("csu_csm1", "audit", "read", False),
    ("csu_admin", "audit", "read", True),
    ("csu_admin", "config", "write", True),
])
def test_permission_matrix(user, uid, obj, action, allowed):
    assert can(user(uid), obj, action) is allowed


def test_matrix_rows_cover_every_role():
    from csp.security import _COLS, _MATRIX
    assert set(_COLS) == set(ROLES)
    assert all(len(cells) == len(_COLS) for cells in _MATRIX.values())


@pytest.mark.parametrize("uid, assignment, team, expected", [
    ("csu_csm1", {"primary_csm_id": "csu_csm1"}, frozenset(), True),
    ("csu_csm1", {"backup_csm_id": "csu_csm1"}, frozenset(), True),
    ("csu_csm1", {"primary_csm_id": "csu_csm2"}, frozenset(), False),
    ("csu_csm5", {"cs_team_manager_id": "csu_csm5"}, frozenset(), True),
    ("csu_csm5", {"primary_csm_id": "csu_csm2"}, frozenset({"csu_csm2"}), True),
    ("csu_csm5", {"primary_csm_id": "csu_csm3"}, frozenset({"csu_csm2"}), True),  # CSP-D-170: not team-limited
    ("csu_vpcx", {"primary_csm_id": "csu_csm3"}, frozenset(), True),
    ("csu_sup1", {"primary_csm_id": "csu_sup1"}, frozenset(), False),
])
def test_record_level_write_scope(user, uid, assignment, team, expected):
    assert in_scope(user(uid), "success_plan", assignment, team) is expected


def test_write_scope_labels(user):
    assert write_scope(user("csu_vpcx"), "success_plan") == "all"
    assert write_scope(user("csu_csm5"), "success_plan") == "all"  # CSP-D-170
    assert write_scope(user("csu_csm1"), "success_plan") == "assigned"
    assert write_scope(user("csu_sup1"), "success_plan") is None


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
    app = app_factory(crm_mode="http", crm_base_url="http://localhost:8000", crm_service_key="key-SECRET-123",
                      crm_assertion_key="pem-SECRET-789", crm_event_secret="evt-SECRET-456")
    c = TestClient(app)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_admin"})
    html = c.get("/admin").text
    assert "SECRET" not in html and "set" in html


def test_audit_redacts_restricted_values(db):
    audit(db, None, "test", "account", "acc_1",
          detail={"phi_notes": "synthetic", "crm_service_key": "x", "assertion": "jwt", "ok": 1})
    entry = db.audit_log.find_one({"action": "test"})
    assert entry["detail"] == {"phi_notes": "[redacted]", "crm_service_key": "[redacted]", "assertion": "[redacted]",
                               "ok": 1}


def test_security_headers(client_for):
    r = client_for("csu_csm1").get("/accounts")
    assert r.headers["content-security-policy"].startswith("default-src 'self'")
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-robots-tag"] == "noindex, nofollow"
    assert "strict-transport-security" not in r.headers
