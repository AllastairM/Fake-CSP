"""Playbook executions: the engine that runs published versions (PRD 10.4, 11.4, guide Phase 8).

An execution is pinned to the version it started with (`version_id`); later publishes never change it.
Its state is three fields: `current` (the step it is on), `waiting` (a task or a timer it waits for) and
`epoch` (bumped on pause, resume and retry, so work queued before them is ignored).

Each step runs as a durable work item (`playbook.step`), keyed by execution, step and epoch. A step:

1. checks, at execution time, that the person whose permissions the playbook uses (`run_as`) may still
   work playbooks on the account (ROLE_MAPPING section 6); if not it fails with `permission_revoked`;
2. applies its effect idempotently (a task, notification or email keyed by execution and step exists once,
   however often the step runs);
3. moves `current` forward with a compare-and-set on (`current`, `epoch`), then queues the next step.

If the process dies between 3's two writes, the step's lease expires, the step runs again, sees that
`current` has moved and queues the next step itself (`ensure_current`). `repair` sweeps for anything else.
Waits are queued items with a future `run_after`; a task step that waits is resumed when its task closes.

A **test** execution (`test: True`, addendum §4 item 6) previews a template, its draft or a published version, on
one account: it carries its own graph, belongs to the person testing, and walks the path the conditions choose.
Tasks and in-app notifications go to that person and are marked as a test; waits are skipped; email, surveys,
milestones, escalations and reassignment are recorded as "would" and not done; completing one emits no event.
"""
from __future__ import annotations

from collections import deque
from datetime import date, datetime, timedelta

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..access import Grant
from ..audit import audit
from ..db import as_utc, new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, conditions, events, playbooks, tasks, workflow, workqueue
from .assignments import may_write

STATUSES = ("running", "paused", "completed", "cancelled", "failed")
ACTIVE = ("running", "paused")
INLINE_STEPS = 30


def get(db: Database, execution_id: str) -> dict | None:
    return db.playbook_executions.find_one({"_id": execution_id})


HELD_IN_TEST = {"email": "Would email", "survey": "Would send the survey", "milestone": "Would add the milestone",
                "escalation": "Would escalate", "assignment": "Would change the owner"}


def graph_of(db: Database, ex: dict) -> dict:
    if ex.get("graph"):  # test executions carry the graph they previewed
        return ex["graph"]
    v = db.playbook_versions.find_one({"_id": ex["version_id"]}, {"graph": 1})
    return (v or {}).get("graph") or {"nodes": [], "edges": []}


def _node(graph: dict, node_id: str) -> dict | None:
    return next((n for n in graph["nodes"] if n["id"] == node_id), None)


def _next(graph: dict, node_id: str, label: str) -> str | None:
    e = next((e for e in graph["edges"] if e["from"] == node_id and e["label"] == label), None)
    return e["to"] if e else None


def _account(db: Database, account_id: str) -> dict:
    rec = (db.crm_accounts.find_one({"_id": account_id}) or {}).get("record") or {}
    return {"id": account_id, **rec}


def _owns(db: Database, capability: str) -> bool:
    doc = db.meta.find_one({"_id": "crm_ownership"}) or {}
    return (doc.get("ownership") or {}).get(capability) == "csp"


# ---- starting -------------------------------------------------------------------------------------

def _enqueue(db: Database, ex: dict, node_id: str, run_after: datetime | None = None, suffix: str = "",
             now: datetime | None = None) -> str:
    return workqueue.enqueue(db, "playbook.step", {"execution_id": ex["_id"], "node_id": node_id,
                                                   "epoch": ex["epoch"]},
                             run_after=run_after, dedupe_key=f"pbx:{ex['_id']}:{node_id}:{ex['epoch']}{suffix}",
                             run_as=ex.get("run_as"), account_id=ex["account_id"],
                             ref={"execution_id": ex["_id"]}, now=now)


