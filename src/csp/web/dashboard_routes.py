"""Dashboard Builder pages (V2 guide Phase 4; V2 PRD §5.6): list, view, build, share, duplicate, archive, restore,
version history, defaults and per-widget export.

Opening a dashboard needs `dashboard` read and the right to see it (owner, or its shared audience); every widget is
then computed as the person viewing it, with their own CRM grant (`services/dashboards.render`). Changes are made in
the tenant's home region only and each saved version is copied to the other regions (`fanout`), as for every
lifecycle configuration (CSP-D-131).
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from ..audit import audit
from ..config_studio import fanout, lifecycle
from ..config_studio.lifecycle import ConfigInvalid
from ..crm_client import CrmForbidden, CrmNotLinked, CrmUnavailable
from ..security import ROLES, Forbidden, can
from ..services import Invalid, dashboards, exporting, metrics, reports
from .customer_routes import _grant
from .deps import current_user, flash, form_data, render, tdb, tenant

router = APIRouter()


def _home(request: Request) -> None:
    ctx = tenant(request)
    if not ctx.is_home:
        raise Invalid(f"Dashboards are changed in the tenant's home region ({ctx.home_region}). This region shows "
                      "the versions saved there.")


def _deliver(request: Request) -> None:
    out = fanout.deliver(request.app.state.platform, tenant(request).tenant_id)
    if out["failed"]:
        flash(request, "Saved here. It has not reached every region yet; it will be sent again shortly.", "warning")


def _regions(request: Request) -> tuple[str, ...]:
    t = request.app.state.platform.control.tenant(tenant(request).tenant_id) or {}
    return tuple(sorted(t.get("regions") or {}))


def _back(did: str, edit: bool = False) -> RedirectResponse:
    return RedirectResponse(f"/dashboards/{did}" + ("/edit" if edit else ""), status_code=303)


def _issues(exc: ConfigInvalid) -> str:
    return exc.message + " " + " ".join(e["message"] for e in exc.errors[:3] if e["message"] != exc.message)


def _maybe_grant(request: Request, user):
    try:
        return _grant(request, user)
    except (CrmNotLinked, CrmForbidden, CrmUnavailable):
        return None


@router.get("/dashboards")
async def dashboards_home(request: Request):
    user = current_user(request)
    db = tdb(request)
    lists = dashboards.listing(db, user)
    default_id, why = dashboards.default_for(db, user)
    return render(request, "dashboards.html", user, lists=lists, starters=dashboards.STARTERS,
                  default_id=default_id, default_why=why, can_create=can(user, "dashboard", "write"),
                  home=tenant(request).is_home, home_region=tenant(request).home_region,
                  owners={d["owner_id"]: dashboards.owner_name(db, d["owner_id"]) for v in lists.values() for d in v})


@router.get("/dashboards/default")
async def dashboards_default(request: Request):
    user = current_user(request)
    did, _ = dashboards.default_for(tdb(request), user)
    return RedirectResponse(f"/dashboards/{did}" if did else "/dashboards", status_code=303)


@router.post("/dashboards")
async def dashboards_create(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _home(request)
    did = dashboards.create(db, user, str(form.get("name") or ""), starter=str(form.get("starter") or ""),
                            copy_of=str(form.get("copy_of") or ""))
    _deliver(request)
    flash(request, "Dashboard created. Add widgets, then share it if you want to.", "success")
    return _back(did, edit=True)


@router.get("/dashboards/{did}")
async def dashboard_view(request: Request, did: str):
    user = current_user(request)
    db = tdb(request)
    d = dashboards.get(db, user, did)
    grant = _grant(request, user)
    results = dashboards.render(db, user, grant, d, regions=_regions(request))
    for r in results:  # drill-down links for grouped rows, as the person may follow them
        for row in (r["data"] or {}).get("rows") or []:
            if row.get("filter") and r["status"] == "ok":
                row["link"] = dashboards.drill_link(user, r["metric"], d["filters"], r["options"], row["filter"])
    default_id, _ = dashboards.default_for(db, user)
    return render(request, "dashboard.html", user, d=d, results=results, owner=dashboards.owner_name(db, d["owner_id"]),
                  is_default=default_id == did, options=reports.filter_options(db, grant),
                  commercial=grant.commercial, home=tenant(request).is_home)


def _edit_context(request: Request, user, db, d: dict, field_errors: dict | None = None) -> dict:
    grant = _maybe_grant(request, user)
    options = reports.filter_options(db, grant) if grant is not None else None
    hist = lifecycle.history(db, d["key"], limit=30)
    by_family: dict[str, list] = {}
    for m in metrics.available(user):
        by_family.setdefault(metrics.FAMILIES[m.family], []).append(m)
    return {"d": d, "catalog": by_family, "visualisations": dashboards.VISUALISATIONS, "sizes": dashboards.SIZES,
            "option_values": metrics.OPTION_VALUES, "option_labels": metrics.OPTION_LABELS,
            "dim_label": metrics.dimension_label, "segment_label": (options or {}).get("segment_label", "Segment"),
            "metric_by_id": metrics.BY_ID, "options": options, "roles": ROLES,
            "teams": [(t["_id"], t["name"]) for t in db.cs_teams.find({}, {"name": 1}).sort("name", 1)],
            "may_share": can(user, "dashboard_library", "write"), "hist": hist, "home": tenant(request).is_home,
            "home_region": tenant(request).home_region, "field_errors": field_errors or {},
            "max_widgets": dashboards.MAX_WIDGETS}


@router.get("/dashboards/{did}/edit")
async def dashboard_edit(request: Request, did: str):
    user = current_user(request)
    db = tdb(request)
    d = dashboards.get(db, user, did)
    if not d["can_edit"]:
        audit(db, user, "permission_denied", "dashboard", d["key"], detail={"action": "write"})
        raise Forbidden()
    return render(request, "dashboard_edit.html", user, **_edit_context(request, user, db, d))


async def _change(request: Request, did: str, change, note: str, ok: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    _home(request)
    try:
        version = dashboards.save(db, user, did, lambda p: change(p, form), note=note)
    except ConfigInvalid as exc:
        flash(request, _issues(exc), "error")
        return _back(did, edit=True)
    _deliver(request)
    flash(request, f"{ok} (version {version['number']}).", "success")
    return _back(did, edit=True)


@router.post("/dashboards/{did}/details")
async def dashboard_details(request: Request, did: str):
    return await _change(request, did, lambda p, form: p.update(dashboards.details_from_form(form)),
                         "Details changed", "Saved")


@router.post("/dashboards/{did}/widgets")
async def dashboard_add_widget(request: Request, did: str):
    return await _change(request, did, lambda p, form: dashboards.add_widget(p, dashboards.widget_from_form(form)),
                         "Widget added", "Widget added")


@router.post("/dashboards/{did}/widgets/{wid}")
async def dashboard_update_widget(request: Request, did: str, wid: str):
    return await _change(request, did,
                         lambda p, form: dashboards.replace_widget(p, wid, dashboards.widget_from_form(form, wid)),
                         "Widget changed", "Widget changed")


@router.post("/dashboards/{did}/widgets/{wid}/move")
async def dashboard_move_widget(request: Request, did: str, wid: str):
    return await _change(request, did, lambda p, form: dashboards.move_widget(
        p, wid, -1 if form.get("direction") == "up" else 1), "Widget moved", "Widget moved")


@router.post("/dashboards/{did}/widgets/{wid}/remove")
async def dashboard_remove_widget(request: Request, did: str, wid: str):
    return await _change(request, did, lambda p, form: dashboards.remove_widget(p, wid), "Widget removed",
                         "Widget removed")


@router.post("/dashboards/{did}/archive")
async def dashboard_archive(request: Request, did: str):
    await form_data(request)
    user = current_user(request)
    _home(request)
    dashboards.archive(tdb(request), user, did, True)
    _deliver(request)
    flash(request, "Dashboard archived. You can restore it from the archived list.", "success")
    return RedirectResponse("/dashboards", status_code=303)


@router.post("/dashboards/{did}/restore")
async def dashboard_restore(request: Request, did: str):
    await form_data(request)
    user = current_user(request)
    _home(request)
    dashboards.archive(tdb(request), user, did, False)
    _deliver(request)
    flash(request, "Dashboard restored.", "success")
    return _back(did)


@router.post("/dashboards/{did}/versions/{version_id}/restore")
async def dashboard_restore_version(request: Request, did: str, version_id: str):
    await form_data(request)
    user = current_user(request)
    _home(request)
    act = dashboards.restore_version(tdb(request), user, did, version_id)
    _deliver(request)
    flash(request, f"Version {act['number']} is in force again.", "success")
    return _back(did, edit=True)


@router.post("/dashboards/{did}/default")
async def dashboard_default(request: Request, did: str):
    form = await form_data(request)
    user = current_user(request)
    dashboards.set_my_default(tdb(request), user, None if form.get("clear") == "1" else did)
    flash(request, "Your default dashboard is cleared." if form.get("clear") == "1"
          else "This is now your default dashboard.", "success")
    return _back(did)


@router.get("/dashboards/{did}/widgets/{wid}/export")
async def dashboard_widget_export(request: Request, did: str, wid: str, format: str = "csv"):
    if format not in exporting.FORMATS:
        raise LookupError("No such export format.")
    user = current_user(request)
    db = tdb(request)
    d = dashboards.get(db, user, did)
    w = next((x for x in d["widgets"] if x["id"] == wid), None)
    if w is None:
        raise LookupError(wid)
    rep = reports.BY_KEY.get(metrics.BY_ID[w["metric"]].report)
    if rep is None or not can(user, rep.permission):  # the export rights of the report behind the figure
        audit(db, user, "permission_denied", "report", rep.key if rep else None, detail={"action": "export"})
        raise Forbidden()
    grant = _grant(request, user)
    result = dashboards.render(db, user, grant, {**d, "widgets": [w]}, regions=_regions(request))[0]
    if result["status"] not in ("ok",):
        flash(request, result["message"] or "Nothing to export.", "warning")
        return _back(did)
    table = dashboards.widget_table(result)
    body = exporting.to_csv(table) if format == "csv" else exporting.to_xlsx(table, reports.parse_filters(d["filters"]))
    audit(db, user, "dashboard_widget_exported", "dashboard", d["key"],
          detail={"format": format, "widget": wid, "metric": w["metric"], "rows": len(table["rows"]),
                  "commercial": grant.commercial})
    mime, _ = exporting.FORMATS[format]
    return Response(body, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="{exporting.filename(table, format)}"',
        "Cache-Control": "no-store"})
