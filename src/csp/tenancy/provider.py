"""Tenant database provider (V2 architecture §5.4; CSP-D-111, CSP-D-112).

The only way to open a tenant-region database. It:

* looks the tenant up in the control plane and refuses one that is not `active` (or, for provisioning and
  operator work, `allow` lists the extra statuses);
* serves only the region this cell runs in (`CSP_CELL_REGION`); outside a cell (development) it serves the
  tenant's home region;
* uses the database name and cluster recorded on the tenant by provisioning, never a name taken from a request;
* reuses one MongoClient per cluster, so the number of clients does not grow with the number of tenants.

Each tenant database carries a `meta` document `{"_id": "tenant"}` naming its tenant and region; the provider
checks it, so a mis-recorded route cannot hand one tenant another tenant's data.
"""
from __future__ import annotations

import threading

from pymongo.database import Database

from ..db import mongo_client


class TenantUnavailable(Exception):
    """The tenant does not exist, is not active, or is not served here. Callers answer 404, never which."""


class DatabaseProvider:
    def __init__(self, cluster_uris: dict[str, str | None], cell: str | None = None, clients: dict | None = None):
        self._uris = dict(cluster_uris)
        self.cell = cell
        self._clients: dict[str, object] = dict(clients or {})
        self._lock = threading.Lock()

    def client(self, cluster: str):
        with self._lock:
            if cluster not in self._clients:
                if cluster not in self._uris:
                    raise TenantUnavailable(f"unknown cluster {cluster}")
                self._clients[cluster] = mongo_client(self._uris[cluster])
            return self._clients[cluster]

    def clusters(self) -> list[str]:
        return sorted(set(self._uris) | set(self._clients))

    def serving_region(self, tenant: dict) -> str:
        region = self.cell or tenant.get("home_region")
        if not region or region not in (tenant.get("regions") or {}):
            raise TenantUnavailable("tenant not served in this region")
        return region

    def database(self, tenant: dict | None, allow: tuple[str, ...] = ("active",), check_marker: bool = True,
                 region: str | None = None) -> tuple[Database, str]:
        """The tenant's database for this cell's region, and that region."""
        if not tenant or tenant.get("status") not in allow:
            raise TenantUnavailable("tenant unavailable")
        region = region or self.serving_region(tenant)
        if self.cell and region != self.cell:
            raise TenantUnavailable("tenant not served in this region")
        route = (tenant.get("regions") or {}).get(region)
        if not route or not route.get("db_name"):
            raise TenantUnavailable("tenant has no database in this region")
        db = self.client(route.get("cluster") or "default")[route["db_name"]]
        if check_marker:
            marker = db.meta.find_one({"_id": "tenant"}) or {}
            if marker.get("tenant_id") != tenant["_id"] or marker.get("region") != region:
                raise TenantUnavailable("tenant database marker mismatch")
        return db, region

    def replica_database(self, tenant: dict | None, region: str) -> Database:
        """Another region's database of an active tenant, even from a cell, for the copies that must reach every
        region: published configuration (CSP-D-113, `csp.config_studio.fanout`, which exposes only the
        configuration collections). Never for request data: routes and jobs use `database`."""
        if not tenant or tenant.get("status") != "active":
            raise TenantUnavailable("tenant unavailable")
        route = (tenant.get("regions") or {}).get(region)
        if not route or not route.get("db_name"):
            raise TenantUnavailable("tenant has no database in this region")
        db = self.client(route.get("cluster") or "default")[route["db_name"]]
        marker = db.meta.find_one({"_id": "tenant"}) or {}
        if marker.get("tenant_id") != tenant["_id"] or marker.get("region") != region:
            raise TenantUnavailable("tenant database marker mismatch")
        return db
