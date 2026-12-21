"""Tenant administration: the tenant's own email providers and AI engines (V2 Phase 8; CSP-D-164 to CSP-D-168).

Administrators only (`tenant_integrations` is admin-only, like user administration). Credentials are typed into
password fields, sent once to the secret store and never shown again: these pages show only which credentials are
set. Every change is audited without its values. Thin routes: the logic is in `services/integrations.py`.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from ..security import require
from ..services import ai, integrations, survey_mail
from ..tenancy import secrets as secret_store
from .deps import current_user, flash, form_data, render, tdb, tenant

router = APIRouter()
BASE = "/admin/integrations"


def _ctx(request: Request) -> tuple:
    user = current_user(request)
    db = tdb(request)
    require(db, user, integrations.OBJ)
    return user, db


@router.get(BASE)
async def integrations_page(request: Request):
    user, db = _ctx(request)
    s = request.app.state.settings
    return render(request, "tenant_integrations.html", user, items=integrations.listing(db),
                  types=integrations.TYPES, kinds=integrations.KINDS, email=survey_mail.describe(db),
                  platform_sender=survey_mail.sender(), store=secret_store.kind(), region=tenant(request).region,
                  external_classes=ai.EXTERNAL_CLASSES, approved=s.email_provider_approved)


@router.get(BASE + "/new/{type_key}")
async def new_integration(request: Request, type_key: str):
    user, _db = _ctx(request)
    t = integrations.TYPES.get(type_key)
    if t is None:
        raise HTTPException(status_code=404)
    return render(request, "tenant_integration_form.html", user, t=t, values={}, errors={},
                  region=tenant(request).region, AWS_REGIONS=integrations.AWS_REGIONS, DATA_REGIONS=ai.REGIONS)


@router.post(BASE + "/new/{type_key}")
async def create_integration(request: Request, type_key: str):
    form = await form_data(request)
    user, db = _ctx(request)
    t = integrations.TYPES.get(type_key)
    if t is None:
        raise HTTPException(status_code=404)
    try:
        doc = integrations.connect(db, user, type_key, form)
    except integrations.Invalid as exc:
        safe = {k: v for k, v in form.items() if k not in dict(t.secrets)}  # never echo a credential back
        return render(request, "tenant_integration_form.html", user, t=t, values=safe, errors=exc.errors,
                      region=tenant(request).region, AWS_REGIONS=integrations.AWS_REGIONS, DATA_REGIONS=ai.REGIONS,
                      status_code=400)
    flash(request, f"{t.label} “{doc['name']}” connected. Test it, then switch it on.", "success")
    return RedirectResponse(f"{BASE}#{doc['_id']}", status_code=303)


def _action(name: str):
    async def handler(request: Request, integration_id: str):
        form = await form_data(request)
        user, db = _ctx(request)
        try:
            if name == "test":
                res = integrations.test(db, user, integration_id)
                flash(request, "The connection works." if res["ok"] else f"The test failed: {res['reason']}",
                      "success" if res["ok"] else "error")
            elif name == "activate":
                doc = integrations.activate(db, user, integration_id)
                flash(request, (f"Survey email now goes through “{doc['name']}”." if doc["kind"] == "email"
                                else f"Prompts may now choose “{doc['name']}”."), "success")
            elif name == "deactivate":
                doc = integrations.deactivate(db, user, integration_id)
                flash(request, ("Survey email goes through the platform's sender again." if doc["kind"] == "email"
                                else f"“{doc['name']}” is switched off; prompts that chose it do not run."), "info")
            elif name == "approve":
                integrations.approve(db, user, integration_id, form)
                flash(request, "Processing approval recorded.", "success")
            elif name == "credentials":
                integrations.replace_credentials(db, user, integration_id, form)
                flash(request, "Credentials replaced. Test the connection again.", "success")
            elif name == "disconnect":
                integrations.disconnect(db, user, integration_id)
                flash(request, "Disconnected. Its credentials were deleted from the secret store.", "info")
        except integrations.NotFound:
            raise HTTPException(status_code=404) from None
        except integrations.Invalid as exc:
            flash(request, " ".join(exc.errors.values()), "error")
        return RedirectResponse(f"{BASE}#{integration_id}", status_code=303)
    handler.__name__ = f"integration_{name}"
    return handler


for _name in ("test", "activate", "deactivate", "approve", "credentials", "disconnect"):
    router.add_api_route(BASE + "/{integration_id}/" + _name, _action(_name), methods=["POST"],
                         name=f"integration_{_name}")
