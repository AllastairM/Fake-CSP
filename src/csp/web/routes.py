"""Pages: dashboard, customers and Customer 360 (CRM data), module shells, admin and audit.

CRM data is read through `request.app.state.crm` as the signed-in user's CRM
identity (services.portfolio). Nothing read from the CRM is stored in the CSP
database, apart from the CRM user directory used for matching and names.
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from ..db import get_db
from ..security import require
from ..services import portfolio
from ..services.modules import ACCOUNT_TABS, BY_KEY, MODULES
from .deps import current_user, render

router = APIRouter()


@router.get("/")
async def home(request: Request):
    user = current_user(request)
    summary = portfolio.dashboard(request.app.state.crm, user)
    upcoming = [m for m in MODULES if m.phase > 2]
    return render(request, "home.html", user, summary=summary, upcoming=upcoming)


@router.get("/accounts")
async def accounts_list(request: Request, q: str = "", cursor: str | None = None):
    user = current_user(request)
    require(get_db(), user, "crm_data")
    q = q.strip()[:100]
    if cursor is not None and not cursor.isdigit():
        cursor = None
    page = request.app.state.crm.list_accounts(portfolio.acting_for(user), q=q, cursor=cursor, limit=25)
    prev_cursor = None
    if cursor:
        prev = int(cursor) - 25
        prev_cursor = str(prev) if prev > 0 else ""
    return render(request, "accounts_list.html", user, page=page, q=q, cursor=cursor, prev_cursor=prev_cursor)


@router.get("/accounts/{account_id}")
async def account_detail(request: Request, account_id: str, tab: str = "overview"):
    user = current_user(request)
    db = get_db()
    require(db, user, "crm_data", record_id=account_id)
    keys = [t[0] for t in ACCOUNT_TABS]
    tab = tab if tab in keys else "overview"
    ctx = portfolio.account_view(request.app.state.crm, db, user, account_id, tab)
    return render(request, "account_detail.html", user, tab=tab, tabs=ACCOUNT_TABS, **ctx)


def _module_page(key: str):
    module = BY_KEY[key]

    async def page(request: Request):
        user = current_user(request)
        require(get_db(), user, module.permission)
        return render(request, "module.html", user, module=module)

    page.__name__ = f"module_{key}"
    return page


for _m in MODULES:
    if _m.empty:
        router.add_api_route(_m.path, _module_page(_m.key), methods=["GET"], name=f"module_{_m.key}")


@router.get("/admin")
async def admin_home(request: Request):
    user = current_user(request)
    db = get_db()
    require(db, user, "user_admin")
    s = request.app.state.settings
    config_rows = [
        ("Environment", s.env),
        ("Database", "In-memory (resets on restart)" if s.uses_mock_db else "MongoDB"),
        ("Sign-in", "Google OIDC" if s.auth_mode == "google" else "Development (synthetic users)"),
        ("Session idle timeout", f"{s.session_idle_minutes} minutes"),
        ("CRM mode", s.crm_mode),
        ("CRM base URL", s.crm_base_url or "—"),
        ("CRM service key", "set" if s.crm_service_key else "not set"),
        ("CRM assertion signing key", "set" if s.crm_assertion_key else "not set"),
        ("CRM event secret", "set" if s.crm_event_secret else "not set"),
        ("Seed on start", "yes" if s.seed_on_start else "no"),
        ("Log level", s.log_level),
    ]
    people = list(db.users.find().sort([("role", 1), ("name", 1)]))
    return render(request, "admin.html", user, people=people, config_rows=config_rows,
                  crm_status=request.app.state.crm.status(), seed=db.meta.find_one({"_id": "seed"}))


@router.get("/audit")
async def audit_log(request: Request):
    user = current_user(request)
    db = get_db()
    require(db, user, "audit")
    entries = list(db.audit_log.find().sort("at", -1).limit(200))
    return render(request, "audit.html", user, entries=entries)
