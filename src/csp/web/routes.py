"""Phase 1 pages: home, accounts (read from the CRM), account 360 shell, admin and audit.

CRM data is fetched through `request.app.state.crm` as the signed-in user's
CRM identity. Nothing read from the CRM is stored in the CSP database.
"""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Request

from ..crm_client import CrmError
from ..db import get_db
from ..security import require
from .deps import current_user, render

router = APIRouter()

# CSP features that arrive in later phases; shown as placeholders so the shape of the product is visible.
ROADMAP = [
    {"phase": 3, "title": "Live CRM sync", "body": "Change events and nightly reconciliation from the CRM service API."},
    {"phase": 4, "title": "CSP health score", "body": "The CSP computes and owns health, then writes it back to the CRM."},
    {"phase": 4, "title": "Success plans", "body": "Objectives, measures and evidence per account, owned by the CSP."},
    {"phase": 4, "title": "Playbooks and risk plays", "body": "Triggered plays with tasks, owners and escalation."},
    {"phase": 4, "title": "CSM cockpit", "body": "Portfolio, renewals at risk and today's work in one view."},
]

ACCOUNT_TABS = [
    ("overview", "Overview"),
    ("health", "Health"),
    ("success-plan", "Success plan"),
    ("playbooks", "Playbooks"),
    ("timeline", "Timeline"),
]


@router.get("/")
async def home(request: Request):
    user = current_user(request)
    crm = request.app.state.crm
    portfolio, crm_error = None, None
    try:
        page = crm.list_accounts(user.crm_user_id, limit=200)
        items = page["items"]
        statuses = Counter((a.get("health") or {}).get("status", "Not scored") for a in items)
        portfolio = {"total": page.get("total", len(items)), "statuses": statuses,
                     "red": [a for a in items if (a.get("health") or {}).get("status") == "Red"][:8]}
    except CrmError as exc:  # not linked, refused or unavailable: the page still renders
        crm_error = exc.message
    return render(request, "home.html", user, portfolio=portfolio, crm_error=crm_error, roadmap=ROADMAP)


@router.get("/accounts")
async def accounts_list(request: Request, q: str = "", cursor: str | None = None):
    user = current_user(request)
    require(get_db(), user, "account")
    q = q.strip()[:100]
    if cursor is not None and not cursor.isdigit():
        cursor = None
    page = request.app.state.crm.list_accounts(user.crm_user_id, q=q, cursor=cursor, limit=25)
    prev_cursor = None
    if cursor:
        prev = int(cursor) - 25
        prev_cursor = str(prev) if prev > 0 else ""
    return render(request, "accounts_list.html", user, page=page, q=q, cursor=cursor, prev_cursor=prev_cursor)


@router.get("/accounts/{account_id}")
async def account_detail(request: Request, account_id: str, tab: str = "overview"):
    user = current_user(request)
    require(get_db(), user, "account", record_id=account_id)
    crm = request.app.state.crm
    account = crm.get_account(user.crm_user_id, account_id)
    tabs = dict(ACCOUNT_TABS)
    tab = tab if tab in tabs else "overview"
    ctx: dict = {"account": account, "tab": tab, "tabs": ACCOUNT_TABS}
    if tab == "overview":
        ctx.update(contacts=crm.list_contacts(user.crm_user_id, account_id),
                   renewals=crm.list_renewals(user.crm_user_id, account_id),
                   subscriptions=crm.list_subscriptions(user.crm_user_id, account_id),
                   people={u["id"]: u["name"] for u in crm.list_users(user.crm_user_id)})
        if account.get("parent_id"):
            try:
                ctx["parent"] = crm.get_account(user.crm_user_id, account["parent_id"])
            except CrmError:
                ctx["parent"] = None
    return render(request, "account_detail.html", user, **ctx)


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
        ("CRM service token", "set" if s.crm_service_token else "not set"),
        ("CRM event secret", "set" if s.crm_event_secret else "not set"),
        ("Seed on start", "yes" if s.seed_on_start else "no"),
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
