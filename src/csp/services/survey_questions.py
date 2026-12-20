"""The tenant's reusable question library (V2 Phase 6; PRD §5.4; CSP-D-146).

A library question is a template: kind, text, options or scale, and optionally the metric it measures (NPS, CSAT,
CES). Adding it to a survey copies it into that survey's draft with a new key and a note of where it came from
(`library_id`, `library_version`), so later library edits never change a survey, let alone a published version.

Library questions are tenant-wide authoring data: they live in the home region with the survey drafts (CSP-D-113)
and are never sent to respondents themselves. Changes need `survey_template` write (CS Ops and CS leaders), use
optimistic locking and are audited. Questions are archived, never deleted.
"""
from __future__ import annotations

import copy
import re

from pymongo.database import Database

from ..audit import audit, diff
from ..db import new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, sensitive, surveys, workflow

MAX_LIBRARY = 200
MAX_TAGS = 5
_TAG = re.compile(r"^[a-z0-9][a-z0-9 -]{0,29}$")
STARTERS = (
    ("nps", "rating", surveys.METRICS["nps"]["text"], "nps", None, ["relationship"]),
    ("csat", "rating", surveys.METRICS["csat"]["text"], "csat", None, ["satisfaction"]),
    ("ces", "rating", surveys.METRICS["ces"]["text"], "ces", None, ["effort"]),
    ("reason", "text", "What is the main reason for your answer?", None, None, ["follow-up"]),
    ("improve", "text", "What should we improve first?", None, None, ["follow-up"]),
    ("areas", "single", "Which area matters most to you right now?", None,
     ["Product capabilities", "Ease of use", "Support", "Customer Success team", "Value for money"], ["priorities"]),
    ("resolved", "single", "Was your issue resolved?", None, ["Yes", "Partly", "No"], ["support"]),
    ("year_ahead", "single", "How do you see the year ahead with us?", None,
     ["Expanding our use", "Staying about the same", "Reducing our use", "Not sure yet"], ["renewal"]),
)


def _require(db: Database, user: CurrentUser, action: str, record_id: str | None = None) -> None:
    if not can(user, "survey_template", "write"):
        audit(db, user, "permission_denied", "survey_question", record_id, detail={"action": action})
        raise Forbidden("Only CS Ops and CS leaders can change the question library.")


def listing(db: Database, include_archived: bool = False, tag: str = "") -> list[dict]:
    q: dict = {} if include_archived else {"status": "active"}
    if tag:
        q["tags"] = tag
    return list(db.survey_questions.find(q).sort([("status", 1), ("text", 1)]).limit(MAX_LIBRARY))


def get(db: Database, question_id: str) -> dict | None:
    return db.survey_questions.find_one({"_id": question_id})


def tags(db: Database) -> list[str]:
    return sorted({t for q in db.survey_questions.find({"status": "active"}, {"tags": 1}) for t in q.get("tags") or []})


def _fields(form: dict, current: dict | None) -> dict:
    kind = current["kind"] if current else form.get("kind")
    if kind not in surveys.KINDS:
        raise Invalid("Choose a question type.")
    metric = current.get("metric") if current else (form.get("metric") or None)
    if metric not in (None, *surveys.METRICS):
        raise Invalid("Choose what the question measures.")
    if metric and kind != "rating":
        raise Invalid("Only a rating question can measure NPS, CSAT or CES.")
    text = workflow.clean_text(form.get("text"), "question", 300, required=True)
    found = sensitive.scan(text)
    if found:
        raise Invalid("The question looks like it contains " + ", ".join(sensitive.LABELS[c] for c in found) +
                      ". Library questions are templates: write them without personal details.")
    q = surveys._question("q0", kind, text, metric)
    if kind in ("single", "multiple"):
        opts = list(dict.fromkeys(o.strip() for o in str(form.get("options") or "").splitlines() if o.strip()))
        if not 2 <= len(opts) <= surveys.MAX_OPTIONS:
            raise Invalid(f"Give 2 to {surveys.MAX_OPTIONS} options, one per line.")
        q["options"] = [workflow.clean_text(o, "option", 80) for o in opts]
    if kind == "rating" and not metric:
        lo = surveys._int(form, "scale_min", 0, 1, "The lowest rating") if form.get("scale_min") not in (None, "") else 1
        hi = surveys._int(form, "scale_max", 3, 10, "The highest rating") if form.get("scale_max") not in (None, "") \
            else 5
        q["scale"] = {"min": lo, "max": hi, "low": workflow.clean_text(form.get("scale_low"), "low label", 40) or "",
                      "high": workflow.clean_text(form.get("scale_high"), "high label", 40) or ""}
    raw = form.get("tags") or ""
    tag_list = sorted({t.strip().lower() for t in (raw if isinstance(raw, list) else str(raw).split(",")) if t.strip()})
    if len(tag_list) > MAX_TAGS or not all(_TAG.match(t) for t in tag_list):
        raise Invalid(f"Give up to {MAX_TAGS} tags of letters, digits, spaces or hyphens, separated by commas.")
    return {"kind": kind, "metric": metric, "text": q["text"], "options": q["options"], "scale": q["scale"],
            "tags": tag_list}


