"""CSM assignment management (PRD 5.2; OWNERSHIP_AND_MIGRATION_PLAN sections 3.1 and 4).

The CSP is the authority for primary CSM, backup CSM and CS team. The CRM keeps a
read-only projection (`accounts.csm_id`, `cs_assignment`) for its own access rules,
written only through the outbox (`integration/outbox.py`).

Ownership moves at cutover, per the CRM's `csm_assignment` flag (`GET /meta`):

* **CRM owns** (import and shadow): the CSP copy mirrors the CRM. *Import* refreshes it
  from the synced cache (source `migration`), the worker repeats it every 15 minutes,
  and nobody can edit assignments in the CSP. Differences are reported, not projected.
* **CSP owns** (after cutover): authorised people change assignments here; every change
  writes the assignment, a history entry, an audit entry and an outbox message. The
  CRM's access, and so the CSP's, follows once the CRM confirms the projection.

Assignments are per account. "Apply to child sites" is an explicit bulk action.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from pymongo.database import Database

from ..access import Grant, expire
from ..audit import audit
from ..crm_client import CrmClient, CrmError
from ..db import as_utc, new_id, utcnow
from ..identity import link_all
from ..integration import outbox
from ..security import CurrentUser, Forbidden, in_scope, write_scope
from . import Invalid

ASSIGNABLE_ROLES = ("csm", "cs_manager")
MAX_BULK = 200
FORMER = "Former Customer"  # CSP-D-180: kept for history and revenue, never in a portfolio
META_TTL = timedelta(seconds=60)
FIELDS = ("primary_csm_id", "backup_csm_id", "cs_team_id")


# ---- ownership --------------------------------------------------------------------------------

def ownership(db: Database, crm: CrmClient, now: datetime | None = None, capability: str = "csm_assignment") -> str:
    """`crm`, `csp` or `unknown` (CRM unreachable and nothing known): who owns `capability` now.
    The CRM's flags (`GET /meta`) are cached for 60 seconds in `meta`."""
    now = now or utcnow()
    doc = db.meta.find_one({"_id": "crm_ownership"})
    if doc and now - as_utc(doc["fetched_at"]) < META_TTL:
        return doc["ownership"].get(capability, "crm")
    try:
        meta = crm.get_meta()
    except CrmError:
        return (doc or {}).get("ownership", {}).get(capability, "unknown")
    db.meta.replace_one({"_id": "crm_ownership"}, {"_id": "crm_ownership", "ownership": meta["ownership"],
                                                    "fetched_at": now}, upsert=True)
    return meta["ownership"].get(capability, "crm")


# ---- people and teams -------------------------------------------------------------------------

def csp_user_by_crm_id(db: Database) -> dict[str, dict]:
    return {u["crm_user_id"]: u for u in db.users.find({"crm_user_id": {"$exists": True, "$ne": None}})}


def team_member_ids(db: Database, user: CurrentUser) -> frozenset[str]:
    """CSP users on teams the user manages, plus CSP users whose CRM manager is the user."""
    ids = set()
    for t in db.cs_teams.find({"manager_id": user.id, "active": True}):
        ids.update(t.get("member_ids") or [])
    if user.crm_user_id:
        reports = [u["_id"] for u in db.crm_users.find({"manager_id": user.crm_user_id}, {"_id": 1})]
        ids.update(u["_id"] for u in db.users.find({"crm_user_id": {"$in": reports}}, {"_id": 1}))
    return frozenset(ids)


def candidates(db: Database, user: CurrentUser | None = None) -> list[dict]:
    """People an assignment may name: active CS staff linked to a CRM user (the CRM needs their id).
    A team-scoped manager may only choose their team and themselves."""
    query = {"role": {"$in": list(ASSIGNABLE_ROLES)}, "active": True, "crm_user_id": {"$exists": True, "$ne": None}}
    people = list(db.users.find(query).sort("name", 1))
    if user is not None and write_scope(user, "csm_assignment") == "team":
        allowed = team_member_ids(db, user) | {user.id}
        people = [p for p in people if p["_id"] in allowed]
    return people


def teams(db: Database) -> list[dict]:
    return list(db.cs_teams.find({"active": True}).sort("name", 1))


def names(db: Database) -> dict[str, str]:
    out = {u["_id"]: u["name"] for u in db.users.find({}, {"name": 1})}
    out.update({t["_id"]: t["name"] for t in db.cs_teams.find({}, {"name": 1})})
    return out


# ---- reading ----------------------------------------------------------------------------------

def get(db: Database, account_id: str) -> dict | None:
    return db.csm_assignments.find_one({"_id": account_id})


