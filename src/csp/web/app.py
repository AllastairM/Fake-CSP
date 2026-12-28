"""FastAPI application: middleware, error handling, authentication and health check."""
from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .. import log
from ..audit import audit
from ..config import Settings, load_settings
from ..crm_client import CrmClient, CrmForbidden, CrmNotLinked, CrmUnavailable
from ..db import utcnow
from ..identity import link_crm_user
from ..security import CurrentUser, Forbidden
from ..services import Invalid
from ..services.data_management import Conflict
from ..tenancy.platform import Platform
from ..tenancy.provider import TenantUnavailable
from . import api_auth, data_api, data_routes
from .deps import (
    CSRFError,
    LoginRequired,
    TenantRequired,
    csrf_token,
    flash,
    form_data,
    maybe_user,
    render,
    safe_back,
    safe_next,
)

NO_STORE_PREFIXES = ("/tenants", "/t/", "/accounts", "/assignments", "/products", "/health", "/intelligence", "/revenue", "/playbooks", "/automation",
                     "/surveys", "/reports", "/admin", "/audit", "/api", "/integration", "/s/", "/demo", "/views",
                     "/tasks", "/success-plans", "/data")
NO_STORE_PATHS = ("/", "/readyz")  # the dashboard shows portfolio data (guide Phase 10)
TOKEN_PATHS = ("/s/", "/t/")  # survey links (/s/<token>, /t/<tenant>/s/<token>): the token is a secret  # survey links: the token in the path is a secret and never logged
logger = log.get_logger("web")


