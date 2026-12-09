"""MongoDB access for the CSP's own database.

Uses a real MongoDB when MONGODB_URI is set and an in-memory `mongomock`
stand-in otherwise (development/tests only). The CSP never connects to the
CRM's database: CRM data arrives only through `csp.crm_client`.

Collections, indexes and validators are defined here so the schema is
documented in one place. See docs/phase-1/CSP_DATA_MODEL.md for planned collections.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import mongomock
import pymongo
from pymongo.database import Database

_client = None
_db: Database | None = None

# collection -> list of (keys, options)
INDEXES: dict[str, list[tuple[list[tuple[str, int]], dict]]] = {
    "users": [([("email", 1)], {"unique": True}), ([("crm_user_id", 1)], {"unique": True, "sparse": True})],
    "crm_users": [([("email", 1)], {"unique": True})],
    "audit_log": [([("at", -1)], {}), ([("record_id", 1)], {}), ([("actor_id", 1)], {}), ([("request_id", 1)], {})],
}

# Minimal $jsonSchema validators applied on a real MongoDB (mongomock ignores them).
VALIDATORS: dict[str, dict] = {
    "users": {"$jsonSchema": {"bsonType": "object", "required": ["_id", "email", "name", "role", "active"],
                              "properties": {"email": {"bsonType": "string"}, "active": {"bsonType": "bool"},
                                             "is_admin": {"bsonType": "bool"}}}},
    "audit_log": {"$jsonSchema": {"bsonType": "object", "required": ["_id", "at", "actor_id", "action", "object"]}},
}


def new_id(prefix: str) -> str:
    """Immutable internal identifier: never a name or email."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def connect(uri: str | None, db_name: str) -> Database:
    global _client, _db
    if uri:
        _client = pymongo.MongoClient(uri, tz_aware=True)
    else:
        _client = mongomock.MongoClient(tz_aware=True)
    _db = _client[db_name]
    ensure_schema(_db, real=bool(uri))
    return _db


def get_db() -> Database:
    if _db is None:
        raise RuntimeError("Database not connected; call csp.db.connect() first")
    return _db


def ensure_schema(db: Database, real: bool) -> None:
    for coll, specs in INDEXES.items():
        for keys, opts in specs:
            db[coll].create_index(keys, **opts)
    if real:
        existing = set(db.list_collection_names())
        for coll, validator in VALIDATORS.items():
            if coll not in existing:
                db.create_collection(coll)
            db.command("collMod", coll, validator=validator, validationLevel="moderate")
