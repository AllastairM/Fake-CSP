"""Configuration types (architecture §11.1, §11.3).

A type says how its payload is read from a form, validated (field-level errors and warnings), previewed, migrated
between schema versions and seeded. The lifecycle never interprets a payload itself, and a payload never holds code,
queries or expressions: it is plain data that the type's validators accept or refuse.

Most types have one tenant-wide configuration whose id is the type's key (revenue settings). A **multi-instance**
type (V2 Phase 4: dashboards, CSP-D-135) has many, each with the id `<key>:<instance>`; each instance has its own
versions and activations, can be archived and restored, and is edited on its own module pages, not in the studio.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from pymongo.database import Database

Issue = dict  # {"field": dotted path or "", "message": text fit to show}


@dataclass(frozen=True)
class ConfigType:
    key: str  # also the configuration id: one tenant-wide configuration per type for now
    title: str
    permission: str  # csp.security object: read to view, write to edit, publish and roll back
    schema_version: int
    fields: tuple[tuple[str, str], ...]  # (dotted path, label), for comparing versions and history
    defaults: Callable[[], dict]
    from_form: Callable[[dict], dict]
    validate: Callable[[dict], tuple[list[Issue], list[Issue]]]  # (errors, warnings)
    preview: Callable[[Database, dict, dict | None, object], dict]  # (db, draft, active payload, grant) -> figures
    legacy: Callable[[Database], tuple[dict, int] | None] = lambda db: None  # V1 settings to start from
    migrations: dict[int, Callable[[dict], dict]] = field(default_factory=dict)  # from schema N to N+1
    page: str = ""  # the module page that uses it
    max_bytes: int = 32_000
    multi: bool = False  # many configurations of this type, ids "<key>:<instance>" (CSP-D-135)
    # instance-level check for a multi-instance type: (db, user, config id, action) -> None or raise Forbidden
    authorize: Callable[[Database, object, str, str], None] | None = None

    @property
    def studio(self) -> bool:
        """Listed and edited in the Configuration Studio (multi-instance types have their own pages)."""
        return not self.multi


_TYPES: dict[str, ConfigType] = {}
_INSTANCE = re.compile(r"^[a-z0-9_]{4,40}$")


def register(t: ConfigType) -> ConfigType:
    _TYPES[t.key] = t
    return t


def _load() -> None:
    from ..services import dashboards, prompts, revenue, survey_branding  # noqa: F401  (register their types)


def get(key: str) -> ConfigType:
    """The type of configuration `key`: a single type's key, or `<key>:<instance>` of a multi-instance type."""
    _load()
    base, sep, instance = key.partition(":")
    t = _TYPES.get(base)
    if t is None or bool(sep) != t.multi or (sep and not _INSTANCE.match(instance)):
        raise LookupError("No such configuration")
    return t


def get_type(key: str) -> ConfigType:
    """A type by its key, multi-instance types included."""
    _load()
    if key not in _TYPES:
        raise LookupError("No such configuration")
    return _TYPES[key]


def instance_id(t: ConfigType, instance: str) -> str:
    if not t.multi or not _INSTANCE.match(instance or ""):
        raise LookupError("No such configuration")
    return f"{t.key}:{instance}"


def all_types() -> list[ConfigType]:
    _load()
    return sorted(_TYPES.values(), key=lambda t: t.title)


def migrate(t: ConfigType, payload: dict, schema_version: int) -> dict:
    """Bring a payload to the type's current schema. Raises ValueError when it cannot (quarantined)."""
    if schema_version > t.schema_version:
        raise ValueError(f"Schema version {schema_version} is newer than this application supports "
                         f"({t.schema_version}).")
    out = dict(payload)
    for v in range(schema_version, t.schema_version):
        step = t.migrations.get(v)
        if step is None:
            raise ValueError(f"No migration from schema version {v}.")
        out = step(out)
    return out


def get_path(payload: dict, path: str):
    cur = payload
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur
