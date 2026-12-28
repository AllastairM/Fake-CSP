"""Automations: a trigger, conditions and actions (PRD 11, guide Phase 8; addendum §3, CSP-D-177).

A CS leader, CS manager or CS Ops user creates an automation as a draft, from scratch or from a starter template
(`automation_library`), and activates it. The trigger is an event (`events.TRIGGERS`) or a schedule (daily, weekly
or monthly, over every customer account in an optional segment). The conditions choose a branch: if they hold the
`actions` run, otherwise the `else_actions` (if/else, CSP-D-177); with no else actions the run is skipped.

A **test run** executes the current definition against one chosen account at once: actions that only create new
CSP records (a task, an in-app notification, a playbook launch) run for the tester and are marked as a test; actions
that leave the CSP or change existing records (email, survey, CRM operation, escalation, reassignment, record
update, follow-up) are recorded as "would" and not done. Archived automations cannot be edited or activated;
duplicating copies the definition into a new draft.

Activating Activating freezes the definition as a numbered version in `automation_versions` and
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

STATUSES = ("draft", "active", "inactive", "archived")
FREQUENCIES = {"daily": "Every day", "weekly": "Every week", "monthly": "Every month"}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SCHEDULE = "schedule"
MAX_SCHEDULED_ACCOUNTS = 5000
MAX_ACTIONS = 5
# Actions a test run performs (for the tester, marked as a test); every other action is recorded as "would".
TEST_PERFORMS = frozenset({"create_task", "send_notification", "launch_playbook"})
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
        raise Forbidden("Only CS leaders, CS managers and CS Ops can change automations.")


def get(db: Database, automation_id: str) -> dict | None:
    return db.automations.find_one({"_id": automation_id})


def listing(db: Database, status: str = "") -> list[dict]:
    q: dict = {"status": status} if status in STATUSES else {"status": {"$ne": "archived"}}
    rows = list(db.automations.find(q).sort([("status", 1), ("name", 1)]))
    for r in rows:
        r["failed"] = db.automation_runs.count_documents({"automation_id": r["_id"], "status": "failed"})
    return rows


def action_from_form(db: Database, form: dict, n: int, side: str = "a") -> dict | None:
    """Action `n` of a branch: `a` (the conditions hold) or `e` (else)."""
    kind = form.get(f"{side}_type_{n}") or ""
    if not kind:
        return None
    if kind not in ACTIONS:
        raise Invalid("Choose what each action does.")
    pre = f"{side}_{n}_{kind}_"  # each action type has its own fields, so names never collide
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


def _int(form: dict, key: str, lo: int, hi: int, label: str, default: int) -> int:
    raw = form.get(key)
    if raw in (None, ""):
        return default
    try:
        v = int(raw)
    except (TypeError, ValueError):
        raise Invalid(f"{label} must be a whole number.") from None
    if not lo <= v <= hi:
        raise Invalid(f"{label} must be from {lo} to {hi}.")
    return v


def schedule_from_form(form: dict) -> dict:
    """Schedule trigger fields: s_frequency, s_hour (UTC), s_weekday, s_day, s_segment_field, s_segment_values."""
    freq = form.get("s_frequency")
    if freq not in FREQUENCIES:
        raise Invalid("Choose how often the schedule runs: every day, week or month.")
    out: dict = {"frequency": freq, "hour": _int(form, "s_hour", 0, 23, "Hour (UTC)", 9)}
    if freq == "weekly":
        out["weekday"] = _int(form, "s_weekday", 0, 6, "Day of the week", 0)
    if freq == "monthly":
        out["day"] = _int(form, "s_day", 1, 28, "Day of the month", 1)
    seg = None
    if form.get("s_segment_field"):
        if form["s_segment_field"] not in playbooks.SEGMENT_FIELDS:
            raise Invalid("Choose what the audience segment is based on.")
        values = [v.strip() for v in str(form.get("s_segment_values") or "").split(",") if v.strip()]
        if not values:
            raise Invalid("Give at least one value for the audience segment, separated by commas.")
        seg = {"field": form["s_segment_field"], "values": values[:20]}
    out["segment"] = seg
    return out


def _definition(db: Database, form: dict, automation_id: str | None) -> dict:
    name = workflow.clean_text(form.get("name"), "name", 120, required=True)
    q = {"name": name} if not automation_id else {"name": name, "_id": {"$ne": automation_id}}
    if db.automations.find_one(q, {"_id": 1}):
        raise Invalid("Another automation already has this name.")
    trig = form.get("trigger")
    if trig == SCHEDULE:
        trigger = {"type": SCHEDULE, "schedule": schedule_from_form(form)}
    elif trig in events.TRIGGERS:
        trigger = {"type": trig}
    else:
        raise Invalid("Choose the event or schedule that starts the automation.")
    actions = [a for a in (action_from_form(db, form, n) for n in range(1, MAX_ACTIONS + 1)) if a]
    else_actions = [a for a in (action_from_form(db, form, n, "e") for n in range(1, MAX_ACTIONS + 1)) if a]
    conds = conditions.from_form(form)
    if else_actions and not conds["rules"]:
        raise Invalid("Add a condition before adding “otherwise” actions: with no condition, the otherwise branch "
                      "never runs.")
    return {"name": name, "description": workflow.clean_text(form.get("description"), "description", 500),
            "trigger": trigger, "conditions": conds, "actions": actions, "else_actions": else_actions}


def problems(db: Database, a: dict) -> list[str]:
    """What stops a saved automation from being activated, as messages for the person editing it."""
    out = []
    if not a.get("actions") and not a.get("else_actions"):
        out.append("Add at least one action.")
    t = (a.get("trigger") or {}).get("type")
    if t != SCHEDULE and t in events.TRIGGERS and not events.TRIGGERS[t][2]:
        out.append("This trigger's events arrive in a later guide phase, so the automation cannot run yet.")
    for x in [*(a.get("actions") or []), *(a.get("else_actions") or [])]:
        if x["type"] == "launch_playbook":
            tpl = playbooks.get(db, x["config"]["template_id"])
            if tpl is None or tpl["status"] != "published":
                out.append(f"The playbook “{(tpl or {}).get('name', x['config']['template_id'])}” is not published.")
    return out


def save(db: Database, user: CurrentUser, form: dict, automation_id: str = "") -> str:
    _require(db, user, "save", automation_id or None)
    now = utcnow()
    if automation_id:
        a = get(db, automation_id)
        if a is None:
            raise LookupError(automation_id)
        if a["status"] == "active":
            raise Invalid("Deactivate the automation before editing it.")
        if a["status"] == "archived":
            raise Invalid("Restore the automation before editing it.")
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
    return _insert(db, user, d, form.get("template_key"))


def _insert(db: Database, user: CurrentUser, d: dict, template_key: str | None = None,
            copied_from: str | None = None) -> str:
    now = utcnow()
    doc = {"_id": new_id("aut"), **d, "status": "draft", "version": 1, "lock": 1, "run_as": None,
           "created_at": now, "created_by": user.id, "updated_at": now, "updated_by": user.id, "last_run_at": None,
           "template_key": template_key or None, "copied_from": copied_from, "last_slot": None}
    try:
        db.automations.insert_one(doc)
    except DuplicateKeyError:
        raise Invalid("Another automation already has this name.") from None
    audit(db, user, "automation_created", "automation", doc["_id"],
          detail={"trigger": d["trigger"]["type"], "template": template_key, "copied_from": copied_from})
    return doc["_id"]


def _free_name(db: Database, base: str) -> str:
    base = base[:110]
    name, n = base, 2
    while db.automations.find_one({"name": name}, {"_id": 1}):
        name, n = f"{base} ({n})", n + 1
    return name


def duplicate(db: Database, user: CurrentUser, automation_id: str) -> str:
    _require(db, user, "duplicate", automation_id)
    a = get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    d = {k: copy.deepcopy(a.get(k)) for k in ("description", "trigger", "conditions", "actions", "else_actions")}
    d["else_actions"] = d["else_actions"] or []
    d["name"] = _free_name(db, f"Copy of {a['name']}")
    return _insert(db, user, d, a.get("template_key"), copied_from=automation_id)


def from_template(db: Database, user: CurrentUser, key: str) -> str:
    """A new draft from a starter template (`automation_library`)."""
    from . import automation_library
    _require(db, user, "create_from_template")
    tpl = automation_library.get(key)
    if tpl is None:
        raise LookupError(key)
    d = automation_library.definition(db, tpl)
    d["name"] = _free_name(db, tpl["name"])
    return _insert(db, user, d, key)


def set_archived(db: Database, user: CurrentUser, automation_id: str, archived: bool) -> None:
    _require(db, user, "archive" if archived else "restore", automation_id)
    a = get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    if archived and a["status"] == "active":
        raise Invalid("Deactivate the automation before archiving it.")
    if not archived and a["status"] != "archived":
        raise Invalid("Only an archived automation can be restored.")
    frozen = db.automation_versions.find_one({"automation_id": automation_id}, {"_id": 1})
    status = "archived" if archived else ("inactive" if frozen else "draft")
    db.automations.update_one({"_id": automation_id}, {"$set": {"status": status, "updated_at": utcnow(),
                                                                "updated_by": user.id}, "$inc": {"lock": 1}})
    audit(db, user, "automation_archived" if archived else "automation_restored", "automation", automation_id)


def activate(db: Database, user: CurrentUser, automation_id: str) -> None:
    _require(db, user, "activate", automation_id)
    a = get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    if a["status"] == "archived":
        raise Invalid("Restore the automation before activating it.")
    issues = problems(db, a)
    if issues:
        raise Invalid(" ".join(issues))
    definition = {k: copy.deepcopy(a.get(k)) for k in ("name", "trigger", "conditions", "actions", "else_actions")}
    definition["else_actions"] = definition["else_actions"] or []
    try:
        db.automation_versions.insert_one({"_id": new_id("auv"), "automation_id": automation_id,
                                           "version": a["version"], "definition": definition,
                                           "frozen_at": utcnow(), "frozen_by": user.id})
    except DuplicateKeyError:
        pass  # this version was frozen before (deactivated and activated again without edits)
    now = utcnow()
    sets = {"status": "active", "run_as": user.id, "activated_at": now, "activated_by": user.id}
    if a["trigger"]["type"] == SCHEDULE:  # the first run is the next slot after activation, never a past one
        sets["last_slot"] = latest_slot(a["trigger"]["schedule"], now)
    db.automations.update_one({"_id": automation_id}, {"$set": sets, "$inc": {"lock": 1}})
    audit(db, user, "automation_activated", "automation", automation_id, detail={"version": a["version"]})


def deactivate(db: Database, user: CurrentUser, automation_id: str) -> int:
    _require(db, user, "deactivate", automation_id)
    a = get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    if a["status"] != "active":
        raise Invalid("Only an active automation can be deactivated.")
    db.automations.update_one({"_id": automation_id}, {"$set": {"status": "inactive"}, "$inc": {"lock": 1}})
    now = utcnow()
    queued = [r["_id"] for r in db.automation_runs.find({"automation_id": automation_id, "status": "queued"}, {"_id": 1})]
    db.automation_runs.update_many({"_id": {"$in": queued}}, {"$set": {"status": "cancelled", "finished_at": now}})
    db.work_items.update_many({"ref.automation_run_id": {"$in": queued}, "status": "queued"},
                              {"$set": {"status": "cancelled", "finished_at": now, "cancelled_by": user.id}})
    audit(db, user, "automation_deactivated", "automation", automation_id, detail={"cancelled_runs": len(queued)})
    return len(queued)


def test_accounts(db: Database, grant, limit: int = 300) -> list[dict]:
    """Accounts a person may choose for a test: customer accounts their grant shows, by name."""
    out = []
    for d in db.crm_accounts.find({"deleted": {"$ne": True}, "record.account_type": "Customer"},
                                  {"record.display_name": 1}).sort("record.display_name", 1):
        if grant.sees(d["_id"]):
            out.append({"id": d["_id"], "name": (d.get("record") or {}).get("display_name") or d["_id"]})
            if len(out) >= limit:
                break
    return out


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


def describe_trigger(trigger: dict) -> str:
    if trigger.get("type") != SCHEDULE:
        return events.TRIGGERS.get(trigger.get("type"), (trigger.get("type"),))[0]
    s = trigger.get("schedule") or {}
    when = f"{s.get('hour', 0):02d}:00 UTC"
    if s.get("frequency") == "weekly":
        text = f"Every {WEEKDAYS[s.get('weekday', 0)]} at {when}"
    elif s.get("frequency") == "monthly":
        text = f"Day {s.get('day', 1)} of every month at {when}"
    else:
        text = f"Every day at {when}"
    seg = s.get("segment")
    who = (f"customer accounts whose {playbooks.SEGMENT_FIELDS.get(seg['field'], seg['field']).lower()} is "
           f"{', '.join(seg['values'])}") if seg else "every customer account"
    return f"{text}, for {who}"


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
    chosen = a["actions"] if holds else (a.get("else_actions") or [])
    return {"account_id": account_id, "account_name": workflow.account_name(db, account_id), "matched": holds,
            "branch": "then" if holds else ("else" if chosen else None),
            "explain": conditions.explain(a["conditions"], ctx, commercial=grant.commercial),
            "actions": [describe_action(db, x) for x in chosen]}


def test_run(db: Database, user: CurrentUser, grant, automation_id: str, account_id: str,
             now: datetime | None = None) -> dict:
    """Run the current definition against one account now, as a controlled test event (addendum §3 item 7).

    Actions in TEST_PERFORMS run for the tester and are marked as a test; every other action is recorded as
    "would ..." and not done. The run is stored with `test: True` and the version it used ("draft" when the
    definition has not been activated as it stands)."""
    _require(db, user, "test_run", automation_id)
    a = get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    account_id = (account_id or "").strip()
    if not account_id or not grant.sees(account_id) or \
            not db.crm_accounts.find_one({"_id": account_id, "deleted": {"$ne": True}}, {"_id": 1}):
        raise Invalid("Choose an account you can see.")
    now = now or utcnow()
    frozen = db.automation_versions.find_one({"automation_id": automation_id, "version": a["version"]}, {"_id": 1})
    ev = {"type": a["trigger"]["type"], "test": True}
    run = _new_run(a, ev, f"test:{new_id('evt')}", account_id, None, now)
    run.update(test=True, run_by=user.id, run_as=user.id, version_label=str(a["version"]) if frozen else "draft",
               dedupe_key=f"test:{run['_id']}",
               definition={k: copy.deepcopy(a.get(k)) for k in ("trigger", "conditions", "actions", "else_actions")})
    db.automation_runs.insert_one(run)
    _execute(db, run, run["definition"], user, now, test=True)
    audit(db, user, "automation_test_run", "automation", automation_id,
          detail={"account_id": account_id, "run_id": run["_id"]})
    return db.automation_runs.find_one({"_id": run["_id"]})


# ---- runs -----------------------------------------------------------------------------------------

def _new_run(a: dict, ev: dict, event_id: str, account_id: str | None, dedupe_key: str | None,
             now: datetime) -> dict:
    run = {"_id": new_id("aur"), "automation_id": a["_id"], "automation_name": a["name"],
           "version": a["version"], "event_id": event_id, "event_type": ev["type"],
           "event": {k: ev.get(k) for k in ("type", "status", "previous_status", "score", "kind", "template_id",
                                            "slot") if k in ev},
           "account_id": account_id, "status": "queued", "matched": None, "branch": None, "explain": [],
           "run_as": a.get("run_as"), "actions": [], "test": False,
           "created_at": now, "started_at": None, "finished_at": None, "error": None}
    if dedupe_key:
        run["dedupe_key"] = dedupe_key
    return run


def _queue_run(db: Database, a: dict, run: dict, now: datetime) -> bool:
    try:
        db.automation_runs.insert_one(run)
    except DuplicateKeyError:
        return False
    workqueue.enqueue(db, "automation.run", {"run_id": run["_id"]}, dedupe_key=f"aur:{run['_id']}",
                      run_as=a.get("run_as"), account_id=run.get("account_id"),
                      ref={"automation_run_id": run["_id"], "automation_id": a["_id"]}, now=now)
    db.automations.update_one({"_id": a["_id"]}, {"$set": {"last_run_at": now}})
    return True


def start_for_event(db: Database, ev: dict, now: datetime | None = None) -> int:
    now = now or utcnow()
    n = 0
    for a in db.automations.find({"status": "active", "trigger.type": ev["type"]}):
        run = _new_run(a, ev, ev["_id"], ev.get("account_id"), f"{a['_id']}:{a['version']}:{ev['_id']}", now)
        n += _queue_run(db, a, run, now)
    return n


# ---- schedules ------------------------------------------------------------------------------------

def latest_slot(schedule: dict, now: datetime) -> datetime:
    """The most recent time at or before `now` when `schedule` is due (UTC)."""
    hour = int(schedule.get("hour") or 0)
    day = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    freq = schedule.get("frequency")
    if freq == "weekly":
        day -= timedelta(days=(day.weekday() - int(schedule.get("weekday") or 0)) % 7)
        return day if day <= now else day - timedelta(days=7)
    if freq == "monthly":
        dom = int(schedule.get("day") or 1)
        cand = day.replace(day=dom)
        if cand > now:
            prev = (cand.replace(day=1) - timedelta(days=1))
            cand = prev.replace(day=dom)
        return cand
    return day if day <= now else day - timedelta(days=1)


def _audience(db: Database, segment: dict | None) -> list[str]:
    """Customer accounts the schedule runs for: every customer account the CSP holds, within the segment."""
    q = {"deleted": {"$ne": True}, "record.account_type": "Customer"}
    ids = [d["_id"] for d in db.crm_accounts.find(q, {"_id": 1}).sort("_id", 1).limit(MAX_SCHEDULED_ACCOUNTS)]
    return [i for i in ids if playbooks.in_segment(db, segment, i)]


def run_schedules(db: Database, now: datetime | None = None) -> int:
    """Start one run per account for each active scheduled automation whose slot has come (hourly job). A slot
    is claimed with a compare-and-set on `last_slot`, and each run is deduplicated on (automation, version, slot,
    account), so two workers or a repeated tick start nothing twice."""
    from ..db import as_utc
    now = now or utcnow()
    n = 0
    for a in db.automations.find({"status": "active", "trigger.type": SCHEDULE}):
        slot = latest_slot(a["trigger"]["schedule"], now)
        last = as_utc(a.get("last_slot"))
        if last is not None and slot <= last:
            continue
        if not db.automations.update_one({"_id": a["_id"], "last_slot": a.get("last_slot")},
                                         {"$set": {"last_slot": slot}}).modified_count:
            continue
        ev = {"type": SCHEDULE, "slot": slot.isoformat()}
        for aid in _audience(db, a["trigger"]["schedule"].get("segment")):
            run = _new_run(a, ev, f"schedule:{slot.isoformat()}", aid,
                           f"{a['_id']}:{a['version']}:{slot.isoformat()}:{aid}", now)
            n += _queue_run(db, a, run, now)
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


def _do_test(db: Database, run: dict, i: int, action: dict, user: CurrentUser, now: datetime) -> str:
    """A test run's action: performed for the tester and marked as a test, or recorded as what would happen."""
    c, t, aid = action["config"], action["type"], run.get("account_id")
    key = f"aur:{run['_id']}:{run.get('branch')}:{i}"
    ref = {"automation_run_id": run["_id"], "automation_id": run["automation_id"],
           "template_name": run["automation_name"], "test": True}
    if t == "create_task":
        task = tasks.create(db, aid, f"[Test] {c['title']}", user.id, now.date() + timedelta(days=c["due_in_days"]),
                            c["priority"], c.get("description") or "", "automation", ref, key, created_by=user.id,
                            now=now)
        return f"Test task {task['_id']} for {user.name}"
    if t == "send_notification":
        workflow.notify(db, [user.id], "automation", f"[Test] {c['message']}",
                        f"{run['automation_name']}: {workflow.account_name(db, aid)}", f"/automation/runs/{run['_id']}",
                        aid, key, now)
        return f"Test notification to {user.name} (would notify the chosen recipients)"
    if t == "launch_playbook":
        from . import executions
        tpl = playbooks.get(db, c["template_id"])
        if tpl is None or tpl["status"] != "published":
            raise workqueue.Permanent("not_published", "The playbook is no longer published.")
        v = playbooks.version(db, tpl["_id"], tpl["current_version"])
        ex = executions.start(db, v, aid, user.id, user.id, user.id,
                              {"kind": "automation_test", "automation_id": run["automation_id"], "run_id": run["_id"],
                               "summary": f"Test launch by the automation “{run['automation_name']}”"},
                              dedupe_key=key, now=now, extra={"test": True})
        if ex:
            executions.drain(db, ex["_id"])
        return f"Test playbook {ex['_id']} owned by {user.name}" if ex else "Already launched by this test"
    return "Would: " + describe_action(db, action)


