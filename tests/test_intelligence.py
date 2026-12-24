"""Guide Phase 6: customer intelligence. Verified facts and AI interpretation, source links, processing metadata,
access control, feedback and corrections, settings, the refresh queue and the pages. mongomock + fake CRM."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from csp import access
from csp.db import utcnow
from csp.integration import worker
from csp.security import Forbidden
from csp.services import Invalid, demo, engagement, health, intelligence

from .conftest import csrf_of

NOVAGEN = "acc_00001"   # CSM Sam Patel (csu_csm1); demo notes: negative, renewal objections
QUANTIA = "acc_00004"   # CSM Laura Jensen (csu_csm2); demo notes: positive, expansion interest
HELIX = "acc_00117"     # demo notes include a synthetic patient reference, which must be left out
SITE = "acc_00002"


def _login(app, uid):
    c = TestClient(app)
    assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False).status_code == 303
    return c


def _post(c, path, **data):
    return c.post(path, data={"csrf_token": csrf_of(c, "/"), **data}, follow_redirects=False)


@pytest.fixture
def app(app_factory, db):
    a = app_factory()
    demo.add_activities(db)
    for aid in (NOVAGEN, QUANTIA, HELIX):
        intelligence.generate(db, aid, "manual")
    return a


def _user(db, uid):
    from csp.security import CurrentUser
    return CurrentUser.from_doc(db.users.find_one({"_id": uid}))


def _account(app, db, uid, aid):
    grant = access.grant_for(db, app.state.crm, _user(db, uid))
    acc = db.crm_accounts.find_one({"_id": aid})
    return grant, {"id": aid, **acc["record"]}


def _grant(commercial=True, scope="all", ids=()):
    """A CRM grant that shows every object, with or without the COMMERCIAL class."""
    objs = {o: "all" for o in ("contact", "subscription", "contract", "renewal", "arr_movement", "usage_summary",
                               "support_summary", "onboarding_project", "product")}
    return access.Grant("x", scope, frozenset(ids), frozenset({"COMMERCIAL"} if commercial else ()), objs)


def _run(db, aid):
    cur = db.intelligence_current.find_one({"_id": aid})
    return db.intelligence_runs.find_one({"_id": cur["run_id"]})


def _ins(db, aid, kind, key=None):
    q = {"run_id": _run(db, aid)["_id"], "kind": kind}
    if key:
        q["key"] = key
    return list(db.intelligence_insights.find(q))


# ---- generation ------------------------------------------------------------------------------------

def test_start_up_builds_intelligence_for_every_eligible_account(app_factory, db):
    app_factory()
    eligible = db.crm_accounts.count_documents(intelligence.ELIGIBLE)
    assert eligible and db.intelligence_current.count_documents({}) == eligible
    assert db.intelligence_current.find_one({"_id": SITE}) is None
    assert intelligence.generate(db, SITE, "manual") is None
    assert db.intelligence_queue.count_documents({}) == 0  # the first health scores queued them; the run covered it


def test_facts_are_verified_and_source_linked(app, db):
    run = _run(db, NOVAGEN)
    facts = {f["key"]: f for f in run["facts"]}
    assert {"health_status", "arr", "active_user_pct", "products", "activity_count"} <= set(facts)
    assert facts["arr"]["cls"] == "COMMERCIAL" and facts["arr"]["ref"]["collection"] == "crm_accounts"
    assert facts["active_user_pct"]["ref"]["collection"] == "crm_usage" and facts["active_user_pct"]["ref"]["as_of"]
    assert facts["activity_count"]["value"] == 3
    assert run["region"] == db.crm_accounts.find_one({"_id": NOVAGEN})["record"]["data_region"]


def test_insights_are_labelled_cited_and_carry_processing_metadata(app, db):
    run = _run(db, NOVAGEN)
    assert run["status"] == "ok" and run["provider"] == "csp-local-rules" and run["model_version"] == "1.0.0"
    assert run["classes_sent"] == ["COMMERCIAL_BANDED", "CS_INTERNAL", "INTERNAL"]
    known = {f"fact:{f['key']}" for f in run["facts"]} | {d["ref_key"] for d in run["documents"]}
    items = list(db.intelligence_insights.find({"run_id": run["_id"]}))
    assert {i["kind"] for i in items} == {"summary", "sentiment", "topic", "signal", "next_action"}
    for i in items:
        assert i["label"] == "ai_interpretation" and i["processing_region"] == run["region"]
        assert i["provider"] == run["provider"] and i["period_from"] < i["period_to"]
        assert set(i["refs"]) <= known, i
        if i["kind"] != "summary":
            assert i["refs"], i
    assert {t["key"] for t in _ins(db, NOVAGEN, "topic")} >= {"product_concern", "renewal_objection"}
    assert any(s["signal_kind"] == "renewal" for s in _ins(db, NOVAGEN, "signal"))
    assert db.intelligence_current.find_one({"_id": NOVAGEN})["overall_sentiment"] == "negative"
    assert db.intelligence_current.find_one({"_id": QUANTIA})["overall_sentiment"] == "positive"
    assert any(s["signal_kind"] == "expansion" for s in _ins(db, QUANTIA, "signal"))
    assert db.audit_log.find_one({"action": "intelligence_generated", "record_id": NOVAGEN})


def test_sensitive_notes_are_left_out_and_never_reach_insights(app, db):
    run = _run(db, HELIX)
    assert len(run["excluded"]) == 1 and run["excluded"][0]["reason"] == "Left out: possible health information"
    stored = json.dumps(list(db.intelligence_insights.find({"account_id": HELIX})), default=str)
    assert "SYN-48213" not in stored and "Nurse" not in stored
    assert "SYN-48213" not in json.dumps(list(db.ai_requests.find()), default=str)
    log = db.ai_requests.find_one({"account_id": HELIX}, sort=[("processed_at", -1)])
    assert log["documents_excluded"] == 1 and "prompt" not in log and "response" not in log
    assert log["run_id"] == run["_id"]


def test_contacts_and_raw_commercial_values_never_reach_the_ai(app, db):
    sent = []

    class Spy:
        name, version, regions, external = "spy", "1", ("us-east-1", "eu-west-1"), False

        def analyze(self, req):
            sent.append(req)
            return {}
    intelligence.generate(db, NOVAGEN, "manual", provider=Spy())
    req = sent[0]
    arr = db.crm_accounts.find_one({"_id": NOVAGEN})["record"]["arr_usd"]
    assert req.facts["arr"]["value"] == intelligence._band_arr(arr)
    blob = json.dumps({"facts": req.facts, "docs": req.documents}, default=str)
    assert f"{arr}" not in blob and f"{arr:,.0f}" not in blob
    for c in db.crm_contacts.find({"account_id": NOVAGEN}):
        for field in ("email", "first_name", "last_name"):
            v = c["record"].get(field)
            assert not v or v not in blob


def test_provider_failure_keeps_facts_and_records_why(app, db):
    class Broken:
        name, version, regions, external = "broken", "0", ("us-east-1", "eu-west-1"), False

        def analyze(self, req):
            raise RuntimeError("boom")
    run = intelligence.generate(db, NOVAGEN, "manual", provider=Broken())
    assert run["status"] == "failed" and "RuntimeError" in run["reason"] and run["facts"]
    assert not db.intelligence_insights.count_documents({"run_id": run["_id"]})


# ---- settings, region and provider switches ------------------------------------------------------------

def test_settings_switch_processing_off_and_on(app, db):
    ops = _user(db, "csu_ops1")
    form = {"enabled": "", "regions_enabled": ["us-east-1", "eu-west-1"], "source_activities": "1",
            "send_cs_internal": "1", "send_commercial_banded": "1", "period_days": "90"}
    for key, t in intelligence.settings(db)["topics"].items():
        form[f"topic_{key}"] = ", ".join(t["keywords"])
        form[f"topic_{key}_active"] = "1"
    new = intelligence.save_settings(db, ops, form)
    assert new["version"] == 2 and not new["enabled"]
    assert db.intelligence_queue.count_documents({}) == db.crm_accounts.count_documents(intelligence.ELIGIBLE)
    a = db.audit_log.find_one({"action": "intelligence_settings_changed"})
    assert a["changes"]["enabled"] == {"from": True, "to": False}
    run = intelligence.generate(db, NOVAGEN, "manual")
    assert run["status"] == "ai_off" and run["facts"] and "intelligence settings" in run["reason"]
    assert not db.intelligence_insights.count_documents({"run_id": run["_id"]})
    with pytest.raises(Invalid):
        intelligence.save_settings(db, ops, {**form, "period_days": "3"})
    with pytest.raises(Forbidden):
        intelligence.save_settings(db, _user(db, "csu_csm1"), form)


def test_a_region_left_out_is_not_processed(app, db):
    region = db.crm_accounts.find_one({"_id": NOVAGEN})["record"]["data_region"]
    db.intelligence_settings.update_one({"_id": "default"}, {"$pull": {"regions_enabled": region}})
    run = intelligence.generate(db, NOVAGEN, "manual")
    assert run["status"] == "ai_off" and region in run["reason"]


def test_ai_provider_off(app_factory, db):
    app_factory(ai_provider="off")
    try:
        run = intelligence.generate(db, NOVAGEN, "manual")
        assert run["status"] == "ai_off" and "AI_PROVIDER=off" in run["reason"] and run["facts"]
    finally:
        intelligence.configure("local")


# ---- feedback, corrections and recommended actions -----------------------------------------------------

def test_feedback_is_kept_on_the_insight_and_audited_without_the_comment(app, db):
    grant, acc = _account(app, db, "csu_csm1", NOVAGEN)
    sig = _ins(db, NOVAGEN, "signal")[0]
    intelligence.give_feedback(db, _user(db, "csu_csm1"), grant, acc, sig["_id"], "no", "Budget is already agreed")
    fb = db.intelligence_insights.find_one({"_id": sig["_id"]})["feedback"]
    assert fb[0]["helpful"] is False and fb[0]["comment"] == "Budget is already agreed"
    a = db.audit_log.find_one({"action": "intelligence_feedback"})
    assert a["detail"]["has_comment"] is True and "Budget" not in json.dumps(a, default=str)
    with pytest.raises(Invalid):
        intelligence.give_feedback(db, _user(db, "csu_csm1"), grant, acc, sig["_id"], "yes", "x" * 501)


def test_a_sentiment_correction_keeps_the_original_and_survives_the_next_run(app, db):
    grant, acc = _account(app, db, "csu_csm1", NOVAGEN)
    sam = _user(db, "csu_csm1")
    items = _ins(db, NOVAGEN, "sentiment")
    for s in items:
        intelligence.correct(db, sam, grant, acc, s["_id"], "positive", "Read the whole thread")
    assert db.intelligence_current.find_one({"_id": NOVAGEN})["overall_sentiment"] == "positive"
    assert db.intelligence_insights.find_one({"_id": items[0]["_id"]})["content"] == "negative"  # original kept
    a = db.audit_log.find_one({"action": "intelligence_corrected"})
    assert a["changes"]["value"] == {"from": "negative", "to": "positive"}
    intelligence.generate(db, NOVAGEN, "manual")
    assert db.intelligence_current.find_one({"_id": NOVAGEN})["overall_sentiment"] == "positive"
    view = intelligence.view(db, grant, sam, acc)
    assert all(s["correction"]["value"] == "positive" for s in view["sentiment"]) and view["overall"] == "positive"
    with pytest.raises(Invalid):
        intelligence.correct(db, sam, grant, acc, _ins(db, NOVAGEN, "signal")[0]["_id"], "positive")


def test_a_dismissed_topic_leaves_the_portfolio_and_can_be_restored(app, db):
    grant, acc = _account(app, db, "csu_csm1", NOVAGEN)
    sam = _user(db, "csu_csm1")
    topic = _ins(db, NOVAGEN, "topic", "renewal_objection")[0]
    intelligence.correct(db, sam, grant, acc, topic["_id"], "not_relevant")
    assert "renewal_objection" not in db.intelligence_current.find_one({"_id": NOVAGEN})["topics"]
    intelligence.correct(db, sam, grant, acc, topic["_id"], "relevant")
    assert "renewal_objection" in db.intelligence_current.find_one({"_id": NOVAGEN})["topics"]


def test_recommended_actions_are_never_done_automatically_and_keep_their_state(app, db):
    grant, acc = _account(app, db, "csu_csm1", NOVAGEN)
    sam = _user(db, "csu_csm1")
    cur = db.intelligence_current.find_one({"_id": NOVAGEN})
    assert all(a["status"] == "open" for a in cur["actions"])
    key = cur["actions"][0]["key"]
    intelligence.set_action(db, sam, grant, acc, key, "done", "Held on Monday")
    intelligence.generate(db, NOVAGEN, "manual")
    cur = db.intelligence_current.find_one({"_id": NOVAGEN})
    assert next(a for a in cur["actions"] if a["key"] == key)["status"] == "done"
    assert db.audit_log.find_one({"action": "intelligence_action_updated"})["changes"]["status"]["to"] == "done"
    with pytest.raises(Invalid):
        intelligence.set_action(db, sam, grant, acc, "not_a_recommendation", "done")


def test_feedback_follows_the_record_level_rule(app, db):
    grant, acc = _account(app, db, "csu_csm2", NOVAGEN)
    with pytest.raises(Forbidden):  # Laura is not Novagen's CSM
        intelligence.give_feedback(db, _user(db, "csu_csm2"), grant, acc, _ins(db, NOVAGEN, "signal")[0]["_id"], "yes")
    grant, acc = _account(app, db, "csu_ceo", NOVAGEN)
    with pytest.raises(Forbidden):  # executives read only
        intelligence.give_feedback(db, _user(db, "csu_ceo"), grant, acc, _ins(db, NOVAGEN, "signal")[0]["_id"], "yes")


# ---- access control ---------------------------------------------------------------------------------

def test_commercial_items_are_hidden_without_the_class(app, db):
    sam = _user(db, "csu_csm1")
    _, acc = _account(app, db, "csu_csm1", HELIX)
    full = intelligence.view(db, _grant(), sam, acc)
    bare = intelligence.view(db, _grant(commercial=False), sam, acc)
    assert any(f["key"] == "arr" for f in full["facts"]) and not any(f["key"] == "arr" for f in bare["facts"])
    assert bare["hidden_facts"] > 0 and bare["hidden_insights"] > 0
    assert any(s["signal_kind"] == "renewal" for s in full["signals"])
    assert not any("COMMERCIAL" in s["classes"] for s in bare["signals"] + bare["actions"])
    for sec in bare["summary"]:
        assert not any("COMMERCIAL" in i["classes"] for i in sec["items"])


def test_the_portfolio_hides_commercial_signals_and_accounts_outside_the_grant(app, db):
    full = intelligence.portfolio(db, _grant())
    bare = intelligence.portfolio(db, _grant(commercial=False))
    assert full["counts"]["renewal_risk"] > bare["counts"]["renewal_risk"]
    mine = intelligence.portfolio(db, _grant(scope="assigned", ids={NOVAGEN}))
    assert [r["id"] for r in mine["rows"]] == [NOVAGEN]
    assert intelligence.portfolio(db, access.Grant("x", "none"))["rows"] == []


def test_pages_and_permissions(app, db):
    vp = _login(app, "csu_vpcx")
    html = vp.get("/intelligence").text
    assert "Customer Intelligence" in html and "Novagen Biosciences" in html and "AI interpretation" in html
    assert "Renewal risk" in html and "Arrives in guide Phase 6" not in html
    assert "Novagen" in vp.get("/intelligence?sentiment=negative").text
    assert "Novagen" not in vp.get("/intelligence?sentiment=positive").text
    assert vp.get("/intelligence/settings").status_code == 200
    assert _post(_login(app, "csu_csm1"), "/intelligence/settings", period_days="30").status_code == 403
    for uid in ("csu_sup1",):
        c = _login(app, uid)
        assert c.get("/intelligence").status_code == 403
        page = c.get(f"/accounts/{NOVAGEN}?tab=intelligence").text
        assert "Your role does not include Customer Intelligence" in page and "Key facts" not in page
        assert "?tab=intelligence" not in page
    assert _login(app, "csu_csm1").get("/intelligence/settings").status_code == 403
    ops = _login(app, "csu_ops1")
    assert "Save settings" in ops.get("/intelligence/settings").text


def test_the_account_tab_separates_facts_from_interpretation(app, db):
    html = _login(app, "csu_csm1").get(f"/accounts/{NOVAGEN}?tab=intelligence").text
    facts, rest = html.split("Key facts", 1)[1].split("Account summary", 1)
    assert "Verified fact" in html and "AI interpretation" in rest and "ai-box" in html
    assert 'id="fact-health_status"' in facts and "CRM usage summary" in facts
    assert 'class="cite" href="#fact-' in rest and 'class="cite" href="#doc-' in rest
    assert "csp-local-rules version 1.0.0" in html and "COMMERCIAL_BANDED" in html
    assert "nothing here is done automatically" in html and "Mark not relevant" in html and "Correct" in html
    helix = _login(app, "csu_vpcx").get(f"/accounts/{HELIX}?tab=intelligence").text
    assert "Left out: possible health information" in helix and "SYN-48213" not in helix
    exec_page = _login(app, "csu_ceo").get(f"/accounts/{NOVAGEN}?tab=intelligence").text
    assert "Key facts" in exec_page and "Send feedback" not in exec_page and "Mark not relevant" not in exec_page
    ops = _login(app, "csu_ops1").get(f"/accounts/{HELIX}?tab=intelligence").text
    assert "hidden by CRM for your role" in ops


def test_web_actions_check_scope(app, db):
    sam = _login(app, "csu_csm1")
    sig = _ins(db, NOVAGEN, "signal")[0]
    assert _post(sam, f"/accounts/{NOVAGEN}/intelligence/insights/{sig['_id']}/feedback", helpful="yes").status_code == 303
    assert _post(sam, f"/accounts/{QUANTIA}/intelligence/insights/{sig['_id']}/feedback",
                 helpful="yes").status_code == 404  # the CRM hides Quantia from Sam
    key = db.intelligence_current.find_one({"_id": NOVAGEN})["actions"][0]["key"]
    assert _post(sam, f"/accounts/{NOVAGEN}/intelligence/actions/{key}", status="not_relevant").status_code == 303
    assert _post(sam, f"/accounts/{NOVAGEN}/intelligence/refresh").status_code == 303
    assert db.intelligence_runs.count_documents({"account_id": NOVAGEN, "trigger": "manual", "by": "csu_csm1"}) == 1
    assert db.audit_log.find_one({"action": "intelligence_refreshed", "record_id": NOVAGEN})["actor_id"] == "csu_csm1"
    sup = _login(app, "csu_sup1")
    assert _post(sup, f"/accounts/{NOVAGEN}/intelligence/refresh").status_code == 403
    assert _post(sup, f"/accounts/{NOVAGEN}/intelligence/insights/{sig['_id']}/feedback",
                 helpful="yes").status_code == 403


# ---- refresh queue and jobs -------------------------------------------------------------------------

def test_a_logged_activity_queues_a_refresh_and_the_job_runs_it(app, db):
    db.intelligence_queue.delete_many({})
    grant, acc = _account(app, db, "csu_csm1", NOVAGEN)
    engagement.add_activity(db, _user(db, "csu_csm1"), grant, acc, "call", "Check-in",
                            "They are delighted with the fix and want to expand to another site.", None)
    assert db.intelligence_queue.find_one({"_id": NOVAGEN})
    before = db.intelligence_runs.count_documents({"account_id": NOVAGEN})
    job = worker.run_job(db, app.state.crm, "intelligence_events", force=True)
    assert job["last_status"] == "succeeded" and db.intelligence_queue.count_documents({}) == 0
    assert db.intelligence_runs.count_documents({"account_id": NOVAGEN}) == before + 1
    assert _run(db, NOVAGEN)["trigger"] == "event"


def test_a_health_change_queues_a_refresh(app, db):
    db.intelligence_queue.delete_many({})
    db.crm_usage.update_one({"_id": NOVAGEN}, {"$set": {"record.active_users": 200, "record.licensed_users": 222,
                                                        "record.feature_adoption_pct": 70, "record.trend_pct": 10}})
    health.score_account(db, app.state.crm, NOVAGEN, "event")
    assert db.intelligence_queue.find_one({"_id": NOVAGEN})


def test_the_daily_job_refreshes_only_stale_accounts(app, db):
    assert intelligence.run_daily(db)["generated"] == 0
    later = utcnow() + timedelta(hours=25)
    n = db.crm_accounts.count_documents(intelligence.ELIGIBLE)
    assert intelligence.run_daily(db, lambda: later)["generated"] == n
    assert "intelligence_daily" in worker.JOBS and "intelligence_events" in worker.JOBS


def test_a_change_after_a_run_started_stays_queued(app, db):
    db.intelligence_queue.delete_many({})
    started = utcnow()
    intelligence.enqueue(db, NOVAGEN, "later change")
    db.intelligence_queue.update_one({"_id": NOVAGEN}, {"$set": {"queued_at": started + timedelta(seconds=5)}})
    intelligence.generate(db, NOVAGEN, "manual", now=started)
    assert db.intelligence_queue.find_one({"_id": NOVAGEN})


def test_a_queue_lease_survives_a_crash(app, db):
    db.intelligence_queue.delete_many({})
    intelligence.enqueue(db, NOVAGEN, "test")
    db.intelligence_queue.update_one({"_id": NOVAGEN}, {"$set": {"lease_until": utcnow() + timedelta(minutes=5)}})
    assert intelligence.process_queue(db)["generated"] == 0  # another worker holds it
    later = utcnow() + timedelta(minutes=6)
    assert intelligence.process_queue(db, lambda: later)["generated"] == 1


def test_ai_request_logs_expire_after_30_days(db):
    idx = {tuple(k for k, _ in v["key"]): v for v in db.ai_requests.index_information().values()}
    assert idx[("processed_at",)]["expireAfterSeconds"] == 30 * 24 * 3600
