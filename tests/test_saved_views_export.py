"""Guide Phase 10: saved views, default dashboards and report export (PRD 4 and 13)."""
from __future__ import annotations

import csv
import io
import re

import pytest
from openpyxl import load_workbook

from csp.services import exporting, saved_views
from tests.conftest import csrf_of


def _form_token(c, path: str, action: str) -> str:
    """The CSRF token inside the page's own form (not the sign-out form), so a form without one fails."""
    html = c.get(path).text
    form = re.search(rf'<form method="post" action="{re.escape(action)}"[^>]*>(.*?)</form>', html, re.S)
    assert form, f"no form posting to {action} on {path}"
    token = re.search(r'name="csrf_token" value="([^"]*)"', form.group(1))
    assert token and token.group(1), f"the {action} form on {path} has no CSRF token"
    return token.group(1)


def _save(c, target="dashboard", name="EU at risk", **extra):
    page = "/" if target == "dashboard" else f"/reports/{target}"
    data = {"csrf_token": _form_token(c, page, "/views"), "target": target,
            "name": name, "data_region": "eu-west-1", "health_status": "At Risk", **extra}
    return c.post("/views", data=data, follow_redirects=False)


@pytest.mark.parametrize("page", ["/", "/reports/portfolio"])
def test_every_post_form_on_report_pages_carries_a_token(client_for, page):
    c = client_for("csu_vpcx")
    _save(c, target="dashboard" if page == "/" else "portfolio", name="Mine")
    html = c.get(page).text
    forms = re.findall(r'<form method="post"[^>]*>(.*?)</form>', html, re.S)
    assert len(forms) >= 3  # sign out, make default, delete, save
    for body in forms:
        assert re.search(r'name="csrf_token" value="[^"]+"', body), body[:200]


# ---- saved views ----------------------------------------------------------------------------------------------

def test_saving_a_view_keeps_only_valid_filters_and_audits(db, client_for):
    c = client_for("csu_csm1")
    r = _save(c, csm="x' || '1", segment="Enterprise")
    assert r.status_code == 303 and "?view=svw_" in r.headers["location"]
    v = db.saved_views.find_one({"owner_id": "csu_csm1"})
    assert v["filters"]["data_region"] == "eu-west-1" and "csm" not in v["filters"]
    assert "start" not in v["filters"]  # relative range kept unless dates were chosen
    a = db.audit_log.find_one({"action": "saved_view_created", "record_id": v["_id"]})
    assert a and a["detail"]["filter_data_region"] == "eu-west-1"
    page = c.get(r.headers["location"]).text
    assert "EU at risk" in page and 'value="eu-west-1" selected' in page


def test_view_names_are_checked(client_for):
    c = client_for("csu_csm1")
    _save(c, name="<script>")
    assert "a name of up to 80 characters" in c.get("/").text
    _save(c, name="Mine")
    _save(c, name="Mine")
    assert "already have a view with that name" in c.get("/").text


def test_default_dashboard_applies_until_cleared(db, client_for):
    c = client_for("csu_csm1")
    _save(c, name="EU", default="1")
    assert db.user_preferences.find_one({"_id": "csu_csm1"})["default_views"]["dashboard"]
    assert 'value="eu-west-1" selected' in c.get("/").text
    assert 'value="eu-west-1" selected' not in c.get("/?clear=1").text
    c.post("/views/default", data={"csrf_token": csrf_of(c, "/"), "target": "dashboard", "view_id": ""})
    assert 'value="eu-west-1" selected' not in c.get("/").text


def test_only_leaders_and_ops_may_share_views(db, client_for):
    csm = client_for("csu_csm1")
    assert _save(csm, name="Team view", shared="1").status_code == 403
    assert db.audit_log.find_one({"actor_id": "csu_csm1", "action": "permission_denied", "object": "saved_view"})
    lead = client_for("csu_vpcx")
    assert _save(lead, name="Team view", shared="1").status_code == 303
    assert "Team view" in csm.get("/").text  # shared views are listed for everyone with the page