def _do(db: Database, run: dict, i: int, action: dict, user: CurrentUser, now: datetime) -> str:
    c, t, aid = action["config"], action["type"], run.get("account_id")
    key = f"aur:{run['_id']}:{i}" if run.get("branch") != "else" else f"aur:{run['_id']}:else:{i}"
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
            n = db.playbook_executions.update_many({"account_id": aid, "status": {"$in": ["running", "paused"]},
                                                    "test": {"$ne": True}},
                                                   {"$set": {"owner_id": owner}}).modified_count
        else:
            n = db.tasks.update_many({"account_id": aid, "status": "open", "source": "automation",
                                      "archived_at": None},
                                     {"$set": {"owner_id": owner}, "$inc": {"version": 1}}).modified_count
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
        if db.playbook_executions.find_one({"template_id": tpl["_id"], "account_id": aid, "test": {"$ne": True},
                                            "status": {"$in": ["running", "paused"]}}, {"_id": 1}):
            return "Already running on this account"
        v = playbooks.version(db, tpl["_id"], tpl["current_version"])
        ex = executions.start(db, v, aid, workflow.resolve_person(db, c["owner"], aid), None, user.id,
                              {"kind": "automation", "automation_id": run["automation_id"], "run_id": run["_id"],
                               "summary": f"Started by the automation “{run['automation_name']}”",
                               "event": run.get("event") or {}}, dedupe_key=key, now=now)
        return f"Playbook {ex['_id']}" if ex else "Already launched by this run"
    if t == "update_record":
        n = db.tasks.update_many({"account_id": aid, "status": "open", "archived_at": None},
                                 {"$set": {"priority": c["value"]}, "$inc": {"version": 1}}).modified_count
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


