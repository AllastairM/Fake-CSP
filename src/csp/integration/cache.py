"""The CSP's versioned cache of CRM records (guide Phase 3).

One collection per CRM object, keyed by the CRM id. A write lands only if its
version is newer than the cached one, so events and sync pages may arrive in any
order and any number of times. Records come from the integration user, so they
hold COMMERCIAL fields; restricted classes never reach this far (the contract
excludes them and `scrub` drops them again). Pages that show cached data to a
person apply that person's CRM access grant (guide Phase 4 onwards).
"""
from __future__ import annotations

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from .. import residency
from ..crm_client import scrub
from ..db import utcnow

CACHE = {
    "account": "crm_accounts", "hierarchy_edge": "crm_hierarchy_edges", "contact": "crm_contacts",
    "product": "crm_products", "contract": "crm_contracts", "subscription": "crm_subscriptions",
    "renewal": "crm_renewals", "arr_movement": "crm_arr_movements", "opportunity": "crm_opportunities",
    "usage_summary": "crm_usage", "support_summary": "crm_support_summaries",
    "onboarding_project": "crm_onboarding_projects", "user": "crm_user_records",
}
INDEXES = {name: [([("account_id", 1)], {}), ([("synced_at", -1)], {})] for name in CACHE.values()}

# CSP-D-180 (V2 Phase 11): the CSP keeps customers and former customers, with their sites, never prospects, partners
# or other accounts. Every sync call asks the CRM for these types only (contract 1.6.0); `upsert` refuses any other
# account again as a safety net. Former customers are kept for history and revenue but not scored or put in
# portfolios (health.ELIGIBLE and the portfolio filters take Customer only).
KEPT_ACCOUNT_TYPES = ("Customer", "Former Customer")
NOT_KEPT = "not_kept"


def kept(record: dict | None) -> bool:
    """Whether the CSP keeps this CRM account: a customer, a former customer, or a site (the CRM sends a site only
    with a kept account, whatever the site's own type)."""
    r = record or {}
    kind = r.get("account_type")  # required by the contract; a record without it is not judged here
    return kind is None or kind in KEPT_ACCOUNT_TYPES or r.get("org_role") == "Site"


def account_of(obj: str, record: dict | None, record_id: str) -> str | None:
    if obj in ("account", "usage_summary", "support_summary"):
        return record_id if obj == "account" else (record or {}).get("account_id", record_id)
    if obj == "hierarchy_edge":
        return (record or {}).get("child_id")
    return (record or {}).get("account_id")


def get(db: Database, obj: str, record_id: str) -> dict | None:
    return db[CACHE[obj]].find_one({"_id": record_id})


def upsert(db: Database, obj: str, item: dict, source: str) -> str:
    """Store a sync item ({id, version, updated_at, deleted, record}) if newer.
    Returns "inserted", "updated" or "stale"; in a regional cell also "other_region" or "account_unknown"
    when the record is not stored (residency.decide)."""
    coll = db[CACHE[obj]]
    deleted = bool(item.get("deleted"))
    record = None if deleted else scrub(item.get("record") or {})
    doc = {"version": int(item["version"]), "updated_at": item.get("updated_at"), "deleted": deleted,
           "record": record, "account_id": account_of(obj, record, item["id"]), "synced_at": utcnow(),
           "source": source}
    if deleted:
        prior = coll.find_one({"_id": item["id"]}, {"account_id": 1})
        doc["account_id"] = (prior or {}).get("account_id") or doc["account_id"]
    else:
        if obj == "account" and not kept(record):
            # A prospect or other account the CSP does not keep (CSP-D-180): a copy kept from before becomes a tombstone.
            coll.update_one({"_id": item["id"], "deleted": False, "version": {"$lt": doc["version"]}},
                            {"$set": {**doc, "deleted": True, "record": None}})
            return NOT_KEPT
        if obj == "account":
            residency.note_account(db, item["id"], (record or {}).get("data_region"))
        decision = residency.decide(db, obj, record, doc["account_id"])
        if decision != residency.STORE:
            # guide Phase 10: a regional cell stores only its own region's records. A copy cached while the
            # record still belonged here (its account has since moved region) becomes a tombstone.
            if decision == residency.OTHER_REGION:
                left = coll.update_one({"_id": item["id"], "deleted": False, "version": {"$lt": doc["version"]}},
                                       {"$set": {**doc, "deleted": True, "record": None}})
                if obj == "account" and left.modified_count:
                    # The account left this region (contract 1.4.0 pages still send it once, with its new region).
                    # Contacts here keep only their links to this region's accounts, as the CRM now trims them.
                    db[CACHE["contact"]].update_many({"record.accounts.account_id": item["id"]},
                                                     {"$pull": {"record.accounts": {"account_id": item["id"]}}})
            return decision
        doc["record"] = residency.minimise(db, obj, record)
    before = coll.find_one({"_id": item["id"]}) if obj in WATCHED else None
    res = coll.update_one({"_id": item["id"], "version": {"$lt": doc["version"]}}, {"$set": doc})
    if res.matched_count:
        _changed(db, obj, before, {"_id": item["id"], **doc}, "updated")
        return "updated"
    try:
        coll.insert_one({"_id": item["id"], **doc})
    except DuplicateKeyError:
        return "stale"
    _changed(db, obj, None, {"_id": item["id"], **doc}, "inserted")
    return "inserted"


