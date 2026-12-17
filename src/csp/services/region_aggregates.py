"""V2 Phase 4, decision D-11 (CSP-D-137): combined figures across a tenant's regions, from aggregates only.

Each regional database computes, for itself, a few approved **aggregate-only** documents (`region_aggregates`):

* `revenue`, per reporting period: the sums the revenue engine already keeps (`revenue.COMPONENTS` and
  `revenue.COUNTS`), combined from the region's account snapshots with `revenue.combine`;
* `health`: the number of customer accounts in each health status, as the V1 health distribution counts them.

A document holds those numbers, the region, the period and when it was computed: no account, contact, user or
record id, no name and no text. Each region copies its own documents to the tenant's other regional databases
(`deliver`, through `AggregateReplica`, which accepts nothing but such a document from the region it names), so a
cell can show a tenant-wide figure while reading only its own database, and no record ever leaves its region.

A combined figure is the V1 calculation over the regions' sums: `revenue.combine` for revenue (ratios from the
summed cohort figures, never averaged), plain sums for counts. It is shown only when every region of the tenant has
reported recently (`MAX_AGE`); otherwise the widget names the missing regions and shows no total.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta

from pymongo.database import Database

from ..access import Grant
from ..db import as_utc, utcnow
from ..log import get_logger
from . import reports, revenue

logger = get_logger("csp.region_aggregates")

REVENUE_FIELDS = (*revenue.COMPONENTS, *revenue.COUNTS)
HEALTH_FIELDS = ("accounts", *reports.STATUSES, "Not scored")
FIELDS = {"revenue": REVENUE_FIELDS, "health": HEALTH_FIELDS}
COPY_KEYS = ("_id", "region", "family", "kind", "period", "values", "complete", "frozen", "in_progress",
             "as_of_day", "computed_at", "hash")
MAX_PERIODS = 60  # per kind: more than the longest revenue history (36 months)
MAX_AGE = timedelta(hours=24)  # a region that has not reported for this long counts as missing
HEARTBEAT = timedelta(hours=1)  # an unchanged aggregate is stamped and sent again this often
DELIVER_BATCH = 500

# Background computation sees every account of its own region, as the company snapshot does.
_ALL = Grant(user_id="system:region_aggregates", scope="all", field_classes=frozenset({"COMMERCIAL"}),
             object_scopes={o: "all" for o in ("account", "subscription", "arr_movement", "renewal", "product")})


class AggregateRefused(Exception):
    """A copy that is not an aggregate-only document of the region it claims to come from."""


def ensure_schema(db: Database) -> None:
    """Schema step 5 (V2 Phase 4)."""
    db.region_aggregates.create_index([("family", 1), ("kind", 1), ("period", 1)])
    db.region_aggregates.create_index([("region", 1)])


def _region(db: Database) -> str:
    return (db.meta.find_one({"_id": "tenant"}) or {}).get("region") or "local"


def _hash(doc: dict) -> str:
    keep = {k: doc.get(k) for k in ("values", "complete", "frozen", "in_progress", "as_of_day")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:20]


def compute(db: Database, now: datetime | None = None) -> list[dict]:
    """This region's aggregate documents, from what is stored here."""
    now = now or utcnow()
    region = _region(db)
    out = []
    for kind in revenue.KINDS:
        # From this region's account snapshots: the period list (and company snapshots) may live in the home region
        # only, as V1 periods do after the migration. Period labels of one kind sort in time order.
        periods = sorted(db.revenue_snapshots.distinct("period", {"kind": kind, "scope": "account"}),
                         reverse=True)[:MAX_PERIODS]
        for period in periods:
            snaps = list(db.revenue_snapshots.find({"kind": kind, "period": period, "scope": "account"}))
            if not snaps:
                continue
            fig = revenue.combine(snaps)
            out.append({"_id": f"{region}:revenue:{kind}:{period}", "region": region, "family": "revenue",
                        "kind": kind, "period": period, "values": {k: fig[k] for k in REVENUE_FIELDS},
                        "complete": all(s.get("complete") for s in snaps), "frozen": all(s.get("frozen") for s in snaps),
                        "in_progress": any(s.get("in_progress") for s in snaps),
                        "as_of_day": max(str(s.get("as_of_day") or "") for s in snaps) or None, "computed_at": now})
    sc = reports.scope(db, _ALL, {})
    c = Counter(a["status"] for a in sc.accounts)
    out.append({"_id": f"{region}:health", "region": region, "family": "health", "kind": None, "period": None,
                "values": {"accounts": len(sc.accounts), **{s: c.get(s, 0) for s in HEALTH_FIELDS[1:]}},
                "complete": True, "frozen": False, "in_progress": False, "as_of_day": now.date().isoformat(),
                "computed_at": now})
    for d in out:
        d["hash"] = _hash(d)
    return out


