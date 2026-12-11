"""Automations: a trigger, conditions and actions (PRD 11, guide Phase 8).

CS Ops creates an automation as a draft, tests it against an account (a dry run that changes nothing),
and activates it. Activating freezes the definition as a numbered version in `automation_versions` and
records `run_as`: the person whose permissions every run is checked against **when it runs** (PRD 11.4).
An active automation cannot be edited; deactivate it first. Deactivating cancels runs still queued.

Each matching event creates one `automation_runs` document (unique `dedupe_key`: automation, version and
event, so an event consumed twice runs nothing twice) and one durable work item. A run evaluates the
conditions, then performs each action with its own idempotency key; retrying a run repeats only the actions
that did not finish. Actions that act on an account re-check `run_as`'s record-level permission for it.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..audit import audit, diff
from ..db import new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, conditions, events, playbooks, tasks, workflow, workqueue
from .assignments import may_write

STATUSES = ("draft", "active", "inactive")
RUN_STATUSES = ("queued", "running", "succeeded", "skipped", "failed", "cancelled")

# type: (label, CSP object the run_as person must be able to write on the account)
ACTIONS: dict[str, tuple[str, str | None]] = {
    "create_task": ("Create a task", "task"),
    "assign_owner": ("Assign an owner", "playbook_execution"),
    "send_email": ("Send an email", None),
    "send_notification": ("Send an internal notification", None),
    "launch_playbook": ("Launch a playbook", "playbook_execution"),
    "update_record": ("Update a CSP-owned record", "task"),
    "crm_operation": ("Submit an approved CRM operation", "health_recalculate"),
    "escalate_account": ("Escalate an account", "playbook_execution"),
    "schedule_follow_up": ("Schedule a follow-up", "task"),
    "request_survey": ("Send a survey", "survey_distribution"),
}
ASSIGN_TARGETS = {"running_playbooks": "Owner of the account's running playbooks",
                  "open_tasks": "Owner of the account's open automation tasks"}
UPDATE_TARGETS = {"open_tasks_priority": "Priority of the account's open tasks"}
CRM_OPERATIONS = {"health_summary": "Recalculate health and send the summary to the CRM (when the CSP owns health)"}
DEFAULT_SETTINGS = {"renewal_thresholds": [90, 60, 30], "overdue_escalation_days": 2}


# ---- settings -------------------------------------------------------------------------------------

def settings(db: Database) -> dict:
    doc = db.meta.find_one({"_id": "automation_settings"}) or {}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in doc.items() if k in DEFAULT_SETTINGS}}


def save_settings(db: Database, user: CurrentUser, form: dict) -> None:
    _require(db, user, "settings")
    try:
        thresholds = sorted({int(x) for x in str(form.get("renewal_thresholds") or "").replace(" ", "").split(",") if x})
        days = int(form.get("overdue_escalation_days") or 0)
    except ValueError:
        raise Invalid("Use whole numbers.") from None
    if not thresholds or any(not 1 <= t <= 365 for t in thresholds) or len(thresholds) > 6:
        raise Invalid("Give one to six renewal thresholds from 1 to 365 days, separated by commas.")
    if not 1 <= days <= 60:
        raise Invalid("Escalate overdue playbook tasks after 1 to 60 days.")
    new = {"renewal_thresholds": thresholds, "overdue_escalation_days": days}
    old = settings(db)
    db.meta.replace_one({"_id": "automation_settings"}, {"_id": "automation_settings", **new,
                                                         "updated_at": utcnow(), "updated_by": user.id}, upsert=True)
    audit(db, user, "automation_settings_changed", "config", "automation_settings", changes=diff(old, new))


# ---- definitions ----------------------------------------------------------------------------------

def _require(db: Database, user: CurrentUser, action: str, record_id: str | None = None) -> None:
    if not can(user, "automation", "write"):
        audit(db, user, "permission_denied", "automation", record_id, detail={"action": action})
        raise Forbidden("Only CS Ops can change automations.")


def get(db: Database, automation_id: str) -> dict | None:
    return db.automations.find_one({"_id": automation_id})


def listing(db: Database) -> list[dict]:
    rows = list(db.automations.find().sort([("status", 1), ("name", 1)]))
    for r in rows:
        r["failed"] = db.automation_runs.count_documents({"automation_id": r["_id"], "status": "failed"})
    return rows


def action_from_form(db: Database, form: dict, n: int) -> dict | None:
    kind = form.get(f"a_type_{n}") or ""
    if not kind:
        return None
    if kind not in ACTIONS:
        raise Invalid("Choose what each action does.")
    pre = f"a_{n}_{kind}_"  # each action type has its own fields, so names never collide
    f = {k[len(pre):]: v for k, v in form.items() if k.startswith(pre)}

    def days(key, lo, hi, label):
        try:
            v = int(f.get(key) or "")
        except ValueError:
            raise Invalid(f"{label} must be a whole number.") from None
        if not lo <= v <= hi:
            raise Invalid(f"{label} must be from {lo} to {hi}.")
        return v

    def recips():
        sels = f.get("recipients") or []
        sels = [sels] if isinstance(sels, str) else sels
        out = [workflow.check_selector(db, s) for s in sels if s and s != "execution_owner"]
        if not out:
            raise Invalid("Choose at least one recipient.")
        return out

    owner_sel = lambda: workflow.check_selector(  # noqa: E731
        db, f.get("owner"), owner_only=not str(f.get("owner", "")).startswith("user:"))
    if kind == "create_task":
        cfg = {"title": workflow.clean_text(f.get("title"), "task title", 120, required=True),
               "description": workflow.clean_text(f.get("description"), "task description", 1000) or "",
               "owner": owner_sel(), "due_in_days": days("due_in_days", 0, 365, "Due in (days)"),
               "priority": f.get("priority") if f.get("priority") in playbooks.PRIORITIES else "normal"}
    elif kind == "assign_owner":
        if f.get("target") not in ASSIGN_TARGETS:
            raise Invalid("Choose what gets the new owner.")
        cfg = {"target": f["target"], "owner": owner_sel()}
    elif kind == "send_email":
        cfg = {"recipients": recips(), "subject": workflow.clean_text(f.get("subject"), "subject", 150, required=True),
               "body": workflow.clean_text(f.get("body"), "email text", 3000) or ""}
    elif kind == "send_notification":
        cfg = {"recipients": recips(), "message": workflow.clean_text(f.get("message"), "message", 300, required=True)}
    elif kind == "launch_playbook":
        t = playbooks.get(db, f.get("template_id") or "")
        if t is None or t["status"] != "published" or t.get("hidden"):
            raise Invalid("Choose a published playbook to launch.")
        cfg = {"template_id": t["_id"], "owner": owner_sel()}
    elif kind == "update_record":
        if f.get("target") not in UPDATE_TARGETS or f.get("value") not in playbooks.PRIORITIES:
            raise Invalid("Choose the record and the new value.")
        cfg = {"target": f["target"], "value": f["value"]}
    elif kind == "crm_operation":
        if f.get("operation") not in CRM_OPERATIONS:
            raise Invalid("Choose an approved CRM operation.")
        cfg = {"operation": f["operation"]}
    elif kind == "escalate_account":
        cfg = {"recipients": recips(), "reason": workflow.clean_text(f.get("reason"), "reason", 300, required=True)}
    elif kind == "schedule_follow_up":
        cfg = {"title": workflow.clean_text(f.get("title"), "follow-up", 120, required=True),
               "in_days": days("in_days", 1, 365, "Follow up in (days)"), "owner": owner_sel()}
    else:
        from . import survey_sends, surveys
        v = surveys.current(db, f.get("survey_id") or "")
        if v is None:
            raise Invalid("Choose a published survey.")
        cfg = {"survey_id": v["survey_id"], "survey": v["name"], "audience": survey_sends.check_rule(db, f.get("audience"))}
    return {"type": kind, "config": cfg}


def _definition(db: Database, form: dict, automation_id: str | None) -> dict:
    name = workflow.clean_text(form.get("name"), "name", 120, required=True)
    q = {"name": name} if not automation_id else {"name": name, "_id": {"$ne": automation_id}}
    if db.automations.find_one(q, {"_id": 1}):
        raise Invalid("Another automation already has this name.")
    trig = form.get("trigger")
    if trig not in events.TRIGGERS:
        raise Invalid("Choose the event that starts the automation.")
    actions = [a for a in (action_from_form(db, form, n) for n in range(1, 6)) if a]
    return {"name": name, "description": workflow.clean_text(form.get("description"), "description", 500),
            "trigger": {"type": trig}, "conditions": conditions.from_form(form), "actions": actions}


def save(db: Database, user: CurrentUser, form: dict, automation_id: str = "") -> str:
    _require(db, user, "save", automation_id or None)
    now = utcnow()
    if automation_id:
        a = get(db, automation_id)
        if a is None:
            raise LookupError(automation_id)
        if a["status"] == "active":
            raise Invalid("Deactivate the automation before editing it.")
        if str(form.get("lock") or "") != str(a["lock"]):
            raise Invalid("Someone else changed this automation while you were editing. Reload and try again.")
        d = _definition(db, form, automation_id)
        res = db.automations.update_one({"_id": automation_id, "lock": a["lock"]},
                                        {"$set": {**d, "updated_at": now, "updated_by": user.id},
                                         "$inc": {"lock": 1, "version": 1}})
        if not res.modified_count:
            raise Invalid("Someone else changed this automation while you were editing. Reload and try again.")
        audit(db, user, "automation_updated", "automation", automation_id,
              changes=diff({k: a.get(k) for k in d}, d))
        return automation_id
    d = _definition(db, form, None)
    doc = {"_id": new_id("aut"), **d, "status": "draft", "version": 1, "lock": 1, "run_as": None,
           "created_at": now, "created_by": user.id, "updated_at": now, "updated_by": user.id, "last_run_at": None}
    try:
        db.automations.insert_one(doc)
    except DuplicateKeyError:
        raise Invalid("Another automation already has this name.") from None
    audit(db, user, "automation_created", "automation", doc["_id"], detail={"trigger": d["trigger"]["type"]})
    return doc["_id"]


def activate(db: Database, user: CurrentUser, automation_id: str) -> None:
    _require(db, user, "activate", automation_id)
    a = get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    if not a["actions"]:
        raise Invalid("Add at least one action before activating.")
    if not events.TRIGGERS[a["trigger"]["type"]][2]:
        raise Invalid("This trigger's events arrive in a later guide phase, so the automation cannot run yet.")
    definition = {k: copy.deepcopy(a[k]) for k in ("name", "trigger", "conditions", "actions")}
    try:
        db.automation_versions.insert_one({"_id": new_id("auv"), "automation_id": automation_id,
                                           "version": a["version"], "definition": definition,
                                           "frozen_at": utcnow(), "frozen_by": user.id})
    except DuplicateKeyError:
        pass  # this version was frozen before (deactivated and activated again without edits)
    db.automations.update_one({"_id": automation_id}, {"$set": {
        "status": "active", "run_as": user.id, "activated_at": utcnow(), "activated_by": user.id},
        "$inc": {"lock": 1}})
    audit(db, user, "automation_activated", "automation", automation_id, detail={"version": a["version"]})


def deactivate(db: Database, user: CurrentUser, automation_id: str) -> int:
    _require(db, user, "deactivate", automation_id)
    a = get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    db.automations.update_one({"_id": automation_id}, {"$set": {"status": "inactive"}, "$inc": {"lock": 1}})
    now = utcnow()
    queued = [r["_id"] for r in db.automation_runs.find({"automation_id": automation_id, "status": "queued"}, {"_id": 1})]
    db.automation_runs.update_many({"_id": {"$in": queued}}, {"$set": {"status": "cancelled", "finished_at": now}})
    db.work_items.update_many({"ref.automation_run_id": {"$in": queued}, "status": "queued"},
                              {"$set": {"status": "cancelled", "finished_at": now, "cancelled_by": user.id}})
    audit(db, user, "automation_deactivated", "automation", automation_id, detail={"cancelled_runs": len(queued)})
    return len(queued)


# ---- describing and testing -----------------------------------------------------------------------

def describe_action(db: Database, action: dict) -> str:
    c, t = action["config"], action["type"]
    if t == "create_task":
        return f"Create “{c['title']}” for {workflow.selector_label(db, c['owner'])}, due in {c['due_in_days']} days"
    if t == "assign_owner":
        return f"{ASSIGN_TARGETS[c['target']]} becomes {workflow.selector_label(db, c['owner'])}"
    if t in ("send_email", "send_notification", "escalate_account"):
        who = ", ".join(workflow.selector_label(db, s) for s in c["recipients"])
        verb = {"send_email": "Email", "send_notification": "Notify", "escalate_account": "Escalate to"}[t]
        return f"{verb} {who}: {c.get('subject') or c.get('message') or c.get('reason')}"
    if t == "launch_playbook":
        tpl = playbooks.get(db, c["template_id"]) or {}
        return f"Launch “{tpl.get('name', c['template_id'])}” owned by {workflow.selector_label(db, c['owner'])}"
    if t == "update_record":
        return f"{UPDATE_TARGETS[c['target']]} becomes {c['value']}"
    if t == "crm_operation":
        return CRM_OPERATIONS[c["operation"]]
    if t == "schedule_follow_up":
        return f"In {c['in_days']} days, create “{c['title']}” for {workflow.selector_label(db, c['owner'])}"
    from .survey_sends import rule_label
    return f"Email the “{c.get('survey')}” survey to {rule_label(c.get('audience') or 'primary').lower()}"


def test(db: Database, user: CurrentUser, grant, automation_id: str, account_id: str) -> dict:
    """Dry run against one account: what the conditions see and what would happen. Changes nothing."""
    _require(db, user, "test", automation_id)
    a = get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    if not grant.sees(account_id):
        raise Invalid("Choose an account you can see.")
    ev = {"type": a["trigger"]["type"]}
    ctx = conditions.context(db, account_id, ev)
    holds = conditions.evaluate(a["conditions"], ctx)
    audit(db, user, "automation_tested", "automation", automation_id, detail={"account_id": account_id, "matched": holds})
    return {"account_id": account_id, "account_name": workflow.account_name(db, account_id), "matched": holds,
            "explain": conditions.explain(a["conditions"], ctx, commercial=grant.commercial),
            "actions": [describe_action(db, x) for x in a["actions"]] if holds else []}


# ---- runs -----------------------------------------------------------------------------------------

def start_for_event(db: Database, ev: dict, now: datetime | None = None) -> int:
    now = now or utcnow()
    n = 0
    for a in db.automations.find({"status": "active", "trigger.type": ev["type"]}):
        run = {"_id": new_id("aur"), "automation_id": a["_id"], "automation_name": a["name"],
               "version": a["version"], "event_id": ev["_id"], "event_type": ev["type"],
               "event": {k: ev.get(k) for k in ("type", "status", "previous_status", "score", "kind", "template_id")
                         if k in ev},
               "account_id": ev.get("account_id"), "dedupe_key": f"{a['_id']}:{a['version']}:{ev['_id']}",
               "status": "queued", "matched": None, "explain": [], "run_as": a.get("run_as"),
               "actions": [{"index": i, "type": x["type"], "status": "pending", "result": None, "error": None}
                           for i, x in enumerate(a["actions"])],
               "created_at": now, "started_at": None, "finished_at": None, "error": None}
        try:
            db.automation_runs.insert_one(run)
        except DuplicateKeyError:
            continue
        workqueue.enqueue(db, "automation.run", {"run_id": run["_id"]}, dedupe_key=f"aur:{run['_id']}",
                          run_as=a.get("run_as"), account_id=ev.get("account_id"),
                          ref={"automation_run_id": run["_id"], "automation_id": a["_id"]}, now=now)
        db.automations.update_one({"_id": a["_id"]}, {"$set": {"last_run_at": now}})
        n += 1
    return n


def _run_as(db: Database, run: dict) -> CurrentUser:
    doc = db.users.find_one({"_id": run.get("run_as")}) if run.get("run_as") else None
    if not doc or not doc.get("active"):
        raise workqueue.Permanent("permission_revoked", "The person this automation runs as is no longer active.")
    user = CurrentUser.from_doc(doc)
    if not can(user, "automation", "write"):
        raise workqueue.Permanent("permission_revoked", f"{user.name} can no longer run automations.")
    return user


def _allowed(db: Database, user: CurrentUser, obj: str | None, account_id: str | None) -> None:
    if obj is None:
        return
    if not account_id:
        raise workqueue.Permanent("no_account", "This action needs an account and the event has none.")
    rec = (db.crm_accounts.find_one({"_id": account_id}) or {}).get("record") or {}
    if not may_write(db, user, obj, {"id": account_id, **rec}):
        raise workqueue.Permanent("permission_revoked", f"{user.name} may not change this account's {obj.replace('_', ' ')}.")


def _do(db: Database, run: dict, i: int, action: dict, user: CurrentUser, now: datetime) -> str:
    c, t, aid = action["config"], action["type"], run.get("account_id")
    key = f"aur:{run['_id']}:{i}"
    ref = {"automation_run_id": run["_id"], "automation_id": run["automation_id"],
           "template_name": run["automation_name"]}
    if t == "create_task":
        task = tasks.create(db, aid, c["title"], workflow.resolve_person(db, c["owner"], aid),
                            now.date() + timedelta(days=c["due_in_days"]), c["priority"], c.get("description") or "",
                            "automation", ref, key, created_by=None, now=now)
        return f"Task {task['_id']}"
    if t == "assign_owner":
        owner = workflow.resolve_person(db, c["owner"], aid)
        if not owner:
            raise workqueue.Permanent("no_owner", "Nobody matches the chosen owner on this account.")
        if c["target"] == "running_playbooks":
            n = db.playbook_executions.update_many({"account_id": aid, "status": {"$in": ["running", "paused"]}},
                                                   {"$set": {"owner_id": owner}}).modified_count
        else:
            n = db.tasks.update_many({"account_id": aid, "status": "open", "source": "automation"},
                                     {"$set": {"owner_id": owner}}).modified_count
        audit(db, user, "automation_assigned_owner", "account", aid, detail={"target": c["target"], "records": n})
        return f"{n} reassigned"
    if t == "send_email":
        to = workflow.resolve_recipients(db, c["recipients"], aid)
        workflow.queue_email(db, to, c["subject"], f"{c.get('body') or ''}\n\n{workflow.account_name(db, aid)}",
                             key, aid, ref, now)
        return f"Email to {len(to)}"
    if t == "send_notification":
        to = workflow.resolve_recipients(db, c["recipients"], aid)
        workflow.notify(db, to, "automation", c["message"], f"{run['automation_name']}: {workflow.account_name(db, aid)}",
                        f"/accounts/{aid}?tab=playbooks" if aid else "/automation", aid, key, now)
        return f"Notified {len(to)}"
    if t == "launch_playbook":
        from . import executions
        tpl = playbooks.get(db, c["template_id"])
        if tpl is None or tpl["status"] != "published":
            raise workqueue.Permanent("not_published", "The playbook is no longer published.")
        if db.playbook_executions.find_one({"template_id": tpl["_id"], "account_id": aid,
                                            "status": {"$in": ["running", "paused"]}}, {"_id": 1}):
            return "Already running on this account"
        v = playbooks.version(db, tpl["_id"], tpl["current_version"])
        ex = executions.start(db, v, aid, workflow.resolve_person(db, c["owner"], aid), None, user.id,
                              {"kind": "automation", "automation_id": run["automation_id"], "run_id": run["_id"],
                               "summary": f"Started by the automation “{run['automation_name']}”",
                               "event": run.get("event") or {}}, dedupe_key=key, now=now)
        return f"Playbook {ex['_id']}" if ex else "Already launched by this run"
    if t == "update_record":
        n = db.tasks.update_many({"account_id": aid, "status": "open"}, {"$set": {"priority": c["value"]}}).modified_count
        audit(db, user, "automation_updated_tasks", "account", aid, detail={"priority": c["value"], "records": n})
        return f"{n} tasks updated"
    if t == "crm_operation":
        from . import health
        health.enqueue(db, aid, f"automation {run['automation_id']}", now)
        return "Health recalculation queued; the CRM summary follows when the CSP owns health"
    if t == "escalate_account":
        to = workflow.resolve_recipients(db, c["recipients"], aid)
        db.escalations.update_one({"_id": key}, {"$setOnInsert": {
            "account_id": aid, "reason": c["reason"], "recipients": to, "status": "open", "raised_at": now,
            "source": ref, "data_region": workflow.data_region(db, aid)}}, upsert=True)
        workflow.notify(db, to, "escalation", f"Escalation: {workflow.account_name(db, aid)}", c["reason"],
                        f"/accounts/{aid}?tab=playbooks", aid, key, now)
        audit(db, user, "account_escalated", "account", aid, detail={"recipients": len(to)})
        return f"Escalated to {len(to)}"
    if t == "schedule_follow_up":
        when = now + timedelta(days=c["in_days"])
        workqueue.enqueue(db, "automation.follow_up", {"run_id": run["_id"], "index": i, "title": c["title"],
                                                       "owner": c["owner"]},
                          run_after=when, dedupe_key=f"{key}:follow_up", run_as=run.get("run_as"), account_id=aid,
                          ref={"automation_run_id": run["_id"], "automation_id": run["automation_id"]}, now=now)
        return f"Follow-up scheduled for {when.date().isoformat()}"
    from . import survey_sends
    send, what = survey_sends.send_for_workflow(db, c, aid, {"kind": "automation", **ref}, key, now)
    if send is None:
        raise workqueue.Permanent("no_survey", what)
    return what


@workqueue.handler("automation.run", "Run an automation")
def _run(db: Database, item: dict, now: datetime) -> None:
    run = db.automation_runs.find_one({"_id": item["args"]["run_id"]})
    if run is None or run["status"] in ("succeeded", "skipped", "cancelled"):
        return
    ver = db.automation_versions.find_one({"automation_id": run["automation_id"], "version": run["version"]})
    if ver is None:
        raise workqueue.Permanent("bad_version", "The automation version this run belongs to is missing.")
    d = ver["definition"]
    db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {"status": "running", "started_at": run.get("started_at") or now}})
    ctx = conditions.context(db, run.get("account_id"), run.get("event"))
    if not conditions.evaluate(d["conditions"], ctx):
        db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {
            "status": "skipped", "matched": False, "explain": conditions.explain(d["conditions"], ctx), "finished_at": now}})
        return
    db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {"matched": True,
                                                                 "explain": conditions.explain(d["conditions"], ctx)}})
    user = _run_as(db, run)
    failed = 0
    for i, action in enumerate(d["actions"]):
        state = run["actions"][i] if i < len(run["actions"]) else {"status": "pending"}
        if state["status"] == "done":
            continue
        try:
            _allowed(db, user, ACTIONS[action["type"]][1], run.get("account_id"))
            result = _do(db, run, i, action, user, now)
        except workqueue.Permanent as exc:
            db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {
                f"actions.{i}.status": "failed", f"actions.{i}.error": f"{exc.code}: {exc.message}"}})
            raise
        except Exception as exc:  # noqa: BLE001 - recorded on the action; the run is retried
            failed += 1
            db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {
                f"actions.{i}.status": "failed", f"actions.{i}.error": f"{type(exc).__name__}: {str(exc)[:200]}"}})
            continue
        db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {
            f"actions.{i}.status": "done", f"actions.{i}.result": result, f"actions.{i}.error": None}})
    if failed:
        raise RuntimeError(f"{failed} action(s) failed")
    db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {"status": "succeeded", "finished_at": now,
                                                                 "error": None}})


@workqueue.handler("automation.follow_up", "Create a scheduled follow-up task")
def _follow_up(db: Database, item: dict, now: datetime) -> None:
    a = item["args"]
    run = db.automation_runs.find_one({"_id": a["run_id"]}) or {}
    tasks.create(db, item["account_id"], a["title"], workflow.resolve_person(db, a["owner"], item["account_id"]),
                 now.date(), "normal", "Scheduled by an automation.", "automation",
                 {"automation_run_id": a["run_id"], "automation_id": run.get("automation_id"),
                  "template_name": run.get("automation_name")}, f"aur:{a['run_id']}:{a['index']}:task", now=now)


def _on_dead(db: Database, item: dict, error: str, now: datetime) -> None:
    if item["kind"] == "automation.run":
        db.automation_runs.update_one({"_id": item["args"]["run_id"]},
                                      {"$set": {"status": "failed", "error": error, "finished_at": now}})


def _on_cancel(db: Database, item: dict, user: CurrentUser) -> None:
    if item["kind"] == "automation.run":
        db.automation_runs.update_one({"_id": item["args"]["run_id"], "status": "queued"},
                                      {"$set": {"status": "cancelled", "finished_at": utcnow()}})


def _on_retry(db: Database, item: dict, user: CurrentUser) -> None:
    if item["kind"] == "automation.run":
        db.automation_runs.update_one({"_id": item["args"]["run_id"]}, {"$set": {"status": "queued", "error": None,
                                                                                 "finished_at": None}})


workqueue.DEAD_HOOKS.append(_on_dead)
workqueue.CANCEL_HOOKS.append(_on_cancel)
workqueue.RETRY_HOOKS.append(_on_retry)


def _item_for(db: Database, run_id: str) -> dict:
    item = db.work_items.find_one({"kind": "automation.run", "args.run_id": run_id})
    if item is None:
        raise LookupError(run_id)
    return item


def retry_run(db: Database, user: CurrentUser, run_id: str) -> None:
    workqueue.retry(db, user, _item_for(db, run_id)["_id"])


def cancel_run(db: Database, user: CurrentUser, run_id: str) -> None:
    workqueue.cancel(db, user, _item_for(db, run_id)["_id"], "Cancelled from the run page")


def runs(db: Database, automation_id: str = "", status: str = "", limit: int = 200) -> list[dict]:
    q: dict = {}
    if automation_id:
        q["automation_id"] = automation_id
    if status in RUN_STATUSES:
        q["status"] = status
    return list(db.automation_runs.find(q).sort("created_at", -1).limit(limit))
