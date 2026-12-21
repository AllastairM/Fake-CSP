"""Publish fan-out (CSP-D-113, CSP-D-130).

Drafts, publishing and history live in the tenant's home region. Each activation published there is copied, with
its version, to every other regional database of the same tenant, so a regional cell reads only its own database.
Copies are insert-only and keyed by id, so a repeated or out-of-order delivery changes nothing: the activation with
the highest `seq` is the active one wherever it lands.

Delivery runs right after a publish and on every worker pass. A region that cannot be reached keeps its previous
active version and its delivery stays pending (shown in the Configuration Studio) until a later pass reaches it.
Only the home region delivers: in a regional cell other than the home one, `deliver` does nothing.

Other regions are opened through `DatabaseProvider.replica_database`, and only the configuration collections are
used through `Replica`: the lifecycle's versions and activations, and (V2 Phase 6, CSP-D-144) published surveys,
which keep their own immutable versions (`survey_versions`) and a header (`surveys`, without the draft), and (V2
Phase 7, CSP-D-163) health models the same way (`health_model_versions`, `health_models`). A region checks every
health model version it receives with the engine's own validation and refuses one that fails.
"""
from __future__ import annotations

from datetime import datetime

from pymongo.errors import DuplicateKeyError

from ..db import utcnow
from ..log import get_logger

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

    @property
    def survey_versions(self):
        return self._db.survey_versions

    @property
    def surveys(self):
        return self._db.surveys

    @property
    def health_models(self):
        return self._db.health_models

    @property
    def health_model_versions(self):
        return self._db.health_model_versions

    def rescore_health(self, reason: str) -> int:
        """Queue the region's own accounts for rescoring with what just arrived."""
        from ..services.health import enqueue_all
        return enqueue_all(self._db, reason)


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


def _copy_survey(rep: Replica, home_db, pub: dict) -> None:
    """A survey version (insert-only, by id and checksum) and then the survey's header, replaced only by a newer
    one (`seq`), so repeated or out-of-order deliveries end on the latest. The region's copy has no editable draft:
    it shows the current version's content."""
    if pub.get("version_id"):
        v = home_db.survey_versions.find_one({"_id": pub["version_id"]})
        have = rep.survey_versions.find_one({"_id": v["_id"]}, {"checksum": 1})
        if have is None:
            try:
                rep.survey_versions.insert_one(v)
            except DuplicateKeyError as exc:  # same survey and number, another version
                raise ReplicaConflict(f"{v['_id']} clashes") from exc
        elif have.get("checksum") != v.get("checksum"):
            raise ReplicaConflict(f"{v['_id']} differs")
    header = dict(pub["header"])
    cur = home_db.survey_versions.find_one({"_id": header.get("current_version_id")}) \
        if header.get("current_version_id") else None
    from ..services import surveys
    draft = {k: cur.get(k) for k in surveys.VERSIONED} if cur else None
    doc = {"_id": pub["survey_id"], **header, "draft": draft, "draft_changed": False, "fanout_seq": pub["seq"],
           "replica": True}
    old = rep.surveys.find_one({"_id": pub["survey_id"]}, {"fanout_seq": 1})
    if old is None:
        try:
            rep.surveys.insert_one(doc)
        except DuplicateKeyError as exc:  # another survey has this name in the region
            raise ReplicaConflict(f"{pub['survey_id']} name clash") from exc
    elif (old.get("fanout_seq") or 0) < pub["seq"]:
        rep.surveys.replace_one({"_id": pub["survey_id"]}, doc)


