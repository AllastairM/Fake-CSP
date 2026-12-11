"""Conditions for playbooks and automations (PRD 11.2, guide Phase 8).

A condition is a group: ``{"match": "all" | "any", "rules": [rule or group, ...]}``. A rule is
``{"field": "health.status", "op": "eq", "value": "At Risk"}``. Groups nest, so AND and OR combine freely.

Fields come from a fixed registry (``FIELDS``) read from one *context*: the account's cached CRM record,
its CSP health, next renewal, usage and success plan, plus the triggering event. Administrators pick
fields from the registry; they never write expressions, so a condition can only read what the registry
allows. COMMERCIAL fields (ARR) may be used in conditions but are masked wherever a result is shown.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from pymongo.database import Database

from . import Invalid

OPS = {
    "eq": "equals", "ne": "does not equal", "gt": "is greater than", "lt": "is less than",
    "contains": "contains", "not_contains": "does not contain", "empty": "is empty", "not_empty": "is not empty",
}
UNARY = frozenset({"empty", "not_empty"})
MAX_DEPTH = 3
MAX_RULES = 25


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # text | number | choice
    get: Callable[[dict], object]
    choices: tuple[str, ...] = ()
    commercial: bool = False


def _rec(ctx: dict, name: str, key: str):
    return (ctx.get(name) or {}).get(key)


_HEALTH = ("Healthy", "Monitor", "At Risk", "Critical")
_FIELDS = (
    Field("account.lifecycle_stage", "Account: lifecycle stage", "text", lambda c: _rec(c, "account", "lifecycle_stage")),
    Field("account.account_type", "Account: type", "choice", lambda c: _rec(c, "account", "account_type"),
          ("Prospect", "Customer", "Former Customer", "Partner", "Other")),
    Field("account.industry", "Account: industry", "text", lambda c: _rec(c, "account", "industry")),
    Field("account.region", "Account: region", "text", lambda c: _rec(c, "account", "region")),
    Field("account.employee_band", "Account: company size", "text", lambda c: _rec(c, "account", "employee_band")),
    Field("account.data_region", "Account: data region", "choice", lambda c: _rec(c, "account", "data_region"),
          ("us-east-1", "eu-west-1")),
    Field("account.arr_usd", "Account: ARR (USD)", "number", lambda c: _rec(c, "account", "arr_usd"), commercial=True),
    Field("health.status", "Health: status", "choice", lambda c: _rec(c, "health", "status"), _HEALTH),
    Field("health.score", "Health: score", "number", lambda c: _rec(c, "health", "score")),
    Field("health.trend", "Health: trend", "choice", lambda c: _rec(c, "health", "trend"), ("up", "flat", "down")),
    Field("renewal.days_to_renewal", "Renewal: days until the next renewal", "number",
          lambda c: _rec(c, "renewal", "days_to_renewal")),
    Field("renewal.forecast_confidence", "Renewal: CRM forecast confidence", "choice",
          lambda c: _rec(c, "renewal", "forecast_confidence"), ("High", "Medium", "Low")),
    Field("usage.trend_pct", "Usage: trend (%)", "number", lambda c: _rec(c, "usage", "trend_pct")),
    Field("usage.feature_adoption_pct", "Usage: feature adoption (%)", "number",
          lambda c: _rec(c, "usage", "feature_adoption_pct")),
    Field("plan.status", "Success plan: status", "text", lambda c: _rec(c, "plan", "status")),
    Field("survey.responded", "Survey: responded", "choice", lambda c: _rec(c, "survey", "responded"), ("Yes", "No")),
    Field("survey.score", "Survey: score (NPS 0-10, CSAT 1-5, CES 1-7)", "number", lambda c: _rec(c, "survey", "score")),
    Field("survey.category", "Survey: response category", "choice", lambda c: _rec(c, "survey", "category"),
          ("Promoter", "Passive", "Detractor", "Satisfied", "Neutral", "Dissatisfied", "Easy", "Difficult")),
    Field("survey.negative", "Survey: negative response", "choice", lambda c: _rec(c, "survey", "negative"),
          ("Yes", "No")),
    Field("event.type", "Event: type", "text", lambda c: _rec(c, "event", "type")),
    Field("event.status", "Event: new status", "text", lambda c: _rec(c, "event", "status")),
    Field("event.previous_status", "Event: previous status", "text", lambda c: _rec(c, "event", "previous_status")),
    Field("event.score", "Event: score", "number", lambda c: _rec(c, "event", "score")),
    Field("event.kind", "Event: kind", "text", lambda c: _rec(c, "event", "kind")),
    Field("event.template_id", "Event: playbook template", "text", lambda c: _rec(c, "event", "template_id")),
    Field("event.survey", "Event: survey name", "text", lambda c: _rec(c, "event", "survey")),
)
FIELDS: dict[str, Field] = {f.key: f for f in _FIELDS}


# ---- validation ---------------------------------------------------------------------------------

def empty() -> dict:
    return {"match": "all", "rules": []}


def validate(group: dict | None, depth: int = 1, _count: list[int] | None = None) -> dict:
    """A clean copy of `group`, or Invalid with a message for the person editing it."""
    count = _count if _count is not None else [0]
    if group is None:
        return empty()
    if not isinstance(group, dict) or group.get("match", "all") not in ("all", "any"):
        raise Invalid("A condition group must match all or any of its rules.")
    if depth > MAX_DEPTH:
        raise Invalid(f"Condition groups can nest at most {MAX_DEPTH} deep.")
    out = {"match": group.get("match", "all"), "rules": []}
    for rule in group.get("rules") or []:
        if "rules" in rule:
            out["rules"].append(validate(rule, depth + 1, count))
            continue
        count[0] += 1
        if count[0] > MAX_RULES:
            raise Invalid(f"Use at most {MAX_RULES} rules in one condition.")
        f = FIELDS.get(rule.get("field") or "")
        if f is None:
            raise Invalid("Choose a field for every rule.")
        op = rule.get("op")
        if op not in OPS:
            raise Invalid(f"Choose how “{f.label}” is compared.")
        value = rule.get("value")
        if op in UNARY:
            value = None
        elif f.kind == "number" and op in ("eq", "ne", "gt", "lt"):
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise Invalid(f"“{f.label}” needs a number to compare with.") from None
        else:
            value = str(value if value is not None else "").strip()
            if not value:
                raise Invalid(f"Give a value to compare “{f.label}” with.")
            if len(value) > 200:
                raise Invalid("Keep comparison values to 200 characters.")
        out["rules"].append({"field": f.key, "op": op, "value": value})
    return out


# ---- evaluation ---------------------------------------------------------------------------------

def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _rule(rule: dict, ctx: dict) -> bool:
    f = FIELDS[rule["field"]]
    actual, op, want = f.get(ctx), rule["op"], rule.get("value")
    if op == "empty":
        return actual in (None, "", [])
    if op == "not_empty":
        return actual not in (None, "", [])
    if op in ("gt", "lt"):
        a, b = _num(actual), _num(want)
        if a is None or b is None:
            return False
        return a > b if op == "gt" else a < b
    if op in ("contains", "not_contains"):
        has = str(want).lower() in str(actual or "").lower()
        return has if op == "contains" else not has
    if f.kind == "number":
        a, b = _num(actual), _num(want)
        same = a is not None and b is not None and a == b
    else:
        same = str(actual if actual is not None else "").lower() == str(want).lower()
    return same if op == "eq" else not same


def evaluate(group: dict | None, ctx: dict) -> bool:
    """True when the group holds. An empty group always holds."""
    rules = (group or {}).get("rules") or []
    if not rules:
        return True
    results = (evaluate(r, ctx) if "rules" in r else _rule(r, ctx) for r in rules)
    return all(results) if (group or {}).get("match", "all") == "all" else any(results)


def explain(group: dict | None, ctx: dict, commercial: bool = False) -> list[dict]:
    """Each rule with its outcome and the value it saw, for test runs and step logs."""
    out = []
    for r in (group or {}).get("rules") or []:
        if "rules" in r:
            out.append({"group": r["match"], "holds": evaluate(r, ctx), "rules": explain(r, ctx, commercial)})
            continue
        f = FIELDS[r["field"]]
        seen = f.get(ctx)
        out.append({"text": describe_rule(r), "holds": _rule(r, ctx),
                    "seen": "[commercial]" if f.commercial and not commercial and seen is not None else seen})
    return out


def saw(group: dict | None, ctx: dict) -> str:
    """One line for a step log: each rule with the value it saw, commercial values masked (the log is read
    by people without the COMMERCIAL class)."""
    parts: list[str] = []

    def walk(rows: list[dict]) -> None:
        for r in rows:
            if "rules" in r:
                walk(r["rules"])
            else:
                seen = r["seen"]
                if isinstance(seen, float) and seen.is_integer():
                    seen = int(seen)
                parts.append(f"{'✓' if r['holds'] else '✕'} {r['text']} (saw {'nothing' if seen in (None, '') else seen})")
    walk(explain(group, ctx, commercial=False))
    return "; ".join(parts) or "No conditions"


def describe_rule(rule: dict) -> str:
    f = FIELDS.get(rule["field"])
    label = f.label if f else rule["field"]
    if rule["op"] in UNARY:
        return f"{label} {OPS[rule['op']]}"
    value = rule.get("value")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"{label} {OPS[rule['op']]} {value}"


def describe(group: dict | None) -> str:
    rules = (group or {}).get("rules") or []
    if not rules:
        return "Always"
    joiner = " and " if (group or {}).get("match", "all") == "all" else " or "
    return joiner.join(f"({describe(r)})" if "rules" in r else describe_rule(r) for r in rules)


def from_form(form: dict, prefix: str = "c") -> dict:
    """Rules posted as c_field_N / c_op_N / c_value_N plus c_match. Blank rows are skipped. One level;
    deeper nesting is available through the JSON editor (``c_json``)."""
    import json
    raw = (form.get(f"{prefix}_json") or "").strip()
    if raw:
        try:
            return validate(json.loads(raw))
        except (ValueError, TypeError):
            raise Invalid("The advanced condition is not valid JSON.") from None
    rules = []
    for key in sorted(k for k in form if k.startswith(f"{prefix}_field_")):
        n = key.rsplit("_", 1)[1]
        field = form.get(key)
        if not field:
            continue
        rules.append({"field": field, "op": form.get(f"{prefix}_op_{n}"), "value": form.get(f"{prefix}_value_{n}")})
    return validate({"match": form.get(f"{prefix}_match") or "all", "rules": rules})


# ---- context ------------------------------------------------------------------------------------

def context(db: Database, account_id: str | None, event: dict | None = None, today: date | None = None,
            execution_id: str | None = None) -> dict:
    """What conditions can read about one account, from the CSP's own cache and records. ``survey`` is the latest
    response to a survey this playbook run sent (``execution_id``), else the account's latest attributed response
    in the last 90 days."""
    today = today or date.today()
    ctx: dict = {"event": {k: v for k, v in (event or {}).items() if not k.startswith("_")}}
    if not account_id:
        return ctx
    acc = db.crm_accounts.find_one({"_id": account_id, "deleted": {"$ne": True}})
    ctx["account"] = (acc or {}).get("record") or {}
    cur = db.health_current.find_one({"_id": account_id}) or {}
    ctx["health"] = {"status": cur.get("effective_status") or cur.get("status"),
                     "score": cur.get("effective_score", cur.get("score")), "trend": cur.get("trend")}
    nxt = None
    for r in db.crm_renewals.find({"account_id": account_id, "deleted": {"$ne": True}}):
        rec = r.get("record") or {}
        if rec.get("outcome") not in ("Open", "Delayed") or not rec.get("renewal_date"):
            continue
        try:
            days = (date.fromisoformat(str(rec["renewal_date"])[:10]) - today).days
        except ValueError:
            continue
        if nxt is None or days < nxt["days_to_renewal"]:
            nxt = {"days_to_renewal": days, "forecast_confidence": rec.get("forecast_confidence"),
                   "renewal_id": r["_id"]}
    ctx["renewal"] = nxt or {}
    usage = db.crm_usage.find_one({"_id": account_id}) or {}
    ctx["usage"] = usage.get("record") or {}
    plan = db.success_plans.find_one({"account_id": account_id}) or {}
    ctx["plan"] = {"status": plan.get("status")}
    ctx["survey"] = _survey(db, account_id, execution_id)
    return ctx


def _survey(db: Database, account_id: str, execution_id: str | None) -> dict:
    from datetime import timedelta

    from ..db import utcnow
    if execution_id and db.survey_distributions.find_one({"source.execution_id": execution_id}, {"_id": 1}):
        r = db.survey_responses.find_one({"execution_id": execution_id}, sort=[("submitted_at", -1)])
        # a fully anonymous response is not linked to the run; its invitation still says it was answered
        answered = r is not None or db.survey_distributions.find_one(
            {"source.execution_id": execution_id, "responded": True}, {"_id": 1}) is not None
        return _survey_fields(r, answered)
    r = db.survey_responses.find_one({"account_id": account_id, "submitted_at": {"$gte": utcnow() - timedelta(days=90)}},
                                     sort=[("submitted_at", -1)])
    return _survey_fields(r, responded=r is not None)


def _survey_fields(r: dict | None, responded: bool) -> dict:
    return {"responded": "Yes" if responded else "No", "score": (r or {}).get("score"),
            "category": (r or {}).get("category"), "negative": None if r is None else ("Yes" if r.get("negative") else "No")}


def as_text(value) -> str:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return "—" if value is None else str(value)
