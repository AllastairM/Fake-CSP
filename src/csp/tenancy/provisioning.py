"""Tenant provisioning (V2 architecture §12; guide V2 Phase 1).

`provision` is idempotent and resumable. Progress is recorded on the tenant (`provisioning.steps`), so a call that
stopped part-way continues where it left off, and a call for a tenant that is already active changes nothing. A
tenant becomes `active` only after every step has passed; until then the provider refuses it.

Steps, per region: create the database (by name, generated here from the opaque tenant id), run the schema
migrations, write the tenant marker, store the CRM connection settings, add the starter configuration. Then the
owner membership, then `active`.
"""
from __future__ import annotations

import re

from ..db import migrations, new_id, utcnow
from .control import ControlPlane
from .crm import set_connection
from .platform import Platform

REGION_CODES = {"us-east-1": "use1", "eu-west-1": "euw1", "local": "local"}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .,&()'-]{1,79}$")


class ProvisioningError(RuntimeError):
    pass


def db_name(tenant_id: str, region: str) -> str:
    """Generated, never taken from input: `csp_t_<tenant hex>_<region code>`."""
    return f"csp_t_{tenant_id.removeprefix('tnt_')}_{REGION_CODES[region]}"


def _done(control: ControlPlane, tenant_id: str, step: str) -> bool:
    t = control.tenant(tenant_id) or {}
    return bool(((t.get("provisioning") or {}).get("steps") or {}).get(step))


def _mark(control: ControlPlane, tenant_id: str, step: str) -> None:
    control.db.tenants.update_one({"_id": tenant_id}, {"$set": {f"provisioning.steps.{step}": utcnow(),
                                                               "updated_at": utcnow()}})


def provision(platform: Platform, name: str, *, regions: list[str], home_region: str, crm: dict,
              owner: dict | None = None, actor: str | None = None, synthetic: bool = False,
              starter: bool = True, activate: bool = True) -> dict:
    """Create (or finish creating) a tenant. `crm` holds the CRM connection settings (`csp.tenancy.crm`);
    `owner` is {"email", "name", "role"} for the first tenant administrator. With `activate=False` the tenant's
    databases are prepared and it stays `provisioning` (the V1 migration fills them, then `activate`s)."""
    control = platform.control
    if not _NAME.match(name or ""):
        raise ProvisioningError("A tenant name is 2 to 80 letters, digits, spaces or simple punctuation")
    if not regions or home_region not in regions or any(r not in REGION_CODES for r in regions):
        raise ProvisioningError("Regions must be known and include the home region")
    tenant = control.db.tenants.find_one({"name": name})
    if tenant and tenant["status"] not in ("provisioning", "active"):
        raise ProvisioningError(f"Tenant {name} exists and is {tenant['status']}")
    if tenant is None:
        tid = new_id("tnt")
        control.db.tenants.insert_one({
            "_id": tid, "name": name, "status": "provisioning", "home_region": home_region,
            "regions": {r: {"db_name": db_name(tid, r), "cluster": "default"} for r in regions},
            "provisioning": {"started_at": utcnow(), "steps": {}}, "created_at": utcnow(), "updated_at": utcnow(),
            "created_by": actor or "system", "synthetic": synthetic})
        control.audit(actor, "tenant_provisioning_started", tid, {"regions": regions})
        tenant = control.tenant(tid)
    tid = tenant["_id"]
    if tenant["status"] == "active":
        return tenant

    for region, route in tenant["regions"].items():
        db = platform.provider.client(route.get("cluster") or "default")[route["db_name"]]
        if not _done(control, tid, f"schema:{region}"):
            migrations.migrate(db)
            _mark(control, tid, f"schema:{region}")
        if not _done(control, tid, f"marker:{region}"):
            db.meta.update_one({"_id": "tenant"}, {"$set": {"tenant_id": tid, "region": region,
                                                           "home_region": tenant["home_region"],
                                                           "synthetic": bool(tenant.get("synthetic")),
                                                           "created_at": utcnow()}}, upsert=True)
            _mark(control, tid, f"marker:{region}")
        if not _done(control, tid, f"crm:{region}"):
            set_connection(db, **crm)
            _mark(control, tid, f"crm:{region}")
        if starter and not _done(control, tid, f"starter:{region}"):
            from ..services import health_alerts, health_models, playbook_library, survey_library
            health_models.ensure_default(db)
            health_alerts.ensure_defaults(db)
            playbook_library.ensure(db)
            survey_library.ensure(db)  # home region only; the others receive the starters by fan-out
            if region == tenant["home_region"]:
                from ..services import survey_questions
                survey_questions.ensure_starters(db)
            _mark(control, tid, f"starter:{region}")

    if owner and not _done(control, tid, "owner"):
        add_member(platform, tid, owner["email"], owner["name"], owner.get("role", "cs_ops"), is_admin=True,
                   actor=actor, allow=("provisioning",))
        _mark(control, tid, "owner")
    _mark(control, tid, "prepared")
    if not activate:
        return control.tenant(tid)
    return activate_tenant(platform, tid, actor)


