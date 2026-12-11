"""Guide Phase 7: renewal assessments and the renewal dashboard (PRD 9.3).

The CRM owns the commercial renewal: date, ARR, forecast and outcome. The CSP owns one assessment per CRM
renewal: risk, confidence, sentiment, strategy, next action, owner, notes and review date. An assessment stores
the CRM renewal's id and nothing commercial, so it can never disagree with or duplicate the CRM's renewal; pages
read the renewal itself from the CRM cache, filtered by the person's grant.

A suggested risk is worked out by rules from verified facts (CSP health, CRM forecast confidence) and Phase 6
AI signals, each reason labelled with its source. It is a suggestion: only a person sets the risk."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..access import Grant
from ..audit import audit
from ..db import new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, sensitive
from .assignments import may_write

RISKS = ("low", "medium", "high")
SENTIMENTS = ("positive", "neutral", "negative")
OPEN_OUTCOMES = ("Open", "Delayed")
FIELDS = ("risk", "confidence", "sentiment", "strategy", "next_action", "owner_id", "notes", "review_date")
WINDOWS = ((30, "Next 30 days"), (90, "31 to 90 days"), (None, "Later"))
OWNER_ROLES = ("csm", "cs_manager", "cs_leader")


def _days(value, today: date) -> int | None:
    try:
        return (date.fromisoformat(str(value)[:10]) - today).days
    except ValueError:
        return None


def window(days: int | None) -> str:
    if days is None:
        return "Unknown"
    if days < 0:
        return "Overdue"
    for limit, name in WINDOWS:
        if limit is None or days <= limit:
            return name
    return "Later"


def suggestion(db: Database, grant: Grant, account_id: str, renewal: dict) -> dict:
    """Rules, not AI: the highest risk any reason gives, with each reason's source."""
    from . import health, intelligence
    reasons = []
    cur = health.current(db, account_id)
    status = (cur or {}).get("status")
    if status in ("Critical", "At Risk"):
        reasons.append({"risk": "high", "text": f"Health is {status}", "source": "CSP health score",
                        "label": "verified_fact"})
    elif status == "Monitor":
        reasons.append({"risk": "medium", "text": "Health is Monitor", "source": "CSP health score",
                        "label": "verified_fact"})
    conf = renewal.get("forecast_confidence")
    if conf == "Low":
        reasons.append({"risk": "high", "text": "The CRM forecast confidence is Low", "source": "CRM renewal",
                        "label": "verified_fact"})
    elif conf == "Medium":
        reasons.append({"risk": "medium", "text": "The CRM forecast confidence is Medium", "source": "CRM renewal",
                        "label": "verified_fact"})
    intel = db.intelligence_current.find_one({"_id": account_id}) or {}
    risky = [s for s in intel.get("signals") or [] if s.get("kind") == "renewal"
             and intelligence.visible(s, grant, account_id)]
    if risky:
        reasons.append({"risk": "medium", "text": risky[0]["text"], "source": "Customer Intelligence",
                        "label": "ai_interpretation"})
    risk = max((r["risk"] for r in reasons), key=RISKS.index, default="low")
    return {"risk": risk, "reasons": reasons}


def get(db: Database, renewal_id: str) -> dict | None:
    return db.renewal_assessments.find_one({"crm_renewal_id": renewal_id})


def _renewal(db: Database, grant: Grant, renewal_id: str) -> dict:
    doc = db.crm_renewals.find_one({"_id": renewal_id, "deleted": False})
    if doc is None or not grant.sees(doc["account_id"], "renewal"):
        raise LookupError(renewal_id)
    return doc


def _check_write(db: Database, user: CurrentUser, grant: Grant, account: dict) -> None:
    if not grant.sees(account["id"], "renewal"):
        raise Forbidden("The CRM does not let you see this account's renewals.")
    if not may_write(db, user, "renewal_assessment", account):
        audit(db, user, "permission_denied", "renewal_assessment", account["id"], detail={"action": "write"})
        raise Forbidden("You cannot assess renewals on this account.")


def owners(db: Database) -> list[dict]:
    return list(db.users.find({"role": {"$in": list(OWNER_ROLES)}, "active": {"$ne": False}},
                              {"name": 1, "role": 1}).sort("name", 1))


