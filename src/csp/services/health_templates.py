"""Health model templates (V2 Phase 7, PRD 5.3 "start from templates").

A template is a starting spec, nothing more: creating a model from one, or loading one into an existing model's
draft, changes no score until the draft is simulated and published (CSP-D-160). Every template uses inputs from the
signal catalogue only and passes `health_engine.validate`, which a test checks. Weights and bands are suggestions for
CS Ops to change.
"""
from __future__ import annotations

import copy

from .health_engine import SCOPE_FIELDS
from .health_models import _crit, _rule, default_spec
from .health_signals import CATEGORIES


def _empty_scope() -> dict:
    return {f: [] for f in SCOPE_FIELDS}


def _base(categories: list[dict], **settings) -> dict:
    spec = {k: v for k, v in default_spec().items() if k != "categories"}
    spec.update(settings)
    spec["categories"] = categories
    spec["scope"] = _empty_scope()
    spec["priority"], spec["is_default"] = 100, False
    return spec


def _cat(key: str, weight: int, criteria: list[dict], name: str | None = None) -> dict:
    return {"key": key, "name": name or CATEGORIES[key], "weight": weight, "active": True, "criteria": criteria}


def _standard() -> dict:
    spec = default_spec()
    spec["priority"], spec["is_default"] = 100, False
    return spec


def _adoption_led() -> dict:
    return _base([
        _cat("adoption", 45, [
            _crit("active_users", "active_user_pct", 3, [_rule("gte", 70, 100), _rule("gte", 50, 75),
                                                         _rule("gte", 30, 45)], 10, critical=True),
            _crit("features", "feature_adoption_pct", 2, [_rule("gte", 60, 100), _rule("gte", 35, 65)], 20),
            _crit("trend", "usage_trend_pct", 2, [_rule("gte", 5, 100), _rule("gte", -5, 70),
                                                  _rule("gte", -20, 35)], 10),
        ]),
        _cat("engagement", 15, [
            _crit("last_touch", "days_since_last_touch", 1, [_rule("lte", 45, 100), _rule("lte", 90, 60)], 20),
        ]),
        _cat("sentiment", 15, [
            _crit("csat", "support_csat_90d", 1, [_rule("gte", 4.5, 100), _rule("gte", 4, 75),
                                                  _rule("gte", 3, 45)], 20),
        ]),
        _cat("support", 15, [
            _crit("severe", "open_high_urgent", 1, [_rule("eq", 0, 100), _rule("lte", 2, 55)], 20),
        ]),
        _cat("commercial", 10, [
            _crit("billing", "billing_status", 1, [_rule("eq", "Current", 100), _rule("eq", "Overdue", 40)], 10),
        ]),
    ])


def _relationship_led() -> dict:
    return _base([
        _cat("engagement", 30, [
            _crit("sponsor", "exec_sponsor_engaged", 2, [_rule("is_true", None, 100)], 20, critical=True),
            _crit("last_touch", "days_since_last_touch", 2, [_rule("lte", 21, 100), _rule("lte", 45, 70),
                                                             _rule("lte", 90, 35)], 10),
            _crit("meetings", "meetings_90d", 1, [_rule("gte", 4, 100), _rule("gte", 2, 70)], 25),
        ]),
        _cat("sentiment", 25, [
            _crit("relationships", "weak_relationships", 2, [_rule("eq", 0, 100), _rule("eq", 1, 55)], 20),
            _crit("csat", "support_csat_90d", 1, [_rule("gte", 4.5, 100), _rule("gte", 4, 75)], 35),
        ]),
        _cat("adoption", 20, [
            _crit("active_users", "active_user_pct", 1, [_rule("gte", 60, 100), _rule("gte", 40, 70)], 30),
        ]),
        _cat("support", 10, [
            _crit("escalations", "escalations_open", 1, [_rule("eq", 0, 100), _rule("eq", 1, 45)], 10),
        ]),
        _cat("commercial", 15, [
            _crit("confidence", "renewal_confidence", 1, [_rule("eq", "High", 100), _rule("eq", "Medium", 60),
                                                          _rule("eq", "Low", 20)], 50),
        ]),
    ])


def _onboarding() -> dict:
    spec = _base([
        _cat("adoption", 50, [
            _crit("active_users", "active_user_pct", 2, [_rule("gte", 40, 100), _rule("gte", 20, 65)], 25,
                  critical=True),
            _crit("features", "feature_adoption_pct", 1, [_rule("gte", 30, 100), _rule("gte", 15, 60)], 25),
        ]),
        _cat("engagement", 35, [
            _crit("last_touch", "days_since_last_touch", 2, [_rule("lte", 14, 100), _rule("lte", 30, 65)], 15),
            _crit("meetings", "meetings_90d", 1, [_rule("gte", 3, 100), _rule("gte", 1, 60)], 20),
        ]),
        _cat("support", 15, [
            _crit("severe", "open_high_urgent", 1, [_rule("eq", 0, 100), _rule("lte", 1, 60)], 20),
        ]),
    ], min_coverage_pct=30)
    spec["scope"]["lifecycle_stages"] = ["Onboarding"]
    spec["priority"] = 50
    return spec


def _survey_informed() -> dict:
    spec = default_spec()
    spec["priority"], spec["is_default"] = 100, False
    sentiment = next(c for c in spec["categories"] if c["key"] == "sentiment")
    sentiment["criteria"] += [
        _crit("nps", "survey_nps_180d", 2, [_rule("gte", 50, 100), _rule("gte", 0, 65), _rule("gte", -30, 35)], 10),
        _crit("detractors", "survey_detractors_90d", 1, [_rule("eq", 0, 100), _rule("eq", 1, 60)], 25),
    ]
    return spec


# key: (name, description, builder)
TEMPLATES = {
    "standard": ("Standard (PRD suggested model)",
                 "Five categories weighted 30/20/20/15/15, as the PRD suggests.", _standard),
    "adoption_led": ("Adoption-led",
                     "Product usage carries almost half the score; for product-led accounts.", _adoption_led),
    "relationship_led": ("Relationship-led",
                         "Sponsor, contact and meeting signals first; for large, high-touch accounts.",
                         _relationship_led),
    "onboarding": ("Onboarding",
                   "Early adoption and contact only, scoped to the Onboarding lifecycle stage.", _onboarding),
    "survey_informed": ("Survey-informed",
                        "The standard model with survey NPS and detractors in Customer Sentiment.", _survey_informed),
}


def build(key: str) -> dict:
    if key not in TEMPLATES:
        raise LookupError("No such template.")
    return copy.deepcopy(TEMPLATES[key][2]())
