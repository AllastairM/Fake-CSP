"""Reconciliation (migration plan §8). Every check compares the frozen V1 source with the tenant databases.

Checks: the source is unchanged; the copy is complete with nothing unroutable or conflicting; the exact set of
record ids per collection and region (so counts, and counts per account, match); a SHA-256 of every copied record
(records changed on the way are compared without the changed fields); references resolve inside the same
tenant-region database; business totals (ARR, closed revenue periods, health distribution, open executions, tasks,
CSQLs, survey responses and NPS by survey); residency over every account collection; identity (one membership and
one tenant user record per V1 user, no V1 administrator made a platform role).

`run` returns the full report. The migration job (control plane) keeps only check names, pass or fail, counts and
at most 20 ids per finding: business figures (ARR, NPS, status counts) never reach the control plane.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from pymongo.database import Database

from ..db import utcnow
from ..tenancy.platform import Platform
from . import plan
from .plan import ACCOUNT, DROP, REBUILD, UNROUTABLE
from .v1 import FINDINGS_KEPT, Router, _jobs, _target, canonical, doc_hash, fingerprint, identity_of, job

PROVISIONED = {"meta": {"tenant", "crm_connection"}}  # written by provisioning, not by the copy
V2_ONLY = ("schema_migrations", "config_items", "config_versions", "config_activations", "config_publications",
           "region_aggregates")
REFERENCES = [  # (collection, field, target collection, target field)
    ("health_scores", "model_id", "health_models", "_id"),
    ("survey_responses", "version_id", "survey_versions", "_id"),
    ("survey_distributions", "version_id", "survey_versions", "_id"),
    ("survey_tokens", "distribution_id", "survey_distributions", "_id"),
    ("playbook_executions", "version_id", "playbook_versions", "_id"),
    ("tasks", "source_ref.execution_id", "playbook_executions", "_id"),
    ("automation_runs", "version_id", "automation_versions", "_id"),
    ("notifications", "user_id", "users", "_id"),
    ("work_items", "ref.execution_id", "playbook_executions", "_id"),
]
STRIP = {"jobs": ("lease_owner", "lease_expires_at")}


def _get(doc: dict, path: str):
    for part in path.split("."):
        doc = (doc or {}).get(part) if isinstance(doc, dict) else None
    return doc


def _check(name: str, ok: bool, **detail) -> dict:
    return {"name": name, "ok": bool(ok), **detail}


def _comparable(coll: str, doc: dict) -> str:
    """SHA-256 of the canonical JSON of a record, without the fields the copy changes by design."""
    if coll == "users":  # people: who they are and their access (CSP-D-114); see v1.identity_of
        return doc_hash({k: v for k, v in identity_of(doc).items() if k != "platform_user_id"})
    d = {k: v for k, v in doc.items() if k not in STRIP.get(coll, ())}
    if coll == "crm_contacts":
        d = {**d, "record": {k: v for k, v in (d.get("record") or {}).items() if k != "accounts"}}
    return doc_hash(d)


def expected_ids(src: Database, router: Router, regions: list[str]) -> dict[str, dict[str, set]]:
    """{region: {collection: ids}} the copy must have produced, from the same routing rules."""
    out: dict[str, dict[str, set]] = {r: defaultdict(set) for r in regions}
    for coll in src.list_collection_names():
        if coll.startswith("system."):
            continue
        placement, action, _ = plan.PLAN[coll]
        if action in ("drop", "rebuild") or placement in (DROP, REBUILD):
            continue
        for doc in src[coll].find():
            if coll == "users":
                for r in regions:
                    out[r][coll].add(doc["_id"])
                continue
            targets, _ = router.regions_of(coll, doc)
            if targets == UNROUTABLE:
                continue
            for r in targets:
                if router.transform(coll, doc, r) is not None:
                    out[r][coll].add(doc["_id"])
    return out


def totals(dbs: list[Database]) -> dict:
    """Business totals over one or more databases (summed)."""
    t: dict = {"arr_usd": 0.0, "accounts": set(), "health": Counter(), "executions": Counter(), "tasks": Counter(),
               "csqls": Counter(), "responses": Counter(), "nps": defaultdict(Counter), "closed_periods": {}}
    for db in dbs:
        for a in db.crm_accounts.find({"deleted": False}, {"record.arr_usd": 1}):
            if a["_id"] not in t["accounts"]:
                t["accounts"].add(a["_id"])
                t["arr_usd"] += float((a.get("record") or {}).get("arr_usd") or 0)
        t["health"].update(h.get("status") for h in db.health_current.find({}, {"status": 1}))
        t["executions"].update(e.get("status") for e in db.playbook_executions.find({}, {"status": 1}))
        t["tasks"].update(x.get("status") for x in db.tasks.find({}, {"status": 1}))
        t["csqls"].update(x.get("status") for x in db.csqls.find({}, {"status": 1}))
        for r in db.survey_responses.find({}, {"survey_id": 1, "metric": 1, "score": 1}):
            t["responses"][r.get("survey_id")] += 1
            if r.get("metric") == "nps" and r.get("score") is not None:
                band = "promoter" if r["score"] >= 9 else "detractor" if r["score"] <= 6 else "passive"
                t["nps"][r["survey_id"]][band] += 1
        for p in db.revenue_periods.find({"status": "closed"}):
            t["closed_periods"][p["_id"]] = canonical(p)
        for s in db.revenue_snapshots.find({"scope": "company"}):
            t["closed_periods"].setdefault(f"snapshot:{s['_id']}", canonical(s))
    nps = {sid: round(100 * (c["promoter"] - c["detractor"]) / max(1, sum(c.values())))
           for sid, c in t["nps"].items()}
    return {"accounts": len(t["accounts"]), "arr_usd": round(t["arr_usd"], 2), "health": dict(t["health"]),
            "executions": dict(t["executions"]), "tasks": dict(t["tasks"]), "csqls": dict(t["csqls"]),
            "responses": dict(t["responses"]), "nps": nps, "closed_periods": t["closed_periods"]}


def run(platform: Platform, src: Database, job_id: str) -> dict:
    from .. import residency
    j = job(platform, job_id)
    tenant = platform.control.tenant(j["tenant_id"])
    regions = j["regions"]
    cell = j["source"]["cell"]
    all_targets = {r: _target(platform, tenant, r) for r in regions}
    # a V1 cell is reconciled against its own region's database (the other region is another cell's migration)
    targets = {cell: all_targets[cell]} if cell else all_targets
    router = Router(src, regions, j["home_region"], cell)
    checks = []

    # 1. the source did not change, and the copy finished cleanly
    checks.append(_check("source_unchanged", fingerprint(src) == j["source"]["fingerprint"]))
    undone = [c for c in src.list_collection_names()
              if not c.startswith("system.") and not (j["collections"].get(c) or {}).get("done")]
    checks.append(_check("copy_complete", not undone and not j["unroutable"] and not j["conflicts"],
                         undone=undone, unroutable=j["unroutable"], conflicts=j["conflicts"]))

    # 2. the exact record ids per collection and region, and per account
    want = expected_ids(src, router, list(targets))
    members = {m["tenant_user_id"] for m in platform.control.members(j["tenant_id"])}
    missing, extra = {}, {}
    have_ids: dict[str, dict[str, set]] = {r: {} for r in targets}
    for r, tdb in targets.items():
        for coll in set(want[r]) | {c for c in tdb.list_collection_names() if not c.startswith("system.")}:
            if coll in V2_ONLY or coll == "residency_foreign_accounts":
                continue
            have = {d["_id"] for d in tdb[coll].find({}, {"_id": 1})} - PROVISIONED.get(coll, set())
            have_ids[r][coll] = have
            miss, more = want[r].get(coll, set()) - have, have - want[r].get(coll, set())
            if coll == "users":
                more -= members  # people another V1 cell of this tenant brought
            if miss:
                missing[f"{r}/{coll}"] = sorted(map(str, miss))[:FINDINGS_KEPT]
            if more:
                extra[f"{r}/{coll}"] = sorted(map(str, more))[:FINDINGS_KEPT]
    checks.append(_check("record_ids", not missing and not extra, missing=missing, extra=extra,
                         collections=len({c for r in want for c in want[r]})))
    per_account: dict[str, Counter] = defaultdict(Counter)
    for coll, (placement, _, _) in plan.PLAN.items():
        if placement != ACCOUNT or coll not in src.list_collection_names():
            continue
        for doc in src[coll].find():
            regs, accs = router.regions_of(coll, doc)
            if regs == UNROUTABLE or not accs:
                continue
            for a in accs:
                per_account[a]["source"] += 1
                if any(doc["_id"] in have_ids[r].get(coll, ()) for r in regs if r in have_ids):
                    per_account[a]["target"] += 1
    off = sorted(a for a, c in per_account.items() if c["source"] != c["target"])
    checks.append(_check("counts_per_account", not off, accounts=len(per_account), differing=off[:FINDINGS_KEPT]))

    # 3. content: every copied record hashes the same as its source (changed fields aside)
    differ = {}
    compared = 0
    for coll in src.list_collection_names():
        if coll.startswith("system.") or plan.PLAN[coll][1] in ("drop", "rebuild"):
            continue
        source = {d["_id"]: _comparable(coll, d) for d in src[coll].find()}
        for r, tdb in targets.items():
            for d in tdb[coll].find({"_id": {"$in": list(want[r].get(coll, ()))}}):
                compared += 1
                if _comparable(coll, d) != source.get(d["_id"]):
                    differ.setdefault(f"{r}/{coll}", []).append(str(d["_id"]))
    checks.append(_check("content_hashes", not differ, compared=compared,
                         differing={k: v[:FINDINGS_KEPT] for k, v in differ.items()}))

    # 4. references resolve inside the same tenant-region database
    broken = {}
    for r, tdb in targets.items():
        for coll, field, tcoll, tfield in REFERENCES:
            refs = {_get(d, field) for d in tdb[coll].find({}, {field.split(".")[0]: 1})} - {None, ""}
            if not refs:
                continue
            found = {d[tfield] for d in tdb[tcoll].find({tfield: {"$in": list(refs)}}, {tfield: 1})}
            if refs - found:
                broken[f"{r}/{coll}.{field}"] = sorted(map(str, refs - found))[:FINDINGS_KEPT]
    checks.append(_check("references", not broken, broken=broken))

    # 5. business totals
    before, after = totals([src]), totals(list(targets.values()))
    diff = {k: {"v1": before[k], "v2": after[k]} for k in before if before[k] != after[k] and k != "closed_periods"}
    if before["closed_periods"] != after["closed_periods"]:
        diff["closed_periods"] = {"v1": len(before["closed_periods"]), "v2": len(after["closed_periods"])}
    checks.append(_check("business_totals", not diff, differing=diff,
                         figures={k: v for k, v in before.items() if k != "closed_periods"}
                         | {"closed_periods": len(before["closed_periods"])}))

    # 6. residency: every account record is in its account's region (all collections), and V1's own check
    out_of_region = {}
    for r, tdb in targets.items():
        for coll, (placement, _, _) in plan.PLAN.items():
            if placement != ACCOUNT:
                continue
            for doc in tdb[coll].find():
                regs, _ = router.regions_of(coll, doc)
                if regs == UNROUTABLE or r not in regs:
                    out_of_region.setdefault(f"{r}/{coll}", []).append(str(doc["_id"]))
        if cell:
            want_foreign = {d["_id"]: d.get("region") for d in src.residency_foreign_accounts.find()}
        else:
            want_foreign = {a: reg for a, reg in router.account_region.items() if reg and reg != r and r != "local"}
        have_foreign = {d["_id"]: d.get("region") for d in tdb.residency_foreign_accounts.find()}
        if have_foreign != want_foreign:
            out_of_region[f"{r}/residency_foreign_accounts"] = sorted(
                str(k) for k in set(have_foreign.items()) ^ set(want_foreign.items()))
        if r in residency.REGIONS:
            v1check = residency.check(tdb, r)
            if not v1check["ok"]:
                out_of_region[f"{r}/v1_check"] = [f"{c} {n}" for c, n in v1check["counts"].items()]
    checks.append(_check("residency", not out_of_region,
                         findings={k: v[:FINDINGS_KEPT] for k, v in out_of_region.items()}))

    # 7. identity
    problems = []
    control = platform.control
    for u in src.users.find():
        person = control.platform_user_by_email(u.get("email") or "")
        m = control.membership(j["tenant_id"], person["_id"]) if person else None
        if not m or m["tenant_user_id"] != u["_id"] or m["role"] != u.get("role") \
                or bool(m.get("is_admin")) != bool(u.get("is_admin")):
            problems.append(u["_id"])
            continue
        if any(not tdb.users.find_one({"_id": u["_id"], "platform_user_id": person["_id"]})
               for tdb in all_targets.values()):
            problems.append(u["_id"])
    platform_roles = control.db.platform_users.count_documents({"$or": [{"role": {"$exists": True}},
                                                                        {"is_admin": {"$exists": True}}]})
    checks.append(_check("identity", not problems and not platform_roles, users=src.users.count_documents({}),
                         problems=problems[:FINDINGS_KEPT], platform_roles=platform_roles))

    ok = all(c["ok"] for c in checks)
    report = {"ok": ok, "at": utcnow(), "checks": checks}
    stored = {"ok": ok, "at": report["at"], "checks": [_stored(c) for c in checks]}
    if j["status"] in ("copied", "reconciled", "reconcile_failed"):
        status = "reconciled" if ok else "reconcile_failed"
    else:
        status = j["status"]
    _jobs(platform).update_one({"_id": job_id}, {"$set": {"reconciliation": stored, "status": status}})
    return report


def _stored(check: dict) -> dict:
    """What the control plane may keep of a check: no business figures."""
    if check["name"] == "business_totals":
        return {"name": check["name"], "ok": check["ok"], "differing": sorted(check.get("differing") or {})}
    return check
