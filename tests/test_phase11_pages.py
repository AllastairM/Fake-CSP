"""V2 Phase 11 pages: API keys (administrators), data management, CSV import with preview, record history,
archive and restore, survey preferences (CSP-D-190 to CSP-D-195)."""
from __future__ import annotations

import re

from csp.services import api_keys

from .conftest import csrf_of


def _customer(db, n=0):
    return [d["_id"] for d in db.crm_accounts.find({"deleted": False, "record.account_type": "Customer",
                                                    "record.org_role": {"$ne": "Site"}}).sort("_id", 1)][n]


def test_an_admin_issues_a_key_shown_once_and_revokes_it(client_for, platform, db):
    api_keys.clear_cache()
    c = client_for("csu_admin")
    page = c.get("/admin/api-keys")
    assert page.status_code == 200 and "Issue a key" in page.text and 'href="/admin/api-keys"' in page.text
    r = c.post("/admin/api-keys", data={"csrf_token": csrf_of(c, "/admin/api-keys"), "name": "Ticketing sync",
                                        "scope_tasks": "write", "scope_activities": "read",
                                        "scope_success_plans": "none", "scope_survey_contacts": "none"})
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    token = re.search(r'value="(cspk_[^"]+)"', r.text).group(1)
    assert token not in str(c.cookies.jar) and "Copy it now" in r.text
    again = c.get("/admin/api-keys").text
    assert token not in again and "Activities (read), Tasks (read and write)" in again
    key_id = re.search(r"cspk_(apk_[0-9a-f]{12})_", token).group(1)
    r = c.post(f"/admin/api-keys/{key_id}/revoke", data={"csrf_token": csrf_of(c, "/admin/api-keys")},
               follow_redirects=False)
    assert r.status_code == 303
    assert "Revoked" in c.get("/admin/api-keys").text


def test_only_administrators_see_api_keys(client_for):
    c = client_for("csu_vpcx")
    assert c.get("/admin/api-keys").status_code == 403
    assert 'href="/admin/api-keys"' not in c.get("/data").text


def test_import_preview_and_apply_through_the_page(client_for, db):
    c = client_for("csu_ops1")
    home = c.get("/data")
    assert home.status_code == 200 and "Import or update by CSV" in home.text
    assert c.get("/data/templates/tasks.csv").text.startswith("id,version,account_id,title")
    acc = _customer(db)
    csv = f"account_id,title,priority\n{acc},Imported from the page,high\n{acc},,low\n"
    r = c.post("/data/imports", data={"csrf_token": csrf_of(c, "/data"), "object": "tasks"},
               files={"file": ("tasks.csv", csv.encode(), "text/csv")}, follow_redirects=False)
    assert r.status_code == 303
    url = r.headers["location"]
    preview = c.get(url).text
    assert "Nothing changed yet" in preview and "Give the title" in preview and "Apply 1 rows" in preview
    assert not db.tasks.find_one({"title": "Imported from the page"})
    r = c.post(url + "/apply", data={"csrf_token": csrf_of(c, url)}, follow_redirects=False)
    assert r.status_code == 303
    done = c.get(url).text
    assert "Applied" in done and "Created" in done and "Skipped" in done
    t = db.tasks.find_one({"title": "Imported from the page"})
    assert t and t["owner_id"] == "csu_ops1"
    assert "tasks.csv" in c.get("/data").text
    assert "Imported from the page" in c.get("/data/export/tasks.csv").text


def test_record_page_edits_archives_restores_and_shows_history(client_for, db):
    c = client_for("csu_ops1")
    acc = _customer(db)
    c.post(f"/accounts/{acc}/tasks", data={"csrf_token": csrf_of(c, f"/accounts/{acc}?tab=playbooks"),
                                           "title": "Prepare QBR", "priority": "normal"})
    t = db.tasks.find_one({"title": "Prepare QBR"})
    assert f"/data/tasks/{t['_id']}" in c.get(f"/accounts/{acc}?tab=playbooks").text
    url = f"/data/tasks/{t['_id']}"
    page = c.get(url)
    assert page.status_code == 200 and "Prepare QBR" in page.text and "Task created" in page.text
    r = c.post(url, data={"csrf_token": csrf_of(c, url), "version": "1", "title": "Prepare the QBR",
                          "priority": "high", "description": "", "owner_id": "csu_ops1", "due_date": "",
                          "status": "open", "external_id": ""}, follow_redirects=False)
    assert r.status_code == 303
    page = c.get(url).text
    assert "Prepare the QBR" in page and "Task updated" in page and "CSP pages" in page
    c.post(url + "/archive", data={"csrf_token": csrf_of(c, url), "version": "2"})
    assert "Archived" in c.get(url).text
    assert "Prepare the QBR" not in c.get(f"/accounts/{acc}?tab=playbooks").text
    stale = c.post(url, data={"csrf_token": csrf_of(c, url), "version": "3", "title": "x"}, follow_redirects=False)
    assert stale.status_code == 303 and db.tasks.find_one({"_id": t["_id"]})["title"] == "Prepare the QBR"
    c.post(url + "/restore", data={"csrf_token": csrf_of(c, url), "version": "3"})
    assert "Prepare the QBR" in c.get(f"/accounts/{acc}?tab=playbooks").text


def test_survey_preferences_page(client_for, db):
    c = client_for("csu_csm1")
    assert "Survey preferences" in c.get("/surveys").text
    page = c.get("/data/survey_contacts")
    assert page.status_code == 200 and "Mark a contact do not survey" in page.text
    contact = re.search(r'<option value="(con_[^"]+)"', page.text).group(1)
    r = c.post("/data/survey_contacts", data={"csrf_token": csrf_of(c, "/data/survey_contacts"),
                                              "contact_id": contact, "reason": "asked", "note": "Prefers calls"},
               follow_redirects=False)
    assert r.status_code == 303
    rec = c.get(r.headers["location"]).text
    assert "Survey preference" in rec and "Asked not to be surveyed" in rec
    assert "Do not survey" in c.get("/data/survey_contacts").text


def test_activity_on_the_timeline_links_to_its_record(client_for, db):
    c = client_for("csu_csm1")
    c.post("/accounts/acc_00001/activities", data={"csrf_token": csrf_of(c, "/accounts"), "type": "note",
                                                   "subject": "Linked note", "body": "x"})
    a = db.activities.find_one({"subject": "Linked note"})
    assert f"/data/activities/{a['_id']}" in c.get("/accounts/acc_00001?tab=timeline").text
    assert "Linked note" in c.get(f"/data/activities/{a['_id']}").text
