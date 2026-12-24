"""Guide Phase 8 pages: Playbooks, the builder, executions, account tabs and Automation, over HTTP with the
real sign-in, CSRF and role checks."""
import re

from tests.conftest import csrf_of

ACC = "acc_00112"


def _post(c, path, data, page):
    return c.post(path, data={"csrf_token": csrf_of(c, page), **data}, follow_redirects=False)


def _tid(db, key):
    return db.playbook_templates.find_one({"library_key": key})["_id"]


def test_modules_are_live_and_pages_render_for_cs_ops(client_for, db):
    c = client_for("csu_ops1")
    home = c.get("/").text
    assert "Arrives in guide Phase 8" not in home
    for path in ["/playbooks", "/playbooks?view=running", "/playbooks?view=library", "/playbooks?view=plans",
                 "/playbooks/templates/new", "/automation", "/automation?view=runs", "/automation?view=queue",
                 "/automation?view=events", "/automation?view=settings", "/automation?view=migration",
                 "/automation/new", f"/playbooks/templates/{_tid(db, 'at_risk')}/versions/1"]:
        r = c.get(path)
        assert r.status_code == 200, path
        assert "style=" not in r.text, path
    t = db.playbook_templates.find_one({"library_key": "low_usage"})
    for n in t["draft"]["graph"]["nodes"]:
        r = c.get(f"/playbooks/templates/{t['_id']}?node={n['id']}")
        assert r.status_code == 200 and "style=" not in r.text


def test_role_access(client_for, db):
    assert client_for("csu_csm1").get("/automation").status_code == 403
    assert client_for("csu_csm1").get("/playbooks/templates/new").status_code == 403
    assert client_for("csu_csm5").get("/automation").status_code == 200
    assert client_for("csu_sup1").get("/playbooks").status_code == 403
    assert client_for("csu_sup1").get("/playbooks").status_code == 403
    r = client_for("csu_csm1").get(f"/accounts/{ACC}?tab=playbooks")
    assert r.status_code == 200 and "Launch a playbook" in r.text
    r = client_for("csu_ceo").get(f"/accounts/{ACC}?tab=playbooks")
    assert r.status_code == 200 and "Launch a playbook" not in r.text
    r = client_for("csu_sup1").get(f"/accounts/{ACC}?tab=playbooks")
    assert r.status_code in (200, 404) and "Launch a playbook" not in r.text


def test_build_publish_and_launch_over_http(client_for, db):
    ops = client_for("csu_ops1")
    r = _post(ops, "/playbooks/templates", {"name": "QBR prep", "category": "Engagement"}, "/playbooks/templates/new")
    assert r.status_code == 303
    page = r.headers["location"]
    tid = page.rsplit("/", 1)[1]
    ver = lambda: db.playbook_templates.find_one({"_id": tid})["version"]  # noqa: E731
    r = _post(ops, f"/playbooks/templates/{tid}/nodes", {"kind": "task", "after": "start|", "version": ver()}, page)
    nid = re.search(r"node=([a-z_0-9]+)", r.headers["location"]).group(1)
    r = _post(ops, f"/playbooks/templates/{tid}/nodes/{nid}", {
        "label": "Prepare the deck", "title": "Prepare the QBR deck", "owner": "account_csm", "due_in_days": "5",
        "priority": "normal", "wait": "1", "version": ver()}, page)
    assert r.status_code == 303
    r = _post(ops, f"/playbooks/templates/{tid}/nodes/{nid}", {"label": "x", "title": "", "owner": "account_csm",
                                                               "due_in_days": "5", "priority": "normal",
                                                               "version": ver()}, page)
    assert r.status_code == 303 and 'class="flash error"' in ops.get(page).text  # refused with a message
    node_page = ops.get(f"{page}?node={nid}").text  # the path shows, and preselects, where it goes now
    done = next(n for n in db.playbook_templates.find_one({"_id": tid})["draft"]["graph"]["nodes"] if n["type"] == "completion")
    assert f"next → {done['label']}" in node_page and f'<option value="{done["id"]}" selected>' in node_page
    assert db.playbook_templates.find_one({"_id": tid})["draft"]["graph"]["nodes"][-1]["label"] == "Prepare the deck"
    stale = _post(ops, f"/playbooks/templates/{tid}/details", {"name": "QBR prep", "category": "Engagement",
                                                               "version": "1"}, page)
    assert stale.status_code == 303
    assert "Someone else changed" in ops.get(page).text
    r = _post(ops, f"/playbooks/templates/{tid}/publish", {"version": ver()}, page)
    assert r.status_code == 303
    assert db.playbook_templates.find_one({"_id": tid})["current_version"] == 1
    sam = client_for("csu_csm1")
    r = _post(sam, f"/accounts/{ACC}/playbooks", {"template_id": tid}, f"/accounts/{ACC}?tab=playbooks")
    assert r.status_code == 303 and "/playbooks/executions/" in r.headers["location"]
    ex_page = sam.get(r.headers["location"])
    assert "Prepare the QBR deck" in ex_page.text and "style=" not in ex_page.text
    task = db.tasks.find_one({"title": "Prepare the QBR deck"})
    r = _post(sam, f"/tasks/{task['_id']}/complete", {"next": "/playbooks"}, "/playbooks")
    assert r.status_code == 303 and r.headers["location"] == "/playbooks"
    ex = db.playbook_executions.find_one({"template_id": tid})
    assert ex["status"] == "completed"


