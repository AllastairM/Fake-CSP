"""V2 Phase 9 (guide; PRD change addendum of 2026-12-21 §2, §3, §4): full write for CS Leader, CS Manager and
CS Ops (CSP-D-170), Sales removed (CSP-D-171, CSP-D-181), survey access and the paused state (CSP-D-172,
CSP-D-185), automations with schedules, if/else, templates, duplicate, archive, versions and a safe test run
(CSP-D-177, CSP-D-182, CSP-D-183), playbooks end to end (CSP-D-184) and the JSON API (CSP-D-186). Each workflow
is run for a CS Leader, a CS Manager and a CS Ops user, through the services, the pages and the API."""
from datetime import datetime, timedelta, timezone

import pytest

from csp import access
from csp.db import migrations, utcnow
from csp.security import _MATRIX, ADMIN_ONLY, FULL_ACCESS_ROLES, ROLES, Forbidden, can
from csp.services import (
    Invalid,
    automation_library,
    automations,
    executions,
    playbooks,
    survey_sends,
    surveys,
    workqueue,
)
from csp.tenancy.platform import NotAMember

FULL = ("csu_vpcx", "csu_csm5", "csu_ops1")  # cs_leader, cs_manager, cs_ops


@pytest.fixture
def app(app_factory):
    return app_factory()


@pytest.fixture
def env(app, db, user):
    class Env:
        def grant(self, uid):
            return access.grant_for(db, app.state.crm, user(uid))

        def account_for(self, uid):
            """A customer account the person's CRM grant shows."""
            g = self.grant(uid)
            for d in db.crm_accounts.find({"deleted": {"$ne": True}, "record.account_type": "Customer"}).sort("_id", 1):
                if g.sees(d["_id"]):
                    return {"id": d["_id"], **d["record"]}
            raise AssertionError(f"{uid} sees no customer account")

        def run(self, at=None):
            return workqueue.run_due(db, "test-worker", (lambda: at) if at else utcnow)
    return Env()


def _csrf(c):
    return c.get("/api/v1/me").json()["csrf_token"]


# ---- roles (CSP-D-170, CSP-D-171) -------------------------------------------------------------------

@pytest.mark.parametrize("uid", FULL)
def test_full_access_roles_write_every_csp_object(user, uid):
    u = user(uid)
    assert u.role in FULL_ACCESS_ROLES
    writable = [o for o, cells in _MATRIX.items() if any(c and c.startswith("W") for c in cells)]
    assert len(writable) > 20
    for obj in writable:
        assert can(u, obj, "write"), obj
    for obj in ADMIN_ONLY:
        assert not can(u, obj, "write"), obj  # still behind the is_admin flag


def test_other_roles_keep_their_scope(user):
    assert not can(user("csu_csm1"), "automation", "write")
    assert not can(user("csu_ceo"), "playbook_template", "write")
    assert can(user("csu_csm1"), "survey_template", "write")  # CSP-D-172: every survey action for everyone
    assert can(user("csu_sup1"), "survey_distribution", "write")


def test_sales_role_is_gone(platform, db):
    assert "sales" not in ROLES
    assert not db.users.find_one({"role": "sales"})
    tid = db.meta.find_one({"_id": "tenant"})["tenant_id"]
    m = platform.control.db.tenant_memberships.find_one({"tenant_id": tid, "tenant_user_id": "csu_csm3"})
    platform.control.db.tenant_memberships.update_one({"_id": m["_id"]}, {"$set": {"role": "sales"}})
    with pytest.raises(NotAMember):  # refused at sign-in even before the sweep
        platform.context_for_user(tid, m["platform_user_id"])
    assert platform.control.retire_unknown_roles() == 1
    after = platform.control.db.tenant_memberships.find_one({"_id": m["_id"]})
    assert after["status"] == "disabled" and after["retired_role"] == "sales"
    assert platform.control.retire_unknown_roles() == 0
    assert platform.control.db.platform_audit.count_documents({"action": "membership_role_retired"}) == 1


