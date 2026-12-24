"""Playbook templates, their workflow graphs and published versions (PRD 10.1 to 10.3, guide Phase 8).

A template has an editable **draft** graph and zero or more **published versions**. Publishing validates
the draft and copies it into `playbook_versions`; a version is never updated afterwards (there is no code
path that writes one), so an execution always runs exactly the steps it started with. Editing a published
template changes only the draft until it is published again as the next version.

A graph is ``{"nodes": [{"id", "type", "label", "config"}], "edges": [{"from", "to", "label"}]}``. Workflows
are sequential and conditional: every step has one way out except Condition (``yes`` / ``no``) and Branch
(one edge per option plus ``default``). Parallel paths are not supported in this release, because the
engine cannot yet guarantee their recovery (PRD 10.2 allows adding them later). Graphs must be acyclic, so
every execution ends.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..audit import audit, diff
from ..db import new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, conditions, events, workflow

CATEGORIES = ("Onboarding", "Adoption", "Risk", "Escalation", "Engagement", "Renewal", "Expansion", "Feedback",
              "Offboarding", "Other")
STATUSES = ("draft", "published", "archived")
PRIORITIES = ("low", "normal", "high")
SEGMENT_FIELDS = {"employee_band": "Company size", "region": "Region", "industry": "Industry",
                  "lifecycle_stage": "Lifecycle stage"}
MAX_NODES = 60
MAX_WAIT_DAYS = 365

# type: (label, short help)
NODE_TYPES: dict[str, tuple[str, str]] = {
    "start": ("Start", "Where every execution begins."),
    "trigger": ("Trigger", "Launch this playbook automatically when an event happens and its conditions hold."),
    "condition": ("Condition", "Check the account and go one way if the conditions hold (yes), another if not (no)."),
    "branch": ("Branch", "Go down the first option whose conditions hold, or the default path."),
    "task": ("Task", "Create a task for someone, with a due date; optionally wait until it is done."),
    "wait": ("Wait", "Pause for a number of days or hours. Survives restarts."),
    "notification": ("Notification", "Send an in-app notification."),
    "email": ("Email", "Email CSP users (internal only in this release)."),
    "assignment": ("Assignment", "Change who owns the playbook and, optionally, its open tasks."),
    "survey": ("Survey", "Email a published survey to the account's contacts; optionally wait for a response."),
    "milestone": ("Success plan milestone", "Add a milestone to the account's success plan."),
    "escalation": ("Escalation", "Escalate the account to the CS team manager or CS leaders."),
    "completion": ("Completion", "End the playbook with an outcome."),
}
ADDABLE = tuple(t for t in NODE_TYPES if t != "start")
BRANCHING = ("condition", "branch")


# ---- reading --------------------------------------------------------------------------------------

def get(db: Database, template_id: str) -> dict | None:
    return db.playbook_templates.find_one({"_id": template_id})


def version(db: Database, template_id: str, number: int) -> dict | None:
    return db.playbook_versions.find_one({"template_id": template_id, "version": int(number)})


def versions(db: Database, template_id: str) -> list[dict]:
    return list(db.playbook_versions.find({"template_id": template_id}, {"graph": 0}).sort("version", -1))


def library(db: Database, status: str = "", category: str = "") -> list[dict]:
    q: dict = {"hidden": {"$ne": True}}
    if status in STATUSES:
        q["status"] = status
    else:
        q["status"] = {"$ne": "archived"}
    if category in CATEGORIES:
        q["category"] = category
    rows = list(db.playbook_templates.find(q, {"draft.graph": 0}).sort([("category", 1), ("name", 1)]))
    running = {r["_id"]: r["n"] for r in db.playbook_executions.aggregate([
        {"$match": {"status": {"$in": ["running", "paused"]}, "test": {"$ne": True}}}, {"$group": {"_id": "$template_id", "n": {"$sum": 1}}}])}
    for r in rows:
        r["running"] = running.get(r["_id"], 0)
    return rows


def launchable(db: Database) -> list[dict]:
    return list(db.playbook_templates.find({"status": "published", "current_version": {"$ne": None},
                                            "hidden": {"$ne": True}}, {"name": 1, "category": 1})
                .sort("name", 1))


# ---- writing --------------------------------------------------------------------------------------

def _require(db: Database, user: CurrentUser, action: str, record_id: str | None = None) -> None:
    if not can(user, "playbook_template", "write"):
        audit(db, user, "permission_denied", "playbook_template", record_id, detail={"action": action})
        raise Forbidden("Only CS leaders, CS managers and CS Ops can change playbook templates.")


def blank_graph() -> dict:
    return {"nodes": [{"id": "start", "type": "start", "label": "Start", "config": {}},
                      {"id": "done", "type": "completion", "label": "Complete", "config": {"outcome": "Completed"}}],
            "edges": [{"from": "start", "to": "done", "label": ""}]}


def _fields(db: Database, form: dict, template_id: str | None) -> dict:
    name = workflow.clean_text(form.get("name"), "name", 120, required=True)
    q = {"name": name} if template_id is None else {"name": name, "_id": {"$ne": template_id}}
    if db.playbook_templates.find_one(q, {"_id": 1}):
        raise Invalid("Another playbook template already has this name.")
    if form.get("category") not in CATEGORIES:
        raise Invalid("Choose a category.")
    seg = None
    if form.get("segment_field"):
        if form["segment_field"] not in SEGMENT_FIELDS:
            raise Invalid("Choose what the target segment is based on.")
        values = [v.strip() for v in str(form.get("segment_values") or "").split(",") if v.strip()]
        if not values:
            raise Invalid("Give at least one value for the target segment, separated by commas.")
        seg = {"field": form["segment_field"], "values": values[:20]}
    return {"name": name, "category": form["category"],
            "description": workflow.clean_text(form.get("description"), "description", 1000),
            "target_segment": seg}


def create(db: Database, user: CurrentUser, form: dict, graph: dict | None = None, library_key: str | None = None) -> str:
    _require(db, user, "create")
    fields = _fields(db, form, None)
    now = utcnow()
    doc = {"_id": new_id("pbt"), **fields, "status": "draft",
           "draft": {"graph": copy.deepcopy(graph) if graph else blank_graph(), "updated_at": now, "updated_by": user.id},
           "draft_changed": True, "current_version": None, "version": 1, "library_key": library_key,
           "created_at": now, "created_by": user.id, "updated_at": now, "updated_by": user.id}
    try:
        db.playbook_templates.insert_one(doc)
    except DuplicateKeyError:
        raise Invalid("Another playbook template already has this name.") from None
    audit(db, user, "playbook_template_created", "playbook_template", doc["_id"], detail={"name": doc["name"]})
    return doc["_id"]


def _locked(db: Database, template_id: str, expected: int | None) -> dict:
    t = get(db, template_id)
    if t is None:
        raise LookupError(template_id)
    if expected is not None and int(expected) != t["version"]:
        raise Invalid("Someone else changed this template while you were editing. Reload and try again.")
    return t


def update_details(db: Database, user: CurrentUser, template_id: str, form: dict) -> None:
    _require(db, user, "update", template_id)
    t = _locked(db, template_id, form.get("version"))
    if t["status"] == "archived":
        raise Invalid("Restore the template before editing it.")
    fields = _fields(db, form, template_id)
    changes = diff({k: t.get(k) for k in fields}, fields)
    db.playbook_templates.update_one({"_id": template_id, "version": t["version"]}, {
        "$set": {**fields, "draft_changed": True, "updated_at": utcnow(), "updated_by": user.id},
        "$inc": {"version": 1}})
    audit(db, user, "playbook_template_updated", "playbook_template", template_id, changes=changes)


def save_graph(db: Database, user: CurrentUser, template_id: str, graph: dict, expected: int | None = None,
               note: str = "graph") -> None:
    """Replace the draft graph. Drafts may be incomplete; `problems` lists what blocks publishing."""
    _require(db, user, "edit_graph", template_id)
    t = _locked(db, template_id, expected)
    if t["status"] == "archived":
        raise Invalid("Restore the template before editing it.")
    graph = normalise(graph)
    res = db.playbook_templates.update_one({"_id": template_id, "version": t["version"]}, {
        "$set": {"draft": {"graph": graph, "updated_at": utcnow(), "updated_by": user.id}, "draft_changed": True,
                 "updated_at": utcnow(), "updated_by": user.id}, "$inc": {"version": 1}})
    if not res.modified_count:
        raise Invalid("Someone else changed this template while you were editing. Reload and try again.")
    audit(db, user, "playbook_draft_saved", "playbook_template", template_id, detail={"change": note})


def normalise(graph: dict) -> dict:
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("edges"), list):
        raise Invalid("A workflow needs a list of steps and a list of connections.")
    if len(graph["nodes"]) > MAX_NODES:
        raise Invalid(f"Use at most {MAX_NODES} steps in one playbook.")
    nodes, seen = [], set()
    for n in graph["nodes"]:
        nid = str(n.get("id") or "")
        if not re.fullmatch(r"[a-z0-9_]{1,32}", nid) or nid in seen:
            raise Invalid("Every step needs a unique id of lowercase letters, digits and underscores.")
        if n.get("type") not in NODE_TYPES:
            raise Invalid(f"Unknown step type “{n.get('type')}”.")
        seen.add(nid)
        nodes.append({"id": nid, "type": n["type"],
                      "label": workflow.clean_text(n.get("label") or NODE_TYPES[n["type"]][0], "step name", 80),
                      "config": dict(n.get("config") or {})})
    edges = []
    for e in graph["edges"]:
        if e.get("from") not in seen or e.get("to") not in seen:
            raise Invalid("A connection points at a step that does not exist.")
        edges.append({"from": e["from"], "to": e["to"], "label": str(e.get("label") or "")[:32]})
    return {"nodes": nodes, "edges": edges}


# ---- graph editing (the builder's forms) ----------------------------------------------------------

def _node_id(graph: dict, kind: str) -> str:
    used = {n["id"] for n in graph["nodes"]}
    i = 1
    while f"{kind}_{i}" in used:
        i += 1
    return f"{kind}_{i}"


def out_labels(node: dict) -> list[str]:
    """The ways out of a node: '' for ordinary steps, yes/no for conditions, option keys for branches."""
    if node["type"] == "completion":
        return []
    if node["type"] == "condition":
        return ["yes", "no"]
    if node["type"] == "branch":
        return [o["key"] for o in node["config"].get("options") or []] + ["default"]
    return [""]


def add_node(graph: dict, kind: str, after: str, label: str = "") -> tuple[dict, str]:
    """Insert a new step on the way out of `after` (labelled `label`): after → new → whatever followed."""
    if kind not in ADDABLE:
        raise Invalid("Choose a type of step to add.")
    g = copy.deepcopy(graph)
    src = next((n for n in g["nodes"] if n["id"] == after), None)
    if src is None or src["type"] == "completion":
        raise Invalid("Choose a step to add after (a completion step has no way out).")
    if label not in out_labels(src):
        raise Invalid("Choose which way out of that step the new one goes.")
    nid = _node_id(g, kind)
    g["nodes"].append({"id": nid, "type": kind, "label": NODE_TYPES[kind][0], "config": default_config(kind)})
    existing = next((e for e in g["edges"] if e["from"] == after and e["label"] == label), None)
    if existing:
        nxt = existing["to"]
        existing["to"] = nid
    else:
        nxt = None
        g["edges"].append({"from": after, "to": nid, "label": label})
    if nxt and kind != "completion":
        first = out_labels({"type": kind, "config": default_config(kind)})
        if first:
            g["edges"].append({"from": nid, "to": nxt, "label": first[-1] if kind in BRANCHING else first[0]})
    return g, nid


def remove_node(graph: dict, node_id: str) -> dict:
    g = copy.deepcopy(graph)
    node = next((n for n in g["nodes"] if n["id"] == node_id), None)
    if node is None:
        raise Invalid("That step no longer exists.")
    if node["type"] == "start":
        raise Invalid("The start step cannot be removed.")
    ins = [e for e in g["edges"] if e["to"] == node_id]
    outs = [e for e in g["edges"] if e["from"] == node_id]
    g["edges"] = [e for e in g["edges"] if node_id not in (e["from"], e["to"])]
    if len(outs) == 1:  # reconnect the path through the removed step
        for e in ins:
            g["edges"].append({"from": e["from"], "to": outs[0]["to"], "label": e["label"]})
    g["nodes"] = [n for n in g["nodes"] if n["id"] != node_id]
    return g


def connect(graph: dict, src: str, label: str, dst: str) -> dict:
    g = copy.deepcopy(graph)
    node = next((n for n in g["nodes"] if n["id"] == src), None)
    if node is None or not any(n["id"] == dst for n in g["nodes"]):
        raise Invalid("Choose two steps to connect.")
    if label not in out_labels(node):
        raise Invalid("Choose which way out of the step to connect.")
    if dst == "start" or dst == src:
        raise Invalid("A step cannot lead back to the start or to itself.")
    g["edges"] = [e for e in g["edges"] if not (e["from"] == src and e["label"] == label)]
    g["edges"].append({"from": src, "to": dst, "label": label})
    return g


def default_config(kind: str) -> dict:
    return {
        "trigger": {"event": "health.status_changed", "conditions": conditions.empty()},
        "condition": {"conditions": conditions.empty()},
        "branch": {"options": [{"key": "option_1", "label": "Option 1", "conditions": conditions.empty()}]},
        "task": {"title": "New task", "description": "", "owner": "execution_owner", "due_in_days": 7,
                 "priority": "normal", "wait": True, "escalate_after_days": None},
        "wait": {"days": 1, "hours": 0},
        "notification": {"recipients": ["execution_owner"], "message": "Playbook update"},
        "email": {"recipients": ["execution_owner"], "subject": "Playbook update", "body": ""},
        "assignment": {"owner": "account_csm", "reassign_open_tasks": True},
        "survey": {"survey_id": None, "audience": "primary", "wait_days": 0, "note": ""},
        "milestone": {"title": "New milestone", "due_in_days": 30},
        "escalation": {"to": ["team_manager"], "reason": "Needs management attention"},
        "completion": {"outcome": "Completed"},
    }.get(kind, {})


def config_from_form(db: Database, node: dict, form: dict) -> dict:
    """Validate the builder's form for one step and return its config."""
    t = node["type"]

    def num(key, lo, hi, label, allow_none=False):
        raw = str(form.get(key) or "").strip()
        if not raw and allow_none:
            return None
        try:
            v = int(raw)
        except ValueError:
            raise Invalid(f"{label} must be a whole number.") from None
        if not lo <= v <= hi:
            raise Invalid(f"{label} must be from {lo} to {hi}.")
        return v

    def recipients():
        sels = form.get("recipients") or []
        sels = [sels] if isinstance(sels, str) else sels
        out = [workflow.check_selector(db, s) for s in sels if s]
        if not out:
            raise Invalid("Choose at least one recipient.")
        return out

    if t == "trigger":
        if form.get("event") not in events.TRIGGERS or not events.TRIGGERS[form["event"]][2]:
            raise Invalid("Choose an event that is available in this release.")
        return {"event": form["event"], "conditions": conditions.from_form(form)}
    if t == "condition":
        return {"conditions": conditions.from_form(form)}
    if t == "branch":
        options = []
        for i in range(1, 6):
            label = (form.get(f"opt_label_{i}") or "").strip()
            if not label:
                continue
            options.append({"key": f"option_{i}", "label": workflow.clean_text(label, "option name", 40),
                            "conditions": conditions.from_form(form, prefix=f"o{i}")})
        if not options:
            raise Invalid("A branch needs at least one option besides the default.")
        return {"options": options}
    if t == "task":
        if form.get("priority") not in PRIORITIES:
            raise Invalid("Choose a priority.")
        return {"title": workflow.clean_text(form.get("title"), "task title", 120, required=True),
                "description": workflow.clean_text(form.get("description"), "task description", 1000) or "",
                "owner": workflow.check_selector(db, form.get("owner"), owner_only=not str(form.get("owner", "")).startswith("user:")),
                "due_in_days": num("due_in_days", 0, 365, "Due in (days)"), "priority": form["priority"],
                "wait": form.get("wait") in ("1", "on", "true", True),
                "escalate_after_days": num("escalate_after_days", 1, 90, "Escalate after (days overdue)", True)}
    if t == "wait":
        days, hours = num("days", 0, MAX_WAIT_DAYS, "Days"), num("hours", 0, 23, "Hours")
        if days == 0 and hours == 0:
            raise Invalid("A wait must be at least one hour.")
        return {"days": days, "hours": hours}
    if t == "notification":
        return {"recipients": recipients(),
                "message": workflow.clean_text(form.get("message"), "message", 300, required=True)}
    if t == "email":
        return {"recipients": recipients(),
                "subject": workflow.clean_text(form.get("subject"), "subject", 150, required=True),
                "body": workflow.clean_text(form.get("body"), "email text", 3000) or ""}
    if t == "assignment":
        return {"owner": workflow.check_selector(db, form.get("owner"), owner_only=not str(form.get("owner", "")).startswith("user:")),
                "reassign_open_tasks": form.get("reassign_open_tasks") in ("1", "on", "true", True)}
    if t == "survey":
        from . import survey_sends, surveys
        s = surveys.current(db, form.get("survey_id") or "")
        if s is None:
            raise Invalid("Choose a published survey.")
        return {"survey_id": s["survey_id"], "survey": s["name"], "audience": survey_sends.check_rule(db, form.get("audience")),
                "wait_days": num("wait_days", 0, 60, "Wait for a response (days)"),
                "note": workflow.clean_text(form.get("note"), "note", 300) or ""}
    if t == "milestone":
        return {"title": workflow.clean_text(form.get("title"), "milestone", 120, required=True),
                "due_in_days": num("due_in_days", 0, 730, "Due in (days)")}
    if t == "escalation":
        return {"to": recipients(), "reason": workflow.clean_text(form.get("reason"), "reason", 300, required=True)}
    if t == "completion":
        return {"outcome": workflow.clean_text(form.get("outcome"), "outcome", 60, required=True)}
    return {}


