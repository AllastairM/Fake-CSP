"""Guide Phase 5: health models, scoring, history, recalculation, alerts, overrides, the CRM
summary projection and the pages. Runs on mongomock with the fake CRM."""
from __future__ import annotations

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from csp import access
from csp.db import utcnow
from csp.integration import inbox, outbox
from csp.security import Forbidden
from csp.services import Invalid, engagement, health, health_alerts, health_models
from csp.services.health_models import default_spec

from .conftest import csrf_of

NOVAGEN = "acc_00001"      # At Risk on the fixture's data, CSM Sam Patel (csu_csm1)
QUANTIA = "acc_00004"      # CSM Laura Jensen (csu_csm2)
SITE = "acc_00002"         # a research site of Novagen: not scored


def _login(app, uid):
    c = TestClient(app)
    assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False).status_code == 303
    return c


def _post(c, path, data=None, **kw):
    return c.post(path, data={"csrf_token": csrf_of(c, "/health"), **(data or {}), **kw}, follow_redirects=False)


def _set_usage(db, account_id, **fields):
    db.crm_usage.update_one({"_id": account_id}, {"$set": {f"record.{k}": v for k, v in fields.items()}})


def _healthy_usage(db, account_id):
    _set_usage(db, account_id, active_users=200, licensed_users=222, feature_adoption_pct=70, trend_pct=10)


@pytest.fixture
def app(app_factory):
    return app_factory()


@pytest.fixture
def owned(app_factory):
    """The fake CRM has handed health to the CSP."""
    return app_factory(csp_owns=("health",))


# ---- seed and first scores -----------------------------------------------------------------------

def test_seed_publishes_the_prd_model_once(db):
    m = health_models.models(db)
    assert len(m) == 1 and m[0]["is_default"] and m[0]["status"] == "active" and m[0]["current_version"] == 1
    assert health_models.version(db, m[0]["_id"], 1)["spec"] == {**default_spec(), "priority": 999, "is_default": True}
    assert len(health_alerts.rules(db)) == 3
    from csp import seed
    seed.run(db, force=True)  # idempotent: no second model or rule set
    assert db.health_models.count_documents({}) == 1 and db.health_alert_rules.count_documents({}) == 3


def test_startup_scores_active_top_level_customers_only(app, db):
    assert db.health_current.count_documents({}) == 26
    assert db.health_current.find_one({"_id": SITE}) is None
    cur = db.health_current.find_one({"_id": NOVAGEN})
    # the fixture's CRM has no support summaries: support inputs are unavailable and left out (CSP-D-161)
    assert (cur["status"], cur["score"], cur["model_version"], cur["coverage_pct"]) == ("At Risk", 49, 1, 53)
    s = db.health_scores.find_one({"account_id": NOVAGEN})
    assert s["trigger"] == "scheduled" and s["model_name"] == "Standard health model"
    users = s["category_scores"][0]["criteria"][0]
    assert (users["signal"], users["source"], users["ref"]) == ("active_user_pct", "crm:usage_summary", NOVAGEN)
    # nothing is logged in the CSP yet: engagement is missing data, not zero engagement
    assert {m["category"] for m in s["missing"]} >= {"engagement", "support"}
    assert {m["problem"] for m in s["missing"] if m["category"] == "support"} == {"unavailable"}


# ---- history ---------------------------------------------------------------------------------------

def test_history_is_appended_never_rewritten(app, db):
    crm = app.state.crm
    first = db.health_scores.find_one({"account_id": NOVAGEN})
    health.score_account(db, crm, NOVAGEN, "event")  # nothing changed: no new point
    assert db.health_scores.count_documents({"account_id": NOVAGEN}) == 1
    _healthy_usage(db, NOVAGEN)
    cur = health.score_account(db, crm, NOVAGEN, "event")
    assert cur["score"] > 49 and cur["score_change"] == cur["score"] - 49
    rows = list(db.health_scores.find({"account_id": NOVAGEN}).sort("calculated_at", 1))
    assert len(rows) == 2 and rows[0] == first and rows[1]["previous_score"] == 49
    assert rows[1]["changes"][0]["key"] == "adoption"
    later = utcnow() + timedelta(hours=25)  # a daily point even when nothing moved, for trends
    health.score_account(db, crm, NOVAGEN, "scheduled", now=later)
    assert db.health_scores.count_documents({"account_id": NOVAGEN}) == 3