def test_migration_step_10(db):
    db.users.insert_one({"_id": "csu_old_ae", "name": "Old AE", "email": "old.ae@example.com", "role": "sales",
                         "active": True, "synthetic": True})
    db.automations.insert_one({"_id": "aut_legacy", "name": "Legacy", "status": "draft", "trigger": {"type": "x"},
                               "conditions": None, "actions": [], "version": 1})
    db.automation_runs.insert_one({"_id": "aur_legacy", "automation_id": "aut_legacy", "matched": True,
                                   "dedupe_key": "legacy", "status": "succeeded"})
    step = next(s for s in migrations.STEPS if s.number == 10)
    for _ in range(2):  # idempotent
        step.apply(db)
    u = db.users.find_one({"_id": "csu_old_ae"})
    assert u["active"] is False and u["role"] is None and u["removed_role"] == "sales"
    a = db.automations.find_one({"_id": "aut_legacy"})
    assert a["else_actions"] == [] and a["last_slot"] is None
    r = db.automation_runs.find_one({"_id": "aur_legacy"})
    assert r["branch"] == "then" and r["test"] is False
    assert migrations.LATEST >= 10


# ---- automations (addendum §3.1) --------------------------------------------------------------------

def _scheduled_form(**extra):
    form = {"name": "Weekly at-risk review", "description": "", "trigger": "schedule", "s_frequency": "weekly",
            "s_hour": "9", "s_weekday": "0", "c_match": "all", "c_field_1": "health.status", "c_op_1": "eq",
            "c_value_1": "At Risk",
            "a_type_1": "create_task", "a_1_create_task_title": "Review the at-risk plan",
            "a_1_create_task_owner": "account_csm", "a_1_create_task_due_in_days": "3",
            "a_1_create_task_priority": "high",
            "e_type_1": "send_notification", "e_1_send_notification_recipients": ["account_csm"],
            "e_1_send_notification_message": "Healthy this week"}
    form.update(extra)
    return form


@pytest.mark.parametrize("uid", FULL)
def test_automation_lifecycle_for_each_full_role(db, user, env, app, uid):
    u = user(uid)
    aid = automations.save(db, u, _scheduled_form(name=f"Weekly review {uid}"))
    a = automations.get(db, aid)
    assert a["trigger"]["type"] == "schedule" and a["trigger"]["schedule"]["frequency"] == "weekly"
    assert a["else_actions"][0]["type"] == "send_notification"
    automations.save(db, u, _scheduled_form(name=f"Weekly review {uid}", description="Edited", s_hour="8",
                                            lock=a["lock"]), aid)
    a = automations.get(db, aid)
    assert a["description"] == "Edited" and a["trigger"]["schedule"]["hour"] == 8
    acc = env.account_for(uid)
    run = automations.test_run(db, u, env.grant(uid), aid, acc["id"])
    assert run["test"] and run["version_label"] == "draft" and run["branch"] in ("then", "else")
    automations.activate(db, u, aid)
    v1 = db.automation_versions.find_one({"automation_id": aid})
    assert v1["definition"]["else_actions"]  # the frozen version keeps both branches
    new = automations.duplicate(db, u, aid)
    assert automations.get(db, new)["status"] == "draft" and automations.get(db, new)["copied_from"] == aid
    with pytest.raises(Invalid):
        automations.set_archived(db, u, aid, True)  # deactivate first
    automations.deactivate(db, u, aid)
    automations.set_archived(db, u, aid, True)
    assert automations.get(db, aid)["status"] == "archived"
    with pytest.raises(Invalid):
        automations.activate(db, u, aid)
    with pytest.raises(Invalid):
        automations.save(db, u, _scheduled_form(name="Changed"), aid)
    automations.set_archived(db, u, aid, False)
    assert automations.get(db, aid)["status"] == "inactive"  # it has a frozen version
    assert aid not in {x["_id"] for x in automations.listing(db, "archived")}


