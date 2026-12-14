"""Customers, Customer 360, CSM assignment and products (guide Phase 4).

Pages read the CSP's synced CRM cache through the person's CRM access grant
(`csp.access`, `services.customers`). A stale account is refreshed live from the CRM
as the person, so the CRM's own scope and redaction still decide. Every write checks
the CSP role, the grant and the record-level rule in the service, not the template.
"""
from __future__ import annotations

from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse

from .. import access
from ..audit import audit
from ..crm_client import CrmForbidden, CrmNotFound, CrmNotLinked, CrmUnavailable
from ..db import get_db, utcnow
from ..security import CurrentUser, Forbidden, can, require, write_scope
from ..services import Invalid, assignments, customers, engagement, timeline
from ..services.modules import ACCOUNT_TABS
from ..services.portfolio import acting_for
from .deps import current_user, flash, form_data, render

router = APIRouter()


def _grant(request: Request, user: CurrentUser) -> access.Grant:
    grant = access.grant_for(get_db(), request.app.state.crm, user)
    if grant.reason == "not_linked":
        raise CrmNotLinked("Your CSP account is not linked to a CRM user, so CRM data cannot be shown.")
    if grant.reason == "crm_denied":
        raise CrmForbidden("The CRM does not recognise this user.")
    return grant


def load_account(request: Request, user: CurrentUser, grant: access.Grant, account_id: str) -> tuple[dict, dict]:
    """(account, freshness). Cached when fresh; otherwise read live from the CRM as the person.
    Raises LookupError (404) when the grant or the CRM hides the account."""
    db = get_db()
    if not grant.sees(account_id):
        raise LookupError(account_id)
    cached = customers.get_account(db, grant, account_id)
    fresh = customers.freshness(db, "account", (cached or {}).get("_synced_at"))
    if cached and not fresh["stale"]:
        return cached, fresh
    try:
        live = request.app.state.crm.get_account(acting_for(user), account_id)
    except CrmNotFound:
        access.expire(db, [user.crm_user_id])  # the CRM says no: the grant is out of date
        audit(db, user, "crm_denied", "account", account_id)
        raise LookupError(account_id) from None
    except CrmUnavailable:
        if cached is None:
            raise
        return cached, {**fresh, "warning": "The CRM cannot be reached, so this is the last synced copy."}
    live.setdefault("redacted_fields", [])
    return live, {**fresh, "live": True, "as_of": utcnow(), "stale": False,
                  "note": None if cached else "Not synced into the CSP yet; read live from the CRM."}


def _account_for_write(request: Request, user: CurrentUser, account_id: str) -> tuple[access.Grant, dict]:
    grant = _grant(request, user)
    account, _ = load_account(request, user, grant, account_id)
    return grant, account


# ---- dashboard -------------------------------------------------------------------------------

@router.get("/")
async def home(request: Request):
    from ..services.modules import MODULES
    user = current_user(request)
    db = get_db()
    upcoming = [m for m in MODULES if m.phase > 4]
    summary: dict
    try:
        grant = access.grant_for(db, request.app.state.crm, user)
    except CrmUnavailable as exc:
        grant, summary = None, {"error": exc.message}
    if grant is not None:
        if grant.reason == "not_linked":
            summary = {"error": "Your CSP account is not linked to a CRM user, so CRM data cannot be shown."}
        elif grant.reason == "crm_denied":
            summary = {"error": "The CRM does not recognise this user, so no customer data can be shown."}
        elif not customers.cache_ready(db):
            summary = {"error": "CRM data has not been synced into the CSP yet."}
        else:
            from ..services import reports, saved_views
            f, view = saved_views.filters_for(db, user, "dashboard", request.query_params)
            summary = customers.portfolio(db, grant)
            summary["fresh"] = customers.freshness(db, "account")
            summary["m"] = reports.dashboard(db, user, grant, f)
            extra = {"f": f, "view": view, "options": reports.filter_options(db, grant),
                     "views": saved_views.visible(db, user, "dashboard"), "fparams": reports.to_params(f),
                     "qs": urlencode(reports.to_params(f)), "can_save": can(user, "saved_view", "write"),
                     "may_share": saved_views.may_share(user)}
            return render(request, "home.html", user, summary=summary, upcoming=upcoming, **extra)
    return render(request, "home.html", user, summary=summary, upcoming=upcoming)