def _parse(db: Database, form: dict, today: date) -> dict:
    if form.get("risk") not in RISKS:
        raise Invalid("Choose a risk: low, medium or high.")
    try:
        confidence = int(form.get("confidence") or "")
    except ValueError:
        confidence = -1
    if not 0 <= confidence <= 100:
        raise Invalid("Confidence must be a whole number from 0 to 100.")
    if form.get("sentiment") not in SENTIMENTS:
        raise Invalid("Choose the customer's sentiment.")
    try:
        review = date.fromisoformat(form.get("review_date") or "")
    except ValueError:
        raise Invalid("Give a review date.") from None
    if review < today:
        raise Invalid("The review date cannot be in the past.")
    owner = form.get("owner_id") or ""
    if owner not in {u["_id"] for u in owners(db)}:
        raise Invalid("Choose an owner from Customer Success.")
    out = {"risk": form["risk"], "confidence": confidence, "sentiment": form["sentiment"], "owner_id": owner,
           "review_date": review.isoformat()}
    for key, limit in (("strategy", 2000), ("next_action", 500), ("notes", 4000)):
        text = (form.get(key) or "").strip()
        if len(text) > limit:
            raise Invalid(f"Keep the {key.replace('_', ' ')} to {limit} characters.")
        found = sensitive.scan(text)
        if found:
            raise Invalid(f"The {key.replace('_', ' ')} looks like it contains "
                          f"{', '.join(sensitive.LABELS[c] for c in found)}. Remove it before saving.")
        out[key] = text or None
    if not out["next_action"]:
        raise Invalid("Give the next action.")
    return out


def save(db: Database, user: CurrentUser, grant: Grant, account: dict, renewal_id: str, form: dict) -> dict:
    """Create or update the one assessment for this CRM renewal. `form['version']` guards against two people
    saving over each other; every version is kept."""
    _check_write(db, user, grant, account)
    ren = _renewal(db, grant, renewal_id)
    if ren["account_id"] != account["id"]:
        raise LookupError(renewal_id)
    if (ren["record"] or {}).get("outcome") not in OPEN_OUTCOMES:
        raise Invalid("The CRM has closed this renewal, so its assessment is read-only.")
    now = utcnow()
    fields = _parse(db, form, now.date())
    version = int(form.get("version") or 0)
    before = get(db, renewal_id)
    if before is None:
        if version != 0:
            raise Invalid("This assessment was removed or never saved. Reload the page.")
        doc = {"_id": new_id("ras"), "crm_renewal_id": renewal_id, "account_id": account["id"],
               "crm_contract_id": (ren["record"] or {}).get("contract_id"), "current_arr_ref": f"crm_renewals:{renewal_id}",
               **fields, "version": 1, "created_at": now, "created_by": user.id, "updated_at": now, "updated_by": user.id}
        try:
            db.renewal_assessments.insert_one(doc)
        except DuplicateKeyError:
            raise Invalid("Someone assessed this renewal while you were editing. Reload it and try again.") from None
        changes = {k: {"from": None, "to": v} for k, v in fields.items()}
    else:
        if version != before["version"]:
            raise Invalid("Someone changed this assessment while you were editing. Reload it and try again.")
        changes = {k: {"from": before.get(k), "to": v} for k, v in fields.items() if before.get(k) != v}
        if not changes:
            return before
        res = db.renewal_assessments.update_one({"_id": before["_id"], "version": version}, {
            "$set": {**fields, "updated_at": now, "updated_by": user.id}, "$inc": {"version": 1}})
        if not res.matched_count:
            raise Invalid("Someone changed this assessment while you were editing. Reload it and try again.")
        doc = get(db, renewal_id)
    db.renewal_assessment_history.insert_one({"_id": new_id("rah"), "assessment_id": doc["_id"],
                                              "crm_renewal_id": renewal_id, "account_id": account["id"],
                                              "version": doc["version"], **fields, "at": now, "by": user.id})
    audit(db, user, "renewal_assessed", "renewal_assessment", doc["_id"],
          changes={k: v for k, v in changes.items() if k not in ("strategy", "notes")},
          detail={"crm_renewal_id": renewal_id, "account_id": account["id"], "version": doc["version"]})
    from . import intelligence
    intelligence.enqueue(db, account["id"], "renewal assessment changed")
    return doc


def history(db: Database, renewal_id: str, limit: int = 20) -> list[dict]:
    return list(db.renewal_assessment_history.find({"crm_renewal_id": renewal_id}).sort("version", -1).limit(limit))


