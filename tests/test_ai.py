"""Guide Phase 6: the AI service's policy step, region and approval checks, output validation, the built-in
provider and the metadata-only request log. No database or web app except for `process`."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import mongomock
import pytest

from csp.services import ai, sensitive
from csp.services.ai import COMMERCIAL, CONTACT, CS_INTERNAL, INTERNAL, Document, Fact, Ref

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
SETTINGS = {"enabled": True, "regions_enabled": ["us-east-1", "eu-west-1"], "sources": {"activities": True},
            "send_cs_internal": True, "send_commercial_banded": True, "period_days": 90,
            "topics": {"renewal_objection": {"label": "Renewal objections", "keywords": ["too expensive"],
                                             "active": True},
                       "satisfaction": {"label": "Satisfaction", "keywords": ["happy"], "active": False}}}


def _ref(i="acc_1"):
    return Ref("crm_accounts", i, NOW)


def _facts():
    return [Fact("health_status", "Health", "At Risk", _ref()),
            Fact("arr", "ARR", 182_500.0, _ref(), COMMERCIAL, band="100k to 250k"),
            Fact("billing_status", "Billing", "Current", _ref(), COMMERCIAL, band=None),
            Fact("champion", "Champion", "Dana Example", _ref(), CONTACT)]


def _doc(i, text):
    return Document(Ref("activities", i, NOW), "meeting", text, NOW)


def test_commercial_values_go_only_as_bands_and_contacts_never():
    p = ai.prepare("acc_1", "us-east-1", _facts(), [], SETTINGS)
    assert p.request.facts["arr"] == {"value": "100k to 250k", "ref": "fact:arr"}
    assert "182500" not in json.dumps(p.request.facts) and "Dana" not in json.dumps(p.request.facts)
    assert set(p.withheld_facts) == {"billing_status", "champion"}  # no band, and contact identity
    assert p.classes_sent == ["COMMERCIAL_BANDED", "INTERNAL"]
    off = ai.prepare("acc_1", "us-east-1", _facts(), [], {**SETTINGS, "send_commercial_banded": False})
    assert "arr" not in off.request.facts and "COMMERCIAL_BANDED" not in off.classes_sent


def test_cs_internal_notes_need_approval_and_the_source_switch():
    docs = [_doc("act_1", "Customer is happy with the rollout.")]
    assert ai.prepare("a", "us-east-1", [], docs, SETTINGS).request.documents[0]["ref"] == "activities:act_1"
    p = ai.prepare("a", "us-east-1", [], docs, {**SETTINGS, "send_cs_internal": False})
    assert not p.request.documents and p.excluded[0]["reason"] == "Class not approved for AI processing"
    p = ai.prepare("a", "us-east-1", [], docs, {**SETTINGS, "sources": {"activities": False}})
    assert not p.request.documents and "not an approved AI source" in p.excluded[0]["reason"]


@pytest.mark.parametrize("text,label", [
    ("Nurse mentioned patient ID SYN-48213 during the visit.", "health_information"),
    ("They shared MRN 00123 by mistake.", "health_information"),
    ("SSN 123-45-6789 was in the attachment.", "government_id"),
    ("Email dana@example.com for access.", "contact_details"),
    ("Call +1 (555) 010-2030 tomorrow.", "contact_details"),
    ("Card 4111 1111 1111 1111 was on file.", "payment_details"),
])
def test_screening_leaves_out_sensitive_text_entirely(text, label):
    assert label in sensitive.scan(text)
    p = ai.prepare("a", "us-east-1", [], [_doc("act_x", text), _doc("act_ok", "Quarterly review went well.")], SETTINGS)
    assert [d["ref"] for d in p.request.documents] == ["activities:act_ok"]
    assert p.excluded[0]["ref"] == "activities:act_x" and p.excluded[0]["reason"].startswith("Left out: ")
    assert text not in json.dumps(p.request.documents, default=str)


def test_ordinary_notes_pass_screening():
    assert sensitive.scan("Discussed the audit export and the renewal timeline for Q3 2027.") == []


def test_inactive_topics_are_not_sent():
    assert list(ai.prepare("a", "us-east-1", [], [], SETTINGS).request.topics) == ["renewal_objection"]


class _External:
    name, version, regions, external = "external-llm", "1", ("us-east-1",), True

    def analyze(self, req):
        return {}


def test_processing_needs_a_provider_the_switch_the_region_and_approval():
    local = ai.LocalRulesProvider()
    ai.check_available(SETTINGS, local, "eu-west-1")
    with pytest.raises(ai.AIUnavailable, match="AI_PROVIDER=off"):
        ai.check_available(SETTINGS, None, "us-east-1")
    with pytest.raises(ai.AIUnavailable, match="switched off"):
        ai.check_available({**SETTINGS, "enabled": False}, local, "us-east-1")
    with pytest.raises(ai.AIUnavailable, match="eu-west-1"):
        ai.check_available({**SETTINGS, "regions_enabled": ["us-east-1"]}, local, "eu-west-1")
    with pytest.raises(ai.AIUnavailable, match="unknown region"):
        ai.check_available(SETTINGS, local, None)
    with pytest.raises(ai.AIUnavailable, match="no processing in eu-west-1"):
        ai.check_available(SETTINGS, _External(), "eu-west-1")
    with pytest.raises(ai.AIUnavailable, match="not been approved"):
        ai.check_available(SETTINGS, _External(), "us-east-1")
    ai.check_available({**SETTINGS, "external_approved": True}, _External(), "us-east-1")


def test_provider_names_are_limited_to_approved_ones():
    assert isinstance(ai.provider_for("local"), ai.LocalRulesProvider) and ai.provider_for("off") is None
    with pytest.raises(ValueError):
        ai.provider_for("some-cloud-llm")


def test_validation_drops_uncited_items_and_unknown_labels():
    req = ai.prepare("a", "us-east-1", _facts(), [_doc("act_1", "Fine.")], SETTINGS).request
    out = ai.validate({"documents": [{"ref": "activities:act_1", "sentiment": "ecstatic"},
                                     {"ref": "activities:act_9", "sentiment": "positive"}],
                       "topics": [{"key": "made_up", "label": "X", "evidence": [{"ref": "activities:act_1"}]},
                                  {"key": "renewal_objection", "label": "R", "evidence": [{"ref": "elsewhere"}]}],
                       "signals": [{"text": "Invented", "refs": ["crm_accounts:other"]},
                                   {"text": "Cited", "refs": ["fact:arr", "nowhere"]}],
                       "summary": [{"key": "status", "title": "Status", "items": [{"text": "No source", "refs": []}]}]},
                      req)
    assert out["documents"] == [] and out["topics"] == []
    assert out["signals"] == [{"text": "Cited", "refs": ["fact:arr"]}]
    assert out["summary"][0]["items"] == []


def _analyze(texts, facts=None):
    docs = [_doc(f"act_{i}", t) for i, t in enumerate(texts)]
    req = ai.prepare("acc_1", "us-east-1", facts or [], docs, SETTINGS).request
    return ai.validate(ai.LocalRulesProvider().analyze(req), req)


@pytest.mark.parametrize("text,expected", [
    ("The team is happy and the rollout was a success.", "positive"),
    ("They are frustrated: the export still fails and the issue is unresolved.", "negative"),
    ("No issues raised; reviewed the training plan.", "neutral"),  # a negated complaint is not praise
    ("They are not happy with the new release.", "negative"),
    ("Reviewed the agenda for next month.", "neutral"),
])
def test_sentiment_reads_negation(text, expected):
    assert _analyze([text])["documents"][0]["sentiment"] == expected


def test_the_local_provider_is_deterministic_and_cites_everything():
    texts = ["Finance said it is too expensive. Their goal is to cut audit time by half.",
             "The champion is happy with the dashboards."]
    facts = [Fact("health_status", "Health", "At Risk", _ref()), Fact("open_alerts", "Alerts", 2, _ref()),
             Fact("days_to_renewal", "Renewal", 60, _ref(), COMMERCIAL, band="within 90 days")]
    a, b = _analyze(texts, facts), _analyze(texts, facts)
    assert a == b
    assert [t["key"] for t in a["topics"]] == ["renewal_objection"]
    assert a["topics"][0]["evidence"][0]["snippet"].startswith("Finance said it is too expensive")
    kinds = {(s["kind"], s["direction"]) for s in a["signals"]}
    assert ("renewal", "risk") in kinds
    objectives = next(s for s in a["summary"] if s["key"] == "objectives")["items"]
    assert objectives[0]["text"].startswith("Their goal is to cut audit time")
    for section in a["summary"]:
        assert all(i["refs"] for i in section["items"])
    assert all(x["refs"] for x in a["signals"] + a["actions"])


def test_overall_sentiment_is_the_majority():
    assert ai.overall_sentiment([]) is None
    assert ai.overall_sentiment(["positive", "negative", "positive"]) == "positive"
    assert ai.overall_sentiment(["positive", "negative"]) == "neutral"
    assert ai.overall_sentiment(["neutral"]) == "neutral"


def test_the_request_log_holds_metadata_only():
    db = mongomock.MongoClient(tz_aware=True)["ai_test"]
    text = "Customer is frustrated with the export and says it is too expensive."
    prepared = ai.prepare("acc_1", "eu-west-1", _facts(), [_doc("act_1", text), _doc("act_2", "SYN-48213 seen")],
                          SETTINGS)
    ai.process(db, ai.LocalRulesProvider(), prepared, NOW)
    log = db.ai_requests.find_one()
    assert log["status"] == "ok" and log["region"] == "eu-west-1" and log["external"] is False
    assert log["field_classes_sent"] == ["COMMERCIAL_BANDED", "CS_INTERNAL", "INTERNAL"]
    assert (log["documents_sent"], log["documents_excluded"]) == (1, 1)
    dumped = json.dumps(log, default=str)
    for leaked in ("frustrated", "too expensive", "SYN-48213", "100k to 250k", "At Risk"):
        assert leaked not in dumped


class _Broken:
    name, version, regions, external = "broken", "0", ("us-east-1",), False

    def analyze(self, req):
        raise RuntimeError("model crashed: " + req.documents[0]["text"])


def test_a_provider_failure_is_logged_without_its_message():
    db = mongomock.MongoClient(tz_aware=True)["ai_test"]
    prepared = ai.prepare("acc_1", "us-east-1", [], [_doc("act_1", "secret-ish note text")], SETTINGS)
    with pytest.raises(RuntimeError):
        ai.process(db, _Broken(), prepared, NOW)
    log = db.ai_requests.find_one()
    assert log["status"] == "failed" and log["error"] == "RuntimeError"
    assert "secret-ish" not in json.dumps(log, default=str)


def test_classes_are_constants():
    assert {INTERNAL, CS_INTERNAL, COMMERCIAL, CONTACT} == {"INTERNAL", "CS_INTERNAL", "COMMERCIAL", "CONTACT"}
