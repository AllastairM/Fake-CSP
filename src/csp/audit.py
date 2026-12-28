"""Audit log: who did what, when, to which record.

Values of restricted fields are never written to the log, only the field name.
CRM data is not copied into audit entries; only CRM record ids.
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from pymongo.database import Database

from .db import new_id, utcnow
from .log import REQUEST_ID

SYSTEM_ACTOR = {"id": "system", "name": "System automation"}

# Where a change came from (addendum §7, V2 Phase 11): "ui" for pages, "api" for API calls (a person's session or an
# API key), "import" for a CSV import, "system" for background work. Set per request or import; stored on every entry.
SOURCE: ContextVar[str | None] = ContextVar("audit_source", default=None)

# Field names whose values must never reach the audit log.
REDACTED_FIELDS = frozenset({"phi_notes", "content", "engineering_notes", "call_content", "quota_usd",
                             "contains_phi", "crm_service_key", "crm_service_token", "crm_assertion_key",
                             "crm_event_secret", "assertion", "secret_key", "token"})


def _actor(user: Any) -> dict:
    if user is None:
        return SYSTEM_ACTOR
    if isinstance(user, dict):
        return {"id": user.get("id") or user.get("_id"), "name": user.get("name")}
    return {"id": user.id, "name": user.name}


def _safe(key: str, value: Any) -> Any:
    if key in REDACTED_FIELDS:
        return "[redacted]"
    if isinstance(value, (dict, list)):
        return "[structured]"
    if isinstance(value, str) and len(value) > 120:
        return value[:117] + "..."
    return value


def diff(before: dict | None, after: dict) -> dict:
    before = before or {}
    changes = {}
    for key, new in after.items():
        if key.startswith("_") or key in {"updated_at", "updated_by"}:
            continue
        old = before.get(key)
        if old != new:
            changes[key] = {"from": _safe(key, old), "to": _safe(key, new)}
    return changes


def audit(db: Database, user: Any, action: str, obj: str, record_id: str | None,
          changes: dict | None = None, detail: dict | None = None) -> None:
    actor = _actor(user)
    db.audit_log.insert_one({
        "_id": new_id("aud"),
        "at": utcnow(),
        "actor_id": actor["id"],
        "actor_name": actor["name"],
        "action": action,
        "object": obj,
        "record_id": record_id,
        "changes": changes or {},
        "detail": {k: _safe(k, v) for k, v in (detail or {}).items()},
        "request_id": REQUEST_ID.get(),
        "source": SOURCE.get() or ("system" if user is None else "ui"),
    })
