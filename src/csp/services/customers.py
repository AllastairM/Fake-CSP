"""Customer data for pages, read from the CSP's synced CRM cache (guide Phase 4).

Every read applies the person's CRM access grant (`csp.access`): only accounts in the
grant, only objects the grant allows on them, COMMERCIAL fields only with that class.
Aggregates are computed over the same visible set, so a count or total never includes
an account the person cannot open (ROLE_MAPPING section 4).

Freshness (BATCH_SYNC_CONTRACT section 6): every object has a freshness limit. A
record's data is as fresh as the later of its own `synced_at` and the last complete
sync pass of its object. The account page refreshes a stale account live from the CRM
as the person; other objects show their age with a warning when past the limit.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime, timedelta

from pymongo.database import Database

from ..access import Grant
from ..db import as_utc, utcnow
from ..integration.cache import CACHE

FRESHNESS: dict[str, timedelta] = {
    "account": timedelta(minutes=15), "contact": timedelta(minutes=15), "hierarchy_edge": timedelta(minutes=15),
    "subscription": timedelta(hours=1), "contract": timedelta(hours=1), "renewal": timedelta(hours=1),
    "arr_movement": timedelta(hours=1), "onboarding_project": timedelta(hours=1),
    "usage_summary": timedelta(hours=24), "support_summary": timedelta(hours=24), "product": timedelta(hours=24),
}
SOURCE_LABEL = {"usage_summary": "Pendo usage, via the CRM", "support_summary": "Intercom support summary, via the CRM"}
PAGE_SIZE = 25
SORTS = {"name": [("record.display_name", 1), ("_id", 1)], "arr": [("record.arr_usd", -1), ("_id", 1)],
         "updated": [("record.updated_at", -1), ("_id", 1)]}
# Portfolio filters (a CSM's or team's book, unassigned accounts) never list former customers (CSP-D-180).
IN_PORTFOLIO = {"record.account_type": {"$ne": "Former Customer"}}
FILTER_FIELDS = {"type": "record.account_type", "lifecycle": "record.lifecycle_stage", "industry": "record.industry",
                 "region": "record.region", "data_region": "record.data_region"}
HEALTH_OPTIONS = ("Healthy", "Monitor", "At Risk", "Critical", "Not scored")


def attach_health(db: Database, items: list[dict | None]) -> None:
    """Add the CSP's own health (`csp_health`) to account records (guide Phase 5)."""
    from .health import badge, current_for
    ids = [i["id"] for i in items if i]
    cur = current_for(db, ids) if ids else {}
    for i in items:
        if i:
            i["csp_health"] = badge(cur.get(i["id"]))


# ---- freshness -------------------------------------------------------------------------------

def last_sync(db: Database, obj: str) -> datetime | None:
    cp = db.sync_checkpoints.find_one({"_id": obj}, {"last_success_at": 1})
    return as_utc((cp or {}).get("last_success_at"))