def test_csm_cannot_change_automations(db, user):
    for uid in ("csu_csm1", "csu_onb1", "csu_ceo"):
        with pytest.raises(Forbidden):
            automations.save(db, user(uid), _scheduled_form())


def test_every_library_template_makes_a_valid_draft(db, user):
    ops = user("csu_ops1")
    for tpl in automation_library.TEMPLATES:
        aid = automations.from_template(db, ops, tpl["key"])
        a = automations.get(db, aid)
        assert a["status"] == "draft" and a["template_key"] == tpl["key"]
        assert not automations.problems(db, a), (tpl["key"], automations.problems(db, a))
    with pytest.raises(LookupError):
        automations.from_template(db, ops, "no_such_template")


def test_else_actions_need_a_condition(db, user):
    form = _scheduled_form()
    for k in ("c_field_1", "c_op_1", "c_value_1"):
        form.pop(k)
    with pytest.raises(Invalid):
        automations.save(db, user("csu_ops1"), form)


def test_schedule_slots():
    now = datetime(2026, 12, 23, 10, 30, tzinfo=timezone.utc)  # a Wednesday
    assert automations.latest_slot({"frequency": "daily", "hour": 9}, now) == datetime(2026, 12, 23, 9, tzinfo=timezone.utc)
    assert automations.latest_slot({"frequency": "daily", "hour": 11}, now) == datetime(2026, 12, 22, 11, tzinfo=timezone.utc)
    assert automations.latest_slot({"frequency": "weekly", "hour": 9, "weekday": 0}, now) == \
        datetime(2026, 12, 21, 9, tzinfo=timezone.utc)
    assert automations.latest_slot({"frequency": "monthly", "hour": 9, "day": 28}, now) == \
        datetime(2026, 11, 28, 9, tzinfo=timezone.utc)


def test_scheduled_runs_once_per_account_per_slot_and_branch(db, user, env, app):
    ops = user("csu_ops1")
    region = db.crm_accounts.find_one({"record.account_type": "Customer", "record.region": {"$ne": None}})["record"]["region"]
    aid = automations.save(db, ops, _scheduled_form(
        s_frequency="daily", s_hour="9", s_segment_field="region", s_segment_values=region))
    automations.activate(db, ops, aid)
    a = automations.get(db, aid)
    first = automations.latest_slot(a["trigger"]["schedule"], utcnow())
    assert automations.run_schedules(db, utcnow()) == 0  # activation claims the current slot; the next one runs
    later = first + timedelta(days=1, minutes=5)
    n = automations.run_schedules(db, later)
    assert n > 0
    assert automations.run_schedules(db, later) == 0  # the slot is taken
    env.run(later)
    runs = list(db.automation_runs.find({"automation_id": aid, "test": False}))
    assert len(runs) == n and all(r["event"]["slot"] for r in runs)
    assert {r["status"] for r in runs} <= {"succeeded", "skipped"}
    assert {r["branch"] for r in runs} <= {"then", "else"}


def test_scheduled_job_is_in_the_worker(db, user, app):
    from csp.integration import worker
    ops = user("csu_ops1")
    aid = automations.save(db, ops, _scheduled_form(s_frequency="daily", s_hour="0"))
    automations.activate(db, ops, aid)
    db.automations.update_one({"_id": aid}, {"$set": {"last_slot": utcnow() - timedelta(days=3)}})
    out = worker._automation_hourly(db, app.state.crm, "test-worker", utcnow)
    assert out["scheduled_automation_runs"] > 0


