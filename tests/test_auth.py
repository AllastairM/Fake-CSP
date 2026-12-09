"""Sign-in, sign-out, sessions and CSRF."""
from fastapi.testclient import TestClient

from .conftest import csrf_of


def test_anonymous_users_are_sent_to_login(client_for):
    c = client_for(None)
    r = c.get("/accounts", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert c.get("/api/v1/me").status_code == 401


def test_dev_login_lists_seeded_users_and_starts_a_session(client_for, db):
    c = client_for("csu_csm1")
    me = c.get("/api/v1/me").json()
    assert me["id"] == "csu_csm1" and me["crm_user_id"] == "usr_csm1"
    assert db.audit_log.find_one({"action": "login", "actor_id": "csu_csm1"})


def test_login_without_csrf_token_is_rejected(app_factory):
    c = TestClient(app_factory())
    c.get("/login")
    r = c.post("/auth/dev", data={"user_id": "csu_csm1"}, follow_redirects=False)
    assert r.status_code == 303
    assert c.get("/api/v1/me").status_code == 401


def test_inactive_users_cannot_sign_in(app_factory, db):
    db.users.update_one({"_id": "csu_csm2"}, {"$set": {"active": False}})
    c = TestClient(app_factory())
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_csm2"})
    assert c.get("/api/v1/me").status_code == 401


def test_open_redirects_are_blocked(app_factory):
    c = TestClient(app_factory())
    r = c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_csm1", "next": "//evil.example/x"},
               follow_redirects=False)
    assert r.headers["location"] == "/"


def test_logout_ends_the_session(client_for, db):
    c = client_for("csu_csm1")
    c.post("/logout", data={"csrf_token": csrf_of(c, "/")})
    assert c.get("/api/v1/me").status_code == 401
    assert db.audit_log.find_one({"action": "logout", "actor_id": "csu_csm1"})


def test_idle_sessions_expire(client_for, monkeypatch):
    from datetime import timedelta

    import csp.web.deps as deps
    c = client_for("csu_csm1")
    assert c.get("/api/v1/me").status_code == 200  # records activity
    later = deps.utcnow() + timedelta(minutes=31)
    monkeypatch.setattr(deps, "utcnow", lambda: later)
    assert c.get("/api/v1/me").status_code == 401


def test_google_routes_refuse_when_not_configured(client_for):
    c = client_for(None)
    assert c.get("/auth/google").status_code == 403
    assert c.get("/auth/callback").status_code == 403


def test_dev_sign_in_is_disabled_in_google_mode(app_factory):
    c = TestClient(app_factory(auth_mode="google", google_client_id="id", google_client_secret="secret"))
    html = c.get("/login").text
    assert "Sign in with Google" in html and "/auth/dev" not in html
    r = c.post("/auth/dev", data={"user_id": "csu_csm1"})
    assert r.status_code == 403
    assert c.get("/api/v1/me").status_code == 401
