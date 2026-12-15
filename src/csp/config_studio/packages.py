"""Versioned export and import packages (PRD §5.2).

A package is a small JSON document: format name and version, configuration type, payload schema version, the
version number it was exported from, the payload, and a SHA-256 checksum over type, schema version and payload.
It carries no tenant, user or record ids, so it can move between tenants.

Import never activates anything: a package that is well formed, intact, migratable to the current schema and valid
becomes the draft, which then goes through test and publish like any other draft. Anything else is refused and the
refusal is audited.
"""
from __future__ import annotations

import json

from pymongo.database import Database

from ..audit import audit
from ..db import utcnow
from ..security import CurrentUser, require
from ..services import Invalid
from . import lifecycle, registry
from .lifecycle import AUDIT_OBJECT, ConfigInvalid, payload_hash

FORMAT = "fake-csp.config-package"
FORMAT_VERSION = 1
MAX_BYTES = 64_000
KEYS = {"format", "format_version", "type", "schema_version", "version", "exported_at", "payload", "sha256"}


def checksum(key: str, schema_version: int, payload: dict) -> str:
    return payload_hash({"type": key, "schema_version": schema_version, "payload": payload})


def export_package(db: Database, user: CurrentUser, key: str, version_id: str | None = None) -> dict:
    t = registry.get(key)
    require(db, user, t.permission)
    version = (db.config_versions.find_one({"_id": version_id, "config_id": key}) if version_id
               else lifecycle.active(db, key)["version"])
    if not version:
        raise LookupError("No such version")
    sv = int(version.get("schema_version") or 1)
    pkg = {"format": FORMAT, "format_version": FORMAT_VERSION, "type": key, "schema_version": sv,
           "version": version["number"], "exported_at": utcnow().isoformat(timespec="seconds"),
           "payload": version["payload"], "sha256": checksum(key, sv, version["payload"])}
    audit(db, user, "config_exported", AUDIT_OBJECT, key, detail={"type": key, "version": version["number"]})
    return pkg


def filename(pkg: dict) -> str:
    return f"{pkg['type']}-v{pkg['version']}.json"


def _refused(db: Database, user: CurrentUser, key: str, why: str) -> None:
    audit(db, user, "config_import_refused", AUDIT_OBJECT, key, detail={"type": key, "why": why})


def import_package(db: Database, user: CurrentUser, key: str, raw: bytes | str) -> dict:
    """Check a package and make it the draft. Returns the draft."""
    t = registry.get(key)
    require(db, user, t.permission, "write")
    if len(raw) > MAX_BYTES:
        _refused(db, user, key, "too_large")
        raise Invalid(f"The file is larger than {MAX_BYTES // 1000} KB.")
    try:
        pkg = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        _refused(db, user, key, "not_json")
        raise Invalid("The file is not a configuration package.") from None
    if not isinstance(pkg, dict) or pkg.get("format") != FORMAT:
        _refused(db, user, key, "not_a_package")
        raise Invalid("The file is not a configuration package.")
    if pkg.get("format_version") != FORMAT_VERSION:
        _refused(db, user, key, "format_version")
        raise Invalid(f"Package format {pkg.get('format_version')!r} is not supported; this application reads "
                      f"format {FORMAT_VERSION}.")
    if set(pkg) - KEYS:
        _refused(db, user, key, "unknown_keys")
        raise Invalid("The package has fields this application does not read: "
                      f"{', '.join(sorted(set(pkg) - KEYS))}.")
    if pkg.get("type") != key:
        _refused(db, user, key, "wrong_type")
        raise Invalid(f"This package is for {pkg.get('type')!r}, not {t.title.lower()}.")
    sv = pkg.get("schema_version")
    payload = pkg.get("payload")
    if not isinstance(sv, int) or isinstance(sv, bool) or not isinstance(payload, dict):
        _refused(db, user, key, "malformed")
        raise Invalid("The package is incomplete.")
    if pkg.get("sha256") != checksum(key, sv, payload):
        _refused(db, user, key, "checksum")
        raise Invalid("The package has been changed or damaged: its checksum does not match.")
    try:
        payload = registry.migrate(t, payload, sv)
    except ValueError as exc:
        _refused(db, user, key, "schema")
        raise Invalid(f"The package cannot be used: {exc}") from None
    errors, _ = lifecycle.validate_payload(t, payload)
    if errors:
        _refused(db, user, key, "invalid")
        raise ConfigInvalid("The package does not pass validation, so it was not imported.", errors)
    version = pkg.get("version") if isinstance(pkg.get("version"), int) else None
    d = lifecycle.save_draft(db, user, key, payload=payload, source="import", source_version=version)
    audit(db, user, "config_imported", AUDIT_OBJECT, key,
          detail={"type": key, "schema_version": sv, "version": version})
    return d
