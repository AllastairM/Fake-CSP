"""Data management API (V2 Phase 11; addendum §7; CSP-D-178, CSP-D-190 to CSP-D-195). Documented in
docs/v2/phase-11/DATA_API.md and at /api/docs.

`/api/v1/{object}` for `tasks`, `activities`, `success-plans` and `survey-contacts`: list, create, read, update
(PATCH), archive, restore and history; `/api/v1/imports` for CSV imports with a preview. Callers are a person's
session (writes need `X-CSRF-Token`) or a tenant API key (`Authorization: Bearer cspk_...`), both through
`api_auth.actor`; every endpoint calls `data_management` or `data_imports`, so the rules are the pages' rules.

Errors are JSON: 401 bad or missing key or session, 403 refused, 404 not found or not visible, 409 conflict (`code`:
duplicate, possible_duplicate, version_conflict, archived; with `existing_id`), 422 invalid input.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..services import Invalid, data_imports
from ..services import data_management as dm
from .api_auth import actor, body, require_csrf

router = APIRouter(prefix="/api/v1", tags=["data management"])
OBJECTS = {"tasks": "tasks", "activities": "activities", "success-plans": "success_plans",
           "survey-contacts": "survey_contacts"}


def _spec(obj: str) -> dm.Spec:
    if obj not in OBJECTS:
        raise LookupError(obj)
    return dm.spec(OBJECTS[obj])


def _flag(value: str | None) -> bool:
    return str(value or "").lower() in ("1", "true", "yes")


def _since(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Invalid("updated_since: give an ISO 8601 time.") from None


def _import_view(doc: dict) -> dict:
    out = {"id": doc["_id"], "object": doc["object"], "status": doc["status"], "filename": doc.get("filename"),
           "allow_duplicates": doc.get("allow_duplicates"), "created_at": dm._iso(doc.get("created_at")),
           "applied_at": dm._iso(doc.get("applied_at")), "counts": doc.get("counts"),
           "applied_counts": doc.get("applied_counts")}
    out["rows"] = [{"row": r["n"], "plan": r["plan"], "record_id": r.get("record_id"), "fields": r.get("fields"),
                    "message": r.get("message")} for r in doc.get("rows") or []]
    if doc.get("results") is not None:
        out["results"] = [{"row": r["n"], "outcome": r["outcome"], "record_id": r.get("record_id"),
                           "message": r.get("message")} for r in doc["results"]]
    return out


# ---- imports (before /{object}, so the generic routes do not take these paths) ------------------------------------

@router.post("/imports", status_code=201)
async def preview_import(request: Request, object: str, allow_duplicates: str | None = None, filename: str = ""):
    """Preview a CSV import: the body is the CSV file (text/csv), or JSON {"csv": "..."}. Nothing is changed."""
    a = actor(request)
    s = _spec(object)
    if (request.headers.get("content-type") or "").startswith("application/json"):
        data = await body(request)
        text = data.get("csv")
        if not isinstance(text, str):
            raise Invalid("Send the CSV as text/csv, or JSON with a csv field.")
    else:
        require_csrf(request)
        raw = await request.body()
        if len(raw) > data_imports.MAX_BYTES:
            raise Invalid("The file is larger than 1 MB. Split it into smaller files.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise Invalid("Send the CSV as UTF-8 text.") from None
    doc = data_imports.preview(a, s, text, filename[:120], _flag(allow_duplicates))
    return _import_view(doc)


@router.get("/imports/{import_id}")
async def get_import(request: Request, import_id: str):
    a = actor(request)
    return _import_view(data_imports.get(a.db, a.user, import_id))


@router.post("/imports/{import_id}/apply")
async def apply_import(request: Request, import_id: str):
    a = actor(request)
    await body(request)
    return _import_view(data_imports.apply(a, import_id))


# ---- records ------------------------------------------------------------------------------------------------

@router.get("/{object}")
async def list_records(request: Request, object: str, account_id: str | None = None, contact_id: str | None = None,
                       include_archived: str | None = None, updated_since: str | None = None,
                       after: str | None = None, limit: int = 100, external_id: str | None = None):
    a = actor(request)
    s = _spec(object)
    limit = max(1, min(limit, dm.MAX_PAGE))
    docs = dm.find(a, s, account_id=account_id, contact_id=contact_id, include_archived=_flag(include_archived),
                   updated_since=_since(updated_since), after=after, limit=limit, external_id=external_id)
    return {"items": [dm.public(s, d) for d in docs], "next_after": docs[-1]["_id"] if len(docs) == limit else None}


@router.post("/{object}", status_code=201)
async def create_record(request: Request, object: str):
    a = actor(request)
    s = _spec(object)
    data = await body(request)
    allow = bool(data.pop("allow_duplicate", False))
    return dm.public(s, dm.create(a, s, data, allow_duplicate=allow))


@router.get("/{object}/{record_id}")
async def get_record(request: Request, object: str, record_id: str):
    a = actor(request)
    s = _spec(object)
    return dm.public(s, dm.get(a, s, record_id))


@router.patch("/{object}/{record_id}")
async def update_record(request: Request, object: str, record_id: str):
    a = actor(request)
    s = _spec(object)
    return dm.public(s, dm.update(a, s, record_id, await body(request)))


@router.post("/{object}/{record_id}/{action}")
async def archive_record(request: Request, object: str, record_id: str, action: str):
    a = actor(request)
    s = _spec(object)
    if action not in ("archive", "restore"):
        raise LookupError(action)
    data = await body(request)
    return dm.public(s, dm.set_archived(a, s, record_id, action == "archive", dm._version(data)))


@router.get("/{object}/{record_id}/history")
async def record_history(request: Request, object: str, record_id: str):
    a = actor(request)
    s = _spec(object)
    items = [{"at": dm._iso(h.get("at")), "actor_id": h.get("actor_id"), "actor": h.get("actor_name"),
              "source": h.get("source") or "ui", "action": h.get("action"), "changes": h.get("changes") or {}}
             for h in dm.history(a, s, record_id)]
    return {"items": items}


def conflict_response(exc: dm.Conflict) -> JSONResponse:
    return JSONResponse({"code": exc.code, "detail": exc.message, "existing_id": exc.existing_id,
                         "current_version": exc.current_version}, status_code=409)
