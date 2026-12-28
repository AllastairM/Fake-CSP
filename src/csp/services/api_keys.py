"""Per-tenant API keys for integrations (V2 Phase 11, CSP-D-178, CSP-D-192).

A tenant administrator issues a key for one integration, with a name and its scopes: read or read-write per object
of the first data-management group (`security.API_SCOPE_OBJECTS`: tasks, activities, success plans, survey
contacts). The key is shown once. Its record lives in the control plane (`api_keys`: tenant, name, scopes, status,
the secret reference, who issued and revoked it, when it was last used), because a key is an identity that must be
found before any tenant database is opened. Its value is never stored: the SHA-256 digest of the key goes to the
secret store (CSP-D-164) under the tenant, and only the reference is kept.

**Authentication** (`authenticate`): the key names its record (`cspk_<key id>_<secret>`). The record must be active
and its tenant active, and the key's digest must match the one in the secret store, resolved for that tenant only
(`secrets.resolve(ref, tenant_id)`), so a key can never be read for or used in another tenant. The tenant always
comes from the key's record, never from the request. Revocation takes effect on the next call: the record's status
is read every time; only the digest is cached, for a few minutes, to spare the secret store.

The key acts as its own integration identity (`identity`): a `CurrentUser` whose `scopes` are exactly the key's,
seeing every account of its tenant in the cell's region (as the CSP's integration user does). Every call is audited
in the tenant database (`api_call`, with method, route and status) and refusals in the platform audit.
"""
from __future__ import annotations

import hashlib
import re
import secrets as pysecrets
import time
from dataclasses import dataclass
from datetime import timedelta

from pymongo.database import Database

from ..access import Grant
from ..audit import audit
from ..db import as_utc, new_id, utcnow
from ..security import API_LEVELS, API_SCOPE_OBJECTS, CurrentUser
from ..tenancy import secrets
from ..tenancy.control import ControlPlane
from . import Invalid

TOKEN = re.compile(r"^cspk_(apk_[0-9a-f]{12})_([A-Za-z0-9_-]{40,64})$")
MAX_KEYS = 20  # active keys per tenant
DIGEST_TTL = 300  # seconds a resolved digest is reused in this process
LAST_USED_EVERY = timedelta(minutes=1)  # how often a key's last use is written
_digests: dict[str, tuple[float, str]] = {}


class KeyRefused(Exception):
    """The key is unknown, malformed, revoked, of an inactive tenant, or does not match. Callers answer 401 and never
    say which."""

    def __init__(self, reason: str, key_id: str | None = None, tenant_id: str | None = None):
        super().__init__(reason)
        self.reason, self.key_id, self.tenant_id = reason, key_id, tenant_id


@dataclass(frozen=True)
class KeyAuth:
    key: dict
    tenant_id: str


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def scope_label(scopes: dict) -> str:
    names = {"tasks": "Tasks", "activities": "Activities", "success_plans": "Success plans",
             "survey_contacts": "Survey preferences"}
    return ", ".join(f"{names[k]} ({'read and write' if v == 'write' else 'read'})" for k, v in sorted(scopes.items())
                     ) or "none"


def clean_scopes(form: dict) -> dict:
    """{api object: "read" | "write"} from a form or JSON body; at least one."""
    raw = form.get("scopes") if isinstance(form.get("scopes"), dict) else {
        k: form.get(f"scope_{k}") for k in API_SCOPE_OBJECTS}
    out = {}
    for k, v in (raw or {}).items():
        if k not in API_SCOPE_OBJECTS:
            raise Invalid(f"Unknown scope {str(k)[:40]}.")
        if v in (None, "", "none"):
            continue
        if v not in API_LEVELS:
            raise Invalid("Each scope is read or write.")
        out[k] = v
    if not out:
        raise Invalid("Give the key at least one scope.")
    return out


def keys(control: ControlPlane, tenant_id: str) -> list[dict]:
    return list(control.db.api_keys.find({"tenant_id": tenant_id}, {"secret_ref": 0}).sort("created_at", -1))


