"""Seed integrity, the navigation shell, module pages and Customer 360 tabs."""
import pytest

from csp import seed
from csp.crm_client import Acting
from csp.crm_client.fake import FakeCrmClient
from csp.security import can
from csp.services.modules import ACCOUNT_TABS, MODULES


def test_seed_is_synthetic_idempotent_and_versioned(db):
    assert seed.run(db) is False  # already loaded at this version
    assert db.users.count_documents({}) == len(seed.USERS)
    assert all(u["synthetic"] and u["email"].endswith("@example.com") for u in db.users.find())
    assert seed.run(db, force=True) is True
    assert db.users.count_documents({}) == len(seed.USERS)


def test_exactly_one_admin_and_every_role_is_seeded(db):
    admins = list(db.users.find({"is_admin": True}))
    assert len(admins) == 1 and "crm_user_id" not in admins[0]
    assert {u["role"] for u in db.users.find()} == {"executive", "cs_leader", "cs_manager", "csm", "cs_ops",
                                                    "onboarding", "support"}  # no sales (CSP-D-171)


@pytest.mark.parametrize("uid", ["csu_csm1", "csu_csm5", "csu_vpcx", "csu_ceo", "csu_sup1", "csu_onb1",
                                 "csu_ops1"])
def test_navigation_shows_only_permitted_modules_and_each_page_renders(client_for, user, uid):
    c = client_for(uid)
    html = c.get("/").text
    u = user(uid)
    for m in MODULES:
        allowed = can(u, m.permission)
        assert (f'href="{m.path}"' in html) is allowed, (uid, m.key)
        if m.empty:
            assert c.get(m.path).status_code == (200 if allowed else 403), (uid, m.path)
    for path in ["/accounts", "/api/v1/me", "/healthz"]:
        assert c.get(path).status_code == 200, path


def test_every_module_is_built(client_for):
    """Guide Phase 10 completes the MVP: no module is a placeholder any more."""
    from csp.services.modules import MODULES
    assert not [m.key for m in MODULES if m.empty]
    html = client_for("csu_vpcx").get("/reports").text
    assert "Reports" in html and "Arrives in guide Phase" not in html


def test_customer_360_tabs_render(client_for):
    c = client_for("csu_vpcx")
    acc = FakeCrmClient().list_accounts(Acting("usr_vpcx", "elena.petrova@example.com"), limit=1)["items"][0]["id"]
    for key, label, _phase in ACCOUNT_TABS:
        r = c.get(f"/accounts/{acc}?tab={key}")
        assert r.status_code == 200 and label.replace("&", "&amp;") in r.text, key
    assert c.get(f"/accounts/{acc}?tab=bogus").status_code == 200
    surveys_tab = c.get(f"/accounts/{acc}?tab=surveys").text
    assert "NPS (180 days)" in surveys_tab and 'class="placeholder"' not in surveys_tab
    assert 'class="placeholder"' not in c.get(f"/accounts/{acc}?tab=playbooks").text


def test_owner_names_come_from_the_cached_directory(client_for):
    c = client_for("csu_csm1")
    acc = next(a for a in FakeCrmClient()._data["accounts"] if a["csm_id"] == "usr_csm1")
    assert "Sam Patel" in c.get(f"/accounts/{acc['id']}").text


def test_unknown_account_is_404(client_for):
    assert client_for("csu_vpcx").get("/accounts/acc_99999").status_code == 404


def test_bad_cursor_is_ignored(client_for):
    assert client_for("csu_vpcx").get("/accounts?cursor=abc").status_code == 200


def test_healthz_reports_database_and_crm(client_for):
    body = client_for(None).get("/healthz").json()
    assert body["status"] == "ok" and body["database"] == {"ok": True, "kind": "mock"}
    assert body["crm"] == {"ok": True, "mode": "fake"} and body["env"] == "test"


def test_healthz_is_503_when_the_database_is_down(client_for, db, monkeypatch):
    c = client_for(None)

    def broken(*_a, **_k):
        raise RuntimeError("connection refused")
    monkeypatch.setattr(type(db), "command", broken)
    r = c.get("/healthz")
    assert r.status_code == 503 and r.json()["database"]["ok"] is False


def test_templates_use_no_inline_styles():
    """The CSP's style-src 'self' blocks style attributes in browsers (the test client does not enforce it)."""
    from pathlib import Path

    import csp.web.app
    for t in (Path(csp.web.app.__file__).parent / "templates").glob("*.html"):
        assert 'style="' not in t.read_text(encoding="utf-8"), t.name
