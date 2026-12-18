"""V2 Phase 6: Survey Studio. Immutable versions and the version each response keeps, validated branching graphs,
anonymous responses that cannot be re-identified, idempotent distribution, eligibility on every channel, the
question library, templates, branding and the sender model (D-09), home-region authoring with fan-out to the other
regions, retiring versions, the pages, tenant isolation and schema step 7."""
import copy
import pathlib
import re
from datetime import timedelta

import pytest

from csp import access, seed
from csp.config_studio import fanout, lifecycle
from csp.db import migrations, new_id, utcnow
from csp.security import CurrentUser, Forbidden
from csp.services import (
    Invalid,
    survey_analytics,
    survey_branding,
    survey_inapp,
    survey_logic,
    survey_mail,
    survey_questions,
    survey_responses,
    survey_sends,
    surveys,
)
from tests.conftest import csrf_of, make_tenant

ACC = "acc_00112"  # csu_csm1's Healthcare customer, three primary contacts in the fixture
OPS, LEADER, CSM = "csu_ops1", "csu_vpcx", "csu_csm1"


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

    e = Env()
    e.app = app
    return e


def _sid(db, key="relationship_nps"):
    return db.surveys.find_one({"library_key": key})["_id"]


def _token(link: str) -> str:
    return link.split("/s/", 1)[1].split("?", 1)[0]


def _tokens(db, send_id: str) -> list[str]:
    return [_token(m["link"]) for m in db.survey_messages.find({"send_id": send_id, "kind": "invite"})]


def _send(db, env, user, sid, accounts=(ACC,), uid=CSM, rule="all", key=""):
    return survey_sends.send_email(db, user(uid), env.grant(uid), sid, list(accounts), rule, request_key=key)


def _settings(db, user, sid, **changes):
    d = surveys.get(db, sid)["draft"]
    form = {**d, "reminder_days": ", ".join(map(str, d["reminder_days"])),
            "expires_after_days": str(d["expires_after_days"]), **changes}
    surveys.update_settings(db, user(OPS), sid, form)


def _question(db, user, sid, key, **form):
    q = next(x for x in surveys.get(db, sid)["draft"]["questions"] if x["key"] == key)
    base = {"text": q["text"], "options": "\n".join(q.get("options") or []), "required": "1" if q["required"] else ""}
    if q["kind"] == "rating":
        base.update(scale_min=q["scale"]["min"], scale_max=q["scale"]["max"], scale_low=q["scale"]["low"],
                    scale_high=q["scale"]["high"])
    surveys.update_question(db, user(OPS), sid, key, {**base, **form})


# ---- immutable versions and the version shown ---------------------------------------------------------------

def test_published_versions_never_change_and_responses_keep_the_version_shown(db, env, user):
    sid = _sid(db)
    v1 = copy.deepcopy(surveys.version(db, sid, 1))
    old = _tokens(db, _send(db, env, user, sid)["_id"])
    _question(db, user, sid, "q2", text="What one thing should we change?")
    assert surveys.publish(db, user(OPS), sid) == 2
    assert surveys.version(db, sid, 1) == v1  # publishing never touches an earlier version
    r = survey_responses.submit(db, old[0], {"a_q1": "9", "a_q2": "More reports"})
    assert (r["version"], r["version_id"]) == (1, v1["_id"])
    assert r["branding_version"] == survey_branding.for_page(db)["version_id"] is not None
    new = survey_sends.send_email(db, user(LEADER), env.grant(LEADER), sid, [ACC], "all")
    assert {d["version"] for d in db.survey_distributions.find({"send_id": new["_id"]})} <= {2}


def test_no_code_path_rewrites_a_published_version():
    """`survey_versions` is written by insert only: by publish and by the fan-out copy (insert-only)."""
    src = pathlib.Path(__file__).resolve().parents[1] / "src" / "csp"
    bad = re.compile(r"survey_versions\.(update|replace|delete|find_one_and|bulk_write)")
    found = [f"{p.name}:{i}" for p in src.rglob("*.py") for i, line in enumerate(p.read_text("utf-8").splitlines(), 1)
             if bad.search(line)]
    assert found == []