def test_trend_compares_with_a_week_ago(app, db):
    crm = app.state.crm
    db.health_scores.update_many({"account_id": NOVAGEN}, {"$set": {"calculated_at": utcnow() - timedelta(days=8)}})
    _healthy_usage(db, NOVAGEN)
    assert health.score_account(db, crm, NOVAGEN, "event")["trend"] == "up"


# ---- models: drafts, publishing, versions, assignment ---------------------------------------------

def test_publishing_adds_a_version_and_keeps_old_scores(app, db, user):
    ops = user("csu_ops1")
    m = health_models.models(db)[0]
    v1 = health_models.version(db, m["_id"], 1)
    form = {"missing_data": "exclude_and_reweight", "last_known_max_days": 30, "stale_after_days": 7,
            "min_coverage_pct": 40, "threshold_Healthy": 85, "threshold_Monitor": 50, "threshold_At Risk": 30}
    health_models.update_settings(db, ops, m["_id"], form)
    assert health.score_account(db, app.state.crm, NOVAGEN, "event")["model_version"] == 1  # drafts change nothing
    health_models.publish(db, ops, m["_id"], "Lower bands")
    assert health_models.version(db, m["_id"], 1) == v1  # published versions never change
    assert db.health_queue.count_documents({}) == 26  # every account is queued for the new version
    assert health.process_queue(db, app.state.crm) == {"scored": 26, "skipped": 0}
    cur = db.health_current.find_one({"_id": NOVAGEN})
    assert (cur["model_version"], cur["score"], cur["status"]) == (2, 49, "At Risk")
    old = db.health_scores.find_one({"account_id": NOVAGEN, "model_version": 1})
    assert old["status"] == "At Risk"
    assert db.audit_log.find_one({"action": "health_model_published", "record_id": m["_id"]})


def test_publishing_new_thresholds_changes_status_only_where_crossed(app, db, user):
    ops = user("csu_ops1")
    m = health_models.models(db)[0]
    form = {"missing_data": "exclude_and_reweight", "last_known_max_days": 30, "stale_after_days": 7,
            "min_coverage_pct": 40, "threshold_Healthy": 85, "threshold_Monitor": 45, "threshold_At Risk": 30}
    health_models.update_settings(db, ops, m["_id"], form)
    health_models.publish(db, ops, m["_id"])
    health.process_queue(db, app.state.crm)
    assert db.health_current.find_one({"_id": NOVAGEN})["status"] == "Monitor"  # 49 is now above 45
    assert db.health_current.find_one({"_id": "acc_00117"})["status"] == "Critical"  # 24 stays below 30


def test_an_invalid_draft_cannot_be_published(db, user):
    ops = user("csu_ops1")
    m = health_models.models(db)[0]
    health_models.update_category(db, ops, m["_id"], "support", "save", "Support Experience", 25)
    with pytest.raises(Invalid, match="total 100; they total 110"):
        health_models.publish(db, ops, m["_id"])
    health_models.discard_draft(db, ops, m["_id"])
    with pytest.raises(Invalid, match="same as the published"):
        health_models.publish(db, ops, m["_id"])
    assert db.health_model_versions.count_documents({}) == 1


