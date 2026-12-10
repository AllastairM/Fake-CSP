"""The health scoring engine (PRD 7.1-7.5): validation and evaluation of one model version.

Pure functions only: no database, no clock, no I/O. Given a model version (`spec`), the account's
inputs and, for `use_last_known`, the previous inputs, `evaluate` always returns the same result.
That is what makes scores reproducible and testable (guide Phase 5 acceptance gate).

Scale (documented, PRD 7.5): every rule, criterion, category and overall score is an integer
0-100. A criterion scores the first rule its input matches, else its `else_score`. A category is
the weighted mean of its criteria; the overall score is the weighted mean of active categories,
whose weights total exactly 100. Rounding is half up, once, at each level.

Spec shape (stored in `health_model_versions.spec` and as the model's draft):

    {"categories": [{"key", "name", "weight", "active",
                     "criteria": [{"key", "name", "signal", "weight", "critical",
                                   "rules": [{"op", "value", "value2", "score"}], "else_score"}]}],
     "thresholds": {"Healthy": 80, "Monitor": 60, "At Risk": 40},   # Critical is 0 and below At Risk
     "missing_data": "exclude_and_reweight" | "score_as_zero" | "use_last_known",
     "last_known_max_days": 30, "stale_after_days": 7, "min_coverage_pct": 50}
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

STATUSES = ("Healthy", "Monitor", "At Risk", "Critical")  # fixed by the CRM contract (P1-AD-16)
STATUS_RANK = {s: i for i, s in enumerate(STATUSES)}  # 0 best, 3 worst
MISSING_DATA = {"exclude_and_reweight": "Leave it out and share its weight among the rest",
                "score_as_zero": "Score it 0",
                "use_last_known": "Use the last known value, if recent enough"}
OPS = {"lt": "<", "lte": "≤", "gt": ">", "gte": "≥", "eq": "=", "ne": "≠", "between": "between",
       "in": "is one of", "is_true": "is yes", "is_false": "is no"}
OPS_BY_TYPE = {"number": ("lt", "lte", "gt", "gte", "eq", "ne", "between"),
               "bool": ("is_true", "is_false"),
               "choice": ("eq", "ne", "in")}
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_CATEGORIES = 12
MAX_CRITERIA = 12
MAX_RULES = 8


@dataclass(frozen=True)
class Signal:
    key: str
    label: str
    category: str          # suggested category (PRD 7.3)
    type: str              # number, bool, choice
    unit: str = ""
    options: tuple[str, ...] = ()
    field_class: str | None = None   # COMMERCIAL values are hidden from people without the class
    object: str | None = None        # CRM object it comes from, for object scopes; None for CSP data
    help: str = ""


@dataclass(frozen=True)
class Input:
    value: object            # None when there is no data
    as_of: datetime | None   # when the source says the value was true
    source: str              # "crm:usage_summary", "csp:activities", ...
    ref: str | None = None   # source record id


def _d(x) -> Decimal:
    return Decimal(str(x))


def round_half_up(x: Decimal | float) -> int:
    return int(_d(x).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def status_for(score: int | None, thresholds: dict) -> str | None:
    if score is None:
        return None
    if score >= thresholds["Healthy"]:
        return "Healthy"
    if score >= thresholds["Monitor"]:
        return "Monitor"
    if score >= thresholds["At Risk"]:
        return "At Risk"
    return "Critical"


# ---- validation ---------------------------------------------------------------------------------

def _num(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _int_in(v, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def validate(spec: dict, signals: dict[str, Signal]) -> list[str]:
    """Every problem that stops this spec being published, in plain words. Empty means valid."""
    errors: list[str] = []
    cats = spec.get("categories") or []
    if not cats:
        errors.append("Add at least one category.")
    if len(cats) > MAX_CATEGORIES:
        errors.append(f"A model can have at most {MAX_CATEGORIES} categories.")
    keys = [c.get("key") for c in cats]
    if len(set(keys)) != len(keys):
        errors.append("Category keys must be unique.")
    active = [c for c in cats if c.get("active", True)]
    if cats and not active:
        errors.append("At least one category must be active.")
    total = sum(c.get("weight") or 0 for c in active)
    if active and total != 100:
        errors.append(f"Active category weights must total 100; they total {total}.")
    for c in cats:
        name = c.get("name") or c.get("key") or "?"
        if not KEY_RE.match(str(c.get("key") or "")):
            errors.append(f"Category {name}: the key must be lower case letters, digits and underscores.")
        if not (c.get("name") or "").strip() or len(c["name"]) > 60:
            errors.append(f"Category {name}: give it a name of up to 60 characters.")
        if not c.get("active", True):
            continue
        if not _int_in(c.get("weight"), 1, 100):
            errors.append(f"Category {name}: the weight must be a whole number from 1 to 100.")
        crit = c.get("criteria") or []
        if not crit:
            errors.append(f"Category {name}: add at least one criterion.")
        if len(crit) > MAX_CRITERIA:
            errors.append(f"Category {name}: at most {MAX_CRITERIA} criteria.")
        ckeys = [k.get("key") for k in crit]
        if len(set(ckeys)) != len(ckeys):
            errors.append(f"Category {name}: criterion keys must be unique.")
        for k in crit:
            errors.extend(f"Category {name}, criterion {k.get('name') or k.get('key')}: {e}"
                          for e in _criterion_errors(k, signals))
    th = spec.get("thresholds") or {}
    vals = [th.get(s) for s in STATUSES[:3]]
    if not all(_int_in(v, 1, 100) for v in vals):
        errors.append("Thresholds: Healthy, Monitor and At Risk need a lowest score from 1 to 100.")
    elif not vals[0] > vals[1] > vals[2]:
        errors.append("Thresholds: Healthy must start above Monitor, and Monitor above At Risk. "
                      "Critical is everything below At Risk.")
    if spec.get("missing_data") not in MISSING_DATA:
        errors.append("Choose how missing data is treated.")
    if not _int_in(spec.get("last_known_max_days"), 1, 365):
        errors.append("The last known value age must be 1 to 365 days.")
    if not _int_in(spec.get("stale_after_days"), 1, 365):
        errors.append("Data becomes stale after 1 to 365 days.")
    if not _int_in(spec.get("min_coverage_pct"), 0, 100):
        errors.append("Minimum data coverage must be 0 to 100%.")
    return errors


def _criterion_errors(k: dict, signals: dict[str, Signal]) -> list[str]:
    out = []
    if not KEY_RE.match(str(k.get("key") or "")):
        out.append("the key must be lower case letters, digits and underscores.")
    sig = signals.get(k.get("signal"))
    if sig is None:
        out.append("choose an input from the list.")
        return out
    if not _int_in(k.get("weight"), 1, 100):
        out.append("the weight must be a whole number from 1 to 100.")
    if not _int_in(k.get("else_score"), 0, 100):
        out.append("the score when no rule matches must be 0 to 100.")
    rules = k.get("rules") or []
    if not rules:
        out.append("add at least one rule.")
    if len(rules) > MAX_RULES:
        out.append(f"at most {MAX_RULES} rules.")
    for i, r in enumerate(rules, 1):
        op = r.get("op")
        if op not in OPS_BY_TYPE[sig.type]:
            out.append(f"rule {i}: '{OPS.get(op, op)}' does not apply to {sig.label}.")
            continue
        if not _int_in(r.get("score"), 0, 100):
            out.append(f"rule {i}: the score must be 0 to 100.")
        if sig.type == "number":
            if _num(r.get("value")) is None:
                out.append(f"rule {i}: the value must be a number.")
            if op == "between":
                if _num(r.get("value2")) is None:
                    out.append(f"rule {i}: 'between' needs a second number.")
                elif _num(r.get("value")) is not None and _num(r["value2"]) < _num(r["value"]):
                    out.append(f"rule {i}: the second number must not be below the first.")
        elif sig.type == "choice":
            values = r.get("value") if isinstance(r.get("value"), list) else [r.get("value")]
            bad = [v for v in values if v not in sig.options]
            if bad or not values:
                out.append(f"rule {i}: choose from {', '.join(sig.options)}.")
    return out


# ---- evaluation ---------------------------------------------------------------------------------

def matches(rule: dict, value) -> bool:
    op = rule["op"]
    if op == "is_true":
        return value is True
    if op == "is_false":
        return value is False
    if isinstance(value, bool):
        return False  # booleans only match is_true / is_false
    if op == "in" or (op in ("eq", "ne") and isinstance(value, str)):
        wanted = rule["value"] if isinstance(rule["value"], list) else [rule["value"]]
        hit = value in wanted
        return not hit if op == "ne" else hit
    x, a = _num(value), _num(rule.get("value"))
    if x is None or a is None:
        return False
    if op == "lt":
        return x < a
    if op == "lte":
        return x <= a
    if op == "gt":
        return x > a
    if op == "gte":
        return x >= a
    if op == "eq":
        return x == a
    if op == "ne":
        return x != a
    if op == "between":
        b = _num(rule.get("value2"))
        return b is not None and a <= x <= b
    return False


def describe_rule(rule: dict, sig: Signal | None = None) -> str:
    unit = "" if not (sig and sig.unit) else ("%" if sig.unit == "%" else f" {sig.unit}")
    op = rule["op"]
    if op in ("is_true", "is_false"):
        return OPS[op]
    if op == "between":
        return f"between {_fmt(rule['value'])} and {_fmt(rule.get('value2'))}{unit}"
    if op == "in":
        return "is one of " + ", ".join(rule["value"] if isinstance(rule["value"], list) else [rule["value"]])
    return f"{OPS[op]} {_fmt(rule['value'])}{unit}"


def _fmt(v) -> str:
    n = _num(v)
    if n is None:
        return str(v)
    return str(int(n)) if n == int(n) else f"{n:g}"


def _usable(inp: Input | None, now: datetime, stale_after: timedelta) -> tuple[bool, str | None]:
    """(usable, problem) where problem is 'missing' or 'stale'."""
    if inp is None or inp.value is None:
        return False, "missing"
    if inp.as_of is not None and now - inp.as_of > stale_after:
        return False, "stale"
    return True, None


def evaluate(spec: dict, inputs: dict[str, Input], now: datetime, signals: dict[str, Signal],
             last_known: dict[str, Input] | None = None) -> dict:
    """Score one account. `last_known` holds the inputs stored with the previous score.

    Returns {score, status, coverage_pct, categories: [...], missing: [...], scored: bool}.
    """
    mode = spec["missing_data"]
    stale_after = timedelta(days=spec["stale_after_days"])
    max_age = timedelta(days=spec["last_known_max_days"])
    last_known = last_known or {}
    categories, missing = [], []
    cat_num, cat_den = Decimal(0), Decimal(0)
    covered = Decimal(0)
    active = [c for c in spec["categories"] if c.get("active", True)]
    total_weight = _d(sum(c["weight"] for c in active))
    for cat in active:
        crit_rows, num, den = [], Decimal(0), Decimal(0)
        crit_total = _d(sum(k["weight"] for k in cat["criteria"]))
        avail_weight = Decimal(0)
        for k in cat["criteria"]:
            sig = signals[k["signal"]]
            inp = inputs.get(k["signal"])
            ok, problem = _usable(inp, now, stale_after)
            used, note = inp, None
            if not ok and mode == "use_last_known":
                prior = last_known.get(k["signal"])
                if prior is not None and prior.value is not None and (prior.as_of is None
                                                                      or now - prior.as_of <= max_age):
                    ok, used, note = True, prior, "last known value"
            row = {"key": k["key"], "name": k.get("name") or sig.label, "signal": k["signal"],
                   "weight": k["weight"], "critical": bool(k.get("critical")), "value": None, "as_of": None,
                   "source": inp.source if inp else None, "ref": inp.ref if inp else None,
                   "rule": None, "score": None, "problem": None if ok else problem, "note": note}
            if ok:
                score, rule_text = k["else_score"], "no rule matched"
                for r in k["rules"]:
                    if matches(r, used.value):
                        score, rule_text = r["score"], describe_rule(r, sig)
                        break
                row.update(value=used.value, as_of=used.as_of, rule=rule_text, score=score)
                num += _d(score) * _d(k["weight"])
                den += _d(k["weight"])
                avail_weight += _d(k["weight"])
            elif mode == "score_as_zero":
                row.update(score=0, rule=f"{problem}: scored 0", value=inp.value if inp else None,
                           as_of=inp.as_of if inp else None)
                den += _d(k["weight"])
            if problem:  # reported even when the last known value stood in for it
                missing.append({"category": cat["key"], "criterion": k["key"], "signal": k["signal"],
                                "problem": problem, "critical": bool(k.get("critical")),
                                "covered_by": "last known value" if note else None})
            crit_rows.append(row)
        cat_score = round_half_up(num / den) if den else None
        share = avail_weight / crit_total if crit_total else Decimal(0)
        covered += _d(cat["weight"]) * share
        if cat_score is not None:
            cat_num += _d(cat_score) * _d(cat["weight"])
            cat_den += _d(cat["weight"])
        categories.append({"key": cat["key"], "name": cat["name"], "weight": cat["weight"], "score": cat_score,
                           "coverage_pct": round_half_up(share * 100), "criteria": crit_rows})
    coverage = round_half_up(covered / total_weight * 100) if total_weight else 0
    # coverage counts real (or last known) data only: a criterion scored 0 for lack of data is not covered
    scored = bool(cat_den) and coverage >= spec["min_coverage_pct"]
    score = round_half_up(cat_num / cat_den) if scored else None
    for c in categories:  # contribution of each category to the overall score, in points
        c["effective_weight_pct"] = (round_half_up(_d(c["weight"]) / cat_den * 100)
                                     if scored and c["score"] is not None else 0)
        c["points"] = (float((_d(c["score"]) * _d(c["weight"]) / cat_den).quantize(Decimal("0.1"),
                                                                                    rounding=ROUND_HALF_UP))
                       if scored and c["score"] is not None else None)
    return {"scored": scored, "score": score, "status": status_for(score, spec["thresholds"]),
            "coverage_pct": coverage, "categories": categories, "missing": missing}


def factors(result: dict, limit: int = 5) -> list[dict]:
    """The criteria pulling the score down most: lowest score first, heavier weight first."""
    rows = []
    for c in result["categories"]:
        for k in c["criteria"]:
            if k["score"] is not None:
                rows.append({"category": c["name"], "criterion": k["name"], "score": k["score"],
                             "rule": k["rule"], "weight": k["weight"], "category_weight": c["weight"],
                             "signal": k["signal"], "value": k["value"]})
    rows.sort(key=lambda r: (r["score"], -r["category_weight"] * r["weight"]))
    return rows[:limit]


def changes(previous: list[dict] | None, current: list[dict]) -> list[dict]:
    """Category moves since the previous stored score: what explains a change (PRD 7.5)."""
    before = {c["key"]: c.get("score") for c in previous or []}
    out = []
    for c in current:
        old = before.get(c["key"])
        if old is not None and c.get("score") is not None and old != c["score"]:
            out.append({"key": c["key"], "name": c["name"], "from": old, "to": c["score"],
                        "change": c["score"] - old})
    out.sort(key=lambda r: abs(r["change"]), reverse=True)
    return out