def test_retiring_a_version_closes_its_open_invitations_and_keeps_answers(db, env, user):
    sid = _sid(db)
    toks = _tokens(db, _send(db, env, user, sid)["_id"])
    answered = survey_responses.submit(db, toks[0], {"a_q1": "10"})
    with pytest.raises(Invalid, match="current version cannot be retired"):
        surveys.retire_version(db, user(OPS), sid, 1)
    _question(db, user, sid, "q2", text="Why?")
    surveys.publish(db, user(OPS), sid)
    assert surveys.retire_version(db, user(OPS), sid, 1) == 2
    with pytest.raises(survey_responses.Closed) as exc:
        survey_responses.open_link(db, toks[1])
    assert exc.value.state == "cancelled"
    assert db.survey_responses.find_one({"_id": answered["_id"]})["version"] == 1
    with pytest.raises(Invalid, match="already retired"):
        surveys.retire_version(db, user(OPS), sid, 1)
    with pytest.raises(Forbidden):
        surveys.retire_version(db, user(CSM), sid, 1)
    assert db.audit_log.find_one({"action": "survey_version_retired", "record_id": sid})


# ---- branching ------------------------------------------------------------------------------------------------

def test_branching_skips_questions_and_drops_their_answers(db, env, user):
    sid = _sid(db)
    _question(db, user, sid, "q1", b1_op="gte", b1_value="9", b1_goto="end")  # promoters finish at once
    _question(db, user, sid, "q3", required="1")
    surveys.publish(db, user(OPS), sid)
    toks = _tokens(db, _send(db, env, user, sid)["_id"])
    promoter = survey_responses.submit(db, toks[0], {"a_q1": "10", "a_q2": "Great", "a_q3": "Support"})
    assert promoter["answers"] == {"q1": 10}  # q2 and q3 were skipped: their answers are not kept
    with pytest.raises(Invalid, match="Please answer"):  # q3 is required on the detractor's route
        survey_responses.submit(db, toks[1], {"a_q1": "3", "a_q2": "Slow"})
    detractor = survey_responses.submit(db, toks[1], {"a_q1": "3", "a_q2": "Slow", "a_q3": "Support"})
    assert set(detractor["answers"]) == {"q1", "q2", "q3"}


def test_branching_graphs_are_validated():
    def q(key, kind="single", branches=(), primary=False):
        out = {"key": key, "kind": kind, "text": key, "options": ["A", "B"], "required": False, "primary": primary,
               "scale": {"min": 0, "max": 10, "low": "", "high": ""} if kind == "rating" else None,
               "branches": list(branches)}
        return out
    ok = [q("q1", "rating", [{"op": "gte", "value": 9, "goto": "q3"}], primary=True), q("q2"), q("q3")]
    assert survey_logic.graph_problems(ok, "nps") == []
    back = [q("q1"), q("q2", branches=[{"op": "is", "value": "A", "goto": "q1"}])]
    assert any("loop" in p for p in survey_logic.graph_problems(back))
    selfref = [q("q1", branches=[{"op": "is", "value": "A", "goto": "q1"}])]
    assert any("itself" in p for p in survey_logic.graph_problems(selfref))
    unknown = [q("q1", branches=[{"op": "is", "value": "A", "goto": "q9"}]), q("q2")]
    assert any("not after it" in p for p in survey_logic.graph_problems(unknown))
    both = [{"op": "is", "value": "A", "goto": "q3"}, {"op": "is", "value": "B", "goto": "q3"}]
    optional = [q("q1", branches=both), q("q2"), q("q3")]
    assert survey_logic.graph_problems(optional) == []  # skipping q1 still reaches q2
    required = [{**q("q1", branches=both), "required": True}, q("q2"), q("q3")]
    assert any("question 2 can never be reached" in p.lower() for p in survey_logic.graph_problems(required))
    skips_metric = [q("q1", branches=[{"op": "is", "value": "A", "goto": "end"}]), q("q2", "rating", primary=True)]
    assert any("can be skipped" in p for p in survey_logic.graph_problems(skips_metric, "nps"))
    bad_value = [q("q1", "rating", [{"op": "gte", "value": 11, "goto": "end"}]), q("q2")]
    assert any("from 0 to 10" in p for p in survey_logic.graph_problems(bad_value))
    text = [q("q1", "text", [{"op": "is", "value": "A", "goto": "end"}]), q("q2")]
    assert any("free text" in p for p in survey_logic.graph_problems(text))
    many = [q("q1", branches=[{"op": "is", "value": "A", "goto": "end"}] * 4), q("q2")]
    assert any("more than 3 rules" in p for p in survey_logic.graph_problems(many))
    multi = {"key": "m", "kind": "multiple", "options": ["A", "B"]}
    assert survey_logic.matches(multi, {"op": "includes", "value": "A"}, ["A"])
    assert survey_logic.matches(multi, {"op": "excludes", "value": "A"}, ["B"])
    assert not survey_logic.matches(multi, {"op": "includes", "value": "A"}, None)


