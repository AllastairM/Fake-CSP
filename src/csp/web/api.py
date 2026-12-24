"""CSP JSON API (session-authenticated).

Phase 1 exposed only the signed-in user. V2 Phase 9 (addendum §2.1, §3, §4; CSP-D-186) adds automations and
playbooks, so their authorization is the same through the API as through the pages: every endpoint calls the same
service functions, which check `csp.security` and the person's CRM access grant. A write needs the session's CSRF
token in the `X-CSRF-Token` header (GET /api/v1/me returns it) and a JSON body. Errors are JSON: 401 signed out,
403 refused, 404 not found or not visible, 422 invalid input.

Playbook workflow graphs are edited in the builder page only; the API covers the template lifecycle (create, publish,
unpublish, duplicate, archive, restore, validate, test) and executions.
"""
from __future__ import annotations

import json
import secrets

from fastapi import APIRouter, Request

from ..security import can, require
from ..services import Invalid, automation_library, automations, executions, playbooks
from .customer_routes import _account_for_write, _grant
from .deps import CSRFError, csrf_token, current_user, tdb

router = APIRouter(prefix="/api/v1")


@router.get("/me")
async def me(request: Request):
    u = current_user(request)
    return {"id": u.id, "name": u.name, "email": u.email, "role": u.role, "is_admin": u.is_admin,
            "crm_user_id": u.crm_user_id, "csrf_token": csrf_token(request)}


async def _body(request: Request) -> dict:
    """The JSON body of a write, after checking the CSRF header."""
    expected = request.session.get("csrf")
    if not expected or not secrets.compare_digest(request.headers.get("x-csrf-token", ""), expected):
        raise CSRFError()
    raw = await request.body()
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except ValueError:
        raise Invalid("The request body is not valid JSON.") from None
    if not isinstance(body, dict):
        raise Invalid("The request body must be a JSON object.")
    return body


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _clean(doc: dict | None, keys: tuple[str, ...]) -> dict | None:
    if doc is None:
        return None
    return {k: _iso(doc.get(k)) for k in keys if k in doc}


# ---- automations ------------------------------------------------------------------------------------

_AUT = ("_id", "name", "description", "status", "version", "trigger", "conditions", "actions", "else_actions",
        "run_as", "template_key", "copied_from", "created_at", "updated_at", "last_run_at", "lock")
_RUN = ("_id", "automation_id", "automation_name", "version", "version_label", "test", "event_type", "account_id",
        "status", "matched", "branch", "actions", "error", "created_at", "started_at", "finished_at", "run_by")


def form_from_definition(d: dict) -> dict:
    """An automation definition in JSON, as the editor's form, so it is validated exactly as the page validates it."""
    form: dict = {"name": d.get("name"), "description": d.get("description") or ""}
    trig = d.get("trigger") or {}
    form["trigger"] = trig.get("type") if isinstance(trig, dict) else trig
    sched = (trig.get("schedule") if isinstance(trig, dict) else None) or {}
    for k in ("frequency", "hour", "weekday", "day"):
        if sched.get(k) is not None:
            form[f"s_{k}"] = str(sched[k])
    seg = sched.get("segment") or {}
    if seg:
        form["s_segment_field"] = seg.get("field")
        form["s_segment_values"] = ", ".join(seg.get("values") or [])
    if d.get("conditions"):
        form["c_json"] = json.dumps(d["conditions"])
    for side, key in (("a", "actions"), ("e", "else_actions")):
        for n, x in enumerate(d.get(key) or [], start=1):
            if not isinstance(x, dict):
                raise Invalid("Each action must be an object with a type and a config.")
            form[f"{side}_type_{n}"] = x.get("type") or ""
            for k, v in (x.get("config") or {}).items():
                form[f"{side}_{n}_{x.get('type')}_{k}"] = v if isinstance(v, list) else str(v)
    if "lock" in d:
        form["lock"] = d["lock"]
    return form