# CRM objects whose changes can trigger playbooks and automations (guide Phase 8)
WATCHED = frozenset({"account", "subscription", "usage_summary", "support_summary"})


def _changed(db: Database, obj: str, before: dict | None, after: dict, outcome: str) -> None:
    if obj not in WATCHED:
        return
    from ..services import events
    events.on_cache_change(db, obj, before, after, outcome)


def mark_deleted(db: Database, obj: str, record_id: str, version: int | None = None, source: str = "event") -> str:
    """The CRM no longer returns the record: keep a tombstone so a late, older event cannot revive it."""
    current = get(db, obj, record_id)
    v = max(int(version or 0), int((current or {}).get("version") or 0) + 1)
    return upsert(db, obj, {"id": record_id, "version": v, "updated_at": None, "deleted": True}, source)


def drop_not_kept(db: Database) -> dict[str, int]:
    """CSP-D-180: remove the CRM records of accounts the CSP no longer keeps (prospects, partners, other accounts that
    are not sites), cached before the account type filter. Each becomes a tombstone with no content (a late, older
    record cannot revive it); contacts lose their links to those accounts, and a contact left with no account is
    removed too. Idempotent. CSP-owned records are not touched: the CSP never put prospects in portfolios."""
    gone = [d["_id"] for d in db[CACHE["account"]].find({"deleted": False}, {"record.account_type": 1,
                                                                            "record.org_role": 1})
            if not kept(d.get("record"))]
    out = {"accounts": 0, "records": 0, "contacts": 0}
    if not gone:
        return out
    tomb = {"deleted": True, "record": None, "synced_at": utcnow(), "source": "not_kept"}
    out["accounts"] = db[CACHE["account"]].update_many({"_id": {"$in": gone}}, {"$set": tomb}).modified_count
    for obj, name in CACHE.items():
        if obj in ("account", "contact", "product", "user"):
            continue
        out["records"] += db[name].update_many({"account_id": {"$in": gone}, "deleted": False},
                                               {"$set": tomb}).modified_count
    contacts = db[CACHE["contact"]]
    linked = contacts.distinct("_id", {"record.accounts.account_id": {"$in": gone}})
    contacts.update_many({"_id": {"$in": linked}}, {"$pull": {"record.accounts": {"account_id": {"$in": gone}}}})
    out["contacts"] = contacts.update_many({"_id": {"$in": linked}, "deleted": False, "record.accounts": {"$size": 0}},
                                           {"$set": tomb}).modified_count
    return out


def counts(db: Database) -> dict[str, dict[str, int]]:
    out = {}
    for obj, name in CACHE.items():
        total = db[name].count_documents({})
        deleted = db[name].count_documents({"deleted": True})
        out[obj] = {"live": total - deleted, "deleted": deleted}
    return out