def freshness(db: Database, obj: str, synced_at: datetime | None = None, now: datetime | None = None) -> dict:
    """{as_of, limit, stale, never}: how current the cached `obj` data is."""
    now = now or utcnow()
    candidates = [t for t in (last_sync(db, obj), as_utc(synced_at)) if t]
    as_of = max(candidates) if candidates else None
    limit = FRESHNESS.get(obj, timedelta(hours=1))
    minutes = int(limit.total_seconds() // 60)
    label = f"{minutes} minutes" if minutes < 60 else f"{minutes // 60} hour{'s' if minutes >= 120 else ''}"
    return {"object": obj, "as_of": as_of, "limit_minutes": minutes, "limit_label": label,
            "stale": as_of is None or now - as_of > limit, "never": as_of is None,
            "source": SOURCE_LABEL.get(obj, "CRM")}


def cache_ready(db: Database) -> bool:
    """True once accounts have been synced at least once (pages explain an empty cache otherwise)."""
    return last_sync(db, "account") is not None or db.crm_accounts.count_documents({}, limit=1) > 0


# ---- accounts --------------------------------------------------------------------------------

def _visible_query(grant: Grant) -> dict | None:
    flt = grant.account_filter("account", key="_id")
    if flt is None:
        return None
    return {"deleted": False, **flt}


def record_of(grant: Grant, obj: str, doc: dict | None) -> dict | None:
    if not doc or doc.get("deleted") or not doc.get("record"):
        return None
    rec = grant.redact(obj, doc["record"])
    rec["_synced_at"] = doc.get("synced_at")
    rec["_source"] = doc.get("source")
    return rec


def get_account(db: Database, grant: Grant, account_id: str) -> dict | None:
    """The cached account if the grant includes it; None when hidden, missing or deleted."""
    if not grant.sees(account_id):
        return None
    return record_of(grant, "account", db.crm_accounts.find_one({"_id": account_id}))


def assignments_by_account(db: Database, account_ids: list[str]) -> dict[str, dict]:
    return {a["_id"]: a for a in db.csm_assignments.find({"_id": {"$in": account_ids}})}


def search(db: Database, grant: Grant, q: str = "", filters: dict | None = None, sort: str = "name",
           page: int = 1) -> dict:
    """Paged, filtered list of visible accounts with their CSP assignment."""
    base = _visible_query(grant)
    if base is None:
        return {"items": [], "total": 0, "page": 1, "pages": 1}
    conds: list[dict] = [base]
    q = (q or "").strip()[:100]
    if q:
        rx = {"$regex": re.escape(q), "$options": "i"}
        conds.append({"$or": [{"record.display_name": rx}, {"record.legal_name": rx}, {"_id": q}]})
    for key, value in (filters or {}).items():
        if not value:
            continue
        if key in FILTER_FIELDS:
            conds.append({FILTER_FIELDS[key]: value})
        elif key == "csm":
            ids = [a["_id"] for a in db.csm_assignments.find(
                {"$or": [{"primary_csm_id": value}, {"backup_csm_id": value}]}, {"_id": 1})]
            conds += [{"_id": {"$in": ids}}, IN_PORTFOLIO]
        elif key == "team":
            conds += [{"_id": {"$in": [a["_id"] for a in db.csm_assignments.find({"cs_team_id": value}, {"_id": 1})]}},
                      IN_PORTFOLIO]
        elif key == "unassigned":
            assigned = [a["_id"] for a in db.csm_assignments.find({"primary_csm_id": {"$ne": None}}, {"_id": 1})]
            conds += [{"_id": {"$nin": assigned}}, IN_PORTFOLIO]
        elif key == "health":  # the CSP's own status (guide Phase 5)
            scored = {c["_id"]: c.get("effective_status") for c in db.health_current.find(
                {"scored": True}, {"effective_status": 1})}
            if value == "Not scored":
                conds.append({"_id": {"$nin": sorted(scored)}})
            else:
                conds.append({"_id": {"$in": sorted(a for a, s in scored.items() if s == value)}})
        elif key == "level":
            conds.append({"record.parent_id": None} if value == "top" else {"record.parent_id": {"$ne": None}})
    if sort == "arr" and not grant.commercial:
        sort = "name"
    query = {"$and": conds}
    total = db.crm_accounts.count_documents(query)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, page), pages)
    docs = list(db.crm_accounts.find(query).sort(SORTS.get(sort, SORTS["name"]))
                .skip((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))
    items = [record_of(grant, "account", d) for d in docs]
    assigned = assignments_by_account(db, [d["_id"] for d in docs])
    for item in items:
        item["_assignment"] = assigned.get(item["id"])
    attach_health(db, items)
    return {"items": items, "total": total, "page": page, "pages": pages, "sort": sort}


def filter_options(db: Database, grant: Grant) -> dict[str, list[str]]:
    base = _visible_query(grant)
    if base is None:
        return {**{k: [] for k in FILTER_FIELDS}, "health": []}
    out = {key: sorted(v for v in db.crm_accounts.distinct(path, base) if v) for key, path in FILTER_FIELDS.items()}
    out["health"] = list(HEALTH_OPTIONS)
    return out


def portfolio(db: Database, grant: Grant, now: datetime | None = None) -> dict:
    """Dashboard numbers over the visible accounts only."""
    now = now or utcnow()
    base = _visible_query(grant)
    if base is None:
        return {"total": 0, "statuses": Counter(), "at_risk": [], "unassigned": 0, "renewals_90d": None}
    docs = list(db.crm_accounts.find({**base}, {"record": 1, "synced_at": 1, "source": 1, "deleted": 1}))
    accounts = [record_of(grant, "account", d) for d in docs]
    attach_health(db, accounts)
    statuses = Counter(((a.get("csp_health") or {}).get("status") or "Not scored") for a in accounts
                       if a.get("account_type") == "Customer" and a.get("org_role") != "Site")
    at_risk = sorted([a for a in accounts if (a.get("csp_health") or {}).get("status") in ("At Risk", "Critical")],
                     key=lambda a: a["csp_health"]["score"])[:8]
    ids = [a["id"] for a in accounts if a.get("account_type") == "Customer"]
    assigned = {a["_id"] for a in db.csm_assignments.find({"_id": {"$in": ids}, "primary_csm_id": {"$ne": None}},
                                                          {"_id": 1})}
    renewals = None
    flt = grant.account_filter("renewal")
    if flt is not None:
        horizon = (now + timedelta(days=90)).date().isoformat()
        rq = {"deleted": False, **flt, "record.outcome": "Open",
              "record.renewal_date": {"$gte": now.date().isoformat(), "$lte": horizon}}
        renewals = db.crm_renewals.count_documents(rq)
    return {"total": len(accounts), "statuses": statuses, "at_risk": at_risk,
            "unassigned": len([i for i in ids if i not in assigned]), "customers": len(ids), "renewals_90d": renewals}


# ---- hierarchy -------------------------------------------------------------------------------

def hierarchy(db: Database, grant: Grant, account: dict) -> dict:
    """Parent, children and other relationships, limited to accounts the grant includes."""
    aid = account["id"]
    out: dict = {"parent": None, "parent_hidden": False, "children": [], "related": []}
    if account.get("parent_id"):
        out["parent"] = get_account(db, grant, account["parent_id"])
        out["parent_hidden"] = out["parent"] is None
        attach_health(db, [out["parent"]])
    kinds: dict[str, str] = {}
    related: list[tuple[str, str]] = []
    if grant.object_scope("hierarchy_edge") != "none":
        for e in db.crm_hierarchy_edges.find({"deleted": False, "$or": [{"record.parent_id": aid},
                                                                       {"record.child_id": aid}]}):
            r = e["record"]
            if r.get("effective_to") and r["effective_to"] < utcnow().date().isoformat():
                continue
            if r["parent_id"] == aid:
                kinds[r["child_id"]] = r.get("type") or "Child"
            elif r["parent_id"] != account.get("parent_id"):
                related.append((r["parent_id"], r.get("type") or "Parent"))
    child_ids = set(kinds) | {d["_id"] for d in db.crm_accounts.find({"record.parent_id": aid, "deleted": False},
                                                                      {"_id": 1})}
    base = _visible_query(grant)
    if base is not None and child_ids:
        docs = db.crm_accounts.find({"$and": [base, {"_id": {"$in": sorted(child_ids)}}]}).sort("record.display_name", 1)
        for d in docs:
            child = record_of(grant, "account", d)
            child["_relationship"] = kinds.get(child["id"], "Child")
            out["children"].append(child)
    for pid, kind in related:
        acc = get_account(db, grant, pid)
        if acc:
            acc["_relationship"] = kind
            out["related"].append(acc)
    out["hidden_children"] = len(child_ids) - len(out["children"])
    attach_health(db, out["children"] + out["related"])
    return out


def rollup(grant: Grant, account: dict, children: list[dict]) -> dict:
    """Consolidated parent-level context over the parent and the children the person can see."""
    group = [account, *children]
    statuses = Counter(((a.get("csp_health") or {}).get("status") or "Not scored") for a in group)
    arr = sum(a.get("arr_usd") or 0 for a in group) if grant.commercial else None
    return {"accounts": len(group), "statuses": statuses, "arr_usd": arr}


# ---- objects attached to an account ----------------------------------------------------------

def records(db: Database, grant: Grant, obj: str, account_id: str, sort: str | None = None) -> list[dict] | None:
    """Cached records of `obj` on the account, or None when the grant does not allow `obj` there."""
    if not grant.sees(account_id, obj):
        return None
    coll = db[CACHE[obj]]
    query = {"deleted": False, "account_id": account_id}
    cursor = coll.find(query).sort(sort or "_id", 1)
    return [r for r in (record_of(grant, obj, d) for d in cursor) if r]


def one(db: Database, grant: Grant, obj: str, account_id: str) -> dict | None | bool:
    """The single cached record of `obj` for the account (usage, support summary). False when not allowed."""
    if not grant.sees(account_id, obj):
        return False
    return record_of(grant, obj, db[CACHE[obj]].find_one({"account_id": account_id, "deleted": False}))


def contacts(db: Database, grant: Grant, account_id: str) -> list[dict] | None:
    """Contacts linked to the account, with the link's stakeholder role and the CSP relationship context."""
    if not grant.sees(account_id, "contact"):
        return None
    docs = db.crm_contacts.find({"deleted": False, "record.accounts.account_id": account_id}).sort(
        [("record.last_name", 1), ("record.first_name", 1)])
    rels = {r["contact_id"]: r for r in db.contact_relationships.find({"account_id": account_id})}
    out = []
    for d in docs:
        c = record_of(grant, "contact", d)
        link = next((x for x in c.get("accounts", []) if x["account_id"] == account_id), {})
        c["stakeholder_role"], c["is_primary"] = link.get("stakeholder_role"), link.get("is_primary")
        c["_relationship"] = rels.get(c["id"])
        out.append(c)
    return out


def products_catalog(db: Database, grant: Grant) -> list[dict]:
    """Products with, where subscriptions are visible, how many visible accounts hold each."""
    products = [record_of(grant, "product", d) for d in db.crm_products.find({"deleted": False}).sort("record.name", 1)]
    flt = grant.account_filter("subscription")
    counts: dict[str, set] = {}
    if flt is not None:
        for s in db.crm_subscriptions.find({"deleted": False, **flt}, {"record.product_id": 1, "record.status": 1,
                                                                         "account_id": 1}):
            if (s["record"].get("status") or "").lower() == "active":
                counts.setdefault(s["record"]["product_id"], set()).add(s["account_id"])
    for p in products:
        p["_accounts"] = len(counts.get(p["id"], ())) if flt is not None else None
    return products


def product_accounts(db: Database, grant: Grant, product_id: str) -> list[dict] | None:
    """Subscriptions to one product on visible accounts, with the account and its usage."""
    flt = grant.account_filter("subscription")
    if flt is None:
        return None
    subs = [record_of(grant, "subscription", d) for d in db.crm_subscriptions.find(
        {"deleted": False, "record.product_id": product_id, **flt}).sort("record.end_date", 1)]
    accounts = {a["_id"]: a for a in db.crm_accounts.find({"_id": {"$in": [s["account_id"] for s in subs]}})}
    usage = {u["account_id"]: u for u in db.crm_usage.find({"deleted": False,
                                                            "account_id": {"$in": [s["account_id"] for s in subs]}})}
    out = []
    for s in subs:
        acc = record_of(grant, "account", accounts.get(s["account_id"]))
        if acc is None or not grant.sees(s["account_id"]):
            continue
        s["_account"] = acc
        attach_health(db, [acc])
        s["_usage"] = record_of(grant, "usage_summary", usage.get(s["account_id"])) if grant.sees(
            s["account_id"], "usage_summary") else None
        out.append(s)
    return out


def days_until(value: str | None, today: date | None = None) -> int | None:
    if not value:
        return None
    try:
        return (date.fromisoformat(str(value)[:10]) - (today or utcnow().date())).days
    except ValueError:
        return None