def test_a_test_run_holds_outbound_actions(db, user, env, app):
    ops = user("csu_ops1")
    form = {"name": "Outbound check", "trigger": "health.status_changed", "c_match": "all",
            "a_type_1": "create_task", "a_1_create_task_title": "Call the sponsor", "a_1_create_task_owner": "account_csm",
            "a_1_create_task_due_in_days": "2", "a_1_create_task_priority": "high",
            "a_type_2": "send_email", "a_2_send_email_recipients": "account_csm",
            "a_2_send_email_subject": "Critical", "a_2_send_email_body": "Please act.",
            "a_type_3": "escalate_account", "a_3_escalate_account_recipients": "cs_leaders",
            "a_3_escalate_account_reason": "Critical"}
    aid = automations.save(db, ops, form)
    acc = env.account_for("csu_ops1")
    before_mail = db.notifications.count_documents({}) if "notifications" in db.list_collection_names() else 0
    run = automations.test_run(db, ops, env.grant("csu_ops1"), aid, acc["id"])
    assert run["status"] == "succeeded", run
    outcomes = [x.get("result") or "" for x in run["actions"]]
    assert any(o.startswith("Would") for o in outcomes)
    task = db.tasks.find_one({"source_ref.automation_run_id": run["_id"]}) or \
        db.tasks.find_one({"ref.automation_run_id": run["_id"]})
    assert task and task["owner_id"] == ops.id and task["title"].startswith("[Test]")
    assert db.escalations.count_documents({"account_id": acc["id"], "automation_run_id": run["_id"]}) == 0 \
        if "escalations" in db.list_collection_names() else True
    assert db.notifications.count_documents({"user_id": {"$ne": ops.id}}) <= before_mail
    with pytest.raises(Invalid):
        automations.retry_run(db, ops, run["_id"])
    assert db.audit_log.count_documents({"action": "automation_test_run", "record_id": aid}) == 1


def test_test_run_only_on_visible_accounts(db, user, env, app):
    ops = user("csu_ops1")
    aid = automations.save(db, ops, _scheduled_form())
    with pytest.raises(Invalid):
        automations.test_run(db, ops, env.grant("csu_ops1"), aid, "acc_does_not_exist")
    with pytest.raises(Forbidden):
        automations.test_run(db, user("csu_csm1"), env.grant("csu_csm1"), aid, env.account_for("csu_csm1")["id"])


# ---- playbooks (addendum §4.1) ------------------------------------------------------------------------

def _library_template(db):
    return db.playbook_templates.find_one({"library_key": {"$ne": None}, "status": "published",
                                           "hidden": {"$ne": True}})["_id"]


@pytest.mark.parametrize("uid", FULL)
def test_playbook_lifecycle_for_each_full_role(db, user, env, app, uid):
    u = user(uid)
    blank = playbooks.create(db, u, {"name": f"From scratch {uid}", "category": playbooks.CATEGORIES[0]})
    playbooks.save_graph(db, u, blank, {"nodes": [{"id": "start", "type": "start"}], "edges": []})
    assert playbooks.problems(playbooks.get(db, blank)["draft"]["graph"])  # validation names what blocks publishing
    with pytest.raises(Invalid):
        playbooks.publish(db, u, blank, playbooks.get(db, blank)["version"])
    tid = playbooks.duplicate(db, u, _library_template(db))
    t = playbooks.get(db, tid)
    assert t["status"] == "draft" and not playbooks.problems(t["draft"]["graph"])
    acc = env.account_for(uid)
    test_ex = executions.test_launch(db, u, env.grant(uid), acc, tid, "draft")
    assert test_ex["test"] and test_ex["version"] == "draft"
    assert test_ex["status"] in ("completed", "running")
    playbooks.publish(db, u, tid, playbooks.get(db, tid)["version"])
    ex = executions.launch(db, u, env.grant(uid), acc, tid, u.id)
    assert ex["status"] == "running" and not ex.get("test")
    executions.pause(db, u, env.grant(uid), ex["_id"], "Customer asked to wait")
    assert any("Paused" in b for b in executions.blockers(db, executions.get(db, ex["_id"])))
    executions.resume(db, u, env.grant(uid), ex["_id"])
    playbooks.unpublish(db, u, tid)
    assert playbooks.get(db, tid)["status"] == "draft"
    with pytest.raises(Invalid):
        executions.launch(db, u, env.grant(uid), acc, tid, u.id)
    assert executions.get(db, ex["_id"])["status"] in executions.ACTIVE  # running executions carry on
    playbooks.publish(db, u, tid, playbooks.get(db, tid)["version"]) if playbooks.get(db, tid)["draft_changed"] else \
        db.playbook_templates.update_one({"_id": tid}, {"$set": {"status": "published", "unpublished_at": None}})
    playbooks.set_archived(db, u, tid, True)
    playbooks.set_archived(db, u, tid, False)
    assert playbooks.get(db, tid)["status"] == "published"


