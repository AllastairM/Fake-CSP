"""FastAPI application: middleware, error handling, authentication and health check."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .. import seed
from ..audit import audit
from ..config import Settings, load_settings
from ..crm_client import CrmClient, CrmForbidden, CrmNotLinked, CrmUnavailable, make_client
from ..db import connect, get_db
from ..security import CurrentUser, Forbidden
from .deps import CSRFError, LoginRequired, csrf_token, flash, form_data, maybe_user, render, safe_back, safe_next

NO_STORE_PREFIXES = ("/accounts", "/admin", "/audit", "/api")


class BadRequest(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def create_app(settings: Settings | None = None, crm: CrmClient | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(title="Fake-CSP", version="0.1.0", docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json")
    app.state.settings = settings
    app.state.crm = crm or make_client(settings)
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="csp_session",
                       max_age=12 * 3600, same_site="lax", https_only=settings.is_production)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    db = connect(settings.mongodb_uri, settings.db_name)
    if settings.seed_on_start:
        seed.run(db)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy",
                                    "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
        if settings.is_production:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        else:
            response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")  # keep demos out of search engines
        if request.url.path.startswith(NO_STORE_PREFIXES):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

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
        get_db().command("ping")
        return {"status": "ok", "database": "mock" if settings.uses_mock_db else "mongodb",
                "crm_mode": app.state.crm.mode}

    from . import api, routes
    app.include_router(routes.router)
    app.include_router(api.router)
    return app


def get_app() -> FastAPI:  # uvicorn --factory csp.web.app:get_app
    return create_app()