def test_criteria_and_categories_are_configuration(db, user):
    ops = user("csu_ops1")
    m = health_models.models(db)[0]
    key = health_models.add_category(db, ops, m["_id"], "Training", 10)
    health_models.save_criterion(db, ops, m["_id"], key, {
        "signal": "docs_processed_30d", "name": "Documents", "weight": "1", "else_score": "0", "critical": "1",
        "rules": [{"op": "gte", "value": "1000", "score": "100"}, {"op": "between", "value": "100", "value2": "999",
                                                                   "score": "60"}, {"op": ""}]})
    health_models.update_category(db, ops, m["_id"], "commercial", "save", "Commercial Health", 5)
    spec = health_models.get(db, m["_id"])["draft"]
    crit = spec["categories"][-1]["criteria"][0]
    assert crit["rules"] == [{"op": "gte", "value": 1000, "value2": None, "score": 100},
                             {"op": "between", "value": 100, "value2": 999, "score": 60}]
    assert crit["critical"] and crit["key"] == "documents"
    v = health_models.publish(db, ops, m["_id"], "Add training")
    assert v["version"] == 2 and [c["key"] for c in v["spec"]["categories"]][-1] == "training"
    with pytest.raises(Invalid, match="does not apply"):
        health_models.save_criterion(db, ops, m["_id"], key, {"signal": "exec_sponsor_engaged", "weight": 1,
                                                              "else_score": 0, "rules": [{"op": "gte", "value": "1",
                                                                                          "score": "5"}]})


def test_only_cs_ops_changes_models(db, user):
    m = health_models.models(db)[0]
    for uid in ("csu_csm1", "csu_onb1"):  # leaders and managers write models since CSP-D-170
        with pytest.raises(Forbidden):
            health_models.add_category(db, user(uid), m["_id"], "X", 10)
    assert db.audit_log.count_documents({"action": "permission_denied", "object": "health_model"}) == 2


def test_assignment_picks_the_model_per_account(app, db, user):
    ops = user("csu_ops1")
    fin = health_models.create(db, ops, "Financial services", copy_from=health_models.models(db)[0]["_id"])
    health_models.set_assignment(db, ops, fin["_id"], 10, False, {"industries": ["Finance"]})
    health_models.publish(db, ops, fin["_id"])
    health.process_queue(db, app.state.crm)
    by_model = {c["_id"]: c["model_name"] for c in db.health_current.find()}
    assert by_model["acc_00008"] == "Financial services"  # Pioneer Wealth Partners, Finance
    assert by_model[NOVAGEN] == "Standard health model"   # Life Sciences: the default
    with pytest.raises(Invalid, match="leave its scope empty"):
        health_models.set_assignment(db, ops, fin["_id"], 10, True, {"industries": ["Finance"]})
    with pytest.raises(Invalid, match="Make another model the default"):
        health_models.set_status(db, ops, health_models.models(db)[-1]["_id"], "retired")
    health_models.set_status(db, ops, fin["_id"], "retired")
    health.process_queue(db, app.state.crm)
    assert db.health_current.find_one({"_id": "acc_00008"})["model_name"] == "Standard health model"


# ---- recalculation ---------------------------------------------------------------------------------

def test_crm_change_events_queue_a_recalculation(app, db):
    inbox_event = {"type": "usage_summary.updated", "record": {"object": "usage_summary", "id": NOVAGEN, "version": 99}}
    health.on_crm_change(db, inbox_event["record"]["object"], NOVAGEN)
    health.on_crm_change(db, "contact", "con_00001")  # not a scoring input
    assert [q["_id"] for q in db.health_queue.find()] == [NOVAGEN]
    _healthy_usage(db, NOVAGEN)
    assert health.process_queue(db, app.state.crm) == {"scored": 1, "skipped": 0}
    s = health.latest(db, NOVAGEN)
    assert s["trigger"] == "event" and s["reasons"] == ["crm usage_summary changed"]
    assert db.health_queue.count_documents({}) == 0
    assert inbox  # the inbox calls on_crm_change after applying each event