# ---- validation and publishing --------------------------------------------------------------------

def problems(graph: dict) -> list[str]:
    """Everything that stops this graph from being published. Empty when it can be."""
    out: list[str] = []
    nodes = {n["id"]: n for n in graph.get("nodes") or []}
    starts = [n for n in nodes.values() if n["type"] == "start"]
    if len(starts) != 1:
        return ["A playbook needs exactly one start step."]
    if not any(n["type"] == "completion" for n in nodes.values()):
        out.append("Add a completion step.")
    outs: dict[str, list[dict]] = {nid: [] for nid in nodes}
    for e in graph.get("edges") or []:
        if e["from"] in outs:
            outs[e["from"]].append(e)
        if e["to"] == "start":
            out.append("Nothing may lead back to the start.")
    triggers = [n for n in nodes.values() if n["type"] == "trigger"]
    if len(triggers) > 1:
        out.append("Use at most one trigger step.")
    for n in nodes.values():
        need = out_labels(n)
        have = [e["label"] for e in outs[n["id"]]]
        name = f"“{n['label']}”"
        if n["type"] == "completion":
            if have:
                out.append(f"{name} ends the playbook, so nothing can follow it.")
            continue
        if sorted(have) != sorted(need):
            missing = [x or "next step" for x in need if x not in have]
            extra = [x or "next step" for x in have if x not in need or have.count(x) > 1]
            if missing:
                out.append(f"{name} needs a connection for: {', '.join(missing)}.")
            if extra:
                out.append(f"{name} has more than one way out for: {', '.join(sorted(set(extra)))}. "
                           "Parallel paths are not supported.")
        if n["type"] == "trigger" and not any(e["from"] == "start" and e["to"] == n["id"] for e in graph["edges"]):
            out.append(f"{name} must come straight after the start.")
        cfg = n.get("config") or {}
        if n["type"] == "task" and not cfg.get("title"):
            out.append(f"{name} needs a task title.")
        if n["type"] == "survey" and not (cfg.get("survey_id") or cfg.get("survey")):
            out.append(f"{name} needs a survey.")
        if n["type"] == "wait" and not (cfg.get("days") or cfg.get("hours")):
            out.append(f"{name} needs a duration.")
        if n["type"] in ("notification", "email", "escalation") and not (cfg.get("recipients") or cfg.get("to")):
            out.append(f"{name} needs at least one recipient.")
    # reachability and cycles
    start = starts[0]["id"]
    seen, order, state = set(), [], {}

    def visit(nid: str) -> bool:
        state[nid] = 1
        for e in outs.get(nid, []):
            if state.get(e["to"]) == 1:
                return False
            if e["to"] not in state and not visit(e["to"]):
                return False
        state[nid] = 2
        seen.add(nid)
        order.append(nid)
        return True

    if not visit(start):
        out.append("The workflow loops back on itself. Playbooks must always move forward.")
    unreachable = [nodes[n]["label"] for n in nodes if n not in seen and n not in state]
    if unreachable:
        out.append(f"Not connected to the start: {', '.join(sorted(unreachable))}.")
    return list(dict.fromkeys(out))