def test_an_invalid_graph_cannot_be_saved_or_published(db, user):
    sid = _sid(db)
    with pytest.raises(Invalid, match="not after it"):
        _question(db, user, sid, "q3", b1_op="is", b1_value="Support", b1_goto="q1")
    with pytest.raises(Invalid, match="whole number"):
        _question(db, user, sid, "q1", b1_op="gte", b1_value="nine", b1_goto="end")
    # a rule saved earlier can break when its target is removed: publishing is then refused
    _question(db, user, sid, "q1", b1_op="lte", b1_value="6", b1_goto="q3")
    surveys.remove_question(db, user(OPS), sid, "q3")
    with pytest.raises(Invalid, match="Fix these before publishing"):
        surveys.publish(db, user(OPS), sid)


# ---- anonymity ------------------------------------------------------------------------------------------------

def test_fully_anonymous_responses_keep_nothing_that_links_them(db, env, user):
    sid = _sid(db)
    _settings(db, user, sid, anonymity="anonymous")
    surveys.publish(db, user(OPS), sid)
    out = _send(db, env, user, sid)
    tok = _tokens(db, out["_id"])[0]
    dist, _ = survey_responses.open_link(db, tok)
    r = survey_responses.submit(db, tok, {"a_q1": "4", "a_q2": "Slow support"})
    assert r["account_id"] is r["contact_id"] is r["distribution_id"] is r["send_id"] is r["execution_id"] is None
    assert (r["submitted_at"].hour, r["submitted_at"].minute, r["submitted_at"].second) == (0, 0, 0)
    d = db.survey_distributions.find_one({"_id": dist["_id"]})
    assert d["responded_at"] is None and d["responded_on"] is None
    assert (d["opened_at"].hour, d["opened_at"].minute, d["opened_at"].second) == (0, 0, 0)
    assert not db.audit_log.find_one({"record_id": r["_id"]})  # the audit time cannot point at the response
    assert db.audit_log.find_one({"action": "survey_response_received", "record_id": sid})
    detail = survey_sends.send_detail(db, env.grant(CSM), out["_id"])
    assert {x["shown_status"] for x in detail["distributions"]} <= {"delivered", "pending", "invited", "sent"}
    assert next(x for x in detail["distributions"] if x["_id"] == dist["_id"])["shown_status"] == "invited"
    rows = survey_analytics.responses(db, env.grant(LEADER), sid)
    assert survey_analytics.by_account(db, rows) == []  # never by account, segment or product


def test_small_groups_of_hidden_people_show_no_figures(db, env, user):
    sid = _sid(db)
    _settings(db, user, sid, anonymity="hide_person")
    surveys.publish(db, user(OPS), sid)
    out = _send(db, env, user, sid)
    toks = _tokens(db, out["_id"])
    for t in toks[:2]:
        survey_responses.submit(db, t, {"a_q1": "2"})
    g = survey_analytics.overview(db, env.grant(LEADER), sid)["accounts"]
    assert g[0]["suppressed"] and g[0]["metrics"] == {} and g[0]["negative"] is None
    survey_responses.submit(db, toks[2], {"a_q1": "10"})
    g = survey_analytics.overview(db, env.grant(LEADER), sid)["accounts"]
    assert not g[0].get("suppressed") and g[0]["metrics"]["nps"]["n"] == 3
    # a send of fewer than three invitations shows no response count at all
    ids = [d["_id"] for d in db.survey_distributions.find({"send_id": out["_id"]})][1:]
    db.survey_distributions.delete_many({"_id": {"$in": ids}})
    detail = survey_sends.send_detail(db, env.grant(CSM), out["_id"])
    assert detail["responded"] is None and detail["rate"] is None and detail["masked"]


# ---- distribution --------------------------------------------------------------------------------------------

