"""The shared configuration lifecycle (architecture §11.2; PRD §5.2).

Stored in the tenant database (the database is the tenant boundary; nothing here crosses it):

* `config_items` (home region only): one per configuration, with its working `draft` (payload, schema version,
  validation and test results, each bound to the hash of the payload it checked).
* `config_versions` (every region, CSP-D-113): immutable published payloads. Never updated or deleted.
* `config_activations` (every region): append-only. The activation with the highest `seq` is the active one.
  Publishing appends one; rolling back appends one that points at an earlier version. History is never rewritten.
* `config_publications` (home region): which regions each activation has reached (`fanout`).

A draft can be published only if it passes validation now and was tested in exactly its current form. Every
action writes an audit entry in the database where it happened.

Ids of versions created by the lifecycle come from `new_id`. The starting version that `bootstrap` makes from V1
settings (or the type's defaults) has an id derived from its content, so every region that starts from the same
settings starts from the same version id without talking to the others.

A multi-instance type (dashboards, CSP-D-135) has one configuration per instance, `<type>:<instance>`: it has no
starting version (it exists once its first version is published), its activations may mark it archived (`archive`
and `restore` append an activation pointing at the version in force, so archiving never rewrites history), and its
type may add an instance-level permission check (`ConfigType.authorize`).
"""
from __future__ import annotations

import hashlib
import json

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..audit import _safe, audit
from ..db import new_id, utcnow
from ..security import CurrentUser, require
from ..services import Invalid
from . import registry
from .registry import ConfigType, get_path

AUDIT_OBJECT = "config"
REASON_MAX = 500


class ConfigInvalid(Invalid):
    """Refused because the payload does not validate; `errors` are field-level issues."""

    def __init__(self, message: str, errors: list[dict]):
        super().__init__(message)
        self.errors = errors


def canonical(payload) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def payload_hash(payload) -> str:
    return hashlib.sha256(canonical(payload).encode()).hexdigest()


def ensure_schema(db: Database) -> None:
    db.config_versions.create_index([("config_id", 1), ("number", -1)])
    db.config_activations.create_index([("config_id", 1), ("seq", -1)], unique=True)
    db.config_publications.create_index([("done", 1), ("created_at", 1)])


def ensure_instance_schema(db: Database) -> None:
    """Schema step 5 (V2 Phase 4): listing the instances of a multi-instance type."""
    db.config_activations.create_index([("type", 1), ("config_id", 1), ("seq", -1)])


def region_of(db: Database) -> str | None:
    return (db.meta.find_one({"_id": "tenant"}) or {}).get("region")


# ---- reading the active version ---------------------------------------------------------------------

def _activations(db: Database, key: str):
    return db.config_activations.find({"config_id": key}).sort("seq", -1)


def _starting(db: Database, t: ConfigType) -> tuple[dict, dict]:
    """The first version and activation of a configuration: from the V1 settings when there are some, else from the
    type's defaults. Their ids derive from the content, so every region starting from the same settings agrees."""
    src = t.legacy(db)
    payload, number = src if src else (t.defaults(), 1)
    h = payload_hash(payload)
    vid = "cfv_" + hashlib.sha256(f"{t.key}:{number}:{h}".encode()).hexdigest()[:20]
    aid = "cfa_" + hashlib.sha256(f"{t.key}:bootstrap:{vid}".encode()).hexdigest()[:20]
    now = utcnow()
    version = {"_id": vid, "config_id": t.key, "type": t.key, "number": number, "schema_version": t.schema_version,
               "payload": payload, "hash": h, "created_at": now, "created_by": None,
               "source": "v1" if src else "default", "note": "Starting version"}
    activation = {"_id": aid, "config_id": t.key, "type": t.key, "seq": 1, "version_id": vid, "number": number,
                  "hash": h, "kind": "bootstrap", "at": now, "by": None, "by_name": None, "reason": None}
    return version, activation


def lifecycle_ready(db: Database) -> bool:
    """Whether this database has the lifecycle schema (step 3). A V1 database, read by the migration tool or the V1
    baseline, does not: it is read from its V1 settings and never written to."""
    from ..db import migrations
    return migrations.version(db) >= 3


def _writable(db: Database) -> None:
    if not lifecycle_ready(db):
        raise Invalid("This database has no configuration lifecycle yet: run its schema migrations first.")