def history(db: Database, account_id: str, limit: int = 50) -> list[dict]:
    return list(db.csm_assignment_history.find({"account_id": account_id}).sort("effective_at", -1).limit(limit))


def scope_context(db: Database, user: CurrentUser, account: dict) -> dict:
    """Arguments for `security.in_scope` on this account."""
    a = get(db, account["id"]) or {}
    team_mgr = None
    if a.get("cs_team_id"):
        team_mgr = (db.cs_teams.find_one({"_id": a["cs_team_id"]}) or {}).get("manager_id")
    onboarding = None
    if account.get("onboarding_owner_id"):
        onboarding = (db.users.find_one({"crm_user_id": account["onboarding_owner_id"]}, {"_id": 1}) or {}).get("_id")
    return {"assignment": {"primary_csm_id": a.get("primary_csm_id"), "backup_csm_id": a.get("backup_csm_id"),
                           "cs_team_manager_id": team_mgr},
            "team_member_ids": team_member_ids(db, user) if user.role == "cs_manager" else frozenset(),
            "onboarding_owner_id": onboarding}


def may_write(db: Database, user: CurrentUser, obj: str, account: dict) -> bool:
    """Record-level write check for an account-scoped CSP object (ROLE_MAPPING section 4)."""
    if write_scope(user, obj) is None:
        return False
    return in_scope(user, obj, **scope_context(db, user, account))


def crm_values(record: dict, by_crm: dict[str, dict], team_by_name: dict[str, str]) -> dict:
    """The CRM's current assignment for an account, in CSP ids where the person is a CSP user."""
    cs = record.get("cs_assignment") or {}
    primary = cs.get("primary_csm_id") or record.get("csm_id")
    backup = cs.get("backup_csm_id")
    return {"primary_csm_id": (by_crm.get(primary) or {}).get("_id"), "backup_csm_id": (by_crm.get(backup) or {}).get("_id"),
            "cs_team_id": team_by_name.get(cs.get("cs_team")) if cs.get("cs_team") else None,
            "crm_primary_csm_id": primary, "crm_backup_csm_id": backup, "crm_version": cs.get("assignment_version")}


def differences(db: Database, grant: Grant) -> list[dict]:
    """Visible accounts where the CSP assignment and the CRM's copy differ. Former customers are left out: the CSP
    never assigns them (CSP-D-180), so a CSM the CRM still names on one is not a difference to resolve."""
    flt = grant.account_filter("account", key="_id")
    if flt is None:
        return []
    by_crm = csp_user_by_crm_id(db)
    team_by_name = {t["name"]: t["_id"] for t in db.cs_teams.find()}
    out = []
    for doc in db.crm_accounts.find({"deleted": False, "record.account_type": {"$ne": FORMER}, **flt}
                                    ).sort("record.display_name", 1):
        rec = doc["record"]
        crm = crm_values(rec, by_crm, team_by_name)
        csp = get(db, doc["_id"]) or {}
        if crm["crm_primary_csm_id"] is None and not csp.get("primary_csm_id"):
            continue
        fields = [f for f in ("primary_csm_id", "backup_csm_id") if (csp.get(f) or None) != crm[f]]
        unmatched = crm["crm_primary_csm_id"] and crm["primary_csm_id"] is None
        if fields or unmatched:
            out.append({"account_id": doc["_id"], "name": rec["display_name"], "fields": fields, "crm": crm,
                        "csp": csp, "unmatched": bool(unmatched)})
    return out


# ---- import (migration and shadow) ------------------------------------------------------------