def start(db: Database, version_doc: dict, account_id: str, owner_id: str | None, started_by: str | None,
          run_as: str | None, trigger: dict, dedupe_key: str | None = None, now: datetime | None = None,
          source: str = "csp", extra: dict | None = None) -> dict | None:
    """Create an execution on `version_doc` and queue its first step. None when `dedupe_key` exists."""
    now = now or utcnow()
    graph = version_doc["graph"]
    first = next(n["id"] for n in graph["nodes"] if n["type"] == "start")
    doc = {"_id": new_id("pbx"), "account_id": account_id, "template_id": version_doc["template_id"],
           "template_name": version_doc["name"], "category": version_doc.get("category"),
           "version": version_doc["version"], "version_id": version_doc["_id"], "status": "running",
           "owner_id": owner_id, "started_by": started_by, "run_as": run_as, "trigger": trigger,
           "event": trigger.get("event") or {}, "current": first, "waiting": None, "epoch": 0, "escalated": False,
           "step_log": [{"at": now, "node_id": first, "type": "start", "label": "Started", "outcome": "started",
                         "detail": trigger.get("summary") or "", "by": started_by}],
           "notes": [], "started_at": now, "updated_at": now, "completed_at": None, "outcome": None,
           "error": None, "source": source, "data_region": workflow.data_region(db, account_id), **(extra or {})}
    if dedupe_key:
        doc["dedupe_key"] = dedupe_key
    try:
        db.playbook_executions.insert_one(doc)
    except DuplicateKeyError:
        return None
    audit(db, workflow.actor(db, started_by), "playbook_started", "playbook_execution", doc["_id"],
          detail={"account_id": account_id, "template_id": doc["template_id"], "version": doc["version"],
                  "trigger": trigger.get("kind")})
    if owner_id and owner_id != started_by and not doc.get("test"):
        workflow.notify(db, [owner_id], "playbook", f"Playbook started: {doc['template_name']}",
                        workflow.account_name(db, account_id), f"/playbooks/executions/{doc['_id']}", account_id,
                        f"pbx_owner:{doc['_id']}", now)
    _enqueue(db, doc, first, now=now)
    return doc


def drain(db: Database, execution_id: str, now_fn=utcnow, limit: int = INLINE_STEPS) -> int:
    """Run this execution's due steps now, so a person sees their effect at once. The queue stays the
    record: anything not run here is run by the worker."""
    n = 0
    for _ in range(limit):
        item = db.work_items.find_one({"ref.execution_id": execution_id, "kind": "playbook.step", "status": "queued",
                                       "run_after": {"$lte": now_fn()}}, {"_id": 1})
        if item is None or workqueue.run_now(db, item["_id"], "inline", now_fn) is None:
            break
        n += 1
    return n


def _check(db: Database, user: CurrentUser, grant: Grant, account: dict, action: str, record_id: str | None = None) -> None:
    if not grant.sees(account["id"]):
        raise LookupError(account["id"])
    if not can(user, "playbook_execution") or not may_write(db, user, "playbook_execution", account):
        audit(db, user, "permission_denied", "playbook_execution", record_id or account["id"], detail={"action": action})
        raise Forbidden("You cannot run playbooks on this account.")


def launch(db: Database, user: CurrentUser, grant: Grant, account: dict, template_id: str, owner_id: str = "",
           now: datetime | None = None) -> dict:
    """Launch the template's current published version on an account by hand."""
    _check(db, user, grant, account, "launch")
    t = playbooks.get(db, template_id)
    if t is None or t.get("hidden") or t["status"] != "published" or not t.get("current_version"):
        raise Invalid("Choose a published playbook.")
    if db.playbook_executions.find_one({"template_id": template_id, "account_id": account["id"],
                                        "test": {"$ne": True}, "status": {"$in": list(ACTIVE)}}, {"_id": 1}):
        raise Invalid(f"“{t['name']}” is already running on this account.")
    owner = owner_id or workflow.resolve_person(db, "account_csm", account["id"]) or user.id
    if owner not in {p["_id"] for p in workflow.people(db)}:
        raise Invalid("Choose who owns the playbook.")
    v = playbooks.version(db, template_id, t["current_version"])
    summary = "Launched by hand" + ("" if playbooks.in_segment(db, v.get("target_segment"), account["id"])
                                    else " (outside the template's target segment)")
    ex = start(db, v, account["id"], owner, user.id, user.id, {"kind": "manual", "summary": summary}, now=now)
    drain(db, ex["_id"])
    return get(db, ex["_id"])


def test_launch(db: Database, user: CurrentUser, grant: Grant, account: dict, template_id: str, use: str = "draft",
                now: datetime | None = None) -> dict:
    """Preview a template on one account as a test execution owned by `user` (see the module note). `use` is
    "draft" (the template's draft, published or not) or "published" (its current version)."""
    _check(db, user, grant, account, "test_launch")
    t = playbooks.get(db, template_id)
    if t is None or t.get("hidden"):
        raise LookupError(template_id)
    if use == "published":
        if not t.get("current_version"):
            raise Invalid("This playbook has no published version yet. Test its draft instead.")
        v = playbooks.version(db, template_id, t["current_version"])
        graph = v["graph"]
    else:
        graph = t["draft"]["graph"]
        issues = playbooks.problems(graph)
        if issues:
            raise Invalid("Fix the draft before testing it: " + " ".join(issues[:3]))
        v = {"_id": f"draft:{template_id}:{t.get('version')}", "template_id": template_id, "name": t["name"],
             "category": t.get("category"), "version": "draft", "graph": graph}
    ex = start(db, v, account["id"], user.id, user.id, user.id,
               {"kind": "test", "summary": f"Test of the {'draft' if use != 'published' else 'published version'} "
                                           f"by {user.name}"},
               now=now, extra={"test": True, "graph": graph})
    drain(db, ex["_id"])
    audit(db, user, "playbook_test_launched", "playbook_execution", ex["_id"],
          detail={"template_id": template_id, "use": use, "account_id": account["id"]})
    return get(db, ex["_id"])