# ---- customers list --------------------------------------------------------------------------

LIST_FILTERS = ("type", "lifecycle", "industry", "region", "data_region", "health", "csm", "team", "level")


@router.get("/accounts")
async def accounts_list(request: Request, q: str = "", sort: str = "name", page: int = 1, unassigned: str = ""):
    user = current_user(request)
    db = get_db()
    require(db, user, "crm_data")
    grant = _grant(request, user)
    filters = {k: (request.query_params.get(k) or "")[:100] for k in LIST_FILTERS}
    if unassigned:
        filters["unassigned"] = "1"
    result = customers.search(db, grant, q, filters, sort, page)
    base_qs = urlencode([(k, v) for k, v in request.query_params.multi_items() if k != "page" and v])
    owner = assignments.ownership(db, request.app.state.crm)
    can_bulk = write_scope(user, "csm_assignment") is not None and owner == "csp" and bool(user.crm_user_id)
    return render(request, "accounts_list.html", user, result=result, q=q.strip()[:100], filters=filters,
                  unassigned=bool(unassigned), options=customers.filter_options(db, grant),
                  people=assignments.names(db), csms=assignments.candidates(db), teams=assignments.teams(db),
                  bulk_people=assignments.candidates(db, user) if can_bulk else [], can_bulk=can_bulk,
                  fresh=customers.freshness(db, "account"), ready=customers.cache_ready(db),
                  commercial=grant.commercial, owner=owner, base_qs=base_qs, sort=result.get("sort", "name"))


# ---- Customer 360 ----------------------------------------------------------------------------

def health_models_version(db, cur: dict) -> dict | None:
    from ..services.health_models import version
    return version(db, cur["model_id"], cur["model_version"])


