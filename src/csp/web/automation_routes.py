"""Automation (guide Phase 8, PRD 11; addendum §3): rules, their runs, the durable work queue, workflow events,
settings and the migration imports. CS leaders, CS managers and CS Ops change things (CSP-D-170)."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from ..db import utcnow
from ..security import can, require
from ..services import (
    automation_library,
    automations,
    conditions,
    events,
    playbooks,
    risk_plays,
    success_plans,
    survey_sends,
    surveys,
    workflow,
    workqueue,
)
from ..services.assignments import names
from .customer_routes import _grant
from .deps import current_user, flash, form_data, render, tcrm, tdb

router = APIRouter()
VIEWS = ("rules", "runs", "queue", "events", "settings", "migration")


def _selectors(db) -> dict:
    return {"owner": [(k, workflow.SELECTORS[k]) for k in workflow.OWNER_SELECTORS if k != "execution_owner"],
            "recipients": [(k, v) for k, v in workflow.SELECTORS.items() if k != "execution_owner"],
            "people": [(f"user:{p['_id']}", p["name"]) for p in workflow.people(db)],
            "surveys": surveys.sendable(db), "audiences": survey_sends.audience_options(db)}


@router.get("/automation")
async def automation_home(request: Request, view: str = "rules", status: str = "", automation: str = "",
                          kind: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation")
    view = view if view in VIEWS else "rules"
    ctx: dict = {"view": view, "names": names(db), "can_edit": can(user, "automation", "write"),
                 "summary": workqueue.summary(db, utcnow())}
    ctx["describe_trigger"] = automations.describe_trigger
    if view == "rules":
        ctx.update(rules=automations.listing(db, status), triggers=events.TRIGGERS, status=status,
                   rule_statuses=automations.STATUSES, library=automation_library.TEMPLATES)
    elif view == "runs":
        ctx.update(runs=automations.runs(db, automation, status), status=status, automation=automation,
                   statuses=automations.RUN_STATUSES, rules=automations.listing(db))
    elif view == "queue":
        ctx.update(items=workqueue.listing(db, status, kind), status=status, kind=kind,
                   statuses=workqueue.STATUSES, kinds={k: v[1] for k, v in workqueue.HANDLERS.items()})
    elif view == "events":
        ctx.update(events=events.recent(db, 100), triggers=events.TRIGGERS)
    elif view == "settings":
        ctx["settings"] = automations.settings(db)
    else:
        crm = tcrm(request)
        from ..services.assignments import ownership
        ctx.update(sp_import=db.meta.find_one({"_id": "success_plan_import"}),
                   rp_import=db.meta.find_one({"_id": "risk_play_import"}),
                   sp_flag=ownership(db, crm, capability="success_plans"),
                   rp_flag=ownership(db, crm, capability="risk_plays"),
                   sp_count=db.success_plans.count_documents({"source": "migration"}),
                   rp_count=db.playbook_executions.count_documents({"source": "migration"}),
                   rp_open=db.playbook_executions.count_documents({"source": "migration", "status": "running"}))
    return render(request, "automation.html", user, **ctx)


def _form_ctx(db) -> dict:
    return {"triggers": events.TRIGGERS, "fields": conditions.FIELDS, "ops": conditions.OPS,
            "action_types": automations.ACTIONS, "assign_targets": automations.ASSIGN_TARGETS,
            "update_targets": automations.UPDATE_TARGETS, "crm_operations": automations.CRM_OPERATIONS,
            "priorities": playbooks.PRIORITIES, "templates": playbooks.launchable(db), "sel": _selectors(db),
            "describe_conditions": conditions.describe, "describe_trigger": automations.describe_trigger,
            "frequencies": automations.FREQUENCIES, "weekdays": automations.WEEKDAYS,
            "segment_fields": playbooks.SEGMENT_FIELDS, "from_key": ""}


@router.get("/automation/new")
async def automation_new(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write")
    return render(request, "automation_form.html", user, a=None, test=None, editable=True, names=names(db),
                  versions=[], problems=[], test_runs=[], test_accounts=[], **_form_ctx(db))


@router.post("/automation")
async def automation_create(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write")
    aid = automations.save(db, user, form)
    if form.get("status") == "active":
        try:
            automations.activate(db, user, aid)
        except automations.Invalid as exc:
            flash(request, f"Automation saved as a draft but not activated: {exc}", "error")
            return RedirectResponse(f"/automation/{aid}", status_code=303)
        flash(request, "Automation saved and active. It runs with your permissions, checked each time it runs.",
              "success")
    else:
        flash(request, "Automation saved as a draft. Test it, then activate it.", "success")
    return RedirectResponse(f"/automation/{aid}", status_code=303)


@router.post("/automation/from-template/{key}")
async def automation_from_template(request: Request, key: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write")
    aid = automations.from_template(db, user, key)
    flash(request, "Draft created from the template. Review it, test it, then activate it.", "success")
    return RedirectResponse(f"/automation/{aid}", status_code=303)


@router.get("/automation/runs/{run_id}")
async def run_detail(request: Request, run_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", record_id=run_id)
    run = db.automation_runs.find_one({"_id": run_id})
    if run is None:
        raise LookupError(run_id)
    item = db.work_items.find_one({"kind": "automation.run", "args.run_id": run_id})
    return render(request, "automation_run.html", user, run=run, item=item, names=names(db),
                  account_name=workflow.account_name(db, run.get("account_id")),
                  action_types=automations.ACTIONS, can_edit=can(user, "automation", "write"))


@router.post("/automation/runs/{run_id}/{action}")
async def run_action(request: Request, run_id: str, action: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write", record_id=run_id)
    if action == "retry":
        automations.retry_run(db, user, run_id)
        flash(request, "Run queued again. Actions that already finished are not repeated.", "success")
    elif action == "cancel":
        automations.cancel_run(db, user, run_id)
        flash(request, "Run cancelled.", "success")
    else:
        raise LookupError(action)
    return RedirectResponse(f"/automation/runs/{run_id}", status_code=303)


@router.post("/automation/queue/{item_id}/{action}")
async def queue_action(request: Request, item_id: str, action: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write", record_id=item_id)
    if action == "retry":
        workqueue.retry(db, user, item_id)
        flash(request, "Work item queued again.", "success")
    elif action == "cancel":
        workqueue.cancel(db, user, item_id, "Cancelled from the queue")
        flash(request, "Work item cancelled.", "success")
    else:
        raise LookupError(action)
    return RedirectResponse("/automation?view=queue", status_code=303)


@router.post("/automation/settings")
async def settings_save(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write")
    automations.save_settings(db, user, form)
    flash(request, "Settings saved.", "success")
    return RedirectResponse("/automation?view=settings", status_code=303)


@router.post("/automation/migration/{what}")
async def migration_import(request: Request, what: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write")
    crm = tcrm(request)
    if what == "success-plans":
        out = success_plans.import_from_crm(db, crm, user)
        flash(request, f"Success plans: {out['imported']} imported, {out['updated']} refreshed, {out['kept']} kept "
              "because they were changed in the CSP.", "success")
    elif what == "risk-plays":
        out = risk_plays.import_from_crm(db, crm, user)
        flash(request, f"Risk plays: {out['imported']} imported ({out['open']} open), {out['already']} already here.",
              "success")
    else:
        raise LookupError(what)
    return RedirectResponse("/automation?view=migration", status_code=303)


@router.get("/automation/{automation_id}")
async def automation_detail(request: Request, automation_id: str, test_account: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", record_id=automation_id)
    a = automations.get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    test = None
    editor = can(user, "automation", "write")
    grant = _grant(request, user) if editor else None
    if test_account and editor:
        test = automations.test(db, user, grant, automation_id, test_account.strip())
    return render(request, "automation_form.html", user, a=a, test=test, names=names(db),
                  editable=editor and a["status"] not in ("active", "archived"),
                  problems=automations.problems(db, a) if a["status"] in ("draft", "inactive") else [],
                  test_runs=automations.runs(db, automation_id, limit=5, test=True),
                  test_accounts=automations.test_accounts(db, grant) if editor else [],
                  describe=lambda x: automations.describe_action(db, x),
                  recent=automations.runs(db, automation_id, limit=20, test=False),
                  versions=list(db.automation_versions.find({"automation_id": automation_id}).sort("version", -1)),
                  **_form_ctx(db))


@router.post("/automation/{automation_id}")
async def automation_update(request: Request, automation_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write", record_id=automation_id)
    automations.save(db, user, form, automation_id)
    flash(request, "Automation saved.", "success")
    return RedirectResponse(f"/automation/{automation_id}", status_code=303)


@router.post("/automation/{automation_id}/{action}")
async def automation_action(request: Request, automation_id: str, action: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write", record_id=automation_id)
    if action == "activate":
        automations.activate(db, user, automation_id)
        flash(request, "Automation active. It runs with your permissions, checked each time it runs.", "success")
    elif action == "deactivate":
        n = automations.deactivate(db, user, automation_id)
        flash(request, f"Automation deactivated. {n} queued run(s) cancelled.", "success")
    elif action == "duplicate":
        new = automations.duplicate(db, user, automation_id)
        flash(request, "Copied into a new draft.", "success")
        return RedirectResponse(f"/automation/{new}", status_code=303)
    elif action in ("archive", "restore"):
        automations.set_archived(db, user, automation_id, action == "archive")
        flash(request, "Automation archived." if action == "archive" else "Automation restored.", "success")
    elif action == "test-run":
        run = automations.test_run(db, user, _grant(request, user), automation_id, str(form.get("account_id") or ""))
        flash(request, "Test run finished." if run["status"] != "failed" else "Test run finished with failures.",
              "success" if run["status"] != "failed" else "error")
        return RedirectResponse(f"/automation/runs/{run['_id']}", status_code=303)
    else:
        raise LookupError(action)
    return RedirectResponse(f"/automation/{automation_id}", status_code=303)
