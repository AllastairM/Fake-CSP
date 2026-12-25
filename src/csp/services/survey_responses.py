"""Survey responses: the public response page, attribution and anonymity, and what a response sets off
(PRD 12.3, 12.4; guide Phase 9).

What a response keeps depends on the version's anonymity (see `surveys`):

| Anonymity     | account | contact | distribution and send | time kept      | feeds account health, events |
|---------------|---------|---------|-----------------------|----------------|------------------------------|
| ``none``      | yes     | yes     | yes                   | exact          | yes                          |
| ``hide_person``| yes    | no      | no (playbook run kept) | the day only  | yes                          |
| ``anonymous`` | no      | no      | no                    | the day only   | no                           |

The invitation itself still records that the contact responded (participation and reminders need it). For the
anonymous levels it keeps no time at all (V2 Phase 6, CSP-D-148): not when the link was opened (only the day), not
when it was answered, and the audit entry for such a response names the survey, not the response. So a response
cannot be matched to an invitation by time, and analytics never break results down into groups small enough to
point at one respondent (`survey_analytics.MIN_GROUP`).

Branching (V2 Phase 6): only the questions on the respondent's path (`survey_logic.path`) are kept and can be
required; answers to skipped questions are dropped. Each response records the survey version and the branding
version it was shown with.

Free text is screened like CSP notes: text that looks like it contains health, government-id, contact or payment
details is refused with a request to remove it, so it is never stored.
"""
from __future__ import annotations

from datetime import datetime, timezone

from pymongo import ReturnDocument
from pymongo.database import Database

from .. import log
from ..audit import audit
from ..db import as_utc, new_id, utcnow
from . import Invalid, ai, events, sensitive, survey_branding, survey_logic, survey_sends, surveys, workflow

logger = log.get_logger("csp_surveys")


class Closed(Exception):
    """The link cannot take a response. `state` is shown to the respondent: expired, responded, cancelled, full."""

    def __init__(self, state: str):
        super().__init__(state)
        self.state = state


def _state(dist: dict | None, now: datetime) -> str:
    if dist is None:
        return "missing"
    if dist["status"] == "cancelled":
        return "cancelled"
    if dist["status"] == "failed":
        return "missing"
    if dist["audience"] == "contact" and dist.get("responded"):
        return "responded"
    if dist.get("max_responses") and dist.get("response_count", 0) >= dist["max_responses"]:
        return "full"
    if dist["status"] == "expired" or as_utc(dist["expires_at"]) <= now:
        return "expired"
    return "open"


def open_link(db: Database, token: str, now: datetime | None = None) -> tuple[dict, dict]:
    """(distribution, version) for a token, marking first opens. Raises Closed when it cannot be answered and
    LookupError when the token is unknown."""
    now = now or utcnow()
    dist = survey_sends.by_token(db, token)
    state = _state(dist, now)
    if state == "missing":
        raise LookupError("survey link")
    if state != "open":
        raise Closed(state)
    if dist["version"] in surveys.retired(surveys.get(db, dist["survey_id"])):
        raise Closed("cancelled")  # a retired version takes no more responses, wherever the change has reached
    if not dist.get("opened_at"):
        when = now if dist.get("anonymity", "none") == "none" else _day(now)
        db.survey_distributions.update_one({"_id": dist["_id"], "opened_at": None}, {"$set": {"opened_at": when}})
        db.survey_distributions.update_one({"_id": dist["_id"], "status": {"$in": ["pending", "sent", "delivered"]}},
                                           {"$set": {"status": "opened"}})
    return dist, surveys.version_by_id(db, dist["version_id"])


def _answers(version: dict, form: dict) -> dict:
    out = _parsed(version, form)
    on_path = set(survey_logic.path(version["questions"], out))
    out = {k: v for k, v in out.items() if k in on_path}  # answers to skipped questions are not kept
    for q in version["questions"]:
        if q["key"] in on_path and q.get("required") and q["key"] not in out:
            raise Invalid(f"Please answer “{q['text']}”.")
    if not out:
        raise Invalid("Please answer at least one question.")
    return out


