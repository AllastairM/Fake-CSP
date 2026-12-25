"""Data residency (guide Phase 10; PRD 15.3; P1-AD-17).

Production runs one **regional cell** per CRM data region: `us-east-1` (US) and `eu-west-1` (Ireland). A cell
is configured with `CSP_CELL_REGION` and then:

* stores only CRM records whose account is in its region (`decide`, called by the sync cache), so other
  regions' customer data never lands in its database; a cached record that stops belonging to the region
  (its account moved) is replaced by a tombstone;
* drops CRM events about other regions after checking their signature, before they are stored;
* refuses to start when `AWS_REGION` (set by ECS) differs from the cell region;
* checks itself (`check`): every account-scoped document in the cell must carry the cell's region. The worker
  runs the check daily and raises an integration alert on any finding.

With no cell region (development, the demo), everything is stored and `data_region` is only recorded. Fully
anonymous survey responses carry no account and no region by design (CSP-D-093).
"""
from __future__ import annotations

from datetime import datetime

from pymongo.database import Database

REGIONS = {"us-east-1": "United States (N. Virginia)", "eu-west-1": "Ireland"}

# CSP collections whose documents belong to one account, with the field that names the account. Most also carry
# the account's `data_region`.
ACCOUNT_KEY = {"csm_assignments": "_id", "intelligence_current": "_id"}
ACCOUNT_SCOPED = ("csm_assignments", "activities", "contact_relationships", "health_scores", "health_current",
                  "tasks", "playbook_executions", "success_plans", "survey_distributions", "survey_responses",
                  "survey_messages", "intelligence_current", "renewal_assessments", "csqls",
                  "survey_projection_state")  # V2 Phase 10: one per projected survey result

_cell: str | None = None


def configure(settings) -> None:
    global _cell
    _cell = getattr(settings, "cell_region", None) or None


def cell() -> str | None:
    return _cell


def set_cell(region: str | None) -> None:
    """For tests and scripts: act as the given cell (None: no cell)."""
    global _cell
    _cell = region


def account_region(db: Database, obj: str, record: dict | None, account_id: str | None) -> str | None:
    """The data region a CRM record belongs to: its own `data_region`, else its account's."""
    rec = record or {}
    if rec.get("data_region"):
        return rec["data_region"]
    if obj == "product" or obj == "user":
        return None  # catalog and directory data are global (P1-AD-17: global directory)
    if account_id:
        acc = db.crm_accounts.find_one({"_id": account_id}, {"record.data_region": 1})
        return ((acc or {}).get("record") or {}).get("data_region")
    return None


def _cell_accounts(db: Database, ids: list[str]) -> set[str]:
    return {a["_id"] for a in db.crm_accounts.find({"_id": {"$in": ids}, "record.data_region": _cell,
                                                    "deleted": False}, {"_id": 1})}


def _foreign_accounts(db: Database, ids: list[str]) -> set[str]:
    return {a["_id"] for a in db.residency_foreign_accounts.find({"_id": {"$in": ids}}, {"_id": 1})}


def note_account(db: Database, account_id: str, region: str | None) -> None:
    """Remember which accounts belong to another region (id and region code only, no record content), so a
    record of such an account can be told apart from one whose account has not synced yet (CSP-D-108)."""
    if not _cell:
        return
    if region == _cell:
        db.residency_foreign_accounts.delete_one({"_id": account_id})
    else:
        db.residency_foreign_accounts.update_one({"_id": account_id}, {"$set": {"region": region}}, upsert=True)


STORE, OTHER_REGION, ACCOUNT_UNKNOWN = "store", "other_region", "account_unknown"


