"""The platform: control plane, tenant database provider and CRM registry for one application cell.

`Platform` is built once per process (web or worker) and stored on `app.state.platform`. Everything that needs a
tenant database goes through `context_for_user` (pages), `context_for_background` (worker, signed integration
calls, public survey links), never through a module-level database.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..crm_client import CrmClient
from ..security import ROLES
from .context import TenantContext
from .control import ControlPlane
from .crm import CrmRegistry
from .provider import DatabaseProvider, TenantUnavailable


class NotAMember(TenantUnavailable):
    """The signed-in person has no active membership in the tenant."""


class AccountRegionUnknown(TenantUnavailable):
    """A CRM account has no valid `data_region`, or the tenant has no database there. Fails closed (CSP-D-112)."""


def account_region(account: dict | None) -> str:
    """The routing key of a CRM account record (CSP-D-112): its `data_region`. Never a default."""
    from .provisioning import REGION_CODES
    region = (account or {}).get("data_region")
    if not isinstance(region, str) or region not in REGION_CODES or region == "local":
        raise AccountRegionUnknown("account has no valid data_region")
    return region


@dataclass
class Platform:
    settings: object
    control: ControlPlane
    provider: DatabaseProvider
    crm: CrmRegistry

    @classmethod
    def from_settings(cls, settings, client=None) -> Platform:
        """`client`: an existing MongoClient (tests) used for the control plane and the default cluster."""
        uris = {"default": settings.mongodb_uri}
        uris.update(getattr(settings, "extra_clusters", None) or {})
        provider = DatabaseProvider(uris, cell=settings.cell_region, clients={"default": client} if client else None)
        control_uri = getattr(settings, "control_mongodb_uri", None) or settings.mongodb_uri
        if control_uri == settings.mongodb_uri:
            control_client = provider.client("default")  # one cluster: the control plane is its own database
        else:
            from ..db import mongo_client
            control_client = mongo_client(control_uri)
        control = ControlPlane(control_client[getattr(settings, "control_db_name", None) or "csp_control"])
        control.ensure_schema()
        return cls(settings=settings, control=control, provider=provider, crm=CrmRegistry())

    @property
    def cell(self) -> str | None:
        return self.provider.cell

    # ---- contexts --------------------------------------------------------------------------------
    def _context(self, tenant: dict, allow: tuple[str, ...] = ("active",), **who) -> TenantContext:
        db, region = self.provider.database(tenant, allow=allow)
        crm: CrmClient = self.crm.client(tenant["_id"], region, db)
        return TenantContext(tenant_id=tenant["_id"], tenant_name=tenant["name"], region=region, db=db, crm=crm,
                             home_region=tenant.get("home_region"), **who)

    def context_for_user(self, tenant_id: str | None, platform_user_id: str | None) -> TenantContext:
        """A signed-in person entering a tenant: the tenant must be active and served here, and the person must
        hold an active membership. Raises TenantUnavailable (or NotAMember) otherwise."""
        tenant = self.control.tenant(tenant_id)
        if not tenant or not platform_user_id:
            raise TenantUnavailable("tenant unavailable")
        person = self.control.platform_user(platform_user_id)
        if not person or person.get("status") != "active":
            raise NotAMember("user disabled")
        m = self.control.membership(tenant["_id"], platform_user_id)
        if not m or m.get("status") != "active" or m.get("role") not in ROLES:
            raise NotAMember("not a member")
        return self._context(tenant, platform_user_id=platform_user_id, membership_id=m["_id"],
                             tenant_role=m["role"], is_admin=bool(m.get("is_admin")))

    def context_for_background(self, tenant_id: str | None, allow: tuple[str, ...] = ("active",)) -> TenantContext:
        """Background work, signed integration calls and public survey links: no person, the tenant re-resolved
        from the control plane every time (V2 architecture §7)."""
        tenant = self.control.tenant(tenant_id)
        if not tenant:
            raise TenantUnavailable("tenant unavailable")
        return self._context(tenant, allow=allow)

    def context_for_account(self, ctx: TenantContext, account: dict) -> TenantContext:
        """The context whose database holds `account`'s data: the account's `data_region` database of the same
        tenant. In a cell that is the cell's own region only; an account of another region is refused, never
        written here (CSP-D-111, CSP-D-112). Outside a cell (development) a tenant with one region keeps it."""
        tenant = self.control.tenant(ctx.tenant_id)
        if tenant and set(tenant.get("regions") or {}) == {"local"} and not self.cell:
            return ctx  # development tenant: one local database stands in for every region
        region = account_region(account)
        if region == ctx.region:
            return ctx
        if self.cell:
            raise AccountRegionUnknown("account belongs to another region's cell")
        db, region = self.provider.database(tenant, region=region)
        return TenantContext(tenant_id=ctx.tenant_id, tenant_name=ctx.tenant_name, region=region, db=db,
                             crm=self.crm.client(ctx.tenant_id, region, db), platform_user_id=ctx.platform_user_id,
                             membership_id=ctx.membership_id, tenant_role=ctx.tenant_role, is_admin=ctx.is_admin,
                             home_region=ctx.home_region)

    def served_tenants(self) -> list[dict]:
        """Active tenants with a database in this cell's region (all active tenants outside a cell)."""
        out = []
        for t in self.control.tenants(status="active"):
            try:
                self.provider.serving_region(t)
            except TenantUnavailable:
                continue
            out.append(t)
        return out

    def background_contexts(self) -> list[TenantContext]:
        out = []
        for t in self.served_tenants():
            try:
                out.append(self._context(t))
            except TenantUnavailable:
                continue
        return out

    def user_tenants(self, platform_user_id: str) -> list[dict]:
        """Tenants the person may enter from this cell: active membership, active tenant, served here."""
        served = {t["_id"]: t for t in self.served_tenants()}
        out = []
        for m in self.control.memberships_of(platform_user_id):
            t = served.get(m["tenant_id"])
            if t:
                out.append({"tenant": t, "membership": m})
        return sorted(out, key=lambda x: x["tenant"]["name"])