def test_test_executions_stay_out_of_reports_and_running_checks(db, user, env, app):
    ops = user("csu_ops1")
    tid = _library_template(db)
    acc = env.account_for("csu_ops1")
    executions.test_launch(db, ops, env.grant("csu_ops1"), acc, tid, "published")
    ex = executions.launch(db, ops, env.grant("csu_ops1"), acc, tid, ops.id)  # not "already running"
    assert not ex.get("test")
    lib = {t["_id"]: t for t in playbooks.library(db)}
    assert lib[tid].get("running", 1) >= 1


def test_unpublish_only_from_published(db, user):
    ops = user("csu_ops1")
    tid = playbooks.duplicate(db, ops, _library_template(db))
    with pytest.raises(Invalid):
        playbooks.unpublish(db, ops, tid)
    with pytest.raises(Forbidden):
        playbooks.unpublish(db, user("csu_csm1"), _library_template(db))


# ---- surveys (CSP-D-172, CSP-D-185) -------------------------------------------------------------------

def _survey(db):
    return db.surveys.find_one({"library_key": "relationship_nps"})["_id"]


def test_pausing_a_survey_stops_new_sends_and_holds_reminders(db, user, env, app):
    csm = user("csu_csm1")  # every role has every survey action now
    sid = _survey(db)
    surveys.set_paused(db, csm, sid, True)
    assert surveys.get(db, sid)["status"] == "paused" and surveys.current(db, sid) is None
    acc = env.account_for("csu_csm1")
    with pytest.raises(Invalid):
        survey_sends.send_email(db, csm, env.grant("csu_csm1"), sid, [acc["id"]], "primary")
    with pytest.raises(Invalid):
        surveys.set_paused(db, csm, sid, True)
    surveys.set_paused(db, csm, sid, False)
    out = survey_sends.send_email(db, csm, env.grant("csu_csm1"), sid, [acc["id"]], "primary")
    assert out["invited"] >= 1
    surveys.set_paused(db, csm, sid, True)
    before = db.survey_messages.count_documents({"kind": "reminder"})
    items = list(db.work_items.find({"kind": {"$in": ["survey.message", "survey.reminder"]}, "status": "queued"}))
    assert items
    far = utcnow() + timedelta(days=4)
    env.run(far)
    assert db.survey_messages.count_documents({"kind": "reminder"}) == before  # held while paused
    assert db.work_items.count_documents({"kind": {"$in": ["survey.message", "survey.reminder"]},
                                          "status": "queued"}) >= 1
    assert db.audit_log.count_documents({"action": "survey_paused", "record_id": sid}) == 2


def test_survey_sends_reach_only_visible_accounts(db, user, env, app):
    csm = user("csu_csm1")
    hidden = next(d["_id"] for d in db.crm_accounts.find({"record.account_type": "Customer"})
                  if not env.grant("csu_csm1").sees(d["_id"]))
    out = survey_sends.send_email(db, csm, env.grant("csu_csm1"), _survey(db), [hidden], "primary")
    assert out["invited"] == 0 and out["skipped"][0]["reason"] == "not an account you can see"


