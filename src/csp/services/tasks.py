"""CSP tasks (PRD 10.4, data model `tasks`, guide Phase 8).

A task belongs to one account. People create tasks by hand; playbook steps and automations create them
too, keyed by `source_key` so a step that runs twice (after a crash) creates one task. A task can depend on
other tasks of the same account and cannot be completed while they are open.

Who may change a task: the `task` permission with the record-level rule (CSMs and onboarding on their
accounts, managers on their team's, CS leaders and CS Ops on all), plus the task's owner, so the person a
playbook gave a task to can always work it. Tasks are shown only where the person's CRM grant shows the
account.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..access import Grant
from ..audit import audit
from ..db import new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, workflow
from .assignments import may_write

STATUSES = ("open", "done", "cancelled")
PRIORITIES = ("low", "normal", "high")


def get(db: Database, task_id: str) -> dict | None:
    return db.tasks.find_one({"_id": task_id})


def create(db: Database, account_id: str, title: str, owner_id: str | None, due: date | None, priority: str = "normal",
           description: str = "", source: str = "manual", source_ref: dict | None = None, source_key: str | None = None,
           created_by: str | None = None, depends_on: list[str] | None = None, now: datetime | None = None,
           escalate_after_days: int | None = None, audit_user=None) -> dict:
    """Store a task. With `source_key`, a second call returns the task the first one made."""
    now = now or utcnow()
    doc = {"_id": new_id("tsk"), "account_id": account_id, "title": title[:120], "description": description or "",
           "owner_id": owner_id, "due_date": due.isoformat() if due else None, "priority": priority,
           "status": "open", "source": source, "source_ref": source_ref or {}, "depends_on": depends_on or [],
           "notes": [], "created_at": now, "created_by": created_by, "updated_at": now, "completed_at": None,
           "completed_by": None, "escalated_at": None, "escalate_after_days": escalate_after_days, "data_region": workflow.data_region(db, account_id),
           "version": 1}
    if source_key:
        doc["source_key"] = source_key
    try:
        db.tasks.insert_one(doc)
    except DuplicateKeyError:
        return db.tasks.find_one({"source_key": source_key})
    audit(db, audit_user or workflow.actor(db, created_by), "task_created", "task", doc["_id"],
          detail={"account_id": account_id, "source": source})
    return doc


def _account(db: Database, account_id: str) -> dict:
    rec = (db.crm_accounts.find_one({"_id": account_id}) or {}).get("record") or {}
    return {"id": account_id, **rec}


def may_change(db: Database, user: CurrentUser, task: dict) -> bool:
    return task.get("owner_id") == user.id or may_write(db, user, "task", _account(db, task["account_id"]))


def _check(db: Database, user: CurrentUser, grant: Grant, task: dict | None, action: str) -> dict:
    if task is None or not grant.sees(task["account_id"]):
        raise LookupError("task")
    if not can(user, "task") or not may_change(db, user, task):
        audit(db, user, "permission_denied", "task", task["_id"], detail={"action": action})
        raise Forbidden("You cannot change tasks on this account.")
    return task


def _not_imported(db: Database, task: dict) -> None:
    """Tasks of risk plays imported from the CRM stay read-only until the risk play cutover."""
    ref = task.get("source_ref") or {}
    ex = db.playbook_executions.find_one({"_id": ref["execution_id"]}, {"source": 1}) if ref.get("execution_id") else None
    owns = ((db.meta.find_one({"_id": "crm_ownership"}) or {}).get("ownership") or {}).get("risk_plays") == "csp"
    if ex and ex.get("source") == "migration" and not owns:
        raise Invalid("The CRM still owns risk plays. This imported task is read-only until the risk play cutover.")


def add_manual(db: Database, user: CurrentUser, grant: Grant, account: dict, form: dict) -> dict:
    if not grant.sees(account["id"]):
        raise LookupError(account["id"])
    if not may_write(db, user, "task", account):
        audit(db, user, "permission_denied", "task", account["id"], detail={"action": "create"})
        raise Forbidden("You cannot add tasks on this account.")
    title = workflow.clean_text(form.get("title"), "task title", 120, required=True)
    owner = form.get("owner_id") or user.id
    if owner not in {p["_id"] for p in workflow.people(db)}:
        raise Invalid("Choose who owns the task.")
    if form.get("priority", "normal") not in PRIORITIES:
        raise Invalid("Choose a priority.")
    due = None
    if form.get("due_date"):
        try:
            due = date.fromisoformat(form["due_date"])
        except ValueError:
            raise Invalid("Give the due date as a date.") from None
    deps = form.get("depends_on") or []
    deps = [deps] if isinstance(deps, str) else deps
    deps = [d for d in deps if d]
    if deps and db.tasks.count_documents({"_id": {"$in": deps}, "account_id": account["id"]}) != len(deps):
        raise Invalid("A task can only depend on tasks of the same account.")
    return create(db, account["id"], title, owner, due, form.get("priority", "normal"),
                  workflow.clean_text(form.get("description"), "task description", 1000) or "",
                  created_by=user.id, depends_on=deps)


def complete(db: Database, user: CurrentUser | None, grant: Grant | None, task_id: str, note: str = "",
             now: datetime | None = None) -> dict:
    now = now or utcnow()
    task = get(db, task_id)
    if user is not None:
        task = _check(db, user, grant, task, "complete")
    elif task is None:
        raise LookupError(task_id)
    if task["status"] != "open":
        raise Invalid("This task is already closed.")
    _not_imported(db, task)
    blocking = list(db.tasks.find({"_id": {"$in": task.get("depends_on") or []}, "status": "open"}, {"title": 1}))
    if blocking:
        raise Invalid("Finish these first: " + ", ".join(t["title"] for t in blocking) + ".")
    text = workflow.clean_text(note, "note", 1000)
    update: dict = {"$set": {"status": "done", "completed_at": now, "completed_by": getattr(user, "id", None),
                             "updated_at": now}, "$inc": {"version": 1}}
    if text:
        update["$push"] = {"notes": {"at": now, "by": getattr(user, "id", None), "text": text}}
    res = db.tasks.update_one({"_id": task_id, "status": "open"}, update)
    if not res.modified_count:
        raise Invalid("This task is already closed.")
    audit(db, user, "task_completed", "task", task_id, detail={"account_id": task["account_id"]})
    from . import executions  # a playbook waiting on this task moves on
    executions.on_task_closed(db, task, now)
    return get(db, task_id)


def reassign(db: Database, user: CurrentUser, grant: Grant, task_id: str, owner_id: str) -> None:
    task = _check(db, user, grant, get(db, task_id), "reassign")
    if task["status"] != "open":
        raise Invalid("Only open tasks can be reassigned.")
    _not_imported(db, task)
    if owner_id not in {p["_id"] for p in workflow.people(db)}:
        raise Invalid("Choose who owns the task.")
    db.tasks.update_one({"_id": task_id}, {"$set": {"owner_id": owner_id, "updated_at": utcnow()}, "$inc": {"version": 1}})
    audit(db, user, "task_reassigned", "task", task_id,
          changes={"owner_id": {"from": task.get("owner_id"), "to": owner_id}})
    workflow.notify(db, [owner_id], "task", f"Task assigned to you: {task['title']}", None,
                    f"/accounts/{task['account_id']}?tab=playbooks", task["account_id"], f"task:{task_id}:{owner_id}")


def add_note(db: Database, user: CurrentUser, grant: Grant, task_id: str, text: str) -> None:
    _check(db, user, grant, get(db, task_id), "note")
    text = workflow.clean_text(text, "note", 1000, required=True)
    db.tasks.update_one({"_id": task_id}, {"$push": {"notes": {"at": utcnow(), "by": user.id, "text": text}},
                                           "$set": {"updated_at": utcnow()}, "$inc": {"version": 1}})
    audit(db, user, "task_note_added", "task", task_id)


def cancel_for_execution(db: Database, execution_id: str, now: datetime) -> int:
    return db.tasks.update_many({"source_ref.execution_id": execution_id, "status": "open"},
                                {"$set": {"status": "cancelled", "updated_at": now}, "$inc": {"version": 1}}).modified_count


# ---- lists ----------------------------------------------------------------------------------------

def for_account(db: Database, account_id: str, status: str = "open") -> list[dict]:
    """The account's tasks; archived ones (V2 Phase 11) are left out of every working list."""
    q: dict = {"account_id": account_id, "archived_at": None}
    if status in STATUSES:
        q["status"] = status
    return list(db.tasks.find(q).sort([("status", 1), ("due_date", 1)]))


