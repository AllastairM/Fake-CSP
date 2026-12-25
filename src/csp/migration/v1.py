"""Move a V1 database into a V2 tenant (migration plan §7; CSP-D-115, CSP-D-112, CSP-D-116, D-06, D-07, D-08).

    job = start(platform, source_db, tenant_name=..., home_region=..., regions=[...], crm=..., cell=None)
    copy(platform, source_db, job_id)        # resumable, idempotent: run it again after a stop
    report = reconcile.run(platform, source_db, job_id)
    switch(platform, source_db, job_id)       # only after a passing reconciliation: the tenant becomes active
    rollback(platform, job_id)                # before the switch: discard; after it: suspend and export changes

The source is only ever read. Its fingerprint (count and SHA-256 per collection) is taken when the job starts and
checked again by reconciliation and rollback, so a V1 that was not frozen, or that changed during the copy, is
caught. Progress lives in the control plane's `migration_jobs` (no business data: counts, ids of findings only).

Two source shapes:

* **split** (`cell=None`): a V1 database without a cell holds every region's accounts. Records go to the
  tenant-region database of their account's `data_region` (`plan.PLAN`).
* **cell** (`cell="eu-west-1"`): a V1 regional cell holds one region's data (CSP-D-104). Everything goes to that
  region's database; a record whose account resolves to another region is a finding. Run once per V1 cell into
  the same tenant.
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime

from pymongo import ReturnDocument
from pymongo.database import Database

from ..db import as_utc, new_id, utcnow
from ..tenancy.platform import Platform
from ..tenancy.provisioning import REGION_CODES, ProvisioningError, activate_tenant, provision
from . import plan
from .plan import ACCOUNT, EVERY, HOME, SPLIT, UNROUTABLE

BATCH = 500
FINDINGS_KEPT = 20


class MigrationRefused(RuntimeError):
    """The migration cannot start or continue; the message says why. Nothing is half-switched."""


# ---- canonical form and fingerprints -----------------------------------------------------------

def _default(value):
    if isinstance(value, datetime):
        return as_utc(value).isoformat()
    if isinstance(value, bytes | bytearray):
        return base64.b64encode(bytes(value)).decode()
    return str(value)


def canonical(doc: dict) -> str:
    return json.dumps(doc, sort_keys=True, default=_default, separators=(",", ":"))


def doc_hash(doc: dict) -> str:
    return hashlib.sha256(canonical(doc).encode()).hexdigest()


def fingerprint(src: Database) -> dict[str, dict]:
    """Count and order-independent SHA-256 of every collection of the source."""
    out = {}
    for coll in sorted(src.list_collection_names()):
        if coll.startswith("system."):
            continue
        digest = hashlib.sha256()
        n = 0
        for h in sorted(doc_hash(d) for d in src[coll].find()):
            digest.update(h.encode())
            n += 1
        out[coll] = {"count": n, "sha256": digest.hexdigest()}
    return out


# ---- the freeze (D-08) ---------------------------------------------------------------------------

def freeze_findings(src: Database, now: datetime | None = None) -> dict[str, int]:
    """Work that must finish before the copy: immediate queue items and running workers. Delayed work items
    (queued for later) are allowed and copied as they are."""
    now = now or utcnow()
    checks = {
        "event_inbox": {"status": {"$in": ["received", "retry_wait", "processing"]}},
        "crm_outbox": {"status": {"$in": ["pending", "retry_wait", "sending"]}},
        "health_queue": {},
        "intelligence_queue": {},
        "workflow_events": {"processed_at": None},
        "email_outbox": {"status": "queued"},
        "work_items": {"$or": [{"status": "running"}, {"status": "queued", "run_after": {"$lte": now}}]},
        "jobs": {"lease_owner": {"$ne": None}, "lease_expires_at": {"$gt": now}},
    }
    found = {c: src[c].count_documents(q) for c, q in checks.items()}
    return {c: n for c, n in found.items() if n}


# ---- routing ---------------------------------------------------------------------------------------

class Router:
    """Decides the target region(s) of each source document (`plan.PLAN`)."""

    def __init__(self, src: Database, regions: list[str], home: str, cell: str | None):
        self.src, self.regions, self.home, self.cell = src, list(regions), home, cell
        self.account_region: dict[str, str | None] = {}
        for a in src.crm_accounts.find({}, {"record.data_region": 1}):
            self.account_region[a["_id"]] = ((a.get("record") or {}).get("data_region"))
        for f in src.residency_foreign_accounts.find({}, {"region": 1}):
            self.account_region.setdefault(f["_id"], f.get("region"))
        self._dist = {d["_id"]: d.get("account_id") for d in src.survey_distributions.find({}, {"account_id": 1})}
        self._exec = {e["_id"]: e.get("account_id") for e in src.playbook_executions.find({}, {"account_id": 1})}
        self._resp = {r["_id"]: r.get("account_id") for r in src.survey_responses.find({}, {"account_id": 1})}
        self._send: dict[str, set] = {}
        for d in src.survey_distributions.find({"send_id": {"$ne": None}}, {"send_id": 1, "account_id": 1}):
            if d.get("account_id"):
                self._send.setdefault(d["send_id"], set()).add(d["account_id"])

    def _lookup(self, kind: str, ref: str) -> list[str]:
        if kind == "distribution":
            return [a for a in [self._dist.get(ref)] if a]
        if kind == "execution":
            return [a for a in [self._exec.get(ref)] if a]
        if kind == "response":
            return [a for a in [self._resp.get(ref)] if a]
        return sorted(self._send.get(ref, ()))

    def regions_of(self, coll: str, doc: dict) -> tuple[list[str] | str, list[str]]:
        """(target regions or UNROUTABLE, the accounts found). In a cell, the cell's region; an account of another
        region there is UNROUTABLE (a residency finding)."""
        placement, _, fallback = plan.PLAN[coll]
        if self.regions == ["local"]:  # a development tenant: one database stands in for every region
            return ["local"], plan.account_ids(coll, doc, self._lookup) if placement == ACCOUNT else []
        if placement in (EVERY, SPLIT):  # a cell's configuration is that region's own copy (CSP-D-113)
            return ([self.cell] if self.cell else list(self.regions)), []
        if placement == HOME or (placement == ACCOUNT and plan.home_only(coll, doc)):
            return [self.cell or self.home], []
        accounts = plan.account_ids(coll, doc, self._lookup)
        found = {self.account_region.get(a) for a in accounts}
        if self.cell:
            if found - {self.cell, None}:
                return UNROUTABLE, accounts  # another region's account in this cell: a residency finding
            if accounts and None not in found:
                return [self.cell], accounts
            return ([self.cell] if fallback == HOME else UNROUTABLE), accounts
        if accounts and None not in found and found <= set(self.regions):
            return sorted(found), accounts
        if fallback == HOME:
            return [self.home], accounts
        return UNROUTABLE, accounts

    def transform(self, coll: str, doc: dict, region: str) -> dict | None:
        if coll == "jobs":
            return {**doc, "lease_owner": None, "lease_expires_at": None}
        if coll == "survey_apps" and doc.get("demo"):
            return None  # the development sample app and its key never move (inventory finding 4)
        if coll == "crm_contacts" and not self.cell and self.regions != ["local"]:
            rec = doc.get("record") or {}
            links = [link for link in rec.get("accounts") or []
                     if self.account_region.get(link.get("account_id")) == region]
            return {**doc, "record": {**rec, "accounts": links}}
        if coll == "meta" and doc["_id"] in plan.META_DROP:
            return None
        return doc


# ---- the job -----------------------------------------------------------------------------------------

def _jobs(platform: Platform):
    return platform.control.db.migration_jobs


def job(platform: Platform, job_id: str) -> dict:
    j = _jobs(platform).find_one({"_id": job_id})
    if j is None:
        raise MigrationRefused("No such migration job")
    return j


def _target(platform: Platform, tenant: dict, region: str) -> Database:
    route = tenant["regions"][region]
    return platform.provider.client(route.get("cluster") or "default")[route["db_name"]]


def start(platform: Platform, src: Database, *, tenant_name: str, home_region: str, regions: list[str] | None = None,
          crm: dict, cell: str | None = None, actor: str | None = None, now: datetime | None = None) -> dict:
    """Check the source, create (or find) the tenant in `provisioning`, and open (or resume) a migration job."""
    if src.meta.find_one({"_id": "tenant"}):
        raise MigrationRefused("The source is already a V2 tenant database")
    missing = plan.check_plan(src.list_collection_names())
    if missing:
        raise MigrationRefused(f"The plan does not cover: {', '.join(missing)}")
    pending = freeze_findings(src, now)
    if pending:
        raise MigrationRefused("V1 is not frozen; work still pending: "
                               + ", ".join(f"{c} {n}" for c, n in sorted(pending.items())))
    account_regions = {((a.get("record") or {}).get("data_region"))
                       for a in src.crm_accounts.find({"deleted": False}, {"record.data_region": 1})}
    if home_region == "local":
        regions = ["local"]
    elif cell:
        regions = sorted(set(regions or [cell]) | {cell, home_region})
    else:
        regions = sorted(set(regions or []) | {r for r in account_regions if r} | {home_region})
    if any(r not in REGION_CODES for r in regions):
        raise MigrationRefused(f"Unknown region in {regions}")
    synthetic = bool(src.meta.find_one({"_id": {"$in": ["seed", "v1_baseline"]}}))
    control = platform.control
    existing = control.db.tenants.find_one({"name": tenant_name})
    if existing and existing["status"] != "provisioning":
        raise MigrationRefused(f"Tenant {tenant_name} is {existing['status']}; a migration needs a new tenant")
    if existing and not set(regions) <= set(existing["regions"]):
        raise MigrationRefused("The tenant was created without one of these regions")
    try:
        tenant = provision(platform, tenant_name, regions=regions, home_region=home_region, crm=crm, actor=actor,
                           synthetic=synthetic, starter=False, activate=False)
    except ProvisioningError as exc:
        raise MigrationRefused(str(exc)) from exc
    key = {"tenant_id": tenant["_id"], "source.db": src.name, "source.cell": cell}
    j = _jobs(platform).find_one({**key, "status": {"$nin": ["rolled_back"]}})
    if j is None:
        j = {"_id": new_id("mig"), "tenant_id": tenant["_id"], "status": "copying", "mode": "cell" if cell else "split",
             "home_region": home_region, "regions": list(tenant["regions"]),
             "source": {"db": src.name, "cell": cell, "fingerprint": fingerprint(src)},
             "collections": {}, "unroutable": {}, "conflicts": {}, "identity": {},
             "started_at": utcnow(), "finished_at": None, "reconciliation": None, "switched_at": None,
             "created_by": actor or "system", "synthetic": synthetic}
        _jobs(platform).insert_one(j)
        control.audit(actor, "migration_started", tenant["_id"], {"regions": j["regions"]})
    return j


def copy(platform: Platform, src: Database, job_id: str, only: list[str] | None = None) -> dict:
    """Copy every collection not yet done. Idempotent: a document already in the target with the same content is
    skipped; one with different content is a conflict (never overwritten)."""
    j = job(platform, job_id)
    if j["status"] not in ("copying", "copied", "reconciled", "reconcile_failed"):
        raise MigrationRefused(f"The job is {j['status']}")
    tenant = platform.control.tenant(j["tenant_id"])
    router = Router(src, j["regions"], j["home_region"], j["source"]["cell"])
    targets = {r: _target(platform, tenant, r) for r in j["regions"]}
    present = {c for c in src.list_collection_names() if not c.startswith("system.")}
    for coll in sorted(present | {"residency_foreign_accounts"}):  # the foreign-account map is always rebuilt
        if only and coll not in only:
            continue
        if (j["collections"].get(coll) or {}).get("done"):
            continue
        placement, action, _ = plan.PLAN[coll]
        if action == "drop":
            stats = {"done": True, "action": "drop", "source": src[coll].count_documents({})}
        elif coll == "users":
            stats = _copy_users(platform, src, j, targets)
        elif coll == "residency_foreign_accounts":
            stats = _rebuild_foreign(src, router, targets)
        elif action == "rebuild":
            stats = {"done": True, "action": "rebuild", "source": src[coll].count_documents({})}
        else:
            stats = _copy_collection(src, coll, router, targets, j)
        stats["at"] = utcnow()
        j = _jobs(platform).find_one_and_update({"_id": job_id}, {"$set": {
            f"collections.{coll}": stats, "unroutable": j["unroutable"], "conflicts": j["conflicts"]}},
            return_document=ReturnDocument.AFTER)
    status = "blocked" if j["unroutable"] or j["conflicts"] else "copied"
    return _jobs(platform).find_one_and_update({"_id": job_id}, {"$set": {"status": status, "finished_at": utcnow()}},
                                               return_document=ReturnDocument.AFTER)


def _note(j: dict, field: str, coll: str, ids: list) -> None:
    if ids:
        kept = (j[field].get(coll) or {"count": 0, "ids": []})
        j[field][coll] = {"count": kept["count"] + len(ids), "ids": (kept["ids"] + [str(i) for i in ids])[:FINDINGS_KEPT]}


def _copy_collection(src: Database, coll: str, router: Router, targets: dict, j: dict) -> dict:
    stats = {"done": False, "action": plan.PLAN[coll][1], "source": 0, "copied": 0, "skipped": 0,
             "per_region": {r: 0 for r in targets}}
    unroutable, conflicts = [], []
    cursor = src[coll].find().sort("_id", 1)
    batch: list[dict] = []

    def flush():
        by_region: dict[str, list[dict]] = {}
        for doc in batch:
            regions, _ = router.regions_of(coll, doc)
            if regions == UNROUTABLE:
                unroutable.append(doc["_id"])
                continue
            for region in regions:
                out = router.transform(coll, doc, region)
                if out is not None:
                    by_region.setdefault(region, []).append(out)
        for region, docs in by_region.items():
            tdb = targets[region]
            have = {d["_id"]: d for d in tdb[coll].find({"_id": {"$in": [d["_id"] for d in docs]}})}
            new = []
            for d in docs:
                if d["_id"] not in have:
                    new.append(d)
                elif canonical(have[d["_id"]]) == canonical(d):
                    stats["skipped"] += 1
                else:
                    conflicts.append(d["_id"])
            if new:
                tdb[coll].insert_many(new, ordered=False)
                stats["copied"] += len(new)
            stats["per_region"][region] += len(docs)
        batch.clear()

    for doc in cursor:
        stats["source"] += 1
        batch.append(doc)
        if len(batch) >= BATCH:
            flush()
    flush()
    _note(j, "unroutable", coll, unroutable)
    _note(j, "conflicts", coll, conflicts)
    stats["unroutable"] = len(unroutable)
    stats["conflicts"] = len(conflicts)
    stats["done"] = True
    return stats


def _rebuild_foreign(src: Database, router: Router, targets: dict) -> dict:
    """Each region's list of the tenant's accounts that belong to other regions (CSP-D-108): ids and region codes."""
    stats = {"done": True, "action": "rebuild", "source": src.residency_foreign_accounts.count_documents({}),
             "per_region": {}}
    for region, tdb in targets.items():
        if router.cell:
            rows = [d for d in src.residency_foreign_accounts.find()] if region == router.cell else []
        else:
            rows = [{"_id": a, "region": r} for a, r in router.account_region.items() if r and r != region]
        for row in rows:
            tdb.residency_foreign_accounts.update_one({"_id": row["_id"]}, {"$set": {"region": row.get("region")}},
                                                      upsert=True)
        stats["per_region"][region] = len(rows)
    return stats


def _copy_users(platform: Platform, src: Database, j: dict, targets: dict) -> dict:
    """V1 users -> platform users, memberships and tenant user records (migration plan §4; CSP-D-114, CSP-D-116)."""
    from ..security import ROLES
    control = platform.control
    stats = {"done": False, "action": "split", "source": 0, "copied": 0, "skipped": 0, "memberships": 0,
             "per_region": {r: 0 for r in targets}}
    conflicts = []
    for doc in src.users.find().sort("_id", 1):
        stats["source"] += 1
        if doc.get("role") not in ROLES or not doc.get("email"):
            conflicts.append(doc["_id"])
            continue
        person = control.ensure_platform_user(doc["email"], doc.get("name") or doc["email"],
                                              synthetic=bool(doc.get("synthetic")))
        m = control.membership(j["tenant_id"], person["_id"])
        if m and m["tenant_user_id"] != doc["_id"]:
            conflicts.append(doc["_id"])  # the same person under two V1 user ids
            continue
        if m is None:
            control.add_membership(j["tenant_id"], person["_id"], doc["_id"], doc["role"],
                                   is_admin=bool(doc.get("is_admin")), actor="migration",
                                   status="active" if doc.get("active", True) else "disabled")
            stats["memberships"] += 1
        record = {**doc, "platform_user_id": person["_id"]}
        for region, tdb in targets.items():
            have = tdb.users.find_one({"_id": doc["_id"]})
            if have is None:
                tdb.users.insert_one(record)
                stats["copied"] += 1
            elif identity_of(have) == identity_of(record):
                stats["skipped"] += 1  # the same person, already copied (by an earlier run or another V1 cell)
            else:
                conflicts.append(doc["_id"])
            stats["per_region"][region] += 1
    _note(j, "conflicts", "users", conflicts)
    stats["conflicts"] = len(conflicts)
    stats["done"] = True
    return stats


IDENTITY_FIELDS = ("_id", "email", "role", "is_admin", "active", "platform_user_id")


def identity_of(user: dict) -> dict:
    """What must agree when a person already has a tenant user record: who they are and their access. Timestamps
    and CRM link state differ between two V1 cells and are kept from the first copy."""
    return {k: (user.get(k) if k != "email" else (user.get(k) or "").lower()) for k in IDENTITY_FIELDS}


# ---- switch and rollback -----------------------------------------------------------------------------

def switch(platform: Platform, src: Database, job_id: str, actor: str | None = None) -> dict:
    """Step 8: the tenant becomes active. Only after a passing reconciliation and an unchanged source. Survey links
    emailed by V1 keep working on the legacy path until the last V1 distribution expires (D-07)."""
    j = job(platform, job_id)
    if j["status"] != "reconciled" or not (j.get("reconciliation") or {}).get("ok"):
        raise MigrationRefused("Reconcile first; the switch needs a passing reconciliation")
    if fingerprint(src) != j["source"]["fingerprint"]:
        raise MigrationRefused("The V1 source changed after the copy started; migrate again from a frozen V1")
    others = _jobs(platform).count_documents({"tenant_id": j["tenant_id"], "_id": {"$ne": job_id},
                                              "status": {"$nin": ["reconciled", "switched", "rolled_back"]}})
    if others:
        raise MigrationRefused("Another V1 cell of this tenant has not reconciled yet; switch when all have")
    last = max((as_utc(d["expires_at"]) for d in src.survey_distributions.find({"expires_at": {"$ne": None}},
                                                                               {"expires_at": 1})), default=None)
    platform.control.db.tenants.update_one({"_id": j["tenant_id"]}, {"$set": {
        "legacy_links_until": last, "migrated_from": {"job_id": job_id, "source_db": src.name}}})
    tenant = platform.control.tenant(j["tenant_id"])
    if last and tenant.get("legacy_links_until") and as_utc(tenant["legacy_links_until"]) > last:
        last = as_utc(tenant["legacy_links_until"])  # another V1 cell's links last longer
    platform.control.db.tenants.update_one({"_id": j["tenant_id"]}, {"$set": {"legacy_links_until": last}})
    activate_tenant(platform, j["tenant_id"], actor)
    now = utcnow()
    platform.control.audit(actor, "migration_switched", j["tenant_id"], {})
    _jobs(platform).update_many({"tenant_id": j["tenant_id"], "status": "reconciled"},
                                {"$set": {"status": "switched", "switched_at": now}})
    return job(platform, job_id)


def rollback(platform: Platform, job_id: str, actor: str | None = None) -> dict:
    """Plan §9. Before the switch: drop the tenant databases and memberships; the tenant is `deleted` and V1
    resumes as it was. After the switch: the tenant is `suspended` (V1 takes over again) and what V2 changed since
    the switch is listed from the tenant audit log for re-entry."""
    j = job(platform, job_id)
    control = platform.control
    tenant = control.tenant(j["tenant_id"])
    if j["status"] == "switched":
        control.set_status(tenant["_id"], "suspended", actor, "migration rollback")
        changes = []
        for region in j["regions"]:
            for a in _target(platform, tenant, region).audit_log.find({"at": {"$gte": j["switched_at"]}},
                                                                    {"action": 1, "object": 1, "record_id": 1,
                                                                     "at": 1, "actor_id": 1}):
                changes.append({**a, "region": region})
        result = {"status": "rolled_back_after_switch", "changes_since_switch": len(changes)}
        _jobs(platform).update_many({"tenant_id": j["tenant_id"], "status": "switched"},
                                    {"$set": {**result, "rolled_back_at": utcnow()}})
        control.audit(actor, "migration_rolled_back", tenant["_id"], {"status": "after_switch"})
        return {**result, "changes": changes}
    if tenant and tenant["status"] != "provisioning":
        raise MigrationRefused(f"The tenant is {tenant['status']}")
    if tenant:
        for region in tenant["regions"]:
            db = _target(platform, tenant, region)
            db.client.drop_database(db.name)
        control.db.tenant_memberships.delete_many({"tenant_id": tenant["_id"]})
        control.db.tenants.update_one({"_id": tenant["_id"]}, {"$set": {  # frees the name for the next attempt
            "status": "deleted", "name": f"{tenant['name']} (rolled back {tenant['_id']})", "updated_at": utcnow()}})
    _jobs(platform).update_many({"tenant_id": j["tenant_id"]},  # every V1 cell of the tenant: its databases are gone
                                {"$set": {"status": "rolled_back", "rolled_back_at": utcnow()}})
    control.audit(actor, "migration_rolled_back", j["tenant_id"], {"status": "before_switch"})
    return {"status": "rolled_back"}


def run(platform: Platform, src: Database, **kw) -> dict:
    """start + copy + reconcile in one call (tests and the CLI's `run`)."""
    from . import reconcile
    j = start(platform, src, **kw)
    copy(platform, src, j["_id"])
    return reconcile.run(platform, src, j["_id"])
