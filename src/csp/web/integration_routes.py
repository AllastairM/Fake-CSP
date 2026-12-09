"""CRM event receiver and the Integration health page (guide Phase 3).

`POST /integrations/crm/events` is called by the CRM, not a browser: it has no
session, so it is authenticated by its HMAC signature alone and takes no CSRF token.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from ..db import get_db
from ..integration import inbox, outbox, receiver, status, worker
from ..security import require
from .deps import current_user, flash, form_data, render

router = APIRouter()


@router.post("/integrations/crm/events", include_in_schema=False)
async def crm_events(request: Request):
    body = await request.body()
    code, payload = receiver.receive(get_db(), request.app.state.settings, request.headers, body)
    return JSONResponse(payload, status_code=code)


@router.get("/integration-health")
async def integration_health(request: Request):
    user = current_user(request)
    db = get_db()
    require(db, user, "integration_health")
    s = request.app.state.settings
    return render(request, "integration_health.html", user, info=status.overview(db, request.app.state.crm),
                  jobs=worker.JOBS, worker_enabled=s.worker_enabled, receiver_ready=bool(s.crm_event_secret))


@router.post("/integration-health/jobs/{name}")
async def run_job_now(request: Request, name: str):
    await form_data(request)
    user = current_user(request)
    db = get_db()
    require(db, user, "integration_health", "write")
    if name not in worker.JOBS:
        raise LookupError(name)
    from ..audit import audit
    audit(db, user, "integration_job_run", "job", name)
    job = worker.run_job(db, request.app.state.crm, name, force=True)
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
    db = get_db()
    require(db, user, "integration_health", "write")
    inbox.retry_dead_letter(db, user, event_id)
    flash(request, "Event queued again.")
    return RedirectResponse("/integration-health", status_code=303)


@router.post("/integration-health/outbox/{outbox_id}/retry")
async def retry_writeback(request: Request, outbox_id: str):
    await form_data(request)
    user = current_user(request)
    db = get_db()
    require(db, user, "integration_health", "write")
    outbox.retry_failed(db, user, outbox_id)
    flash(request, "Write-back queued again.")
    return RedirectResponse("/integration-health", status_code=303)