def test_csrf_is_required(client_for, db):
    sam = client_for("csu_csm1")
    r = sam.post(f"/accounts/{ACC}/playbooks", data={"template_id": _tid(db, "at_risk")}, follow_redirects=False)
    assert r.status_code == 303 and db.playbook_executions.count_documents({}) == 0


def test_next_links_cannot_leave_the_site(client_for, db):
    sam = client_for("csu_csm1")
    _post(sam, f"/accounts/{ACC}/playbooks", {"template_id": _tid(db, "at_risk")}, f"/accounts/{ACC}?tab=playbooks")
    task = db.tasks.find_one({"status": "open"})
    r = _post(sam, f"/tasks/{task['_id']}/note", {"text": "ok", "next": "//evil.example.com"}, "/playbooks")
    assert r.headers["location"] == "/playbooks"


def test_automation_over_http(client_for, db):
    ops = client_for("csu_ops1")
    r = _post(ops, "/automation", {"name": "Escalations", "trigger": "support.escalated", "c_match": "all",
                                   "a_type_1": "send_notification",
                                   "a_1_send_notification_recipients": "team_manager",
                                   "a_1_send_notification_message": "Support escalation"}, "/automation/new")
    assert r.status_code == 303
    page = r.headers["location"]
    assert ops.get(page + f"?test_account={ACC}").status_code == 200
    assert _post(ops, page + "/activate", {}, page).status_code == 303
    text = ops.get(page).text
    assert "Deactivate" in text and "style=" not in text
    mgr = client_for("csu_csm5")  # CS managers change automations since CSP-D-170
    assert _post(mgr, page + "/deactivate", {}, "/automation").status_code == 303
    r = _post(ops, "/automation/settings", {"renewal_thresholds": "90, 30", "overdue_escalation_days": "3"},
              "/automation?view=settings")
    assert r.status_code == 303


def test_success_plan_tab_and_migration_page(client_for, db):
    ops = client_for("csu_ops1")
    r = _post(ops, "/automation/migration/success-plans", {}, "/automation?view=migration")
    assert r.status_code == 303 and db.success_plans.count_documents({}) == 13
    r = _post(ops, "/automation/migration/risk-plays", {}, "/automation?view=migration")
    assert r.status_code == 303 and db.playbook_executions.count_documents({"source": "migration"}) == 5
    sam = client_for("csu_csm1")
    text = sam.get("/accounts/acc_00072?tab=success-plans").text
    assert "read-only here" in text and "Save objective" not in text and "style=" not in text
    ex = db.playbook_executions.find_one({"account_id": ACC, "source": "migration"})
    text = sam.get(f"/playbooks/executions/{ex['_id']}").text
    assert "read-only here until the risk play cutover" in text and "Cancel playbook" not in text