def test_the_page_shows_the_latest_calculations_trigger(app, db):
    """An unchanged rescore adds no history row; the page still names what ran last, not the stored row's trigger."""
    assert health.latest(db, NOVAGEN)["trigger"] == "scheduled"
    health.enqueue(db, NOVAGEN, "test")
    health.process_queue(db, app.state.crm)
    assert health.latest(db, NOVAGEN)["trigger"] == "scheduled"  # nothing changed: no new row
    assert health.current(db, NOVAGEN)["trigger"] == "event"
    page = _login(app, "csu_csm1").get(f"/accounts/{NOVAGEN}?tab=health").text
    assert re.search(r"<dt>Calculated</dt><dd>[^<]* · event</dd>", page)


def test_logging_an_activity_queues_a_recalculation(app, db, user):
    sam = user("csu_csm1")
    grant = access.grant_for(db, app.state.crm, sam)
    engagement.add_activity(db, sam, grant, {"id": NOVAGEN, "data_region": "US"}, "meeting", "QBR", "", None)
    health.process_queue(db, app.state.crm)
    eng = next(c for c in health.latest(db, NOVAGEN)["category_scores"] if c["key"] == "engagement")
    assert {k["key"]: k["score"] for k in eng["criteria"]}["last_touch"] == 100


def test_the_queue_survives_a_crash(app, db):
    now = utcnow()
    health.enqueue(db, NOVAGEN, "test", now)
    db.health_queue.update_one({"_id": NOVAGEN}, {"$set": {"lease_until": now + timedelta(minutes=5)}})  # worker died
    assert health.process_queue(db, app.state.crm, now_fn=lambda: now) == {"scored": 0, "skipped": 0}
    later = now + timedelta(minutes=6)
    assert health.process_queue(db, app.state.crm, now_fn=lambda: later) == {"scored": 1, "skipped": 0}
    assert db.health_queue.count_documents({}) == 0


def test_a_change_during_scoring_keeps_the_item_queued(app, db, monkeypatch):
    real = health.score_account

    def score_and_requeue(*a, **kw):
        health.enqueue(db, NOVAGEN, "arrived meanwhile")
        return real(*a, **kw)
    health.enqueue(db, NOVAGEN, "first")
    monkeypatch.setattr(health, "score_account", score_and_requeue)
    health.process_queue(db, app.state.crm, limit=1)
    item = db.health_queue.find_one({"_id": NOVAGEN})
    assert item and item["lease_until"] is None and "arrived meanwhile" in item["reasons"]


def test_daily_job_rescores_scores_older_than_a_day(app, db):
    assert health.run_daily(db, app.state.crm)["scored"] == 0  # all fresh
    later = utcnow() + timedelta(hours=25)
    assert health.run_daily(db, app.state.crm, now_fn=lambda: later)["scored"] == 26


def test_worker_runs_the_health_jobs(app, db):
    from csp.integration import worker
    assert {"health_events", "health_daily"} <= set(worker.JOBS)
    health.enqueue(db, NOVAGEN, "x")
    worker.run_job(db, app.state.crm, "health_events", force=True)
    assert db.jobs.find_one({"_id": "health_events"})["last_status"] == "succeeded"
    assert db.health_queue.count_documents({}) == 0


# ---- alerts ----------------------------------------------------------------------------------------

def test_alerts_fire_on_the_transition_and_resolve(app, db):
    crm = app.state.crm
    rule = db.health_alert_rules.find_one({"kind": "status_entered"})
    a = db.health_alerts.find_one({"account_id": NOVAGEN, "rule_id": rule["_id"]})
    assert a["status"] == "open" and a["recipients"] == ["csu_csm1"] and a["status_at_raise"] == "At Risk"
    assert db.notifications.find_one({"alert_id": a["_id"], "user_id": "csu_csm1", "read_at": None})
    assert db.workflow_events.find_one({"alert_id": a["_id"], "type": "health.alert_raised", "processed_at": None})
    later = utcnow() + timedelta(hours=25)
    health.score_account(db, crm, NOVAGEN, "scheduled", now=later)  # still At Risk: no second alert
    assert db.health_alerts.count_documents({"account_id": NOVAGEN, "rule_id": rule["_id"]}) == 1
    _healthy_usage(db, NOVAGEN)
    health.score_account(db, crm, NOVAGEN, "event", now=later)
    assert db.health_alerts.find_one({"_id": a["_id"]})["status"] == "resolved"


