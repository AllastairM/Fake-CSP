"""The starter playbook library (PRD 10.1). Installed once, published as version 1 by the system, and then
owned by CS Ops like any other template: they can edit, duplicate, archive and republish them.

Customer Onboarding refers to the CRM's onboarding project rather than running onboarding itself: the CRM
owns onboarding projects (Phase 0 Q4), so the playbook only checks in on them.
"""
from __future__ import annotations

from pymongo.database import Database

from ..audit import audit
from ..db import new_id, utcnow
from . import conditions, playbooks


def _rule(field, op, value=None):
    return {"field": field, "op": op, "value": value}


def _all(*rules):
    return {"match": "all", "rules": list(rules)}


def _any(*rules):
    return {"match": "any", "rules": list(rules)}


class _G:
    """A tiny builder: steps in order, each following the previous one unless told otherwise."""

    def __init__(self):
        self.nodes = [{"id": "start", "type": "start", "label": "Start", "config": {}}]
        self.edges = []

    def add(self, nid, type_, label, after="start", via="", **config):
        cfg = playbooks.default_config(type_)
        cfg.update(config)
        self.nodes.append({"id": nid, "type": type_, "label": label, "config": cfg})
        if after:
            self.edges.append({"from": after, "to": nid, "label": via})
        return nid

    def link(self, src, dst, via=""):
        self.edges.append({"from": src, "to": dst, "label": via})

    def graph(self):
        return {"nodes": self.nodes, "edges": self.edges}


def _task(g, nid, after, title, owner="execution_owner", days=7, priority="normal", wait=True, via="",
          escalate=None, description=""):
    return g.add(nid, "task", title, after, via, title=title, owner=owner, due_in_days=days, priority=priority,
                 wait=wait, escalate_after_days=escalate, description=description)


def onboarding():
    g = _G()
    t = g.add("trigger", "trigger", "New customer", "start", event="account.created",
              conditions=_all(_rule("account.account_type", "eq", "Customer")))
    a = g.add("assign", "assignment", "Owner is the primary CSM", t, owner="account_csm", reassign_open_tasks=False)
    k = _task(g, "kickoff", a, "Review the CRM onboarding project and introduce yourself", days=3, priority="high",
              description="Onboarding projects are owned by the CRM. Check its milestones and dates, then contact "
                          "the customer's primary relationship contact.")
    m = g.add("goals", "milestone", "Success plan: agree goals", k, title="Customer objectives agreed", due_in_days=30)
    w = g.add("wait30", "wait", "Wait 30 days", m, days=30, hours=0)
    c = _task(g, "checkin", w, "30-day onboarding check-in", days=5)
    s = g.add("survey", "survey", "Onboarding survey", c, survey="Onboarding", note="Ask after go-live")
    g.add("done", "completion", "Onboarded", s, outcome="Onboarded")
    return g.graph()


def adoption():
    g = _G()
    t = _task(g, "review", "start", "Review feature adoption and usage trend", days=5)
    c = g.add("low", "condition", "Adoption below 40%?", t,
              conditions=_all(_rule("usage.feature_adoption_pct", "lt", 40)))
    w = _task(g, "workshop", c, "Run an adoption workshop", via="yes", days=14)
    n = g.add("note", "notification", "Tell the owner adoption looks fine", c, via="no",
              recipients=["execution_owner"], message="Adoption is above 40%; no workshop needed.")
    d = g.add("done", "completion", "Adoption reviewed", w, outcome="Adoption reviewed")
    g.link(n, d)
    return g.graph()


def low_usage():
    g = _G()
    t = g.add("trigger", "trigger", "Usage declined", "start", event="usage.declined", conditions=conditions.empty())
    k = _task(g, "diagnose", t, "Find out why usage dropped", days=3, priority="high", escalate=3)
    b = g.add("cause", "branch", "What is the cause?", k, options=[
        {"key": "option_1", "label": "Low adoption", "conditions": _all(_rule("usage.feature_adoption_pct", "lt", 30))},
        {"key": "option_2", "label": "Health falling", "conditions": _any(_rule("health.status", "eq", "At Risk"),
                                                                           _rule("health.status", "eq", "Critical"))}])
    tr = _task(g, "training", b, "Offer refresher training", via="option_1", days=10)
    rk = g.add("escalate", "escalation", "Tell the team manager", b, via="option_2", to=["team_manager"],
               reason="Usage fell and health is At Risk or Critical")
    ck = _task(g, "checkin", b, "Check in with the champion", via="default", days=7)
    d = g.add("done", "completion", "Usage reviewed", tr, outcome="Usage reviewed")
    g.link(rk, d)
    g.link(ck, d)
    return g.graph()


