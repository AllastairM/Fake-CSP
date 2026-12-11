"""Guide Phase 9: survey types, the question builder, immutable versions, scoring and the analytics formulas
(docs/phase-9/SURVEY_RULES.md has the same worked cases)."""
import pytest

from csp.security import Forbidden
from csp.services import Invalid, survey_analytics, survey_library, surveys


def _sid(db, key):
    return db.surveys.find_one({"library_key": key})["_id"]


# ---- library, types and the builder ------------------------------------------------------------------------

def test_starter_surveys_are_installed_published_and_idempotent(db):
    rows = {s["library_key"]: s for s in db.surveys.find({"library_key": {"$ne": None}})}
    assert set(rows) == {"relationship_nps", "product_nps", "csat", "ces", "onboarding", "post_support_csat", "renewal"}
    for s in rows.values():
        assert s["status"] == "published" and s["current_version"] == 1 and surveys.problems(s) == []
    assert {surveys.version(db, s["_id"], 1)["metric"] for s in rows.values()} == {"nps", "csat", "ces"}
    assert survey_library.ensure(db) == 0
    # playbook steps saved before Phase 9 name surveys; the names still resolve
    assert surveys.resolve(db, {"survey": "Relationship NPS"})["library_key"] == "relationship_nps"
    assert surveys.resolve(db, {"survey": "Onboarding"})["library_key"] == "onboarding"


@pytest.mark.parametrize("type_,metric,scale", [("nps", "nps", (0, 10)), ("csat", "csat", (1, 5)), ("ces", "ces", (1, 7)),
                                               ("relationship", "nps", (0, 10)), ("onboarding", "csat", (1, 5)),
                                               ("post_support", "csat", (1, 5)), ("renewal", "nps", (0, 10))])
def test_each_type_starts_with_its_metric_question(type_, metric, scale):
    d = surveys.blank_draft(type_)
    q = surveys.primary(d)
    assert d["metric"] == metric and q["required"] and (q["scale"]["min"], q["scale"]["max"]) == scale


def test_custom_survey_has_no_score_and_needs_a_question(db, user):
    ops = user("csu_ops1")
    sid = surveys.create(db, ops, {"name": "Roadmap input", "type": "custom"})
    s = surveys.get(db, sid)
    assert s["draft"]["metric"] == "none" and [q["kind"] for q in s["draft"]["questions"]] == ["text"]
    surveys.remove_question(db, ops, sid, "q1")
    assert "Add at least one question." in surveys.problems(surveys.get(db, sid))
    surveys.add_question(db, ops, sid, "multiple")
    assert surveys.problems(surveys.get(db, sid)) == []


def test_builder_questions_order_required_and_validation(db, user):
    ops = user("csu_ops1")
    sid = surveys.create(db, ops, {"name": "Quarterly pulse", "type": "nps", "description": "Internal"})
    k1 = surveys.add_question(db, ops, sid, "single")
    s = surveys.get(db, sid)
    with pytest.raises(Invalid, match="2 to 10 options"):
        surveys.update_question(db, ops, sid, k1, {"version": s["version"], "text": "Which area?", "options": "Only one"})
    surveys.update_question(db, ops, sid, k1, {"version": s["version"], "text": "Which area?",
                                              "options": "Support\nProduct\nBilling\nSupport", "required": "1"})
    q = next(q for q in surveys.get(db, sid)["draft"]["questions"] if q["key"] == k1)
    assert q["options"] == ["Support", "Product", "Billing"] and q["required"]
    k2 = surveys.add_question(db, ops, sid, "text")
    surveys.move_question(db, ops, sid, k2, "up")
    assert [q["key"] for q in surveys.get(db, sid)["draft"]["questions"]] == ["q1", "q2", k2, k1]
    primary = surveys.primary(surveys.get(db, sid)["draft"])
    with pytest.raises(Invalid, match="cannot be removed"):
        surveys.remove_question(db, ops, sid, primary["key"])
    # the metric fixes the primary scale: only its labels change, and it stays required
    surveys.update_question(db, ops, sid, primary["key"], {"text": "Recommend us?", "scale_min": "1", "scale_max": "3",
                                                            "scale_low": "No way", "scale_high": "Definitely"})
    p = surveys.primary(surveys.get(db, sid)["draft"])
    assert (p["scale"]["min"], p["scale"]["max"], p["scale"]["low"], p["required"]) == (0, 10, "No way", True)
    surveys.remove_question(db, ops, sid, k2)
    assert len(surveys.get(db, sid)["draft"]["questions"]) == 3


