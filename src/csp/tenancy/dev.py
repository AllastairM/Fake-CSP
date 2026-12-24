"""Development fixture tenants (guide V2 Phase 1; V2 architecture §5.4: no implicit default tenant in production).

With SEED_ON_START (never in production) the app provisions two synthetic tenants on the fake CRM:

* **Example Health**: the V1 seed (users, teams, starter configuration) on the default CRM fixture. It is the
  development default, so the V1 demo and sign-in work as before.
* **Example Labs**: a second company on the `labs` fixture, whose CRM ids overlap Example Health's. Some of the
  same people are members with different roles, to show tenant switching and isolation.

All data is synthetic (`synthetic: true`, example.com addresses).
"""
from __future__ import annotations

import os
import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from .. import seed
from ..db import new_id
from .platform import Platform
from .provisioning import add_member, provision

HEALTH = "Example Health"
LABS = "Example Labs"

# Example Labs members: (seed user id, role there, administrator there). Roles differ from Example Health on purpose.
LABS_MEMBERS: list[tuple[str, str, bool]] = [
    ("csu_vpcx", "executive", False),   # Elena Petrova: cs_leader at Health
    ("csu_csm1", "cs_leader", False),   # Sam Patel: csm at Health
    ("csu_csm2", "csm", False),
    ("csu_ops1", "cs_ops", True),        # Tessa Wright: cs_ops at Health, also tenant administrator here
    ("csu_admin", "cs_ops", True),
]


def crm_settings(settings, fixture: str) -> dict:
    """The CRM connection a development tenant uses: the fake CRM, or the live one named by the environment."""
    if settings.crm_mode == "http":
        conn = {"mode": "http", "base_url": settings.crm_base_url, "assertion_kid": settings.crm_assertion_kid,
                "service_key_ref": "env:CRM_SERVICE_KEY", "assertion_key_ref": "env:CRM_ASSERTION_PRIVATE_KEY"}
        if settings.crm_event_secret:
            conn["event_secret_ref"] = "env:CRM_EVENT_SECRET"  # noqa: S105 - a reference, not a secret
        if settings.crm_event_secret_previous:
            conn["event_secret_previous_ref"] = "env:CRM_EVENT_SECRET_PREVIOUS"  # noqa: S105 - a reference
        return conn
    return {"mode": "fake", "fixture": fixture, "csp_owns": list(settings.fake_crm_csp_owns)}


def seed_members(platform: Platform, tenant_id: str, db, only: list[tuple[str, str, bool]] | None = None) -> None:
    """Memberships for the V1 seed users (CSP-D-114: the seed user id is the tenant user id)."""
    users = {u[0]: u for u in seed.USERS}
    rows = only if only is not None else [(u[0], u[3], u[5]) for u in seed.USERS]
    for uid, role, admin in rows:
        _, name, email, _, dept, _ = users[uid]
        add_member(platform, tenant_id, email, name, role, is_admin=admin, tenant_user_id=uid, department=dept,
                   synthetic=True)


SEED_LEASE = "dev_seed"
SEED_LEASE_TTL = timedelta(minutes=10)


@contextmanager
def seed_lock(platform: Platform, ttl: timedelta = SEED_LEASE_TTL, poll_s: float = 0.5,
              sleep=time.sleep) -> Iterator[None]:
    """Hold the start-up seed lease (CSP-D-187). Several processes of one deployment (two web tasks, say) start on
    the same empty database: the first seeds, the others wait and then find everything done, instead of racing on
    unique names. A crashed holder's lease expires after `ttl`."""
    owner = f"{socket.gethostname()}:{os.getpid()}:{new_id('lse')}"
    while not platform.control.acquire_lease(SEED_LEASE, owner, ttl):
        sleep(poll_s)
    try:
        yield
    finally:
        platform.control.release_lease(SEED_LEASE, owner)


def ensure_dev_tenants(platform: Platform, settings) -> list[str]:
    """Provision (or find) the development tenants. Returns their ids, the default first."""
    region = platform.cell or "local"
    ids = []
    specs = [(HEALTH, "default", None)]
    if settings.crm_mode == "fake":
        specs.append((LABS, "labs", LABS_MEMBERS))
    for name, fixture, members in specs:
        tenant = provision(platform, name, regions=[region], home_region=region,
                           crm=crm_settings(settings, fixture), synthetic=True, starter=False)
        ctx = platform.context_for_background(tenant["_id"])
        if seed.run(ctx.db) or not platform.control.members(tenant["_id"]):
            if members is not None:  # the V1 seed wrote every seed user; keep only this tenant's members
                keep = {m[0] for m in members}
                ctx.db.users.delete_many({"_id": {"$nin": list(keep)}, "synthetic": True})
                ctx.db.cs_teams.delete_many({"synthetic": True})
            seed_members(platform, tenant["_id"], ctx.db, members)
        ids.append(tenant["_id"])
    return ids