def test_a_shared_view_runs_with_the_viewers_access_not_the_authors(db, client_for):
    lead = client_for("csu_vpcx")
    _save(lead, target="portfolio", name="All EU", shared="1", health_status="")
    vid = db.saved_views.find_one({"name": "All EU"})["_id"]
    lead_rows = lead.get(f"/reports/portfolio?view={vid}").text.count('href="/accounts/')
    csm_rows = client_for("csu_csm1").get(f"/reports/portfolio?view={vid}").text.count('href="/accounts/')
    assert csm_rows < lead_rows


def test_views_of_reports_the_person_may_not_run_are_hidden(db, client_for):
    lead = client_for("csu_vpcx")
    _save(lead, target="arr_at_risk", name="Risk", shared="1")
    vid = db.saved_views.find_one({"name": "Risk"})["_id"]
    sup = client_for("csu_sup1")
    assert sup.get(f"/reports/arr_at_risk?view={vid}").status_code == 403
    assert "Risk" not in sup.get("/reports").text


def test_only_the_owner_or_a_sharer_may_delete(db, client_for):
    c = client_for("csu_csm1")
    _save(c, name="Mine")
    vid = db.saved_views.find_one({"name": "Mine"})["_id"]
    other = client_for("csu_csm2")
    assert other.post(f"/views/{vid}/delete", data={"csrf_token": csrf_of(other, "/")}).status_code == 403
    c.post(f"/views/{vid}/delete", data={"csrf_token": csrf_of(c, "/")})
    assert db.saved_views.count_documents({"_id": vid}) == 0


def test_view_posts_need_csrf(db, client_for):
    c = client_for("csu_csm1")
    r = c.post("/views", data={"target": "dashboard", "name": "x"}, follow_redirects=False)
    assert r.status_code == 303 and "expired" in c.get("/").text
    assert db.saved_views.count_documents({}) == 0


def test_targets_cover_every_report():
    from csp.services import reports
    assert set(saved_views.TARGETS) == {"dashboard", *reports.BY_KEY}


# ---- export ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", ['=HYPERLINK("http://x")', "+1+1", "-2", "@SUM(A1)", "\tcmd", "\rcmd"])
def test_spreadsheet_formulas_are_neutralised(value):
    assert exporting.safe_text(value).startswith("'")
    assert exporting.safe_text("Normal") == "Normal"


def test_csv_export_matches_the_screen_and_is_audited(db, client_for):
    c = client_for("csu_ceo")
    r = c.get("/reports/portfolio/export?format=csv&data_region=eu-west-1")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert re.match(r'attachment; filename="csp-portfolio-\d{4}-\d{2}-\d{2}\.csv"', r.headers["content-disposition"])
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][0] == "Account" and "ARR" in rows[0]
    page = c.get("/reports/portfolio?data_region=eu-west-1").text
    assert len(rows) - 2 == page.count('href="/accounts/')  # header + total row
    a = db.audit_log.find_one({"action": "report_exported", "actor_id": "csu_ceo"})
    assert a["detail"]["format"] == "csv" and a["detail"]["filter_data_region"] == "eu-west-1"


def test_xlsx_export_keeps_numbers_numeric_and_lists_filters(client_for):
    r = client_for("csu_ceo").get("/reports/portfolio/export?format=xlsx&data_region=eu-west-1")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    ws = wb.worksheets[0]
    head = [c.value for c in ws[1]]
    arr = head.index("ARR") + 1
    assert isinstance(ws.cell(row=2, column=arr).value, (int, float))
    about = wb["About"]
    assert any("eu-west-1" in [str(x) for x in row] for row in about.iter_rows(values_only=True))
    for row in ws.iter_rows(values_only=True):
        for v in row:
            assert not (isinstance(v, str) and v[:1] in "=+-@"), v


def test_export_leaves_out_commercial_columns_without_the_grant(client_for):
    r = client_for("csu_sup1").get("/reports/portfolio/export?format=csv")
    head = next(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert "ARR" not in head and "Next renewal" not in head


def test_unknown_export_format_is_404(client_for):
    assert client_for("csu_ceo").get("/reports/portfolio/export?format=pdf").status_code == 404