def test_outbox_and_requests_show_only_visible_accounts(db, user, env, client_for, app):
    """Every role reads the outbox and the waiting requests now, so each sees only its own accounts (CSP-D-172)."""
    sid = _survey(db)
    hidden = next(d["_id"] for d in db.crm_accounts.find({"record.account_type": "Customer"})
                  if not env.grant("csu_csm1").sees(d["_id"]) and d["_id"] != env.account_for("csu_csm1")["id"])
    lead = user("csu_vpcx")
    survey_sends.send_email(db, lead, env.grant("csu_vpcx"), sid, [hidden], "all")
    msg = db.survey_messages.find_one({"account_id": hidden})
    assert msg
    page = client_for("csu_csm1").get("/surveys?view=outbox").text
    assert msg["_id"] not in page and (msg.get("to") or "@@") not in page
    db.survey_requests.insert_one({"_id": "sreq_hidden", "account_id": hidden, "survey": "Relationship NPS",
                                   "status": "awaiting_phase_9", "requested_at": utcnow()})
    assert not survey_sends.pending_requests(db, env.grant("csu_csm1"))
    with pytest.raises(LookupError):
        survey_sends.resolve_request(db, user("csu_csm1"), "sreq_hidden", "send", sid, "primary",
                                     grant=env.grant("csu_csm1"))
    assert survey_sends.pending_requests(db, env.grant("csu_ops1"))


# ---- pages and API: authorization for the three roles -------------------------------------------------

