"""CRM event receiver and the Integration health page (guide Phase 3).

`POST /integrations/crm/t/<tenant id>/events` is called by a tenant's CRM, not a browser: it has no session, so it
is authenticated by its HMAC signature alone and takes no CSRF token. The tenant id in the path only chooses which
tenant's event secret checks the signature (V2 D-12); the event is stored in that tenant's database only after the
signature passes, so a wrong or forged tenant id gets the same 401 as a bad signature. The pre-tenancy path
`/integrations/crm/events` serves the legacy tenant (CSP_LEGACY_TENANT) only.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from ..integration import inbox, outbox, receiver, status, worker
from ..security import require
from ..tenancy import crm as tenant_crm
from ..tenancy.provider import TenantUnavailable
from .deps import current_user, flash, form_data, render, tcrm, tdb, tenant

router = APIRouter()


def _receive(request: Request, tenant_id: str | None, body: bytes) -> JSONResponse:
    try:
        ctx = request.app.state.platform.context_for_background(tenant_id)
    except TenantUnavailable:
        return JSONResponse({"detail": "Signature does not match"}, status_code=401)  # same answer: no oracle
    code, payload = receiver.receive(ctx.db, tenant_crm.event_secrets(ctx.db), request.headers, body)
    return JSONResponse(payload, status_code=code)


@router.post("/integrations/crm/t/{tenant_id}/events", include_in_schema=False)
async def crm_events_for_tenant(request: Request, tenant_id: str):
    return _receive(request, tenant_id, await request.body())


@router.post("/integrations/crm/events", include_in_schema=False)
async def crm_events(request: Request):
    return _receive(request, request.app.state.settings.legacy_tenant_id, await request.body())


@router.get("/integration-health")
async def integration_health(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "integration_health")
    s = request.app.state.settings
    return render(request, "integration_health.html", user, info=status.overview(db, tcrm(request)),
                  jobs=worker.JOBS, worker_enabled=s.worker_enabled,
                  receiver_ready=bool(tenant_crm.event_secrets(db).crm_event_secret),
                  event_path=f"/integrations/crm/t/{tenant(request).tenant_id}/events")


@router.post("/integration-health/jobs/{name}")
async def run_job_now(request: Request, name: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "integration_health", "write")
    if name not in worker.JOBS:
        raise LookupError(name)
    from ..audit import audit
    audit(db, user, "integration_job_run", "job", name)
    job = worker.run_job(db, tcrm(request), name, force=True)
    if job is None:
        flash(request, f"“{worker.JOBS[name][2]}” is already running.", "error")
    else:
        flash(request, f"“{worker.JOBS[name][2]}” {job['last_status']}.",
              "info" if job["last_status"] == "succeeded" else "error")
    return RedirectResponse("/integration-health", status_code=303)


@router.post("/integration-health/events/{event_id}/retry")
async def retry_event(request: Request, event_id: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "integration_health", "write")
    inbox.retry_dead_letter(db, user, event_id)
    flash(request, "Event queued again.")
    return RedirectResponse("/integration-health", status_code=303)


@router.post("/integration-health/outbox/{outbox_id}/retry")
async def retry_writeback(request: Request, outbox_id: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "integration_health", "write")
    outbox.retry_failed(db, user, outbox_id)
    flash(request, "Write-back queued again.")
    return RedirectResponse("/integration-health", status_code=303)