class BadRequest(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def create_app(settings: Settings | None = None, platform: Platform | None = None) -> FastAPI:
    """`platform`: tests pass one built on their own mock client; otherwise it is built from the settings."""
    settings = settings or load_settings()
    log.configure(settings.log_level)
    app = FastAPI(title="Fake-CSP", version="0.10.0", docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json")
    app.state.settings = settings
    app.state.platform = platform = platform or Platform.from_settings(settings)
    app.state.default_tenant_id = None  # development only: the tenant dev sign-in enters by default
    from ..services import intelligence
    intelligence.configure(settings.ai_provider)
    from ..services import integrations, survey_mail
    from ..tenancy import secrets as secret_store
    survey_mail.configure(settings)
    secret_store.configure(settings)
    integrations.configure(settings)
    from .. import residency
    residency.configure(settings)
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="csp_session",
                       max_age=12 * 3600, same_site="lax", https_only=settings.is_production)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    if settings.seed_on_start:  # development: synthetic tenants on the fake (or local live) CRM; never production
        from ..tenancy import dev
        with dev.seed_lock(platform):  # one process seeds at a time; the others then find it done (CSP-D-187)
            ids = dev.ensure_dev_tenants(platform, settings)
            app.state.default_tenant_id = ids[0]
            for tid in ids:
                ctx = platform.context_for_background(tid)
                if ctx.crm.mode == "fake":
                    bootstrap_fake_cache(ctx.db, ctx.crm, demo_activities=settings.demo_activities)
                    if not settings.is_production:  # guide Phase 9: the sample app that proves in-app surveys
                        from ..services import survey_inapp
                        survey_inapp.ensure_demo_app(ctx.db, survey_mail.base_url())
    app.state.worker_stop = None
    if settings.worker_enabled:  # guide Phase 3: sync, events and write-backs in this process, for every tenant
        from ..integration import worker
        app.state.worker_stop = worker.start_background(platform)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Request-Id"] = log.REQUEST_ID.get() or ""
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # An in-app survey sets its own frame-ancestors (only the approved app's origin); everything else is unframeable.
        if "frame-ancestors" not in response.headers.get("Content-Security-Policy", ""):
            response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer" if request.url.path.startswith(TOKEN_PATHS)
                                    else "same-origin")
        response.headers.setdefault("Content-Security-Policy",
                                    "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
                                    "frame-ancestors 'none'")
        if settings.is_production:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        else:
            response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")  # keep demos out of search engines
        if request.url.path.startswith(NO_STORE_PREFIXES) or request.url.path in NO_STORE_PATHS:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # Every API call made with a key is audited once its status is known (V2 Phase 11, CSP-D-192).
    @app.middleware("http")
    async def api_call_audit(request: Request, call_next):
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        holder: dict = {}
        token = api_auth.CALL.set(holder)
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            api_auth.CALL.reset(token)
            try:
                api_auth.audit_api_call(request, holder, status)
            except Exception:  # an audit failure is logged, never turned into a second error for the caller
                logger.exception("api_call_audit_failed")

    # Registered last, so it runs first: every log line and audit entry of the request carries its id.
    @app.middleware("http")
    async def request_context(request: Request, call_next):
        token = log.REQUEST_ID.set(log.new_request_id(request.headers.get("x-request-id")))
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            if not request.url.path.startswith("/static"):
                path = request.url.path
                if path.startswith(TOKEN_PATHS):
                    path = "/s/[token]" + ("/dismiss" if path.endswith("/dismiss") else "")
                logger.info("request", extra={"method": request.method, "path": path[:200],
                                              "status": status,
                                              "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                                              "user_id": request.session.get("uid") if "session" in request.scope
                                              else None})
            log.REQUEST_ID.reset(token)

    # ---- error handling ---------------------------------------------------------
    def wants_json(request: Request) -> bool:
        return request.url.path.startswith("/api/")

    def error_page(request: Request, status: int, title: str, message: str):
        if wants_json(request):
            return JSONResponse({"detail": message}, status_code=status)
        return render(request, "error.html", maybe_user(request), status_code=status, title=title, message=message)

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, exc: LoginRequired):
        if wants_json(request):
            return JSONResponse({"detail": "Authentication required"}, status_code=401)
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)

    @app.exception_handler(TenantRequired)
    async def _tenant_required(request: Request, exc: TenantRequired):
        if wants_json(request):
            return JSONResponse({"detail": "Choose a workspace first"}, status_code=403)
        return RedirectResponse("/tenants", status_code=303)

    @app.exception_handler(TenantUnavailable)
    async def _tenant_unavailable(request: Request, exc: TenantUnavailable):
        return error_page(request, 404, "Not found", "That record does not exist.")  # never say which tenant

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        return error_page(request, 403, "Access denied", exc.message)

    @app.exception_handler(CrmForbidden)
    async def _crm_forbidden(request: Request, exc: CrmForbidden):
        user = maybe_user(request)
        if user:  # record the refusal on the CSP side too (path only, no CRM data)
            audit(request.state.tenant.db, user, "crm_denied", "crm", None, detail={"path": request.url.path[:200]})
        return error_page(request, 403, "Access denied by the CRM", exc.message)

    @app.exception_handler(CrmNotLinked)
    async def _crm_not_linked(request: Request, exc: CrmNotLinked):
        return error_page(request, 403, "No CRM identity", exc.message)

    @app.exception_handler(CrmUnavailable)
    async def _crm_down(request: Request, exc: CrmUnavailable):
        return error_page(request, 503, "CRM unavailable", exc.message)

    @app.exception_handler(LookupError)
    async def _missing(request: Request, exc: LookupError):
        return error_page(request, 404, "Not found", "That record does not exist.")

    @app.exception_handler(api_auth.KeyInvalid)
    async def _key_invalid(request: Request, exc: api_auth.KeyInvalid):
        return JSONResponse({"detail": "Invalid or revoked API key"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(Conflict)
    async def _conflict(request: Request, exc: Conflict):
        if wants_json(request):
            return data_api.conflict_response(exc)
        flash(request, exc.message, "error")
        return RedirectResponse(safe_back(request), status_code=303)

    @app.exception_handler(Invalid)
    async def _invalid(request: Request, exc: Invalid):
        if wants_json(request):
            return JSONResponse({"detail": exc.message}, status_code=422)
        flash(request, exc.message, "error")
        return RedirectResponse(safe_back(request), status_code=303)

    @app.exception_handler(BadRequest)
    async def _bad(request: Request, exc: BadRequest):
        if wants_json(request):
            return JSONResponse({"detail": exc.message}, status_code=400)
        flash(request, exc.message, "error")
        return RedirectResponse(safe_back(request), status_code=303)

    @app.exception_handler(CSRFError)
    async def _csrf(request: Request, exc: CSRFError):
        if wants_json(request):
            return JSONResponse({"detail": "Missing or expired CSRF token (X-CSRF-Token header)"}, status_code=403)
        flash(request, "Your form expired. Please try again.", "error")
        return RedirectResponse(safe_back(request), status_code=303)

    # ---- authentication -----------------------------------------------------------
    oauth = None
    if settings.auth_mode == "google":
        from authlib.integrations.starlette_client import OAuth
        oauth = OAuth()
        oauth.register("google", client_id=settings.google_client_id, client_secret=settings.google_client_secret,
                       server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
                       client_kwargs={"scope": "openid email profile"})

    def _enter(request: Request, person: dict, tenant_id: str | None, method: str):
        """Start a fresh session for `person` and, if given, enter `tenant_id` (membership re-checked)."""
        request.session.clear()  # nothing from a previous person or tenant survives
        request.session.update({"uid": person["_id"], "csrf": None})
        csrf_token(request)
        platform.control.db.platform_users.update_one({"_id": person["_id"]}, {"$set": {"last_login_at": utcnow()}})
        platform.control.audit(person["_id"], "login", None, {"method": method})
        if tenant_id:
            try:
                _enter_tenant(request, person["_id"], tenant_id, method)
            except TenantUnavailable:
                request.session.clear()  # no half-entered session: the person is not signed in at all
                raise

    def _enter_tenant(request: Request, platform_user_id: str, tenant_id: str, method: str):
        ctx = platform.context_for_user(tenant_id, platform_user_id)  # raises TenantUnavailable / NotAMember
        m = platform.control.membership(tenant_id, platform_user_id)
        user_doc = ctx.db.users.find_one({"_id": m["tenant_user_id"], "active": True})
        if not user_doc:
            raise TenantUnavailable("no tenant user")
        # Re-match the verified email to a CRM user of this tenant's CRM at every entry (ROLE_MAPPING section 2).
        user_doc = link_crm_user(ctx.db, ctx.crm, user_doc)
        ctx.db.users.update_one({"_id": user_doc["_id"]}, {"$set": {"last_login_at": utcnow()}})
        request.session["tid"] = tenant_id
        user = CurrentUser.from_doc({**user_doc, "role": ctx.tenant_role, "is_admin": ctx.is_admin})
        audit(ctx.db, user, "login", "user", user_doc["_id"], detail={"method": method})

    def _land(request: Request, person: dict, method: str, next_url: str = "/"):
        """After sign-in: enter the only tenant, or choose among several."""
        choices = platform.user_tenants(person["_id"])
        if len(choices) == 1:
            _enter_tenant(request, person["_id"], choices[0]["tenant"]["_id"], method)
            return RedirectResponse(safe_next(next_url), status_code=303)
        return RedirectResponse("/tenants", status_code=303)

    @app.get("/login")
    async def login(request: Request, next: str = "/"):
        users = []
        if settings.auth_mode == "dev" and app.state.default_tenant_id:
            try:
                ctx = platform.context_for_background(app.state.default_tenant_id)
                users = list(ctx.db.users.find({"active": True}).sort([("role", 1), ("name", 1)]))
            except TenantUnavailable:
                users = []
        return render(request, "login.html", None, dev_users=users, next=safe_next(next))

    @app.post("/auth/dev")
    async def dev_login(request: Request):
        """Development only: sign in as a member of a tenant (default: the development default tenant)."""
        if settings.auth_mode != "dev" or settings.is_production:
            raise Forbidden("Development sign-in is disabled.")
        form = await form_data(request)
        tenant_id = form.get("tenant_id") or app.state.default_tenant_id
        m = platform.control.db.tenant_memberships.find_one({"tenant_id": tenant_id, "status": "active",
                                                              "tenant_user_id": form.get("user_id")})
        person = platform.control.platform_user(m["platform_user_id"]) if m else None
        if not person or person.get("status") != "active":
            raise BadRequest("Unknown or inactive user")
        try:
            _enter(request, person, tenant_id, "dev")
        except TenantUnavailable:
            raise BadRequest("Unknown or inactive user") from None
        return RedirectResponse(safe_next(form.get("next")), status_code=303)

    @app.get("/auth/google")
    async def google_login(request: Request):
        if oauth is None:
            raise Forbidden("Google sign-in is not configured.")
        return await oauth.google.authorize_redirect(request, str(request.url_for("google_callback")))

    @app.get("/auth/callback", name="google_callback")
    async def google_callback(request: Request):
        if oauth is None:
            raise Forbidden("Google sign-in is not configured.")
        token = await oauth.google.authorize_access_token(request)
        info = token.get("userinfo") or {}
        email = (info.get("email") or "").lower()
        if not info.get("email_verified"):
            raise Forbidden("Your Google email address is not verified.")
        if settings.google_allowed_domain and info.get("hd") != settings.google_allowed_domain:
            raise Forbidden("Sign in with your company Google Workspace account.")
        person = platform.control.platform_user_by_email(email)
        if not person or person.get("status") != "active" or not platform.user_tenants(person["_id"]):
            platform.control.audit(None, "login_denied", None, {"reason": "not provisioned"})
            raise Forbidden("Your account is not provisioned in the CSP. Ask an administrator.")
        _enter(request, person, None, "google")
        return _land(request, person, "google")

    @app.get("/tenants")
    async def tenants_page(request: Request):
        """Choose the workspace to enter (V2 PRD §8: deliberate switching)."""
        uid = request.session.get("uid")
        person = platform.control.platform_user(uid)
        if not person or person.get("status") != "active":
            raise LoginRequired()
        choices = platform.user_tenants(uid)
        user = maybe_user(request)
        return render(request, "tenants.html", user, choices=choices, person=person,
                      active=request.session.get("tid") if user else None)

    @app.post("/tenants/switch")
    async def switch_tenant(request: Request):
        """Enter another tenant: the session is replaced, so nothing tenant-specific (CSRF token, flash messages,
        cached authorization) carries over, and the membership is checked again."""
        form = await form_data(request)
        uid = request.session.get("uid")
        person = platform.control.platform_user(uid)
        if not person or person.get("status") != "active":
            raise LoginRequired()
        target = form.get("tenant_id")
        allowed = {c["tenant"]["_id"] for c in platform.user_tenants(uid)}
        if target not in allowed:
            platform.control.audit(uid, "tenant_switch_denied", None, {})
            raise Forbidden("You cannot enter that workspace.")
        previous = request.session.get("tid")
        _enter(request, person, target, "switch")
        platform.control.audit(uid, "tenant_switch", target, {"from": previous})
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    async def logout(request: Request):
        await form_data(request)
        user = maybe_user(request)
        if user:
            audit(request.state.tenant.db, user, "logout", "user", user.id)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.get("/healthz")
    async def healthz():
        """Liveness and control-plane connectivity. No secrets, no record data, no tenant names."""
        try:
            platform.control.db.command("ping")
            db_ok = True
        except Exception:  # noqa: BLE001 - any driver error means the database is not usable
            logger.exception("database ping failed", extra={"event": "healthz"})
            db_ok = False
        crm = None
        if db_ok:  # every served tenant's CRM connection; status only, never which tenant
            statuses = [ctx.crm.status() for ctx in platform.background_contexts()]
            if statuses:
                modes = {s.get("mode") for s in statuses}
                crm = {"ok": all(s.get("ok", False) for s in statuses),
                       "mode": modes.pop() if len(modes) == 1 else "mixed"}
        body = {"status": "ok" if db_ok else "degraded", "version": app.version, "env": settings.env,
                "database": {"ok": db_ok, "kind": "mock" if settings.uses_mock_db else "mongodb"},
                "crm": crm, "tenants": len(platform.served_tenants()) if db_ok else None}
        return JSONResponse(body, status_code=200 if db_ok else 503)

    @app.get("/readyz")
    async def readyz():
        """Readiness for the load balancer and uptime checks (guide Phase 10): each check must pass for every tenant
        this cell serves. Check names and pass or fail only; never which tenant."""
        from ..integration import monitoring
        checks: dict[str, bool] = {}
        for ctx in platform.background_contexts():
            result = monitoring.readiness(ctx.db, utcnow(), worker_expected=settings.worker_expected)
            for c in result["checks"]:
                checks[c["name"]] = checks.get(c["name"], True) and c["ok"]
        ok = all(checks.values())
        body = {"status": "ready" if ok else "not_ready", "version": app.version, "cell": settings.cell_region,
                "checks": [{"name": n, "ok": v} for n, v in checks.items()]}
        return JSONResponse(body, status_code=200 if ok else 503)

    from . import (
        api,
        automation_routes,
        config_routes,
        customer_routes,
        dashboard_routes,
        health_routes,
        integration_routes,
        intelligence_routes,
        playbook_routes,
        prompt_routes,
        report_routes,
        revenue_routes,
        routes,
        survey_public,
        survey_routes,
        tenant_integration_routes,
    )
    app.include_router(customer_routes.router)
    app.include_router(health_routes.router)
    app.include_router(intelligence_routes.router)
    app.include_router(revenue_routes.router)
    app.include_router(playbook_routes.router)
    app.include_router(automation_routes.router)
    app.include_router(survey_routes.router)
    app.include_router(report_routes.router)
    app.include_router(dashboard_routes.router)
    app.include_router(prompt_routes.router)
    app.include_router(config_routes.router)
    app.include_router(survey_public.router)
    app.include_router(routes.router)
    app.include_router(api.router)
    app.include_router(data_api.router)  # after api.router: its /{object} routes never shadow the older endpoints
    app.include_router(data_routes.router)
    app.include_router(integration_routes.router)
    app.include_router(tenant_integration_routes.router)
    return app


def bootstrap_fake_cache(db, crm: CrmClient, demo_activities: bool = False) -> None:
    """Development with the fake CRM: fill the cache from the fixture once and import assignments,
    so pages have data without running the worker. Never used with CRM_MODE=http."""
    from ..integration import sync
    from ..services import assignments, customers, demo, health, intelligence
    if not customers.cache_ready(db):
        sync.sync_all(db, crm, "startup")
        assignments.import_from_crm(db, crm, None, assignments.ownership(db, crm))
    if demo_activities:
        demo.add_activities(db)
    if not db.health_current.count_documents({}):  # first scores, so the health pages have data
        health.run_daily(db, crm)
    if not db.intelligence_current.count_documents({}):  # first insights, so the intelligence pages have data
        intelligence.run_daily(db)
    if not db.revenue_snapshots.count_documents({}):  # first snapshots and closed periods for the revenue pages
        from ..services import revenue
        revenue.run(db)


def get_app() -> FastAPI:  # uvicorn --factory csp.web.app:get_app
    return create_app()
