"""Guide Phase 9: the four delivery methods (email, shareable link, in-app, playbook), attribution and the two
anonymous levels, expiry and reminders, and what a response sets off (events, health, intelligence, follow-up)."""
import base64
import json
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from csp import access
from csp.db import utcnow
from csp.security import Forbidden
from csp.services import (
    Invalid,
    conditions,
    events,
    executions,
    health_signals,
    intelligence,
    playbooks,
    survey_analytics,
    survey_inapp,
    survey_mail,
    survey_responses,
    survey_sends,
    surveys,
    workqueue,
)

ACC = "acc_00112"  # Sam Patel's (csu_csm1) customer, with three primary contacts in the fixture


@pytest.fixture(autouse=True)
def mail():
    saved = dict(survey_mail._STATE)
    survey_mail._STATE.update(sender=survey_mail.OutboxSender(), keep_links=True)
    yield survey_mail
    survey_mail._STATE.update(saved)


@pytest.fixture
def env(app_factory, db, user):
    app = app_factory()

    class Env:
        def grant(self, uid):
            return access.grant_for(db, app.state.crm, user(uid))

        def run(self, at=None):
            return workqueue.run_due(db, "test-worker", (lambda: at) if at else utcnow)

    e = Env()
    e.app = app
    return e


def _sid(db, key):
    return db.surveys.find_one({"library_key": key})["_id"]


def _token(link: str) -> str:
    return link.split("/s/", 1)[1].split("?", 1)[0]


def _tokens(db, send_id: str) -> list[str]:
    return [_token(m["link"]) for m in db.survey_messages.find({"send_id": send_id, "kind": "invite"})]


def _set_anonymity(db, user, key, level):
    ops = user("csu_ops1")
    sid = _sid(db, key)
    d = surveys.get(db, sid)["draft"]
    surveys.update_settings(db, ops, sid, {**d, "anonymity": level, "reminder_days": ", ".join(map(str, d["reminder_days"])),
                                           "expires_after_days": str(d["expires_after_days"])})
    surveys.publish(db, ops, sid)
    return sid


def _email(db, env, user, key="relationship_nps", uid="csu_csm1", rule="all", accounts=(ACC,)):
    return survey_sends.send_email(db, user(uid), env.grant(uid), _sid(db, key), list(accounts), rule)


# ---- email --------------------------------------------------------------------------------------------------

def test_email_send_writes_the_outbox_delivers_and_reminds(db, env, user):
    out = _email(db, env, user)
    assert out["invited"] == 3 and out["skipped"] == []
    msgs = list(db.survey_messages.find({"send_id": out["_id"]}))
    assert len(msgs) == 3 and all(m["status"] == "queued" and m["sender"] == "outbox" for m in msgs)
    assert all("/s/" in m["body"] and m["subject"].startswith("Relationship NPS") for m in msgs)
    assert db.survey_tokens.count_documents({}) == 3 and all(len(t["_id"]) == 64 for t in db.survey_tokens.find())
    assert not db.survey_tokens.find_one({"_id": _tokens(db, out["_id"])[0]})  # only the hash is stored
    env.run()
    assert {m["status"] for m in db.survey_messages.find({"send_id": out["_id"]})} == {"delivered"}
    assert {d["status"] for d in db.survey_distributions.find({"send_id": out["_id"]})} == {"delivered"}
    # one contact answers; the reminders (days 3 and 7) go only to the other two
    survey_responses.submit(db, _tokens(db, out["_id"])[0], {"a_q1": "9"})
    env.run(utcnow() + timedelta(days=4))
    rem = list(db.survey_messages.find({"send_id": out["_id"], "kind": "reminder"}))
    assert len(rem) == 2 and all(r["subject"].startswith("Reminder:") for r in rem)
    env.run(utcnow() + timedelta(days=8))
    assert db.survey_messages.count_documents({"send_id": out["_id"], "kind": "reminder"}) == 4
    env.run(utcnow() + timedelta(days=30))  # nothing after expiry (14 days)
    assert db.survey_messages.count_documents({"send_id": out["_id"], "kind": "reminder"}) == 4
    assert survey_sends.expire_due(db, utcnow() + timedelta(days=15)) == 2
    with pytest.raises(survey_responses.Closed) as exc:
        survey_responses.open_link(db, _tokens(db, out["_id"])[1], utcnow() + timedelta(days=15))
    assert exc.value.state == "expired"