def bootstrap(db: Database, t: ConfigType) -> None:
    """Give a configuration its first version and activation if it has none. Safe to repeat and to run in each region
    independently. Does nothing in a database without the lifecycle schema, or for a multi-instance type."""
    if t.multi or not lifecycle_ready(db) or db.config_activations.find_one({"config_id": t.key}, {"_id": 1}):
        return
    version, activation = _starting(db, t)
    for coll, doc in ((db.config_versions, version), (db.config_activations, activation)):
        try:
            coll.insert_one(doc)
        except DuplicateKeyError:
            pass


def _usable(t: ConfigType, version: dict | None) -> dict | None:
    """The version's payload at the current schema, or None when it cannot be migrated or no longer validates."""
    if not version:
        return None
    try:
        payload = registry.migrate(t, version["payload"], int(version.get("schema_version") or 1))
    except ValueError:
        return None
    errors, _ = validate_payload(t, payload)
    return None if errors else payload


def active(db: Database, key: str) -> dict:
    """{"activation", "version", "payload"} in force in this database. An activation whose version is missing or
    quarantined (cannot be migrated or fails validation) is skipped for the one before it, never applied.
    An instance of a multi-instance type that has no usable version has the payload None."""
    t = registry.get(key)
    bootstrap(db, t)
    if t.multi and not lifecycle_ready(db):
        return {"activation": None, "version": None, "payload": None}
    if not lifecycle_ready(db):
        version, act = _starting(db, t)
        return {"activation": act, "version": version, "payload": _usable(t, version) or t.defaults()}
    for act in _activations(db, key):
        version = db.config_versions.find_one({"_id": act["version_id"]})
        payload = _usable(t, version)
        if payload is not None:
            return {"activation": act, "version": version, "payload": payload}
    return {"activation": None, "version": None, "payload": None if t.multi else t.defaults()}


def active_payload(db: Database, key: str) -> dict:
    return active(db, key)["payload"]


def _require(db: Database, user: CurrentUser, t: ConfigType, key: str, action: str = "write") -> None:
    """The type's permission object, then the type's instance-level check (multi-instance types)."""
    require(db, user, t.permission, action)
    if t.authorize is not None:
        t.authorize(db, user, key, action)


# ---- validation ---------------------------------------------------------------------------------------

def validate_payload(t: ConfigType, payload) -> tuple[list[dict], list[dict]]:
    if not isinstance(payload, dict):
        return [{"field": "", "message": "The configuration must be a set of named settings."}], []
    if len(canonical(payload)) > t.max_bytes:
        return [{"field": "", "message": f"The configuration is larger than {t.max_bytes:,} bytes."}], []
    try:
        return t.validate(payload)
    except Exception:  # noqa: BLE001 - a validator bug must refuse, never let the payload through
        return [{"field": "", "message": "The configuration could not be checked."}], []


def changes(t: ConfigType, before: dict | None, after: dict | None) -> list[dict]:
    """Field-level differences, labelled, for comparison pages and audit entries."""
    before, after = before or {}, after or {}
    out = []
    for path, label in t.fields:
        a, b = get_path(before, path), get_path(after, path)
        if a != b:
            out.append({"path": path, "label": label, "from": a, "to": b})
    return out


def _audit_changes(diffs: list[dict]) -> dict:
    return {d["path"]: {"from": _safe(d["path"], d["from"]), "to": _safe(d["path"], d["to"])} for d in diffs}


# ---- drafts -------------------------------------------------------------------------------------------

def item(db: Database, key: str) -> dict:
    registry.get(key)
    return db.config_items.find_one({"_id": key}) or {"_id": key, "type": key, "draft": None}


def draft(db: Database, key: str) -> dict | None:
    return item(db, key).get("draft")