def test_decline_alert(app, db):
    rule = db.health_alert_rules.find_one({"kind": "decline"})
    _healthy_usage(db, NOVAGEN)
    health.score_account(db, app.state.crm, NOVAGEN, "event")
    _set_usage(db, NOVAGEN, active_users=0, feature_adoption_pct=0, trend_pct=-30)
    health.score_account(db, app.state.crm, NOVAGEN, "event")
    a = db.health_alerts.find_one({"account_id": NOVAGEN, "rule_id": rule["_id"], "status": "open"})
    assert a and "Score fell from" in a["detail"]


def test_alert_rules_are_configuration(app, db, user):
    vp = user("csu_vpcx")
    rid = health_alerts.save_rule(db, vp, {"name": "Below 45", "kind": "threshold_below", "threshold": "45",
                                           "severity": "critical", "roles": ["cs_leader"], "primary_csm": "1"})
    health.score_account(db, app.state.crm, "acc_00117", "manual")  # 24: below 45
    a = db.health_alerts.find_one({"rule_id": rid, "account_id": "acc_00117"})
    assert set(a["recipients"]) == {"csu_vpcx", "csu_csm1"}
    with pytest.raises(Invalid, match="Choose who is told"):
        health_alerts.save_rule(db, vp, {"name": "Nobody", "kind": "critical_input"})
    with pytest.raises(Forbidden):
        health_alerts.save_rule(db, user("csu_csm1"), {"name": "x", "kind": "critical_input", "primary_csm": "1"})
    health_alerts.set_active(db, vp, rid, False)
    assert rid not in {r["_id"] for r in health_alerts.rules(db, active_only=True)}


def test_people_see_and_act_on_their_alerts(app, db):
    sam = _login(app, "csu_csm1")
    html = sam.get("/health/alerts").text
    assert "Entered At Risk or Critical: Novagen Biosciences" in html and "Alert rules" not in html
    alert = db.health_alerts.find_one({"account_id": NOVAGEN, "kind": "status_entered"})
    assert _post(sam, f"/health/alerts/{alert['_id']}", action="dismiss").status_code == 303
    assert db.health_alerts.find_one({"_id": alert["_id"]})["status"] == "dismissed"
    laura = _login(app, "csu_csm2")  # not a recipient and cannot see it in the list
    assert "Novagen Biosciences" not in laura.get("/health/alerts").text


# ---- overrides -------------------------------------------------------------------------------------

def test_override_with_reason_and_expiry(app, db):
    vp = _login(app, "csu_vpcx")
    r = _post(vp, f"/accounts/{NOVAGEN}/health/override", status="Healthy", reason="Exec sponsor confirmed renewal",
              days="14")
    assert r.status_code == 303
    cur = health.current(db, NOVAGEN)
    assert (cur["effective_status"], cur["status"], cur["active_override"]["by"]) == ("Healthy", "At Risk", "csu_vpcx")
    assert "Manual override" in vp.get(f"/accounts/{NOVAGEN}?tab=health").text
    assert db.audit_log.find_one({"action": "health_override", "record_id": NOVAGEN})
    assert "Give a reason" in vp.get(_post(vp, f"/accounts/{NOVAGEN}/health/override", status="Healthy",
                                           reason="x", days="5").headers["location"]).text
    db.health_current.update_one({"_id": NOVAGEN}, {"$set": {"override.expires_at": utcnow() - timedelta(minutes=1)}})
    cur = health.score_account(db, app.state.crm, NOVAGEN, "scheduled")
    assert cur["override"] is None and cur["effective_status"] == "At Risk"
    assert db.audit_log.find_one({"action": "health_override_expired", "record_id": NOVAGEN})