def at_risk():
    g = _G()
    t = g.add("trigger", "trigger", "Health At Risk or Critical", "start", event="health.status_changed",
              conditions=_any(_rule("event.status", "eq", "At Risk"), _rule("event.status", "eq", "Critical")))
    a = _task(g, "assess", t, "Assess the risk and write the action plan", days=2, priority="high", escalate=2)
    c = g.add("critical", "condition", "Critical?", a, conditions=_all(_rule("health.status", "eq", "Critical")))
    e = g.add("escalate", "escalation", "Escalate to CS leaders", c, via="yes", to=["team_manager", "cs_leaders"],
              reason="Account health is Critical")
    p = _task(g, "plan", c, "Agree a recovery plan with the customer", via="no", days=10)
    g.link(e, p)
    w = g.add("wait", "wait", "Wait 14 days", p, days=14, hours=0)
    r = _task(g, "review", w, "Review the recovery: is the risk resolved?", days=3)
    g.add("done", "completion", "Risk worked", r, outcome="Risk worked")
    return g.graph()


def critical_escalation():
    g = _G()
    t = g.add("trigger", "trigger", "Support escalation", "start", event="support.escalated", conditions=conditions.empty())
    e = g.add("escalate", "escalation", "Escalate now", t, to=["team_manager", "cs_leaders"],
              reason="A critical support escalation is open")
    n = g.add("email", "email", "Email the owner", e, recipients=["execution_owner"],
              subject="Critical escalation opened", body="A critical support escalation is open on this account.")
    k = _task(g, "call", n, "Call the customer's executive sponsor within 24 hours", days=1, priority="high", escalate=1)
    r = _task(g, "rca", k, "Share the root cause and the fix", days=7)
    g.add("done", "completion", "Escalation closed", r, outcome="Escalation closed")
    return g.graph()


def executive_engagement():
    g = _G()
    k = _task(g, "sponsor", "start", "Confirm the executive sponsor in Contacts", days=7)
    m = _task(g, "meeting", k, "Hold an executive business review", days=30)
    ms = g.add("milestone", "milestone", "Success plan: executive review", m, title="Executive business review held",
               due_in_days=30)
    g.add("done", "completion", "Executive engaged", ms, outcome="Executive engaged")
    return g.graph()


def renewal():
    g = _G()
    t = g.add("trigger", "trigger", "Renewal in 90 days", "start", event="renewal.approaching",
              conditions=_all(_rule("event.kind", "eq", "90_days")))
    a = _task(g, "assess", t, "Write the renewal assessment", days=7, priority="high")
    c = g.add("confidence", "condition", "Low forecast confidence?", a,
              conditions=_all(_rule("renewal.forecast_confidence", "eq", "Low")))
    e = g.add("escalate", "escalation", "Involve the manager", c, via="yes", to=["team_manager"],
              reason="Renewal forecast confidence is Low")
    q = _task(g, "qbr", c, "Hold the renewal review meeting", via="no", days=21)
    g.link(e, q)
    g.add("done", "completion", "Renewal prepared", q, outcome="Renewal prepared")
    return g.graph()


def expansion():
    g = _G()
    t = g.add("trigger", "trigger", "CSQL created", "start", event="csql.created", conditions=conditions.empty())
    k = _task(g, "brief", t, "Brief the account executive on the CSQL", days=3)
    w = g.add("wait", "wait", "Wait 14 days", k, days=14, hours=0)
    f = _task(g, "follow", w, "Follow up on the expansion opportunity", days=5)
    g.add("done", "completion", "Handed to sales", f, outcome="Handed to sales")
    return g.graph()