def _checksum(graph: dict) -> str:
    return hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest()[:16]


def trigger_of(graph: dict) -> dict | None:
    n = next((n for n in graph.get("nodes") or [] if n["type"] == "trigger"), None)
    return copy.deepcopy(n["config"]) if n else None


def publish(db: Database, user: CurrentUser | None, template_id: str, expected: int | None = None,
            now: datetime | None = None) -> int:
    """Validate the draft and store it as the next immutable version. Returns the version number."""
    if user is not None:
        _require(db, user, "publish", template_id)
    t = _locked(db, template_id, expected)
    if t["status"] == "archived":
        raise Invalid("Restore the template before publishing it.")
    graph = t["draft"]["graph"]
    issues = problems(graph)
    if issues:
        raise Invalid("Fix these before publishing: " + " ".join(issues))
    now = now or utcnow()
    last = db.playbook_versions.find_one({"template_id": template_id}, sort=[("version", -1)])
    if last and last["checksum"] == _checksum(graph) and not t.get("draft_changed"):
        raise Invalid("Nothing has changed since the last published version.")
    number = (last or {}).get("version", 0) + 1
    vdoc = {"_id": new_id("pbv"), "template_id": template_id, "version": number, "name": t["name"],
            "category": t["category"], "description": t.get("description"), "target_segment": t.get("target_segment"),
            "graph": copy.deepcopy(graph), "trigger": trigger_of(graph), "checksum": _checksum(graph),
            "published_at": now, "published_by": getattr(user, "id", None)}
    try:
        db.playbook_versions.insert_one(vdoc)
    except DuplicateKeyError:
        raise Invalid("Someone else published this template at the same time. Reload and try again.") from None
    db.playbook_templates.update_one({"_id": template_id}, {
        "$set": {"status": "published", "current_version": number, "current_version_id": vdoc["_id"],
                 "trigger": vdoc["trigger"], "draft_changed": False, "published_at": now, "unpublished_at": None,
                 "published_by": getattr(user, "id", None), "updated_at": now}, "$inc": {"version": 1}})
    audit(db, user, "playbook_published", "playbook_template", template_id, detail={"version": number})
    return number


