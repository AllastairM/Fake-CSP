"""Success plans (PRD 10.5, guide Phase 8). One plan per account, owned by the CSP after the success plan
cutover (OWNERSHIP_AND_MIGRATION_PLAN 2.4 and 4.1).

A plan holds customer objectives (each with its desired outcome, success metric, baseline, target, current
value, owner, target date, status, progress and evidence) and milestones (owner, target date, status,
evidence, optionally under an objective). Progress is worked out, never typed: the average of the
objectives' progress and the share of milestones done.

Every change is saved with optimistic locking (`version`) and a full snapshot in `success_plan_history`.

**Cutover.** Until the CRM's `success_plans` flag says `csp`, the CRM is the owner: CS Ops imports the
CRM's plans (`source: migration`) and the CSP shows them read-only (the shadow step). Once the flag is
`csp`, CSP users edit plans here and the CRM shows a link. A re-import never overwrites a plan the CSP has
changed since it was imported.
"""
from __future__ import annotations

import copy
from datetime import date, datetime

from pymongo.database import Database

from .. import residency
from ..access import Grant
from ..audit import audit, diff
from ..crm_client import CrmClient, integration
from ..db import new_id, utcnow
from ..integration.cache import KEPT_ACCOUNT_TYPES
from ..security import CurrentUser, Forbidden, can
from . import Invalid, workflow
from .assignments import may_write, ownership

PLAN_STATUSES = ("draft", "active", "at_risk", "achieved", "closed")
OBJECTIVE_STATUSES = ("not_started", "on_track", "at_risk", "achieved", "missed")
MILESTONE_STATUSES = ("planned", "done", "missed")
LABELS = {"draft": "Draft", "active": "Active", "at_risk": "At risk", "achieved": "Achieved", "closed": "Closed",
          "not_started": "Not started", "on_track": "On track", "missed": "Missed", "planned": "Planned",
          "done": "Done"}
CRM_STATUS = {"On Track": "on_track", "At Risk": "at_risk", "Achieved": "achieved", "Missed": "missed"}


def get(db: Database, account_id: str) -> dict | None:
    return db.success_plans.find_one({"account_id": account_id})


def progress(plan: dict | None) -> int | None:
    if not plan:
        return None
    parts = []
    objs = plan.get("objectives") or []
    if objs:
        parts.append(sum(100 if o.get("status") == "achieved" else int(o.get("progress_pct") or 0) for o in objs)
                     / len(objs))
    ms = plan.get("milestones") or []
    if ms:
        parts.append(100 * sum(1 for m in ms if m.get("status") == "done") / len(ms))
    return round(sum(parts) / len(parts)) if parts else 0


def owner_flag(db: Database, crm: CrmClient) -> str:
    return ownership(db, crm, capability="success_plans")


def _check(db: Database, user: CurrentUser, grant: Grant, account: dict, flag: str, action: str) -> None:
    if not grant.sees(account["id"]):
        raise LookupError(account["id"])
    if flag != "csp":
        raise Invalid("The CRM still owns success plans. Plans are read-only here until the success plan cutover.")
    if not can(user, "success_plan") or not may_write(db, user, "success_plan", account):
        audit(db, user, "permission_denied", "success_plan", account["id"], detail={"action": action})
        raise Forbidden("You cannot change this account's success plan.")


def _date(value, label: str, required: bool = False) -> str | None:
    if not value:
        if required:
            raise Invalid(f"Give the {label}.")
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        raise Invalid(f"Give the {label} as a date.") from None


def _person(db: Database, value: str | None, fallback: str) -> str:
    uid = value or fallback
    if uid not in {p["_id"] for p in workflow.people(db)}:
        raise Invalid("Choose an owner from Customer Success.")
    return uid