def launch_for_event(db: Database, ev: dict, now: datetime | None = None) -> int:
    """Automatic launches: published templates whose trigger step names this event and whose target
    segment and trigger conditions match. One per template, account and event; never while one runs."""
    if not ev.get("account_id"):
        return 0
    n = 0
    for t in db.playbook_templates.find({"status": "published", "trigger.event": ev["type"]}):
        v = playbooks.version(db, t["_id"], t["current_version"])
        if v is None or not v.get("trigger") or not playbooks.in_segment(db, v.get("target_segment"), ev["account_id"]):
            continue
        acc = db.crm_accounts.find_one({"_id": ev["account_id"], "deleted": {"$ne": True}}, {"_id": 1})
        if acc is None:
            continue
        if not conditions.evaluate(v["trigger"].get("conditions"), conditions.context(db, ev["account_id"], ev)):
            continue
        if db.playbook_executions.find_one({"template_id": t["_id"], "account_id": ev["account_id"],
                                            "test": {"$ne": True}, "status": {"$in": list(ACTIVE)}}, {"_id": 1}):
            continue
        owner = workflow.resolve_person(db, "account_csm", ev["account_id"])
        label = events.TRIGGERS[ev["type"]][0]
        evt = {k: ev.get(k) for k in ("type", "status", "previous_status", "score", "kind", "template_id") if k in ev}
        if start(db, v, ev["account_id"], owner, None, v.get("published_by"),
                 {"kind": "event", "event_id": ev["_id"], "event_type": ev["type"], "summary": f"Started by: {label}",
                  "event": evt}, dedupe_key=f"auto:{t['_id']}:{ev['account_id']}:{ev['_id']}", now=now):
            n += 1
    return n


# ---- the step engine ------------------------------------------------------------------------------

def _permission(db: Database, ex: dict) -> None:
    uid = ex.get("run_as")
    if not uid:
        return  # the system: starter library versions and CRM imports
    doc = db.users.find_one({"_id": uid})
    if not doc or not doc.get("active"):
        raise workqueue.Permanent("permission_revoked", "The person this playbook runs as is no longer active.")
    user = CurrentUser.from_doc(doc)
    if not may_write(db, user, "playbook_execution", _account(db, ex["account_id"])):
        raise workqueue.Permanent("permission_revoked",
                                  f"{user.name} can no longer run playbooks on this account.")


def _log(node: dict, outcome: str, detail: str = "", at: datetime | None = None) -> dict:
    return {"at": at or utcnow(), "node_id": node["id"], "type": node["type"], "label": node["label"],
            "outcome": outcome, "detail": detail[:300], "by": None}


