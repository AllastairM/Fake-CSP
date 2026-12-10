"""Guide Phase 5: the scoring engine is pure and deterministic. Every expected number here is
worked out by hand from the documented scale (health_engine module docstring)."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

from csp.services.health_engine import Input, changes, evaluate, factors, matches, round_half_up, status_for, validate
from csp.services.health_models import default_spec
from csp.services.health_signals import SIGNALS

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
FRESH = NOW - timedelta(days=1)
TH = {"Healthy": 80, "Monitor": 60, "At Risk": 40}


def _rule(op, value, score, value2=None):
    return {"op": op, "value": value, "value2": value2, "score": score}


def spec(mode="exclude_and_reweight", min_cov=0):
    """Adoption 60% (active users 1, features 1) and Support 40% (escalations 1)."""
    return {"categories": [
        {"key": "adoption", "name": "Adoption", "weight": 60, "active": True, "criteria": [
            {"key": "users", "name": "Users", "signal": "active_user_pct", "weight": 1, "critical": True,
             "rules": [_rule("gte", 60, 100), _rule("gte", 30, 50)], "else_score": 0},
            {"key": "features", "name": "Features", "signal": "feature_adoption_pct", "weight": 1, "critical": False,
             "rules": [_rule("gte", 50, 100)], "else_score": 50}]},
        {"key": "support", "name": "Support", "weight": 40, "active": True, "criteria": [
            {"key": "esc", "name": "Escalations", "signal": "escalations_open", "weight": 1, "critical": False,
             "rules": [_rule("eq", 0, 100), _rule("between", 1, 20, 2)], "else_score": 0}]}],
        "thresholds": dict(TH), "missing_data": mode, "last_known_max_days": 30, "stale_after_days": 7,
        "min_coverage_pct": min_cov}


def inputs(users=70, features=10, esc=1, as_of=FRESH):
    return {"active_user_pct": Input(users, as_of, "crm:usage_summary", "acc_1"),
            "feature_adoption_pct": Input(features, as_of, "crm:usage_summary", "acc_1"),
            "escalations_open": Input(esc, as_of, "crm:support_summary", "acc_1")}


# ---- calculation ---------------------------------------------------------------------------------

def test_weighted_score_by_hand():
    r = evaluate(spec(), inputs(), NOW, SIGNALS)
    # adoption = (100*1 + 50*1)/2 = 75 ; support = 20 (1 escalation, between 1 and 2)
    # overall = (75*60 + 20*40)/100 = 53 -> At Risk
    assert [c["score"] for c in r["categories"]] == [75, 20]
    assert (r["score"], r["status"], r["coverage_pct"], r["scored"]) == (53, "At Risk", 100, True)
    users = r["categories"][0]["criteria"][0]
    assert (users["value"], users["rule"], users["score"], users["source"]) == (70, "≥ 60%", 100, "crm:usage_summary")
    assert [c["points"] for c in r["categories"]] == [45.0, 8.0]  # points add up to the score


def test_same_inputs_give_the_same_result():
    a = evaluate(spec(), inputs(), NOW, SIGNALS)
    b = evaluate(copy.deepcopy(spec()), inputs(), NOW, SIGNALS)
    assert a == b


def test_first_matching_rule_wins_and_else_score_applies():
    r = evaluate(spec(), inputs(users=45, features=50, esc=5), NOW, SIGNALS)
    # users 45: first rule (>=60) fails, second (>=30) gives 50 ; features 50 -> 100 ; 5 escalations -> else 0
    assert [k["score"] for k in r["categories"][0]["criteria"]] == [50, 100]
    assert r["categories"][1]["criteria"][0]["rule"] == "no rule matched"
    assert r["score"] == 45  # (75*60 + 0*40)/100


def test_rounding_is_half_up_at_each_level():
    assert [round_half_up(x) for x in (62.5, 63.5, 0.5, 99.49)] == [63, 64, 1, 99]
    s = spec()
    s["categories"][0]["criteria"][1]["else_score"] = 25  # adoption (100 + 25)/2 = 62.5 -> 63
    r = evaluate(s, inputs(), NOW, SIGNALS)
    assert r["categories"][0]["score"] == 63
    assert r["score"] == 46  # (63*60 + 20*40)/100 = 45.8 -> 46


@pytest.mark.parametrize("score,status", [(100, "Healthy"), (80, "Healthy"), (79, "Monitor"), (60, "Monitor"),
                                          (59, "At Risk"), (40, "At Risk"), (39, "Critical"), (0, "Critical"),
                                          (None, None)])
def test_status_boundaries(score, status):
    assert status_for(score, TH) == status


def test_thresholds_are_configuration():
    assert status_for(53, {"Healthy": 90, "Monitor": 50, "At Risk": 20}) == "Monitor"


@pytest.mark.parametrize("rule,value,hit", [
    (_rule("lt", 5, 0), 4, True), (_rule("lt", 5, 0), 5, False), (_rule("lte", 5, 0), 5, True),
    (_rule("gt", 5, 0), 6, True), (_rule("gte", 5, 0), 5, True), (_rule("eq", 0, 0), 0, True),
    (_rule("ne", 0, 0), 0, False), (_rule("between", 1, 0, 3), 3, True), (_rule("between", 1, 0, 3), 3.5, False),
    (_rule("eq", "High", 0), "High", True), (_rule("ne", "High", 0), "Low", True),
    (_rule("in", ["Overdue", "Collections"], 0), "Collections", True), (_rule("in", ["Overdue"], 0), "Current", False),
    (_rule("is_true", None, 0), True, True), (_rule("is_false", None, 0), True, False),
    (_rule("eq", 1, 0), True, False),  # a yes/no value never matches a number rule
    (_rule("gte", 0, 0), "abc", False),
])
def test_operators(rule, value, hit):
    assert matches(rule, value) is hit


# ---- missing and stale data ------------------------------------------------------------------------

def test_exclude_and_reweight():
    r = evaluate(spec(), inputs(esc=None), NOW, SIGNALS)
    # support has no data: the score is adoption's alone, 75 -> Monitor; coverage 60%
    assert (r["score"], r["status"], r["coverage_pct"]) == (75, "Monitor", 60)
    assert r["categories"][1]["score"] is None and r["categories"][0]["effective_weight_pct"] == 100
    assert r["missing"] == [{"category": "support", "criterion": "esc", "signal": "escalations_open",
                             "problem": "missing", "critical": False, "covered_by": None}]


def test_reweight_inside_a_category():
    r = evaluate(spec(), inputs(features=None), NOW, SIGNALS)
    # adoption keeps only users (100); overall (100*60 + 20*40)/100 = 68 ; coverage 60*0.5 + 40 = 70
    assert (r["categories"][0]["score"], r["score"], r["coverage_pct"]) == (100, 68, 70)


def test_score_as_zero():
    r = evaluate(spec("score_as_zero"), inputs(esc=None), NOW, SIGNALS)
    # support scores 0: (75*60 + 0*40)/100 = 45 ; coverage still counts real data only
    assert (r["score"], r["status"], r["coverage_pct"]) == (45, "At Risk", 60)
    assert r["categories"][1]["criteria"][0]["rule"] == "missing: scored 0"


def test_use_last_known_within_its_age():
    last = {"escalations_open": Input(0, NOW - timedelta(days=20), "crm:support_summary", "acc_1")}
    r = evaluate(spec("use_last_known"), inputs(esc=None), NOW, SIGNALS, last)
    crit = r["categories"][1]["criteria"][0]
    assert (crit["value"], crit["score"], crit["note"]) == (0, 100, "last known value")
    assert r["score"] == 85  # (75*60 + 100*40)/100
    assert r["missing"][0]["covered_by"] == "last known value"


def test_use_last_known_too_old_counts_as_missing():
    last = {"escalations_open": Input(0, NOW - timedelta(days=31), "crm:support_summary", "acc_1")}
    r = evaluate(spec("use_last_known"), inputs(esc=None), NOW, SIGNALS, last)
    assert r["score"] == 75 and r["missing"][0]["covered_by"] is None


def test_stale_data_is_not_used():
    inp = inputs()
    inp["escalations_open"] = Input(0, NOW - timedelta(days=8), "crm:support_summary", "acc_1")
    r = evaluate(spec(), inp, NOW, SIGNALS)
    assert r["categories"][1]["criteria"][0]["problem"] == "stale"
    assert r["score"] == 75


def test_minimum_coverage_leaves_the_account_unscored():
    r = evaluate(spec(min_cov=61), inputs(esc=None), NOW, SIGNALS)
    assert (r["scored"], r["score"], r["status"], r["coverage_pct"]) == (False, None, None, 60)


def test_critical_input_is_flagged_when_missing():
    r = evaluate(spec(), inputs(users=None), NOW, SIGNALS)
    assert [m for m in r["missing"] if m["critical"]][0]["criterion"] == "users"


def test_nothing_at_all():
    r = evaluate(spec(), {}, NOW, SIGNALS)
    assert (r["scored"], r["score"], r["coverage_pct"]) == (False, None, 0)


# ---- explanation -----------------------------------------------------------------------------------

def test_factors_and_changes():
    r = evaluate(spec(), inputs(), NOW, SIGNALS)
    f = factors(r)
    assert [x["criterion"] for x in f] == ["Escalations", "Features", "Users"]
    before = [{"key": "adoption", "score": 90}, {"key": "support", "score": 20}]
    assert changes(before, r["categories"]) == [{"key": "adoption", "name": "Adoption", "from": 90, "to": 75,
                                                "change": -15}]


# ---- validation ------------------------------------------------------------------------------------

def test_default_model_is_valid_and_follows_the_prd():
    s = default_spec()
    assert validate(s, SIGNALS) == []
    assert {c["key"]: c["weight"] for c in s["categories"]} == {"adoption": 30, "engagement": 20, "sentiment": 20,
                                                               "support": 15, "commercial": 15}
    assert s["thresholds"] == {"Healthy": 80, "Monitor": 60, "At Risk": 40}


def _broken(change):
    s = spec()
    change(s)
    return " ".join(validate(s, SIGNALS))


def test_validation_messages():
    assert "total 100; they total 90" in _broken(lambda s: s["categories"][0].update(weight=50))
    assert "does not apply" in _broken(lambda s: s["categories"][0]["criteria"][0]["rules"].append(
        _rule("is_true", None, 10)))
    assert "needs a second number" in _broken(lambda s: s["categories"][1]["criteria"][0]["rules"][1].update(
        value2=None))
    assert "must not be below the first" in _broken(lambda s: s["categories"][1]["criteria"][0]["rules"][1].update(
        value=5))
    assert "Healthy must start above Monitor" in _broken(lambda s: s["thresholds"].update(Monitor=85))
    assert "choose an input" in _broken(lambda s: s["categories"][0]["criteria"][0].update(signal="nps"))
    assert "score must be 0 to 100" in _broken(lambda s: s["categories"][0]["criteria"][0]["rules"][0].update(
        score=101))
    assert "Choose how missing data" in _broken(lambda s: s.update(missing_data="guess"))
    assert "add at least one criterion" in _broken(lambda s: s["categories"][1].update(criteria=[]))


def test_inactive_categories_leave_the_weight_total():
    s = spec()
    s["categories"].append({"key": "extra", "name": "Extra", "weight": 30, "active": False, "criteria": []})
    assert validate(s, SIGNALS) == []
    assert [c["key"] for c in evaluate(s, inputs(), NOW, SIGNALS)["categories"]] == ["adoption", "support"]