def _execute(db: Database, run: dict, d: dict, user: CurrentUser | None, now: datetime, test: bool = False) -> None:
    """Choose the branch (once: a retry keeps the branch the first attempt chose), then do its actions. Each action
    finishes once; a retry repeats only those that did not."""
    db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {"status": "running",
                                                                 "started_at": run.get("started_at") or now}})
    if run.get("branch") is None:
        ctx = conditions.context(db, run.get("account_id"), run.get("event"))
        holds = conditions.evaluate(d["conditions"], ctx)
        chosen = d["actions"] if holds else (d.get("else_actions") or [])
        branch = "then" if holds else ("else" if chosen else None)
        sets = {"matched": holds, "branch": branch, "explain": conditions.explain(d["conditions"], ctx),
                "actions": [{"index": i, "type": x["type"], "status": "pending", "result": None, "error": None}
                            for i, x in enumerate(chosen)]}
        if branch is None:
            sets.update(status="skipped", finished_at=now)
        db.automation_runs.update_one({"_id": run["_id"]}, {"$set": sets})
        run = db.automation_runs.find_one({"_id": run["_id"]})
        if branch is None:
            return
    chosen = d["actions"] if run["branch"] == "then" else (d.get("else_actions") or [])
    if user is None:
        user = _run_as(db, run)
    failed = 0
    for i, action in enumerate(chosen):
        state = run["actions"][i] if i < len(run["actions"]) else {"status": "pending"}
        if state["status"] == "done":
            continue
        try:
            _allowed(db, user, ACTIONS[action["type"]][1], run.get("account_id"))
            result = _do_test(db, run, i, action, user, now) if test else _do(db, run, i, action, user, now)
        except workqueue.Permanent as exc:
            db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {
                f"actions.{i}.status": "failed", f"actions.{i}.error": f"{exc.code}: {exc.message}"}})
            if test:
                failed += 1
                continue
            raise
        except Exception as exc:  # noqa: BLE001 - recorded on the action; the run is retried
            failed += 1
            db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {
                f"actions.{i}.status": "failed", f"actions.{i}.error": f"{type(exc).__name__}: {str(exc)[:200]}"}})
            continue
        db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {
            f"actions.{i}.status": "done", f"actions.{i}.result": result, f"actions.{i}.error": None}})
    if failed:
        if test:
            db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {
                "status": "failed", "finished_at": now, "error": f"{failed} action(s) failed"}})
            return
        raise RuntimeError(f"{failed} action(s) failed")
    db.automation_runs.update_one({"_id": run["_id"]}, {"$set": {"status": "succeeded", "finished_at": now,
                                                                 "error": None}})