def import_from_crm(db: Database, crm: CrmClient, actor, owner: str) -> dict:
    """Refresh the CSP copy from the synced CRM accounts (source `migration`).

    While the CRM owns assignment, every difference is overwritten by the CRM's value.
    After cutover only accounts the CSP has never assigned are imported, so the CSP's own
    decisions are never replaced. CSP users are re-matched to the CRM directory first (by
    email, as at sign-in), so CSMs who have not signed in yet are recognised."""
    try:
        link_all(db, crm)
    except CrmError:
        pass  # keep the links already stored; unmatched people are counted below
    now = utcnow()
    by_crm = csp_user_by_crm_id(db)
    team_by_name = {t["name"]: t["_id"] for t in db.cs_teams.find()}
    counts = {"imported": 0, "updated": 0, "unchanged": 0, "unmatched": 0, "skipped": 0}
    # CSP-D-180: former customers are kept for history but never put in a portfolio, so no assignment is imported
    for doc in db.crm_accounts.find({"deleted": False, "record.account_type": {"$ne": FORMER}}):
        rec = doc["record"]
        crm = crm_values(rec, by_crm, team_by_name)
        current = get(db, doc["_id"])
        if crm["crm_primary_csm_id"] is None and not current:
            continue
        if crm["crm_primary_csm_id"] and crm["primary_csm_id"] is None:
            counts["unmatched"] += 1
        if current and owner == "csp":
            counts["skipped"] += 1
            continue
        target = {f: crm[f] for f in FIELDS}
        crm_version = int(crm["crm_version"] or 0)
        if current and all(current.get(f) == target[f] for f in FIELDS):
            counts["unchanged"] += 1
            continue
        version = max(int((current or {}).get("version") or 0), crm_version)
        _bump_projection_floor(db, doc["_id"], version)
        assignment = {"_id": doc["_id"], **target, "crm_primary_csm_id": crm["crm_primary_csm_id"],
                      "effective_at": now, "assigned_by": "migration", "reason": "Imported from CRM",
                      "version": version, "projection_status": "synced" if crm_version else "not_projected",
                      "projected_version": crm_version or None, "outbox_id": None, "source": "migration",
                      "data_region": rec.get("data_region"), "updated_at": now}
        db.csm_assignments.replace_one({"_id": doc["_id"]}, assignment, upsert=True)
        _history(db, doc["_id"], current, target, now, "migration", "Imported from CRM", "migration",
                 rec.get("data_region"))
        counts["updated" if current else "imported"] += 1
    audit(db, actor, "csm_assignment_import", "csm_assignment", None, detail={**counts, "owner": owner})
    return counts


def _bump_projection_floor(db: Database, account_id: str, version: int) -> None:
    """The next projected version must be above anything the CRM already stores."""
    if version:
        db.projection_versions.update_one({"_id": f"csm_assignment:{account_id}", "seq": {"$lt": version}},
                                          {"$set": {"seq": version}})
        if not db.projection_versions.find_one({"_id": f"csm_assignment:{account_id}"}):
            db.projection_versions.insert_one({"_id": f"csm_assignment:{account_id}", "seq": version})


def _history(db: Database, account_id: str, before: dict | None, after: dict, at: datetime, by: str, reason: str,
             source: str, data_region: str | None) -> None:
    db.csm_assignment_history.insert_one({
        "_id": new_id("cah"), "account_id": account_id, "from": {f: (before or {}).get(f) for f in FIELDS},
        "to": {f: after.get(f) for f in FIELDS}, "effective_at": at, "assigned_by": by, "reason": reason,
        "source": source, "data_region": data_region})


# ---- changes (CSP owns) -----------------------------------------------------------------------

def change(db: Database, crm: CrmClient, user: CurrentUser, grant: Grant, account: dict, primary_csm_id: str | None,
           backup_csm_id: str | None, cs_team_id: str | None, reason: str) -> dict:
    """Change one account's assignment. Raises Forbidden or Invalid. Returns the new assignment."""
    if write_scope(user, "csm_assignment") is None:
        raise Forbidden()
    if not grant.sees(account["id"]):
        raise Forbidden("The CRM does not let you see this account.")
    if account.get("account_type") == FORMER and (primary_csm_id or backup_csm_id or cs_team_id):
        raise Invalid("Former customers are kept for history and are not put in a portfolio, so they cannot be "
                      "assigned a CSM or team.")
    owner = ownership(db, crm)
    if owner != "csp":
        raise Invalid("The CRM still owns CSM assignment. It moves to the CSP at cutover; until then "
                      "assignments are imported from the CRM and cannot be changed here.")
    if not user.crm_user_id:
        raise Invalid("Only a user linked to a CRM identity can change a CSM assignment.")
    ctx = scope_context(db, user, account)
    if not in_scope(user, "csm_assignment", **ctx):
        audit(db, user, "permission_denied", "csm_assignment", account["id"], detail={"action": "write"})
        raise Forbidden("You can change assignments only on your team's accounts.")
    reason = (reason or "").strip()
    if not 1 <= len(reason) <= 500:
        raise Invalid("Give a reason for the change (up to 500 characters).")
    primary_csm_id, backup_csm_id, cs_team_id = (primary_csm_id or None), (backup_csm_id or None), (cs_team_id or None)

    people = {p["_id"]: p for p in candidates(db, user)}
    for label, pid in (("Primary CSM", primary_csm_id), ("Backup CSM", backup_csm_id)):
        if pid and pid not in people:
            raise Invalid(f"{label}: choose an active CSM linked to the CRM{' on your team' if write_scope(user, 'csm_assignment') == 'team' else ''}.")
    if backup_csm_id and not primary_csm_id:
        raise Invalid("A backup CSM needs a primary CSM.")
    if primary_csm_id and primary_csm_id == backup_csm_id:
        raise Invalid("The primary and backup CSM must be different people.")
    team = None
    if cs_team_id:
        team = db.cs_teams.find_one({"_id": cs_team_id, "active": True})
        if not team:
            raise Invalid("Choose an active CS team.")
    current = get(db, account["id"]) or {}
    target = {"primary_csm_id": primary_csm_id, "backup_csm_id": backup_csm_id, "cs_team_id": cs_team_id}
    if all((current.get(f) or None) == target[f] for f in FIELDS):
        raise Invalid("Nothing changed.")
    entry = outbox.queue_csm_assignment(
        db, user, account["id"], people[primary_csm_id]["crm_user_id"] if primary_csm_id else None, reason,
        backup_csm_id=people[backup_csm_id]["crm_user_id"] if backup_csm_id else None,
        cs_team=team["name"] if team else None)
    now = utcnow()
    version = entry["body"]["assignment_version"]
    doc = {"_id": account["id"], **target,
           "crm_primary_csm_id": people[primary_csm_id]["crm_user_id"] if primary_csm_id else None,
           "effective_at": now, "assigned_by": user.id, "reason": reason, "version": version,
           "projection_status": "pending", "projected_version": current.get("projected_version"),
           "outbox_id": entry["_id"], "source": "csp", "data_region": account.get("data_region"), "updated_at": now}
    db.csm_assignments.replace_one({"_id": account["id"]}, doc, upsert=True)
    _history(db, account["id"], current, target, now, user.id, reason, "csp", account.get("data_region"))
    audit(db, user, "csm_assignment_changed", "account", account["id"],
          changes={f: {"from": current.get(f), "to": target[f]} for f in FIELDS if current.get(f) != target[f]},
          detail={"version": version, "outbox_id": entry["_id"]})
    return doc


