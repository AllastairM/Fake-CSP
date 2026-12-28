"""The control plane (V2 architecture §5.3; CSP-D-111).

One global database that holds only what is needed to find and enter a tenant: the tenant registry, platform
users (login identity), tenant memberships and platform audit. It never holds CRM records, account data, health,
surveys, configuration content or AI output; those live in the tenant-region databases.

Collections:

* `tenants`: opaque id, name, lifecycle status, home region, `regions` (region -> generated database name and
  cluster key), provisioning progress. A tenant id is a routing key, never proof of access.
* `platform_users`: verified email, name, status. One per person across tenants.
* `tenant_memberships`: platform user -> tenant, with the tenant role, the tenant-administrator flag and the
  tenant user id the person has inside that tenant's databases (CSP-D-114).
* `platform_audit`: platform-level events (provisioning, membership changes, tenant switches, denials). Tenant
  business actions are audited in the tenant database, not here.
* `api_keys`: a tenant's integration keys (V2 Phase 11, CSP-D-192): name, scopes, status, issuer, last use and the
  reference to the key's digest in the secret store. Never the key, never business data.
* `leases`: short-lived locks between processes of a deployment, by name (owner, expiry). Today only the
  development seed at start-up (CSP-D-187). They hold no tenant data.
"""
from __future__ import annotations

from datetime import timedelta

from pymongo import ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..db import new_id, utcnow
from ..security import ROLES

STATUSES = ("provisioning", "active", "suspended", "deprovisioning", "deleted")
MEMBERSHIP_STATUSES = ("active", "invited", "disabled")

INDEXES: dict[str, list[tuple[list[tuple[str, int]], dict]]] = {
    "tenants": [([("status", 1)], {}), ([("name", 1)], {"unique": True})],
    "platform_users": [([("email", 1)], {"unique": True})],
    "tenant_memberships": [([("tenant_id", 1), ("platform_user_id", 1)], {"unique": True}),
                           ([("platform_user_id", 1), ("status", 1)], {}),
                           ([("tenant_id", 1), ("tenant_user_id", 1)], {"unique": True})],
    "platform_audit": [([("at", -1)], {}), ([("tenant_id", 1), ("at", -1)], {})],
    "api_keys": [([("tenant_id", 1), ("status", 1)], {})],
}


