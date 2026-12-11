"""Shared pieces of the guide Phase 8 workflow layer: who a step is for, notifications, internal email and
text checks.

People in playbook steps and automation actions are chosen by *selector*, never typed in, so a template
works on any account: ``account_csm`` (primary CSM), ``backup_csm``, ``team_manager`` (manager of the
account's CS team), ``execution_owner``, ``cs_leaders``, ``cs_ops`` or ``user:<csp id>``. A selector that
names nobody on an account (no backup CSM, say) falls back to the primary CSM, then the team manager.

Email is internal only in this phase (CSP users, never customer contacts). No email provider is approved
yet, so the `log` sender records each message in `email_outbox` as `logged`; Phase 10 plugs in the
approved provider behind the same queue.
"""
from __future__ import annotations

from datetime import datetime

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..audit import audit
from ..db import new_id, utcnow
from . import Invalid, sensitive, workqueue

SELECTORS = {
    "account_csm": "Primary CSM", "backup_csm": "Backup CSM", "team_manager": "CS team manager",
    "execution_owner": "Playbook owner", "cs_leaders": "CS leaders", "cs_ops": "CS Operations",
}
OWNER_SELECTORS = ("account_csm", "backup_csm", "team_manager", "execution_owner")
WORK_ROLES = ("csm", "cs_manager", "cs_leader", "cs_ops", "onboarding")
EMAIL_MODE = "log"


def selector_label(db: Database, sel: str | None) -> str:
    if not sel:
        return "—"
    if sel.startswith("user:"):
        u = db.users.find_one({"_id": sel[5:]}, {"name": 1})
        return (u or {}).get("name") or "Unknown person"
    return SELECTORS.get(sel, sel)


def people(db: Database) -> list[dict]:
    """CSP users who can own work."""
    return list(db.users.find({"role": {"$in": list(WORK_ROLES)}, "active": True}, {"name": 1, "role": 1})
                .sort("name", 1))


def check_selector(db: Database, sel: str | None, owner_only: bool = False) -> str:
    sel = (sel or "").strip()
    allowed = OWNER_SELECTORS if owner_only else tuple(SELECTORS)
    if sel in allowed:
        return sel
    if sel.startswith("user:") and db.users.find_one({"_id": sel[5:], "active": True,
                                                      "role": {"$in": list(WORK_ROLES)}}):
        return sel
    raise Invalid("Choose who this is for.")


def _assignment_people(db: Database, account_id: str | None) -> dict:
    a = db.csm_assignments.find_one({"_id": account_id}) if account_id else None
    a = a or {}
    mgr = None
    if a.get("cs_team_id"):
        mgr = (db.cs_teams.find_one({"_id": a["cs_team_id"]}) or {}).get("manager_id")
    return {"account_csm": a.get("primary_csm_id"), "backup_csm": a.get("backup_csm_id"), "team_manager": mgr}


def _active(db: Database, uid: str | None) -> str | None:
    return uid if uid and db.users.find_one({"_id": uid, "active": True}, {"_id": 1}) else None


def resolve_person(db: Database, sel: str | None, account_id: str | None, execution_owner: str | None = None) -> str | None:
    """One CSP user id for an owner selector, with the fallbacks described above."""
    sel = sel or "account_csm"
    found = _assignment_people(db, account_id)
    if sel.startswith("user:"):
        uid = _active(db, sel[5:])
    elif sel == "execution_owner":
        uid = _active(db, execution_owner)
    else:
        uid = _active(db, found.get(sel))
    return uid or _active(db, found["account_csm"]) or _active(db, found["team_manager"]) or _active(db, execution_owner)


def resolve_recipients(db: Database, sels: list[str], account_id: str | None, execution_owner: str | None = None) -> list[str]:
    out: list[str] = []
    for sel in sels or []:
        if sel in ("cs_leaders", "cs_ops"):
            role = "cs_leader" if sel == "cs_leaders" else "cs_ops"
            ids = [u["_id"] for u in db.users.find({"role": role, "active": True}, {"_id": 1})]
        else:
            ids = [resolve_person(db, sel, account_id, execution_owner)]
        out.extend(i for i in ids if i and i not in out)
    return out


