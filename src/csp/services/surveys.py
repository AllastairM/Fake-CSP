"""Survey definitions: types, the question builder, scoring and immutable versions (PRD 12.1, 12.2; guide Phase 9).

A survey has a draft that CS Ops and CS leaders edit and a list of published versions. Publishing copies the draft
into `survey_versions`, which is never changed afterwards (guide rule: published versions are immutable). Every
invitation and response is pinned to the version it was sent with, so editing a survey never changes what an
earlier respondent saw or how their answer is scored.

Each survey measures at most one *metric* through its primary rating question:

* **NPS**, 0 to 10 ("How likely are you to recommend ..."): 9-10 Promoter, 7-8 Passive, 0-6 Detractor.
* **CSAT**, 1 to 5 ("How satisfied are you ..."): 4-5 Satisfied, 3 Neutral, 1-2 Dissatisfied.
* **CES**, 1 to 7 ("It was easy to ...", 7 = strongly agree): 5-7 Easy, 4 Neutral, 1-3 Difficult.
* **None** (custom surveys only): no score; a response is negative only when its free text reads negative.

The formulas that turn these into NPS, CSAT % and CES are in `survey_analytics` and docs/phase-9/SURVEY_RULES.md.

**Anonymity** is part of the version:

* ``none``: the response is attributed to the contact and the account; people with SURVEY_IDENTITY see who answered.
* ``hide_person``: the account is kept (the response feeds account health and analytics) but the contact is never
  stored on the response, and the time is kept to the day only.
* ``anonymous``: neither account nor contact is stored; the response counts only in survey-wide results.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..audit import audit, diff
from ..db import new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, workflow

TYPES = {"nps": "NPS", "csat": "CSAT", "ces": "CES", "relationship": "Relationship", "onboarding": "Onboarding feedback",
         "post_support": "Post-support", "renewal": "Renewal", "custom": "Custom"}
DEFAULT_METRIC = {"nps": "nps", "csat": "csat", "ces": "ces", "relationship": "nps", "onboarding": "csat",
                  "post_support": "csat", "renewal": "nps", "custom": "none"}
# metric: label, scale, default question, low and high labels
METRICS: dict[str, dict] = {
    "nps": {"label": "NPS", "min": 0, "max": 10, "low": "Not at all likely", "high": "Extremely likely",
            "text": "How likely are you to recommend us to a friend or colleague?"},
    "csat": {"label": "CSAT", "min": 1, "max": 5, "low": "Very dissatisfied", "high": "Very satisfied",
             "text": "Overall, how satisfied are you with our service?"},
    "ces": {"label": "CES", "min": 1, "max": 7, "low": "Strongly disagree", "high": "Strongly agree",
            "text": "The company made it easy for me to handle my issue."},
}
METRIC_CHOICES = {"none": "No score", **{k: v["label"] for k, v in METRICS.items()}}
CATEGORIES = {"nps": ("Promoter", "Passive", "Detractor"), "csat": ("Satisfied", "Neutral", "Dissatisfied"),
              "ces": ("Easy", "Neutral", "Difficult")}
NEGATIVE = {"Detractor", "Dissatisfied", "Difficult"}
ANONYMITY = {"none": "Named: responses show who answered",
             "hide_person": "Hide the person: keep the account, never the contact",
             "anonymous": "Fully anonymous: no account or contact is kept"}
KINDS = {"rating": "Rating", "single": "Single choice", "multiple": "Multiple choice", "text": "Free text"}
STATUSES = ("draft", "published", "archived")
MAX_QUESTIONS = 25
MAX_OPTIONS = 10
MAX_TEXT_ANSWER = 2000
MAX_EXPIRY_DAYS = 90
MAX_REMINDERS = 3
PLACEHOLDERS = ("first_name", "account_name", "survey_name", "link", "expires")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")

DEFAULT_SUBJECT = "{survey_name}: we'd value your feedback"
DEFAULT_BODY = ("Hello {first_name},\n\nWe'd like to hear how things are going for {account_name}. "
                "The survey takes about two minutes.\n\n{link}\n\nThe link works until {expires}.\n\nThank you.")


# ---- scoring ----------------------------------------------------------------------------------------

def category(metric: str | None, score) -> str | None:
    """The response category for a metric score (see the module docstring)."""
    if metric not in METRICS or not isinstance(score, int):
        return None
    if metric == "nps":
        return "Promoter" if score >= 9 else "Passive" if score >= 7 else "Detractor"
    if metric == "csat":
        return "Satisfied" if score >= 4 else "Neutral" if score == 3 else "Dissatisfied"
    return "Easy" if score >= 5 else "Neutral" if score == 4 else "Difficult"


def primary(version: dict) -> dict | None:
    return next((q for q in version.get("questions") or [] if q.get("primary")), None)


def score_of(version: dict, answers: dict) -> int | None:
    q = primary(version)
    v = answers.get(q["key"]) if q else None
    return v if isinstance(v, int) else None


# ---- reading ----------------------------------------------------------------------------------------

def get(db: Database, survey_id: str) -> dict | None:
    return db.surveys.find_one({"_id": survey_id})


def version(db: Database, survey_id: str, number: int) -> dict | None:
    return db.survey_versions.find_one({"survey_id": survey_id, "version": number})


def version_by_id(db: Database, version_id: str) -> dict | None:
    return db.survey_versions.find_one({"_id": version_id})


def current(db: Database, survey_id: str) -> dict | None:
    """The version new invitations use: the latest published one of a published survey."""
    s = get(db, survey_id)
    if s is None or s["status"] != "published" or not s.get("current_version"):
        return None
    return version(db, survey_id, s["current_version"])


def versions(db: Database, survey_id: str) -> list[dict]:
    return list(db.survey_versions.find({"survey_id": survey_id}).sort("version", -1))


def listing(db: Database, status: str = "") -> list[dict]:
    q: dict = {}
    if status in STATUSES:
        q["status"] = status
    return list(db.surveys.find(q).sort([("status", 1), ("name", 1)]))


def sendable(db: Database) -> list[dict]:
    """Published surveys, for the send form, playbook steps and automation actions."""
    return list(db.surveys.find({"status": "published"}, {"name": 1, "type": 1, "current_version": 1}).sort("name", 1))


def resolve(db: Database, config: dict) -> dict | None:
    """The survey a playbook step or automation action names: by id, else (steps saved before guide Phase 9,
    which stored a name) by name or alias."""
    if config.get("survey_id"):
        return get(db, config["survey_id"])
    name = (config.get("survey") or "").strip()
    if not name:
        return None
    return db.surveys.find_one({"$or": [{"name": name}, {"aliases": name}]})


# ---- editing ----------------------------------------------------------------------------------------

def _require(db: Database, user: CurrentUser, action: str, record_id: str | None = None) -> None:
    if not can(user, "survey_template", "write"):
        audit(db, user, "permission_denied", "survey_template", record_id, detail={"action": action})
        raise Forbidden("Only CS Ops and CS leaders can change surveys.")


def _question(key: str, kind: str, text: str, metric: str | None = None) -> dict:
    q = {"key": key, "kind": kind, "text": text, "required": False, "options": [], "scale": None, "primary": False}
    if kind == "rating":
        m = METRICS.get(metric or "") or {"min": 1, "max": 5, "low": "Poor", "high": "Excellent"}
        q["scale"] = {"min": m["min"], "max": m["max"], "low": m["low"], "high": m["high"]}
    if kind in ("single", "multiple"):
        q["options"] = ["Option 1", "Option 2"]
    if metric in METRICS:
        q.update(primary=True, required=True)
    return q


def blank_draft(type_: str) -> dict:
    metric = DEFAULT_METRIC.get(type_, "none")
    questions = []
    if metric in METRICS:
        questions.append(_question("q1", "rating", METRICS[metric]["text"], metric))
    questions.append(_question(f"q{len(questions) + 1}", "text", "What is the main reason for your answer?"))
    return {"metric": metric, "anonymity": "none", "questions": questions, "intro": "", "thanks":
            "Thank you for your feedback.", "email_subject": DEFAULT_SUBJECT, "email_body": DEFAULT_BODY,
            "expires_after_days": 14, "reminder_days": [3, 7]}


def _details(db: Database, form: dict, survey_id: str | None) -> dict:
    name = workflow.clean_text(form.get("name"), "name", 120, required=True)
    q = {"name": name} if survey_id is None else {"name": name, "_id": {"$ne": survey_id}}
    if db.surveys.find_one(q, {"_id": 1}):
        raise Invalid("Another survey already has this name.")
    if form.get("type") not in TYPES:
        raise Invalid("Choose a survey type.")
    return {"name": name, "type": form["type"],
            "description": workflow.clean_text(form.get("description"), "description", 1000)}


def create(db: Database, user: CurrentUser | None, form: dict, draft: dict | None = None,
           library_key: str | None = None, aliases: list[str] | None = None) -> str:
    if user is not None:
        _require(db, user, "create")
    fields = _details(db, form, None)
    now = utcnow()
    doc = {"_id": new_id("srv"), **fields, "status": "draft", "draft": copy.deepcopy(draft or blank_draft(fields["type"])),
           "draft_changed": True, "current_version": None, "current_version_id": None, "version": 1,
           "library_key": library_key, "aliases": aliases or [], "created_at": now,
           "created_by": getattr(user, "id", None), "updated_at": now, "updated_by": getattr(user, "id", None)}
    try:
        db.surveys.insert_one(doc)
    except DuplicateKeyError:
        raise Invalid("Another survey already has this name.") from None
    audit(db, user, "survey_created", "survey", doc["_id"], detail={"name": doc["name"], "type": doc["type"]})
    return doc["_id"]


def _locked(db: Database, survey_id: str, expected) -> dict:
    s = get(db, survey_id)
    if s is None:
        raise LookupError(survey_id)
    if expected not in (None, "") and int(expected) != s["version"]:
        raise Invalid("Someone else changed this survey while you were editing. Reload and try again.")
    if s["status"] == "archived":
        raise Invalid("Restore the survey before editing it.")
    return s


def _save(db: Database, user: CurrentUser, s: dict, update: dict, action: str, changes: dict | None = None) -> None:
    res = db.surveys.update_one({"_id": s["_id"], "version": s["version"]}, {
        "$set": {**update, "draft_changed": True, "updated_at": utcnow(), "updated_by": user.id},
        "$inc": {"version": 1}})
    if not res.modified_count:
        raise Invalid("Someone else changed this survey while you were editing. Reload and try again.")
    audit(db, user, action, "survey", s["_id"], changes=changes)


def update_details(db: Database, user: CurrentUser, survey_id: str, form: dict) -> None:
    _require(db, user, "update", survey_id)
    s = _locked(db, survey_id, form.get("version"))
    fields = _details(db, form, survey_id)
    draft = copy.deepcopy(s["draft"])
    if fields["type"] != s["type"] and s.get("current_version"):
        raise Invalid("The type of a published survey cannot change. Duplicate it instead.")
    if fields["type"] != s["type"]:  # an unpublished survey can change type: reset the primary question
        draft = blank_draft(fields["type"]) | {k: draft[k] for k in ("intro", "thanks", "email_subject", "email_body",
                                                                     "expires_after_days", "reminder_days", "anonymity")}
    _save(db, user, s, {**fields, "draft": draft}, "survey_details_updated",
          diff({k: s.get(k) for k in fields}, fields))


def _int(form: dict, key: str, lo: int, hi: int, label: str) -> int:
    try:
        v = int(str(form.get(key) or "").strip())
    except ValueError:
        raise Invalid(f"{label} must be a whole number.") from None
    if not lo <= v <= hi:
        raise Invalid(f"{label} must be from {lo} to {hi}.")
    return v


def check_template(text: str, label: str, need_link: bool) -> str:
    unknown = sorted(set(_PLACEHOLDER.findall(text)) - set(PLACEHOLDERS))
    if unknown:
        raise Invalid(f"The {label} uses unknown placeholders: {', '.join('{' + u + '}' for u in unknown)}. "
                      f"Use only {', '.join('{' + p + '}' for p in PLACEHOLDERS)}.")
    if need_link and "{link}" not in text:
        raise Invalid("The invitation text must include {link}, where the survey link goes.")
    return text


def update_settings(db: Database, user: CurrentUser, survey_id: str, form: dict) -> None:
    """Anonymity, texts, expiry and reminders of the draft."""
    _require(db, user, "update", survey_id)
    s = _locked(db, survey_id, form.get("version"))
    if form.get("anonymity") not in ANONYMITY:
        raise Invalid("Choose how responses are attributed.")
    expiry = _int(form, "expires_after_days", 1, MAX_EXPIRY_DAYS, "Expiry (days)")
    raw = [x.strip() for x in str(form.get("reminder_days") or "").split(",") if x.strip()]
    try:
        reminders = sorted({int(x) for x in raw})
    except ValueError:
        raise Invalid("Reminder days must be whole numbers separated by commas, for example 3, 7.") from None
    if len(reminders) > MAX_REMINDERS or any(not 1 <= r < expiry for r in reminders):
        raise Invalid(f"Give up to {MAX_REMINDERS} reminder days, each at least 1 and before the expiry "
                      f"({expiry} days).")
    subject = check_template(workflow.clean_text(form.get("email_subject"), "email subject", 150, required=True),
                             "email subject", False)
    body = check_template(workflow.clean_text(form.get("email_body"), "invitation text", 3000,
                                                        required=True), "invitation text", True)
    new = {**s["draft"], "anonymity": form["anonymity"], "expires_after_days": expiry, "reminder_days": reminders,
           "intro": workflow.clean_text(form.get("intro"), "introduction", 1000) or "",
           "thanks": workflow.clean_text(form.get("thanks"), "thank-you message", 500) or
           "Thank you for your feedback.", "email_subject": subject, "email_body": body}
    keys = ("anonymity", "expires_after_days", "reminder_days", "intro", "thanks", "email_subject", "email_body")
    _save(db, user, s, {"draft": new}, "survey_draft_saved",
          diff({k: s["draft"].get(k) for k in keys}, {k: new[k] for k in keys}))


def _next_key(questions: list[dict]) -> str:
    used = {q["key"] for q in questions}
    n = len(questions) + 1
    while f"q{n}" in used:
        n += 1
    return f"q{n}"


def add_question(db: Database, user: CurrentUser, survey_id: str, kind: str, expected=None) -> str:
    _require(db, user, "edit_questions", survey_id)
    s = _locked(db, survey_id, expected)
    if kind not in KINDS:
        raise Invalid("Choose a question type.")
    questions = copy.deepcopy(s["draft"]["questions"])
    if len(questions) >= MAX_QUESTIONS:
        raise Invalid(f"A survey can have up to {MAX_QUESTIONS} questions.")
    key = _next_key(questions)
    questions.append(_question(key, kind, f"New {KINDS[kind].lower()} question"))
    _save(db, user, s, {"draft.questions": questions}, "survey_draft_saved")
    return key


def update_question(db: Database, user: CurrentUser, survey_id: str, key: str, form: dict) -> None:
    _require(db, user, "edit_questions", survey_id)
    s = _locked(db, survey_id, form.get("version"))
    questions = copy.deepcopy(s["draft"]["questions"])
    q = next((q for q in questions if q["key"] == key), None)
    if q is None:
        raise LookupError(key)
    q["text"] = workflow.clean_text(form.get("text"), "question", 300, required=True)
    q["required"] = True if q.get("primary") else form.get("required") in ("1", "on", "true", True)
    if q["kind"] in ("single", "multiple"):
        opts = [o.strip() for o in str(form.get("options") or "").splitlines() if o.strip()]
        opts = list(dict.fromkeys(opts))
        if not 2 <= len(opts) <= MAX_OPTIONS:
            raise Invalid(f"Give 2 to {MAX_OPTIONS} options, one per line.")
        q["options"] = [workflow.clean_text(o, "option", 80) for o in opts]
    if q["kind"] == "rating":
        if q.get("primary"):  # the metric fixes the scale; only its end labels may change
            lo, hi = q["scale"]["min"], q["scale"]["max"]
        else:
            lo = _int(form, "scale_min", 0, 1, "The lowest rating")
            hi = _int(form, "scale_max", 3, 10, "The highest rating")
        q["scale"] = {"min": lo, "max": hi,
                      "low": workflow.clean_text(form.get("scale_low"), "low label", 40) or "",
                      "high": workflow.clean_text(form.get("scale_high"), "high label", 40) or ""}
    _save(db, user, s, {"draft.questions": questions}, "survey_draft_saved")


def move_question(db: Database, user: CurrentUser, survey_id: str, key: str, direction: str, expected=None) -> None:
    _require(db, user, "edit_questions", survey_id)
    s = _locked(db, survey_id, expected)
    questions = copy.deepcopy(s["draft"]["questions"])
    i = next((i for i, q in enumerate(questions) if q["key"] == key), None)
    if i is None:
        raise LookupError(key)
    j = i - 1 if direction == "up" else i + 1
    if not 0 <= j < len(questions):
        return
    questions[i], questions[j] = questions[j], questions[i]
    _save(db, user, s, {"draft.questions": questions}, "survey_draft_saved")


def remove_question(db: Database, user: CurrentUser, survey_id: str, key: str, expected=None) -> None:
    _require(db, user, "edit_questions", survey_id)
    s = _locked(db, survey_id, expected)
    questions = [q for q in s["draft"]["questions"] if q["key"] != key]
    if len(questions) == len(s["draft"]["questions"]):
        raise LookupError(key)
    if any(q.get("primary") for q in s["draft"]["questions"] if q["key"] == key):
        raise Invalid(f"The {METRIC_CHOICES[s['draft']['metric']]} question measures this survey and cannot be removed.")
    _save(db, user, s, {"draft.questions": questions}, "survey_draft_saved")


# ---- publishing -------------------------------------------------------------------------------------

def problems(s: dict) -> list[str]:
    d = s["draft"]
    out = []
    if not d.get("questions"):
        out.append("Add at least one question.")
    if d.get("metric") in METRICS and not any(q.get("primary") for q in d["questions"]):
        out.append(f"The {METRIC_CHOICES[d['metric']]} question is missing.")
    for q in d.get("questions") or []:
        if q["kind"] in ("single", "multiple") and len(q.get("options") or []) < 2:
            out.append(f"“{q['text']}” needs at least two options.")
    if "{link}" not in (d.get("email_body") or ""):
        out.append("The invitation text must include {link}.")
    return out


def _checksum(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()[:16]


VERSIONED = ("metric", "anonymity", "questions", "intro", "thanks", "email_subject", "email_body",
             "expires_after_days", "reminder_days")


def publish(db: Database, user: CurrentUser | None, survey_id: str, expected=None, now: datetime | None = None) -> int:
    if user is not None:
        _require(db, user, "publish", survey_id)
    s = _locked(db, survey_id, expected)
    issues = problems(s)
    if issues:
        raise Invalid("Fix these before publishing: " + " ".join(issues))
    now = now or utcnow()
    content = {k: copy.deepcopy(s["draft"][k]) for k in VERSIONED} | {"name": s["name"], "type": s["type"],
                                                                       "description": s.get("description")}
    last = db.survey_versions.find_one({"survey_id": survey_id}, sort=[("version", -1)])
    if last and last["checksum"] == _checksum(content) and not s.get("draft_changed"):
        raise Invalid("Nothing has changed since the last published version.")
    number = (last or {}).get("version", 0) + 1
    vdoc = {"_id": new_id("srvv"), "survey_id": survey_id, "version": number, **content,
            "checksum": _checksum(content), "published_at": now, "published_by": getattr(user, "id", None)}
    try:
        db.survey_versions.insert_one(vdoc)
    except DuplicateKeyError:
        raise Invalid("Someone else published this survey at the same time. Reload and try again.") from None
    db.surveys.update_one({"_id": survey_id}, {"$set": {
        "status": "published", "current_version": number, "current_version_id": vdoc["_id"], "draft_changed": False,
        "published_at": now, "published_by": getattr(user, "id", None), "updated_at": now}, "$inc": {"version": 1}})
    audit(db, user, "survey_published", "survey", survey_id, detail={"version": number})
    return number


def duplicate(db: Database, user: CurrentUser, survey_id: str) -> str:
    _require(db, user, "duplicate", survey_id)
    s = get(db, survey_id)
    if s is None:
        raise LookupError(survey_id)
    n, name = 2, f"{s['name']} (copy)"
    while db.surveys.find_one({"name": name}, {"_id": 1}):
        name, n = f"{s['name']} (copy {n})", n + 1
    return create(db, user, {"name": name[:120], "type": s["type"], "description": s.get("description")},
                  draft=s["draft"])


def set_archived(db: Database, user: CurrentUser, survey_id: str, archived: bool) -> None:
    _require(db, user, "archive" if archived else "restore", survey_id)
    s = get(db, survey_id)
    if s is None:
        raise LookupError(survey_id)
    status = "archived" if archived else ("published" if s.get("current_version") else "draft")
    db.surveys.update_one({"_id": survey_id}, {"$set": {"status": status, "updated_at": utcnow(), "updated_by": user.id},
                                               "$inc": {"version": 1}})
    audit(db, user, "survey_archived" if archived else "survey_restored", "survey", survey_id)


def render_text(template: str, values: dict) -> str:
    """Fill the invitation placeholders. Values are plain text; unknown placeholders were refused on save."""
    return _PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), "")), template)
