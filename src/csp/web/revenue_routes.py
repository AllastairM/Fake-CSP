"""Revenue module (guide Phase 7): ARR, GRR and NRR by period, the renewal dashboard, expansion signals and CSQLs,
and the revenue settings and period close.

Reading revenue needs `revenue` and the CRM's COMMERCIAL class; renewal assessments `renewal_assessment`; CSQLs
`csql`. Writes check the record-level rule in the service (CSMs their accounts, managers their team). Settings
and closing periods need `revenue_settings` (CS Ops). Every page shows only what the person's CRM grant shows.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from ..audit import audit
from ..security import can, require
from ..services import customers, expansion, renewals, revenue
from . import config_routes
from .customer_routes import _account_for_write, _grant
from .deps import current_user, flash, form_data, render, tdb

router = APIRouter()


def _products(db, grant) -> list[dict]:
    return customers.products_catalog(db, grant)


@router.get("/revenue")
async def revenue_home(request: Request, kind: str = "quarter", period: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "revenue")
    grant = _grant(request, user)
    denied = revenue.check_read(db, user, grant)
    data = None if denied else revenue.report(db, grant, kind, period or None)
    return render(request, "revenue.html", user, data=data, denied=denied, kinds=revenue.KINDS, tab="overview",
                  can_settings=can(user, "revenue_settings"), names=_people(db))


def _people(db) -> dict[str, str]:
    out = {u["_id"]: u["name"] for u in db.users.find({}, {"name": 1})}
    out["unassigned"] = "No CSM assigned"
    return out


@router.get("/revenue/renewals")
async def revenue_renewals(request: Request, risk: str = "", window: str = "", owner: str = "", assessed: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "renewal_assessment")
    grant = _grant(request, user)
    cfg = revenue.settings(db)
    data = renewals.dashboard(db, grant, cfg["renewal_horizon_days"], risk, window, owner, assessed)
    if data["denied"]:
        audit(db, user, "permission_denied", "renewal", None, detail={"action": "read"})
    return render(request, "revenue_renewals.html", user, data=data, tab="renewals", risks=renewals.RISKS,
                  windows=["Overdue", *(n for _, n in renewals.WINDOWS)], owners=renewals.owners(db),
                  f={"risk": risk, "window": window, "owner": owner, "assessed": assessed},
                  commercial=grant.commercial, can_settings=can(user, "revenue_settings"))


@router.get("/revenue/expansion")
async def revenue_expansion(request: Request, status: str = "open"):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "csql")
    grant = _grant(request, user)
    rows = expansion.visible_csqls(db, user, grant, status=status) or []
    every = expansion.visible_csqls(db, user, grant) or []
    names = {d["_id"]: d["record"].get("display_name") for d in db.crm_accounts.find(
        {"_id": {"$in": sorted({r["account_id"] for r in every})}}, {"record.display_name": 1})}
    return render(request, "revenue_expansion.html", user, rows=rows, summary=expansion.summary(every),
                  signals=expansion.signals(db, grant), status=status, statuses=expansion.STATUSES, names=names,
                  people=_people(db), types=expansion.TYPES, tab="expansion", commercial=grant.commercial,
                  can_settings=can(user, "revenue_settings"))


@router.get("/revenue/settings")
async def revenue_settings_page(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "revenue_settings")
    return render(request, "revenue_settings.html", user, settings=revenue.settings(db), tab="settings",
                  segment_fields=revenue.SEGMENT_FIELDS, components=expansion.COMPONENTS,
                  periods=revenue.periods_admin(db), can_edit=can(user, "revenue_settings", "write"),
                  can_settings=True, state=db.revenue_state.find_one({"_id": "default"}))


@router.post("/revenue/settings")
async def revenue_settings_save(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "revenue_settings", "write")
    config_routes._home(request)  # settings change only in the home region (CSP-D-113)
    req = form.get("required_components")
    form["required_components"] = req if isinstance(req, list) else [req] if req else []
    before = revenue.settings(db)["version"]
    saved = revenue.save_settings(db, user, form, tuple(expansion.COMPONENTS),
                                  config_routes.preview_grant(request, user))
    revenue.refresh(db)
    if saved["version"] != before:
        config_routes._deliver(request)
    flash(request, "Revenue settings saved.", "success")
    return RedirectResponse("/revenue/settings", status_code=303)


@router.post("/revenue/periods/{kind}/{period}/close")
async def revenue_close(request: Request, kind: str, period: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    if kind not in revenue.KINDS:
        raise LookupError(kind)
    out = revenue.close(db, kind, period, user, ignore_grace=True)
    flash(request, f"{revenue.label(kind, period)} is closed and frozen ({out['snapshots']} snapshots). Later CRM "
                   "corrections to it appear as flagged adjustments in the next open period.", "success")
    return RedirectResponse("/revenue/settings", status_code=303)


# ---- account actions --------------------------------------------------------------------------------

def _back(account_id: str, anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/accounts/{account_id}?tab=revenue{anchor}", status_code=303)


@router.post("/accounts/{account_id}/renewals/{renewal_id}/assessment")
async def assess(request: Request, account_id: str, renewal_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "renewal_assessment", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    renewals.save(db, user, grant, account, renewal_id, form)
    flash(request, "Renewal assessment saved. The CRM renewal itself is unchanged.", "success")
    return _back(account_id, f"#ren-{renewal_id}")


@router.post("/accounts/{account_id}/signals/dismiss")
async def dismiss_signal(request: Request, account_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "csql", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    expansion.dismiss_signal(db, user, grant, account, form.get("key", ""), form.get("reason", ""))
    flash(request, "Signal dismissed.", "success")
    return RedirectResponse(form.get("next") if form.get("next") == "/revenue/expansion"
                            else f"/accounts/{account_id}?tab=revenue", status_code=303)


@router.get("/accounts/{account_id}/csqls/new")
async def csql_new(request: Request, account_id: str, signal: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "csql", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    sig = next((s for s in expansion.signals(db, grant, [account_id]) if s["key"] == signal), None)
    return render(request, "csql_form.html", user, account=account, csql=None, signal=sig,
                  products=_products(db, grant), types=expansion.TYPES, components=expansion.COMPONENTS,
                  levels=expansion.LEVELS, check=None, editable=True, people=_people(db))


@router.post("/accounts/{account_id}/csqls")
async def csql_create(request: Request, account_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "csql", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    form["product_ids"] = _list(form.get("product_ids"))
    doc = expansion.create(db, user, grant, account, form, {p["id"] for p in _products(db, grant)})
    flash(request, "CSQL saved as a draft. Submit it when it is qualified.", "success")
    return RedirectResponse(f"/accounts/{account_id}/csqls/{doc['_id']}", status_code=303)


def _list(value) -> list[str]:
    return value if isinstance(value, list) else [value] if value else []


@router.get("/accounts/{account_id}/csqls/{csql_id}")
async def csql_detail(request: Request, account_id: str, csql_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "csql", record_id=account_id)
    grant = _grant(request, user)
    rows = [r for r in expansion.visible_csqls(db, user, grant, account_id) or [] if r["_id"] == csql_id]
    if not rows:
        raise LookupError(csql_id)
    from .customer_routes import load_account
    account, _ = load_account(request, user, grant, account_id)
    from ..services.assignments import may_write
    csql = rows[0]
    editable = csql["status"] == "draft" and may_write(db, user, "csql", account)
    return render(request, "csql_form.html", user, account=account, csql=csql, signal=None,
                  products=_products(db, grant), types=expansion.TYPES, components=expansion.COMPONENTS,
                  levels=expansion.LEVELS, check=expansion.qualification(db, csql), editable=editable,
                  can_act=may_write(db, user, "csql", account), people=_people(db),
                  outbox=db.crm_outbox.find_one({"_id": (csql.get("submission") or {}).get("outbox_id")}))


@router.post("/accounts/{account_id}/csqls/{csql_id}")
async def csql_update(request: Request, account_id: str, csql_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "csql", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    form["product_ids"] = _list(form.get("product_ids"))
    expansion.update(db, user, grant, account, csql_id, form, {p["id"] for p in _products(db, grant)})
    flash(request, "CSQL saved.", "success")
    return RedirectResponse(f"/accounts/{account_id}/csqls/{csql_id}", status_code=303)


@router.post("/accounts/{account_id}/csqls/{csql_id}/{action}")
async def csql_action(request: Request, account_id: str, csql_id: str, action: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "csql", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    if action == "submit":
        expansion.submit(db, user, grant, account, csql_id)
        flash(request, "CSQL submitted. The CRM creates one Expansion opportunity for it; its stage shows here.",
              "success")
    elif action == "withdraw":
        expansion.withdraw(db, user, grant, account, csql_id, form.get("reason", ""))
        flash(request, "CSQL withdrawn.", "success")
    elif action == "resend":
        expansion.resend(db, user, grant, account, csql_id)
        flash(request, "CSQL sent again with the same key, so the CRM still creates at most one opportunity.",
              "success")
    else:
        raise LookupError(action)
    return RedirectResponse(f"/accounts/{account_id}/csqls/{csql_id}", status_code=303)
