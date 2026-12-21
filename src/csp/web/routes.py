"""Pages: module shells for later phases, admin and audit.

The dashboard, customers, Customer 360, assignments and products are in
`customer_routes.py` (guide Phase 4).
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from ..security import require
from ..services.modules import BY_KEY, MODULES
from ..tenancy import secrets as secret_store
from .deps import current_user, render, tcrm, tdb

router = APIRouter()


def _module_page(key: str):
    module = BY_KEY[key]

    async def page(request: Request):
        user = current_user(request)
        require(tdb(request), user, module.permission)
        return render(request, "module.html", user, module=module)

    page.__name__ = f"module_{key}"
    return page


for _m in MODULES:
    if _m.empty:
        router.add_api_route(_m.path, _module_page(_m.key), methods=["GET"], name=f"module_{_m.key}")


@router.get("/admin")
async def admin_home(request: Request):
    user = current_user(request)
    db = tdb(request)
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
        ("Platform email sender", {"outbox": "Outbox: kept in the CSP, nothing is sent (no provider approved)",
                                   "gmail": "Gmail, the platform's internal provider (approved)"}.get(
            s.email_sender, f"SMTP via {s.smtp_host} (approved provider)")),
        ("Secret store", secret_store.kind()),
        ("Seed on start", "yes" if s.seed_on_start else "no"),
        ("Log level", s.log_level),
    ]
    people = list(db.users.find().sort([("role", 1), ("name", 1)]))
    return render(request, "admin.html", user, people=people, config_rows=config_rows,
                  crm_status=tcrm(request).status(), seed=db.meta.find_one({"_id": "seed"}))


@router.get("/audit")
async def audit_log(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "audit")
    entries = list(db.audit_log.find().sort("at", -1).limit(200))
    return render(request, "audit.html", user, entries=entries)