def duplicate(db: Database, user: CurrentUser, template_id: str) -> str:
    _require(db, user, "duplicate", template_id)
    t = get(db, template_id)
    if t is None:
        raise LookupError(template_id)
    name, i = f"Copy of {t['name']}", 2
    while db.playbook_templates.find_one({"name": name}, {"_id": 1}):
        name, i = f"Copy of {t['name']} ({i})", i + 1
    form = {"name": name[:120], "category": t["category"], "description": t.get("description") or "",
            "segment_field": (t.get("target_segment") or {}).get("field") or "",
            "segment_values": ", ".join((t.get("target_segment") or {}).get("values") or [])}
    new = create(db, user, form, graph=t["draft"]["graph"])
    audit(db, user, "playbook_template_duplicated", "playbook_template", new, detail={"from": template_id})
    return new


def unpublish(db: Database, user: CurrentUser, template_id: str) -> None:
    """Retire the published version from use (addendum §4 item 2): the template can no longer be launched by hand,
    by its trigger or by an automation, and goes back to draft. Its versions are kept, and executions already
    running carry on with the version they started with. Publishing again makes it launchable."""
    _require(db, user, "unpublish", template_id)
    t = get(db, template_id)
    if t is None:
        raise LookupError(template_id)
    if t["status"] != "published":
        raise Invalid("Only a published template can be unpublished.")
    now = utcnow()
    db.playbook_templates.update_one({"_id": template_id, "status": "published"}, {
        "$set": {"status": "draft", "unpublished_at": now, "unpublished_by": user.id, "draft_changed": True,
                 "updated_at": now, "updated_by": user.id}, "$inc": {"version": 1}})
    audit(db, user, "playbook_unpublished", "playbook_template", template_id,
          detail={"version": t.get("current_version")})