def _row(db: Database, grant: Grant, doc: dict, names: dict, assessment: dict | None, today: date,
         people: dict) -> dict:
    rec = grant.redact("renewal", doc["record"])
    days = _days(rec.get("renewal_date"), today)
    review = (assessment or {}).get("review_date")
    return {"id": doc["_id"], "account_id": doc["account_id"], "name": names.get(doc["account_id"], doc["account_id"]),
            "renewal": rec, "days": days, "window": window(days), "assessment": assessment,
            "owner_name": people.get((assessment or {}).get("owner_id")),
            "review_overdue": bool(review and review < today.isoformat()),
            "open": rec.get("outcome") in OPEN_OUTCOMES,
            "suggestion": suggestion(db, grant, doc["account_id"], rec) if rec.get("outcome") in OPEN_OUTCOMES else None}


def for_account(db: Database, user: CurrentUser, grant: Grant, account: dict) -> list[dict] | None:
    if not can(user, "renewal_assessment") or not grant.sees(account["id"], "renewal"):
        return None
    today = utcnow().date()
    people = {u["_id"]: u["name"] for u in db.users.find({}, {"name": 1})}
    docs = list(db.crm_renewals.find({"deleted": False, "account_id": account["id"]}).sort("record.renewal_date", 1))
    found = {a["crm_renewal_id"]: a for a in db.renewal_assessments.find({"crm_renewal_id": {"$in": [d["_id"] for d in docs]}})}
    return [_row(db, grant, d, {account["id"]: account.get("display_name")}, found.get(d["_id"]), today, people)
            for d in docs]


def dashboard(db: Database, grant: Grant, horizon_days: int, risk: str = "", win: str = "", owner: str = "",
              assessed: str = "", now: datetime | None = None) -> dict:
    """Open CRM renewals within the horizon (and any overdue), with their assessments, filtered for the grant."""
    today = (now or utcnow()).date()
    flt = grant.account_filter("renewal")
    if flt is None:
        return {"rows": [], "counts": {}, "denied": True}
    until = (today + timedelta(days=horizon_days)).isoformat()
    docs = list(db.crm_renewals.find({"deleted": False, "record.outcome": {"$in": list(OPEN_OUTCOMES)},
                                      "record.renewal_date": {"$lte": until}, **flt}).sort("record.renewal_date", 1))
    names = {d["_id"]: d["record"].get("display_name") for d in db.crm_accounts.find(
        {"_id": {"$in": sorted({d["account_id"] for d in docs})}}, {"record.display_name": 1})}
    found = {a["crm_renewal_id"]: a for a in db.renewal_assessments.find(
        {"crm_renewal_id": {"$in": [d["_id"] for d in docs]}})}
    people = {u["_id"]: u["name"] for u in db.users.find({}, {"name": 1})}
    rows = [_row(db, grant, d, names, found.get(d["_id"]), today, people) for d in docs]
    counts = {"total": len(rows), "assessed": sum(1 for r in rows if r["assessment"]),
              "unassessed_90": sum(1 for r in rows if not r["assessment"] and (r["days"] or 0) <= 90),
              "review_overdue": sum(1 for r in rows if r["review_overdue"]),
              "overdue": sum(1 for r in rows if r["window"] == "Overdue"),
              "by_risk": {k: sum(1 for r in rows if (r["assessment"] or {}).get("risk") == k) for k in RISKS},
              "by_window": {name: sum(1 for r in rows if r["window"] == name)
                            for name in ("Overdue", *(n for _, n in WINDOWS))}}
    if grant.commercial:
        counts["arr_by_risk"] = {k: sum(r["renewal"].get("current_arr_usd") or 0 for r in rows
                                        if (r["assessment"] or {}).get("risk") == k) for k in RISKS}
        counts["arr_unassessed"] = sum(r["renewal"].get("current_arr_usd") or 0 for r in rows if not r["assessment"])
        counts["arr_total"] = sum(r["renewal"].get("current_arr_usd") or 0 for r in rows)
    shown = [r for r in rows if (not risk or (r["assessment"] or {}).get("risk") == risk
                                 or (risk == "none" and not r["assessment"]))
             and (not win or r["window"] == win) and (not owner or (r["assessment"] or {}).get("owner_id") == owner)
             and (not assessed or (assessed == "yes") == bool(r["assessment"]))]
    return {"rows": shown, "counts": counts, "denied": False, "horizon_days": horizon_days}