@router.get("/automations")
async def automations_list(request: Request, status: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation")
    return {"automations": [_clean(a, _AUT) for a in automations.listing(db, status)],
            "templates": [{"key": t["key"], "name": t["name"], "description": t["description"]}
                          for t in automation_library.TEMPLATES]}


@router.get("/automations/{automation_id}")
async def automation_get(request: Request, automation_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", record_id=automation_id)
    a = automations.get(db, automation_id)
    if a is None:
        raise LookupError(automation_id)
    out = _clean(a, _AUT)
    out["problems"] = automations.problems(db, a)
    out["versions"] = [{"version": v["version"], "frozen_at": _iso(v["frozen_at"]), "frozen_by": v["frozen_by"]}
                       for v in db.automation_versions.find({"automation_id": automation_id}).sort("version", -1)]
    return out


@router.post("/automations", status_code=201)
async def automation_create(request: Request):
    body = await _body(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write")
    if body.get("template"):
        aid = automations.from_template(db, user, str(body["template"]))
    else:
        aid = automations.save(db, user, form_from_definition(body))
    if body.get("status") == "active":
        automations.activate(db, user, aid)
    return _clean(automations.get(db, aid), _AUT)


@router.post("/automations/{automation_id}")
async def automation_update(request: Request, automation_id: str):
    body = await _body(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write", record_id=automation_id)
    automations.save(db, user, form_from_definition(body), automation_id)
    return _clean(automations.get(db, automation_id), _AUT)


@router.post("/automations/{automation_id}/{action}")
async def automation_action(request: Request, automation_id: str, action: str):
    body = await _body(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write", record_id=automation_id)
    if action == "activate":
        automations.activate(db, user, automation_id)
    elif action == "deactivate":
        automations.deactivate(db, user, automation_id)
    elif action == "duplicate":
        return _clean(automations.get(db, automations.duplicate(db, user, automation_id)), _AUT)
    elif action in ("archive", "restore"):
        automations.set_archived(db, user, automation_id, action == "archive")
    elif action == "test-run":
        run = automations.test_run(db, user, _grant(request, user), automation_id, str(body.get("account_id") or ""))
        return _clean(run, _RUN)
    else:
        raise LookupError(action)
    return _clean(automations.get(db, automation_id), _AUT)


@router.get("/automations/{automation_id}/runs")
async def automation_runs(request: Request, automation_id: str, status: str = "", test: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", record_id=automation_id)
    which = {"true": True, "false": False}.get(test.lower())
    return {"runs": [_clean(r, _RUN) for r in automations.runs(db, automation_id, status, test=which)]}


@router.get("/automation-runs/{run_id}")
async def automation_run(request: Request, run_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", record_id=run_id)
    run = db.automation_runs.find_one({"_id": run_id})
    if run is None:
        raise LookupError(run_id)
    return _clean(run, _RUN)


@router.post("/automation-runs/{run_id}/{action}")
async def automation_run_action(request: Request, run_id: str, action: str):
    await _body(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "automation", "write", record_id=run_id)
    if action == "retry":
        automations.retry_run(db, user, run_id)
    elif action == "cancel":
        automations.cancel_run(db, user, run_id)
    else:
        raise LookupError(action)
    return _clean(db.automation_runs.find_one({"_id": run_id}), _RUN)


# ---- playbooks --------------------------------------------------------------------------------------

_TPL = ("_id", "name", "category", "description", "status", "current_version", "draft_changed", "target_segment",
        "version", "created_at", "updated_at", "published_at", "unpublished_at")
_EX = ("_id", "account_id", "template_id", "template_name", "version", "version_id", "status", "owner_id",
       "current", "waiting", "outcome", "error", "test", "started_at", "updated_at", "completed_at", "step_log")


def _ex_out(db, ex: dict) -> dict:
    out = _clean(ex, _EX)
    out["step_log"] = [{k: _iso(v) for k, v in e.items()} for e in ex.get("step_log") or []]
    out["waiting"] = {k: _iso(v) for k, v in (ex.get("waiting") or {}).items()} or None
    out["blockers"] = executions.blockers(db, ex)
    out["tasks"] = [{"_id": t["_id"], "title": t["title"], "status": t["status"], "owner_id": t.get("owner_id"),
                     "due_date": t.get("due_date")}
                    for t in db.tasks.find({"source_ref.execution_id": ex["_id"]}).sort("created_at", 1)]
    return out


@router.get("/playbook-templates")
async def templates_list(request: Request, status: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template")
    return {"templates": [_clean(t, _TPL) for t in playbooks.library(db, status)]}


@router.get("/playbook-templates/{template_id}")
async def template_get(request: Request, template_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template", record_id=template_id)
    t = playbooks.get(db, template_id)
    if t is None or (t.get("hidden") and not can(user, "playbook_template", "write")):
        raise LookupError(template_id)
    out = _clean(t, _TPL)
    out["draft"] = t["draft"]["graph"]
    out["problems"] = playbooks.problems(t["draft"]["graph"])
    out["versions"] = [{"version": v["version"], "published_at": _iso(v["published_at"]),
                        "published_by": v.get("published_by")} for v in playbooks.versions(db, template_id)]
    return out


@router.post("/playbook-templates", status_code=201)
async def template_create(request: Request):
    body = await _body(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template", "write")
    form = {k: str(body.get(k) or "") for k in ("name", "category", "description", "segment_field", "segment_values")}
    return _clean(playbooks.get(db, playbooks.create(db, user, form)), _TPL)


@router.post("/playbook-templates/{template_id}/{action}")
async def template_action(request: Request, template_id: str, action: str):
    body = await _body(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_template", "write", record_id=template_id)
    if playbooks.get(db, template_id) is None:
        raise LookupError(template_id)
    if action == "publish":
        playbooks.publish(db, user, template_id, body.get("version"))
    elif action == "unpublish":
        playbooks.unpublish(db, user, template_id)
    elif action == "duplicate":
        return _clean(playbooks.get(db, playbooks.duplicate(db, user, template_id)), _TPL)
    elif action in ("archive", "restore"):
        playbooks.set_archived(db, user, template_id, action == "archive")
    elif action == "validate":
        return {"problems": playbooks.problems(playbooks.get(db, template_id)["draft"]["graph"])}
    elif action == "test":
        account_id = str(body.get("account_id") or "")
        require(db, user, "playbook_execution", "write", record_id=account_id)
        grant, account = _account_for_write(request, user, account_id)
        ex = executions.test_launch(db, user, grant, account, template_id, str(body.get("use") or "draft"))
        return _ex_out(db, ex)
    else:
        raise LookupError(action)
    return _clean(playbooks.get(db, template_id), _TPL)


@router.post("/accounts/{account_id}/playbooks", status_code=201)
async def launch(request: Request, account_id: str):
    body = await _body(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_execution", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    ex = executions.launch(db, user, grant, account, str(body.get("template_id") or ""), str(body.get("owner_id") or ""))
    return _ex_out(db, ex)


@router.get("/playbook-executions/{execution_id}")
async def execution_get(request: Request, execution_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_execution", record_id=execution_id)
    ex = executions.get(db, execution_id)
    if ex is None or not _grant(request, user).sees(ex["account_id"]):
        raise LookupError(execution_id)
    return _ex_out(db, ex)


@router.post("/playbook-executions/{execution_id}/{action}")
async def execution_action(request: Request, execution_id: str, action: str):
    body = await _body(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "playbook_execution", "write", record_id=execution_id)
    grant = _grant(request, user)
    reason = str(body.get("reason") or "")
    if action == "pause":
        executions.pause(db, user, grant, execution_id, reason)
    elif action == "resume":
        executions.resume(db, user, grant, execution_id)
    elif action == "cancel":
        executions.cancel(db, user, grant, execution_id, reason)
    elif action == "retry":
        executions.retry(db, user, grant, execution_id)
    elif action == "reassign":
        executions.reassign(db, user, grant, execution_id, str(body.get("owner_id") or ""), bool(body.get("tasks", True)))
    else:
        raise LookupError(action)
    return _ex_out(db, executions.get(db, execution_id))