def _commit(db: Database, user: CurrentUser | None, account_id: str, plan: dict | None, new: dict, action: str,
            expected: int | str | None, now: datetime) -> dict:
    """Save `new` (a whole plan) if `plan` is still the stored version; keep a snapshot."""
    if plan is not None and plan.get("archived_at") and action != "restored":
        raise Invalid("This success plan is archived. Restore it before changing it.")
    if plan is not None and expected not in (None, "") and int(expected) != plan["version"]:
        raise Invalid("Someone else changed this success plan while you were editing. Reload and try again.")
    new["version"] = (plan or {}).get("version", 0) + 1
    new["updated_at"], new["updated_by"] = now, getattr(user, "id", None)
    if plan is None:
        new.setdefault("_id", new_id("spl"))
        new.setdefault("created_at", now)
        new.setdefault("created_by", getattr(user, "id", None))
        db.success_plans.insert_one(new)
    else:
        res = db.success_plans.replace_one({"_id": plan["_id"], "version": plan["version"]}, new)
        if not res.modified_count:
            raise Invalid("Someone else changed this success plan while you were editing. Reload and try again.")
    snap = copy.deepcopy(new)
    snap["plan_id"], snap["_id"], snap["action"] = new["_id"], new_id("sph"), action
    db.success_plan_history.insert_one(snap)
    keys = ("status", "owner_id", "summary")
    audit(db, user, f"success_plan_{action}", "success_plan", new["_id"],
          changes=diff({k: (plan or {}).get(k) for k in keys}, {k: new.get(k) for k in keys}),
          detail={"account_id": account_id, "version": new["version"]})
    return new


def _base(db: Database, account_id: str, user: CurrentUser | None) -> dict:
    return {"account_id": account_id, "status": "draft", "summary": None, "owner_id": getattr(user, "id", None),
            "objectives": [], "milestones": [], "source": "csp", "data_region": workflow.data_region(db, account_id)}


def save_plan(db: Database, user: CurrentUser, grant: Grant, account: dict, form: dict, flag: str) -> dict:
    _check(db, user, grant, account, flag, "save")
    plan = get(db, account["id"])
    if form.get("status") not in PLAN_STATUSES:
        raise Invalid("Choose the plan's status.")
    new = copy.deepcopy(plan) if plan else _base(db, account["id"], user)
    new.update(status=form["status"], summary=workflow.clean_text(form.get("summary"), "plan summary", 2000),
               owner_id=_person(db, form.get("owner_id"), user.id))
    return _commit(db, user, account["id"], plan, new, "created" if plan is None else "updated",
                   form.get("version"), utcnow())


def _objective(db: Database, form: dict, user: CurrentUser, old: dict | None = None) -> dict:
    if form.get("status") not in OBJECTIVE_STATUSES:
        raise Invalid("Choose the objective's status.")
    try:
        pct = int(form.get("progress_pct") or 0)
    except ValueError:
        pct = -1
    if not 0 <= pct <= 100:
        raise Invalid("Progress must be a whole number from 0 to 100.")
    return {"id": (old or {}).get("id") or new_id("obj"),
            "objective": workflow.clean_text(form.get("objective"), "customer objective", 200, required=True),
            "outcome": workflow.clean_text(form.get("outcome"), "desired business outcome", 500),
            "metric": workflow.clean_text(form.get("metric"), "success metric", 200),
            "baseline": workflow.clean_text(form.get("baseline"), "baseline", 60),
            "target": workflow.clean_text(form.get("target"), "target", 60),
            "current": workflow.clean_text(form.get("current"), "current value", 60),
            "owner_id": _person(db, form.get("owner_id"), user.id),
            "target_date": _date(form.get("target_date"), "target date"),
            "status": form["status"], "progress_pct": 100 if form["status"] == "achieved" else pct,
            "evidence": workflow.clean_text(form.get("evidence"), "evidence", 1000)}


