"""V2 Phase 11 workflows through the browser (addendum §7; CSP-D-190 to CSP-D-195).

An administrator issues a key and an integration uses it against the running server; CS Ops imports a CSV with a
preview; a CSM marks a contact do not survey. Run with CSP_E2E=1 (see conftest.py).
"""
import json
import re
import secrets
import ssl
import urllib.error
import urllib.request


def _body(page) -> str:
    return page.locator("body").inner_text()


def _call(base_url: str, method: str, path: str, token: str, body: dict | None = None) -> tuple[int, dict]:
    """One API call as an integration: no browser, no cookie, only the key."""
    req = urllib.request.Request(f"{base_url}{path}", method=method,  # noqa: S310 - the server under test
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    ctx = ssl._create_unverified_context() if base_url.startswith("https://") else None  # noqa: S323 - rehearsal cert
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:  # noqa: S310
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _customer(page) -> str:
    page.goto("/accounts")
    for a in page.locator("a[href^='/accounts/acc_']").all():
        href = (a.get_attribute("href") or "").split("?")[0]
        if re.fullmatch(r"/accounts/acc_\d+", href):
            return href.rsplit("/", 1)[1]
    raise AssertionError("no account to work on")


def test_an_integration_key_works_once_issued_and_stops_when_revoked(sign_in, base_url):
    admin = sign_in("CSP Administrator")
    admin.goto("/admin/api-keys")
    name = f"E2E sync {secrets.token_hex(3)}"
    admin.fill("#k-name", name)
    admin.select_option("#k-tasks", "write")
    admin.locator("form[action='/admin/api-keys'] button[type=submit]").click()
    admin.wait_for_load_state()
    assert "Copy it now" in _body(admin)
    token = admin.locator("#new-key").input_value()
    assert token.startswith("cspk_apk_")
    account = _customer(sign_in("Tessa Wright"))

    status, task = _call(base_url, "POST", "/api/v1/tasks", token,
                         {"account_id": account, "title": f"From the integration {secrets.token_hex(3)}",
                          "external_id": f"E2E-{secrets.token_hex(4)}"})
    assert status == 201, task
    assert _call(base_url, "POST", "/api/v1/tasks", token,
                 {"account_id": account, "title": "Again", "external_id": task["external_id"]})[0] == 409
    assert _call(base_url, "GET", "/api/v1/activities", token)[0] == 403  # not in the key's scopes

    ops = sign_in("Tessa Wright")
    ops.goto(f"/data/tasks/{task['id']}")
    text = _body(ops)
    assert task["title"] in text and "API" in text and name in text

    admin.goto("/admin/api-keys")
    admin.locator("tr", has_text=name).locator("button", has_text="Revoke").click()
    admin.wait_for_load_state()
    assert "revoked" in _body(admin)
    assert _call(base_url, "GET", "/api/v1/tasks", token)[0] == 401


def test_cs_ops_imports_tasks_with_a_preview(sign_in):
    page = sign_in("Tessa Wright")
    account = _customer(page)
    title = f"Imported in the browser {secrets.token_hex(3)}"
    csv = f"account_id,title,priority\n{account},{title},high\n{account},,low\n"
    page.goto("/data")
    page.select_option("#imp-object", "tasks")
    page.set_input_files("#imp-file", files=[{"name": "tasks.csv", "mimeType": "text/csv", "buffer": csv.encode()}])
    page.locator("form[action='/data/imports'] button[type=submit]").click()
    page.wait_for_load_state()
    text = _body(page)
    assert "Nothing changed yet" in text and "Give the title" in text
    page.locator("form[action$='/apply'] button").click()
    page.wait_for_load_state()
    text = _body(page)
    assert "Applied" in text and "Created" in text and "Skipped" in text
    page.locator("a[href^='/data/tasks/tsk_']").first.click()
    page.wait_for_load_state()
    assert title in _body(page) and "CSV import" in _body(page)


def test_a_csm_marks_a_contact_do_not_survey(sign_in):
    page = sign_in("Sam Patel")
    page.goto("/surveys")
    page.locator("a", has_text="Survey preferences").click()
    page.wait_for_load_state()
    options = page.locator("#sc-contact option")
    assert options.count() > 0
    page.select_option("#sc-contact", index=options.count() - 1)
    page.select_option("#sc-reason", "asked")
    page.locator("form[method=post][action='/data/survey_contacts'] button[type=submit]").click()
    page.wait_for_load_state()
    text = _body(page)
    if "already" in text:  # a rerun against the same server: that contact already has one
        return
    assert "Asked not to be surveyed" in text and "Survey preference" in text