def issue(control: ControlPlane, db: Database, tenant_id: str, user: CurrentUser, form: dict) -> tuple[dict, str]:
    """A new key for the tenant. Returns (record, key); the key is shown once and never again."""
    if not user.is_admin or user.is_api_key:
        raise PermissionError("tenant administrators only")
    name = str(form.get("name") or "").strip()
    if not 1 <= len(name) <= 80:
        raise Invalid("Name the key after the integration that will use it (up to 80 characters).")
    scopes = clean_scopes(form)
    if control.db.api_keys.count_documents({"tenant_id": tenant_id, "status": "active"}) >= MAX_KEYS:
        raise Invalid(f"A workspace has at most {MAX_KEYS} active keys. Revoke one you no longer use first.")
    if control.db.api_keys.find_one({"tenant_id": tenant_id, "status": "active", "name": name}):
        raise Invalid("An active key already has that name.")
    key_id = new_id("apk")
    token = f"cspk_{key_id}_{pysecrets.token_urlsafe(36)}"
    ref = secrets.put(tenant_id, key_id, "digest", _digest(token))
    now = utcnow()
    doc = {"_id": key_id, "tenant_id": tenant_id, "name": name, "scopes": scopes, "status": "active",
           "secret_ref": ref, "hint": token[-4:], "created_at": now, "created_by": user.id,
           "created_by_name": user.name, "last_used_at": None, "revoked_at": None, "revoked_by": None}
    control.db.api_keys.insert_one(doc)
    audit(db, user, "api_key_issued", "api_key", key_id, detail={"name": name, "scopes": scope_label(scopes)})
    control.audit(user.id, "api_key_issued", tenant_id, {"key_id": key_id})
    return {k: v for k, v in doc.items() if k != "secret_ref"}, token


def revoke(control: ControlPlane, db: Database, tenant_id: str, user: CurrentUser, key_id: str) -> dict:
    if not user.is_admin or user.is_api_key:
        raise PermissionError("tenant administrators only")
    doc = control.db.api_keys.find_one({"_id": key_id, "tenant_id": tenant_id})
    if doc is None:
        raise LookupError(key_id)
    if doc["status"] != "active":
        raise Invalid("This key is already revoked.")
    control.db.api_keys.update_one({"_id": key_id, "tenant_id": tenant_id}, {"$set": {
        "status": "revoked", "revoked_at": utcnow(), "revoked_by": user.id, "revoked_by_name": user.name}})
    try:
        secrets.delete(doc.get("secret_ref"), tenant_id)
    except secrets.SecretError:
        pass  # the record is revoked either way; a digest left behind matches no active key
    _digests.pop(key_id, None)
    audit(db, user, "api_key_revoked", "api_key", key_id, detail={"name": doc["name"]})
    control.audit(user.id, "api_key_revoked", tenant_id, {"key_id": key_id})
    return control.db.api_keys.find_one({"_id": key_id}, {"secret_ref": 0})


def authenticate(control: ControlPlane, token: str | None) -> KeyAuth:
    m = TOKEN.match(token or "")
    if not m:
        raise KeyRefused("malformed")
    key_id = m.group(1)
    doc = control.db.api_keys.find_one({"_id": key_id})
    if doc is None:
        raise KeyRefused("unknown", key_id)
    tenant_id = doc["tenant_id"]
    if doc.get("status") != "active":
        raise KeyRefused("revoked", key_id, tenant_id)
    tenant = control.tenant(tenant_id)
    if not tenant or tenant.get("status") != "active":
        raise KeyRefused("tenant_inactive", key_id, tenant_id)
    cached = _digests.get(key_id)
    if cached and cached[0] > time.monotonic():
        expected = cached[1]
    else:
        try:
            expected = secrets.resolve(doc.get("secret_ref"), tenant_id) or ""
        except secrets.SecretError:
            raise KeyRefused("secret_unavailable", key_id, tenant_id) from None
        _digests[key_id] = (time.monotonic() + DIGEST_TTL, expected)
    if not expected or not pysecrets.compare_digest(_digest(token), expected):
        raise KeyRefused("mismatch", key_id, tenant_id)
    now = utcnow()
    last = doc.get("last_used_at")
    if last is None or now - as_utc(last) > LAST_USED_EVERY:
        control.db.api_keys.update_one({"_id": key_id}, {"$set": {"last_used_at": now}})
    return KeyAuth(key=doc, tenant_id=tenant_id)


def identity(key: dict) -> CurrentUser:
    """The key's integration identity: its scopes only, no role, never an administrator."""
    scopes = frozenset((API_SCOPE_OBJECTS[k], v) for k, v in (key.get("scopes") or {}).items()
                       if k in API_SCOPE_OBJECTS and v in API_LEVELS)
    return CurrentUser(id=key["_id"], name=f"API key “{key['name']}”", email="", role="integration",
                       is_admin=False, scopes=scopes)


def grant(key: dict) -> Grant:
    """What the key sees: every account of its tenant in this region and their contacts, as the CSP's integration
    user does; no commercial fields."""
    return Grant(user_id=key["_id"], scope="all", object_scopes={"account": "all", "contact": "all"})


def clear_cache() -> None:  # tests
    _digests.clear()
