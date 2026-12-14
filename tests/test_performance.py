"""Guide Phase 10: performance checks against a synthetic portfolio 25 times the seed (about 1,000 accounts).

Budgets are in docs/phase-10/PERFORMANCE.md. On the in-memory mock database they are generous ceilings that
catch a report going quadratic. With CSP_TEST_MONGODB_URI set, the same checks run on a real MongoDB with the
production budget (p95 page time under 1.5 seconds). Production load at real data volumes is not covered:
the release readiness report lists it as not verified.
"""
from __future__ import annotations

import os
import sys
import time
import uuid
from pathlib import Path
from statistics import quantiles

import mongomock
import pymongo
import pytest

import csp.db as csp_db
from csp import seed
from csp.access import grant_for
from csp.crm_client import make_client
from csp.security import CurrentUser, can
from csp.services import reports

from .conftest import csrf_of, make_settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import synthetic_volume  # noqa: E402

pytestmark = pytest.mark.performance
FACTOR = 25
URI = os.environ.get("CSP_TEST_MONGODB_URI")


def _budget(real: bool) -> tuple[float, float]:
    """(per report or dashboard, p95 per page) in seconds."""
    return (1.5, 1.5) if real else (6.0, 8.0)


@pytest.fixture(params=["mock", "real"])
def big(request):
    if request.param == "real":
        if not URI:
            pytest.skip("CSP_TEST_MONGODB_URI is not set")
        client = pymongo.MongoClient(URI, tz_aware=True, serverSelectionTimeoutMS=3000)
        db = client[f"csp_perf_{uuid.uuid4().hex[:8]}"]
        csp_db.ensure_schema(db, real=True)
    else:
        client = None
        db = mongomock.MongoClient(tz_aware=True)["csp_perf"]
        csp_db.ensure_schema(db, real=False)
    seed.run(db, force=True)
    csp_db._db = db
    from csp.web.app import bootstrap_fake_cache
    crm = make_client(make_settings())
    bootstrap_fake_cache(db, crm)
    synthetic_volume.grow(db, FACTOR)
    yield db, crm, request.param == "real"
    if client is not None:
        client.drop_database(db.name)


def test_dashboard_and_every_report_stay_within_budget(big):
    db, crm, real = big
    per_report, _ = _budget(real)
    user = CurrentUser.from_doc(db.users.find_one({"_id": "csu_ceo"}))
    grant = grant_for(db, crm, user)
    f = reports.parse_filters({})
    t = time.perf_counter()
    m = reports.dashboard(db, user, grant, f)
    assert time.perf_counter() - t < per_report
    assert m["accounts"] >= 39 * FACTOR * 0.9
    slow = {}
    for rep in reports.REPORTS:
        if not can(user, rep.permission):
            continue
        t = time.perf_counter()
        try:
            reports.run(db, user, grant, rep.key, f)
        except reports.ReportDenied:
            pass
        took = time.perf_counter() - t
        if took >= per_report:
            slow[rep.key] = round(took, 2)
    assert not slow, slow


def test_page_p95_within_budget(big, app_factory):
    db, _, real = big
    _, p95_budget = _budget(real)
    from fastapi.testclient import TestClient
    app = app_factory(sync_cache=False)
    csp_db._db = db
    c = TestClient(app)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_ceo"})
    pages = ["/", "/reports", "/reports/portfolio", "/reports/health_by_group", "/reports/arr_at_risk",
             "/reports/renewal_forecast", "/accounts"]
    times = []
    for _ in range(3):
        for p in pages:
            t = time.perf_counter()
            assert c.get(p).status_code == 200, p
            times.append(time.perf_counter() - t)
    p95 = quantiles(times, n=20)[-1]
    assert p95 < p95_budget, round(p95, 2)


def test_export_of_the_whole_portfolio_is_bounded(big, app_factory):
    db, _, real = big
    from fastapi.testclient import TestClient
    app = app_factory(sync_cache=False)
    csp_db._db = db
    c = TestClient(app)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_ceo"})
    t = time.perf_counter()
    r = c.get("/reports/portfolio/export?format=xlsx")
    assert r.status_code == 200 and len(r.content) < 5_000_000
    assert time.perf_counter() - t < (5.0 if real else 15.0)