def test_a_send_form_submitted_twice_makes_one_send(db, env, user):
    sid = _sid(db)
    key = survey_sends.new_request_key()
    first = _send(db, env, user, sid, key=key)
    again = _send(db, env, user, sid, key=key)
    assert again["_id"] == first["_id"] and again["repeated"]
    assert db.survey_sends.count_documents({"survey_id": sid}) == 1
    assert db.survey_distributions.count_documents({"send_id": first["_id"]}) == 3
    with pytest.raises(Invalid, match="expired"):
        _send(db, env, user, sid, key="x")


def test_playbook_and_scheduled_sends_are_idempotent(db, env, user):
    sid = _sid(db)
    a, _ = survey_sends.send_for_workflow(db, {"survey_id": sid}, ACC, {"kind": "automation"}, "auto:1")
    b, _ = survey_sends.send_for_workflow(db, {"survey_id": sid}, ACC, {"kind": "automation"}, "auto:1")
    assert a["_id"] == b["_id"] and db.survey_sends.count_documents({"source_key": "auto:1"}) == 1
    surveys.update_distribution(db, user(OPS), sid, {"elig_industry": ["Healthcare"], "every_days": "90",
                                                     "audience": "primary"}, ["primary", "all"])
    surveys.publish(db, user(OPS), sid)
    now = utcnow()
    eligible = db.crm_accounts.count_documents({"deleted": False, "record.account_type": "Customer",
                                                "record.industry": "Healthcare"})
    first = survey_sends.run_schedules(db, now)
    assert first["sent"] + first["skipped"] == eligible > 0
    assert survey_sends.run_schedules(db, now) == {"surveys": 1, "sent": 0, "skipped": 0}
    assert db.survey_sends.count_documents({"source.kind": "schedule"}) == eligible
    later = survey_sends.run_schedules(db, now + timedelta(days=90))  # the next cycle sends again
    assert later["sent"] + later["skipped"] == eligible


def test_eligibility_applies_to_every_channel(db, env, user):
    sid = _sid(db)
    surveys.update_distribution(db, user(OPS), sid, {"elig_industry": "Finance", "every_days": "0",
                                                     "audience": "primary"}, ["primary"])
    surveys.publish(db, user(OPS), sid)
    out = _send(db, env, user, sid)  # ACC is a Healthcare customer
    assert out["invited"] == 0 and "eligible audience" in out["skipped"][0]["reason"]
    with pytest.raises(Invalid, match="eligible audience"):
        survey_sends.create_link(db, user(CSM), env.grant(CSM), sid, "account", ACC)
    send, note = survey_sends.send_for_workflow(db, {"survey_id": sid}, ACC, {"kind": "playbook"}, "pb:1")
    assert send["invited"] == 0 and "eligible audience" in note
    now = utcnow()
    db.survey_placements.insert_one({"_id": "spl_t", "app_id": "sap_t", "context": "home", "active": True,
                                     "survey_id": sid, "conditions": None, "created_at": now})
    contact = next(c for c in survey_sends.contacts_for(db, ACC, "all"))
    ask = {"account_id": ACC, "contact_id": contact["id"], "context": "home"}
    assert survey_inapp.request_survey(db, {"_id": "sap_t"}, ask, now) == {"survey": None}
    with pytest.raises(Invalid):
        survey_logic.check_eligibility({"filters": {"annual_revenue": ["1"]}})


# ---- library and templates -----------------------------------------------------------------------------------