def set_archived(db: Database, user: CurrentUser, template_id: str, archived: bool) -> None:
    """Archived templates cannot be launched or edited; running executions carry on unchanged."""
    _require(db, user, "archive" if archived else "restore", template_id)
    t = get(db, template_id)
    if t is None:
        raise LookupError(template_id)
    if archived and t["status"] == "archived":
        raise Invalid("This template is already archived.")
    if not archived and t["status"] != "archived":
        raise Invalid("Only an archived template can be restored.")
    live = t.get("current_version") and not t.get("unpublished_at")
    status = "archived" if archived else ("published" if live else "draft")
    db.playbook_templates.update_one({"_id": template_id}, {"$set": {"status": status, "updated_at": utcnow(),
                                                                     "updated_by": user.id}, "$inc": {"version": 1}})
    audit(db, user, "playbook_archived" if archived else "playbook_restored", "playbook_template", template_id)


def in_segment(db: Database, segment: dict | None, account_id: str) -> bool:
    if not segment:
        return True
    rec = (db.crm_accounts.find_one({"_id": account_id}) or {}).get("record") or {}
    value = str(rec.get(segment["field"]) or "").lower()
    return value in {v.lower() for v in segment.get("values") or []}


# ---- the diagram ----------------------------------------------------------------------------------

