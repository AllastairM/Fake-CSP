"""Request helpers: current user and tenant, session timeout, CSRF, flash messages, rendering.

V2 request pipeline (architecture §6): the session holds the platform user (`uid`) and the active tenant (`tid`).
Every request re-validates both against the control plane (person active, membership active, tenant active and
served by this cell) before it opens the tenant's database; the tenant id in the session is only a hint. Routes
reach the database and the CRM only through `tdb(request)` and `tcrm(request)`.
"""
from __future__ import annotations

import secrets
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.templating import Jinja2Templates

from ..db import as_utc, utcnow
from ..security import ROLES, CurrentUser, can
from ..services.modules import MODULES
from ..services.portfolio import health_label
from ..tenancy.context import TenantContext
from ..tenancy.provider import TenantUnavailable

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


class LoginRequired(Exception):
    pass


class TenantRequired(Exception):
    """Signed in, but no active tenant this person may enter is selected: go to the tenant chooser."""


class CSRFError(Exception):
    pass


def money(value, digits: int = 0) -> str:
    if value is None:
        return "—"
    value = round(value, digits) + 0.0  # -0.0 (a zero loss shown negated) and -0.3 at 0 digits are $0
    if value < 0:
        return f"−${-value:,.{digits}f}"
    return f"${value:,.{digits}f}"


def pct(value, digits: int = 1) -> str:
    """A ratio as a percentage. None is shown as "Not applicable" (no starting cohort), never 0% or 100%."""
    if value is None:
        return "Not applicable"
    return f"{value * 100:.{digits}f}%"


TEMPLATES.env.filters.update(money=money, pct=pct)
TEMPLATES.env.globals.update(ROLES=ROLES, MODULES=MODULES, health_label=health_label)


def current_user(request: Request) -> CurrentUser:
    cached = getattr(request.state, "user", None)
    if cached is not None:
        return cached
    uid = request.session.get("uid")
    if not uid:
        raise LoginRequired()
    settings = request.app.state.settings
    last = request.session.get("last_seen")
    now = utcnow().timestamp()
    if last and now - last > settings.session_idle_minutes * 60:
        request.session.clear()
        raise LoginRequired()
    platform = request.app.state.platform
    person = platform.control.platform_user(uid)
    if not person or person.get("status") != "active":
        request.session.clear()
        raise LoginRequired()
    request.session["last_seen"] = now
    tid = request.session.get("tid")
    try:
        if not tid:
            raise TenantUnavailable("no tenant chosen")
        ctx = platform.context_for_user(tid, uid)
        m = platform.control.membership(tid, uid)
        doc = ctx.db.users.find_one({"_id": m["tenant_user_id"]})
        if not doc or not doc.get("active"):
            raise TenantUnavailable("tenant user inactive")
    except TenantUnavailable:
        # Membership ended, tenant suspended or not served here, or none chosen yet: choose again, or sign in again
        # when there is nowhere left to go.
        request.session.pop("tid", None)
        if not platform.user_tenants(uid):
            request.session.clear()
            raise LoginRequired() from None
        raise TenantRequired() from None
    # The membership is authoritative for role and administrator (CSP-D-114, CSP-D-117).
    user = CurrentUser.from_doc({**doc, "role": ctx.tenant_role, "is_admin": ctx.is_admin})
    request.state.tenant = ctx
    request.state.user = user
    return user


def tenant(request: Request) -> TenantContext:
    """The validated tenant context of a signed-in request."""
    ctx = getattr(request.state, "tenant", None)
    if ctx is None:
        current_user(request)
        ctx = request.state.tenant
    return ctx


def tdb(request: Request):
    """The active tenant's database for this cell's region."""
    return tenant(request).db


def tcrm(request: Request):
    """The active tenant's CRM connection."""
    return tenant(request).crm


def maybe_user(request: Request) -> CurrentUser | None:
    try:
        return current_user(request)
    except (LoginRequired, TenantRequired):
        return None


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        request.session["csrf"] = tok
    return tok


async def form_data(request: Request) -> dict:
    """Parse a POSTed form and verify its CSRF token."""
    form = await request.form()
    expected = request.session.get("csrf")
    if not expected or not secrets.compare_digest(str(form.get("csrf_token", "")), expected):
        raise CSRFError()
    out: dict = {}
    for key in form.keys():
        values = form.getlist(key)
        out[key] = values if len(values) > 1 else values[0]
    out.pop("csrf_token", None)
    return out


def flash(request: Request, message: str, kind: str = "info") -> None:
    msgs = request.session.get("flash", [])
    msgs.append({"message": message, "kind": kind})
    request.session["flash"] = msgs


def safe_back(request: Request, fallback: str = "/") -> str:
    ref = request.headers.get("referer")
    if ref:
        parsed = urlparse(ref)
        if parsed.netloc == request.url.netloc and parsed.path.startswith("/"):
            return parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return fallback


def safe_next(value: str | None) -> str:
    """Only allow same-site relative redirects."""
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/"


def render(request: Request, template: str, user: CurrentUser | None = None, status_code: int = 200, **ctx):
    tz = ZoneInfo(user.timezone if user else request.app.state.settings.default_timezone)
    tctx = getattr(request.state, "tenant", None) if user else None

    def fdt(value, fmt: str = "%d %b %Y %H:%M") -> str:
        if value is None:
            return "—"
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return value
        return as_utc(value).astimezone(tz).strftime(fmt)

    def fdate(value) -> str:
        if not value:
            return "—"
        if isinstance(value, datetime):
            return as_utc(value).astimezone(tz).strftime("%d %b %Y")
        if isinstance(value, date):
            return value.strftime("%d %b %Y")
        try:
            return date.fromisoformat(str(value)[:10]).strftime("%d %b %Y")
        except ValueError:
            return str(value)

    base = {
        "request": request, "user": user, "csrf": csrf_token(request), "fdt": fdt, "fdate": fdate,
        "can": (lambda obj, action="read": can(user, obj, action)) if user else (lambda *a: False),
        "flashes": request.session.pop("flash", []), "settings": request.app.state.settings,
        "crm_mode": tctx.crm.mode if tctx else None, "today": date.today().isoformat(),
        "tenant": tctx, "tenant_count": _tenant_count(request, user), "can_config": _can_config(user),
    }
    base.update(ctx)
    return TEMPLATES.TemplateResponse(request, template, base, status_code=status_code)


def _can_config(user: CurrentUser | None) -> bool:
    """Whether the shell links to the Configuration Studio: the person may read some configuration type."""
    if user is None:
        return False
    from ..config_studio import registry
    return any(can(user, t.permission) for t in registry.all_types() if t.studio)


def _tenant_count(request: Request, user: CurrentUser | None) -> int:
    """How many tenants the signed-in person may enter here (the shell shows a switcher when more than one)."""
    if user is None:
        return 0
    uid = request.session.get("uid")
    return len(request.app.state.platform.user_tenants(uid)) if uid else 0