def clean_text(value, label: str, limit: int, required: bool = False) -> str | None:
    text = str(value or "").strip()
    if required and not text:
        raise Invalid(f"Give the {label}.")
    if len(text) > limit:
        raise Invalid(f"Keep the {label} to {limit} characters.")
    found = sensitive.scan(text)
    if found:
        raise Invalid(f"The {label} looks like it contains {', '.join(sensitive.LABELS[c] for c in found)}. "
                      "Remove it before saving.")
    return text or None


def actor(db: Database, uid: str | None) -> dict | None:
    """An audit actor for a CSP user id (None is the system)."""
    if not uid:
        return None
    u = db.users.find_one({"_id": uid}, {"name": 1}) or {}
    return {"id": uid, "name": u.get("name")}


def account_name(db: Database, account_id: str | None) -> str:
    acc = db.crm_accounts.find_one({"_id": account_id}, {"record.display_name": 1}) if account_id else None
    return ((acc or {}).get("record") or {}).get("display_name") or (account_id or "")


def data_region(db: Database, account_id: str | None) -> str | None:
    acc = db.crm_accounts.find_one({"_id": account_id}, {"record.data_region": 1}) if account_id else None
    return ((acc or {}).get("record") or {}).get("data_region")


def notify(db: Database, user_ids: list[str], kind: str, title: str, detail: str | None, link: str | None,
           account_id: str | None, key: str, now: datetime | None = None) -> int:
    """One notification per person; `key` makes repeating the same step a no-op."""
    now = now or utcnow()
    n = 0
    for uid in user_ids:
        try:
            db.notifications.insert_one({"_id": new_id("ntf"), "user_id": uid, "kind": kind, "title": title[:200],
                                         "detail": (detail or "")[:500] or None, "link": link,
                                         "account_id": account_id, "severity": "info", "at": now,
                                         "read_at": None, "dedupe_key": f"{key}:{uid}"})
            n += 1
        except DuplicateKeyError:
            continue
    return n


def queue_email(db: Database, user_ids: list[str], subject: str, body: str, key: str, account_id: str | None,
                source: dict, now: datetime | None = None) -> str | None:
    """Record an internal email and queue its delivery. Returns None when `key` was already queued."""
    now = now or utcnow()
    users = list(db.users.find({"_id": {"$in": user_ids}, "active": True}, {"email": 1}))
    doc = {"_id": new_id("eml"), "key": key, "to_user_ids": [u["_id"] for u in users],
           "to": [u["email"] for u in users], "subject": subject[:200], "body": body[:4000],
           "account_id": account_id, "source": source, "status": "queued", "created_at": now, "sent_at": None,
           "mode": EMAIL_MODE}
    try:
        db.email_outbox.insert_one(doc)
    except DuplicateKeyError:
        return None
    workqueue.enqueue(db, "email.send", {"email_id": doc["_id"]}, dedupe_key=f"email:{doc['_id']}",
                      account_id=account_id, now=now)
    return doc["_id"]


@workqueue.handler("email.send", "Send an internal email")
def _send_email(db: Database, item: dict, now: datetime) -> None:
    email = db.email_outbox.find_one({"_id": item["args"]["email_id"]})
    if email is None or email["status"] != "queued":
        return
    if not email["to"]:
        db.email_outbox.update_one({"_id": email["_id"]}, {"$set": {"status": "failed", "error": "no recipients"}})
        return
    # No provider is approved yet (Phase 10): the log sender records delivery without sending.
    db.email_outbox.update_one({"_id": email["_id"], "status": "queued"},
                               {"$set": {"status": "logged", "sent_at": now}})
    audit(db, None, "email_logged", "email", email["_id"], detail={"recipients": len(email["to"])})