def create(db: Database, user: CurrentUser | None, form: dict, starter_key: str | None = None) -> str:
    if user is not None:
        _require(db, user, "create")
    if db.survey_questions.count_documents({"status": "active"}) >= MAX_LIBRARY:
        raise Invalid(f"The library holds up to {MAX_LIBRARY} active questions. Archive some first.")
    now = utcnow()
    doc = {"_id": new_id("sq"), **_fields(form, None), "status": "active", "version": 1, "starter_key": starter_key,
           "created_at": now, "created_by": getattr(user, "id", None), "updated_at": now,
           "updated_by": getattr(user, "id", None), "used": 0}
    db.survey_questions.insert_one(doc)
    audit(db, user, "survey_question_created", "survey_question", doc["_id"], detail={"kind": doc["kind"]})
    return doc["_id"]


def update(db: Database, user: CurrentUser, question_id: str, form: dict) -> None:
    _require(db, user, "update", question_id)
    cur = get(db, question_id)
    if cur is None:
        raise LookupError(question_id)
    if cur["status"] != "active":
        raise Invalid("Restore the question before editing it.")
    new = _fields(form, cur)
    expected = form.get("version")
    if expected not in (None, "") and int(expected) != cur["version"]:
        raise Invalid("Someone else changed this question while you were editing. Reload and try again.")
    res = db.survey_questions.update_one({"_id": question_id, "version": cur["version"]}, {
        "$set": {**new, "updated_at": utcnow(), "updated_by": user.id}, "$inc": {"version": 1}})
    if not res.modified_count:
        raise Invalid("Someone else changed this question while you were editing. Reload and try again.")
    audit(db, user, "survey_question_updated", "survey_question", question_id,
          changes=diff({k: cur.get(k) for k in new}, new))


def set_archived(db: Database, user: CurrentUser, question_id: str, archived: bool) -> None:
    _require(db, user, "archive" if archived else "restore", question_id)
    if get(db, question_id) is None:
        raise LookupError(question_id)
    db.survey_questions.update_one({"_id": question_id}, {"$set": {
        "status": "archived" if archived else "active", "updated_at": utcnow(), "updated_by": user.id},
        "$inc": {"version": 1}})
    audit(db, user, "survey_question_archived" if archived else "survey_question_restored", "survey_question",
          question_id)


def add_to_survey(db: Database, user: CurrentUser, survey_id: str, question_id: str, expected=None) -> str:
    """Copy a library question into a survey's draft. Returns the new question's key."""
    surveys._require(db, user, "edit_questions", survey_id)
    lq = get(db, question_id)
    if lq is None or lq["status"] != "active":
        raise Invalid("Choose a question from the library.")
    s = surveys._locked(db, survey_id, expected)
    questions = copy.deepcopy(s["draft"]["questions"])
    if len(questions) >= surveys.MAX_QUESTIONS:
        raise Invalid(f"A survey can have up to {surveys.MAX_QUESTIONS} questions.")
    metric = s["draft"].get("metric")
    measuring = bool(lq.get("metric")) and lq["metric"] == metric and not any(q.get("primary") for q in questions)
    if lq.get("metric") and not measuring:
        raise Invalid("This survey already has its measuring question, or measures something else. Add a plain "
                      "rating question instead.")
    key = surveys._next_key(questions)
    q = surveys._question(key, lq["kind"], lq["text"], lq.get("metric") if measuring else None)
    q.update(options=list(lq.get("options") or []), library_id=lq["_id"], library_version=lq["version"])
    if lq["kind"] == "rating" and not measuring:
        q["scale"] = dict(lq["scale"])
    questions.append(q)
    surveys._save(db, user, s, {"draft.questions": questions}, "survey_draft_saved")
    db.survey_questions.update_one({"_id": question_id}, {"$inc": {"used": 1}})
    audit(db, user, "survey_question_used", "survey_question", question_id, detail={"survey_id": survey_id})
    return key


def ensure_starters(db: Database) -> int:
    """Add the starter questions once each (by `starter_key`)."""
    n = 0
    for key, kind, text, metric, options, tag_list in STARTERS:
        if db.survey_questions.find_one({"starter_key": key}, {"_id": 1}):
            continue
        form = {"kind": kind, "metric": metric, "text": text, "options": "\n".join(options or []),
                "tags": ",".join(tag_list)}
        create(db, None, form, starter_key=key)
        n += 1
    return n