def test_quiet_period_open_invitations_and_audience_rules(db, env, user):
    roles = survey_sends.stakeholder_roles(db)
    assert "Champion" in roles
    one = _email(db, env, user, rule="role:Champion")
    assert one["invited"] == 1
    again = _email(db, env, user, key="csat", rule="all")
    assert again["invited"] == 2 and [s["reason"] for s in again["skipped"]] == ["invited to a survey in the last 30 days"]
    survey_sends.save_settings(db, user("csu_ops1"), {"quiet_days": "0", "max_account_link_responses": "50"})
    third = _email(db, env, user, key="csat", rule="all")
    assert third["invited"] == 1  # the Champion; the other two already have an open CSAT invitation
    assert {s["reason"] for s in third["skipped"]} == {"already has an open invitation to this survey"}
    with pytest.raises(Invalid):
        _email(db, env, user, rule="role:Nobody")


def test_csm_surveys_only_their_accounts_and_needs_a_published_survey(db, env, user):
    other = next(a["_id"] for a in db.crm_accounts.find({"record.account_type": "Customer"})
                 if a["_id"] != ACC and not survey_sends.may_write(db, user("csu_csm1"), "survey_distribution",
                                                                  {"id": a["_id"], **a["record"]}))
    out = _email(db, env, user, uid="csu_csm1", accounts=(ACC, other))
    assert out["invited"] == 3
    assert {s["reason"] for s in out["skipped"]} <= {"you cannot survey this account", "not an account you can see"}
    ops = survey_sends.send_email(db, user("csu_ops1"), env.grant("csu_ops1"), _sid(db, "csat"), [ACC], "all")
    assert ops["invited"] == 0 and ops["skipped"][0]["reason"].startswith("the CRM does not let you see")
    with pytest.raises(Forbidden):
        survey_sends.send_email(db, user("csu_sup1"), env.grant("csu_sup1"), _sid(db, "csat"), [ACC], "all")
    draft = surveys.create(db, user("csu_ops1"), {"name": "Unpublished", "type": "nps"})
    with pytest.raises(Invalid, match="published survey"):
        survey_sends.send_email(db, user("csu_ops1"), env.grant("csu_ops1"), draft, [ACC], "all")


def test_smtp_sender_uses_tls_and_records_bounces(db, env, user, mail):
    sent, calls = [], []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context):
            calls.append(("starttls", context is not None))

        def login(self, u, p):
            calls.append(("login", u))

        def send_message(self, msg):
            if msg["To"].startswith("drew."):
                import smtplib
                raise smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"no such user")})
            sent.append(msg)

    mail.set_sender(mail.SmtpSender("smtp.example.com", 587, "svc", "pw", "surveys@example.com", 10, smtp_class=FakeSMTP))
    out = _email(db, env, user)
    env.run()
    statuses = sorted(m["status"] for m in db.survey_messages.find({"send_id": out["_id"]}))
    assert statuses == ["bounced", "sent", "sent"] and len(sent) == 2
    assert ("starttls", True) in calls and ("login", "svc") in calls
    assert sent[0]["From"] == "surveys@example.com"
    assert db.survey_distributions.count_documents({"send_id": out["_id"], "status": "failed"}) == 1


def test_production_keeps_no_links_in_the_outbox(db, env, user, mail):
    mail._STATE["keep_links"] = False
    out = _email(db, env, user)
    env.run()
    for m in db.survey_messages.find({"send_id": out["_id"]}):
        assert m["link"] is None and "/s/" not in m["body"] and survey_sends.LINK_NOTE in m["body"]


