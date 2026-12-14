"""Guide Phase 10: release security sweep over every route of the application.

Earlier phases test each feature's own authorization. This sweep checks the whole surface at once, so a route
added without a check shows up: every page for every role, every POST without a CSRF token, every private page
signed out, the security headers, and redirects that must stay on the site.
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from .conftest import csrf_of

ROLES = ["csu_ceo", "csu_vpcx", "csu_csm5", "csu_csm1", "csu_ops1", "csu_onb1", "csu_sup1", "csu_ae1", "csu_admin"]
PUBLIC = {"/login", "/auth/dev", "/auth/google", "/auth/callback", "/healthz", "/readyz", "/api/openapi.json",
          "/api/docs", "/docs/oauth2-redirect"}
PUBLIC_PREFIXES = ("/s/", "/integrations/crm/events", "/api/surveys/", "/embed/")
SAMPLE = {"account_id": "acc_00001", "key": "portfolio", "format": "csv", "number": "1"}


def _routes(app):
    def walk(routes):
        for r in routes:
            if hasattr(r, "original_router"):
                yield from walk(r.original_router.routes)
            elif getattr(r, "methods", None):
                for m in sorted(r.methods - {"HEAD"}):
                    yield m, r.path
    return sorted(set(walk(app.routes)))


def _fill(path: str) -> str:
    return re.sub(r"\{(\w+)(:[^}]*)?\}", lambda m: SAMPLE.get(m.group(1), "nope_0000"), path)


def _public(path: str) -> bool:
    return path in PUBLIC or path.startswith(PUBLIC_PREFIXES)


@pytest.fixture
def app(app_factory):
    return app_factory()


def test_the_sweep_sees_the_whole_application(app):
    routes = _routes(app)
    assert len(routes) > 100
    assert ("GET", "/reports/{key}/export") in routes and ("POST", "/views") in routes


@pytest.mark.parametrize("uid", ROLES)
def test_no_page_errors_and_every_form_has_a_token(app, uid):
    c = TestClient(app, raise_server_exceptions=False)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid})
    failures = {}
    for method, path in _routes(app):
        if method != "GET" or path.startswith(("/auth/", "/s/", "/api/surveys/", "/embed/")) or path == "/logout":
            continue
        r = c.get(_fill(path), follow_redirects=False)
        if r.status_code >= 500 and path != "/readyz":  # /readyz answers 503 until the worker has run
            failures[path] = r.status_code
        elif r.status_code == 200 and "text/html" in r.headers.get("content-type", ""):
            for form in re.findall(r'<form[^>]*method="post"[^>]*>(.*?)</form>', r.text, re.S | re.I):
                if not re.search(r'name="csrf_token" value="[^"]+"', form):
                    failures[path] = "a POST form without a CSRF token"
            if re.search(r'\sstyle="', r.text):
                failures[path] = "inline style attribute (blocked by the CSP)"
    assert not failures, failures


def test_every_private_page_needs_sign_in(app):
    c = TestClient(app, raise_server_exceptions=False)
    leaks = {}
    for method, path in _routes(app):
        if method != "GET" or _public(path):
            continue
        r = c.get(_fill(path), follow_redirects=False)
        if r.status_code not in (303, 302, 401, 403, 404):
            leaks[path] = r.status_code
        elif r.status_code in (302, 303) and not r.headers["location"].startswith("/login"):
            leaks[path] = r.headers["location"]
    assert not leaks, leaks


def test_every_form_post_needs_a_csrf_token(app, db):
    c = TestClient(app, raise_server_exceptions=False)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_admin"})
    actions_before = db.audit_log.count_documents({"action": {"$nin": ["login", "permission_denied"]}})
    accepted = {}
    for method, path in _routes(app):
        if method != "POST" or _public(path) or path.startswith("/api/"):
            continue
        r = c.post(_fill(path), data={"name": "x", "target": "dashboard"}, follow_redirects=False)
        if r.status_code >= 500 or 200 <= r.status_code < 300:
            accepted[path] = r.status_code
    assert not accepted, accepted
    after = db.audit_log.count_documents({"action": {"$nin": ["login", "permission_denied"]}})
    assert after == actions_before  # nothing was changed without a token


@pytest.mark.parametrize("path", ["/", "/reports", "/reports/portfolio", "/reports/portfolio/export?format=csv"])
def test_security_headers_on_report_pages(client_for, path):
    r = client_for("csu_ceo").get(path)
    h = r.headers
    assert "default-src 'self'" in h["content-security-policy"] and "unsafe-inline" not in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    assert "no-store" in h["cache-control"]


def test_view_redirects_stay_on_the_site(client_for):
    c = client_for("csu_csm1")
    tok = csrf_of(c, "/")
    for target in ("//evil.example", "https://evil.example", "/\\evil.example", "../../admin"):
        r = c.post("/views", data={"csrf_token": tok, "target": target, "name": "x"}, follow_redirects=False)
        loc = r.headers.get("location", "")
        assert r.status_code in (303, 403) and (not loc or loc.startswith("/")) and not loc.startswith("//"), loc


@pytest.mark.parametrize("key", ["..%2F..%2Fadmin", "portfolio%00", "<script>", "PORTFOLIO"])
def test_odd_report_keys_are_not_found(client_for, key):
    assert client_for("csu_ceo").get(f"/reports/{key}").status_code == 404


def test_report_filters_never_reach_queries_unvalidated(client_for):
    c = client_for("csu_ceo")
    for q in ("account[$ne]=x", "csm=%7B%22%24gt%22%3A%22%22%7D", "segment=%24where", "start=not-a-date"):
        assert c.get(f"/reports/portfolio?{q}").status_code == 200