def _apply(db: Database, ex: dict, node: dict, now: datetime) -> tuple[str, str, str]:
    """(what next, edge label or outcome, detail). What next: next | wait | end."""
    c, t, aid = node.get("config") or {}, node["type"], ex["account_id"]
    key = f"pbx:{ex['_id']}:{node['id']}"
    if t in ("start", "trigger"):
        return "next", "", ""
    if ex.get("test"):
        held = _apply_test(db, ex, node, c, key, now)
        if held is not None:
            return held
    if t == "condition":
        ctx = conditions.context(db, aid, ex.get("event"), execution_id=ex["_id"])
        holds = conditions.evaluate(c.get("conditions"), ctx)
        return "next", "yes" if holds else "no", conditions.saw(c.get("conditions"), ctx)
    if t == "branch":
        ctx = conditions.context(db, aid, ex.get("event"), execution_id=ex["_id"])
        for o in c.get("options") or []:
            if conditions.evaluate(o.get("conditions"), ctx):
                return "next", o["key"], f"Took “{o['label']}”: {conditions.saw(o.get('conditions'), ctx)}"
        return "next", "default", "Took the default path: " + "; ".join(
            f"“{o['label']}” did not hold ({conditions.saw(o.get('conditions'), ctx)})" for o in c.get("options") or [])
    if t == "task":
        owner = workflow.resolve_person(db, c.get("owner"), aid, ex.get("owner_id"))
        task = tasks.create(db, aid, c.get("title") or node["label"], owner,
                            now.date() + timedelta(days=int(c.get("due_in_days") or 0)), c.get("priority", "normal"),
                            c.get("description") or "", "playbook",
                            {"execution_id": ex["_id"], "node_id": node["id"], "template_name": ex["template_name"]},
                            key, escalate_after_days=c.get("escalate_after_days"), now=now)
        if c.get("wait") and task["status"] == "open":
            return "wait", "task", task["_id"]
        return "next", "", f"Task “{task['title']}”" + (" done" if task["status"] == "done" else " created")
    if t == "wait":
        w = ex.get("waiting") or {}
        until = as_utc(w["until"]) if w.get("node_id") == node["id"] and w.get("until") else \
            now + timedelta(days=int(c.get("days") or 0), hours=int(c.get("hours") or 0))
        if now >= until:
            return "next", "", "Wait over"
        return "wait", "delay", until.isoformat()
    if t == "notification":
        to = workflow.resolve_recipients(db, c.get("recipients"), aid, ex.get("owner_id"))
        workflow.notify(db, to, "playbook", c.get("message") or node["label"],
                        f"{ex['template_name']}: {workflow.account_name(db, aid)}",
                        f"/playbooks/executions/{ex['_id']}", aid, key, now)
        return "next", "", f"Notified {len(to)}"
    if t == "email":
        to = workflow.resolve_recipients(db, c.get("recipients"), aid, ex.get("owner_id"))
        workflow.queue_email(db, to, c.get("subject") or node["label"],
                             f"{c.get('body') or ''}\n\n{ex['template_name']}: {workflow.account_name(db, aid)}",
                             key, aid, {"execution_id": ex["_id"], "node_id": node["id"]}, now)
        return "next", "", f"Email queued to {len(to)}"
    if t == "assignment":
        owner = workflow.resolve_person(db, c.get("owner"), aid, ex.get("owner_id"))
        if owner:
            db.playbook_executions.update_one({"_id": ex["_id"]}, {"$set": {"owner_id": owner}})
            if c.get("reassign_open_tasks"):
                db.tasks.update_many({"source_ref.execution_id": ex["_id"], "status": "open"},
                                     {"$set": {"owner_id": owner}, "$inc": {"version": 1}})
        return "next", "", f"Owner: {workflow.selector_label(db, 'user:' + owner) if owner else 'nobody found'}"
    if t == "survey":
        return _survey_step(db, ex, node, c, key, now)
    if t == "milestone":
        from . import success_plans
        return "next", "", success_plans.milestone_from_playbook(
            db, aid, c.get("title") or node["label"], now.date() + timedelta(days=int(c.get("due_in_days") or 0)),
            ex.get("owner_id"), {"execution_id": ex["_id"], "node_id": node["id"]}, key, now)
    if t == "escalation":
        to = workflow.resolve_recipients(db, c.get("to"), aid, ex.get("owner_id"))
        workflow.notify(db, to, "escalation", f"Escalation: {workflow.account_name(db, aid)}",
                        c.get("reason"), f"/playbooks/executions/{ex['_id']}", aid, key, now)
        db.playbook_executions.update_one({"_id": ex["_id"]}, {"$set": {"escalated": True}})
        audit(db, None, "playbook_escalated", "playbook_execution", ex["_id"], detail={"recipients": len(to)})
        return "next", "", f"Escalated to {len(to)}: {c.get('reason')}"
    if t == "completion":
        return "end", c.get("outcome") or "Completed", ""
    return "next", "", ""


def _apply_test(db: Database, ex: dict, node: dict, c: dict, key: str, now: datetime) -> tuple[str, str, str] | None:
    """A test execution's version of a step, or None when the step runs as normal (conditions, branches, end)."""
    t, aid, me = node["type"], ex["account_id"], ex.get("owner_id")
    if t in HELD_IN_TEST:
        what = describe_step(db, node)
        return "next", "", f"{HELD_IN_TEST[t]}: {what}" if what else HELD_IN_TEST[t]
    if t == "wait":
        return "next", "", f"Would wait {int(c.get('days') or 0)} day(s) {int(c.get('hours') or 0)} hour(s); skipped in a test"
    if t == "task":
        task = tasks.create(db, aid, f"[Test] {c.get('title') or node['label']}", me,
                            now.date() + timedelta(days=int(c.get("due_in_days") or 0)), c.get("priority", "normal"),
                            c.get("description") or "", "playbook",
                            {"execution_id": ex["_id"], "node_id": node["id"], "template_name": ex["template_name"],
                             "test": True}, key, now=now)
        return "next", "", f"Test task “{task['title']}” for the tester" + (" (would wait until done)" if c.get("wait") else "")
    if t == "notification":
        workflow.notify(db, [me] if me else [], "playbook", f"[Test] {c.get('message') or node['label']}",
                        f"{ex['template_name']}: {workflow.account_name(db, aid)}", f"/playbooks/executions/{ex['_id']}",
                        aid, key, now)
        return "next", "", "Test notification to the tester (would notify the chosen recipients)"
    return None