def _parsed(version: dict, form: dict) -> dict:
    out: dict = {}
    for q in version["questions"]:
        key = f"a_{q['key']}"
        if q["kind"] == "rating":
            raw = str(form.get(key) or "").strip()
            if raw:
                try:
                    v = int(raw)
                except ValueError:
                    raise Invalid(f"Choose a rating for “{q['text']}”.") from None
                if not q["scale"]["min"] <= v <= q["scale"]["max"]:
                    raise Invalid(f"Choose a rating for “{q['text']}”.")
                out[q["key"]] = v
        elif q["kind"] == "single":
            v = form.get(key)
            if v not in (None, ""):
                if v not in q["options"]:
                    raise Invalid(f"Choose one of the options for “{q['text']}”.")
                out[q["key"]] = v
        elif q["kind"] == "multiple":
            vals = form.get(key) or []
            vals = [vals] if isinstance(vals, str) else list(vals)
            if any(v not in q["options"] for v in vals):
                raise Invalid(f"Choose from the options for “{q['text']}”.")
            if vals:
                out[q["key"]] = [o for o in q["options"] if o in vals]
        else:
            text = str(form.get(key) or "").strip()
            if len(text) > surveys.MAX_TEXT_ANSWER:
                raise Invalid(f"Keep your answer to “{q['text']}” to {surveys.MAX_TEXT_ANSWER} characters.")
            found = sensitive.scan(text)
            if found:
                raise Invalid(f"Your answer to “{q['text']}” looks like it contains "
                              f"{', '.join(sensitive.LABELS[c] for c in found)}. Please remove it before sending: "
                              "we do not collect personal details in surveys.")
            if text:
                out[q["key"]] = text
    return out


def text_sentiment(texts: list[str]) -> str | None:
    """Positive, neutral or negative from the built-in lexicon (the same one the local AI provider uses).
    Runs inside the CSP; nothing is sent anywhere."""
    pos = neg = 0
    for t in texts:
        for _, negated in ai._hits(t, ai.POSITIVE):
            neg, pos = (neg + 1, pos) if negated else (neg, pos + 1)
        for _, negated in ai._hits(t, ai.NEGATIVE):
            pos, neg = (pos + 1, neg) if negated else (pos, neg + 1)
    if not texts or pos == neg == 0:
        return None if not texts else "neutral"
    return "positive" if pos > neg else "negative" if neg > pos else "neutral"


def _day(now: datetime) -> datetime:
    return datetime(now.year, now.month, now.day, tzinfo=timezone.utc)


def submit(db: Database, token: str, form: dict, now: datetime | None = None) -> dict:
    """Validate and store a response. Raises Invalid (shown on the form), Closed or LookupError."""
    now = now or utcnow()
    dist, v = open_link(db, token, now)
    answers = _answers(v, form)
    score = surveys.score_of(v, answers)
    cat = surveys.category(v["metric"], score)
    texts = [a for q in v["questions"] if q["kind"] == "text" for a in [answers.get(q["key"])] if a]
    sentiment = text_sentiment(texts)
    negative = cat in surveys.NEGATIVE if cat else sentiment == "negative"
    # claim the response first, so two submissions of one contact link store one response
    guard = {"_id": dist["_id"], "status": {"$in": list(survey_sends.OPEN)}}
    if dist["audience"] == "contact":
        guard["responded"] = False
    elif dist.get("max_responses"):
        guard["response_count"] = {"$lt": dist["max_responses"]}
    named = v["anonymity"] == "none"
    upd = {"$inc": {"response_count": 1}, "$set": {"responded": True,
                                                   "responded_on": now.date().isoformat() if named else None,
                                                   "responded_at": now if named else None}}
    if dist["audience"] == "contact":
        upd["$set"]["status"] = "responded"
    got = db.survey_distributions.find_one_and_update(guard, upd, return_document=ReturnDocument.AFTER)
    if got is None:
        raise Closed(_state(db.survey_distributions.find_one({"_id": dist["_id"]}), now))
    attributed = v["anonymity"] != "anonymous"
    source = dist.get("source") or {}
    resp = {"_id": new_id("srr"), "survey_id": v["survey_id"], "survey_name": v["name"], "survey_type": v["type"],
            "version": v["version"], "version_id": v["_id"], "metric": v["metric"], "anonymity": v["anonymity"],
            "channel": dist["channel"], "account_id": dist.get("account_id") if attributed else None,
            "contact_id": dist.get("contact_id") if named else None,
            "distribution_id": dist["_id"] if named else None, "send_id": dist.get("send_id") if named else None,
            "execution_id": source.get("execution_id") if attributed else None,
            "answers": answers, "score": score, "category": cat, "negative": negative, "text_sentiment": sentiment,
            "submitted_at": now if named else _day(now), "data_region": dist.get("data_region"),
            "branding_version": survey_branding.for_page(db)["version_id"]}
    db.survey_responses.insert_one(resp)
    detail = {"survey_id": v["survey_id"], "version": v["version"], "channel": dist["channel"],
              "anonymity": v["anonymity"]}
    if named:
        audit(db, None, "survey_response_received", "survey_response", resp["_id"], detail=detail)
    else:  # the audit time must not point at the response (CSP-D-148)
        audit(db, None, "survey_response_received", "survey", v["survey_id"], detail=detail)
    after_response(db, got, resp, now)
    return resp