def test_email_config_validation():
    from csp.config import ConfigError, validate
    from tests.conftest import make_settings
    with pytest.raises(ConfigError, match="EMAIL_SENDER"):
        validate(make_settings(email_sender="pigeon"))
    with pytest.raises(ConfigError, match="EMAIL_PROVIDER_APPROVED"):
        validate(make_settings(email_sender="smtp", smtp_host="smtp.example.com", email_from="a@example.com"))
    validate(make_settings(email_sender="smtp", smtp_host="smtp.example.com", smtp_username="u", smtp_password="p",
                           email_from="a@example.com", email_provider_approved=True))


# ---- links, attribution and anonymity -------------------------------------------------------------------------

def test_named_response_is_attributed_and_sets_off_events_health_and_alerts(db, env, user):
    out = _email(db, env, user)
    tok = _tokens(db, out["_id"])[0]
    dist, v = survey_responses.open_link(db, tok)
    assert db.survey_distributions.find_one({"_id": dist["_id"]})["status"] == "opened"
    r = survey_responses.submit(db, tok, {"a_q1": "3", "a_q2": "Support has been slow and frustrating"})
    assert r["account_id"] == ACC and r["contact_id"] == dist["contact_id"] and r["distribution_id"] == dist["_id"]
    assert r["category"] == "Detractor" and r["negative"] and r["submitted_at"] > utcnow() - timedelta(minutes=1)
    types = {e["type"] for e in db.workflow_events.find({"account_id": ACC})}
    assert {"survey.completed", "survey.negative"} <= types
    assert db.notifications.find_one({"kind": "survey", "user_id": "csu_csm1"})
    with pytest.raises(survey_responses.Closed) as exc:
        survey_responses.submit(db, tok, {"a_q1": "10"})  # one response per personal link
    assert exc.value.state == "responded"
    assert db.survey_responses.count_documents({}) == 1


def test_hide_person_keeps_the_account_but_never_the_contact(db, env, user):
    _set_anonymity(db, user, "relationship_nps", "hide_person")
    out = _email(db, env, user)
    tok = _tokens(db, out["_id"])[0]
    before = utcnow()
    r = survey_responses.submit(db, tok, {"a_q1": "10"})
    assert r["account_id"] == ACC and r["contact_id"] is None and r["distribution_id"] is None and r["send_id"] is None
    assert (r["submitted_at"].hour, r["submitted_at"].minute) == (0, 0) and r["submitted_at"].date() == before.date()
    d = db.survey_distributions.find_one({"send_id": out["_id"], "responded": True})
    assert d["responded_at"] is None and d["responded_on"] is None  # V2 Phase 6: no time links it (CSP-D-148)
    assert {e["type"] for e in db.workflow_events.find({"account_id": ACC})} >= {"survey.completed"}
    assert survey_analytics.account_scores(db, ACC)["nps"] == 100


def test_fully_anonymous_responses_have_no_account_and_feed_no_health(db, env, user):
    _set_anonymity(db, user, "relationship_nps", "anonymous")
    out = _email(db, env, user)
    r = survey_responses.submit(db, _tokens(db, out["_id"])[0], {"a_q1": "2"})
    assert r["account_id"] is None and r["contact_id"] is None and r["execution_id"] is None
    assert not db.workflow_events.find_one({"type": {"$in": ["survey.completed", "survey.negative"]}})
    assert survey_analytics.account_scores(db, ACC)["n"] == 0
    rows = survey_analytics.responses(db, env.grant("csu_csm1"))
    assert any(x["_id"] == r["_id"] for x in rows)  # survey-wide results include it
    assert survey_analytics.by_account(db, rows) == []
    assert health_signals.collect(db, db.crm_accounts.find_one({"_id": ACC}), utcnow())["survey_nps_180d"].value is None