def refresh(db: Database, now: datetime | None = None) -> dict:
    """Store this region's aggregates (worker job `region_aggregates`). A changed document, or an unchanged one
    last stamped more than HEARTBEAT ago, gets `computed_at` = now and is delivered again to every other region, so
    the others can tell a region that is reporting from one that has stopped."""
    now = now or utcnow()
    written = unchanged = 0
    for d in compute(db, now):
        old = db.region_aggregates.find_one({"_id": d["_id"]}, {"hash": 1, "computed_at": 1})
        if old and old.get("hash") == d["hash"]:
            if now - as_utc(old["computed_at"]) >= HEARTBEAT:
                db.region_aggregates.update_one({"_id": d["_id"]}, {"$set": {"computed_at": now, "delivered": {}}})
            unchanged += 1
            continue
        db.region_aggregates.replace_one({"_id": d["_id"]}, {**d, "delivered": {}}, upsert=True)
        written += 1
    return {"written": written, "unchanged": unchanged}


class AggregateReplica:
    """Write access to another region's `region_aggregates`, for one source region's aggregate documents only."""

    def __init__(self, db: Database, source_region: str):
        self._coll = db.region_aggregates
        self.source = source_region

    def put(self, doc: dict) -> bool:
        clean = {k: doc.get(k) for k in COPY_KEYS}
        check(clean, self.source)
        have = self._coll.find_one({"_id": clean["_id"]}, {"region": 1, "computed_at": 1})
        if have and have.get("region") != self.source:
            raise AggregateRefused("another region's document")
        if have and as_utc(have.get("computed_at")) >= as_utc(clean["computed_at"]):
            return False  # a newer copy is already there: deliveries may arrive out of order
        self._coll.replace_one({"_id": clean["_id"]}, clean, upsert=True)
        return True


def check(doc: dict, source: str) -> None:
    """Refuse anything that is not an aggregate-only document of `source`."""
    family = doc.get("family")
    if doc.get("region") != source or not str(doc.get("_id") or "").startswith(f"{source}:"):
        raise AggregateRefused("region")
    if family not in FIELDS or set(doc) - set(COPY_KEYS):
        raise AggregateRefused("shape")
    values = doc.get("values")
    if not isinstance(values, dict) or set(values) != set(FIELDS[family]):
        raise AggregateRefused("values")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values.values()):
        raise AggregateRefused("values")
    if not isinstance(doc.get("computed_at"), datetime):
        raise AggregateRefused("computed_at")


def deliver(platform, tenant_id: str, db: Database, now: datetime | None = None) -> dict:
    """Copy this region's changed aggregates to the tenant's other regions (every worker pass). A region that
    cannot be reached is tried again on the next pass."""
    out = {"delivered": 0, "failed": 0}
    tenant = platform.control.tenant(tenant_id)
    if not tenant or tenant.get("status") != "active":
        return out
    region = _region(db)
    targets = [r for r in tenant.get("regions") or {} if r != region]
    if not targets:
        return out
    now = now or utcnow()
    pending = {"region": region, "$or": [{f"delivered.{r}": {"$exists": False}} for r in targets]}
    replicas: dict[str, AggregateReplica | None] = {}
    for doc in db.region_aggregates.find(pending).limit(DELIVER_BATCH):
        done = dict(doc.get("delivered") or {})
        for r in targets:
            if r in done:
                continue
            if r not in replicas:
                try:
                    replicas[r] = AggregateReplica(platform.provider.replica_database(tenant, r), region)
                except Exception as exc:  # noqa: BLE001 - unreachable region: next pass
                    replicas[r] = None
                    logger.warning("aggregate_delivery_failed", extra={"tenant_id": tenant_id, "region": r,
                                                                       "error": type(exc).__name__})
            if replicas[r] is None:
                out["failed"] += 1
                continue
            try:
                replicas[r].put(doc)
                done[r] = now
                out["delivered"] += 1
            except Exception as exc:  # noqa: BLE001 - refused or conflicting: reported, tried again
                out["failed"] += 1
                logger.warning("aggregate_delivery_failed", extra={"tenant_id": tenant_id, "region": r,
                                                                   "error": type(exc).__name__})
        db.region_aggregates.update_one({"_id": doc["_id"]}, {"$set": {"delivered": done}})
    return out


def combined(db: Database, regions, family: str, kind: str | None = None, period: str | None = None,
             now: datetime | None = None) -> dict:
    """The tenant-wide figure from each region's aggregate in this database: {total, parts, missing}. `total` is
    None unless every region has reported within MAX_AGE."""
    now = now or utcnow()
    regions = list(regions) or [_region(db)]
    ids = [f"{r}:health" if family == "health" else f"{r}:revenue:{kind}:{period}" for r in regions]
    docs = {d["region"]: d for d in db.region_aggregates.find({"_id": {"$in": ids}})}
    parts, missing = [], []
    for r in regions:
        d = docs.get(r)
        if not d or now - as_utc(d["computed_at"]) > MAX_AGE:
            missing.append(r)
            continue
        parts.append({"region": r, "values": d["values"], "computed_at": d["computed_at"],
                      "complete": d.get("complete"), "frozen": d.get("frozen")})
    total = None
    if not missing:
        if family == "revenue":
            total = revenue.combine([p["values"] for p in parts])
        else:
            total = {k: sum(p["values"].get(k, 0) for p in parts) for k in HEALTH_FIELDS}
    return {"total": total, "parts": parts, "missing": missing}