def _parse_day(value: str) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@router.get("/accounts/{account_id}")
async def account_detail(request: Request, account_id: str, tab: str = "overview", kind: list[str] = Query([]),
                         source: str = "", start: str = "", end: str = ""):
    user = current_user(request)
    db = get_db()
    require(db, user, "crm_data", record_id=account_id)
    crm = request.app.state.crm
    grant = _grant(request, user)
    account, fresh = load_account(request, user, grant, account_id)
    customers.attach_health(db, [account])
    tab = tab if tab in {t[0] for t in ACCOUNT_TABS} else "overview"
    owner = assignments.ownership(db, crm)
    assignment = assignments.get(db, account_id)
    ctx: dict = {
        "account": account, "fresh": fresh, "tab": tab, "tabs": ACCOUNT_TABS, "owner": owner,
        "assignment": assignment, "names": assignments.names(db), "crm_people": {u["_id"]: u["name"] for u in
                                                                                   db.crm_users.find({}, {"name": 1})},
        "tree": customers.hierarchy(db, grant, account), "commercial": grant.commercial,
    }
    can_assign = (write_scope(user, "csm_assignment") is not None and owner == "csp" and bool(user.crm_user_id)
                  and assignments.may_write(db, user, "csm_assignment", account))
    ctx["can_assign"] = can_assign
    if tab == "overview":
        ctx["usage"] = customers.one(db, grant, "usage_summary", account_id)
        ctx["support"] = customers.one(db, grant, "support_summary", account_id)
        ctx["renewals"] = customers.records(db, grant, "renewal", account_id, sort="record.renewal_date")
        ctx["onboarding"] = customers.records(db, grant, "onboarding_project", account_id)
        ctx["history"] = assignments.history(db, account_id, limit=10)
        ctx["rollup"] = customers.rollup(grant, account, ctx["tree"]["children"]) if ctx["tree"]["children"] else None
        if can_assign:
            ctx["people"], ctx["teams"] = assignments.candidates(db, user), assignments.teams(db)
        ctx["usage_fresh"] = customers.freshness(db, "usage_summary", (ctx["usage"] or {}).get("_synced_at"))
    elif tab == "contacts":
        ctx["contacts"] = customers.contacts(db, grant, account_id)
        ctx["contacts_fresh"] = customers.freshness(db, "contact")
        ctx["can_relate"] = assignments.may_write(db, user, "contact_relationship", account)
        ctx["rel_roles"], ctx["rel_statuses"] = engagement.RELATIONSHIP_ROLES, engagement.RELATIONSHIP_STATUSES
    elif tab == "products":
        ctx["subscriptions"] = customers.records(db, grant, "subscription", account_id, sort="record.end_date")
        ctx["usage"] = customers.one(db, grant, "usage_summary", account_id)
        ctx["subs_fresh"] = customers.freshness(db, "subscription")
        ctx["usage_fresh"] = customers.freshness(db, "usage_summary", (ctx["usage"] or {}).get("_synced_at"))
    elif tab == "revenue":
        ctx["renewals"] = customers.records(db, grant, "renewal", account_id, sort="record.renewal_date")
        ctx["contracts"] = customers.records(db, grant, "contract", account_id, sort="record.start_date")
        ctx["movements"] = customers.records(db, grant, "arr_movement", account_id, sort="record.date")
        ctx["subscriptions"] = customers.records(db, grant, "subscription", account_id, sort="record.end_date")
        ctx["rev_fresh"] = customers.freshness(db, "renewal")
        from ..services import expansion, renewals, revenue  # guide Phase 7
        ctx["rev_figures"] = revenue.account_view(db, grant, account_id) if can(user, "revenue") else None
        ctx["assessments"] = renewals.for_account(db, user, grant, account)
        ctx["can_assess"] = assignments.may_write(db, user, "renewal_assessment", account)
        ctx["assess_owners"], ctx["risks"], ctx["sentiments"] = renewals.owners(db), renewals.RISKS, renewals.SENTIMENTS
        ctx["csqls"] = expansion.visible_csqls(db, user, grant, account_id)
        ctx["can_csql"] = assignments.may_write(db, user, "csql", account)
        ctx["signals"] = expansion.signals(db, grant, [account_id]) if can(user, "csql") else []
        ctx["eligible_csql"] = ((db.crm_accounts.find_one({"_id": account_id}) or {}).get("record") or {}).get(
            "account_type") == "Customer"
        ctx["csql_types"] = expansion.TYPES
    elif tab == "timeline":
        kinds = {k for k in kind if k in timeline.KINDS}
        ctx["feed"] = timeline.build(db, grant, account, kinds or None, source.upper() or None,
                                     _parse_day(start), _parse_day(end))
        ctx["kinds"], ctx["sel_kinds"], ctx["source"] = timeline.KINDS, kinds, source.upper()
        ctx["start"], ctx["end"] = start[:10], end[:10]
        ctx["can_log"] = assignments.may_write(db, user, "cs_activity", account)
        ctx["activity_types"] = engagement.ACTIVITY_TYPES
    elif tab == "health":
        from ..services import health, health_alerts
        ctx["hcur"] = health.current(db, account_id)
        ctx["hscore"] = health.explain(health.latest(db, account_id), grant)
        ctx["hhistory"] = list(reversed(health.history(db, account_id, 90)))
        ver = health_models_version(db, ctx["hcur"]) if ctx["hcur"] else None
        ctx["hchart"] = health.chart(ctx["hhistory"], (ver or {}).get("spec", {}).get("thresholds"))
        ctx["hlegacy"] = health.legacy(db, account_id, 30)
        ctx["halerts"] = health_alerts.for_account(db, account_id, 10)
        ctx["health_owner"] = health.ownership(db, crm, capability="health")
        ctx["can_recalc"] = assignments.may_write(db, user, "health_recalculate", account)
        ctx["can_override"] = assignments.may_write(db, user, "health_override", account)
        ctx["health_statuses"] = health.STATUSES
        ctx["hsignal_labels"] = {k: v.label for k, v in health.SIGNALS.items()}
        ctx["eligible"] = health.eligible(db.crm_accounts.find_one({"_id": account_id}))
    elif tab == "intelligence":
        from ..audit import audit
        from ..services import intelligence
        ctx["intel_denied"] = not can(user, "intelligence")
        if ctx["intel_denied"]:  # support and sales: the role has no intelligence access (ROLE_MAPPING)
            audit(db, user, "permission_denied", "intelligence", account_id, detail={"action": "read"})
        ctx["intel_eligible"] = intelligence.eligible(db.crm_accounts.find_one({"_id": account_id}))
        ctx["intel"] = (intelligence.view(db, grant, user, account)
                        if ctx["intel_eligible"] and not ctx["intel_denied"] else None)
    elif tab == "playbooks":  # guide Phase 8
        from . import playbook_routes
        ctx["pb_denied"] = not can(user, "playbook_execution")
        if not ctx["pb_denied"]:
            ctx.update(playbook_routes.playbooks_tab(db, user, grant, account))
    elif tab == "surveys":  # guide Phase 9
        from . import survey_routes
        ctx["sv_denied"] = not can(user, "survey_response")
        if ctx["sv_denied"]:
            audit(db, user, "permission_denied", "survey_response", account_id, detail={"action": "read"})
        else:
            ctx.update(survey_routes.surveys_tab(db, user, grant, account))
    elif tab == "success-plans":
        from . import playbook_routes
        ctx["plan_denied"] = not can(user, "success_plan")
        if not ctx["plan_denied"]:
            ctx.update(playbook_routes.success_plan_tab(db, crm, user, grant, account))
    return render(request, "account_detail.html", user, **ctx)