NODE_W, NODE_H, GAP_X, GAP_Y, PAD = 190, 58, 40, 46, 20


def layout(graph: dict) -> dict:
    """Positions for an SVG drawing: rows by longest path from the start, columns in branch order."""
    nodes = {n["id"]: n for n in graph.get("nodes") or []}
    outs: dict[str, list[dict]] = {nid: [] for nid in nodes}
    for e in graph.get("edges") or []:
        if e["from"] in outs and e["to"] in nodes:
            outs[e["from"]].append(e)
    order = {lbl: i for i, lbl in enumerate(["yes", "", "no", "default"])}
    for nid in outs:
        node = nodes[nid]
        keys = out_labels(node)
        outs[nid].sort(key=lambda e: keys.index(e["label"]) if e["label"] in keys else order.get(e["label"], 9))
    depth: dict[str, int] = {}
    start = next((n for n in nodes if nodes[n]["type"] == "start"), None)
    if start:
        frontier = [start]
        depth[start] = 0
        for _ in range(len(nodes) + 1):  # longest path, bounded so a cyclic draft still draws
            nxt = []
            for nid in frontier:
                for e in outs[nid]:
                    if depth.get(e["to"], -1) < depth[nid] + 1 and depth[nid] + 1 <= len(nodes):
                        depth[e["to"]] = depth[nid] + 1
                        nxt.append(e["to"])
            frontier = nxt
            if not frontier:
                break
    loose = max(depth.values(), default=0) + 1
    for nid in nodes:
        depth.setdefault(nid, loose)  # not connected: drawn on a row of their own
    rows: dict[int, list[str]] = {}
    seq: list[str] = []

    def walk(nid: str, seen: set):
        if nid in seen:
            return
        seen.add(nid)
        seq.append(nid)
        for e in outs[nid]:
            walk(e["to"], seen)

    if start:
        walk(start, set())
    seq += [n for n in nodes if n not in seq]
    for nid in seq:
        rows.setdefault(depth[nid], []).append(nid)
    width = max((len(r) for r in rows.values()), default=1)
    pos = {}
    for d, ids in rows.items():
        offset = (width - len(ids)) * (NODE_W + GAP_X) / 2
        for i, nid in enumerate(ids):
            pos[nid] = (PAD + offset + i * (NODE_W + GAP_X), PAD + d * (NODE_H + GAP_Y))
    drawn_nodes = [{**nodes[nid], "x": pos[nid][0], "y": pos[nid][1], "cx": pos[nid][0] + NODE_W / 2,
                    "kind": NODE_TYPES[nodes[nid]["type"]][0]} for nid in seq]
    drawn_edges, lanes = [], 0
    right = PAD + width * (NODE_W + GAP_X) - GAP_X  # the right edge of the widest row
    for nid in seq:
        for e in outs[nid]:
            x1, y1 = pos[nid][0] + NODE_W / 2, pos[nid][1] + NODE_H
            x2, y2 = pos[e["to"]][0] + NODE_W / 2, pos[e["to"]][1]
            back = y2 <= y1
            label = e["label"]
            if nodes[nid]["type"] == "branch" and label.startswith("option_"):
                opt = next((o for o in nodes[nid]["config"].get("options") or [] if o["key"] == label), None)
                label = (opt or {}).get("label") or label
            mid = (y1 + y2) / 2
            if not back and y2 - y1 > GAP_Y + 1:  # skips rows: go down a lane on the right, not through steps
                lane = right + 16 + 12 * lanes
                lanes += 1
                sy, ty = pos[nid][1] + NODE_H / 2, pos[e["to"]][1] + NODE_H / 2
                sx, tx = pos[nid][0] + NODE_W, pos[e["to"]][0] + NODE_W
                path = f"M{sx:.0f},{sy:.0f} L{lane:.0f},{sy:.0f} L{lane:.0f},{ty:.0f} L{tx + 2:.0f},{ty:.0f}"
                drawn_edges.append({"from": nid, "to": e["to"], "label": label, "path": path,
                                    "lx": sx + 4, "ly": sy - 4, "back": False})
                continue
            path = (f"M{x1:.0f},{y1:.0f} C{x1:.0f},{mid:.0f} {x2:.0f},{mid:.0f} {x2:.0f},{y2 - 2:.0f}" if not back
                    else f"M{x1:.0f},{y1:.0f} L{x2:.0f},{y2 - 2:.0f}")
            drawn_edges.append({"from": nid, "to": e["to"], "label": label, "path": path,
                                "lx": (x1 + x2) / 2 + 4, "ly": mid - 4, "back": back})
    height = PAD * 2 + (max(depth.values(), default=0) + 1) * (NODE_H + GAP_Y)
    return {"nodes": drawn_nodes, "edges": drawn_edges, "w": right + PAD + 16 + 12 * lanes, "h": height,
            "nw": NODE_W, "nh": NODE_H}


