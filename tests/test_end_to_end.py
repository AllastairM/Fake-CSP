"""Guide Phase 10: end-to-end flows through the whole application.

Each test starts where the work starts (a CRM change, a CSM's task, a playbook launch, a survey answer) and
follows it through the event receiver, the worker, the CSP services and the web pages to the dashboard, the
reports and the export, as one person and then as another who may not see it.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, timedelta

from fastapi.testclient import TestClient

from csp.integration import worker

from .conftest import csrf_of
from .test_integration import SECRET, event, signed

ACC = "acc_00112"  # Silverline Regional Health: Sam Patel's customer, us-east-1


def _login(app, uid):
    c = TestClient(app)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid})
    return c


def _post(c, path, data, page):
    return c.post(path, data={"csrf_token": csrf_of(c, page), **data}, follow_redirects=False)


def test_a_crm_change_reaches_the_dashboard_reports_and_export(app_factory, db):
    app = app_factory(crm_event_secret=SECRET)
    crm = app.state.crm
    acc = next(a for a in crm._data["accounts"] if a["id"] == ACC)
    acc["display_name"] = "Silverline Regional Health (renamed in CRM)"
    acc["version"] += 1
    headers, body = signed(event(ACC, acc["version"], n=77))
    anon = TestClient(app)
    assert anon.post("/integrations/crm/events", content=body, headers=headers).status_code == 202
    worker.run_job(db, crm, "inbox", force=True)
    assert db.crm_accounts.find_one({"_id": ACC})["record"]["display_name"].endswith("(renamed in CRM)")

    sam = _login(app, "csu_csm1")
    assert "renamed in CRM" in sam.get("/reports/portfolio").text
    rows = list(csv.reader(io.StringIO(sam.get("/reports/portfolio/export?format=csv").content.decode("utf-8-sig"))))
    assert any(r[0].endswith("(renamed in CRM)") for r in rows)
    other = _login(app, "csu_csm2")  # not Laura's customer
    assert "renamed in CRM" not in other.get("/reports/portfolio").text


def test_an_overdue_task_shows_on_the_dashboard_and_in_the_tasks_report(app_factory, db):
    app = app_factory()
    sam = _login(app, "csu_csm1")
    before = int(re.search(r'Overdue tasks</div><div class="value">(\d+)', sam.get("/").text).group(1))
    r = _post(sam, f"/accounts/{ACC}/tasks", {"title": "Send the renewal quote", "owner_id": "csu_csm1",
                                             "priority": "high", "due_date": (date.today() - timedelta(days=3)).isoformat()},
              f"/accounts/{ACC}?tab=playbooks")
    assert r.status_code == 303
    after = int(re.search(r'Overdue tasks</div><div class="value">(\d+)', sam.get("/").text).group(1))
    assert after == before + 1
    report = sam.get("/reports/tasks").text
    assert "Sam Patel" in report
    portfolio = sam.get(f"/reports/portfolio?account={ACC}").text
    assert re.search(r">1</td>\s*</tr>", portfolio)  # the account's overdue column
    sup = _login(app, "csu_sup1")
    assert sup.get("/reports/tasks").status_code == 403


def test_a_launched_playbook_counts_as_open_until_it_completes(app_factory, db):
    app = app_factory()
    sam = _login(app, "csu_csm1")
    tid = db.playbook_templates.find_one({"library_key": "at_risk"})["_id"]

    def open_count():
        return int(re.search(r'Open playbooks</div><div class="value">(\d+)', sam.get("/").text).group(1))

    before = open_count()
    r = _post(sam, f"/accounts/{ACC}/playbooks", {"template_id": tid}, f"/accounts/{ACC}?tab=playbooks")
    assert r.status_code == 303 and "/playbooks/executions/" in r.headers["location"]
    assert open_count() == before + 1
    page = sam.get("/reports/playbooks").text
    assert "At-Risk" in page or "At Risk" in page
    ex = db.playbook_executions.find_one({"account_id": ACC, "template_id": tid})
    r = _post(sam, f"/playbooks/executions/{ex['_id']}/cancel", {"reason": "Resolved"}, r.headers["location"])
    assert r.status_code == 303
    assert open_count() == before


def test_a_survey_answer_moves_nps_on_the_dashboard(app_factory, db):
    app = app_factory()
    vpcx = _login(app, "csu_vpcx")
    assert "— · —" in vpcx.get("/").text  # no responses in the window yet
    survey = db.surveys.find_one({"type": "nps", "status": "published"})
    sam = _login(app, "csu_csm1")
    page = f"/surveys/{survey['_id']}/send?account={ACC}"
    r = sam.post(f"/surveys/{survey['_id']}/send/link", data={
        "csrf_token": csrf_of(sam, page), "audience": "contact", "account_id": ACC, "contact_id": "con_00420",
        "expires_in_days": "7"})
    link = re.search(r'id="the-link"[^>]*value="([^"]+)"', r.text).group(1)
    path = "/s/" + link.split("/s/", 1)[1]
    public = TestClient(app)
    form = public.get(path).text
    first = re.search(r'name="(a_q\d+)"', form).group(1)
    assert public.post(path, data={first: "10"}).status_code == 200
    resp = db.survey_responses.find_one({"survey_id": survey["_id"]})
    assert resp and resp["account_id"] == ACC
    home = vpcx.get("/").text
    assert "— · —" not in home and "/reports/surveys" in home
    assert "Silverline" in vpcx.get("/reports/surveys").text
    other = _login(app, "csu_csm2")  # sees the survey but not Sam's account
    assert "Silverline" not in other.get("/reports/surveys").text