def save_draft(db: Database, user: CurrentUser, key: str, form: dict | None = None, payload: dict | None = None,
               source: str = "edit", source_version: int | None = None) -> dict:
    t = registry.get(key)
    _require(db, user, t, key)
    _writable(db)
    if payload is None:
        payload = t.from_form(form or {})
    if len(canonical(payload)) > t.max_bytes:
        raise Invalid(f"The configuration is larger than {t.max_bytes:,} bytes.")
    cur = active(db, key)
    now = utcnow()
    d = {"payload": payload, "schema_version": t.schema_version, "hash": payload_hash(payload),
         "base_version_id": (cur["version"] or {}).get("_id"), "base_number": (cur["version"] or {}).get("number"),
         "source": source, "source_version": source_version, "updated_at": now, "updated_by": user.id,
         "updated_by_name": user.name, "validation": None, "test": None}
    db.config_items.update_one({"_id": key}, {"$set": {"type": key, "draft": d, "updated_at": now},
                                              "$setOnInsert": {"created_at": now, "created_by": user.id}},
                               upsert=True)
    diffs = changes(t, cur["payload"], payload)
    audit(db, user, "config_draft_saved", AUDIT_OBJECT, key, changes=_audit_changes(diffs),
          detail={"type": key, "source": source, "fields_changed": len(diffs)})
    return d


def draft_from_version(db: Database, user: CurrentUser, key: str, version_id: str) -> dict:
    """Start a draft from any earlier version, to change it before publishing it again."""
    t = registry.get(key)
    version = db.config_versions.find_one({"_id": version_id, "config_id": key})
    if not version:
        raise LookupError("No such version")
    try:
        payload = registry.migrate(t, version["payload"], int(version.get("schema_version") or 1))
    except ValueError as exc:
        raise Invalid(f"Version {version['number']} cannot be edited: {exc}") from None
    return save_draft(db, user, key, payload=payload, source="version", source_version=version["number"])


def discard_draft(db: Database, user: CurrentUser, key: str) -> None:
    t = registry.get(key)
    _require(db, user, t, key)
    if not draft(db, key):
        raise Invalid("There is no draft to discard.")
    db.config_items.update_one({"_id": key}, {"$set": {"draft": None, "updated_at": utcnow()}})
    audit(db, user, "config_draft_discarded", AUDIT_OBJECT, key, detail={"type": key})


def _need_draft(db: Database, key: str) -> dict:
    d = draft(db, key)
    if not d:
        raise Invalid("There is no draft. Edit the configuration first.")
    return d


def validate(db: Database, user: CurrentUser, key: str) -> dict:
    t = registry.get(key)
    _require(db, user, t, key)
    d = _need_draft(db, key)
    errors, warnings = validate_payload(t, d["payload"])
    res = {"hash": d["hash"], "ok": not errors, "errors": errors, "warnings": warnings, "at": utcnow(),
           "by": user.id}
    db.config_items.update_one({"_id": key, "draft.hash": d["hash"]}, {"$set": {"draft.validation": res}})
    audit(db, user, "config_validated", AUDIT_OBJECT, key,
          detail={"type": key, "ok": not errors, "errors": len(errors), "warnings": len(warnings)})
    return res


def test(db: Database, user: CurrentUser, key: str, grant=None) -> dict:
    """Validate, then preview the draft against the active version: aggregate figures from this tenant's data
    that the person's CRM grant shows (no record content)."""
    t = registry.get(key)
    _require(db, user, t, key)
    d = _need_draft(db, key)
    val = validate(db, user, key)
    if not val["ok"]:
        raise ConfigInvalid("The draft has errors. Fix them before testing it.", val["errors"])
    res = {"hash": d["hash"], "ok": True, "at": utcnow(), "by": user.id,
           "preview": t.preview(db, d["payload"], active_payload(db, key), grant)}
    db.config_items.update_one({"_id": key, "draft.hash": d["hash"]}, {"$set": {"draft.test": res}})
    audit(db, user, "config_tested", AUDIT_OBJECT, key, detail={"type": key})
    return res


# ---- publish, activate, roll back ---------------------------------------------------------------------

def _activate(db: Database, user: CurrentUser | None, t: ConfigType, key: str, version: dict, kind: str,
              reason: str | None, archived: bool = False) -> dict:
    """Append an activation (the next `seq`) and a publication record for the fan-out."""
    _writable(db)
    for _ in range(5):
        last = next(_activations(db, key).limit(1), None)
        now = utcnow()
        act = {"_id": new_id("cfa"), "config_id": key, "type": t.key, "seq": (last or {}).get("seq", 0) + 1,
               "version_id": version["_id"], "number": version["number"], "hash": version["hash"], "kind": kind,
               "at": now, "by": user.id if user else None, "by_name": user.name if user else None,
               "reason": reason or None}
        if t.multi:
            act["archived"] = bool(archived)
        try:
            db.config_activations.insert_one(act)
        except DuplicateKeyError:
            continue  # someone activated at the same moment; take the next seq
        db.config_publications.insert_one({
            "_id": act["_id"], "config_id": key, "activation_id": act["_id"], "version_id": version["_id"],
            "home_region": region_of(db), "created_at": now, "delivered": {}, "failed": {}, "attempts": 0,
            "done": False})
        return act
    raise Invalid("The configuration is being changed by someone else. Try again.")