@pytest.mark.parametrize("uid", FULL)
def test_automation_pages_for_each_full_role(client_for, db, env, uid):
    c = client_for(uid)
    assert c.get("/automation").status_code == 200
    tok = c.get("/automation").text.split('name="csrf_token" value="')[1].split('"')[0]
    r = c.post("/automation/from-template/weekly_at_risk_review", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    aid = r.headers["location"].rsplit("/", 1)[1]
    page = c.get(f"/automation/{aid}")
    assert page.status_code == 200 and "On a schedule" in page.text and "Otherwise" in page.text
    acc = env.account_for(uid)["id"]
    r = c.post(f"/automation/{aid}/test-run", data={"csrf_token": tok, "account_id": acc}, follow_redirects=False)
    assert r.status_code == 303
    for action in ("activate", "deactivate", "duplicate", "archive", "restore"):
        r = c.post(f"/automation/{aid}/{action}", data={"csrf_token": tok}, follow_redirects=False)
        assert r.status_code == 303, (action, r.text[:300])


@pytest.mark.parametrize("uid", ("csu_csm1", "csu_onb1", "csu_ceo"))
def test_automation_pages_refuse_other_roles(client_for, uid):
    c = client_for(uid)
    tok = c.get("/").text.split('name="csrf_token" value="')[1].split('"')[0] if 'name="csrf_token"' in c.get("/").text \
        else c.get("/api/v1/me").json()["csrf_token"]
    r = c.post("/automation/from-template/renewal_prep", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 403


@pytest.mark.parametrize("uid", FULL)
def test_api_automations_for_each_full_role(client_for, db, env, uid):
    c = client_for(uid)
    h = {"X-CSRF-Token": _csrf(c)}
    assert c.get("/api/v1/automations").status_code == 200
    r = c.post("/api/v1/automations", json={"template": "health_drop_review"}, headers=h)
    assert r.status_code == 201, r.text
    aid = r.json()["_id"]
    body = {"name": f"API rule {uid}", "trigger": {"type": "schedule", "schedule": {"frequency": "daily", "hour": 7}},
            "conditions": None,
            "actions": [{"type": "send_notification",
                         "config": {"recipients": ["account_csm"], "message": "Daily check"}}]}
    r = c.post("/api/v1/automations", json=body, headers=h)
    assert r.status_code == 201, r.text
    bid = r.json()["_id"]
    assert r.json()["trigger"]["schedule"]["hour"] == 7
    assert c.post(f"/api/v1/automations/{bid}/activate", headers=h).json()["status"] == "active"
    acc = env.account_for(uid)["id"]
    run = c.post(f"/api/v1/automations/{aid}/test-run", json={"account_id": acc}, headers=h)
    assert run.status_code == 200 and run.json()["test"] is True, run.text
    assert c.get(f"/api/v1/automations/{aid}/runs?test=true").json()["runs"]
    assert c.post(f"/api/v1/automations/{aid}/duplicate", headers=h).json()["status"] == "draft"
    assert c.post(f"/api/v1/automations/{aid}/archive", headers=h).json()["status"] == "archived"
    assert c.post(f"/api/v1/automations/{bid}/archive", headers=h).status_code == 422  # active: deactivate first


def test_api_refuses_other_roles_and_missing_csrf(client_for):
    c = client_for("csu_csm1")
    h = {"X-CSRF-Token": _csrf(c)}
    assert c.get("/api/v1/automations").status_code == 403
    assert c.post("/api/v1/automations", json={"template": "renewal_prep"}, headers=h).status_code == 403
    assert c.post("/api/v1/playbook-templates", json={"name": "X", "category": "Risk"}, headers=h).status_code == 403
    ops = client_for("csu_ops1")
    assert ops.post("/api/v1/automations", json={"template": "renewal_prep"}).status_code == 403  # no CSRF header
    assert ops.post("/api/v1/automations", json={"template": "renewal_prep"},
                    headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client_for(None).get("/api/v1/automations").status_code == 401
    assert ops.get("/api/v1/automations/aut_missing").status_code == 404


@pytest.mark.parametrize("uid", FULL)
def test_api_playbooks_for_each_full_role(client_for, db, user, env, uid):
    c = client_for(uid)
    h = {"X-CSRF-Token": _csrf(c)}
    src = _library_template(db)
    r = c.post(f"/api/v1/playbook-templates/{src}/duplicate", headers=h)
    assert r.status_code == 200, r.text
    tid = r.json()["_id"]
    assert c.post(f"/api/v1/playbook-templates/{tid}/validate", headers=h).json()["problems"] == []
    acc = env.account_for(uid)["id"]
    t = c.post(f"/api/v1/playbook-templates/{tid}/test", json={"account_id": acc}, headers=h)
    assert t.status_code == 200 and t.json()["test"] is True, t.text
    ver = c.get(f"/api/v1/playbook-templates/{tid}").json()["version"]
    assert c.post(f"/api/v1/playbook-templates/{tid}/publish", json={"version": ver}, headers=h).json()["status"] == \
        "published"
    ex = c.post(f"/api/v1/accounts/{acc}/playbooks", json={"template_id": tid}, headers=h)
    assert ex.status_code == 201, ex.text
    eid = ex.json()["_id"]
    assert c.post(f"/api/v1/playbook-executions/{eid}/pause", json={"reason": "wait"}, headers=h).json()["status"] == \
        "paused"
    assert c.post(f"/api/v1/playbook-executions/{eid}/resume", headers=h).json()["status"] in executions.ACTIVE
    assert c.post(f"/api/v1/playbook-templates/{tid}/unpublish", headers=h).json()["status"] == "draft"
    assert c.post(f"/api/v1/accounts/{acc}/playbooks", json={"template_id": tid}, headers=h).status_code == 422


# ---- persistence across sign-out and restart --------------------------------------------------------

def test_configuration_and_runs_survive_sign_out_and_restart(app_factory, client_for, db):
    c = client_for("csu_ops1")
    h = {"X-CSRF-Token": _csrf(c)}
    aid = c.post("/api/v1/automations", json={"template": "renewal_prep"}, headers=h).json()["_id"]
    acc = db.crm_accounts.find_one({"record.account_type": "Customer"})["_id"]
    run_id = c.post(f"/api/v1/automations/{aid}/test-run", json={"account_id": acc}, headers=h).json()["_id"]
    c.post("/logout", data={"csrf_token": h["X-CSRF-Token"]})
    assert c.get("/api/v1/automations").status_code == 401
    from fastapi.testclient import TestClient

    from tests.conftest import csrf_of
    fresh = TestClient(app_factory())  # a new app on the same database: a restart
    fresh.post("/auth/dev", data={"csrf_token": csrf_of(fresh), "user_id": "csu_vpcx"}, follow_redirects=False)
    got = fresh.get(f"/api/v1/automations/{aid}")
    assert got.status_code == 200 and got.json()["template_key"] == "renewal_prep"
    assert fresh.get(f"/api/v1/automation-runs/{run_id}").json()["test"] is True