def test_links_for_a_contact_an_account_and_anyone(db, env, user):
    ops, csm = user("csu_ops1"), user("csu_csm1")
    sid = _sid(db, "csat")
    tok, dist = survey_sends.create_link(db, csm, env.grant("csu_csm1"), sid, "contact", ACC, "con_00421", 7)
    assert dist["contact_id"] == "con_00421" and dist["max_responses"] is None
    tok2, dist2 = survey_sends.create_link(db, csm, env.grant("csu_csm1"), sid, "account", ACC, "", 7, 2)
    for score in ("5", "4"):
        r = survey_responses.submit(db, tok2, {"a_q1": score})
        assert r["account_id"] == ACC and r["contact_id"] is None  # an account link never knows the person
    with pytest.raises(survey_responses.Closed) as exc:
        survey_responses.submit(db, tok2, {"a_q1": "3"})
    assert exc.value.state == "full"
    with pytest.raises(Invalid, match="fully anonymous survey"):
        survey_sends.create_link(db, ops, env.grant("csu_ops1"), sid, "open", "", "", 7)
    anon = _set_anonymity(db, user, "ces", "anonymous")
    with pytest.raises(Forbidden):
        survey_sends.create_link(db, csm, env.grant("csu_csm1"), anon, "open", "", "", 7)
    tok3, dist3 = survey_sends.create_link(db, ops, env.grant("csu_ops1"), anon, "open", "", "", 7, 100)
    assert dist3["account_id"] is None
    assert survey_responses.submit(db, tok3, {"a_q1": "6"})["account_id"] is None
    with pytest.raises(Invalid, match="1 to 90"):
        survey_sends.create_link(db, csm, env.grant("csu_csm1"), sid, "account", ACC, "", 365)
    survey_sends.cancel_distribution(db, csm, env.grant("csu_csm1"), dist["_id"])
    with pytest.raises(survey_responses.Closed) as exc:
        survey_responses.open_link(db, tok)
    assert exc.value.state == "cancelled"
    with pytest.raises(LookupError):
        survey_responses.open_link(db, "not-a-real-token")


def test_answers_are_validated_and_sensitive_text_is_refused(db, env, user):
    out = _email(db, env, user)
    tok = _tokens(db, out["_id"])[0]
    with pytest.raises(Invalid, match="Please answer"):
        survey_responses.submit(db, tok, {"a_q2": "No score given"})  # the NPS question is required
    with pytest.raises(Invalid, match="Choose a rating"):
        survey_responses.submit(db, tok, {"a_q1": "11"})
    with pytest.raises(Invalid, match="remove it"):
        survey_responses.submit(db, tok, {"a_q1": "8", "a_q2": "My SSN is 123-45-6789, call me"})
    with pytest.raises(Invalid, match="2000"):
        survey_responses.submit(db, tok, {"a_q1": "8", "a_q2": "x" * 2001})
    assert db.survey_responses.count_documents({}) == 0
    assert survey_responses.submit(db, tok, {"a_q1": "8"})["category"] == "Passive"


# ---- playbooks, automations and conditions ---------------------------------------------------------------------

def _feedback_playbook(db, user, wait_days=7):
    ops = user("csu_ops1")
    tid = playbooks.create(db, ops, {"name": "NPS follow-up", "category": "Other"})
    t = playbooks.get(db, tid)
    g, s = playbooks.add_node(t["draft"]["graph"], "survey", "start", "")
    g, c = playbooks.add_node(g, "condition", s, "")
    g, k = playbooks.add_node(g, "task", c, "yes")
    g = playbooks.connect(g, k, "", "done")
    for n in g["nodes"]:
        if n["id"] == s:
            n["config"] = {"survey_id": _sid(db, "relationship_nps"), "survey": "Relationship NPS", "audience": "all",
                           "wait_days": wait_days, "note": ""}
        if n["id"] == c:
            n["config"] = {"conditions": {"match": "all", "rules": [
                {"field": "survey.category", "op": "eq", "value": "Detractor"}]}}
        if n["id"] == k:
            n["config"].update(title="Call the detractor", wait=False, owner="account_csm")
    playbooks.save_graph(db, ops, tid, g, t["version"])
    playbooks.publish(db, ops, tid)
    return tid


