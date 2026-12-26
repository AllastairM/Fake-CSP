"""End-to-end tests (CSP-D-176): the app runs as a real server (mock database, synthetic seed, fake CRM, dev
sign-in) and Playwright drives it in headless Chromium, through the same pages, forms and scripts a person uses.

They run only when CSP_E2E=1 (the CI job `e2e` sets it), because they need a browser:

    python -m playwright install chromium
    $env:CSP_E2E="1"; python -m pytest tests/e2e

To verify a deployed rehearsal (CSP-D-175) instead of a local server, set CSP_E2E_BASE_URL to its address. The tests
then sign in there with dev sign-in and accept its self-signed certificate. A rehearsal holds synthetic data only.

The `crm_pair` fixture (V2 Phase 10) also starts the real Fake-CRM app from a checkout (FAKE_CRM_SRC, or Fake-CRM next
to this repository) and a second CSP server that talks to it over HTTP, with a service key and signing key generated
for the run. Tests that use it skip without a checkout (CI checks out only this repository) and against a rehearsal.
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
CRM_SRC = Path(os.environ.get("FAKE_CRM_SRC") or ROOT.parent / "Fake-CRM" / "src")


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


def _serve(app_dir: Path, factory: str, env: dict, port: int, probe: str = "/login"):
    """Start one app under uvicorn on 127.0.0.1:port and wait until `probe` answers 200. Returns (url, stop)."""
    log = tempfile.TemporaryFile()  # a file, not a pipe: a full pipe would stall the server
    proc = subprocess.Popen(  # noqa: S603 - fixed argv: this interpreter running the app under test
        [sys.executable, "-m", "uvicorn", "--factory", factory, "--app-dir", str(app_dir),
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env={**os.environ, **env}, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 300  # the synthetic seed and CRM cache load first
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log.seek(0)
            raise RuntimeError("the app stopped while starting:\n" + log.read().decode(errors="replace")[-4000:])
        try:
            with urllib.request.urlopen(f"{url}{probe}", timeout=2) as r:  # noqa: S310 - local test server
                if r.status == 200:
                    break
        except OSError:
            time.sleep(0.5)
    else:
        proc.kill()
        log.seek(0)
        raise RuntimeError("the app did not start within 300 seconds:\n" + log.read().decode(errors="replace")[-4000:])

    def stop():
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    return url, stop


def _csp_env(port: int) -> dict:
    return {"CSP_ENV": "development", "AUTH_MODE": "dev", "CRM_MODE": "fake", "SEED_ON_START": "true",
            "MONGODB_URI": "", "CONTROL_MONGODB_URI": "", "WORKER_ENABLED": "false", "SECRET_STORE": "memory",
            "EMAIL_SENDER": "outbox", "AI_PROVIDER": "local", "SECRET_KEY": secrets.token_hex(32),
            "CSP_PUBLIC_URL": f"http://127.0.0.1:{port}"}


@pytest.fixture(scope="session")
def base_url():
    if REMOTE:
        yield REMOTE
        return
    port = _free_port()
    url, stop = _serve(ROOT / "src", "csp.web.app:get_app", _csp_env(port), port)
    yield url
    stop()


@pytest.fixture(scope="session")
def crm_pair():
    """(csp_url, crm_url): the real Fake-CRM and a CSP connected to it over HTTP, both with synthetic seeds."""
    if REMOTE:
        pytest.skip("the cross-app test runs only against local servers")
    if not (CRM_SRC / "crm" / "service_auth.py").exists():
        pytest.skip("Fake-CRM checkout not found (set FAKE_CRM_SRC)")
    import base64
    import hashlib

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    service_key = "svc-" + secrets.token_hex(24)  # generated per run; never a real key
    signing = Ed25519PrivateKey.generate()
    seed = base64.urlsafe_b64encode(signing.private_bytes_raw()).decode().rstrip("=")
    public = base64.urlsafe_b64encode(signing.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    crm_port, csp_port = _free_port(), _free_port()
    crm_url, stop_crm = _serve(CRM_SRC, "crm.web.app:get_app", {
        "CRM_ENV": "development", "AUTH_MODE": "dev", "MONGODB_URI": "", "SEED_ON_START": "true",
        "SECRET_KEY": secrets.token_hex(32), "CSP_SERVICE_KEY_SHA256": hashlib.sha256(service_key.encode()).hexdigest(),
        "CSP_ASSERTION_PUBLIC_KEYS": f"csp-1:{public.rstrip('=')}", "CSP_APP_URL": f"http://127.0.0.1:{csp_port}",
        "GOOGLE_CLIENT_ID": "", "CSP_EVENTS_URL": ""}, crm_port)
    try:
        csp_url, stop_csp = _serve(ROOT / "src", "csp.web.app:get_app", {
            **_csp_env(csp_port), "CRM_MODE": "http", "CRM_BASE_URL": f"{crm_url}/api/service/v1", "CRM_SERVICE_KEY": service_key,
            "CRM_ASSERTION_PRIVATE_KEY": seed, "CRM_ASSERTION_KEY_ID": "csp-1"}, csp_port)
    except BaseException:
        stop_crm()
        raise
    yield csp_url, crm_url
    stop_csp()
    stop_crm()


@pytest.fixture(scope="session")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def sign_in(browser, base_url):
    """sign_in(name, at=None) -> a page signed in to the CSP as that seed person, in the development default tenant
    (at: another CSP's address, such as crm_pair's)."""
    contexts = []

    def _sign_in(name: str, at: str | None = None):
        ctx = browser.new_context(base_url=at or base_url, ignore_https_errors=bool(REMOTE))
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


@pytest.fixture
def crm_sign_in(browser):
    """crm_sign_in(crm_url, name) -> a page signed in to Fake-CRM with its dev sign-in."""
    contexts = []

    def _sign_in(crm_url: str, name: str):
        ctx = browser.new_context(base_url=crm_url)
        contexts.append(ctx)
        page = ctx.new_page()
        page.set_default_timeout(20_000)
        page.goto("/login")
        page.locator("form[action='/auth/dev'] button", has_text=name).first.click()
        page.wait_for_load_state()
        assert "/login" not in page.url, page.url
        return page

    yield _sign_in
    for ctx in contexts:
        ctx.close()
