"""Reports module (guide Phase 10): the report catalog, each report with its filters, CSV and Excel export,
and saved views. The executive dashboard lives on "/" (customer_routes.home) and uses the same filters.

Opening Reports needs `crm_data`; each report needs its own permission object (services/reports.REPORTS).
Everything is computed over the person's CRM grant (services/reports.scope).
"""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from ..audit import audit
from ..security import Forbidden, can, require
from ..services import exporting, reports, saved_views
from .customer_routes import _grant
from .deps import current_user, flash, form_data, render, tdb

router = APIRouter()


@router.get("/reports")
async def reports_home(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "crm_data")
    mine = reports.available(user)
    by_cat = [(c, [r for r in mine if r.category == c]) for c in reports.CATEGORIES]
    views = [v for r in mine for v in saved_views.visible(db, user, r.key)]
    return render(request, "reports.html", user, categories=[x for x in by_cat if x[1]], views=views,
                  titles={r.key: r.title for r in reports.REPORTS})


def _run(request: Request, key: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "crm_data")
    rep = reports.BY_KEY.get(key)
    if rep is None:
        raise LookupError("No such report.")
    if not can(user, rep.permission):
        audit(db, user, "permission_denied", "report", key, detail={"action": "read"})
        raise Forbidden()
    grant = _grant(request, user)
    f, view = saved_views.filters_for(db, user, key, request.query_params)
    try:
        result = reports.run(db, user, grant, key, f)
        denied = None
    except reports.ReportDenied as exc:
        audit(db, user, "permission_denied", "report", key, detail={"action": "read", "reason": str(exc)})
        result, denied = None, str(exc)
    return user, db, grant, rep, f, view, result, denied


@router.get("/reports/{key}")
async def report_page(request: Request, key: str):
    user, db, grant, rep, f, view, result, denied = _run(request, key)
    qs = urlencode(reports.to_params(f))
    return render(request, "report.html", user, rep=rep, f=f, view=view, result=result, denied=denied, qs=qs,
                  fparams=reports.to_params(f),
                  options=reports.filter_options(db, grant), views=saved_views.visible(db, user, key),
                  may_share=saved_views.may_share(user), can_save=can(user, "saved_view", "write"),
                  formats=exporting.FORMATS)


@router.get("/reports/{key}/export")
async def report_export(request: Request, key: str, format: str = "csv"):
    if format not in exporting.FORMATS:
        raise LookupError("No such export format.")
    user, db, grant, rep, f, view, result, denied = _run(request, key)
    if denied:
        flash(request, denied, "warning")
        return RedirectResponse(f"/reports/{key}", status_code=303)
    body = exporting.to_csv(result) if format == "csv" else exporting.to_xlsx(result, f)
    audit(db, user, "report_exported", "report", key,
          detail={"format": format, "rows": len(result["rows"]), "commercial": grant.commercial,
                  **{f"filter_{k}": v for k, v in reports.to_params(f).items()}})
    mime, _ = exporting.FORMATS[format]
    return Response(body, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="{exporting.filename(result, format)}"',
        "Cache-Control": "no-store"})


def _back(target: str, params: dict | None = None) -> str:
    base = "/" if target == "dashboard" else f"/reports/{target}"
    return base + (f"?{urlencode(params)}" if params else "")


@router.post("/views")
async def view_save(request: Request):
    user = current_user(request)
    db = tdb(request)
    form = await form_data(request)
    target = str(form.get("target", ""))
    params = {k: str(form.get(k, "")) for k in reports.FILTER_KEYS if form.get(k)}
    try:
        v = saved_views.save(db, user, target, str(form.get("name", "")), params, shared=form.get("shared") == "1",
                             make_default=form.get("default") == "1")
    except saved_views.Invalid as exc:
        flash(request, str(exc), "error")
        return RedirectResponse(_back(target if target in saved_views.TARGETS else "dashboard", params),
                                status_code=303)
    flash(request, f"Saved the view “{v['name']}”.", "success")
    return RedirectResponse(_back(target) + f"?view={v['_id']}", status_code=303)


@router.post("/views/{view_id}/delete")
async def view_delete(request: Request, view_id: str):
    user = current_user(request)
    db = tdb(request)
    await form_data(request)
    v = db.saved_views.find_one({"_id": view_id}, {"target": 1})
    try:
        saved_views.delete(db, user, view_id)
        flash(request, "View deleted.", "success")
    except saved_views.Invalid as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(_back((v or {}).get("target", "dashboard")), status_code=303)


@router.post("/views/default")
async def view_default(request: Request):
    user = current_user(request)
    db = tdb(request)
    form = await form_data(request)
    target = str(form.get("target", ""))
    try:
        saved_views.set_default(db, user, target, str(form.get("view_id") or "") or None)
        flash(request, "Default view updated." if form.get("view_id") else "Default view cleared.", "success")
    except saved_views.Invalid as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(_back(target if target in saved_views.TARGETS else "dashboard"), status_code=303)