def describe_step(db: Database, node: dict) -> str:
    try:
        return playbooks.describe(db, node)
    except Exception:  # noqa: BLE001 - a description is only a label
        return node.get("label") or ""


def _survey_step(db: Database, ex: dict, node: dict, c: dict, key: str, now: datetime) -> tuple[str, str, str]:
    """Email the survey (once per run and step), then optionally wait up to `wait_days` for a response. A response
    wakes the step early (`on_survey_response`); the timeout is a queued item, so it survives restarts."""
    from . import survey_responses, survey_sends
    w = ex.get("waiting") or {}
    if w.get("kind") == "survey" and w.get("node_id") == node["id"]:
        if db.survey_distributions.find_one({"send_id": w.get("send_id"), "responded": True}, {"_id": 1}):
            r = survey_responses.latest_for_execution(db, ex["_id"])
            got = f": {r['category']} ({r['score']})" if r and r.get("category") else ""
            return "next", "", f"Response received{got}"
        until = as_utc(w["until"])
        if now >= until:
            return "next", "", f"No response within {c.get('wait_days')} days"
        return "wait", "survey", f"{until.isoformat()}|{w.get('send_id')}"
    send, what = survey_sends.send_for_workflow(
        db, c, ex["account_id"], {"kind": "playbook", "execution_id": ex["_id"], "node_id": node["id"],
                                  "template_name": ex["template_name"]}, key, now)
    wait_days = int(c.get("wait_days") or 0)
    if send and send.get("invited") and wait_days:
        return "wait", "survey", f"{(now + timedelta(days=wait_days)).isoformat()}|{send['_id']}"
    return "next", "", what


def on_survey_response(db: Database, execution_id: str, dist: dict, now: datetime) -> None:
    ex = get(db, execution_id)
    w = (ex or {}).get("waiting") or {}
    if not ex or ex["status"] != "running" or w.get("kind") != "survey" or w.get("send_id") != dist.get("send_id"):
        return
    _enqueue(db, ex, ex["current"], suffix=f":survey:{dist['_id']}", now=now)
    drain(db, ex["_id"])


@workqueue.handler("playbook.step", "Run a playbook step")
def _step(db: Database, item: dict, now: datetime) -> None:
    args = item["args"]
    ex = get(db, args["execution_id"])
    if ex is None or ex["status"] != "running" or ex["epoch"] != args["epoch"]:
        return  # cancelled, paused or superseded: nothing to do
    if ex["current"] != args["node_id"]:
        ensure_current(db, ex, now)  # a previous run moved on but died before queueing the next step
        return
    _permission(db, ex)
    graph = graph_of(db, ex)
    node = _node(graph, args["node_id"])
    if node is None:
        raise workqueue.Permanent("bad_version", "The step is missing from the published version.")
    what, label, detail = _apply(db, ex, node, now)
    guard = {"_id": ex["_id"], "current": node["id"], "epoch": ex["epoch"], "status": "running"}
    if what == "wait":
        waiting = {"kind": label, "node_id": node["id"]}
        if label == "task":
            waiting["task_id"] = detail
            note = "Waiting for the task"
        elif label == "survey":
            until_text, waiting["send_id"] = detail.split("|", 1)
            waiting["until"] = datetime.fromisoformat(until_text)
            note = f"Waiting for a survey response until {until_text[:16].replace('T', ' ')} UTC"
        else:
            waiting["until"] = datetime.fromisoformat(detail)
            note = f"Waiting until {detail[:16].replace('T', ' ')} UTC"
        res = db.playbook_executions.update_one({**guard, "waiting": None}, {
            "$set": {"waiting": waiting, "updated_at": now}, "$push": {"step_log": _log(node, "waiting", note, now)}})
        if label in ("delay", "survey"):  # the timer is the queued item itself: it survives restarts
            fresh = get(db, ex["_id"]) or ex
            until = as_utc((fresh.get("waiting") or {}).get("until")) or waiting["until"]
            if res.matched_count or (fresh.get("waiting") or {}).get("node_id") == node["id"]:
                _enqueue(db, fresh, node["id"], run_after=until, suffix=":due", now=now)
        return
    if what == "end":
        res = db.playbook_executions.update_one(guard, {
            "$set": {"status": "completed", "outcome": label, "completed_at": now, "current": None, "waiting": None,
                     "updated_at": now},
            "$push": {"step_log": _log(node, "completed", label, now)}})
        if res.modified_count and ex.get("test"):
            audit(db, None, "playbook_test_completed", "playbook_execution", ex["_id"], detail={"outcome": label})
        elif res.modified_count:
            audit(db, None, "playbook_completed", "playbook_execution", ex["_id"], detail={"outcome": label})
            events.emit(db, "playbook.completed", ex["account_id"],
                        {"template_id": ex["template_id"], "kind": label, "status": "completed"},
                        f"playbook.completed:{ex['_id']}", at=now)
            if ex.get("owner_id"):
                workflow.notify(db, [ex["owner_id"]], "playbook", f"Playbook completed: {ex['template_name']}",
                                f"{workflow.account_name(db, ex['account_id'])}: {label}",
                                f"/playbooks/executions/{ex['_id']}", ex["account_id"], f"pbx_done:{ex['_id']}", now)
        return
    nxt = _next(graph, node["id"], label)
    if nxt is None:
        raise workqueue.Permanent("bad_version", f"No way out of “{node['label']}” for “{label or 'next'}”.")
    update: dict = {"$set": {"current": nxt, "waiting": None, "updated_at": now}}
    if node["type"] != "start":  # "Started" is already the first log line
        update["$push"] = {"step_log": _log(node, label or "done", detail, now)}
    res = db.playbook_executions.update_one(guard, update)
    if res.modified_count:
        _enqueue(db, {**ex, "current": nxt}, nxt, now=now)