def test_the_question_library_copies_questions_into_drafts(db, user):
    assert survey_questions.ensure_starters(db) == len(survey_questions.STARTERS)
    assert survey_questions.ensure_starters(db) == 0
    with pytest.raises(Forbidden):
        survey_questions.create(db, user(CSM), {"kind": "text", "text": "Anything else?"})
    assert db.audit_log.find_one({"action": "permission_denied", "object": "survey_question"})
    with pytest.raises(Invalid, match="looks like it contains"):
        survey_questions.create(db, user(OPS), {"kind": "text", "text": "Email us at pat@example.com"})
    qid = survey_questions.create(db, user(OPS), {"kind": "single", "text": "Which plan are you on?",
                                                  "options": "Starter\nGrowth\nEnterprise", "tags": "plans, sizing"})
    sid = _sid(db)
    key = survey_questions.add_to_survey(db, user(OPS), sid, qid)
    added = next(q for q in surveys.get(db, sid)["draft"]["questions"] if q["key"] == key)
    assert added["options"] == ["Starter", "Growth", "Enterprise"] and added["library_id"] == qid
    survey_questions.update(db, user(OPS), qid, {"text": "Which plan?", "options": "A\nB", "version": 1})
    added = next(q for q in surveys.get(db, sid)["draft"]["questions"] if q["key"] == key)
    assert added["text"] == "Which plan are you on?"  # the survey keeps its copy
    with pytest.raises(Invalid, match="Someone else"):
        survey_questions.update(db, user(OPS), qid, {"text": "Stale", "options": "A\nB", "version": 1})
    nps = db.survey_questions.find_one({"starter_key": "nps"})["_id"]
    with pytest.raises(Invalid, match="measuring question"):  # it already measures NPS
        survey_questions.add_to_survey(db, user(OPS), sid, nps)
    survey_questions.set_archived(db, user(OPS), qid, True)
    with pytest.raises(Invalid, match="Choose a question"):
        survey_questions.add_to_survey(db, user(OPS), sid, qid)
    assert {e["action"] for e in db.audit_log.find({"object": "survey_question"})} >= {
        "survey_question_created", "survey_question_updated", "survey_question_used", "survey_question_archived"}


def test_a_survey_can_start_from_a_template(db, user):
    tpl = _sid(db, "onboarding")
    before = copy.deepcopy(surveys.get(db, tpl))
    new = surveys.create_from_template(db, user(OPS), {"template": tpl, "name": "Onboarding, EMEA"})
    s = surveys.get(db, new)
    assert s["status"] == "draft" and s["type"] == "onboarding" and s["library_key"] is None
    assert [q["text"] for q in s["draft"]["questions"]] == [q["text"] for q in surveys.current(db, tpl)["questions"]]
    assert surveys.get(db, tpl) == before
    with pytest.raises(Invalid, match="Choose a template"):
        surveys.create_from_template(db, user(OPS), {"template": new, "name": "From a draft"})


# ---- branding and the sender model ---------------------------------------------------------------------------

BRAND = {"display_name": "Example Health", "theme": "ocean", "footer": "Example Health, synthetic",
         "privacy_url": "https://privacy.example.com/surveys", "intro": "", "thanks": "Thanks from us.",
         "sender_name": "Example Health CS", "reply_to": "cs@example.com"}


def _publish_branding(db, user, env, payload):
    lifecycle.save_draft(db, user(OPS), survey_branding.CONFIG_KEY, payload=payload)
    lifecycle.test(db, user(OPS), survey_branding.CONFIG_KEY, env.grant(OPS))
    return lifecycle.publish(db, user(OPS), survey_branding.CONFIG_KEY)


def test_branding_is_published_through_the_lifecycle_and_signs_survey_email(db, env, user, client_for):
    sid = _sid(db)
    _publish_branding(db, user, env, BRAND)
    out = _send(db, env, user, sid)
    msg = db.survey_messages.find_one({"send_id": out["_id"]})
    assert (msg["from_name"], msg["reply_to"]) == ("Example Health CS", "cs@example.com")
    sent = []

    class FakeSMTP:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            pass

        def login(self, u, p):
            pass

        def send_message(self, em):
            sent.append(em)

    smtp = survey_mail.SmtpSender("smtp.example.com", 587, "u", "p", "surveys@platform.example.com",
                                  smtp_class=FakeSMTP)
    smtp.send(survey_mail.Message("pat@example.com", "Hi", "Body", "m1", msg["from_name"], msg["reply_to"]))
    assert sent[0]["From"] == "Example Health CS <surveys@platform.example.com>" and sent[0]["Reply-To"] == \
        "cs@example.com"
    page = client_for(None).get("/s/" + _tokens(db, out["_id"])[0])
    assert "Example Health" in page.text and "theme-ocean" in page.text and "Privacy notice" in page.text
    for bad, field in (({"privacy_url": "http://x.example.com"}, "privacy_url"),
                       ({"reply_to": "a@example.com, b@example.com"}, "reply_to"),
                       ({"sender_name": "Ops\r\nBcc: x@example.com"}, "sender_name"),
                       ({"theme": "#ff0000"}, "theme"), ({"footer": "Call 555-123-4567"}, "footer")):
        errors, _ = survey_branding.validate({**BRAND, **bad})
        assert any(e["field"] == field for e in errors), bad


# ---- regions --------------------------------------------------------------------------------------------------