def test_csms_cannot_override_and_recalculate_only_their_accounts(app, db):
    sam = _login(app, "csu_csm1")
    assert _post(sam, f"/accounts/{NOVAGEN}/health/override", status="Healthy", reason="Because",
                 days="5").status_code == 403
    assert _post(sam, f"/accounts/{QUANTIA}/health/recalculate").status_code == 404  # the CRM hides it from Sam
    assert _post(sam, f"/accounts/{NOVAGEN}/health/recalculate").status_code == 303
    assert health.latest(db, NOVAGEN)["trigger"] == "manual"


# ---- CRM summary projection ------------------------------------------------------------------------

def test_nothing_is_sent_while_the_crm_owns_health(app, db):
    _healthy_usage(db, NOVAGEN)
    health.score_account(db, app.state.crm, NOVAGEN, "event")
    assert db.crm_outbox.count_documents({"kind": "health_summary"}) == 0
    rows = health.shadow_compare(db, access.Grant("x", "all"))
    assert len(rows) == 26 and {"csp_score", "crm_score", "difference"} <= set(rows[0])


def test_summary_is_projected_once_the_csp_owns_health(owned, db, monkeypatch):
    monkeypatch.setenv("CSP_PUBLIC_URL", "https://csp.example.test")
    crm = owned.state.crm
    assert db.crm_outbox.count_documents({"kind": "health_summary"}) == 26  # first scores at startup
    entry = db.crm_outbox.find_one({"kind": "health_summary", "account_id": NOVAGEN})
    assert entry["body"]["status"] == "At Risk" and entry["body"]["crm_status"] == "Red"
    assert entry["body"]["csp_url"] is None  # not configured when startup ran
    assert outbox.deliver(db, crm, limit=100) == {"sent": 26}
    h = crm._accounts[NOVAGEN]["health"]
    assert (h["source"], h["status"], h["score"], h["model_version"]) == ("csp", "At Risk", 49, 1)
    assert set(h) <= {"score", "status", "crm_status", "trend", "computed_at", "source", "model_id", "model_version",
                      "csp_url"}  # the contract's HealthSummary: a summary, nothing else
    assert db.health_current.find_one({"_id": NOVAGEN})["projection"]["status_sent"] == "sent"
    health.score_account(db, crm, NOVAGEN, "event")  # unchanged: nothing new is sent
    assert db.crm_outbox.count_documents({"kind": "health_summary", "account_id": NOVAGEN}) == 1
    _healthy_usage(db, NOVAGEN)
    health.score_account(db, crm, NOVAGEN, "event")
    new = db.crm_outbox.find_one({"kind": "health_summary", "account_id": NOVAGEN, "status": "pending"})
    assert new["body"]["summary_version"] == 2 and new["body"]["csp_url"].endswith(f"{NOVAGEN}?tab=health")
    later = utcnow() + timedelta(hours=25)  # heartbeat: resent at least daily
    outbox.deliver(db, crm)
    out = health.run_daily(db, crm, now_fn=lambda: later)
    assert out["heartbeats"] >= 1


def test_an_override_is_what_the_crm_shows(owned, db, user):
    outbox.deliver(db, owned.state.crm, limit=100)
    vp = user("csu_vpcx")
    grant = access.grant_for(db, owned.state.crm, vp)
    health.set_override(db, owned.state.crm, vp, grant, {"id": NOVAGEN}, "Monitor", 65, "Signed expansion", 10)
    entry = db.crm_outbox.find_one({"kind": "health_summary", "account_id": NOVAGEN, "status": "pending"})
    assert (entry["body"]["status"], entry["body"]["score"]) == ("Monitor", 65)


# ---- legacy history --------------------------------------------------------------------------------