def decide(db: Database, obj: str, record: dict | None, account_id: str | None) -> str:
    """Whether this cell stores a CRM record: STORE, OTHER_REGION (its account is in another region) or
    ACCOUNT_UNKNOWN (its account has not synced into this cell yet; not stored, and counted as drift by the
    reconcile so a failed account sync cannot hide its records). Without a cell, everything is stored.
    A contact belongs to every region where it has an account (see `minimise`)."""
    if not _cell or obj in ("product", "user"):
        return STORE
    if obj == "contact":
        ids = [link.get("account_id") for link in (record or {}).get("accounts") or [] if link.get("account_id")]
        if _cell_accounts(db, ids):
            return STORE
        return OTHER_REGION if ids and set(ids) <= _foreign_accounts(db, ids) else ACCOUNT_UNKNOWN
    region = account_region(db, obj, record, account_id)
    if region == _cell:
        return STORE
    if obj == "account" or region or (account_id and _foreign_accounts(db, [account_id])):
        return OTHER_REGION
    if obj == "hierarchy_edge" and (record or {}).get("parent_id") and _cell_accounts(db, [record["parent_id"]]):
        # A region-filtered sync (contract 1.4.0) sends an edge to the region of either account. An edge belongs
        # with its child; sent here for its parent, its child is another region's account (never sent here).
        return OTHER_REGION
    return ACCOUNT_UNKNOWN


def allows(db: Database, obj: str, record: dict | None, account_id: str | None) -> bool:
    """True when this cell may store the record (see `decide`)."""
    return decide(db, obj, record, account_id) == STORE


def minimise(db: Database, obj: str, record: dict | None) -> dict | None:
    """In a cell, keep only the contact's links to this cell's accounts."""
    if not _cell or obj != "contact" or not record:
        return record
    links = record.get("accounts") or []
    here = _cell_accounts(db, [link.get("account_id") for link in links if link.get("account_id")])
    return {**record, "accounts": [link for link in links if link.get("account_id") in here]}


def check(db: Database, region: str | None = None, limit: int = 50) -> dict:
    """Find documents in this database that do not belong to `region` (default: the configured cell).

    A document is a finding when it is an account of another region, a record tied to an account that is not
    one of this region's accounts, a contact linked to such an account, or a CSP document whose own
    `data_region` differs. Fully anonymous survey responses carry no account by design and are not findings."""
    from .integration.cache import CACHE
    region = region or _cell
    if not region:
        return {"region": None, "ok": True, "findings": [], "counts": {}, "checked": [],
                "note": "No cell region is configured; data_region is recorded but not enforced."}
    here = [a["_id"] for a in db.crm_accounts.find({"record.data_region": region}, {"_id": 1})]
    queries: dict[str, dict] = {}
    for obj, coll in CACHE.items():
        if obj in ("product", "user"):
            continue  # catalog and directory data are global (P1-AD-17)
        if obj == "account":  # tombstones carry no record, so only live accounts are checked
            queries[coll] = {"deleted": False, "record.data_region": {"$ne": region}}
        elif obj == "contact":
            queries[coll] = {"deleted": False, "record.accounts": {"$elemMatch": {"account_id": {"$nin": here}}}}
        else:
            queries[coll] = {"deleted": False, "account_id": {"$nin": [*here, None]}}
    for coll in ACCOUNT_SCOPED:
        key = ACCOUNT_KEY.get(coll, "account_id")
        q = {key: {"$ne": None},
             "$or": [{"data_region": {"$nin": [region, None]}}, {key: {"$nin": here}}]}
        if coll == "survey_responses":
            q["anonymity"] = {"$ne": "anonymous"}
        queries[coll] = q
    findings: list[dict] = []
    counts: dict[str, int] = {}
    for coll, q in queries.items():
        n = db[coll].count_documents(q)
        if n:
            counts[coll] = n
            findings += [{"collection": coll, "id": d["_id"]} for d in db[coll].find(q, {"_id": 1}).limit(limit)]
    return {"region": region, "ok": not counts, "findings": findings[:limit], "counts": counts,
            "checked": list(queries)}


def run_check(db: Database, now: datetime) -> dict:
    """The worker's daily residency check: store the result and alert on findings."""
    result = check(db)
    db.meta.update_one({"_id": "residency_check"}, {"$set": {**result, "at": now}}, upsert=True)
    if result["region"] and not result["ok"]:
        from .integration.monitoring import raise_alert
        raise_alert(db, "residency", f"Documents outside the {result['region']} cell: "
                    + ", ".join(f"{c} {n}" for c, n in sorted(result["counts"].items())), now)
    return {"region": result["region"], "ok": result["ok"], "collections": len(result["counts"])}
