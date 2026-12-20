"""Branching, skip logic, eligibility and schedules of a survey version (V2 Phase 6; PRD §5.4; CSP-D-145).

**Branching.** A question may carry up to `MAX_BRANCHES` rules, tried in order after it is answered. The first rule
that matches the answer sends the respondent to a later question (skipping the ones between) or to the end. With no
match, the next question follows. Rules are plain data: an operator from a fixed list per question kind, a value
checked against the question's own options or scale, and a target. There are no expressions.

| Kind     | Operators                                 | Value                       |
|----------|-------------------------------------------|-----------------------------|
| rating   | ``lte`` (at most), ``gte`` (at least), ``eq`` | a point on the question's scale |
| single   | ``is``, ``is_not``                         | one of its options          |
| multiple | ``includes``, ``excludes``                 | one of its options          |

Free-text questions do not branch. An unanswered question matches no rule.

The graph is checked before a version can be published (`graph_problems`): every target exists, no rule points at
its own question or back to an earlier one (which is what would make a loop), every question can be reached from
the first, and the measuring question of an NPS, CSAT or CES survey is on every path (it can never be skipped).

The respondent's path is computed from their answers on the server (`path`): answers to questions off the path are
dropped, and only questions on the path can be required.

**Eligibility** limits which accounts a survey may reach, through every channel: approved account fields from the
CRM cache (`playbooks.SEGMENT_FIELDS`), customer accounts only. **Schedule** sends a survey again to each eligible
account every N days, through the same path as a playbook step (idempotent per account and cycle).
"""
from __future__ import annotations

from datetime import date

from pymongo.database import Database

from . import Invalid
from .playbooks import SEGMENT_FIELDS

MAX_BRANCHES = 3
END = "end"
OPS = {"rating": {"lte": "is at most", "gte": "is at least", "eq": "is"},
       "single": {"is": "is", "is_not": "is not"},
       "multiple": {"includes": "includes", "excludes": "does not include"}}
SCHEDULE_DAYS = (0, 30, 60, 90, 120, 180, 365)
MAX_FILTER_VALUES = 20


# ---- branching ----------------------------------------------------------------------------------------------

def matches(q: dict, rule: dict, answer) -> bool:
    if answer is None or answer == "" or answer == []:
        return False
    op, val = rule.get("op"), rule.get("value")
    if q["kind"] == "rating" and isinstance(answer, int):
        return {"lte": answer <= val, "gte": answer >= val, "eq": answer == val}.get(op, False)
    if q["kind"] == "single":
        return {"is": answer == val, "is_not": answer != val}.get(op, False)
    if q["kind"] == "multiple":
        chosen = answer if isinstance(answer, list) else [answer]
        return {"includes": val in chosen, "excludes": val not in chosen}.get(op, False)
    return False


def _next(questions: list[dict], i: int, answers: dict | None) -> str:
    """The key that follows question i (END after the last), for these answers (None: the default route)."""
    q = questions[i]
    if answers is not None:
        for rule in q.get("branches") or []:
            if matches(q, rule, answers.get(q["key"])):
                return rule["goto"]
    return questions[i + 1]["key"] if i + 1 < len(questions) else END


def path(questions: list[dict], answers: dict) -> list[str]:
    """The keys the respondent is shown, in order, given their answers. An unanswered question matches no rule,
    so it is followed by the next question."""
    index = {q["key"]: i for i, q in enumerate(questions)}
    out: list[str] = []
    key = questions[0]["key"] if questions else END
    while key != END and key in index and key not in out:
        out.append(key)
        key = _next(questions, index[key], answers)
    return out


def _answers(q: dict) -> list | None:
    """Every answer a single-choice or rating question can take (None for other kinds)."""
    if q["kind"] == "single":
        return list(q.get("options") or [])
    if q["kind"] == "rating" and q.get("scale"):
        return list(range(q["scale"]["min"], q["scale"]["max"] + 1))
    return None


def _falls_through(q: dict) -> bool:
    """Whether some respondent can reach the next question by order: always, unless the question is required and
    its rules catch every answer it can take."""
    rules = q.get("branches") or []
    possible = _answers(q) if q.get("required") and rules else None
    if not possible:
        return True
    return any(not any(matches(q, r, a) for r in rules) for a in possible)