@workqueue.handler("automation.run", "Run an automation")
def _run(db: Database, item: dict, now: datetime) -> None:
    run = db.automation_runs.find_one({"_id": item["args"]["run_id"]})
    if run is None or run["status"] in ("succeeded", "skipped", "cancelled"):
        return
    ver = db.automation_versions.find_one({"automation_id": run["automation_id"], "version": run["version"]})
    if ver is None:
        raise workqueue.Permanent("bad_version", "The automation version this run belongs to is missing.")
    d = {"else_actions": [], **ver["definition"]}
    if run.get("branch") is None:
        # The person is checked before anything happens; their permission on the account is checked per action.
        _run_as(db, run)
    _execute(db, run, d, None, now)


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
        run = db.automation_runs.find_one({"_id": run_id}, {"test": 1})
        if run is not None and run.get("test"):
            raise Invalid("A test run is not retried. Run the test again.")
        raise LookupError(run_id)
    return item


def retry_run(db: Database, user: CurrentUser, run_id: str) -> None:
    workqueue.retry(db, user, _item_for(db, run_id)["_id"])


def cancel_run(db: Database, user: CurrentUser, run_id: str) -> None:
    workqueue.cancel(db, user, _item_for(db, run_id)["_id"], "Cancelled from the run page")


def runs(db: Database, automation_id: str = "", status: str = "", limit: int = 200, test: bool | None = None) -> list[dict]:
    q: dict = {}
    if automation_id:
        q["automation_id"] = automation_id
    if status in RUN_STATUSES:
        q["status"] = status
    if test is not None:
        q["test"] = True if test else {"$ne": True}
    return list(db.automation_runs.find(q).sort("created_at", -1).limit(limit))