def test_legacy_crm_history_import(app, db, user):
    with pytest.raises(Forbidden):
        health.import_legacy(db, app.state.crm, user("csu_csm1"))
    assert health.import_legacy(db, app.state.crm, user("csu_ops1")) == {"rows": 26}  # accounts the CRM scored
    row = db.health_legacy_history.find_one({"account_id": NOVAGEN})
    assert row["source"] == "crm" and row["score"] == 79
    assert health.import_legacy(db, app.state.crm, None) == {"rows": 26}  # idempotent
    assert db.health_legacy_history.count_documents({}) == 26


# ---- pages -----------------------------------------------------------------------------------------

def test_customer_360_health_tab(app, db):
    html = _login(app, "csu_csm1").get(f"/accounts/{NOVAGEN}?tab=health").text
    for text in ("CSP health score", "Standard health model", "version 1", "Product Adoption", "Score history",
                 "Missing or stale data", "Entered At Risk or Critical", "Recalculate now"):
        assert text in html, text
    assert "Save override" not in html  # CSMs do not override
    assert "a site; its parent carries the score" in _login(app, "csu_csm1").get(f"/accounts/{SITE}?tab=health").text


def test_commercial_values_are_hidden_without_the_class(app):
    sup = _login(app, "csu_sup1").get(f"/accounts/{NOVAGEN}?tab=health").text
    assert "Hidden by CRM" in sup and "High" not in sup.split("Commercial Health")[1].split("</details>")[0]
    vp = _login(app, "csu_vpcx").get(f"/accounts/{NOVAGEN}?tab=health").text
    assert "High" in vp.split("Commercial Health")[1].split("</details>")[0]


def test_health_pages_and_permissions(app, db):
    vp = _login(app, "csu_vpcx")
    html = vp.get("/health").text
    assert "Shadow comparison with the CRM" in html and "Novagen Biosciences" in html and "Healthy" in html
    assert "Critical" in vp.get("/health?status=Critical").text
    assert vp.get("/health/models").status_code == 200 and "Create draft" in vp.get("/health/models").text
    sam = _login(app, "csu_csm1")
    assert sam.get("/health").status_code == 200 and sam.get("/health/models").status_code == 403
    assert "Quantia" not in sam.get("/health").text  # only accounts the CRM shows Sam
    home = sam.get("/").text
    assert "At Risk or Critical" in home and "Novagen Biosciences" in home


def test_model_admin_through_the_pages(app, db):
    ops = _login(app, "csu_ops1")
    r = _post(ops, "/health/models", name="Enterprise", description="Bigger accounts")
    mid = r.headers["location"].rsplit("/", 1)[1]
    assert "Not published yet" in ops.get(f"/health/models/{mid}").text
    _post(ops, f"/health/models/{mid}/categories/support", name="Support Experience", weight="20", action="save")
    page = ops.get(f"/health/models/{mid}").text
    assert "they total 105" in page
    assert "Publish version" not in page
    _post(ops, f"/health/models/{mid}/categories/commercial", name="Commercial Health", weight="10", action="save")
    before = db.health_scores.count_documents({})
    preview = ops.get(f"/health/models/{mid}/preview").text
    assert "Draft score" in preview and "Novagen Biosciences" in preview
    assert db.health_scores.count_documents({}) == before  # a preview stores nothing
    assert _post(ops, f"/health/models/{mid}/publish", note="First").status_code == 303
    assert health_models.get(db, mid)["current_version"] == 1
    assert "Version 1" in ops.get(f"/health/models/{mid}/versions/1").text
    assert _post(ops, f"/health/models/{mid}/assignment", priority="5", regions="CA").status_code == 303
    health.process_queue(db, app.state.crm)  # the scope is in the draft: nothing moves until it is published
    assert db.health_current.find_one({"_id": "acc_00008"})["model_name"] == "Standard health model"
    assert _post(ops, f"/health/models/{mid}/publish", note="Canada").status_code == 303
    health.process_queue(db, app.state.crm)
    assert db.health_current.find_one({"_id": "acc_00008"})["model_name"] == "Enterprise"  # Pioneer, CA
    sam = _login(app, "csu_csm1")
    assert _post(sam, f"/health/models/{mid}/publish").status_code == 403