def ensure_current(db: Database, ex: dict, now: datetime) -> bool:
    """Make sure the step an execution is on has queued work. Returns True when something was queued."""
    if ex["status"] != "running" or not ex.get("current"):
        return False
    w = ex.get("waiting") or {}
    if w.get("kind") == "task":
        task = tasks.get(db, w["task_id"])
        if task is None or task["status"] == "open":
            return False
        suffix = f":task:{w['task_id']}"
    elif w.get("kind") in ("delay", "survey"):
        suffix = ":due"
    else:
        suffix = ""
    key = f"pbx:{ex['_id']}:{ex['current']}:{ex['epoch']}{suffix}"
    if db.work_items.find_one({"dedupe_key": key, "status": {"$in": ["queued", "running"]}}, {"_id": 1}):
        return False
    done = db.work_items.find_one({"dedupe_key": key}, {"status": 1})
    if done is not None and done["status"] != "succeeded":
        return False  # dead or cancelled: shown as failed, retried by a person
    if done is not None:
        db.work_items.delete_one({"_id": done["_id"], "status": "succeeded"})  # ran, but the step did not move on
    _enqueue(db, ex, ex["current"], run_after=as_utc(w["until"]) if w.get("kind") in ("delay", "survey") else None,
             suffix=suffix, now=now)
    return True


def repair(db: Database, now: datetime | None = None, limit: int = 500) -> int:
    """Recovery sweep: queue the current step of any running execution that has none."""
    now = now or utcnow()
    n = 0
    for ex in db.playbook_executions.find({"status": "running"}).limit(limit):
        if ensure_current(db, ex, now):
            n += 1
    return n


def on_task_closed(db: Database, task: dict, now: datetime) -> None:
    ref = task.get("source_ref") or {}
    ex = get(db, ref["execution_id"]) if ref.get("execution_id") else None
    if not ex or ex["status"] != "running" or (ex.get("waiting") or {}).get("task_id") != task["_id"]:
        return
    _enqueue(db, ex, ex["current"], suffix=f":task:{task['_id']}", now=now)
    drain(db, ex["_id"])


def _on_dead(db: Database, item: dict, error: str, now: datetime) -> None:
    if item["kind"] != "playbook.step":
        return
    ex_id = item["args"]["execution_id"]
    res = db.playbook_executions.update_one(
        {"_id": ex_id, "status": "running", "epoch": item["args"]["epoch"]},
        {"$set": {"status": "failed", "error": error, "updated_at": now},
         "$push": {"step_log": {"at": now, "node_id": item["args"]["node_id"], "type": "error", "label": "Step failed",
                                "outcome": "failed", "detail": error[:300], "by": None}}})
    if res.modified_count:
        ex = get(db, ex_id)
        to = [u for u in [ex.get("owner_id")] if u] + workflow.resolve_recipients(db, ["cs_ops"], ex["account_id"])
        workflow.notify(db, list(dict.fromkeys(to)), "playbook", f"Playbook step failed: {ex['template_name']}", error,
                        f"/playbooks/executions/{ex_id}", ex["account_id"], f"pbx_failed:{ex_id}:{item['_id']}", now)


workqueue.DEAD_HOOKS.append(_on_dead)