def feedback():
    g = _G()
    s = g.add("survey", "survey", "Relationship survey", "start", survey="Relationship NPS", note="")
    w = g.add("wait", "wait", "Wait 7 days", s, days=7, hours=0)
    k = _task(g, "review", w, "Review the feedback and close the loop", days=7)
    g.add("done", "completion", "Feedback handled", k, outcome="Feedback handled")
    return g.graph()


def offboarding():
    g = _G()
    k = _task(g, "exit", "start", "Hold an exit interview", days=7)
    r = _task(g, "reason", k, "Record the churn reason in the CRM", days=7,
              description="The CRM owns renewal outcomes and churn reasons.")
    n = g.add("note", "notification", "Tell CS leaders", r, recipients=["cs_leaders"],
              message="A customer offboarding playbook has finished its exit steps.")
    g.add("done", "completion", "Offboarded", n, outcome="Offboarded")
    return g.graph()


def imported_risk_play():
    """Imported CRM risk plays (OWNERSHIP_AND_MIGRATION_PLAN 4.1) attach to this template's version 1."""
    g = _G()
    k = _task(g, "work", "start", "Work the risk play", days=14, priority="high")
    g.add("done", "completion", "Risk play closed", k, outcome="Resolved")
    return g.graph()


LIBRARY = (
    ("onboarding", "Customer Onboarding", "Onboarding", onboarding,
     "Checks in on the CRM's onboarding project, agrees goals and follows up after 30 days."),
    ("adoption", "Adoption", "Adoption", adoption, "Reviews adoption and runs a workshop when it is low."),
    ("low_usage", "Low Product Usage", "Adoption", low_usage, "Starts when usage declines and works out why."),
    ("at_risk", "At-Risk Customer", "Risk", at_risk, "Starts when health becomes At Risk or Critical."),
    ("critical_escalation", "Critical Customer Escalation", "Escalation", critical_escalation,
     "Starts on a support escalation and escalates at once."),
    ("executive_engagement", "Executive Engagement", "Engagement", executive_engagement,
     "Confirms the sponsor and holds an executive review."),
    ("renewal", "Renewal Management", "Renewal", renewal, "Starts 90 days before a renewal."),
    ("expansion", "Expansion Opportunity", "Expansion", expansion, "Starts when a CSQL is created."),
    ("feedback", "Customer Feedback", "Feedback", feedback, "Requests a survey and closes the loop."),
    ("offboarding", "Customer Offboarding", "Offboarding", offboarding, "Exit steps for a leaving customer."),
)
IMPORTED_KEY = "imported_risk_play"


def ensure(db: Database) -> int:
    """Install any library template that is missing (by `library_key`). Returns how many were added."""
    n = 0
    now = utcnow()
    for key, name, category, build, description in LIBRARY:
        if db.playbook_templates.find_one({"library_key": key}, {"_id": 1}):
            continue
        _install(db, key, name, category, description, build(), now)
        n += 1
    return n


def _install(db: Database, key, name, category, description, graph, now, hidden=False) -> str:
    tid = new_id("pbt")
    db.playbook_templates.insert_one({
        "_id": tid, "name": name, "category": category, "description": description, "target_segment": None,
        "status": "draft", "draft": {"graph": graph, "updated_at": now, "updated_by": None}, "draft_changed": True,
        "current_version": None, "version": 1, "library_key": key, "hidden": hidden,
        "created_at": now, "created_by": None, "updated_at": now, "updated_by": None})
    playbooks.publish(db, None, tid, now=now)
    audit(db, None, "playbook_library_installed", "playbook_template", tid, detail={"key": key})
    return tid


def imported_template(db: Database) -> dict:
    t = db.playbook_templates.find_one({"library_key": IMPORTED_KEY})
    if t is None:
        _install(db, IMPORTED_KEY, "At-Risk Customer (imported)", "Risk",
                 "CRM risk plays imported at the risk play cutover.", imported_risk_play(), utcnow(), hidden=True)
        t = db.playbook_templates.find_one({"library_key": IMPORTED_KEY})
    return t