class ControlPlane:
    def __init__(self, db: Database):
        self.db = db

    def ensure_schema(self) -> None:
        for coll, specs in INDEXES.items():
            for keys, opts in specs:
                self.db[coll].create_index(keys, **opts)
        self.retire_unknown_roles()

    def acquire_lease(self, name: str, owner: str, ttl: timedelta) -> bool:
        """Take the lease `name` for `owner` if it is free, expired or already `owner`'s. False when another owner
        holds it. An expired lease is taken over, so a crashed holder blocks others for at most `ttl`."""
        now = utcnow()
        try:
            got = self.db.leases.find_one_and_update(
                {"_id": name, "$or": [{"owner": None}, {"expires_at": {"$lt": now}}, {"owner": owner}]},
                {"$set": {"owner": owner, "acquired_at": now, "expires_at": now + ttl}},
                upsert=True, return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:  # held by someone else: the upsert tried to insert a second document with this id
            return False
        return got is not None

    def release_lease(self, name: str, owner: str) -> None:
        self.db.leases.update_one({"_id": name, "owner": owner}, {"$set": {"owner": None, "expires_at": None}})

    def retire_unknown_roles(self) -> int:
        """Disable memberships whose role no longer exists (V2 Phase 9: `sales`, CSP-D-171). Idempotent; each one is
        audited. The tenant user is deactivated by tenant migration step 10."""
        n = 0
        for m in self.db.tenant_memberships.find({"role": {"$nin": list(ROLES)}, "status": {"$ne": "disabled"}}):
            self.db.tenant_memberships.update_one({"_id": m["_id"]}, {"$set": {
                "status": "disabled", "retired_role": m.get("role"), "updated_at": utcnow()}})
            self.audit(None, "membership_role_retired", m["tenant_id"], {"membership_id": m["_id"], "role": m.get("role")})
            n += 1
        return n

    # ---- tenants --------------------------------------------------------------------------------
    def tenant(self, tenant_id: str | None) -> dict | None:
        if not tenant_id or not isinstance(tenant_id, str) or len(tenant_id) > 64:
            return None
        return self.db.tenants.find_one({"_id": tenant_id})

    def tenants(self, status: str | None = None) -> list[dict]:
        q = {"status": status} if status else {}
        return list(self.db.tenants.find(q).sort("name", 1))

    def set_status(self, tenant_id: str, status: str, actor: str | None, reason: str = "") -> dict:
        if status not in STATUSES:
            raise ValueError(f"unknown tenant status {status}")
        doc = self.db.tenants.find_one_and_update({"_id": tenant_id}, {"$set": {"status": status,
                                                                               "updated_at": utcnow()}},
                                                  return_document=ReturnDocument.AFTER)
        if doc is None:
            raise LookupError(tenant_id)
        self.audit(actor, "tenant_status", tenant_id, {"status": status, "reason": reason[:200]})
        return doc

    # ---- platform users -------------------------------------------------------------------------
    def platform_user(self, user_id: str | None) -> dict | None:
        return self.db.platform_users.find_one({"_id": user_id}) if user_id else None

    def platform_user_by_email(self, email: str) -> dict | None:
        return self.db.platform_users.find_one({"email": (email or "").strip().lower()})

    def ensure_platform_user(self, email: str, name: str, synthetic: bool = False) -> dict:
        email = email.strip().lower()
        now = utcnow()
        return self.db.platform_users.find_one_and_update(
            {"email": email},
            {"$setOnInsert": {"_id": new_id("pu"), "email": email, "status": "active", "created_at": now,
                              "synthetic": synthetic},
             "$set": {"name": name, "updated_at": now}},
            upsert=True, return_document=ReturnDocument.AFTER)

    # ---- memberships ----------------------------------------------------------------------------
    def membership(self, tenant_id: str, platform_user_id: str) -> dict | None:
        return self.db.tenant_memberships.find_one({"tenant_id": tenant_id, "platform_user_id": platform_user_id})

    def memberships_of(self, platform_user_id: str, active_only: bool = True) -> list[dict]:
        q: dict = {"platform_user_id": platform_user_id}
        if active_only:
            q["status"] = "active"
        return list(self.db.tenant_memberships.find(q))

    def members(self, tenant_id: str) -> list[dict]:
        return list(self.db.tenant_memberships.find({"tenant_id": tenant_id}))

    def add_membership(self, tenant_id: str, platform_user_id: str, tenant_user_id: str, role: str,
                       is_admin: bool = False, actor: str | None = None, status: str = "active") -> dict:
        if role not in ROLES:
            raise ValueError(f"unknown role {role}")
        if status not in MEMBERSHIP_STATUSES:
            raise ValueError(f"unknown membership status {status}")
        now = utcnow()
        doc = self.db.tenant_memberships.find_one_and_update(
            {"tenant_id": tenant_id, "platform_user_id": platform_user_id},
            {"$setOnInsert": {"_id": new_id("mbr"), "tenant_id": tenant_id, "platform_user_id": platform_user_id,
                              "created_at": now},
             "$set": {"tenant_user_id": tenant_user_id, "role": role, "is_admin": bool(is_admin), "status": status,
                      "updated_at": now}},
            upsert=True, return_document=ReturnDocument.AFTER)
        self.audit(actor, "membership_set", tenant_id, {"membership_id": doc["_id"], "role": role,
                                                        "is_admin": bool(is_admin), "status": status})
        return doc

    # ---- platform audit -------------------------------------------------------------------------
    def audit(self, actor: str | None, action: str, tenant_id: str | None, detail: dict | None = None) -> None:
        from .. import log
        self.db.platform_audit.insert_one({"_id": new_id("pau"), "at": utcnow(), "actor": actor or "system",
                                           "action": action, "tenant_id": tenant_id, "detail": detail or {},
                                           "request_id": log.REQUEST_ID.get()})