def bulk_change(db: Database, crm: CrmClient, user: CurrentUser, grant: Grant, accounts: list[dict],
                primary_csm_id: str | None, backup_csm_id: str | None, cs_team_id: str | None,
                reason: str) -> list[dict]:
    """One change per account, so a refusal on one leaves the others done (with a result for each)."""
    if not accounts:
        raise Invalid("Select at least one account.")
    if len(accounts) > MAX_BULK:
        raise Invalid(f"Reassign at most {MAX_BULK} accounts at a time.")
    results = []
    for acc in accounts:
        try:
            change(db, crm, user, grant, acc, primary_csm_id, backup_csm_id, cs_team_id, reason)
            results.append({"account_id": acc["id"], "name": acc["display_name"], "ok": True, "message": "Queued"})
        except (Invalid, Forbidden) as exc:
            results.append({"account_id": acc["id"], "name": acc["display_name"], "ok": False,
                            "message": getattr(exc, "message", str(exc))})
    return results


def on_projection(db: Database, entry: dict, status: str) -> None:
    """Outbox hook: record how the CRM answered a CSM assignment projection."""
    version = entry["body"].get("assignment_version")
    state = {"sent": "synced", "superseded": "superseded", "failed": "failed"}.get(status)
    if not state:
        return
    upd = {"projection_status": state}
    if state == "synced":
        upd["projected_version"] = version
    db.csm_assignments.update_one({"_id": entry["account_id"], "version": version}, {"$set": upd})
    if state == "synced":
        expire(db, assigned_only=True)  # who can see the account in the CRM has changed


def workload(db: Database, grant: Grant) -> list[dict]:
    """Visible accounts per primary CSM (and unassigned customers)."""
    flt = grant.account_filter("account", key="_id")
    if flt is None:
        return []
    ids = [d["_id"] for d in db.crm_accounts.find({"deleted": False, "record.account_type": "Customer", **flt},
                                                  {"_id": 1})]
    per: dict[str | None, int] = {}
    assigned = {a["_id"]: a.get("primary_csm_id") for a in db.csm_assignments.find({"_id": {"$in": ids}})}
    for aid in ids:
        key = assigned.get(aid)
        per[key] = per.get(key, 0) + 1
    who = names(db)
    rows = [{"user_id": k, "name": who.get(k, k) if k else "Unassigned", "accounts": n} for k, n in per.items()]
    return sorted(rows, key=lambda r: (r["user_id"] is None, -r["accounts"], r["name"]))


def recent_changes(db: Database, grant: Grant, limit: int = 20) -> list[dict]:
    flt = grant.account_filter("account")
    if flt is None:
        return []
    rows = list(db.csm_assignment_history.find({"source": "csp", **flt}).sort("effective_at", -1).limit(limit))
    titles = {d["_id"]: d["record"]["display_name"] for d in db.crm_accounts.find(
        {"_id": {"$in": [r["account_id"] for r in rows]}, "deleted": False}, {"record.display_name": 1})}
    for r in rows:
        r["account_name"] = titles.get(r["account_id"], r["account_id"])
    return rows
