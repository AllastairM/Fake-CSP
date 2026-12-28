"""CSP-owned work on an account: contact relationship context and CS activities (PRD 5.4, 5.6).

Contact identity stays in the CRM. The CSP keeps only its own relationship context
(`contact_relationships`) next to it and never overwrites a CRM contact field.
Activities are notes, meetings, calls and emails logged in the CSP (`activities`);
the text is CSP-authored. Both need the account in the person's access grant plus the
object's CSP write rule (W, WT team, WA assigned), checked here, not in templates.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone

from pymongo.database import Database

from ..access import Grant
from ..audit import audit
from ..db import new_id, utcnow
from ..security import CurrentUser, Forbidden
from . import Invalid
from .assignments import may_write

RELATIONSHIP_ROLES = {"executive_sponsor": "Executive sponsor", "champion": "Champion",
                      "decision_maker": "Decision maker", "primary_relationship": "Primary relationship contact"}
RELATIONSHIP_STATUSES = ("strong", "neutral", "weak", "unknown")
ACTIVITY_TYPES = {"meeting": "Meeting", "call": "Call", "email": "Email", "note": "Note"}


def _check(db: Database, user: CurrentUser, grant: Grant, obj: str, account: dict) -> None:
    if not grant.sees(account["id"]):
        raise Forbidden("The CRM does not let you see this account.")
    if not may_write(db, user, obj, account):
        audit(db, user, "permission_denied", obj, account["id"], detail={"action": "write"})
        raise Forbidden("You cannot change this on this account.")


def _parse_day(value: str | None, label: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Invalid(f"{label}: use the date picker (YYYY-MM-DD).") from None


def set_relationship(db: Database, user: CurrentUser, grant: Grant, account: dict, contact: dict | None,
                     roles: list[str], status: str, last_engagement: str | None) -> dict:
    _check(db, user, grant, "contact_relationship", account)
    if contact is None:
        raise Invalid("That contact is not linked to this account.")
    roles = sorted(set(r for r in roles if r))
    if any(r not in RELATIONSHIP_ROLES for r in roles):
        raise Invalid("Unknown relationship role.")
    if status not in RELATIONSHIP_STATUSES:
        raise Invalid("Choose a relationship status.")
    day = _parse_day(last_engagement, "Last engagement")
    if day and day > utcnow().date():
        raise Invalid("Last engagement cannot be in the future.")
    key = {"account_id": account["id"], "contact_id": contact["id"]}
    before = db.contact_relationships.find_one(key) or {}
    doc = {**key, "roles": roles, "relationship_status": status,
           "last_engagement_on": day.isoformat() if day else None, "updated_by": user.id, "updated_at": utcnow(),
           "data_region": account.get("data_region")}
    db.contact_relationships.update_one(key, {"$set": doc, "$setOnInsert": {"_id": new_id("crl")}}, upsert=True)
    audit(db, user, "contact_relationship_updated", "account", account["id"],
          changes={k: {"from": before.get(k), "to": doc[k]} for k in ("roles", "relationship_status",
                                                                       "last_engagement_on") if before.get(k) != doc[k]},
          detail={"contact_id": contact["id"]})
    from . import intelligence
    from .health import enqueue
    enqueue(db, account["id"], "relationship changed")
    intelligence.enqueue(db, account["id"], "relationship changed")
    return doc


def add_activity(db: Database, user: CurrentUser, grant: Grant, account: dict, kind: str, subject: str, body: str,
                 occurred_on: str | None) -> dict:
    _check(db, user, grant, "cs_activity", account)
    if kind not in ACTIVITY_TYPES:
        raise Invalid("Choose an activity type.")
    subject, body = (subject or "").strip(), (body or "").strip()
    if not 1 <= len(subject) <= 200:
        raise Invalid("Give the activity a subject (up to 200 characters).")
    if len(body) > 5000:
        raise Invalid("Keep notes under 5,000 characters.")
    day = _parse_day(occurred_on, "Date") or utcnow().date()
    if day > utcnow().date():
        raise Invalid("Log activities that have happened; plan future work as a task (guide Phase 8).")
    occurred = utcnow() if day == utcnow().date() else datetime.combine(day, time(12), tzinfo=timezone.utc)
    doc = {"_id": new_id("act"), "account_id": account["id"], "type": kind, "subject": subject, "body": body,
           "occurred_at": occurred, "user_id": user.id, "created_at": utcnow(), "data_region": account.get("data_region"),
           "version": 1}
    db.activities.insert_one(doc)
    audit(db, user, "activity_created", "account", account["id"], detail={"activity_id": doc["_id"], "type": kind})
    from . import intelligence
    from .health import enqueue
    enqueue(db, account["id"], f"{kind} logged")
    intelligence.enqueue(db, account["id"], f"{kind} logged")
    return doc


def activities(db: Database, account_id: str, limit: int = 200) -> list[dict]:
    """The account's activities; archived ones (V2 Phase 11) are left out."""
    return list(db.activities.find({"account_id": account_id, "archived_at": None}).sort("occurred_at", -1)
                .limit(limit))