def _on_retry(db: Database, item: dict, user: CurrentUser) -> None:
    if item["kind"] == "playbook.step":
        db.playbook_executions.update_one({"_id": item["args"]["execution_id"], "status": "failed",
                                           "epoch": item["args"]["epoch"]},
                                          {"$set": {"status": "running", "error": None}})


workqueue.RETRY_HOOKS.append(_on_retry)


# ---- people's controls ----------------------------------------------------------------------------

def _controlled(db: Database, user: CurrentUser, grant: Grant, execution_id: str, action: str) -> dict:
    ex = get(db, execution_id)
    if ex is None:
        raise LookupError(execution_id)
    _check(db, user, grant, _account(db, ex["account_id"]), action, execution_id)
    if ex.get("source") == "migration" and not _owns(db, "risk_plays"):
        raise Invalid("The CRM still owns risk plays. This imported play is read-only until the risk play cutover.")
    return ex


def _set(db: Database, ex: dict, user: CurrentUser, update: dict, label: str, detail: str, statuses: tuple) -> dict:
    now = utcnow()
    res = db.playbook_executions.update_one(
        {"_id": ex["_id"], "status": {"$in": list(statuses)}, "epoch": ex["epoch"]},
        {"$set": {**update, "updated_at": now}, "$inc": {"epoch": 1},
         "$push": {"step_log": {"at": now, "node_id": ex.get("current"), "type": "control", "label": label,
                                "outcome": label.lower(), "detail": detail[:300], "by": user.id}}})
    if not res.modified_count:
        raise Invalid("This playbook changed while you were looking at it. Reload and try again.")
    db.work_items.update_many({"ref.execution_id": ex["_id"], "status": "queued"},
                              {"$set": {"status": "cancelled", "finished_at": now, "cancelled_by": user.id}})
    audit(db, user, f"playbook_{label.lower()}", "playbook_execution", ex["_id"], detail={"reason": detail[:120]})
    return get(db, ex["_id"])


def pause(db: Database, user: CurrentUser, grant: Grant, execution_id: str, reason: str = "") -> None:
    ex = _controlled(db, user, grant, execution_id, "pause")
    _set(db, ex, user, {"status": "paused"}, "Paused", workflow.clean_text(reason, "reason", 300) or "", ("running",))


def resume(db: Database, user: CurrentUser, grant: Grant, execution_id: str) -> None:
    ex = _controlled(db, user, grant, execution_id, "resume")
    ex = _set(db, ex, user, {"status": "running"}, "Resumed", "", ("paused",))
    ensure_current(db, ex, utcnow()) or _enqueue(db, ex, ex["current"], now=utcnow())
    drain(db, execution_id)


def cancel(db: Database, user: CurrentUser, grant: Grant, execution_id: str, reason: str = "") -> None:
    ex = _controlled(db, user, grant, execution_id, "cancel")
    _set(db, ex, user, {"status": "cancelled", "completed_at": utcnow(), "waiting": None},
         "Cancelled", workflow.clean_text(reason, "reason", 300) or "", ACTIVE)
    tasks.cancel_for_execution(db, execution_id, utcnow())


def retry(db: Database, user: CurrentUser, grant: Grant, execution_id: str) -> None:
    """Run a failed execution's current step again. Steps that already took effect are not repeated."""
    ex = _controlled(db, user, grant, execution_id, "retry")
    ex = _set(db, ex, user, {"status": "running", "error": None}, "Retried", "", ("failed",))
    _enqueue(db, ex, ex["current"], now=utcnow())
    drain(db, execution_id)


def reassign(db: Database, user: CurrentUser, grant: Grant, execution_id: str, owner_id: str,
             with_tasks: bool = True) -> None:
    ex = _controlled(db, user, grant, execution_id, "reassign")
    if ex["status"] not in ACTIVE:
        raise Invalid("Only running or paused playbooks can be reassigned.")
    if owner_id not in {p["_id"] for p in workflow.people(db)}:
        raise Invalid("Choose who owns the playbook.")
    now = utcnow()
    db.playbook_executions.update_one({"_id": execution_id}, {"$set": {"owner_id": owner_id, "updated_at": now},
                                                              "$push": {"step_log": {
                                                                  "at": now, "node_id": ex.get("current"),
                                                                  "type": "control", "label": "Reassigned",
                                                                  "outcome": "reassigned", "detail": "", "by": user.id}}})
    if with_tasks:
        db.tasks.update_many({"source_ref.execution_id": execution_id, "status": "open"},
                             {"$set": {"owner_id": owner_id}, "$inc": {"version": 1}})
    audit(db, user, "playbook_reassigned", "playbook_execution", execution_id,
          changes={"owner_id": {"from": ex.get("owner_id"), "to": owner_id}})
    workflow.notify(db, [owner_id], "playbook", f"Playbook assigned to you: {ex['template_name']}",
                    workflow.account_name(db, ex["account_id"]), f"/playbooks/executions/{execution_id}",
                    ex["account_id"], f"pbx_owner:{execution_id}:{now.timestamp()}", now)