def edges(questions: list[dict]) -> dict[str, set[str]]:
    """Every possible next question (or END) from each question."""
    out: dict[str, set[str]] = {}
    for i, q in enumerate(questions):
        nxt = {r.get("goto") for r in q.get("branches") or []}
        if _falls_through(q):
            nxt.add(questions[i + 1]["key"] if i + 1 < len(questions) else END)
        out[q["key"]] = nxt
    return out


def _reachable(start: str, graph: dict[str, set[str]], without: str | None = None) -> set[str]:
    seen: set[str] = set()
    stack = [start] if start != without else []
    while stack:
        k = stack.pop()
        if k in seen:
            continue
        seen.add(k)
        for n in graph.get(k, ()):
            if n != without and n not in seen:
                stack.append(n)
    return seen


def _cycle(graph: dict[str, set[str]]) -> bool:
    state: dict[str, int] = {}

    def visit(k: str) -> bool:
        state[k] = 1
        for n in graph.get(k, ()):
            if n == END or n not in graph:
                continue
            if state.get(n) == 1 or (n not in state and visit(n)):
                return True
        state[k] = 2
        return False

    return any(k not in state and visit(k) for k in graph)


def rule_problems(q: dict, rule: dict, keys_after: list[str], label: str) -> list[str]:
    ops = OPS.get(q["kind"])
    out = []
    if not ops:
        return [f"{label} is free text, so it cannot branch."]
    if rule.get("op") not in ops:
        out.append(f"{label}: choose how the answer is compared.")
    val = rule.get("value")
    if q["kind"] == "rating":
        lo, hi = q["scale"]["min"], q["scale"]["max"]
        if not isinstance(val, int) or isinstance(val, bool) or not lo <= val <= hi:
            out.append(f"{label}: the rating to compare with must be from {lo} to {hi}.")
    elif val not in (q.get("options") or []):
        out.append(f"{label}: compare with one of the question's options.")
    goto = rule.get("goto")
    if goto == q["key"]:
        out.append(f"{label} jumps to itself, which would make a loop.")
    elif goto != END and goto not in keys_after:
        out.append(f"{label} jumps to a question that is not after it. Rules may only skip forward, so a "
                   "survey can never loop.")
    return out


def graph_problems(questions: list[dict], metric: str | None = None) -> list[str]:
    """Why these questions' branching cannot be published (empty when it can)."""
    if not questions:
        return []
    keys = [q["key"] for q in questions]
    pos = {k: i + 1 for i, k in enumerate(keys)}
    out: list[str] = []
    for i, q in enumerate(questions):
        rules = q.get("branches") or []
        if len(rules) > MAX_BRANCHES:
            out.append(f"Question {i + 1} has more than {MAX_BRANCHES} rules.")
        for j, rule in enumerate(rules[:MAX_BRANCHES]):
            out += rule_problems(q, rule, keys[i + 1:], f"Question {i + 1}, rule {j + 1}")
    graph = edges(questions)
    for k, nxt in graph.items():  # references to questions that do not exist (the checks above say why)
        graph[k] = {n for n in nxt if n == END or n in pos}
    if _cycle(graph):
        out.append("The rules make a loop. Rules may only skip forward.")
    seen = _reachable(keys[0], graph)
    for k in keys:
        if k not in seen:
            out.append(f"Question {pos[k]} can never be reached: every route skips it.")
    prim = next((q["key"] for q in questions if q.get("primary")), None)
    if metric and prim and END in _reachable(keys[0], graph, without=prim):
        out.append(f"The measuring question (question {pos[prim]}) can be skipped. It must be on every route, "
                   "so every response can be scored.")
    return list(dict.fromkeys(out))


def branches_from_form(q: dict, form: dict) -> list[dict]:
    """Rules from the question form: b1_op, b1_value, b1_goto ... (empty operator: no rule)."""
    out = []
    for i in range(1, MAX_BRANCHES + 1):
        op = str(form.get(f"b{i}_op") or "").strip()
        if not op:
            continue
        raw = str(form.get(f"b{i}_value") or "").strip()
        value: object = raw
        if q["kind"] == "rating":
            try:
                value = int(raw)
            except ValueError:
                raise Invalid(f"Rule {i}: the rating to compare with must be a whole number.") from None
        out.append({"op": op, "value": value, "goto": str(form.get(f"b{i}_goto") or END).strip() or END})
    return out


