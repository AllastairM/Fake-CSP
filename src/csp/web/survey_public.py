"""Public survey pages, the in-app survey API and the development sample app (guide Phase 9).

The response page is reached by a bearer link: the token in the path is the only secret, so there is no session,
no sign-in and no session CSRF token (an attacker who could forge the POST would need the token itself). These
pages never read or write the session, so they set no cookie, which also lets them work inside a third-party iframe
where browsers block cookies. Tokens never reach the request log (see `app.py`) and the pages send no referrer.

The in-app API is server-to-server: the customer-facing app signs each request with its Ed25519 key (registered by
CS Ops) and gets back either no survey or a one-time embed link. The embedded page may be framed only by that app's
origin (CSP ``frame-ancestors``).

V2: every public path names its tenant (`/t/<tenant id>/s/<token>`, `/api/inapp/v1/t/<tenant id>/survey`). The
tenant id only chooses which tenant database to look the token or app key up in; a token or key from another tenant
is simply not found there. The pre-tenancy paths serve the legacy tenant (CSP_LEGACY_TENANT) only, else 404.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..db import as_utc, utcnow
from ..services import Invalid, survey_inapp, survey_responses, surveys
from ..tenancy.provider import TenantUnavailable
from .deps import TEMPLATES, current_user, render, tdb

router = APIRouter()
BASE_CSP = "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; form-action 'self'"
CLOSED = {"expired": ("This survey has closed", "The link has expired. Thank you for your interest."),
          "responded": ("Already answered", "We have your response. Thank you for your feedback."),
          "cancelled": ("This survey is no longer open", "The link was withdrawn."),
          "full": ("This survey has closed", "It has received all the responses it was collecting. Thank you."),
          "missing": ("Survey not found", "This link is not valid. Check that you copied all of it."),
          "dismissed": ("No problem", "We won't ask again for now."),
          "thanks": ("Thank you", "")}


def page(request: Request, state: str, v: dict | None = None, *, token: str = "", embed: bool = False,
         preview: bool = False, frame: list[str] | None = None, error: str = "", answers: dict | None = None,
         dist: dict | None = None, thanks: str = "", back: str = "", status_code: int = 200):
    """Render the standalone respondent page without touching the session."""
    title, message = CLOSED.get(state, ("", ""))
    ctx = {"request": request, "state": state, "v": v, "token": token, "embed": embed, "preview": preview,
           "error": error, "answers": answers or {}, "title": title, "message": thanks or message, "dist": dist,
           "back": back, "anonymity": surveys.ANONYMITY,
           "expires": as_utc(dist["expires_at"]).strftime("%d %b %Y") if dist and dist.get("expires_at") else None}
    resp = TEMPLATES.TemplateResponse(request, "survey_public.html", ctx, status_code=status_code)
    ancestors = " ".join(frame) if frame else "'none'"
    resp.headers["Content-Security-Policy"] = f"{BASE_CSP}; frame-ancestors {ancestors}"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


def _frame(db, dist: dict | None, embed: bool) -> list[str] | None:
    return survey_inapp.frame_origins(db, dist) if embed and dist else None


def _answers_back(form: dict) -> dict:
    """What the respondent entered, to show again with an error (never stored)."""
    out = {}
    for k, v in form.items():
        if k.startswith("a_"):
            out[k[2:]] = v
    return out


def _public_db(request: Request, tenant_id: str | None):
    """The tenant database a public path serves, or None (answered as "not found", never which reason)."""
    try:
        return request.app.state.platform.context_for_background(tenant_id).db
    except TenantUnavailable:
        return None


def _legacy(request: Request) -> str | None:
    return request.app.state.settings.legacy_tenant_id


async def _form(request: Request) -> dict:
    form = await request.form()
    out: dict = {}
    for key in form.keys():
        values = form.getlist(key)
        out[key] = values if len(values) > 1 else values[0]
    return out


@router.get("/t/{tenant_id}/s/{token}")
async def respond_form(request: Request, tenant_id: str, token: str, embed: int = 0):
    db = _public_db(request, tenant_id)
    if db is None:
        return page(request, "missing", status_code=404)
    try:
        dist, v = survey_responses.open_link(db, token)
    except survey_responses.Closed as exc:
        return page(request, exc.state, embed=bool(embed), status_code=410)
    except LookupError:
        return page(request, "missing", status_code=404)
    return page(request, "form", v, token=token, embed=bool(embed), frame=_frame(db, dist, bool(embed)), dist=dist)


@router.post("/t/{tenant_id}/s/{token}")
async def respond_submit(request: Request, tenant_id: str, token: str, embed: int = 0):
    db = _public_db(request, tenant_id)
    if db is None:
        return page(request, "missing", status_code=404)
    form = await _form(request)
    try:
        resp = survey_responses.submit(db, token, form)
    except Invalid as exc:
        try:
            dist, v = survey_responses.open_link(db, token)
        except (survey_responses.Closed, LookupError):
            return page(request, "missing", status_code=404)
        return page(request, "form", v, token=token, embed=bool(embed), frame=_frame(db, dist, bool(embed)),
                    error=exc.message, answers=_answers_back(form), dist=dist, status_code=422)
    except survey_responses.Closed as exc:
        return page(request, exc.state, embed=bool(embed), status_code=410)
    except LookupError:
        return page(request, "missing", status_code=404)
    v = surveys.version_by_id(db, resp["version_id"]) or {}
    dist = db.survey_distributions.find_one({"_id": resp["distribution_id"]}) if resp.get("distribution_id") else None
    return page(request, "thanks", v, embed=bool(embed), thanks=v.get("thanks") or "Thank you for your feedback.",
                frame=_frame(db, dist, bool(embed)) if dist else None)


@router.post("/t/{tenant_id}/s/{token}/dismiss")
async def respond_dismiss(request: Request, tenant_id: str, token: str):
    db = _public_db(request, tenant_id)
    if db is None:
        return page(request, "missing", status_code=404)
    try:
        survey_responses.dismiss(db, token)
    except LookupError:
        return page(request, "missing", status_code=404)
    return page(request, "dismissed", embed=True)


@router.get("/s/{token}")
async def legacy_respond_form(request: Request, token: str, embed: int = 0):
    return await respond_form(request, _legacy(request), token, embed)


@router.post("/s/{token}")
async def legacy_respond_submit(request: Request, token: str, embed: int = 0):
    return await respond_submit(request, _legacy(request), token, embed)


@router.post("/s/{token}/dismiss")
async def legacy_respond_dismiss(request: Request, token: str):
    return await respond_dismiss(request, _legacy(request), token)


# ---- the in-app API -----------------------------------------------------------------------------------------

def handle_inapp(db, headers, body: bytes) -> tuple[int, dict]:
    try:
        app = survey_inapp.verify(db, headers.get("x-csp-app") or "", headers.get("x-csp-timestamp") or "",
                                  headers.get("x-csp-signature") or "", body)
    except survey_inapp.Unauthorized:
        return 401, {"detail": "Request not authenticated."}  # never say why: no oracle for key guessing
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return 400, {"detail": "The body must be JSON."}
    if not isinstance(payload, dict):
        return 400, {"detail": "The body must be a JSON object."}
    try:
        return 200, survey_inapp.request_survey(db, app, payload)
    except Invalid as exc:
        return 422, {"detail": exc.message}


@router.post("/api/inapp/v1/t/{tenant_id}/survey")
async def inapp_survey(request: Request, tenant_id: str):
    body = await request.body()
    if len(body) > 4096:
        return JSONResponse({"detail": "Request too large."}, status_code=413)
    db = _public_db(request, tenant_id)
    if db is None:  # same answer as a bad signature: the path is not an oracle for tenant ids
        return JSONResponse({"detail": "Request not authenticated."}, status_code=401,
                            headers={"Cache-Control": "no-store"})
    status, out = handle_inapp(db, request.headers, body)
    return JSONResponse(out, status_code=status, headers={"Cache-Control": "no-store"})


@router.post("/api/inapp/v1/survey")
async def legacy_inapp_survey(request: Request):
    return await inapp_survey(request, _legacy(request))


# ---- the development sample app -----------------------------------------------------------------------------

@router.get("/demo/customer-app")
async def demo_app(request: Request, contact: str = "", context: str = "dashboard_view"):
    """A pretend customer portal (fake CRM, not production): it signs a request to the in-app API exactly as a real
    app would, and embeds the survey it gets back. Signed in CSP users only, so it is not a public page."""
    settings = request.app.state.settings
    if settings.crm_mode != "fake" or settings.is_production:
        raise LookupError("demo")
    user = current_user(request)
    db = tdb(request)
    from ..services import survey_mail
    app = db.survey_apps.find_one({"demo": True}) or survey_inapp.ensure_demo_app(db, survey_mail.base_url())
    people = []
    for c in db.crm_contacts.find({"deleted": False}).sort("record.last_name", 1).limit(400):
        rec = c.get("record") or {}
        acc = next((a for a in rec.get("accounts") or []), None)
        if acc and (db.crm_accounts.find_one({"_id": acc["account_id"], "record.account_type": "Customer"},
                                             {"_id": 1})):
            people.append({"id": c["_id"], "account_id": acc["account_id"],
                           "label": f"{rec.get('first_name', '')} {rec.get('last_name', '')}".strip()})
    contexts = sorted({p["context"] for p in survey_inapp.placements(db, app["_id"])} | {"dashboard_view"})
    result, status, sent = None, None, None
    chosen = next((p for p in people if p["id"] == contact), None)
    if chosen:
        payload = {"account_id": chosen["account_id"], "contact_id": chosen["id"], "context": context}
        body, headers = survey_inapp.demo_signed(db, payload)
        status, result = handle_inapp(db, {k.lower(): v for k, v in headers.items()}, body.encode())
        sent = {"body": body, "headers": {k: (v[:16] + "…" if k == "X-CSP-Signature" else v) for k, v in headers.items()}}
    return render(request, "demo_customer_app.html", user, app=app, people=people, contact=contact, context=context,
                  contexts=contexts, result=result, status=status, sent=sent, now=utcnow())
