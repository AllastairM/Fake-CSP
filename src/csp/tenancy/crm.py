"""One CRM connection per tenant (V2-AD-005; V2 architecture §10).

A tenant-region database holds its CRM connection settings in `meta` `{"_id": "crm_connection"}`:

* `mode`: `fake` (synthetic fixture, development and tests) or `http` (the CRM service API);
* `fixture`: which synthetic dataset a fake connection serves (`default` or `labs`);
* `base_url`, `assertion_kid`: non-secret settings of an http connection;
* `service_key_ref`, `assertion_key_ref`, `event_secret_ref`, `event_secret_previous_ref`: secret references
  (`csp.tenancy.secrets`), never the secrets themselves;
* `csp_owns`: fake connections only, capabilities the fake CRM reports as already cut over (was FAKE_CRM_CSP_OWNS).

The registry keeps one client per tenant and region and rebuilds it when the settings change. A fake client is
stateful (it records the CSP's write-backs), so it is kept for the life of the process.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

from pymongo.database import Database

from ..crm_client import CrmClient, CrmUnavailable
from . import secrets

CONNECTION_ID = "crm_connection"


def connection(db: Database) -> dict:
    return db.meta.find_one({"_id": CONNECTION_ID}) or {}


def set_connection(db: Database, **fields) -> dict:
    for key in ("service_key_ref", "assertion_key_ref", "event_secret_ref", "event_secret_previous_ref"):
        if fields.get(key) and not secrets.valid_env_ref(fields[key]):  # CSP-D-119: operators set CRM secrets
            raise ValueError(f"{key} must be a secret reference such as env:NAME")
    if fields.get("mode") not in (None, "fake", "http"):
        raise ValueError("mode must be fake or http")
    db.meta.update_one({"_id": CONNECTION_ID}, {"$set": fields, "$inc": {"revision": 1}}, upsert=True)
    return connection(db)


def event_secrets(db: Database) -> SimpleNamespace:
    """The tenant's CRM event signing secrets, shaped like the settings `integration.receiver` reads."""
    conn = connection(db)
    try:
        current = secrets.resolve(conn.get("event_secret_ref"))
        previous = secrets.resolve(conn.get("event_secret_previous_ref"))
    except secrets.SecretError:
        current, previous = None, None
    return SimpleNamespace(crm_event_secret=current, crm_event_secret_previous=previous)


def build(conn: dict) -> CrmClient:
    mode = conn.get("mode") or "fake"
    if mode == "http":
        from ..crm_client.http import HttpCrmClient
        try:
            return HttpCrmClient(conn.get("base_url"), secrets.resolve(conn.get("service_key_ref")),
                                 secrets.resolve(conn.get("assertion_key_ref")),
                                 kid=conn.get("assertion_kid") or "csp-1")
        except secrets.SecretError as exc:
            raise CrmUnavailable("The CRM connection is not configured for this workspace.") from exc
    from ..crm_client.fake import FakeCrmClient
    client = FakeCrmClient(variant=conn.get("fixture") or "default")
    for capability in conn.get("csp_owns") or ():
        client.ownership[capability] = "csp"
    return client


class CrmRegistry:
    def __init__(self):
        self._clients: dict[tuple[str, str], tuple[int, CrmClient]] = {}
        self._pinned: dict[tuple[str, str], CrmClient] = {}
        self._lock = threading.Lock()

    def pin(self, tenant_id: str, region: str, client: CrmClient) -> None:
        """Tests and development: use this client for the tenant and region whatever the settings say."""
        self._pinned[(tenant_id, region)] = client

    def client(self, tenant_id: str, region: str, db: Database) -> CrmClient:
        key = (tenant_id, region)
        if key in self._pinned:
            return self._pinned[key]
        conn = connection(db)
        revision = int(conn.get("revision") or 0)
        with self._lock:
            have = self._clients.get(key)
            if have and have[0] == revision:
                return have[1]
            client = build(conn)
            self._clients[key] = (revision, client)
            return client

    def forget(self, tenant_id: str) -> None:
        with self._lock:
            for key in [k for k in self._clients if k[0] == tenant_id]:
                del self._clients[key]