def save_objective(db: Database, user: CurrentUser, grant: Grant, account: dict, form: dict, flag: str,
                   objective_id: str = "") -> dict:
    _check(db, user, grant, account, flag, "objective")
    plan = get(db, account["id"])
    new = copy.deepcopy(plan) if plan else {**_base(db, account["id"], user), "status": "active"}
    objs = new["objectives"]
    old = next((o for o in objs if o["id"] == objective_id), None) if objective_id else None
    if objective_id and old is None:
        raise Invalid("That objective no longer exists.")
    obj = _objective(db, form, user, old)
    if old:
        objs[objs.index(old)] = obj
    else:
        if len(objs) >= 20:
            raise Invalid("A plan can hold at most 20 objectives.")
        objs.append(obj)
    return _commit(db, user, account["id"], plan, new, "objective_saved", form.get("version"), utcnow())


def remove_objective(db: Database, user: CurrentUser, grant: Grant, account: dict, objective_id: str, flag: str,
                     expected) -> dict:
    _check(db, user, grant, account, flag, "objective")
    plan = get(db, account["id"])
    if plan is None:
        raise LookupError(account["id"])
    new = copy.deepcopy(plan)
    new["objectives"] = [o for o in new["objectives"] if o["id"] != objective_id]
    for m in new["milestones"]:
        if m.get("objective_id") == objective_id:
            m["objective_id"] = None
    return _commit(db, user, account["id"], plan, new, "objective_removed", expected, utcnow())


def save_milestone(db: Database, user: CurrentUser, grant: Grant, account: dict, form: dict, flag: str,
                   milestone_id: str = "") -> dict:
    _check(db, user, grant, account, flag, "milestone")
    plan = get(db, account["id"])
    new = copy.deepcopy(plan) if plan else {**_base(db, account["id"], user), "status": "active"}
    ms = new["milestones"]
    old = next((m for m in ms if m["id"] == milestone_id), None) if milestone_id else None
    if milestone_id and old is None:
        raise Invalid("That milestone no longer exists.")
    status = form.get("status") or "planned"
    if status not in MILESTONE_STATUSES:
        raise Invalid("Choose the milestone's status.")
    objective = form.get("objective_id") or None
    if objective and not any(o["id"] == objective for o in new["objectives"]):
        raise Invalid("Choose one of this plan's objectives.")
    now = utcnow()
    m = {**(old or {}), "id": (old or {}).get("id") or new_id("mls"),
         "title": workflow.clean_text(form.get("title"), "milestone", 120, required=True),
         "objective_id": objective, "owner_id": _person(db, form.get("owner_id"), user.id),
         "target_date": _date(form.get("target_date"), "target date", required=True), "status": status,
         "evidence": workflow.clean_text(form.get("evidence"), "evidence", 1000),
         "completed_at": (old or {}).get("completed_at") if status == "done" else None}
    if status == "done" and not m["completed_at"]:
        m["completed_at"] = now
    m.setdefault("source", None)
    if old:
        ms[ms.index(old)] = m
    else:
        if len(ms) >= 40:
            raise Invalid("A plan can hold at most 40 milestones.")
        ms.append(m)
    return _commit(db, user, account["id"], plan, new, "milestone_saved", form.get("version"), now)


def milestone_from_playbook(db: Database, account_id: str, title: str, due: date, owner_id: str | None,
                            source: dict, key: str, now: datetime) -> str:
    """A playbook's success plan milestone step. Idempotent on `key`. Skipped before the cutover."""
    doc = db.meta.find_one({"_id": "crm_ownership"}) or {}
    if (doc.get("ownership") or {}).get("success_plans") != "csp":
        return "Skipped: the CRM still owns success plans"
    for _ in range(3):  # the plan may change under us; try again on a version conflict
        plan = get(db, account_id)
        if plan and any(m.get("key") == key for m in plan.get("milestones") or []):
            return f"Milestone “{title}” already on the plan"
        new = copy.deepcopy(plan) if plan else {**_base(db, account_id, None), "status": "active",
                                                 "owner_id": owner_id}
        new["milestones"].append({"id": new_id("mls"), "key": key, "title": title[:120], "objective_id": None,
                                  "owner_id": owner_id, "target_date": due.isoformat(), "status": "planned",
                                  "evidence": None, "completed_at": None, "source": source})
        try:
            _commit(db, None, account_id, plan, new, "milestone_added_by_playbook", None, now)
            return f"Milestone “{title}” added to the success plan"
        except Invalid:
            continue
    raise RuntimeError("success plan kept changing")


