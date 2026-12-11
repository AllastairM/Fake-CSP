"""Request helpers: current user, session timeout, CSRF, flash messages, rendering."""
from __future__ import annotations

import secrets
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.templating import Jinja2Templates

from ..db import as_utc, get_db, utcnow
from ..security import ROLES, CurrentUser, can
from ..services.modules import MODULES
from ..services.portfolio import health_label

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


class LoginRequired(Exception):
    pass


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
    uid = request.session.get("uid")
    if not uid:
        raise LoginRequired()
    settings = request.app.state.settings
    last = request.session.get("last_seen")
    now = utcnow().timestamp()
    if last and now - last > settings.session_idle_minutes * 60:
        request.session.clear()
        raise LoginRequired()
    request.session["last_seen"] = now
    doc = get_db().users.find_one({"_id": uid})
    if not doc or not doc.get("active"):
        request.session.clear()
        raise LoginRequired()
    return CurrentUser.from_doc(doc)


def maybe_user(request: Request) -> CurrentUser | None:
    try:
        return current_user(request)
    except LoginRequired:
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
        "crm_mode": request.app.state.crm.mode, "today": date.today().isoformat(),
    }
    base.update(ctx)
    return TEMPLATES.TemplateResponse(request, template, base, status_code=status_code)
