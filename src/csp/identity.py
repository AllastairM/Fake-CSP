"""Matching CSP users to CRM users (docs/phase-1/ROLE_MAPPING.md section 2).

A CSP user is linked to a CRM user only through their verified email: the CSP
looks the email up in the CRM user directory (as the integration user) and
stores the one active match as `crm_user_id`. Nobody can type a CRM user id by
hand, so an administrator cannot give a person someone else's CRM scope.

The match is re-checked at every sign-in. A lost match clears the link, and the
user then sees no CRM data and no account-scoped CSP data.
"""
from __future__ import annotations

from pymongo.database import Database

from .audit import audit
from .crm_client import CrmClient, CrmUnavailable, integration
from .db import utcnow
from .security import CurrentUser

DIRECTORY_FIELDS = ("email", "name", "role", "manager_id", "active")


def refresh_directory(db: Database, users: list[dict]) -> None:
    """Cache the CRM user directory (names, roles, managers; no other CRM data) in `crm_users`."""
    now = utcnow()
    for u in users:
        doc = {k: u.get(k) for k in DIRECTORY_FIELDS}
        doc["email"] = (doc["email"] or "").lower()
        db.crm_users.update_one({"_id": u["id"]}, {"$set": {**doc, "refreshed_at": now}}, upsert=True)


def find_crm_user(users: list[dict], email: str) -> dict | None:
    """The single active CRM user with this email (case-insensitive), or None."""
    wanted = email.strip().lower()
    matches = [u for u in users if (u.get("email") or "").lower() == wanted and u.get("active")]
    return matches[0] if len(matches) == 1 else None


def link_crm_user(db: Database, crm: CrmClient, user_doc: dict) -> dict:
    """Re-match `user_doc` to the CRM and update its link. Returns the updated document.

    If the CRM cannot be reached the stored link is left as it is (CRM calls fail anyway
    while it is down) and the skip is audited.
    """
    actor = CurrentUser.from_doc(user_doc)
    try:
        users = crm.list_users(integration(user_doc["_id"]))
    except CrmUnavailable:
        audit(db, actor, "crm_match_skipped", "user", user_doc["_id"], detail={"reason": "crm unavailable"})
        return user_doc
    refresh_directory(db, users)
    return _apply(db, actor, user_doc, users)


def link_all(db: Database, crm: CrmClient) -> int:
    """Re-match every active CSP user against one read of the CRM directory, by the same email
    rule as sign-in. Used before CSM assignment imports, so people who have not signed in yet
    are still recognised. Returns how many links changed. CrmUnavailable propagates."""
    users = crm.list_users(integration(None))
    refresh_directory(db, users)
    changed = 0
    for doc in db.users.find({"active": True}):
        after = _apply(db, None, doc, users)
        changed += after.get("crm_user_id") != doc.get("crm_user_id")
    return changed


def _apply(db: Database, actor, user_doc: dict, users: list[dict]) -> dict:
    previous = user_doc.get("crm_user_id")
    match = find_crm_user(users, user_doc["email"])
    if match:
        if match["id"] != previous:
            db.users.update_one({"_id": user_doc["_id"]},
                                {"$set": {"crm_user_id": match["id"], "crm_matched_at": utcnow()}})
            audit(db, actor, "crm_linked", "user", user_doc["_id"],
                  detail={"crm_user_id": match["id"], "previous": previous})
        else:
            db.users.update_one({"_id": user_doc["_id"]}, {"$set": {"crm_matched_at": utcnow()}})
    elif previous:
        db.users.update_one({"_id": user_doc["_id"]}, {"$unset": {"crm_user_id": "", "crm_matched_at": ""}})
        audit(db, actor, "crm_link_lost", "user", user_doc["_id"], detail={"previous": previous})
    return db.users.find_one({"_id": user_doc["_id"]})
