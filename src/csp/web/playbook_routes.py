"""Playbooks, tasks and success plans (guide Phase 8). Permissions are enforced in the services; the routes
check the role-level permission first so a refusal is audited before any record is read."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from ..security import FULL_ACCESS_ROLES, can, require
from ..services import (
    Invalid,
    conditions,
    events,
    executions,
    playbook_library,
    playbooks,
    success_plans,
    tasks,
    workflow,
)
from ..services.assignments import may_write, names, team_member_ids
from .customer_routes import _account_for_write, _grant, load_account
from .deps import current_user, flash, form_data, render, tcrm, tdb

router = APIRouter()
VIEWS = ("work", "running", "library", "plans")


def _people(db) -> list[dict]:
    return workflow.people(db)


def _selectors(db) -> dict:
    from ..services import survey_sends, surveys
    return {"owner": [(k, workflow.SELECTORS[k]) for k in workflow.OWNER_SELECTORS],
            "recipients": list(workflow.SELECTORS.items()),
            "people": [(f"user:{p['_id']}", p["name"]) for p in _people(db)],
            "surveys": surveys.sendable(db), "audiences": survey_sends.audience_options(db)}


# ---- the Playbooks module ---------------------------------------------------------------------------

@router.get("/playbooks")
async def playbooks_home(request: Request, view: str = "work", status: str = "active", template: str = "",
                         team: str = "", category: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_execution")
    playbook_library.ensure(db)
    grant = _grant(request, user)
    view = view if view in VIEWS else "work"
    ctx: dict = {"view": view, "names": names(db), "can_templates": can(user, "playbook_template"),
                 "can_edit_templates": can(user, "playbook_template", "write"),
                 "is_manager": bool(team_member_ids(db, user)) or user.role in FULL_ACCESS_ROLES}
    if view == "work":
        rows = tasks.mine(db, grant, user, "open", team=bool(team) and ctx["is_manager"])
        for r in rows:
            r["overdue"] = tasks.overdue(r)
        ctx.update(tasks=rows, team=bool(team) and ctx["is_manager"],
                   mine=executions.visible(db, grant, user, "active", mine=True),
                   account_names=_account_names(db, {r["account_id"] for r in rows}))
        ctx["account_names"].update(_account_names(db, {r["account_id"] for r in ctx["mine"]}))
    elif view == "running":
        rows = executions.visible(db, grant, user, status if status in executions.STATUSES + ("active",) else "",
                                  template_id=template)
        for r in rows:
            r["current_label"] = executions.current_label(db, r)
        ctx.update(rows=rows, status=status, template_filter=template, statuses=executions.STATUSES,
                   templates=playbooks.library(db), account_names=_account_names(db, {r["account_id"] for r in rows}))
    elif view == "library":
        require(db, user, "playbook_template")
        ctx.update(templates=playbooks.library(db, category=category,
                                               status="archived" if status == "archived" else ""),
                   categories=playbooks.CATEGORIES, category=category, status=status)
    else:
        require(db, user, "success_plan")
        rows = success_plans.for_accounts(db, grant)
        ctx.update(plans=rows, account_names=_account_names(db, {r["account_id"] for r in rows}),
                   plan_labels=success_plans.LABELS,
                   plan_owner=success_plans.owner_flag(db, tcrm(request)))
    return render(request, "playbooks.html", user, **ctx)


def _account_names(db, ids: set) -> dict:
    return {a["_id"]: (a.get("record") or {}).get("display_name") or a["_id"]
            for a in db.crm_accounts.find({"_id": {"$in": list(ids)}}, {"record.display_name": 1})}


# ---- templates and the builder ------------------------------------------------------------------

@router.get("/playbooks/templates/new")
async def template_new(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template", "write")
    return render(request, "playbook_template_new.html", user, categories=playbooks.CATEGORIES,
                  segment_fields=playbooks.SEGMENT_FIELDS)


@router.post("/playbooks/templates")
async def template_create(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template", "write")
    tid = playbooks.create(db, user, form)
    flash(request, "Template created as a draft. Add its steps, then publish it.", "success")
    return RedirectResponse(f"/playbooks/templates/{tid}", status_code=303)


@router.get("/playbooks/templates/{template_id}")
async def template_builder(request: Request, template_id: str, node: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template", record_id=template_id)
    t = playbooks.get(db, template_id)
    if t is None or (t.get("hidden") and not can(user, "playbook_template", "write")):
        raise LookupError(template_id)
    graph = t["draft"]["graph"]
    selected = next((n for n in graph["nodes"] if n["id"] == node), None)
    editable = can(user, "playbook_template", "write") and t["status"] != "archived"
    can_test = editable and can(user, "playbook_execution", "write")
    test_accounts = []
    if can_test:
        from ..services import automations
        test_accounts = automations.test_accounts(db, _grant(request, user))
    return render(request, "playbook_builder.html", user, t=t, graph=graph, diagram=playbooks.layout(graph),
                  can_test=can_test, test_accounts=test_accounts,
                  problems=playbooks.problems(graph), selected=selected, editable=editable,
                  node_types=playbooks.NODE_TYPES, addable=playbooks.ADDABLE, out_labels=playbooks.out_labels,
                  describe=lambda n: playbooks.describe(db, n), versions=playbooks.versions(db, template_id),
                  categories=playbooks.CATEGORIES, segment_fields=playbooks.SEGMENT_FIELDS,
                  priorities=playbooks.PRIORITIES, triggers=events.TRIGGERS, fields=conditions.FIELDS,
                  ops=conditions.OPS, sel=_selectors(db), names=names(db),
                  running=db.playbook_executions.count_documents({"template_id": template_id,
                                                                  "status": {"$in": list(executions.ACTIVE)}}))


def _template_for_write(request: Request, template_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template", "write", record_id=template_id)
    t = playbooks.get(db, template_id)
    if t is None:
        raise LookupError(template_id)
    return user, db, t


def _back(template_id: str, node: str = "") -> RedirectResponse:
    return RedirectResponse(f"/playbooks/templates/{template_id}" + (f"?node={node}#node-form" if node else ""),
                            status_code=303)


@router.post("/playbooks/templates/{template_id}/details")
async def template_details(request: Request, template_id: str):
    form = await form_data(request)
    user, db, t = _template_for_write(request, template_id)
    playbooks.update_details(db, user, template_id, form)
    flash(request, "Details saved to the draft.", "success")
    return _back(template_id)


@router.post("/playbooks/templates/{template_id}/nodes")
async def node_add(request: Request, template_id: str):
    form = await form_data(request)
    user, db, t = _template_for_write(request, template_id)
    after, _, label = str(form.get("after") or "").partition("|")
    graph, nid = playbooks.add_node(t["draft"]["graph"], form.get("kind") or "", after, label)
    playbooks.save_graph(db, user, template_id, graph, form.get("version"), note=f"added {nid}")
    flash(request, "Step added. Set it up below.", "success")
    return _back(template_id, nid)


@router.post("/playbooks/templates/{template_id}/nodes/{node_id}")
async def node_save(request: Request, template_id: str, node_id: str):
    form = await form_data(request)
    user, db, t = _template_for_write(request, template_id)
    graph = t["draft"]["graph"]
    node = next((n for n in graph["nodes"] if n["id"] == node_id), None)
    if node is None:
        raise Invalid("That step no longer exists.")
    label = workflow.clean_text(form.get("label"), "step name", 60, required=True)
    config = playbooks.config_from_form(db, node, form) if node["type"] != "start" else {}
    old_keys = set(playbooks.out_labels(node))
    node.update(label=label, config=config)
    gone = old_keys - set(playbooks.out_labels(node))  # branch options removed: drop their paths
    graph["edges"] = [e for e in graph["edges"] if not (e["from"] == node_id and e["label"] in gone)]
    playbooks.save_graph(db, user, template_id, graph, form.get("version"), note=f"edited {node_id}")
    flash(request, "Step saved to the draft.", "success")
    return _back(template_id, node_id)


@router.post("/playbooks/templates/{template_id}/nodes/{node_id}/remove")
async def node_remove(request: Request, template_id: str, node_id: str):
    form = await form_data(request)
    user, db, t = _template_for_write(request, template_id)
    graph = playbooks.remove_node(t["draft"]["graph"], node_id)
    playbooks.save_graph(db, user, template_id, graph, form.get("version"), note=f"removed {node_id}")
    flash(request, "Step removed.", "success")
    return _back(template_id)


@router.post("/playbooks/templates/{template_id}/connect")
async def node_connect(request: Request, template_id: str):
    form = await form_data(request)
    user, db, t = _template_for_write(request, template_id)
    src, _, label = str(form.get("from") or "").partition("|")
    graph = playbooks.connect(t["draft"]["graph"], src, label, form.get("to") or "")
    playbooks.save_graph(db, user, template_id, graph, form.get("version"), note=f"connected {src}")
    flash(request, "Path changed.", "success")
    return _back(template_id, src)


@router.post("/playbooks/templates/{template_id}/{action}")
async def template_action(request: Request, template_id: str, action: str):
    form = await form_data(request)
    user, db, t = _template_for_write(request, template_id)
    if action == "publish":
        n = playbooks.publish(db, user, template_id, form.get("version"))
        flash(request, f"Published as version {n}. Executions already running stay on their version.",
              "success")
    elif action == "duplicate":
        new = playbooks.duplicate(db, user, template_id)
        flash(request, "Copied as a new draft.", "success")
        return _back(new)
    elif action in ("archive", "restore"):
        playbooks.set_archived(db, user, template_id, action == "archive")
        flash(request, "Template archived. Running executions carry on." if action == "archive"
              else "Template restored.", "success")
    elif action == "unpublish":
        playbooks.unpublish(db, user, template_id)
        flash(request, "Unpublished: it can no longer be launched. Running executions carry on.", "success")
    elif action == "test":
        account_id = str(form.get("account_id") or "")
        require(db, user, "playbook_execution", "write", record_id=account_id)
        grant, account = _account_for_write(request, user, account_id)
        ex = executions.test_launch(db, user, grant, account, template_id, str(form.get("use") or "draft"))
        flash(request, "Test finished." if ex["status"] == "completed" else f"Test is {ex['status']}.", "success")
        return RedirectResponse(f"/playbooks/executions/{ex['_id']}", status_code=303)
    else:
        raise LookupError(action)
    return _back(template_id)


@router.get("/playbooks/templates/{template_id}/versions/{number}")
async def template_version(request: Request, template_id: str, number: int):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template", record_id=template_id)
    v = playbooks.version(db, template_id, number)
    if v is None:
        raise LookupError(template_id)
    return render(request, "playbook_version.html", user, v=v, diagram=playbooks.layout(v["graph"]),
                  describe=lambda n: playbooks.describe(db, n), names=names(db),
                  checksum_ok=playbooks._checksum(v["graph"]) == v.get("checksum"),
                  runs=db.playbook_executions.count_documents({"version_id": v["_id"]}))


# ---- executions -------------------------------------------------------------------------------------

@router.post("/accounts/{account_id}/playbooks")
async def launch(request: Request, account_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_execution", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    ex = executions.launch(db, user, grant, account, form.get("template_id") or "", form.get("owner_id") or "")
    flash(request, f"“{ex['template_name']}” launched.", "success")
    return RedirectResponse(f"/playbooks/executions/{ex['_id']}", status_code=303)


@router.get("/playbooks/executions/{execution_id}")
async def execution_detail(request: Request, execution_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_execution", record_id=execution_id)
    grant = _grant(request, user)
    ex = executions.get(db, execution_id)
    if ex is None or not grant.sees(ex["account_id"]):
        raise LookupError(execution_id)
    account, _ = load_account(request, user, grant, ex["account_id"])
    graph = executions.graph_of(db, ex)
    done = {e["node_id"] for e in ex.get("step_log") or [] if e.get("outcome") not in ("waiting", "started")
            and e.get("type") not in ("control", "error", "update")}
    if ex.get("current") != "start":
        done.add("start")
    rows = list(db.tasks.find({"source_ref.execution_id": execution_id}).sort("created_at", 1))
    for r in rows:
        r["overdue"] = tasks.overdue(r)
        r["may_change"] = tasks.may_change(db, user, r)
    from ..services.executions import _owns
    imported_locked = ex.get("source") == "migration" and not _owns(db, "risk_plays")
    can_control = may_write(db, user, "playbook_execution", account) and not imported_locked
    items = list(db.work_items.find({"ref.execution_id": execution_id}).sort("created_at", -1).limit(20))
    return render(request, "playbook_execution.html", user, ex=ex, account=account, graph=graph,
                  diagram=playbooks.layout(graph), done=done, tasks=rows, progress=executions.progress(db, ex, graph),
                  current_label=executions.current_label(db, ex, graph), names=names(db), people=_people(db),
                  can_control=can_control, imported_locked=imported_locked, items=items,
                  blockers=executions.blockers(db, ex),
                  describe=lambda n: playbooks.describe(db, n))


@router.post("/playbooks/executions/{execution_id}/{action}")
async def execution_action(request: Request, execution_id: str, action: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_execution", "write", record_id=execution_id)
    grant = _grant(request, user)
    if action == "pause":
        executions.pause(db, user, grant, execution_id, form.get("reason", ""))
        flash(request, "Playbook paused. Waits and tasks keep their place; nothing moves until you resume.", "success")
    elif action == "resume":
        executions.resume(db, user, grant, execution_id)
        flash(request, "Playbook resumed.", "success")
    elif action == "cancel":
        executions.cancel(db, user, grant, execution_id, form.get("reason", ""))
        flash(request, "Playbook cancelled and its open tasks closed.", "success")
    elif action == "retry":
        executions.retry(db, user, grant, execution_id)
        flash(request, "Retrying the failed step.", "success")
    elif action == "reassign":
        executions.reassign(db, user, grant, execution_id, form.get("owner_id") or "",
                            form.get("with_tasks") in ("1", "on"))
        flash(request, "Owner changed.", "success")
    elif action == "note":
        executions.add_note(db, user, grant, execution_id, form.get("text", ""))
        flash(request, "Note added.", "success")
    else:
        raise LookupError(action)
    return RedirectResponse(f"/playbooks/executions/{execution_id}", status_code=303)


# ---- tasks ------------------------------------------------------------------------------------------

@router.post("/accounts/{account_id}/tasks")
async def task_add(request: Request, account_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "task", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    tasks.add_manual(db, user, grant, account, form)
    flash(request, "Task added.", "success")
    return RedirectResponse(f"/accounts/{account_id}?tab=playbooks#tasks", status_code=303)


@router.post("/tasks/{task_id}/{action}")
async def task_action(request: Request, task_id: str, action: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "task", "write", record_id=task_id)
    grant = _grant(request, user)
    if action == "complete":
        tasks.complete(db, user, grant, task_id, form.get("note", ""))
        flash(request, "Task done.", "success")
    elif action == "reassign":
        tasks.reassign(db, user, grant, task_id, form.get("owner_id") or "")
        flash(request, "Task reassigned.", "success")
    elif action == "note":
        tasks.add_note(db, user, grant, task_id, form.get("text", ""))
        flash(request, "Note added.", "success")
    else:
        raise LookupError(action)
    nxt = str(form.get("next") or "")
    return RedirectResponse(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/playbooks",
                            status_code=303)


# ---- success plans ------------------------------------------------------------------------------

def _plan_write(request: Request, account_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "success_plan", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    return user, db, grant, account, success_plans.owner_flag(db, tcrm(request))


def _to_plan(account_id: str, anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/accounts/{account_id}?tab=success-plans{anchor}", status_code=303)


@router.post("/accounts/{account_id}/success-plan")
async def plan_save(request: Request, account_id: str):
    form = await form_data(request)
    user, db, grant, account, flag = _plan_write(request, account_id)
    success_plans.save_plan(db, user, grant, account, form, flag)
    flash(request, "Success plan saved.", "success")
    return _to_plan(account_id)


@router.post("/accounts/{account_id}/success-plan/objectives")
@router.post("/accounts/{account_id}/success-plan/objectives/{objective_id}")
async def objective_save(request: Request, account_id: str, objective_id: str = ""):
    form = await form_data(request)
    user, db, grant, account, flag = _plan_write(request, account_id)
    success_plans.save_objective(db, user, grant, account, form, flag, objective_id)
    flash(request, "Objective saved.", "success")
    return _to_plan(account_id, "#objectives")


@router.post("/accounts/{account_id}/success-plan/objectives/{objective_id}/remove")
async def objective_remove(request: Request, account_id: str, objective_id: str):
    form = await form_data(request)
    user, db, grant, account, flag = _plan_write(request, account_id)
    success_plans.remove_objective(db, user, grant, account, objective_id, flag, form.get("version"))
    flash(request, "Objective removed.", "success")
    return _to_plan(account_id, "#objectives")


@router.post("/accounts/{account_id}/success-plan/milestones")
@router.post("/accounts/{account_id}/success-plan/milestones/{milestone_id}")
async def milestone_save(request: Request, account_id: str, milestone_id: str = ""):
    form = await form_data(request)
    user, db, grant, account, flag = _plan_write(request, account_id)
    success_plans.save_milestone(db, user, grant, account, form, flag, milestone_id)
    flash(request, "Milestone saved.", "success")
    return _to_plan(account_id, "#milestones")


# ---- account tabs (called from customer_routes) -------------------------------------------------

def playbooks_tab(db, user, grant, account) -> dict:
    aid = account["id"]
    rows = executions.visible(db, grant, user, account_id=aid, limit=100)
    for r in rows:
        r["current_label"] = executions.current_label(db, r)
    open_tasks = tasks.for_account(db, aid, "open")
    for r in open_tasks:
        r["overdue"] = tasks.overdue(r)
        r["may_change"] = tasks.may_change(db, user, r)
    return {"pb_rows": rows, "pb_tasks": open_tasks, "pb_done": tasks.for_account(db, aid, "done")[:20],
            "pb_launchable": playbooks.launchable(db), "pb_people": _people(db),
            "can_launch": can(user, "playbook_execution", "write") and may_write(db, user, "playbook_execution", account),
            "can_task": can(user, "task", "write") and may_write(db, user, "task", account),
            "pb_priorities": tasks.PRIORITIES}


def success_plan_tab(db, crm, user, grant, account) -> dict:
    plan = success_plans.get(db, account["id"])
    flag = success_plans.owner_flag(db, crm)
    return {"plan": plan, "plan_progress": success_plans.progress(plan), "plan_flag": flag,
            "plan_history": success_plans.history(db, plan["_id"]) if plan else [],
            "can_plan": flag == "csp" and can(user, "success_plan", "write")
            and may_write(db, user, "success_plan", account),
            "plan_statuses": success_plans.PLAN_STATUSES, "objective_statuses": success_plans.OBJECTIVE_STATUSES,
            "milestone_statuses": success_plans.MILESTONE_STATUSES, "plan_labels": success_plans.LABELS,
            "plan_people": _people(db)}
