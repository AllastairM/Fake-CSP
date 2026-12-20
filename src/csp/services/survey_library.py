"""Starter surveys, one for each PRD 12.1 type except Custom (guide Phase 9 survey templates).

Installed once each, by `library_key`, and published as version 1, so playbooks can send them straight away. CS Ops
can edit, duplicate or archive them like any survey. ``aliases`` match the survey names that playbook steps and
automation actions stored before guide Phase 9 ("Relationship NPS", "Onboarding").
"""
from __future__ import annotations

import copy

from pymongo.database import Database

from ..audit import audit
from . import surveys


def _q(key: str, kind: str, text: str, metric: str | None = None, options: list[str] | None = None,
       required: bool = False) -> dict:
    q = surveys._question(key, kind, text, metric)
    if options:
        q["options"] = options
    if required:
        q["required"] = True
    return q


def _draft(type_: str, questions: list[dict], intro: str, **kw) -> dict:
    d = surveys.blank_draft(type_)
    d.update(questions=questions, intro=intro, **kw)
    return d


AREAS = ["Product capabilities", "Ease of use", "Support", "Customer Success team", "Value for money"]

LIBRARY = (
    ("relationship_nps", "Relationship NPS", "relationship", ["Relationship NPS"],
     "Twice-yearly relationship survey for every customer contact.",
     lambda: _draft("relationship", [
         _q("q1", "rating", surveys.METRICS["nps"]["text"], "nps"),
         _q("q2", "text", "What is the main reason for your score?"),
         _q("q3", "single", "Which area matters most to you right now?", options=AREAS)],
         "Two minutes of your time helps us serve you better.")),
    ("product_nps", "Product NPS", "nps", [], "How likely users are to recommend the product.",
     lambda: _draft("nps", [_q("q1", "rating", "How likely are you to recommend our product to a colleague?", "nps"),
                            _q("q2", "text", "What should we improve first?")], "")),
    ("csat", "Customer satisfaction (CSAT)", "csat", [], "Overall satisfaction with the service.",
     lambda: _draft("csat", [_q("q1", "rating", surveys.METRICS["csat"]["text"], "csat"),
                             _q("q2", "text", "What could we do better?")], "")),
    ("ces", "Customer effort (CES)", "ces", [], "How easy it was to get things done.",
     lambda: _draft("ces", [_q("q1", "rating", "The company made it easy for me to get what I needed.", "ces"),
                            _q("q2", "text", "What made it easy or hard?")], "")),
    ("onboarding", "Onboarding feedback", "onboarding", ["Onboarding"], "Sent after go-live.",
     lambda: _draft("onboarding", [
         _q("q1", "rating", "How satisfied are you with your onboarding?", "csat"),
         _q("q2", "multiple", "Which parts went well?", options=["Kick-off and planning", "Configuration",
                                                                 "Data migration", "Training", "Go-live support"]),
         _q("q3", "text", "What should we change for the next customer?")],
         "Tell us how onboarding went.", reminder_days=[4])),
    ("post_support_csat", "Post-support survey", "post_support", [], "Sent when a support request closes.",
     lambda: _draft("post_support", [
         _q("q1", "rating", "How satisfied are you with how we handled your request?", "csat"),
         _q("q2", "single", "Was your issue resolved?", options=["Yes", "Partly", "No"], required=True),
         _q("q3", "text", "Anything else we should know?")], "", expires_after_days=7, reminder_days=[2])),
    ("renewal", "Renewal survey", "renewal", [], "Sent about 120 days before a renewal.",
     lambda: _draft("renewal", [
         _q("q1", "rating", surveys.METRICS["nps"]["text"], "nps"),
         _q("q2", "single", "How do you see the year ahead with us?", options=[
             "Expanding our use", "Staying about the same", "Reducing our use", "Not sure yet"]),
         _q("q3", "text", "What would make the next year a success for you?")], "")),
)


def ensure(db: Database) -> int:
    """Install any starter survey that is missing (by `library_key`). Returns how many were added. Only in the
    tenant's home region: other regions receive the published starters by fan-out (CSP-D-144)."""
    if not surveys.is_home(db):
        return 0
    n = 0
    for key, name, type_, aliases, description, build in LIBRARY:
        if db.surveys.find_one({"library_key": key}, {"_id": 1}):
            continue
        if db.surveys.find_one({"name": name}, {"_id": 1}):
            continue  # someone made a survey with this name: leave theirs alone
        sid = surveys.create(db, None, {"name": name, "type": type_, "description": description},
                             draft=copy.deepcopy(build()), library_key=key, aliases=aliases)
        surveys.publish(db, None, sid)
        audit(db, None, "survey_library_installed", "survey", sid, detail={"key": key})
        n += 1
    return n