def _deliver_surveys(platform, tenant: dict, home_db, targets: list[str], now: datetime, out: dict) -> None:
    for pub in home_db.survey_publications.find({"done": False}).sort([("created_at", 1), ("seq", 1)]):
        delivered, failed = dict(pub.get("delivered") or {}), {}
        for region in targets:
            if region in delivered:
                continue
            try:
                _copy_survey(replica(platform, tenant, region), home_db, pub)
                delivered[region] = now
                out["delivered"] += 1
            except Exception as exc:  # noqa: BLE001 - unreachable, refused or conflicting: retried next pass
                failed[region] = {"error": type(exc).__name__, "at": now}
                out["failed"] += 1
                logger.warning("survey_fanout_failed", extra={"tenant_id": tenant["_id"], "region": region,
                                                              "error": type(exc).__name__})
        done = all(r in delivered for r in targets)
        out["pending"] += 0 if done else 1
        home_db.survey_publications.update_one({"_id": pub["_id"]}, {
            "$set": {"delivered": delivered, "failed": failed, "done": done, "finished_at": now if done else None},
            "$inc": {"attempts": 1}})


def _copy_health(rep: Replica, home_db, pub: dict, home_ids: set[str]) -> None:
    """A health model version (insert-only, refused unless it passes validation) and then the model's header,
    replaced only by a newer one (`seq`). Before the first header lands, models the region made itself (before V2
    Phase 7, every region seeded its own) are retired and renamed: the home region's models replace them, and their
    versions and the scores that name them stay."""
    from ..services.health_engine import spec_hash, validate
    from ..services.health_signals import SIGNALS
    if pub.get("version_id"):
        v = home_db.health_model_versions.find_one({"_id": pub["version_id"]})
        if validate(v["spec"], SIGNALS):
            raise ReplicaConflict(f"{v['_id']} fails validation")
        have = rep.health_model_versions.find_one({"_id": v["_id"]}, {"spec": 1})
        if have is None:
            try:
                rep.health_model_versions.insert_one(v)
            except DuplicateKeyError as exc:  # same model and number, another version
                raise ReplicaConflict(f"{v['_id']} clashes") from exc
        elif spec_hash(have["spec"]) != spec_hash(v["spec"]):
            raise ReplicaConflict(f"{v['_id']} differs")
    for local in rep.health_models.find({"_id": {"$nin": sorted(home_ids)}, "regional_retired": {"$ne": True}}):
        rep.health_models.update_one({"_id": local["_id"]}, {"$set": {
            "status": "retired", "is_default": False, "regional_retired": True,
            "name": f"{local['name'][:60]} (regional, {local['_id'][-6:]})"}})
    header = dict(pub["header"])
    cur = rep.health_model_versions.find_one({"model_id": pub["model_id"], "version": header["current_version"]})
    if cur is None:
        raise ReplicaConflict(f"{pub['model_id']} v{header['current_version']} not delivered yet")
    doc = {"_id": pub["model_id"], **header, "draft": cur["spec"], "rev": pub["seq"], "fanout_seq": pub["seq"],
           "replica": True}
    old = rep.health_models.find_one({"_id": pub["model_id"]}, {"fanout_seq": 1})
    if old is None:
        try:
            rep.health_models.insert_one(doc)
        except DuplicateKeyError as exc:  # another model has this name in the region
            raise ReplicaConflict(f"{pub['model_id']} name clash") from exc
    elif (old.get("fanout_seq") or 0) < pub["seq"] or old.get("fanout_seq") is None:
        rep.health_models.replace_one({"_id": pub["model_id"]}, doc)
    else:
        return  # an older header after a newer one: nothing to change
    rep.rescore_health(f"model {header['name']} v{header['current_version']} arrived")


def _deliver_health(platform, tenant: dict, home_db, targets: list[str], now: datetime, out: dict) -> None:
    home_ids = set(home_db.health_models.distinct("_id"))
    for pub in home_db.health_publications.find({"done": False}).sort([("created_at", 1), ("seq", 1)]):
        delivered, failed = dict(pub.get("delivered") or {}), {}
        for region in targets:
            if region in delivered:
                continue
            try:
                _copy_health(replica(platform, tenant, region), home_db, pub, home_ids)
                delivered[region] = now
                out["delivered"] += 1
            except Exception as exc:  # noqa: BLE001 - unreachable, refused or conflicting: retried next pass
                failed[region] = {"error": type(exc).__name__, "at": now}
                out["failed"] += 1
                logger.warning("health_fanout_failed", extra={"tenant_id": tenant["_id"], "region": region,
                                                              "error": type(exc).__name__})
        done = all(r in delivered for r in targets)
        out["pending"] += 0 if done else 1
        home_db.health_publications.update_one({"_id": pub["_id"]}, {
            "$set": {"delivered": delivered, "failed": failed, "done": done, "finished_at": now if done else None},
            "$inc": {"attempts": 1}})


