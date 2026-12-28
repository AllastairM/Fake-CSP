"""Data management pages (V2 Phase 11; addendum §7): records of the first group with their history, archive and
restore, CSV import with a preview and per-row results, templates and exports, survey preferences, and tenant
administrators' API keys. Thin routes: the rules are in `services/data_management.py`, `services/data_imports.py`
and `services/api_keys.py`, the same functions the API calls.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from ..security import API_LEVELS, API_SCOPE_OBJECTS, require
from ..services import Invalid, api_keys, data_imports, workflow
from ..services import data_management as dm
from ..services.engagement import ACTIVITY_TYPES
from .customer_routes import _grant
from .deps import current_user, flash, form_data, render, tcrm, tdb, tenant

router = APIRouter()


def _actor(request: Request) -> dm.Actor:
    user = current_user(request)
    return dm.Actor(tdb(request), user, _grant(request, user), tcrm(request))


def _names(db) -> dict:
    return {u["_id"]: u["name"] for u in db.users.find({}, {"name": 1})}


def _labels(db, s: dm.Spec, docs: list[dict]) -> dict:
    """Account and contact names for the records shown (from the CRM cache, which the grant already filtered)."""
    accounts = {d.get("account_id") for d in docs if d.get("account_id")}
    contacts = {d.get("contact_id") for d in docs if d.get("contact_id")}
    out = {a["_id"]: (a.get("record") or {}).get("name", a["_id"])
           for a in db.crm_accounts.find({"_id": {"$in": list(accounts)}}, {"record.name": 1})}
    for c in db.crm_contacts.find({"_id": {"$in": list(contacts)}}, {"record.first_name": 1, "record.last_name": 1}):
        r = c.get("record") or {}
        out[c["_id"]] = " ".join(x for x in (r.get("first_name"), r.get("last_name")) if x) or c["_id"]
    return out


# ---- overview and imports (before /data/{object}) --------------------------------------------------------------

@router.get("/data")
async def data_home(request: Request):
    a = _actor(request)
    objects = [{"spec": s, "read": _can(a, s, "read"), "write": _can(a, s, "write")} for s in dm.SPECS.values()]
    return render(request, "data.html", a.user, objects=objects, imports=data_imports.recent(a.db, a.user),
                  outcomes=data_imports.OUTCOMES, max_rows=data_imports.MAX_ROWS)


def _can(a: dm.Actor, s: dm.Spec, action: str) -> bool:
    from ..security import can
    return can(a.user, s.obj, action)


@router.post("/data/imports")
async def upload_import(request: Request):
    form = await form_data(request)
    a = _actor(request)
    s = dm.spec(str(form.get("object") or ""))
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise Invalid("Choose a CSV file to import.")
    raw = await upload.read(data_imports.MAX_BYTES + 1)
    if len(raw) > data_imports.MAX_BYTES:
        raise Invalid("The file is larger than 1 MB. Split it into smaller files.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Invalid("Save the file as CSV in UTF-8.") from None
    doc = data_imports.preview(a, s, text, (getattr(upload, "filename", "") or "")[:120],
                               form.get("allow_duplicates") == "1")
    return RedirectResponse(f"/data/imports/{doc['_id']}", status_code=303)


@router.get("/data/imports/{import_id}")
async def import_page(request: Request, import_id: str):
    a = _actor(request)
    doc = data_imports.get(a.db, a.user, import_id)
    s = dm.spec(doc["object"])
    results = {r["n"]: r for r in doc.get("results") or []}
    return render(request, "data_import.html", a.user, imp=doc, s=s, results=results,
                  outcomes=data_imports.OUTCOMES, columns=data_imports.columns(s))


@router.post("/data/imports/{import_id}/apply")
async def apply_import(request: Request, import_id: str):
    await form_data(request)
    a = _actor(request)
    doc = data_imports.apply(a, import_id)
    c = doc.get("applied_counts") or {}
    flash(request, f"Import applied: {c.get('created', 0)} created, {c.get('updated', 0)} updated, "
                   f"{c.get('skipped', 0) + c.get('failed', 0)} not imported.", "success")
    return RedirectResponse(f"/data/imports/{import_id}", status_code=303)


@router.get("/data/templates/{object}.csv")
async def template_csv(request: Request, object: str):
    a = _actor(request)
    s = dm.spec(object)
    require(a.db, a.user, s.obj)
    return Response(data_imports.template(s), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{s.name}-template.csv"'})


@router.get("/data/export/{object}.csv")
async def export_csv(request: Request, object: str, include_archived: str | None = None):
    a = _actor(request)
    s = dm.spec(object)
    body = data_imports.export(a, s, include_archived == "1")
    return Response(body, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{s.name}.csv"'})


# ---- API keys (tenant administrators) -------------------------------------------------------------------------

KEYS = "/admin/api-keys"


def _admin(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "api_keys")
    return user, db


def _keys_page(request: Request, user, db, new_key: str | None = None, values: dict | None = None,
               status_code: int = 200):
    platform = request.app.state.platform
    items = api_keys.keys(platform.control, tenant(request).tenant_id)
    for k in items:
        k["scope_label"] = api_keys.scope_label(k.get("scopes") or {})
    return render(request, "api_keys.html", user, items=items, new_key=new_key, values=values or {},
                  scope_objects=list(API_SCOPE_OBJECTS), levels=API_LEVELS, max_keys=api_keys.MAX_KEYS,
                  labels={s.name: s.label for s in dm.SPECS.values()}, status_code=status_code)


@router.get(KEYS)
async def keys_page(request: Request):
    user, db = _admin(request)
    return _keys_page(request, user, db)


@router.post(KEYS)
async def issue_key(request: Request):
    form = await form_data(request)
    user, db = _admin(request)
    platform = request.app.state.platform
    try:
        doc, token = api_keys.issue(platform.control, db, tenant(request).tenant_id, user, form)
    except Invalid as exc:
        flash(request, exc.message, "error")
        return _keys_page(request, user, db, values=form, status_code=400)
    # The key is shown on this response only: never put in the session (a cookie) or a redirect.
    return _keys_page(request, user, db, new_key=token, values={"issued": doc["name"]}, status_code=201)


@router.post(KEYS + "/{key_id}/revoke")
async def revoke_key(request: Request, key_id: str):
    await form_data(request)
    user, db = _admin(request)
    doc = api_keys.revoke(request.app.state.platform.control, db, tenant(request).tenant_id, user, key_id)
    flash(request, f"Key “{doc['name']}” revoked. Calls that use it are refused from now on.", "success")
    return RedirectResponse(KEYS, status_code=303)


# ---- records ------------------------------------------------------------------------------------------------

@router.get("/data/{object}")
async def records_page(request: Request, object: str, account_id: str | None = None,
                       include_archived: str | None = None, after: str | None = None):
    a = _actor(request)
    s = dm.spec(object)
    docs = dm.find(a, s, account_id=account_id or None, include_archived=include_archived == "1", after=after,
                   limit=100)
    rows = [dm.public(s, d) for d in docs]
    contacts = []
    if s.name == "survey_contacts" and _can(a, s, "write"):
        flt = a.grant.account_filter("contact", key="record.accounts.account_id")
        if flt is not None:  # contacts of accounts the person sees, for the "add" form
            contacts = list(a.db.crm_contacts.find({**flt, "deleted": False},
                                                   {"record.first_name": 1, "record.last_name": 1})
                            .sort("_id", 1).limit(500))
    return render(request, "data_records.html", a.user, s=s, rows=rows, labels=_labels(a.db, s, docs),
                  names=_names(a.db), include_archived=include_archived == "1", account_id=account_id or "",
                  next_after=docs[-1]["_id"] if len(docs) == 100 else None, can_write=_can(a, s, "write"),
                  contacts=contacts, reasons=dm.REASONS, activity_types=ACTIVITY_TYPES)


@router.post("/data/{object}")
async def create_record(request: Request, object: str):
    form = await form_data(request)
    a = _actor(request)
    s = dm.spec(object)
    if s.name != "survey_contacts":
        raise LookupError(object)  # tasks, activities and plans are added on the account's page
    data = {k: v for k, v in form.items() if k in {f.name for f in s.fields} and v != ""}
    doc = dm.create(a, s, data)
    flash(request, "Survey preference saved. Sends skip this contact while it says do not survey.", "success")
    return RedirectResponse(f"/data/{s.name}/{doc['_id']}", status_code=303)


@router.get("/data/{object}/{record_id}")
async def record_page(request: Request, object: str, record_id: str):
    a = _actor(request)
    s = dm.spec(object)
    doc = dm.get(a, s, record_id)
    view = dm.public(s, doc)
    hist = dm.history(a, s, record_id)
    return render(request, "data_record.html", a.user, s=s, r=view, labels=_labels(a.db, s, [doc]),
                  names=_names(a.db), history=hist, can_write=_can(a, s, "write"),
                  people=workflow.people(a.db), reasons=dm.REASONS, activity_types=ACTIVITY_TYPES)


@router.post("/data/{object}/{record_id}")
async def update_record(request: Request, object: str, record_id: str):
    form = await form_data(request)
    a = _actor(request)
    s = dm.spec(object)
    names = {f.name for f in s.fields if f.updatable}
    data = {k: v for k, v in form.items() if k in names}
    if s.name == "survey_contacts":
        data["do_not_survey"] = "true" if form.get("do_not_survey") == "1" else "false"
    data["version"] = form.get("version")
    dm.update(a, s, record_id, data)
    flash(request, f"The {s.singular} was saved.", "success")
    return RedirectResponse(f"/data/{s.name}/{record_id}", status_code=303)


@router.post("/data/{object}/{record_id}/{action}")
async def archive_record(request: Request, object: str, record_id: str, action: str):
    form = await form_data(request)
    a = _actor(request)
    s = dm.spec(object)
    if action not in ("archive", "restore"):
        raise LookupError(action)
    dm.set_archived(a, s, record_id, action == "archive", dm._version(form))
    flash(request, f"The {s.singular} was {'archived. Restore it to change it again' if action == 'archive' else 'restored'}.",
          "success")
    return RedirectResponse(f"/data/{s.name}/{record_id}", status_code=303)