def test_settings_validate_expiry_reminders_and_placeholders(db, user):
    ops = user("csu_ops1")
    sid = surveys.create(db, ops, {"name": "Effort check", "type": "ces"})
    base = {"anonymity": "hide_person", "expires_after_days": "10", "reminder_days": "3, 7",
            "email_subject": "{survey_name}", "email_body": "Hi {first_name}: {link}", "intro": "", "thanks": ""}
    surveys.update_settings(db, ops, sid, base)
    d = surveys.get(db, sid)["draft"]
    assert d["reminder_days"] == [3, 7] and d["anonymity"] == "hide_person" and d["thanks"]
    for bad, msg in [({"reminder_days": "3, 12"}, "before the expiry"), ({"expires_after_days": "120"}, "1 to 90"),
                     ({"email_body": "No link here"}, "must include {link}"),
                     ({"email_subject": "{password}"}, "unknown placeholders"), ({"anonymity": "secret"}, "attributed"),
                     ({"reminder_days": "1,2,3,4"}, "up to 3")]:
        with pytest.raises(Invalid, match=msg):
            surveys.update_settings(db, ops, sid, {**base, **bad})


def test_only_cs_ops_and_leaders_edit_surveys(db, user):
    with pytest.raises(Forbidden):
        surveys.create(db, user("csu_csm1"), {"name": "Mine", "type": "nps"})
    sid = _sid(db, "csat")
    with pytest.raises(Forbidden):
        surveys.add_question(db, user("csu_csm5"), sid, "text")
    assert db.audit_log.count_documents({"action": "permission_denied", "object": "survey_template"}) == 2
    surveys.add_question(db, user("csu_vpcx"), sid, "text")  # CS leader


def test_published_versions_are_immutable_and_stale_edits_refused(db, user):
    ops = user("csu_ops1")
    sid = _sid(db, "relationship_nps")
    v1 = surveys.version(db, sid, 1)
    s = surveys.get(db, sid)
    with pytest.raises(Invalid, match="Nothing has changed"):
        surveys.publish(db, ops, sid)
    k = surveys.add_question(db, ops, sid, "text", s["version"])
    with pytest.raises(Invalid, match="Someone else changed"):
        surveys.add_question(db, ops, sid, "text", s["version"])  # the version moved on
    assert surveys.publish(db, ops, sid) == 2
    assert surveys.version(db, sid, 1) == v1
    assert k in {q["key"] for q in surveys.version(db, sid, 2)["questions"]}
    assert k not in {q["key"] for q in v1["questions"]}
    assert surveys.current(db, sid)["version"] == 2
    with pytest.raises(Invalid, match="type of a published survey"):
        surveys.update_details(db, ops, sid, {"name": "Relationship NPS", "type": "csat"})


def test_archived_surveys_cannot_be_sent_and_duplicates_are_drafts(db, user):
    ops = user("csu_ops1")
    sid = _sid(db, "ces")
    copy_id = surveys.duplicate(db, ops, sid)
    assert surveys.get(db, copy_id)["status"] == "draft" and surveys.get(db, copy_id)["name"].endswith("(copy)")
    surveys.set_archived(db, ops, sid, True)
    assert surveys.current(db, sid) is None and sid not in {s["_id"] for s in surveys.sendable(db)}
    surveys.set_archived(db, ops, sid, False)
    assert surveys.current(db, sid)["version"] == 1


# ---- scoring -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("metric,score,cat", [
    ("nps", 10, "Promoter"), ("nps", 9, "Promoter"), ("nps", 8, "Passive"), ("nps", 7, "Passive"), ("nps", 6, "Detractor"),
    ("nps", 0, "Detractor"), ("csat", 5, "Satisfied"), ("csat", 4, "Satisfied"), ("csat", 3, "Neutral"),
    ("csat", 2, "Dissatisfied"), ("csat", 1, "Dissatisfied"), ("ces", 7, "Easy"), ("ces", 5, "Easy"), ("ces", 4, "Neutral"),
    ("ces", 3, "Difficult"), ("ces", 1, "Difficult"), ("none", 5, None), ("nps", None, None)])
def test_categories(metric, score, cat):
    assert surveys.category(metric, score) == cat


def test_nps_formula_worked_cases():
    # 10 responses: 5 promoters, 3 passives, 2 detractors -> 50% - 20% = +30
    s = survey_analytics.metric_summary("nps", [10, 9, 9, 10, 9, 8, 7, 7, 6, 3])
    assert s["value"] == 30 and s["display"] == "+30" and s["counts"] == {"Promoter": 5, "Passive": 3, "Detractor": 2}
    assert survey_analytics.metric_summary("nps", [0, 1, 2])["value"] == -100
    assert survey_analytics.metric_summary("nps", [7, 8])["display"] == "0"
    # 1 promoter, 2 detractors of 3 -> 33.3 - 66.7 = -33.3, rounded half to even -> -33
    assert survey_analytics.metric_summary("nps", [9, 5, 6])["value"] == -33
    assert survey_analytics.metric_summary("nps", [])["value"] is None


def test_csat_and_ces_formula_worked_cases():
    c = survey_analytics.metric_summary("csat", [5, 4, 4, 3, 1, 2, 5, 5])  # 5 of 8 satisfied
    assert c["value"] == 62.5 and c["average"] == 3.62 and c["display"] == "62.5% satisfied"
    e = survey_analytics.metric_summary("ces", [7, 6, 5, 4, 2, 1])
    assert e["value"] == 4.17 and e["easy_pct"] == 50.0 and e["counts"]["Difficult"] == 2