def add_note(db: Database, user: CurrentUser, grant: Grant, execution_id: str, text: str) -> None:
    ex = get(db, execution_id)
    if ex is None:
        raise LookupError(execution_id)
    _check(db, user, grant, _account(db, ex["account_id"]), "note", execution_id)
    text = workflow.clean_text(text, "note", 2000, required=True)
    db.playbook_executions.update_one({"_id": execution_id}, {"$push": {"notes": {"at": utcnow(), "by": user.id,
                                                                                 "text": text}}})
    audit(db, user, "playbook_note_added", "playbook_execution", execution_id)


# ---- reading --------------------------------------------------------------------------------------

def visible(db: Database, grant: Grant, user: CurrentUser, status: str = "", template_id: str = "",
            mine: bool = False, account_id: str = "", limit: int = 300) -> list[dict]:
    flt = grant.account_filter()
    if flt is None or not can(user, "playbook_execution"):
        return []
    q: dict = dict(flt)
    if status in STATUSES:
        q["status"] = status
    elif status == "active":
        q["status"] = {"$in": list(ACTIVE) + ["failed"]}
    if template_id:
        q["template_id"] = template_id
    if mine:
        q["owner_id"] = user.id
    if account_id:
        if not grant.sees(account_id):
            return []
        q["account_id"] = account_id
    return list(db.playbook_executions.find(q, {"step_log": 0}).sort("started_at", -1).limit(limit))


def progress(db: Database, ex: dict, graph: dict | None = None) -> dict:
    """Steps done, and the fewest steps left to a completion from where it is now."""
    graph = graph or graph_of(db, ex)
    done = len({e["node_id"] for e in ex.get("step_log") or [] if e.get("type") not in ("control", "error")
                and e.get("outcome") not in ("waiting", "started")} | ({"start"} if ex.get("current") != "start" else set()))
    if ex["status"] == "completed":
        return {"done": done, "left": 0, "pct": 100}
    left = 0
    if ex.get("current"):
        outs: dict[str, list[str]] = {}
        for e in graph["edges"]:
            outs.setdefault(e["from"], []).append(e["to"])
        kinds = {n["id"]: n["type"] for n in graph["nodes"]}
        seen, q = {ex["current"]: 0}, deque([ex["current"]])
        while q:
            nid = q.popleft()
            if kinds.get(nid) == "completion":
                left = seen[nid]
                break
            for nxt in outs.get(nid, []):
                if nxt not in seen:
                    seen[nxt] = seen[nid] + 1
                    q.append(nxt)
    total = done + left
    return {"done": done, "left": left, "pct": round(100 * done / total) if total else 0}


def blockers(db: Database, ex: dict) -> list[str]:
    """What is holding this execution up, for the people tracking it (addendum §4 item 9)."""
    out: list[str] = []
    if ex["status"] == "failed":
        out.append(f"Stopped on an error: {ex.get('error') or 'unknown'}. Retry the failed step once the cause is fixed.")
    if ex["status"] == "paused":
        last = next((e for e in reversed(ex.get("step_log") or []) if e.get("type") == "control"), None)
        out.append("Paused" + (f": {last['detail']}" if last and last.get("detail") else "."))
    w = ex.get("waiting") or {}
    if w.get("kind") == "task" and w.get("task_id"):
        t = db.tasks.find_one({"_id": w["task_id"]})
        if t and t.get("status") == "open":
            if tasks.overdue(t):
                out.append(f"Waiting on the task “{t['title']}”, overdue since {t.get('due_date')}.")
            if not t.get("owner_id"):
                out.append(f"Waiting on the task “{t['title']}”, which has no owner.")
    if ex["status"] in ACTIVE and ex.get("owner_id"):
        u = db.users.find_one({"_id": ex["owner_id"]}, {"active": 1})
        if not u or not u.get("active"):
            out.append("The owner is no longer an active user. Reassign the playbook.")
    return out


def current_label(db: Database, ex: dict, graph: dict | None = None) -> str:
    if not ex.get("current"):
        return ex.get("outcome") or "—"
    graph = graph or graph_of(db, ex)
    node = _node(graph, ex["current"])
    return (node or {}).get("label") or ex["current"]


def due_date(value) -> str | None:
    if isinstance(value, date):
        return value.isoformat()
    return value