def health_pending(db, model_id: str | None = None) -> list[dict]:
    """Health model changes not yet delivered to every region (home region database)."""
    q: dict = {"done": False}
    if model_id:
        q["model_id"] = model_id
    return list(db.health_publications.find(q).sort("created_at", 1))


def deliver_health(platform, tenant_id: str, now: datetime | None = None) -> dict:
    """Copy every pending health model change to the regions it has not reached (CSP-D-163). Returns counts."""
    tenant = platform.control.tenant(tenant_id)
    out = {"delivered": 0, "pending": 0, "failed": 0}
    if not tenant or tenant.get("status") != "active":
        return out
    home_db = _home_db(platform, tenant)
    if home_db is None:
        return out
    targets = [r for r in tenant.get("regions") or {} if r != tenant["home_region"]]
    _deliver_health(platform, tenant, home_db, targets, now or utcnow(), out)
    return out


def survey_pending(db, survey_id: str | None = None) -> list[dict]:
    """Survey changes not yet delivered to every region (home region database)."""
    q: dict = {"done": False}
    if survey_id:
        q["survey_id"] = survey_id
    return list(db.survey_publications.find(q).sort("created_at", 1))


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


def deliver_surveys(platform, tenant_id: str, now: datetime | None = None) -> dict:
    """Copy every pending survey change to the regions it has not reached (CSP-D-144). Returns counts."""
    tenant = platform.control.tenant(tenant_id)
    out = {"delivered": 0, "pending": 0, "failed": 0}
    if not tenant or tenant.get("status") != "active":
        return out
    home_db = _home_db(platform, tenant)
    if home_db is None:
        return out
    targets = [r for r in tenant.get("regions") or {} if r != tenant["home_region"]]
    _deliver_surveys(platform, tenant, home_db, targets, now or utcnow(), out)
    return out


def deliver_all(platform, now: datetime | None = None) -> dict[str, dict]:
    """One pass for every tenant whose home region this cell serves (every tenant outside a cell)."""
    out = {}
    for t in platform.served_tenants():
        if platform.cell and platform.cell != t.get("home_region"):
            continue
        try:
            out[t["_id"]] = deliver(platform, t["_id"], now)
            out[t["_id"]]["surveys"] = deliver_surveys(platform, t["_id"], now)
            out[t["_id"]]["health"] = deliver_health(platform, t["_id"], now)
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
    from .lifecycle import active, config_ids
    out: dict[str, dict] = {}
    for key in config_ids(home_db):
        home = active(home_db, key)["activation"] or {}
        regions = {tenant["home_region"]: {"activation_id": home.get("_id"), "number": home.get("number"),
                                           "matches": True, "error": None}}
        for region in tenant.get("regions") or {}:
            if region == tenant["home_region"]:
                continue
            try:
                act = replica(platform, tenant, region).latest(key) or {}
                regions[region] = {"activation_id": act.get("_id"), "number": act.get("number"),
                                   "matches": act.get("_id") == home.get("_id"), "error": None}
            except Exception as exc:  # noqa: BLE001 - report the region as unreachable
                regions[region] = {"activation_id": None, "number": None, "matches": False,
                                   "error": type(exc).__name__}
        out[key] = {"ok": all(r["matches"] for r in regions.values()), "regions": regions}
    return out


def pending(db, key: str) -> list[dict]:
    """Deliveries of `key` not yet finished, for the studio page (home region database)."""
    return list(db.config_publications.find({"config_id": key, "done": False}).sort("created_at", 1))
