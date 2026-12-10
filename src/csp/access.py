"""CRM access grants (docs/phase-1/ROLE_MAPPING.md section 4; P1-AD-09, P1-AD-10).

The CSP shows cached CRM data, and every CSP record attached to an account, only
to people the CRM lets see that account. It learns this from the person's access
grant (`GET /me/access`, contract 1.1.0):

* `account_scope`: `all`, `assigned` (the listed `account_ids`) or `none`;
* `object_scopes`: per object (contacts, renewals and so on), `all`, `assigned` or
  `none`, so the CRM's object rules apply to the cache too (a support user sees an
  account but not its renewals);
* `field_classes`: whether COMMERCIAL fields (ARR, billing) may be shown.

Grants are stored in `access_grants` for at most 15 minutes and **fail closed**: with
no valid grant a person sees no account data. CRM events that can change access
(`user.updated`, `access.changed`, `account.owners_changed`,
`account.hierarchy_changed`) and confirmed CSM reassignments expire grants at once.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pymongo.database import Database

from .crm_client import Acting, CrmClient, CrmForbidden, CrmNotLinked
from .db import as_utc, utcnow
from .security import CurrentUser

GRANT_TTL = timedelta(minutes=15)

# CRM COMMERCIAL field class, per cached object (ROLE_MAPPING section 5)
COMMERCIAL_FIELDS: dict[str, tuple[str, ...]] = {
    "account": ("arr_usd", "billing_status"),
    "subscription": ("arr_usd",),
    "contract": ("arr_usd", "total_value_usd"),
    "renewal": ("current_arr_usd", "expected_arr_usd", "renewal_arr_usd"),
    "arr_movement": ("arr_usd", "amount", "fx_rate"),
    "opportunity": ("amount_usd",),
}


@dataclass(frozen=True)
class Grant:
    user_id: str
    scope: str = "none"  # all | assigned | none
    account_ids: frozenset[str] = frozenset()
    field_classes: frozenset[str] = frozenset()
    object_scopes: dict[str, str] = field(default_factory=dict)
    crm_role: str | None = None
    expires_at: datetime | None = None
    reason: str | None = None  # why it is empty: not_linked, crm_denied

    @property
    def commercial(self) -> bool:
        return "COMMERCIAL" in self.field_classes

    def object_scope(self, obj: str) -> str:
        """all / assigned / none for `obj`; never wider than the account scope. Missing means none."""
        if self.scope == "none":
            return "none"
        if obj == "account":
            return self.scope
        s = self.object_scopes.get(obj, "none")
        if obj == "product":  # the catalog is not tied to accounts
            return s if s in ("all", "none") else "none"
        if s == "all" and self.scope == "assigned":
            return "assigned"
        return s if s in ("all", "assigned") else "none"

    def sees(self, account_id: str, obj: str = "account") -> bool:
        s = self.object_scope(obj)
        return s == "all" or (s == "assigned" and account_id in self.account_ids)

    def account_filter(self, obj: str = "account", key: str = "account_id") -> dict | None:
        """Mongo filter on `key` for the accounts where `obj` is visible; None when nothing is."""
        s = self.object_scope(obj)
        if s == "all":
            return {}
        if s == "assigned":
            return {key: {"$in": sorted(self.account_ids)}}
        return None

    def redact(self, obj: str, record: dict | None) -> dict | None:
        """A copy of a cached record with COMMERCIAL fields hidden when the grant lacks the class."""
        if record is None:
            return None
        out = copy.deepcopy(record)
        hidden = [f for f in COMMERCIAL_FIELDS.get(obj, ()) if not self.commercial]
        for f in hidden:
            out[f] = None
        out["redacted_fields"] = sorted(set(out.get("redacted_fields") or []) | set(hidden))
        return out


def _from_doc(doc: dict) -> Grant:
    return Grant(user_id=doc["_id"], scope=doc["account_scope"], account_ids=frozenset(doc.get("account_ids") or []),
                 field_classes=frozenset(doc.get("field_classes") or []), object_scopes=doc.get("object_scopes") or {},
                 crm_role=doc.get("crm_role"), expires_at=as_utc(doc.get("expires_at")))


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def grant_for(db: Database, crm: CrmClient, user: CurrentUser, now: datetime | None = None) -> Grant:
    """The user's current grant: the stored one while valid, else a fresh one from the CRM.

    CrmUnavailable propagates when the CRM cannot be reached and no valid grant is stored (fail closed).
    """
    now = now or utcnow()
    if not user.crm_user_id:
        return Grant(user.id, reason="not_linked")
    doc = db.access_grants.find_one({"_id": user.id})
    if (doc and not doc.get("stale") and doc.get("crm_user_id") == user.crm_user_id
            and as_utc(doc["expires_at"]) > now):
        return _from_doc(doc)
    acting = Acting(user.crm_user_id, user.email, "user", user.id)
    try:
        g = crm.get_access(acting)
    except (CrmForbidden, CrmNotLinked):  # the CRM no longer accepts this person: show nothing
        db.access_grants.delete_one({"_id": user.id})
        return Grant(user.id, reason="crm_denied")
    expires = min(_parse(g.get("expires_at")) or now + GRANT_TTL, now + GRANT_TTL)
    doc = {"_id": user.id, "crm_user_id": user.crm_user_id, "account_scope": g["account_scope"],
           "account_ids": list(g.get("account_ids") or []), "field_classes": list(g.get("field_classes") or []),
           "object_scopes": dict(g.get("object_scopes") or {}), "crm_role": g.get("crm_role"),
           "etag": g.get("etag"), "fetched_at": now, "expires_at": expires, "purge_at": expires + timedelta(days=1),
           "stale": False}
    db.access_grants.replace_one({"_id": user.id}, doc, upsert=True)
    return _from_doc(doc)


def expire(db: Database, crm_user_ids: list[str] | None = None, assigned_only: bool = False) -> int:
    """Mark grants stale so the next request fetches a new one. With no arguments, every grant."""
    query: dict = {}
    if crm_user_ids is not None:
        query["crm_user_id"] = {"$in": list(crm_user_ids)}
    if assigned_only:
        query["account_scope"] = "assigned"
    return db.access_grants.update_many(query, {"$set": {"stale": True}}).modified_count
