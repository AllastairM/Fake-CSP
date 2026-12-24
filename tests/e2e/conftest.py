"""End-to-end tests (CSP-D-176): the app runs as a real server (mock database, synthetic seed, fake CRM, dev
sign-in) and Playwright drives it in headless Chromium, through the same pages, forms and scripts a person uses.

They run only when CSP_E2E=1 (the CI job `e2e` sets it), because they need a browser:

    python -m playwright install chromium
    $env:CSP_E2E="1"; python -m pytest tests/e2e

To verify a deployed rehearsal (CSP-D-175) instead of a local server, set CSP_E2E_BASE_URL to its address. The tests
then sign in there with dev sign-in and accept its self-signed certificate. A rehearsal holds synthetic data only.
"""
from __future__ import annotations

import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def pytest_collection_modifyitems(config, items):
    if os.environ.get("CSP_E2E") == "1":
        return
    skip = pytest.mark.skip(reason="end-to-end tests run with CSP_E2E=1 (they need Playwright's Chromium)")
    for item in items:
        if "e2e" in item.nodeid.replace("\\", "/").split("/"):
            item.add_marker(skip)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


REMOTE = (os.environ.get("CSP_E2E_BASE_URL") or "").rstrip("/")


@pytest.fixture(scope="session")
def base_url():
    if REMOTE:
        yield REMOTE
        return
    port = _free_port()
    env = {**os.environ, "CSP_ENV": "development", "AUTH_MODE": "dev", "CRM_MODE": "fake", "SEED_ON_START": "true",
           "MONGODB_URI": "", "CONTROL_MONGODB_URI": "", "WORKER_ENABLED": "false", "SECRET_STORE": "memory",
           "EMAIL_SENDER": "outbox", "AI_PROVIDER": "local", "SECRET_KEY": secrets.token_hex(32),
           "CSP_PUBLIC_URL": f"http://127.0.0.1:{port}"}
    log = tempfile.TemporaryFile()  # a file, not a pipe: a full pipe would stall the server
    proc = subprocess.Popen(  # noqa: S603 - fixed argv: this interpreter running the app under test
        [sys.executable, "-m", "uvicorn", "--factory", "csp.web.app:get_app", "--app-dir", "src",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 300  # the synthetic seed and CRM cache load first
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log.seek(0)
            raise RuntimeError("the app stopped while starting:\n" + log.read().decode(errors="replace")[-4000:])
        try:
            with urllib.request.urlopen(f"{url}/login", timeout=2) as r:  # noqa: S310 - local test server
                if r.status == 200:
                    break
        except OSError:
            time.sleep(0.5)
    else:
        proc.kill()
        raise RuntimeError("the app did not start within 300 seconds")
    yield url
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()


@pytest.fixture(scope="session")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def sign_in(browser, base_url):
    """sign_in(name) -> a page signed in as that seed person, in the development default tenant."""
    contexts = []

    def _sign_in(name: str):
        ctx = browser.new_context(base_url=base_url, ignore_https_errors=bool(REMOTE))
        contexts.append(ctx)
        page = ctx.new_page()
        page.set_default_timeout(60_000 if REMOTE else 20_000)
        page.goto("/login")
        page.locator("form[action='/auth/dev'] button", has_text=name).first.click()
        page.wait_for_load_state()
        if page.url.rstrip("/").endswith("/tenants"):
            page.locator("form[action='/tenants/switch'] button").first.click()
            page.wait_for_load_state()
        assert "/login" not in page.url, page.url
        return page

    yield _sign_in
    for ctx in contexts:
        ctx.close()
