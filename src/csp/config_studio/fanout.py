"""Publish fan-out (CSP-D-113, CSP-D-130).

Drafts, publishing and history live in the tenant's home region. Each activation published there is copied, with
its version, to every other regional database of the same tenant, so a regional cell reads only its own database.
Copies are insert-only and keyed by id, so a repeated or out-of-order delivery changes nothing: the activation with
the highest `seq` is the active one wherever it lands.

Delivery runs right after a publish and on every worker pass. A region that cannot be reached keeps its previous
active version and its delivery stays pending (shown in the Configuration Studio) until a later pass reaches it.
Only the home region delivers: in a regional cell other than the home one, `deliver` does nothing.

Other regions are opened through `DatabaseProvider.replica_database`, and only the two configuration collections
are used through `Replica`.
"""
from __future__ import annotations

from datetime import datetime

from pymongo.errors import DuplicateKeyError

from ..db import utcnow
from ..log import get_logger
from . import registry

logger = get_logger("csp.config_studio.fanout")


class ReplicaConflict(Exception):
    """A region holds a different document under the same id or activation number."""


class Replica:
    """Write access to another region's configuration versions and activations, and nothing else."""

    def __init__(self, db, region: str):
        self._db = db
        self.region = region

    @property
    def versions(self):
        return self._db.config_versions

    @property
    def activations(self):
        return self._db.config_activations

    def latest(self, key: str) -> dict | None:
        return _latest(self._db, key)


def replica(platform, tenant: dict, region: str) -> Replica:
    return Replica(platform.provider.replica_database(tenant, region), region)


def _copy(coll, doc: dict) -> None:
    have = coll.find_one({"_id": doc["_id"]}, {"hash": 1})
    if have:
        if have.get("hash") != doc.get("hash"):
            raise ReplicaConflict(f"{doc['_id']} differs")
        return
    try:
        coll.insert_one(doc)
    except DuplicateKeyError as exc:  # same activation number, different activation
        raise ReplicaConflict(f"{doc['_id']} clashes") from exc


def _home_db(platform, tenant: dict):
    home = tenant.get("home_region")
    if platform.cell and platform.cell != home:
        return None
    db, _ = platform.provider.database(tenant, region=home)
    return db


def deliver(platform, tenant_id: str, now: datetime | None = None) -> dict:
    """Copy every pending activation to the regions it has not reached. Returns counts."""
    tenant = platform.control.tenant(tenant_id)
    out = {"delivered": 0, "pending": 0, "failed": 0}
    if not tenant or tenant.get("status") != "active":
        return out
    home_db = _home_db(platform, tenant)
    if home_db is None:
        return out
    targets = [r for r in tenant.get("regions") or {} if r != tenant["home_region"]]
    now = now or utcnow()
    for pub in home_db.config_publications.find({"done": False}).sort("created_at", 1):
        act = home_db.config_activations.find_one({"_id": pub["activation_id"]})
        version = home_db.config_versions.find_one({"_id": pub["version_id"]})
        delivered, failed = dict(pub.get("delivered") or {}), {}
        for region in targets:
            if region in delivered:
                continue
            try:
                rep = replica(platform, tenant, region)
                _copy(rep.versions, version)  # the version first: an activation never points at nothing
                _copy(rep.activations, act)
                delivered[region] = now
                out["delivered"] += 1
            except Exception as exc:  # noqa: BLE001 - unreachable, refused or conflicting: retried next pass
                failed[region] = {"error": type(exc).__name__, "at": now}
                out["failed"] += 1
                logger.warning("config_fanout_failed", extra={"tenant_id": tenant_id, "region": region,
                                                              "error": type(exc).__name__})
        done = all(r in delivered for r in targets)
        out["pending"] += 0 if done else 1
        home_db.config_publications.update_one({"_id": pub["_id"]}, {
            "$set": {"delivered": delivered, "failed": failed, "done": done, "finished_at": now if done else None},
            "$inc": {"attempts": 1}})
    return out


def deliver_all(platform, now: datetime | None = None) -> dict[str, dict]:
    """One pass for every tenant whose home region this cell serves (every tenant outside a cell)."""
    out = {}
    for t in platform.served_tenants():
        if platform.cell and platform.cell != t.get("home_region"):
            continue
        try:
            out[t["_id"]] = deliver(platform, t["_id"], now)
        except Exception:  # noqa: BLE001 - one tenant's failure must not stop the others
            logger.exception("config_fanout_error", extra={"tenant_id": t["_id"]})
    return out


def _latest(db, key: str) -> dict | None:
    return next(db.config_activations.find({"config_id": key}).sort("seq", -1).limit(1), None)


def check(platform, tenant_id: str) -> dict:
    """Per configuration and region: the active activation and version, and whether it matches the home region
    (CSP-D-113 reconciliation). From the home region only; None outside it."""
    tenant = platform.control.tenant(tenant_id)
    if not tenant or tenant.get("status") != "active":
        return {}
    home_db = _home_db(platform, tenant)
    if home_db is None:
        return {}
    from .lifecycle import active
    out: dict[str, dict] = {}
    for t in registry.all_types():
        home = active(home_db, t.key)["activation"] or {}
        regions = {tenant["home_region"]: {"activation_id": home.get("_id"), "number": home.get("number"),
                                           "matches": True, "error": None}}
        for region in tenant.get("regions") or {}:
            if region == tenant["home_region"]:
                continue
            try:
                act = replica(platform, tenant, region).latest(t.key) or {}
                regions[region] = {"activation_id": act.get("_id"), "number": act.get("number"),
                                   "matches": act.get("_id") == home.get("_id"), "error": None}
            except Exception as exc:  # noqa: BLE001 - report the region as unreachable
                regions[region] = {"activation_id": None, "number": None, "matches": False,
                                   "error": type(exc).__name__}
        out[t.key] = {"ok": all(r["matches"] for r in regions.values()), "regions": regions}
    return out


def pending(db, key: str) -> list[dict]:
    """Deliveries of `key` not yet finished, for the studio page (home region database)."""
    return list(db.config_publications.find({"config_id": key, "done": False}).sort("created_at", 1))