def test_playbook_survey_step_waits_and_follows_up_on_a_detractor(db, env, user):
    tid = _feedback_playbook(db, user)
    acc = {"id": ACC, **db.crm_accounts.find_one({"_id": ACC})["record"]}
    ex = executions.launch(db, user("csu_csm1"), env.grant("csu_csm1"), acc, tid)
    assert ex["status"] == "running" and ex["waiting"]["kind"] == "survey"
    send = db.survey_sends.find_one({"source.execution_id": ex["_id"]})
    assert send["channel"] == "playbook" and send["invited"] == 3
    tok = _tokens(db, send["_id"])[0]
    survey_responses.submit(db, tok, {"a_q1": "4", "a_q2": "Too many outages"})
    env.run()
    ex = executions.get(db, ex["_id"])
    assert ex["status"] == "completed"
    assert db.tasks.find_one({"title": "Call the detractor", "account_id": ACC})
    assert any("Response received: Detractor (4)" in s.get("detail", "") for s in ex["step_log"])
    # the same step never sends twice, even if it runs again
    assert survey_sends.send_for_workflow(db, {"survey_id": _sid(db, "relationship_nps")}, ACC, {},
                                          send["source_key"])[0]["_id"] == send["_id"]


def test_playbook_survey_step_times_out_without_a_response(db, env, user):
    tid = _feedback_playbook(db, user, wait_days=5)
    acc = {"id": ACC, **db.crm_accounts.find_one({"_id": ACC})["record"]}
    ex = executions.launch(db, user("csu_csm1"), env.grant("csu_csm1"), acc, tid)
    env.run(utcnow() + timedelta(days=2))
    assert executions.get(db, ex["_id"])["status"] == "running"
    env.run(utcnow() + timedelta(days=6))
    ex = executions.get(db, ex["_id"])
    assert ex["status"] == "completed" and not db.tasks.find_one({"title": "Call the detractor"})
    assert any("No response within 5 days" in s.get("detail", "") for s in ex["step_log"])


def test_library_feedback_playbook_resolves_its_survey_by_name(db, env, user):
    tid = db.playbook_templates.find_one({"library_key": "feedback"})["_id"]
    acc = {"id": ACC, **db.crm_accounts.find_one({"_id": ACC})["record"]}
    ex = executions.launch(db, user("csu_csm1"), env.grant("csu_csm1"), acc, tid)
    send = db.survey_sends.find_one({"source.execution_id": ex["_id"]})
    assert send and send["survey_name"] == "Relationship NPS" and send["invited"] == 3  # primary contacts


def test_survey_conditions_read_the_latest_response():
    ctx = {"survey": {"responded": "Yes", "score": 3, "category": "Detractor", "negative": "Yes"}}
    rule = lambda f, op, v: conditions.evaluate({"match": "all", "rules": [{"field": f, "op": op, "value": v}]}, ctx)  # noqa: E731
    assert rule("survey.category", "eq", "Detractor") and rule("survey.score", "lt", "7")
    assert rule("survey.negative", "eq", "Yes") and not rule("survey.responded", "eq", "No")


def test_survey_events_launch_automations(db, env, user):
    from csp.services import automations
    ops = user("csu_ops1")
    aid = automations.save(db, ops, {"name": "Detractor alert", "trigger": "survey.negative", "c_match": "all",
                                     "a_type_1": "create_task", "a_1_create_task_title": "Close the loop",
                                     "a_1_create_task_owner": "account_csm", "a_1_create_task_due_in_days": "2",
                                     "a_1_create_task_priority": "high"})
    automations.activate(db, ops, aid)
    out = _email(db, env, user)
    survey_responses.submit(db, _tokens(db, out["_id"])[0], {"a_q1": "1"})
    events.consume(db, "w")
    env.run()
    assert db.tasks.find_one({"title": "Close the loop", "account_id": ACC})