def _refuse(db: Database, user: CurrentUser, key: str, why: str, errors: int = 0) -> None:
    audit(db, user, "config_publish_refused", AUDIT_OBJECT, key, detail={"type": key, "why": why, "errors": errors})


def _new_version(db: Database, user: CurrentUser, t: ConfigType, key: str, payload: dict, source: str,
                 note: str | None, source_version: int | None = None) -> dict:
    _writable(db)
    last = db.config_versions.find_one({"config_id": key}, sort=[("number", -1)])
    version = {"_id": new_id("cfv"), "config_id": key, "type": t.key, "number": (last or {}).get("number", 0) + 1,
               "schema_version": t.schema_version, "payload": payload, "hash": payload_hash(payload),
               "created_at": utcnow(), "created_by": user.id, "created_by_name": user.name, "source": source,
               "source_version": source_version, "note": (note or "").strip()[:REASON_MAX] or None}
    db.config_versions.insert_one(version)
    return version


def publish_payload(db: Database, user: CurrentUser, key: str, payload: dict, note: str | None = None,
                    source: str = "edit", source_version: int | None = None, grant=None) -> dict:
    """Validate, test and publish `payload` as the next version and activate it. Leaves any draft alone.
    Returns the new version."""
    t = registry.get(key)
    _require(db, user, t, key)
    errors, _ = validate_payload(t, payload)
    if errors:
        _refuse(db, user, key, "invalid", len(errors))
        raise ConfigInvalid(errors[0]["message"], errors)
    cur = active(db, key)
    if payload_hash(payload) == (cur["version"] or {}).get("hash"):
        raise Invalid("Nothing has changed since the active version.")
    t.preview(db, payload, cur["payload"], grant)  # the test step: a preview that fails refuses the publish
    version = _new_version(db, user, t, key, payload, source, note, source_version)
    act = _activate(db, user, t, key, version, "publish", note, _archived(cur))
    diffs = changes(t, cur["payload"], payload)
    audit(db, user, "config_published", AUDIT_OBJECT, key, changes=_audit_changes(diffs),
          detail={"type": key, "version": version["number"], "activation": act["seq"], "source": source})
    return version


def publish(db: Database, user: CurrentUser, key: str, note: str | None = None) -> dict:
    """Publish the draft. Refused unless it validates now and was tested in exactly its current form."""
    t = registry.get(key)
    _require(db, user, t, key)
    d = _need_draft(db, key)
    errors, _ = validate_payload(t, d["payload"])
    if errors:
        _refuse(db, user, key, "invalid", len(errors))
        raise ConfigInvalid("The draft has errors, so it cannot be published.", errors)
    if (d.get("test") or {}).get("hash") != d["hash"]:
        _refuse(db, user, key, "untested")
        raise Invalid("Test the draft before publishing it.")
    cur = active(db, key)
    if d["hash"] == (cur["version"] or {}).get("hash"):
        _refuse(db, user, key, "unchanged")
        raise Invalid("Nothing has changed since the active version.")
    version = _new_version(db, user, t, key, d["payload"], d.get("source") or "edit", note, d.get("source_version"))
    act = _activate(db, user, t, key, version, "publish", note, _archived(cur))
    db.config_items.update_one({"_id": key, "draft.hash": d["hash"]}, {"$set": {"draft": None,
                                                                              "updated_at": utcnow()}})
    diffs = changes(t, cur["payload"], d["payload"])
    audit(db, user, "config_published", AUDIT_OBJECT, key, changes=_audit_changes(diffs),
          detail={"type": key, "version": version["number"], "activation": act["seq"],
                  "source": d.get("source") or "edit"})
    return version