def describe(q: dict, rule: dict, labels: dict[str, str]) -> str:
    target = "the end" if rule["goto"] == END else labels.get(rule["goto"], rule["goto"])
    return f"If the answer {OPS.get(q['kind'], {}).get(rule['op'], rule['op'])} {rule['value']}, go to {target}"


# ---- eligibility ----------------------------------------------------------------------------------------

def default_eligibility() -> dict:
    return {"filters": {}}


def filter_values(db: Database) -> dict[str, list[str]]:
    """The values each approved field has among customer accounts in this database, for the form."""
    out: dict[str, set] = {f: set() for f in SEGMENT_FIELDS}
    for a in db.crm_accounts.find({"deleted": False, "record.account_type": "Customer"},
                                  {f"record.{f}": 1 for f in SEGMENT_FIELDS}):
        rec = a.get("record") or {}
        for f in SEGMENT_FIELDS:
            if rec.get(f):
                out[f].add(str(rec[f]))
    return {f: sorted(v) for f, v in out.items()}


def eligibility_from_form(form: dict) -> dict:
    filters = {}
    for f in SEGMENT_FIELDS:
        vals = form.get(f"elig_{f}") or []
        vals = [vals] if isinstance(vals, str) else list(vals)
        vals = sorted({str(v).strip() for v in vals if str(v).strip()})
        if len(vals) > MAX_FILTER_VALUES:
            raise Invalid(f"Choose at most {MAX_FILTER_VALUES} values for {SEGMENT_FIELDS[f].lower()}.")
        if vals:
            filters[f] = vals
    return {"filters": filters}


def check_eligibility(value) -> dict:
    filters = (value or {}).get("filters") or {}
    if not isinstance(filters, dict) or any(f not in SEGMENT_FIELDS for f in filters):
        raise Invalid("Eligibility can use only the approved account fields.")
    for f, vals in filters.items():
        if not isinstance(vals, list) or not vals or len(vals) > MAX_FILTER_VALUES \
                or not all(isinstance(v, str) and 0 < len(v) <= 80 for v in vals):
            raise Invalid(f"Choose up to {MAX_FILTER_VALUES} values for {SEGMENT_FIELDS[f].lower()}.")
    return {"filters": {f: sorted(set(v)) for f, v in filters.items()}}


def ineligible(db: Database, version: dict, account_id: str | None) -> str | None:
    """Why this version may not reach this account (None when it may). Versions published before V2 Phase 6 have
    no eligibility and reach any customer account, as in V1."""
    if not account_id:
        return None
    acc = db.crm_accounts.find_one({"_id": account_id, "deleted": False}, {"record": 1})
    rec = (acc or {}).get("record") or {}
    if acc is None or rec.get("account_type") != "Customer":
        return "not a customer account"
    for f, vals in ((version.get("eligibility") or {}).get("filters") or {}).items():
        if str(rec.get(f) or "") not in vals:
            return f"outside the survey's eligible audience ({SEGMENT_FIELDS.get(f, f).lower()})"
    return None


def describe_eligibility(value) -> str:
    filters = (value or {}).get("filters") or {}
    if not filters:
        return "Every customer account"
    return "; ".join(f"{SEGMENT_FIELDS.get(f, f)}: {', '.join(v)}" for f, v in filters.items())


# ---- schedule -------------------------------------------------------------------------------------------

def default_schedule() -> dict:
    return {"every_days": 0, "audience": "primary"}


def check_schedule(value, rules: list[str]) -> dict:
    v = value or {}
    try:
        days = int(v.get("every_days") or 0)
    except (TypeError, ValueError):
        raise Invalid("Choose how often the survey is sent.") from None
    if days not in SCHEDULE_DAYS:
        raise Invalid("Choose how often the survey is sent.")
    audience = v.get("audience") or "primary"
    if audience not in rules:
        raise Invalid("Choose who at each account receives the scheduled survey.")
    return {"every_days": days, "audience": audience}


def cycle(every_days: int, today: date) -> int:
    """The cycle a day falls in: the same for every day of one period, so a send is made once per cycle."""
    return today.toordinal() // every_days
