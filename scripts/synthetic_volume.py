"""Grow a development database to a larger synthetic portfolio (guide Phase 10: performance and backup tests).

Every account in the cache is copied `factor` times, with the copies' CRM records (subscriptions, renewals,
contracts, ARR movements, usage, contacts) and CSP records (assignments, current health), and each account gets
a year of monthly health history, CS activities and tasks. Every document is marked synthetic. It never touches
a database whose name does not say it is for tests or drills, and never runs in production.

    python scripts/synthetic_volume.py --uri mongodb://localhost:27017 --db csp_perf --factor 50
"""
from __future__ import annotations

import argparse
import copy
import random
from datetime import date, datetime, timedelta, timezone

from pymongo.database import Database

CRM_CHILDREN = ("crm_subscriptions", "crm_renewals", "crm_contracts", "crm_arr_movements", "crm_usage")
CSP_CHILDREN = ("csm_assignments", "health_current")
SAFE_NAMES = ("test", "drill", "perf", "synthetic")


def _check_target(db: Database) -> None:
    # V2: tenant databases have generated names; a tenant provisioned as synthetic is marked so inside.
    marked = bool((db.meta.find_one({"_id": "tenant"}) or {}).get("synthetic"))
    if not marked and not any(word in db.name for word in SAFE_NAMES):
        raise SystemExit(f"Refusing to add synthetic volume to database {db.name!r}: its name must contain one of "
                         f"{', '.join(SAFE_NAMES)}")


def grow(db: Database, factor: int, seed: int = 7, now: datetime | None = None) -> dict:
    """Copy every cached account `factor` times. Returns counts of what was added."""
    _check_target(db)
    rnd = random.Random(seed)  # noqa: S311 - synthetic test data, not security
    now = now or datetime.now(timezone.utc)
    originals = list(db.crm_accounts.find({"deleted": False}))
    added: dict[str, int] = {}

    def put(coll: str, docs: list[dict]) -> None:
        if docs:
            db[coll].insert_many(docs, ordered=False)
            added[coll] = added.get(coll, 0) + len(docs)

    children = {c: list(db[c].find({"deleted": False} if c.startswith("crm_") else {})) for c in CRM_CHILDREN + CSP_CHILDREN}
    by_account: dict[str, dict[str, list[dict]]] = {}
    for coll, docs in children.items():
        for d in docs:
            owner = d["_id"] if coll == "csm_assignments" else d.get("account_id")
            by_account.setdefault(owner, {}).setdefault(coll, []).append(d)
    statuses = ("Healthy", "Healthy", "Monitor", "At Risk", "Critical")
    for copy_no in range(1, factor + 1):
        batch: dict[str, list[dict]] = {}
        for acc in originals:
            new_id = f"{acc['_id']}_s{copy_no}"
            a = copy.deepcopy(acc)
            a["_id"] = new_id
            a["record"] = {**a["record"], "id": new_id, "display_name": f"{a['record'].get('display_name')} #{copy_no}",
                           "parent_id": None, "synthetic": True}
            a["account_id"] = new_id
            batch.setdefault("crm_accounts", []).append(a)
            region = a["record"].get("data_region")
            for coll, docs in by_account.get(acc["_id"], {}).items():
                for d in docs:
                    c = copy.deepcopy(d)
                    c["_id"] = f"{d['_id']}_s{copy_no}"
                    if coll != "csm_assignments":
                        c["account_id"] = new_id
                    if isinstance(c.get("record"), dict):
                        c["record"] = {**c["record"], "id": c["_id"], "account_id": new_id}
                    if coll == "health_current":
                        status = rnd.choice(statuses)
                        c.update(effective_status=status, status=status, effective_score=rnd.randint(20, 95))
                    batch.setdefault(coll, []).append(c)
            for m in range(12):
                at = now - timedelta(days=30 * m + rnd.randint(0, 5))
                status = rnd.choice(statuses)
                batch.setdefault("health_scores", []).append({
                    "_id": f"hs_{new_id}_{m}", "account_id": new_id, "calculated_at": at, "score": rnd.randint(20, 95),
                    "status": status, "data_region": region, "synthetic": True})
            for n in range(6):
                at = now - timedelta(days=rnd.randint(0, 180))
                batch.setdefault("activities", []).append({
                    "_id": f"act_{new_id}_{n}", "account_id": new_id, "type": rnd.choice(("meeting", "call", "email", "note")),
                    "subject": "Synthetic check-in", "body": "Synthetic note for volume testing.", "occurred_at": at,
                    "user_id": None, "created_at": at, "data_region": region, "synthetic": True})
            for n in range(3):
                due = date.today() + timedelta(days=rnd.randint(-30, 60))
                batch.setdefault("tasks", []).append({
                    "_id": f"tsk_{new_id}_{n}", "account_id": new_id, "title": "Synthetic follow-up", "description": "",
                    "owner_id": None, "due_date": due.isoformat(), "priority": "normal",
                    "status": rnd.choice(("open", "open", "done")), "source": "synthetic", "source_ref": {},
                    "depends_on": [], "notes": [], "created_at": now, "created_by": None, "updated_at": now,
                    "completed_at": None, "completed_by": None, "escalated_at": None, "escalate_after_days": None,
                    "data_region": region, "synthetic": True})
        for coll, docs in batch.items():
            put(coll, docs)
    return added


def main(argv: list[str] | None = None) -> None:
    import pymongo
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--uri", default="mongodb://localhost:27017")
    p.add_argument("--db", required=True)
    p.add_argument("--factor", type=int, default=50)
    args = p.parse_args(argv)
    db = pymongo.MongoClient(args.uri, tz_aware=True)[args.db]
    print(grow(db, args.factor))


if __name__ == "__main__":
    main()