def mine(db: Database, grant: Grant, user: CurrentUser, status: str = "open", team: bool = False) -> list[dict]:
    from .assignments import team_member_ids
    owners = [user.id]
    if team:
        owners += sorted(team_member_ids(db, user))
    q: dict = {"owner_id": {"$in": owners}, "archived_at": None}
    if status in STATUSES:
        q["status"] = status
    flt = grant.account_filter()
    if flt is None:
        return []
    q.update(flt)
    return list(db.tasks.find(q).sort("due_date", 1).limit(500))


def overdue(task: dict, today: date | None = None) -> int:
    """Days overdue (0 when not overdue or no due date)."""
    if task.get("status") != "open" or not task.get("due_date"):
        return 0
    return max(((today or date.today()) - date.fromisoformat(task["due_date"])).days, 0)


def escalate_overdue(db: Database, default_days: int, now: datetime | None = None) -> int:
    """Escalation rules (PRD 10.3): an open task overdue by its step's `escalate_after_days` (or the
    configured default for playbook tasks) notifies the account's CS team manager, once."""
    now = now or utcnow()
    today = now.date()
    n = 0
    for t in db.tasks.find({"status": "open", "escalated_at": None, "archived_at": None, "due_date": {"$ne": None}}):
        limit = t.get("escalate_after_days") or (default_days if t.get("source") == "playbook" else None)
        if not limit or overdue(t, today) < limit:
            continue
        to = workflow.resolve_recipients(db, ["team_manager"], t["account_id"])
        to = [u for u in to if u != t.get("owner_id")] or workflow.resolve_recipients(db, ["cs_leaders"], t["account_id"])
        workflow.notify(db, to, "escalation", f"Overdue task escalated: {t['title']}",
                        f"{workflow.account_name(db, t['account_id'])}, {overdue(t, today)} days overdue",
                        f"/accounts/{t['account_id']}?tab=playbooks", t["account_id"], f"task_escalated:{t['_id']}", now)
        db.tasks.update_one({"_id": t["_id"]}, {"$set": {"escalated_at": now, "escalated_to": to}})
        if (t.get("source_ref") or {}).get("execution_id"):
            db.playbook_executions.update_one({"_id": t["source_ref"]["execution_id"]}, {
                "$set": {"escalated": True},
                "$push": {"step_log": {"at": now, "node_id": t["source_ref"].get("node_id"), "type": "escalation",
                                       "label": "Overdue task escalated", "outcome": "escalated",
                                       "detail": f"{t['title']} is {overdue(t, today)} days overdue", "by": None}}})
        audit(db, None, "task_escalated", "task", t["_id"], detail={"recipients": len(to)})
        n += 1
    return n


def due_soon(today: date, task: dict, days: int = 3) -> bool:
    return bool(task.get("due_date")) and task["status"] == "open" and date.fromisoformat(task["due_date"]) <= today + timedelta(days=days)