def history(db: Database, plan_id: str, limit: int = 30) -> list[dict]:
    return list(db.success_plan_history.find({"plan_id": plan_id}, {"objectives": 0, "milestones": 0})
                .sort("version", -1).limit(limit))


def for_accounts(db: Database, grant: Grant) -> list[dict]:
    flt = grant.account_filter()
    if flt is None:
        return []
    rows = list(db.success_plans.find(flt).sort("updated_at", -1).limit(500))
    for r in rows:
        r["progress"] = progress(r)
    return rows


# ---- migration from the CRM -----------------------------------------------------------------------

def import_from_crm(db: Database, crm: CrmClient, user: CurrentUser | None) -> dict:
    """Copy the CRM's success plans (migration-only sync object). Plans changed in the CSP since their
    import are left alone and counted as `kept`."""
    if user is not None and not can(user, "automation", "write"):
        audit(db, user, "permission_denied", "success_plan", None, detail={"action": "import"})
        raise Forbidden("Only CS leaders, CS managers and CS Ops can import the CRM's success plans.")
    by_crm = {u["crm_user_id"]: u["_id"] for u in db.users.find({"crm_user_id": {"$ne": None}}, {"crm_user_id": 1})}
    acting, cursor, out = integration(getattr(user, "id", None)), None, {"imported": 0, "updated": 0, "kept": 0}
    now = utcnow()
    while True:
        page = crm.sync_page(acting, "success_plan", cursor=cursor, limit=200, region=residency.cell(),
                             account_types=KEPT_ACCOUNT_TYPES)
        for item in page["items"]:
            if item.get("deleted") or not item.get("record"):
                continue
            rec = item["record"]
            plan = get(db, rec["account_id"])
            if plan and (plan.get("source") != "migration" or plan["version"] != plan.get("imported_version")):
                out["kept"] += 1
                continue
            objectives = []
            for o in rec.get("objectives") or []:
                status = CRM_STATUS.get(o.get("status"), "not_started")
                evidence = o.get("evidence")
                objectives.append({
                    "id": o.get("id") or new_id("obj"), "objective": str(o.get("objective") or "")[:200],
                    "outcome": None, "metric": o.get("measure"), "baseline": None, "target": o.get("target"),
                    "current": None, "owner_id": by_crm.get(o.get("owner_id")), "target_date": o.get("due_date"),
                    "status": status, "progress_pct": 100 if status == "achieved" else 0,
                    "evidence": evidence if evidence and not workflow.sensitive.scan(evidence) else None})
            new = {**(plan or {}), **_base(db, rec["account_id"], None), "status": "active",
                   "owner_id": by_crm.get(rec.get("owner_id")), "objectives": objectives,
                   "milestones": (plan or {}).get("milestones") or [], "source": "migration", "crm_id": rec["id"],
                   "crm_version": item.get("version"), "imported_at": now}
            saved = _commit(db, user, rec["account_id"], plan, new, "imported", None, now)
            db.success_plans.update_one({"_id": saved["_id"]}, {"$set": {"imported_version": saved["version"]}})
            out["updated" if plan else "imported"] += 1
        cursor = page.get("next_cursor")
        if not cursor:
            break
    db.meta.replace_one({"_id": "success_plan_import"}, {"_id": "success_plan_import", "at": now, **out,
                                                          "by": getattr(user, "id", None)}, upsert=True)
    audit(db, user, "success_plans_imported", "success_plan", None, detail=out)
    return out