@pytest.fixture
def two_regions(platform):
    from csp.tenancy import dev
    from csp.tenancy.provisioning import provision
    t = provision(platform, "Two Region Surveys", regions=["us-east-1", "eu-west-1"], home_region="us-east-1",
                  crm={"mode": "fake", "fixture": "default"}, synthetic=True, starter=False)
    home = platform.context_for_background(t["_id"]).db
    seed.run(home, force=True)
    dev.seed_members(platform, t["_id"], home)
    eu = platform.provider.replica_database(platform.control.tenant(t["_id"]), "eu-west-1")
    return t["_id"], home, eu


def _ops():
    return CurrentUser(id=OPS, name="Ops", email="tessa.wright@example.com", role="cs_ops")


def test_surveys_change_only_in_the_home_region_and_reach_every_region(platform, two_regions):
    tid, home, eu = two_regions
    assert eu.surveys.count_documents({}) == 0  # starters are installed in the home region only
    out = fanout.deliver_surveys(platform, tid)
    assert out["failed"] == 0 and out["delivered"] == home.surveys.count_documents({})
    sid = _sid(home)
    copy_ = surveys.get(eu, sid)
    assert copy_["current_version_id"] == surveys.get(home, sid)["current_version_id"] and copy_["replica"]
    assert surveys.version(eu, sid, 1) == surveys.version(home, sid, 1)
    assert fanout.deliver_surveys(platform, tid) == {"delivered": 0, "pending": 0, "failed": 0}
    for change in (lambda: surveys.publish(eu, _ops(), sid),
                   lambda: surveys.create(eu, _ops(), {"name": "EU only", "type": "csat"}),
                   lambda: survey_questions.add_to_survey(eu, _ops(), sid, "sq_x")):
        with pytest.raises(Invalid, match="home region"):
            change()
    # a link answered in the EU on version 1 closes when the home region retires version 1
    v1 = surveys.version(eu, sid, 1)
    now = utcnow()
    dist = survey_sends._distribution(eu, v1, None, "link", "account", ACC, None, now + timedelta(days=7), None,
                                      {"kind": "manual"}, now, 5)
    eu.survey_distributions.update_one({"_id": dist["_id"]}, {"$set": {"status": "sent"}})
    tok = survey_sends.new_token(eu, dist["_id"], now)
    survey_responses.open_link(eu, tok)
    d = home.surveys.find_one({"_id": sid})["draft"]
    surveys.update_settings(home, _ops(), sid, {**d, "reminder_days": "3", "expires_after_days": "14",
                                                "intro": "Version two"})
    surveys.publish(home, _ops(), sid)
    surveys.retire_version(home, _ops(), sid, 1)
    survey_responses.open_link(eu, tok)  # not delivered yet: the EU still takes it
    fanout.deliver_surveys(platform, tid)
    assert surveys.get(eu, sid)["current_version"] == 2 and surveys.retired(surveys.get(eu, sid)) == {1}
    with pytest.raises(survey_responses.Closed):
        survey_responses.open_link(eu, tok)
    assert surveys.close_retired(eu) == 1  # the hourly job closes it for good


def test_survey_fan_out_ends_on_the_latest_change_and_reports_conflicts(platform, two_regions):
    tid, home, eu = two_regions
    fanout.deliver_surveys(platform, tid)
    sid = _sid(home)
    surveys.set_archived(home, _ops(), sid, True)
    fanout.deliver_surveys(platform, tid)
    assert surveys.get(eu, sid)["status"] == "archived"
    older = home.survey_publications.find_one({"survey_id": sid, "version_id": {"$ne": None}})
    home.survey_publications.update_one({"_id": older["_id"]}, {"$set": {"done": False, "delivered": {}}})
    fanout.deliver_surveys(platform, tid)  # an older change delivered late does not undo the newer one
    assert surveys.get(eu, sid)["status"] == "archived"
    other = _sid(home, "csat")
    vid = surveys.get(home, other)["current_version_id"]
    eu.survey_versions.update_one({"_id": vid}, {"$set": {"checksum": "tampered"}})
    home.survey_publications.update_one({"survey_id": other, "version_id": vid},
                                        {"$set": {"done": False, "delivered": {}}})
    out = fanout.deliver_surveys(platform, tid)
    assert out["failed"] == 1 and fanout.survey_pending(home, other)


