"""Bulk CSV import and update with preview and per-row results (V2 Phase 11; addendum §7; CSP-D-194).

One file is one object (tasks, activities, success plans or survey preferences). The columns are the object's
fields (`data_management.SPECS`) plus `id` and `version`; `template` gives the header row.

1. **Preview** (`preview`) reads the file, decides each row and stores the plan without changing any record: a row
   with an `id`, or with an `external_id` already stored, updates that record (blank cells leave a field as it is);
   any other row creates one. Each row is checked as a single create or update would be (fields, relationships,
   permissions, duplicates), so the preview shows exactly what applying would do: create, update, no change, a
   likely duplicate (skipped unless the person allows duplicates), or the error.
2. **Apply** (`apply`) runs the rows the preview accepted, in order, through `data_management`, each on its own: a
   row that fails (the record changed since the preview, say) is reported and the rest carry on. Every change is
   audited with source `import` and the import's id. An import is applied once; applying again is refused.

Imports are kept with their per-row results (`data_imports`) and shown to the person who made them (and tenant
administrators). Limits: 1,000 rows and 1 MB a file.
"""
from __future__ import annotations

import csv
import io

from pymongo.database import Database

from ..audit import SOURCE, audit
from ..db import new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid
from . import data_management as dm

MAX_ROWS = 1000
MAX_BYTES = 1_000_000
OUTCOMES = {"create": "Create", "update": "Update", "unchanged": "No change", "duplicate": "Likely duplicate",
            "error": "Error", "created": "Created", "updated": "Updated", "failed": "Failed", "skipped": "Skipped"}


def columns(s: dm.Spec) -> list[str]:
    return ["id", "version"] + [f.name for f in s.fields]


def template(s: dm.Spec) -> str:
    out = io.StringIO()
    csv.writer(out).writerow(columns(s))
    return out.getvalue()