def activate_tenant(platform: Platform, tenant_id: str, actor: str | None = None) -> dict:
    """Make a prepared tenant `active` (every provisioning step must have passed)."""
    control = platform.control
    tenant = control.tenant(tenant_id)
    if tenant and tenant["status"] == "active":
        return tenant
    if not tenant or tenant["status"] != "provisioning" or not _done(control, tenant_id, "prepared"):
        raise ProvisioningError("The tenant is not prepared")
    control.db.tenants.update_one({"_id": tenant_id}, {"$set": {
        "status": "active", "provisioning.finished_at": utcnow(), "updated_at": utcnow(),
        "schema_version": {r: migrations.LATEST for r in tenant["regions"]}}})
    control.audit(actor, "tenant_provisioned", tenant_id, {})
    return control.tenant(tenant_id)


def add_member(platform: Platform, tenant_id: str, email: str, name: str, role: str, *, is_admin: bool = False,
               tenant_user_id: str | None = None, actor: str | None = None, timezone: str = "America/New_York",
               department: str | None = None, synthetic: bool = False,
               allow: tuple[str, ...] = ("active",)) -> dict:
    """Give a person a membership and a tenant user record in each of the tenant's regional databases
    (CSP-D-114, CSP-D-116). The membership is authoritative for role and administrator; the tenant user record
    carries a copy of both so V1 services that list users by role keep working (CSP-D-117)."""
    control = platform.control
    tenant = control.tenant(tenant_id)
    if not tenant or tenant["status"] not in allow + ("provisioning",):
        raise ProvisioningError("tenant unavailable")
    person = control.ensure_platform_user(email, name, synthetic=synthetic)
    existing = control.membership(tenant_id, person["_id"])
    uid = (existing or {}).get("tenant_user_id") or tenant_user_id or new_id("csu")
    now = utcnow()
    for route in tenant["regions"].values():
        db = platform.provider.client(route.get("cluster") or "default")[route["db_name"]]
        fields = {"name": name, "email": person["email"], "role": role, "is_admin": bool(is_admin), "active": True,
                  "platform_user_id": person["_id"], "timezone": timezone, "updated_at": now}
        if department:
            fields["department"] = department
        if synthetic:
            fields["synthetic"] = True
        db.users.update_one({"_id": uid}, {"$set": fields, "$setOnInsert": {"_id": uid, "created_at": now}},
                            upsert=True)
    return control.add_membership(tenant_id, person["_id"], uid, role, is_admin=is_admin, actor=actor)


def sync_member(platform: Platform, membership: dict) -> None:
    """Copy the membership's role, administrator flag and status onto the tenant user record in every region."""
    tenant = platform.control.tenant(membership["tenant_id"])
    if not tenant:
        return
    for route in tenant["regions"].values():
        db = platform.provider.client(route.get("cluster") or "default")[route["db_name"]]
        db.users.update_one({"_id": membership["tenant_user_id"]}, {"$set": {
            "role": membership["role"], "is_admin": bool(membership.get("is_admin")),
            "active": membership.get("status") == "active"}})
