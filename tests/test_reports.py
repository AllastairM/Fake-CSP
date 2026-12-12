"""Guide Phase 10: reports and the executive dashboard (PRD 4 and 13).

Every report must respect record-level and field-level authorization, so these tests compare what each role
gets with what the CRM grant lets that role open.
"""
from __future__ import annotations

import re
from datetime import date

import pytest

from csp.access import grant_for
from csp.crm_client import make_client
from csp.security import CurrentUser, can
from csp.services import reports
from tests.conftest import make_settings

ROLES = ["csu_ceo", "csu_vpcx", "csu_csm5", "csu_csm1", "csu_ops1", "csu_onb1", "csu_sup1", "csu_ae1"]


def _grant(db, uid):
    user = CurrentUser.from_doc(db.users.find_one({"_id": uid}))
    return user, grant_for(db, make_client(make_settings()), user)


@pytest.fixture
def cache(app_factory):
    app_factory()  # fills the CRM cache from the fake CRM, as SEED_ON_START does


# ---- filters ------------------------------------------------------------------------------------------------

def test_filters_default_to_the_last_90_days_and_drop_bad_values():
    f = reports.parse_filters({"account": "x' || 1==1", "data_region": "ap-south-1", "health_status": "Great",
                               "renewal_days": "7", "group_by": "$where", "period": "2026-13",
                               "segment": "a" * 200}, today=date(2026, 12, 11))
    assert f["start"] == date(2026, 9, 12) and f["end"] == date(2026, 12, 11)
    assert f["account"] == "" and f["data_region"] == "" and f["health_status"] == ""
    assert f["renewal_days"] == 90 and f["group_by"] == "segment" and f["period"] == ""
    assert len(f["segment"]) == 80


def test_filters_swap_reversed_dates_and_cap_the_range():
    f = reports.parse_filters({"start": "2026-06-01", "end": "2026-01-01"}, today=date(2026, 12, 11))
    assert (f["start"], f["end"]) == (date(2026, 1, 1), date(2026, 6, 1))
    f = reports.parse_filters({"start": "2015-01-01", "end": "2026-01-01"}, today=date(2026, 12, 11))
    assert f["start"] == date(2025, 10, 3)  # more than three years: falls back to 90 days


# ---- record-level and field-level authorization ---------------------------------------------------------------

@pytest.mark.parametrize("uid", ROLES)
def test_every_report_the_role_may_run_works_and_stays_in_scope(db, cache, uid):
    user, grant = _grant(db, uid)
    f = reports.parse_filters({})
    visible = {a["_id"] for a in db.crm_accounts.find(grant.account_filter("account", key="_id"), {"_id": 1})}
    for rep in reports.REPORTS:
        if not can(user, rep.permission):
            assert rep not in reports.available(user)
            continue
        try:
            out = reports.run(db, user, grant, rep.key, f)
        except reports.ReportDenied:
            continue
        assert out["key"] == rep.key and isinstance(out["rows"], list)
        for row in out["rows"]:
            if row.get("account_id"):
                assert row["account_id"] in visible, (rep.key, row)
        money = [c["key"] for c in out["columns"] if c["kind"] == "money"]
        if not grant.commercial:
            assert not money, (rep.key, money)


def test_a_csm_sees_only_their_book_and_an_executive_sees_all(db, cache):
    f = reports.parse_filters({})
    csm, g_csm = _grant(db, "csu_csm1")
    ceo, g_ceo = _grant(db, "csu_ceo")
    mine = reports.run(db, csm, g_csm, "portfolio", f)
    everyone = reports.run(db, ceo, g_ceo, "portfolio", f)
    assert 0 < len(mine["rows"]) < len(everyone["rows"])
    assert {r["account_id"] for r in mine["rows"]} <= {r["account_id"] for r in everyone["rows"]}


def test_support_gets_no_commercial_columns_and_is_told_why(db, cache):
    user, grant = _grant(db, "csu_sup1")
    assert not grant.commercial
    out = reports.run(db, user, grant, "portfolio", reports.parse_filters({}))
    assert "arr" not in [c["key"] for c in out["columns"]]
    assert any("commercial" in n.lower() for n in out["notes"])


def test_revenue_reports_are_refused_without_revenue_permission(db, cache, client_for):
    c = client_for("csu_sup1")
    for key in ("revenue_trend", "renewal_forecast", "arr_at_risk"):
        assert c.get(f"/reports/{key}").status_code == 403
        assert c.get(f"/reports/{key}/export?format=csv").status_code == 403
    assert db.audit_log.count_documents({"actor_id": "csu_sup1", "action": "permission_denied",
                                         "object": "report"}) >= 6


def test_automation_report_needs_automation_permission(client_for):
    assert client_for("csu_csm1").get("/reports/automations").status_code == 403
    assert client_for("csu_ops1").get("/reports/automations").status_code == 200


def test_unknown_report_is_404(client_for):
    assert client_for("csu_ceo").get("/reports/nope").status_code == 404


def test_filters_narrow_every_figure(db, cache):
    user, grant = _grant(db, "csu_ceo")
    eu = reports.run(db, user, grant, "portfolio", reports.parse_filters({"data_region": "eu-west-1"}))
    assert eu["rows"] and all(r["data_region"] == "eu-west-1" for r in eu["rows"])
    risky = reports.run(db, user, grant, "portfolio", reports.parse_filters({"health_status": "Critical"}))
    assert all(r["status"] == "Critical" for r in risky["rows"])


def test_grouped_rows_link_to_the_filtered_records(client_for):
    page = client_for("csu_ceo").get("/reports/health_by_group?group_by=data_region").text
    assert re.search(r'href="/reports/portfolio\?[^"]*data_region=eu-west-1', page)


# ---- dashboard (PRD 4) ----------------------------------------------------------------------------------------

def test_dashboard_has_every_prd_metric_for_an_executive(db, cache):
    user, grant = _grant(db, "csu_ceo")
    m = reports.dashboard(db, user, grant, reports.parse_filters({}))
    for key in ("accounts", "statuses", "risky", "at_risk", "renewals", "revenue", "arr_at_risk", "overdue_tasks",
                "open_playbooks", "open_plans", "surveys"):
        assert key in m, key
    assert m["accounts"] == sum(m["statuses"].values())
    assert m["renewals"]["arr"] is not None


def test_dashboard_leaves_out_what_the_role_may_not_see(db, cache):
    user, grant = _grant(db, "csu_sup1")
    m = reports.dashboard(db, user, grant, reports.parse_filters({}))
    assert "arr_at_risk" not in m and "open_playbooks" not in m
    assert m["revenue"] is None or not m["revenue"].get("figures")


def test_dashboard_page_shows_filters_and_links(client_for):
    page = client_for("csu_ceo").get("/").text
    for text in ("Customer accounts", "At Risk or Critical", "GRR · NRR", "ARR at risk", "Overdue tasks",
                 "Open playbooks", "Open success plans", "NPS · CSAT", 'name="data_region"', 'name="csm"',
                 "/reports/portfolio?", "Save these filters"):
        assert text in page, text
    assert "style=" not in page


def test_dashboard_for_support_has_no_revenue_tiles(client_for):
    page = client_for("csu_sup1").get("/").text
    assert "ARR at risk" not in page and "GRR · NRR" not in page


def test_reports_catalog_lists_only_permitted_reports(client_for):
    page = client_for("csu_sup1").get("/reports").text
    assert "/reports/portfolio" in page and "/reports/arr_at_risk" not in page
    assert "/reports/arr_at_risk" in client_for("csu_ceo").get("/reports").text