def test_requests_recorded_before_phase_9_wait_for_a_decision(db, env, user):
    ops = user("csu_ops1")
    db.survey_requests.insert_many([
        {"_id": "sreq_1", "account_id": ACC, "survey": "Relationship NPS", "status": "awaiting_phase_9", "requested_at": utcnow()},
        {"_id": "sreq_2", "account_id": ACC, "survey": "Adoption pulse", "status": "awaiting_phase_9", "requested_at": utcnow()}])
    assert db.survey_sends.count_documents({}) == 0  # nothing is sent on its own
    survey_sends.resolve_request(db, ops, "sreq_1", "send", _sid(db, "relationship_nps"), "primary")
    survey_sends.resolve_request(db, ops, "sreq_2", "dismiss")
    assert db.survey_requests.find_one({"_id": "sreq_1"})["status"] == "sent"
    assert db.survey_requests.find_one({"_id": "sreq_2"})["status"] == "dismissed"
    with pytest.raises(Invalid, match="already been handled"):
        survey_sends.resolve_request(db, ops, "sreq_2", "dismiss")
    with pytest.raises(Forbidden):
        survey_sends.resolve_request(db, user("csu_csm1"), "sreq_1", "dismiss")


# ---- health and intelligence --------------------------------------------------------------------------------------

def test_health_and_intelligence_read_attributed_survey_scores(db, env, user):
    out = _email(db, env, user)
    for tok, score in zip(_tokens(db, out["_id"]), ("10", "9", "5"), strict=True):
        survey_responses.submit(db, tok, {"a_q1": score, "a_q2": "The new reporting is great" if score != "5" else ""})
    sc = survey_analytics.account_scores(db, ACC)
    assert sc["nps"] == 33 and sc["n"] == 3 and sc["detractors_90d"] == 1
    acc = db.crm_accounts.find_one({"_id": ACC})
    ins = health_signals.collect(db, acc, utcnow())
    assert ins["survey_nps_180d"].value == 33 and ins["survey_detractors_90d"].value == 1
    assert ins["survey_nps_180d"].source == "csp:survey_responses"
    facts, docs = intelligence.gather(db, acc, utcnow(), 90)
    keys = {f.key for f in facts}
    assert {"survey_responses_180d", "survey_nps_180d", "survey_negative_90d"} <= keys
    survey_docs = [d for d in docs if d.kind == "survey"]
    assert len(survey_docs) == 2 and all(d.cls == "CUSTOMER_SUBMITTED" for d in survey_docs)
    # survey comments reach the AI service only when CS Ops approve the source
    from csp.services import ai
    st = intelligence.settings(db)
    prep = ai.prepare(ACC, "us-east-1", facts, docs, st)
    assert {e["ref"] for e in prep.excluded if e["reason"] == "Survey comments are not an approved AI source"} == \
        {d.ref.key for d in survey_docs}
    prep = ai.prepare(ACC, "us-east-1", facts, docs, {**st, "sources": {**st["sources"], "surveys": True}})
    assert not any(e["reason"] == "Survey comments are not an approved AI source" for e in prep.excluded)
    assert "CUSTOMER_SUBMITTED" in prep.classes_sent


# ---- in-app --------------------------------------------------------------------------------------------------

def _app(db, user, origin="https://portal.example.com"):
    key = Ed25519PrivateKey.generate()
    pub = base64.urlsafe_b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).rstrip(b"=").decode()
    ops = user("csu_ops1")
    app_id = survey_inapp.register_app(db, ops, {"name": "Portal", "origin": origin, "public_key": pub}, allow_http=False)
    survey_inapp.save_placement(db, ops, {"app_id": app_id, "survey_id": _sid(db, "post_support_csat"),
                                          "context": "ticket_closed", "c_match": "all"})
    return app_id, key


def _signed(key, app_id, payload, ts=None):
    body = json.dumps(payload).encode()
    ts = str(ts or int(utcnow().timestamp()))
    sig = base64.urlsafe_b64encode(key.sign(ts.encode() + b"." + body)).rstrip(b"=").decode()
    return body, {"X-CSP-App": app_id, "X-CSP-Timestamp": ts, "X-CSP-Signature": sig, "Content-Type": "application/json"}