def rollback(db: Database, user: CurrentUser, key: str, version_id: str, reason: str | None = None) -> dict:
    """Activate an earlier version again, as a new activation. The version must still be valid."""
    t = registry.get(key)
    _require(db, user, t, key)
    version = db.config_versions.find_one({"_id": version_id, "config_id": key})
    if not version:
        raise LookupError("No such version")
    cur = active(db, key)
    if cur["version"] and cur["version"]["_id"] == version_id:
        raise Invalid(f"Version {version['number']} is already active.")
    if _usable(t, version) is None:
        audit(db, user, "config_rollback_refused", AUDIT_OBJECT, key,
              detail={"type": key, "version": version["number"]})
        raise Invalid(f"Version {version['number']} is not valid under the current rules, so it cannot be "
                      "activated. Start a draft from it and correct it instead.")
    act = _activate(db, user, t, key, version, "rollback", (reason or "").strip()[:REASON_MAX], _archived(cur))
    audit(db, user, "config_rolled_back", AUDIT_OBJECT, key,
          changes=_audit_changes(changes(t, cur["payload"], _usable(t, version))),
          detail={"type": key, "version": version["number"], "from_version": (cur["version"] or {}).get("number"),
                  "activation": act["seq"]})
    return act


def _archived(cur: dict) -> bool:
    return bool((cur.get("activation") or {}).get("archived"))


def set_archived(db: Database, user: CurrentUser, key: str, archived: bool, reason: str | None = None) -> dict:
    """Archive or restore an instance of a multi-instance type: a new activation of the version in force, marked
    archived or not. No version is created or changed."""
    t = registry.get(key)
    if not t.multi:
        raise Invalid("Only configurations with many instances can be archived.")
    _require(db, user, t, key)
    cur = active(db, key)
    if not cur["version"]:
        raise LookupError("No such configuration")
    if _archived(cur) == archived:
        raise Invalid("It is already archived." if archived else "It is not archived.")
    act = _activate(db, user, t, key, cur["version"], "archive" if archived else "restore",
                    (reason or "").strip()[:REASON_MAX], archived)
    audit(db, user, "config_archived" if archived else "config_restored", AUDIT_OBJECT, key,
          detail={"type": t.key, "version": cur["version"]["number"], "activation": act["seq"]})
    return act


def instances(db: Database, type_key: str, limit: int) -> list[dict]:
    """The instances of a multi-instance type in this database, each as `active` gives it (archived included),
    at most `limit`. One aggregation for the latest activations and one read of their versions; an instance whose
    latest version is quarantined falls back to `active`."""
    t = registry.get_type(type_key)
    if not t.multi or not lifecycle_ready(db):
        return []
    latest = [r["act"] for r in db.config_activations.aggregate([
        {"$match": {"type": type_key}}, {"$sort": {"config_id": 1, "seq": -1}},
        {"$group": {"_id": "$config_id", "act": {"$first": "$$ROOT"}}}, {"$sort": {"_id": 1}}, {"$limit": limit}])]
    versions = {v["_id"]: v for v in db.config_versions.find({"_id": {"$in": [a["version_id"] for a in latest]}})}
    out = []
    for act in latest:
        version = versions.get(act["version_id"])
        payload = _usable(t, version)
        cur = ({"activation": act, "version": version, "payload": payload} if payload is not None
               else active(db, act["config_id"]))
        if cur["payload"] is not None:
            out.append({"config_id": act["config_id"], **cur})
    return out


def config_ids(db: Database, limit: int = 2000) -> list[str]:
    """Every configuration in this database: each single type, and each instance of the multi-instance types."""
    out = []
    for t in registry.all_types():
        if t.multi:
            out += sorted(db.config_activations.distinct("config_id", {"type": t.key}))[:limit]
        else:
            out.append(t.key)
    return out


# ---- history -------------------------------------------------------------------------------------------

def history(db: Database, key: str, limit: int = 50) -> dict:
    cur = active(db, key)
    active_id = (cur["version"] or {}).get("_id")
    versions = list(db.config_versions.find({"config_id": key}).sort("number", -1).limit(limit))
    for v in versions:
        v["active"] = v["_id"] == active_id
    return {"versions": versions, "activations": list(_activations(db, key).limit(limit)), "active": cur}


def compare(db: Database, key: str, a_id: str, b_id: str) -> dict:
    t = registry.get(key)
    a = db.config_versions.find_one({"_id": a_id, "config_id": key})
    b = db.config_versions.find_one({"_id": b_id, "config_id": key})
    if not a or not b:
        raise LookupError("No such version")
    return {"a": a, "b": b, "changes": changes(t, a["payload"], b["payload"])}