@router.post("/accounts/{account_id}/assignment")
async def change_assignment(request: Request, account_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = get_db()
    require(db, user, "csm_assignment", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    assignments.change(db, request.app.state.crm, user, grant, account, form.get("primary_csm_id"),
                       form.get("backup_csm_id"), form.get("cs_team_id"), form.get("reason", ""))
    flash(request, "Assignment saved. CRM access follows when the CRM confirms the projection.", "success")
    return RedirectResponse(f"/accounts/{account_id}", status_code=303)


@router.post("/accounts/{account_id}/assignment/children")
async def assign_children(request: Request, account_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = get_db()
    require(db, user, "csm_assignment", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    current = assignments.get(db, account_id) or {}
    if not current.get("primary_csm_id"):
        raise Invalid("Assign this account first, then apply its assignment to its child sites.")
    children = customers.hierarchy(db, grant, account)["children"]
    results = assignments.bulk_change(db, request.app.state.crm, user, grant, children, current.get("primary_csm_id"),
                                      current.get("backup_csm_id"), current.get("cs_team_id"),
                                      form.get("reason", ""))
    _flash_results(request, results)
    return RedirectResponse(f"/accounts/{account_id}", status_code=303)


def _flash_results(request: Request, results: list[dict]) -> None:
    ok = [r for r in results if r["ok"]]
    bad = [r for r in results if not r["ok"]]
    if ok:
        flash(request, f"Reassigned {len(ok)} account{'s' if len(ok) != 1 else ''}. CRM access follows when the CRM "
                       "confirms each projection.", "success")
    for r in bad[:10]:
        flash(request, f"{r['name']}: {r['message']}", "error")
    if len(bad) > 10:
        flash(request, f"…and {len(bad) - 10} more not changed.", "error")


@router.post("/accounts/assign")
async def bulk_assign(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = get_db()
    require(db, user, "csm_assignment", "write")
    grant = _grant(request, user)
    ids = form.get("account_ids") or []
    ids = list(dict.fromkeys([ids] if isinstance(ids, str) else ids))
    if not ids:
        raise Invalid("Select at least one account.")
    if len(ids) > assignments.MAX_BULK:
        raise Invalid(f"Reassign at most {assignments.MAX_BULK} accounts at a time.")
    found, results = [], []
    for aid in ids:
        acc = customers.get_account(db, grant, aid)
        if acc is None:  # hidden by the grant, or not synced: the same answer either way
            results.append({"account_id": aid, "name": aid, "ok": False, "message": "Not found"})
        else:
            found.append(acc)
    if found:
        results += assignments.bulk_change(db, request.app.state.crm, user, grant, found, form.get("primary_csm_id"),
                                           form.get("backup_csm_id"), form.get("cs_team_id"), form.get("reason", ""))
    _flash_results(request, results)
    return RedirectResponse(form.get("back") if str(form.get("back", "")).startswith("/accounts") else "/accounts",
                            status_code=303)


@router.post("/accounts/{account_id}/contacts/{contact_id}/relationship")
async def set_relationship(request: Request, account_id: str, contact_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = get_db()
    require(db, user, "contact_relationship", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    contact = next((c for c in customers.contacts(db, grant, account_id) or [] if c["id"] == contact_id), None)
    roles = form.get("roles") or []
    engagement.set_relationship(db, user, grant, account, contact, [roles] if isinstance(roles, str) else roles,
                                form.get("relationship_status", ""), form.get("last_engagement_on"))
    flash(request, "Relationship context saved.", "success")
    return RedirectResponse(f"/accounts/{account_id}?tab=contacts", status_code=303)


@router.post("/accounts/{account_id}/activities")
async def log_activity(request: Request, account_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = get_db()
    require(db, user, "cs_activity", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    engagement.add_activity(db, user, grant, account, form.get("type", ""), form.get("subject", ""),
                            form.get("body", ""), form.get("occurred_on"))
    flash(request, "Activity logged.", "success")
    return RedirectResponse(f"/accounts/{account_id}?tab=timeline", status_code=303)


# ---- assignment management -------------------------------------------------------------------

@router.get("/assignments")
async def assignments_page(request: Request):
    user = current_user(request)
    db = get_db()
    require(db, user, "csm_assignment")
    grant = _grant(request, user)
    owner = assignments.ownership(db, request.app.state.crm)
    return render(request, "assignments.html", user, owner=owner, workload=assignments.workload(db, grant),
                  diffs=assignments.differences(db, grant), recent=assignments.recent_changes(db, grant),
                  names=assignments.names(db), crm_people={u["_id"]: u["name"] for u in db.crm_users.find({}, {"name": 1})},
                  can_import=write_scope(user, "csm_assignment") == "all",
                  last_import=db.audit_log.find_one({"action": "csm_assignment_import"}, sort=[("at", -1)]),
                  teams=assignments.teams(db), fresh=customers.freshness(db, "account"))


@router.post("/assignments/import")
async def import_assignments(request: Request):
    await form_data(request)
    user = current_user(request)
    db = get_db()
    require(db, user, "csm_assignment", "write")
    if write_scope(user, "csm_assignment") != "all":
        raise Forbidden("Only CS leaders and CS Ops can import assignments for every account.")
    crm = request.app.state.crm
    counts = assignments.import_from_crm(db, crm, user, assignments.ownership(db, crm))
    flash(request, "Import finished: " + ", ".join(f"{v} {k}" for k, v in counts.items()) + ".", "success")
    return RedirectResponse("/assignments", status_code=303)


# ---- products --------------------------------------------------------------------------------

@router.get("/products")
async def products_page(request: Request):
    user = current_user(request)
    db = get_db()
    require(db, user, "crm_data")
    grant = _grant(request, user)
    return render(request, "products.html", user, products=customers.products_catalog(db, grant),
                  subs_visible=grant.object_scope("subscription") != "none",
                  fresh=customers.freshness(db, "product"))


@router.get("/products/{product_id}")
async def product_detail(request: Request, product_id: str):
    user = current_user(request)
    db = get_db()
    require(db, user, "crm_data")
    grant = _grant(request, user)
    product = customers.record_of(grant, "product", db.crm_products.find_one({"_id": product_id}))
    if product is None:
        raise LookupError(product_id)
    return render(request, "product_detail.html", user, product=product,
                  rows=customers.product_accounts(db, grant, product_id), commercial=grant.commercial,
                  fresh=customers.freshness(db, "subscription"), days_until=customers.days_until)