def export(a: dm.Actor, s: dm.Spec, include_archived: bool = False, limit: int = 5000) -> str:
    """The records the person can see, as CSV in the import's columns (so an export can be edited and imported)."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(columns(s) + ["archived"])
    after, n = None, 0
    while n < limit:
        page = dm.find(a, s, include_archived=include_archived, after=after, limit=dm.MAX_PAGE)
        if not page:
            break
        for doc in page:
            view = dm.public(s, doc)
            w.writerow([view.get(c) if view.get(c) is not None else "" for c in columns(s)] + [view["archived"]])
        n += len(page)
        after = page[-1]["_id"]
    return out.getvalue()


def _read(text: str, s: dm.Spec) -> list[dict]:
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise Invalid("The file is larger than 1 MB. Split it into smaller files.")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    header = [h.strip() for h in (reader.fieldnames or []) if h is not None]
    if not header:
        raise Invalid("The file is empty. Start from the template, which has the header row.")
    unknown = [h for h in header if h not in columns(s)]
    if unknown:
        raise Invalid(f"Unknown column: {unknown[0][:40]}. The columns are {', '.join(columns(s))}.")
    rows = []
    for i, raw in enumerate(reader, start=2):  # row 1 is the header
        if None in raw:
            raise Invalid(f"Row {i} has more cells than the header.")
        row = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue
        rows.append({"n": i, "values": row})
        if len(rows) > MAX_ROWS:
            raise Invalid(f"A file has at most {MAX_ROWS} rows. Split it into smaller files.")
    if not rows:
        raise Invalid("The file has a header row but no records.")
    return rows


def _decide(a: dm.Actor, s: dm.Spec, values: dict, allow_duplicates: bool) -> dict:
    """What applying this row would do, without changing anything."""
    data = {k: v for k, v in values.items() if v != ""}
    rid = data.pop("id", None)
    target = None
    try:
        if rid is None and data.get("external_id"):
            target = a.db[s.coll].find_one({"external_id": data["external_id"]}, {"_id": 1})
            rid = target["_id"] if target else None
        if rid is not None:
            doc = dm.get(a, s, rid)
            if doc.get("archived_at"):
                return {"plan": "error", "record_id": rid, "message": f"This {s.singular} is archived."}
            body = {k: v for k, v in data.items() if k != "version"}
            if s.field("external_id") and doc.get("external_id") == body.get("external_id"):
                body.pop("external_id", None)
            clean = dm.clean(a, s, body, creating=False)
            dm._may_write(a, s, dm._key(s, doc), doc, "update")
            dm._check_version(doc, dm._version(data))
            view = dm._view(s, doc)
            changed = sorted(k for k, v in clean.items() if view.get(k) != v)
            return {"plan": "update" if changed else "unchanged", "record_id": rid, "fields": changed}
        clean = dm.clean(a, s, data, creating=True)
        key = clean.get("contact_id") if s.name == "survey_contacts" else clean["account_id"]
        dm._may_write(a, s, key, None, "create")
        found = dm.duplicate_of(a, s, clean)
        if found and (found[0] == "duplicate" or not allow_duplicates):
            return {"plan": "duplicate" if found[0] == "possible_duplicate" else "error",
                    "record_id": found[1]["_id"],
                    "message": "A likely duplicate exists." if found[0] == "possible_duplicate" else
                    "A record for this already exists; give its id to update it."}
        return {"plan": "create"}
    except dm.Conflict as exc:
        return {"plan": "error", "record_id": exc.existing_id, "message": exc.message}
    except Invalid as exc:
        return {"plan": "error", "message": exc.message}
    except Forbidden as exc:
        return {"plan": "error", "message": exc.message}
    except LookupError:
        return {"plan": "error", "message": "No such record, or you cannot see it."}


def _may_import(a: dm.Actor, s: dm.Spec) -> None:
    if not can(a.user, s.obj, "write"):
        audit(a.db, a.user, "permission_denied", s.obj, None, detail={"action": "import"})
        raise Forbidden(f"You cannot change {s.label.lower()}.")


def preview(a: dm.Actor, s: dm.Spec, text: str, filename: str = "", allow_duplicates: bool = False) -> dict:
    _may_import(a, s)
    rows = _read(text, s)
    for r in rows:
        r.update(_decide(a, s, r["values"], allow_duplicates))
    counts = {k: sum(1 for r in rows if r["plan"] == k) for k in ("create", "update", "unchanged", "duplicate", "error")}
    doc = {"_id": new_id("imp"), "object": s.name, "status": "preview", "filename": (filename or "")[:120],
           "allow_duplicates": bool(allow_duplicates), "created_at": utcnow(), "created_by": a.user.id,
           "created_by_name": a.user.name, "rows": rows, "counts": counts, "results": None, "applied_at": None}
    a.db.data_imports.insert_one(doc)
    audit(a.db, a.user, "import_previewed", "data_import", doc["_id"], detail={"object": s.name, **counts})
    return doc


def get(db: Database, user: CurrentUser, import_id: str) -> dict:
    doc = db.data_imports.find_one({"_id": str(import_id)[:64]})
    if doc is None or (doc["created_by"] != user.id and not (user.is_admin and not user.is_api_key)):
        raise LookupError(import_id)
    return doc


def recent(db: Database, user: CurrentUser, limit: int = 20) -> list[dict]:
    q = {} if user.is_admin and not user.is_api_key else {"created_by": user.id}
    return list(db.data_imports.find(q, {"rows": 0}).sort("created_at", -1).limit(limit))


def apply(a: dm.Actor, import_id: str) -> dict:
    doc = get(a.db, a.user, import_id)
    s = dm.spec(doc["object"])
    _may_import(a, s)
    claimed = a.db.data_imports.find_one_and_update({"_id": doc["_id"], "status": "preview"},
                                                    {"$set": {"status": "applying", "applied_at": utcnow()}})
    if claimed is None:
        raise Invalid("This import has already been applied. Upload the file again for a new preview.")
    token = SOURCE.set(f"import:{doc['_id']}")  # each change names the import it came from
    results = []
    try:
        for r in doc["rows"]:
            res = {"n": r["n"], "record_id": r.get("record_id")}
            if r["plan"] in ("error", "duplicate", "unchanged"):
                res.update(outcome="skipped" if r["plan"] != "unchanged" else "unchanged", message=r.get("message"))
                results.append(res)
                continue
            data = {k: v for k, v in r["values"].items() if v != "" and k != "id"}
            try:
                if r["plan"] == "create":
                    rec = dm.create(a, s, data, allow_duplicate=doc["allow_duplicates"])
                    res.update(outcome="created", record_id=rec["_id"])
                else:
                    current = a.db[s.coll].find_one({"_id": r["record_id"]}, {"external_id": 1}) or {}
                    if current.get("external_id") == data.get("external_id"):
                        data.pop("external_id", None)
                    rec = dm.update(a, s, r["record_id"], data)
                    res.update(outcome="updated", record_id=rec["_id"])
            except (Invalid, Forbidden, LookupError) as exc:
                res.update(outcome="failed", message=getattr(exc, "message", None) or "No such record.")
            results.append(res)
    finally:
        SOURCE.reset(token)
    counts = {k: sum(1 for r in results if r["outcome"] == k) for k in ("created", "updated", "unchanged", "skipped",
                                                                        "failed")}
    a.db.data_imports.update_one({"_id": doc["_id"]}, {"$set": {"status": "applied", "results": results,
                                                               "applied_counts": counts}})
    audit(a.db, a.user, "import_applied", "data_import", doc["_id"], detail={"object": s.name, **counts})
    return a.db.data_imports.find_one({"_id": doc["_id"]})