# ---- pages ----------------------------------------------------------------------------------------------------

def test_the_studio_pages(db, client_for, user):
    ops = client_for(OPS)
    for view, text in (("library", "Question library"), ("branding", "Branding and sender"),
                       ("surveys", "New survey from a template")):
        r = ops.get(f"/surveys?view={view}")
        assert r.status_code == 200 and text in r.text, view
    assert db.survey_questions.count_documents({}) == len(survey_questions.STARTERS)  # added on first visit
    sid = _sid(db)
    page = ops.get(f"/surveys/{sid}")
    assert "Branching: after this question" in page.text and "Who it may reach" in page.text
    _question(db, user, sid, "q1", b1_op="lte", b1_value="6", b1_goto="q3")
    prev = ops.get(f"/surveys/{sid}/preview?device=mobile")
    assert prev.status_code == 200 and "preview-mobile" in prev.text and "data-rules=" in prev.text
    assert "/static/survey.js" in prev.text and ops.get("/static/survey.js").status_code == 200
    tok = csrf_of(ops, "/surveys?view=library")
    r = ops.post("/surveys/library", data={"csrf_token": tok, "kind": "text", "text": "What else?"},
                 follow_redirects=False)
    assert r.status_code == 303 and db.survey_questions.find_one({"text": "What else?"})
    csm = client_for(CSM)
    r = csm.post("/surveys/library", data={"csrf_token": csrf_of(csm, "/surveys"), "kind": "text", "text": "No"})
    assert r.status_code == 403
    assert ops.get("/config/survey_branding").status_code == 200


def test_the_send_form_is_idempotent_and_links_post_back_to_their_own_path(db, client_for, tenant_id):
    sid = _sid(db)
    csm = client_for(CSM)
    form = csm.get(f"/surveys/{sid}/send?account={ACC}").text
    key = re.search(r'name="request_key" value="([^"]+)"', form).group(1)
    data = {"csrf_token": csrf_of(csm, f"/surveys/{sid}/send"), "account_ids": ACC, "audience": "all",
            "request_key": key}
    csm.post(f"/surveys/{sid}/send/email", data=data)
    r = csm.post(f"/surveys/{sid}/send/email", data=data)
    assert "already sent" in r.text and db.survey_sends.count_documents({"survey_id": sid}) == 1
    tok = _token(db.survey_messages.find_one({"kind": "invite"})["link"])
    anon = client_for(None)
    page = anon.get(f"/t/{tenant_id}/s/{tok}")
    form_tag = re.search(r"<form method=\"post\"[^>]*data-survey-form", page.text).group(0)
    assert "action=" not in form_tag  # the form posts back to the path it came from, tenant path included
    r = anon.post(f"/t/{tenant_id}/s/{tok}", data={"a_q1": "8"})
    assert r.status_code == 200 and db.survey_responses.count_documents({}) == 1


# ---- tenants and schema ---------------------------------------------------------------------------------------

def test_another_tenant_sees_none_of_this_tenants_studio(platform, db, env, user):
    other = make_tenant(platform, "Other Tenant")
    survey_questions.create(db, user(OPS), {"kind": "text", "text": "Only here?"})
    _publish_branding(db, user, env, BRAND)
    assert not other.survey_questions.find_one({"text": "Only here?"})
    assert survey_branding.active(other)[0]["display_name"] == ""
    assert surveys.get(other, _sid(db)) is None
    assert not other.survey_publications.find_one({"survey_id": _sid(db)})


def test_schema_step_7_is_registered_and_marks_the_home_region(db):
    steps = {s.number: s.name for s in migrations.STEPS}
    assert steps[7] == "survey_studio" and migrations.version(db) >= 7
    marker = db.meta.find_one({"_id": "tenant"})
    assert marker["home_region"] == marker["region"] and surveys.is_home(db)
    assert new_id("sq").startswith("sq_")



def test_a_region_provisioned_before_phase_6_learns_its_home_from_the_schema_runner(platform, two_regions):
    tid, home, eu = two_regions
    eu.meta.update_one({"_id": "tenant"}, {"$unset": {"home_region": 1}})
    assert surveys.is_home(eu)  # an old marker reads as home until the runner fills it in
    assert migrations.mark_home_region(eu, "us-east-1") and not migrations.mark_home_region(eu, "eu-west-1")
    assert not surveys.is_home(eu) and surveys.is_home(home)