def test_inapp_api_requires_a_valid_fresh_unreplayed_signature(db, user, client_for):
    app_id, key = _app(db, user)
    c = client_for(None)
    payload = {"account_id": ACC, "contact_id": "con_00420", "context": "ticket_closed"}
    body, h = _signed(key, app_id, payload)
    r = c.post("/api/inapp/v1/survey", content=body, headers=h)
    assert r.status_code == 200 and r.json()["survey"]["name"] == "Post-support survey"
    url = r.json()["survey"]["url"]
    assert url.endswith("?embed=1")
    assert c.post("/api/inapp/v1/survey", content=body, headers=h).status_code == 401  # replay
    body2, h2 = _signed(key, app_id, payload, ts=int(utcnow().timestamp()) - 3600)
    assert c.post("/api/inapp/v1/survey", content=body2, headers=h2).status_code == 401  # stale
    other = Ed25519PrivateKey.generate()
    body3, h3 = _signed(other, app_id, payload)
    assert c.post("/api/inapp/v1/survey", content=body3, headers=h3).status_code == 401  # wrong key
    # the embed may be framed only by the app's origin
    page = c.get(url.split("localhost:8100", 1)[-1])
    assert page.status_code == 200 and "frame-ancestors https://portal.example.com" in page.headers["content-security-policy"]
    assert "x-frame-options" not in page.headers and "set-cookie" not in page.headers
    assert "Not now" in page.text
    # the same open invitation comes back; the quiet period then holds off others
    body4, h4 = _signed(key, app_id, payload, ts=int(utcnow().timestamp()) + 1)
    again = c.post("/api/inapp/v1/survey", content=body4, headers=h4).json()["survey"]
    assert again["id"] == r.json()["survey"]["id"]


def test_inapp_never_reveals_unknown_contacts_and_dismiss_closes(db, user, client_for):
    app_id, key = _app(db, user)
    c = client_for(None)
    for payload in ({"account_id": ACC, "contact_id": "con_99999", "context": "ticket_closed"},
                    {"account_id": "acc_99999", "contact_id": "con_00420", "context": "ticket_closed"},
                    {"account_id": ACC, "contact_id": "con_00420", "context": "dashboard_view"}):
        body, h = _signed(key, app_id, payload)
        assert c.post("/api/inapp/v1/survey", content=body, headers=h).json() == {"survey": None}
    body, h = _signed(key, app_id, {"account_id": ACC, "email": "MORGAN.everly.420@silverlineregionalhealth.example",
                                    "context": "ticket_closed"})
    url = c.post("/api/inapp/v1/survey", content=body, headers=h).json()["survey"]["url"]
    tok = _token(url)
    assert c.post(f"/s/{tok}/dismiss").status_code == 200
    assert db.survey_distributions.find_one({"channel": "in_app"})["status"] == "dismissed"
    survey_inapp.set_app_active(db, user("csu_ops1"), app_id, False)
    body, h = _signed(key, app_id, {"account_id": ACC, "contact_id": "con_00421", "context": "ticket_closed"})
    assert c.post("/api/inapp/v1/survey", content=body, headers=h).status_code == 401


def test_only_cs_ops_register_apps_and_origins_must_be_https(db, user):
    with pytest.raises(Forbidden):
        survey_inapp.register_app(db, user("csu_vpcx"), {"name": "X", "origin": "https://x.example.com",
                                                         "public_key": "x"}, allow_http=False)
    with pytest.raises(Invalid):
        survey_inapp.register_app(db, user("csu_ops1"), {"name": "X", "origin": "http://x.example.com",
                                                         "public_key": "x"}, allow_http=False)
    with pytest.raises(Invalid):
        survey_inapp.register_app(db, user("csu_ops1"), {"name": "X", "origin": "https://x.example.com/path",
                                                         "public_key": "AAAA"}, allow_http=False)


def test_demo_app_proves_the_embed_end_to_end(db, client_for):
    c = client_for("csu_ops1")
    html = c.get("/demo/customer-app?contact=con_00420&context=dashboard_view").text
    app = db.survey_apps.find_one({"demo": True})
    assert app and app["origin"] == "http://localhost:8100"
    assert "<iframe" in html and "Relationship NPS" in html
    url = db.survey_distributions.find_one({"channel": "in_app", "app_id": app["_id"]})
    assert url and url["source"]["context"] == "dashboard_view"