def after_response(db: Database, dist: dict, resp: dict, now: datetime) -> None:
    """Events for automations and playbooks, health and intelligence refresh, and a waiting playbook's resume.
    Fully anonymous responses have no account, so they set off nothing account-level."""
    aid = resp.get("account_id")
    if aid:
        data = {"survey_id": resp["survey_id"], "survey": resp["survey_name"], "score": resp["score"],
                "kind": resp["category"] or (resp["text_sentiment"] or "response"),
                "status": surveys.METRIC_CHOICES.get(resp["metric"], "No score")}
        at = now if resp.get("anonymity") == "none" else _day(now)  # hide the person: the day only, as stored
        events.emit(db, "survey.completed", aid, data, f"survey.completed:{resp['_id']}", at=at)
        if resp["negative"]:
            events.emit(db, "survey.negative", aid, data, f"survey.negative:{resp['_id']}", at=at)
        from . import health, intelligence
        health.enqueue(db, aid, "survey response", now)
        intelligence.enqueue(db, aid, "survey response")
        owner = workflow.resolve_person(db, "account_csm", aid)
        if owner and resp["negative"]:
            workflow.notify(db, [owner], "survey", f"Negative survey response: {workflow.account_name(db, aid)}",
                            f"{resp['survey_name']}: {resp['category'] or 'negative comment'}",
                            f"/surveys/responses/{resp['_id']}", aid, f"survey_negative:{resp['_id']}", now)
    from . import survey_projection  # V2 Phase 10: the result goes to the CRM (hidden ones after their day)
    survey_projection.after_response(db, dist, resp)
    ex_id = (dist.get("source") or {}).get("execution_id")
    if ex_id:  # a playbook step that waits for this survey moves on (it reads the result itself)
        from . import executions
        executions.on_survey_response(db, ex_id, dist, now)


def dismiss(db: Database, token: str, now: datetime | None = None) -> None:
    """"Not now" in an in-app survey: the invitation closes and counts toward the contact's quiet period."""
    now = now or utcnow()
    dist = survey_sends.by_token(db, token)
    if dist is None or dist["channel"] != "in_app":
        raise LookupError("survey link")
    db.survey_distributions.update_one({"_id": dist["_id"], "status": {"$in": list(survey_sends.OPEN)}},
                                       {"$set": {"status": "dismissed", "dismissed_on": now.date().isoformat()}})


# ---- reading ----------------------------------------------------------------------------------------

IDENTITY_ROLES = ("cs_leader", "cs_manager", "csm", "cs_ops")  # SURVEY_IDENTITY (ROLE_MAPPING)


def sees_identity(user) -> bool:
    return getattr(user, "role", None) in IDENTITY_ROLES


def visible(resp: dict, grant) -> bool:
    """Account-attributed responses follow the person's CRM grant. Fully anonymous ones carry no account and are
    readable by everyone who may read survey results."""
    return resp.get("account_id") is None or grant.sees(resp["account_id"])


def get_visible(db: Database, grant, response_id: str) -> dict:
    r = db.survey_responses.find_one({"_id": response_id})
    if r is None or not visible(r, grant):
        raise LookupError(response_id)
    return r


def for_account(db: Database, account_id: str, limit: int = 100) -> list[dict]:
    return list(db.survey_responses.find({"account_id": account_id}).sort("submitted_at", -1).limit(limit))


def latest_for_execution(db: Database, execution_id: str) -> dict | None:
    return db.survey_responses.find_one({"execution_id": execution_id}, sort=[("submitted_at", -1)])