def describe(db: Database, node: dict) -> str:
    """One line saying what a step does, for the diagram and the version page."""
    c, t = node.get("config") or {}, node["type"]
    if t == "trigger":
        label = events.TRIGGERS.get(c.get("event"), (c.get("event"), "", True))[0]
        return f"When: {label}. If: {conditions.describe(c.get('conditions'))}"
    if t == "condition":
        return conditions.describe(c.get("conditions"))
    if t == "branch":
        return "; ".join(f"{o['label']}: {conditions.describe(o.get('conditions'))}" for o in c.get("options") or [])
    if t == "task":
        wait = ", wait until done" if c.get("wait") else ""
        return f"{c.get('title')} for {workflow.selector_label(db, c.get('owner'))}, due in {c.get('due_in_days')} days{wait}"
    if t == "wait":
        return f"{c.get('days', 0)} days {c.get('hours', 0)} hours"
    if t in ("notification", "email"):
        who = ", ".join(workflow.selector_label(db, s) for s in c.get("recipients") or [])
        return f"To {who}: {c.get('message') or c.get('subject')}"
    if t == "assignment":
        return f"Owner becomes {workflow.selector_label(db, c.get('owner'))}"
    if t == "survey":
        from .survey_sends import rule_label
        wait = f", wait up to {c['wait_days']} days for a response" if c.get("wait_days") else ""
        return f"Email “{c.get('survey') or 'no survey chosen'}” to {rule_label(c.get('audience') or 'primary').lower()}{wait}"
    if t == "milestone":
        return f"{c.get('title')}, due in {c.get('due_in_days')} days"
    if t == "escalation":
        who = ", ".join(workflow.selector_label(db, s) for s in c.get("to") or [])
        return f"To {who}: {c.get('reason')}"
    if t == "completion":
        return f"Outcome: {c.get('outcome')}"
    return ""
