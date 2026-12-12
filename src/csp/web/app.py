"""FastAPI application: middleware, error handling, authentication and health check."""
from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .. import log, seed
from ..audit import audit
from ..config import Settings, load_settings
from ..crm_client import CrmClient, CrmForbidden, CrmNotLinked, CrmUnavailable, make_client
from ..db import connect, get_db, utcnow
from ..identity import link_crm_user
from ..security import CurrentUser, Forbidden
from ..services import Invalid
from .deps import CSRFError, LoginRequired, csrf_token, flash, form_data, maybe_user, render, safe_back, safe_next

NO_STORE_PREFIXES = ("/accounts", "/assignments", "/products", "/health", "/intelligence", "/revenue", "/playbooks", "/automation",
                     "/surveys", "/reports", "/admin", "/audit", "/api", "/integration", "/s/", "/demo", "/views",
                     "/tasks", "/success-plans")
NO_STORE_PATHS = ("/", "/readyz")  # the dashboard shows portfolio data (guide Phase 10)
TOKEN_PATHS = ("/s/",)  # survey links: the token in the path is a secret and never logged
logger = log.get_logger("web")


class BadRequest(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def create_app(settings: Settings | None = None, crm: CrmClient | None = None) -> FastAPI:
    settings = settings or load_settings()
    log.configure(settings.log_level)
    app = FastAPI(title="Fake-CSP", version="0.10.0", docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json")
    app.state.settings = settings
    app.state.crm = crm or make_client(settings)
    from ..services import intelligence
    intelligence.configure(settings.ai_provider)
    from ..services import survey_mail
    survey_mail.configure(settings)
    from .. import residency
    residency.configure(settings)
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="csp_session",
                       max_age=12 * 3600, same_site="lax", https_only=settings.is_production)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    db = connect(settings.mongodb_uri, settings.db_name)
    if settings.seed_on_start:
        seed.run(db)
    if settings.crm_mode == "fake":
        for capability in settings.fake_crm_csp_owns:
            app.state.crm.ownership[capability] = "csp"
        if settings.seed_on_start:
            bootstrap_fake_cache(db, app.state.crm, demo_activities=settings.demo_activities)
        if not settings.is_production:  # guide Phase 9: the sample customer app that proves in-app surveys
            from ..services import survey_inapp
            survey_inapp.ensure_demo_app(db, survey_mail.base_url())
    app.state.worker_stop = None
    if settings.worker_enabled:  # guide Phase 3: sync, events and write-backs in this process
        from ..integration import worker
        app.state.worker_stop = worker.start_background(db, app.state.crm)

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

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        return error_page(request, 403, "Access denied", exc.message)

    @app.exception_handler(CrmForbidden)
    async def _crm_forbidden(request: Request, exc: CrmForbidden):
        user = maybe_user(request)
        if user:  # record the refusal on the CSP side too (path only, no CRM data)
            audit(get_db(), user, "crm_denied", "crm", None, detail={"path": request.url.path[:200]})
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

    def _start_session(request: Request, user_doc: dict, method: str):
        # Re-match the verified email to a CRM user at every sign-in (ROLE_MAPPING section 2).
        user_doc = link_crm_user(get_db(), app.state.crm, user_doc)
        get_db().users.update_one({"_id": user_doc["_id"]}, {"$set": {"last_login_at": utcnow()}})
        request.session.clear()
        request.session.update({"uid": user_doc["_id"], "csrf": None})
        csrf_token(request)
        audit(get_db(), CurrentUser.from_doc(user_doc), "login", "user", user_doc["_id"], detail={"method": method})

    @app.get("/login")
    async def login(request: Request, next: str = "/"):
        users = []
        if settings.auth_mode == "dev":
            users = list(get_db().users.find({"active": True}).sort([("role", 1), ("name", 1)]))
        return render(request, "login.html", None, dev_users=users, next=safe_next(next))

    @app.post("/auth/dev")
    async def dev_login(request: Request):
        if settings.auth_mode != "dev" or settings.is_production:
            raise Forbidden("Development sign-in is disabled.")
        form = await form_data(request)
        user = get_db().users.find_one({"_id": form.get("user_id"), "active": True})
        if not user:
            raise BadRequest("Unknown or inactive user")
        _start_session(request, user, "dev")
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
        user = get_db().users.find_one({"email": email, "active": True})
        if not user:
            audit(get_db(), None, "login_denied", "user", None, detail={"reason": "not provisioned"})
            raise Forbidden("Your account is not provisioned in the CSP. Ask an administrator.")
        _start_session(request, user, "google")
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    async def logout(request: Request):
        await form_data(request)
        user = maybe_user(request)
        if user:
            audit(get_db(), user, "logout", "user", user.id)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.get("/healthz")
    async def healthz():
        """Liveness and database connectivity. No secrets, no record data."""
        try:
            get_db().command("ping")
            db_ok = True
        except Exception:  # noqa: BLE001 - any driver error means the database is not usable
            logger.exception("database ping failed", extra={"event": "healthz"})
            db_ok = False
        crm = app.state.crm.status()
        body = {"status": "ok" if db_ok else "degraded", "version": app.version, "env": settings.env,
                "database": {"ok": db_ok, "kind": "mock" if settings.uses_mock_db else "mongodb"},
                "crm": {"ok": crm.get("ok", False), "mode": crm.get("mode")}}
        return JSONResponse(body, status_code=200 if db_ok else 503)

    @app.get("/readyz")
    async def readyz():
        """Readiness for the load balancer and uptime checks (guide Phase 10): database, worker jobs, stuck
        queues and the residency check. Check names and pass or fail only."""
        from ..integration import monitoring
        result = monitoring.readiness(get_db(), utcnow(), worker_expected=settings.worker_expected)
        body = {"status": "ready" if result["ok"] else "not_ready", "version": app.version,
                "cell": settings.cell_region, "checks": [{"name": c["name"], "ok": c["ok"]} for c in result["checks"]]}
        return JSONResponse(body, status_code=200 if result["ok"] else 503)

    from . import (
        api,
        automation_routes,
        customer_routes,
        health_routes,
        integration_routes,
        intelligence_routes,
        playbook_routes,
        report_routes,
        revenue_routes,
        routes,
        survey_public,
        survey_routes,
    )
    app.include_router(customer_routes.router)
    app.include_router(health_routes.router)
    app.include_router(intelligence_routes.router)
    app.include_router(revenue_routes.router)
    app.include_router(playbook_routes.router)
    app.include_router(automation_routes.router)
    app.include_router(survey_routes.router)
    app.include_router(report_routes.router)
    app.include_router(survey_public.router)
    app.include_router(routes.router)
    app.include_router(api.router)
    app.include_router(integration_routes.router)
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
