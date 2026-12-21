"""Configuration Studio (V2 guide Phase 3; PRD §5.2): drafts, validation, test, publish, history, comparison,
rollback, export and import for each configuration type, over the shared lifecycle in `csp.config_studio`.

Viewing needs read on the type's permission object, every change write on it. Changes are made only in the tenant's
home region, where drafts and history live (CSP-D-113); a regional cell elsewhere shows the version it was sent.
Each publish and rollback is then copied to the tenant's other regions (`fanout`).
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from ..config_studio import fanout, lifecycle, packages, registry
from ..config_studio.lifecycle import ConfigInvalid
from ..crm_client import CrmForbidden, CrmNotLinked, CrmUnavailable
from ..security import can, require
from ..services import Invalid
from .customer_routes import _grant
from .deps import current_user, flash, form_data, render, tdb, tenant

router = APIRouter()


def _type(user, db, key: str, action: str = "read"):
    t = registry.get(key)
    if not t.studio:  # multi-instance types (dashboards) have their own pages and instance-level checks
        raise LookupError("No such configuration")
    require(db, user, t.permission, action)
    return t


def _home(request: Request) -> None:
    ctx = tenant(request)
    if not ctx.is_home:
        raise Invalid(f"Configuration is changed in the tenant's home region ({ctx.home_region}). This region uses "
                      "the versions published there.")


def _deliver(request: Request) -> None:
    ctx = tenant(request)
    out = fanout.deliver(request.app.state.platform, ctx.tenant_id)
    if out["failed"]:
        flash(request, "Published here. It has not reached every region yet; it will be sent again shortly.",
              "warning")


def preview_grant(request: Request, user):
    """The person's CRM grant for a test preview, or None when the CRM cannot give one: the test then checks the
    rules only, and saving or publishing never depends on the CRM being reachable."""
    try:
        return _grant(request, user)
    except (CrmNotLinked, CrmForbidden, CrmUnavailable):
        return None


def _back(key: str) -> RedirectResponse:
    return RedirectResponse(f"/config/{key}", status_code=303)


def _issues(exc: ConfigInvalid) -> str:
    return exc.message + " " + " ".join(e["message"] for e in exc.errors[:3])


@router.get("/config")
async def config_home(request: Request):
    user = current_user(request)
    db = tdb(request)
    rows = []
    for t in registry.all_types():
        if not t.studio or not can(user, t.permission):
            continue
        cur = lifecycle.active(db, t.key)
        rows.append({"type": t, "active": cur, "draft": lifecycle.draft(db, t.key) if tenant(request).is_home else None,
                     "pending": len(fanout.pending(db, t.key)) if tenant(request).is_home else 0})
    if not rows:
        require(db, user, "config")  # nothing readable: answer as for any page the person cannot see
    return render(request, "config_list.html", user, rows=rows)


@router.get("/config/{key}")
async def config_studio(request: Request, key: str, a: str = "", b: str = ""):
    user = current_user(request)
    db = tdb(request)
    t = _type(user, db, key)
    ctx = tenant(request)
    hist = lifecycle.history(db, key)
    compared = None
    if a and b:
        compared = lifecycle.compare(db, key, a, b)
    d = lifecycle.draft(db, key) if ctx.is_home else None
    form_payload = (d or {}).get("payload") or hist["active"]["payload"]
    errors = {e["field"]: e["message"] for e in ((d or {}).get("validation") or {}).get("errors") or []}
    regions = fanout.check(request.app.state.platform, ctx.tenant_id) if ctx.is_home else {}
    return render(request, "config_studio.html", user, t=t, hist=hist, draft=d, payload=form_payload,
                  field_errors=errors, compared=compared, home=ctx.is_home, home_region=ctx.home_region,
                  region=ctx.region, can_edit=can(user, t.permission, "write") and ctx.is_home,
                  pending=fanout.pending(db, key) if ctx.is_home else [], regions=regions.get(key),
                  diff=lifecycle.changes(t, hist["active"]["payload"], d["payload"]) if d else [],
                  getp=registry.get_path, **_type_context(t, db))


def _type_context(t, db) -> dict:
    if t.key == "dashboard_defaults":
        from ..security import ROLES
        from ..services import dashboards
        return {"roles": ROLES, "shared_dashboards": dashboards.shared_dashboards(db),
                "teams": [(x["_id"], x["name"]) for x in db.cs_teams.find({}, {"name": 1}).sort("name", 1).limit(200)],
                "value_labels": {}}
    if t.key == "survey_branding":
        from ..services import survey_branding
        return {"themes": survey_branding.THEMES, "value_labels": survey_branding.THEMES}
    if t.key == "revenue_settings":
        from ..services import expansion, revenue
        return {"segment_fields": revenue.SEGMENT_FIELDS, "components": expansion.COMPONENTS,
                "value_labels": {**revenue.SEGMENT_FIELDS, **expansion.COMPONENTS}}
    if t.key.startswith("prompt_"):
        from ..services import prompts
        cap = prompts.capability(t.key.removeprefix("prompt_"))
        labels = {k: v["label"] for k, v in prompts.SOURCES.items()} | prompts.SUMMARY_SECTIONS | prompts.ACTIONS
        return {"cap": cap, "sources": prompts.SOURCES, "never_sources": prompts.NEVER_SOURCES,
                "sections": prompts.SUMMARY_SECTIONS, "actions": prompts.ACTIONS, "variables": prompts.VARIABLES,
                "providers": prompts.provider_options(db),
                "value_labels": {**labels, "default": "Configured provider"}}
    return {"value_labels": {}}


@router.post("/config/{key}/draft")
async def config_save_draft(request: Request, key: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key, "write")
    _home(request)
    req = form.get("required_components")
    form["required_components"] = req if isinstance(req, list) else [req] if req else []
    lifecycle.save_draft(db, user, key, form=form)
    flash(request, "Draft saved. Validate and test it before publishing.", "success")
    return _back(key)


@router.post("/config/{key}/draft/discard")
async def config_discard(request: Request, key: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key, "write")
    _home(request)
    lifecycle.discard_draft(db, user, key)
    flash(request, "Draft discarded.", "success")
    return _back(key)


@router.post("/config/{key}/validate")
async def config_validate(request: Request, key: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key, "write")
    _home(request)
    res = lifecycle.validate(db, user, key)
    flash(request, "The draft is valid." if res["ok"] else f"The draft has {len(res['errors'])} error(s).",
          "success" if res["ok"] else "error")
    return _back(key)


@router.post("/config/{key}/test")
async def config_test(request: Request, key: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key, "write")
    _home(request)
    try:
        lifecycle.test(db, user, key, preview_grant(request, user))
    except ConfigInvalid as exc:
        flash(request, _issues(exc), "error")
        return _back(key)
    flash(request, "Test run. Check the preview, then publish.", "success")
    return _back(key)


@router.post("/config/{key}/publish")
async def config_publish(request: Request, key: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key, "write")
    _home(request)
    try:
        version = lifecycle.publish(db, user, key, form.get("note"))
    except ConfigInvalid as exc:
        flash(request, _issues(exc), "error")
        return _back(key)
    flash(request, f"Version {version['number']} is published and active.", "success")
    _deliver(request)
    return _back(key)


@router.post("/config/{key}/versions/{version_id}/rollback")
async def config_rollback(request: Request, key: str, version_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key, "write")
    _home(request)
    act = lifecycle.rollback(db, user, key, version_id, form.get("reason"))
    flash(request, f"Version {act['number']} is active again (activation {act['seq']}).", "success")
    _deliver(request)
    return _back(key)


@router.post("/config/{key}/versions/{version_id}/draft")
async def config_draft_from(request: Request, key: str, version_id: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key, "write")
    _home(request)
    d = lifecycle.draft_from_version(db, user, key, version_id)
    flash(request, f"Draft started from version {d['source_version']}.", "success")
    return _back(key)


@router.get("/config/{key}/export")
async def config_export(request: Request, key: str, version: str = ""):
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key)
    pkg = packages.export_package(db, user, key, version or None)
    return Response(json.dumps(pkg, indent=2, sort_keys=True), media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="{packages.filename(pkg)}"', "Cache-Control": "no-store"})


@router.post("/config/{key}/import")
async def config_import(request: Request, key: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _type(user, db, key, "write")
    _home(request)
    upload = form.get("package")
    raw = await upload.read(packages.MAX_BYTES + 1) if hasattr(upload, "read") else (form.get("package_text") or "")
    if not raw:
        raise Invalid("Choose a package file to import.")
    try:
        packages.import_package(db, user, key, raw)
    except ConfigInvalid as exc:
        flash(request, _issues(exc), "error")
        return _back(key)
    flash(request, "Package imported as the draft. Test it, then publish.", "success")
    return _back(key)
