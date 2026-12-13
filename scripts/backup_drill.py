"""Backup and restore drill (guide Phase 10; PRD 15.4; docs/phase-10/BACKUP_AND_RECOVERY.md).

Runs against a real MongoDB server with the MongoDB Database Tools (mongodump, mongorestore). It:

1. builds a drill database: the synthetic seed, a sync from the fake CRM, and synthetic volume;
2. takes fingerprints: document count and a SHA-256 of every document, per collection, plus every index;
3. backs it up with mongodump (gzip archive) and times it;
4. simulates the disaster: drops the database;
5. restores with mongorestore and times it;
6. verifies: the same fingerprints and indexes, the app serves pages from the restored database, and the
   residency and readiness checks still run;
7. writes a JSON and Markdown evidence report and compares the timings with the recovery objectives
   (RTO 2 hours, RPO 1 hour).

Only synthetic data is used. The database name must contain "drill" and is dropped at the end unless --keep.

    python scripts/backup_drill.py --uri mongodb://localhost:27017 --factor 50 --out docs/phase-10/evidence
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

RTO_SECONDS = 2 * 3600  # PRD 15.4 / P1-AD-19
RPO_SECONDS = 3600
TOOL_DIRS = [Path(r"C:\Program Files\MongoDB\Tools\100\bin"), Path("/usr/bin"), Path("/usr/local/bin")]


def find_tool(name: str, tools_dir: str | None) -> str:
    candidates = [Path(tools_dir)] if tools_dir else []
    candidates += TOOL_DIRS
    found = shutil.which(name)
    if found:
        return found
    for d in candidates:
        for exe in (d / name, d / f"{name}.exe"):
            if exe.exists():
                return str(exe)
    raise SystemExit(f"{name} not found: install the MongoDB Database Tools or pass --tools-dir")


def fingerprint(db) -> dict:
    """Per collection: count, SHA-256 over documents in _id order (BSON-stable JSON), and index keys."""
    from bson import json_util
    out = {}
    for name in sorted(db.list_collection_names()):
        h = hashlib.sha256()
        n = 0
        for doc in db[name].find({}).sort("_id", 1):
            h.update(json_util.dumps(doc, sort_keys=True, json_options=json_util.CANONICAL_JSON_OPTIONS).encode())
            n += 1
        indexes = sorted(json.dumps({"key": list(ix["key"].items()), "unique": bool(ix.get("unique")),
                                     "ttl": ix.get("expireAfterSeconds")}, default=str)
                         for ix in db[name].list_indexes())
        out[name] = {"count": n, "sha256": h.hexdigest(), "indexes": indexes}
    return out


def build(db, factor: int) -> dict:
    import synthetic_volume

    import csp.db as csp_db
    from csp import seed
    from csp.crm_client import make_client
    from csp.security import CurrentUser
    from csp.services import saved_views
    from csp.web.app import bootstrap_fake_cache
    sys.path.insert(0, str(ROOT / "tests"))
    from conftest import make_settings
    csp_db.ensure_schema(db, real=True)
    seed.run(db, force=True)
    csp_db._db = db
    crm = make_client(make_settings())
    bootstrap_fake_cache(db, crm, demo_activities=True)
    added = synthetic_volume.grow(db, factor)
    user = CurrentUser.from_doc(db.users.find_one({"_id": "csu_vpcx"}))
    saved_views.save(db, user, "dashboard", "EU at risk", {"data_region": "eu-west-1", "health_status": "At Risk"},
                     shared=True, make_default=True)
    return added


def verify_app(db) -> dict:
    """Serve real pages from the restored database through the app."""
    from fastapi.testclient import TestClient

    import csp.db as csp_db
    sys.path.insert(0, str(ROOT / "tests"))
    from conftest import csrf_of, make_settings
    from csp import residency
    from csp.db import utcnow
    from csp.integration import monitoring
    from csp.web.app import create_app
    app = create_app(make_settings())
    csp_db._db = db
    c = TestClient(app)
    c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_vpcx"})
    pages = {p: c.get(p).status_code for p in ("/", "/reports/portfolio", "/accounts", "/health", "/revenue")}
    default_view_applied = 'value="eu-west-1" selected' in c.get("/").text
    return {"pages": pages, "default_view_applied": default_view_applied,
            "residency_check_runs": residency.check(db, "eu-west-1")["region"] == "eu-west-1",
            "readiness_checks": [x["name"] for x in monitoring.readiness(db, utcnow(), worker_expected=False)["checks"]]}


def run(args) -> dict:
    import pymongo
    if "drill" not in args.db:
        raise SystemExit("The drill database name must contain 'drill'")
    dump, restore = find_tool("mongodump", args.tools_dir), find_tool("mongorestore", args.tools_dir)
    client = pymongo.MongoClient(args.uri, tz_aware=True, serverSelectionTimeoutMS=5000)
    server = client.server_info()["version"]
    client.drop_database(args.db)
    db = client[args.db]
    t0 = time.perf_counter()
    added = build(db, args.factor)
    build_s = time.perf_counter() - t0
    last_write = datetime.now(timezone.utc)
    before = fingerprint(db)
    stats = db.command("dbStats")
    work = Path(tempfile.mkdtemp(prefix="csp-drill-"))
    archive = work / "csp-drill.archive.gz"
    try:
        t = time.perf_counter()
        subprocess.run([dump, f"--uri={args.uri}", f"--db={args.db}", f"--archive={archive}", "--gzip"],  # noqa: S603
                       check=True, capture_output=True)
        backup_s = time.perf_counter() - t
        backup_done = datetime.now(timezone.utc)
        client.drop_database(args.db)  # the disaster
        assert args.db not in client.list_database_names()
        t = time.perf_counter()
        subprocess.run([restore, f"--uri={args.uri}", f"--archive={archive}", "--gzip", "--drop",  # noqa: S603
                        f"--nsInclude={args.db}.*"], check=True, capture_output=True)
        restore_s = time.perf_counter() - t
        t = time.perf_counter()
        after = fingerprint(client[args.db])
        mismatched = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        app = verify_app(client[args.db])
        verify_s = time.perf_counter() - t
        archive_bytes = archive.stat().st_size
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if not args.keep:
            client.drop_database(args.db)
    recovery_s = restore_s + verify_s
    data_bytes = int(stats.get("dataSize", 0))
    throughput = data_bytes / restore_s if restore_s else 0
    projected = {gb: round(gb * 1024 ** 3 / throughput / 60, 1) if throughput else None for gb in (1, 10, 50)}
    passed = (not mismatched and all(s == 200 for s in app["pages"].values()) and app["default_view_applied"]
              and recovery_s < RTO_SECONDS)
    return {
        "drill": "backup_and_restore", "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "result": "passed" if passed else "failed",
        "environment": {"mongodb_server": server, "host_os": platform.system(), "python": platform.python_version(),
                        "mongodump": dump, "data": "synthetic only"},
        "volume": {"collections": len(before), "documents": sum(v["count"] for v in before.values()),
                   "data_bytes": data_bytes, "archive_bytes": archive_bytes, "synthetic_added": added,
                   "build_seconds": round(build_s, 1)},
        "timings_seconds": {"backup": round(backup_s, 2), "restore": round(restore_s, 2), "verify": round(verify_s, 2),
                            "recovery_total": round(recovery_s, 2)},
        "verification": {"collections_matching": len(before) - len(mismatched), "mismatched": mismatched,
                         "indexes_restored": all(before[k]["indexes"] == after.get(k, {}).get("indexes")
                                                 for k in before), **app},
        "objectives": {"rto_seconds": RTO_SECONDS, "rto_met_locally": recovery_s < RTO_SECONDS,
                       "rpo_seconds": RPO_SECONDS,
                       "rpo_in_this_drill_seconds": round((backup_done - last_write).total_seconds(), 1),
                       "restore_minutes_projected_by_data_size_gb": projected,
                       "note": ("Measured on a local single-node server with mongodump/mongorestore. Production "
                                "uses Atlas continuous backup and point-in-time restore in each region; its "
                                "restore time and RPO are not measured here and remain unverified.")},
    }


def write(report: dict, out: Path) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    stamp = report["at"][:10]
    j = out / f"backup-drill-{stamp}.json"
    j.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    t, v, o = report["timings_seconds"], report["volume"], report["objectives"]
    md = [f"# Backup and restore drill, {stamp}", "",
          f"**Result: {report['result'].upper()}** (synthetic data, local MongoDB {report['environment']['mongodb_server']})",
          "", "| Measure | Value |", "|---|---|",
          f"| Collections / documents | {v['collections']} / {v['documents']:,} |",
          f"| Data size / gzip archive | {v['data_bytes'] / 1e6:.1f} MB / {v['archive_bytes'] / 1e6:.1f} MB |",
          f"| Backup (mongodump) | {t['backup']} s |", f"| Restore (mongorestore) | {t['restore']} s |",
          f"| Verification | {t['verify']} s |", f"| Recovery total (restore + verify) | {t['recovery_total']} s |",
          f"| RTO 2 h met locally | {'yes' if o['rto_met_locally'] else 'NO'} |",
          f"| Collections matching after restore | {report['verification']['collections_matching']} of {v['collections']} |",
          f"| Indexes restored | {'yes' if report['verification']['indexes_restored'] else 'NO'} |",
          "| Pages served from the restored database | "
          + ", ".join(f"`{p}` {s}" for p, s in report["verification"]["pages"].items()) + " |",
          f"| Default saved view still applied | {'yes' if report['verification']['default_view_applied'] else 'NO'} |",
          "", f"Projected restore minutes at 1 / 10 / 50 GB at this throughput: "
          f"{' / '.join(str(x) for x in o['restore_minutes_projected_by_data_size_gb'].values())}.", "",
          o["note"], ""]
    m = out / f"backup-drill-{stamp}.md"
    m.write_text("\n".join(md), encoding="utf-8", newline="\n")
    return j, m


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Backup and restore drill on a real MongoDB server (synthetic data)")
    p.add_argument("--uri", default=os.environ.get("CSP_TEST_MONGODB_URI", "mongodb://localhost:27017"))
    p.add_argument("--db", default="csp_drill")
    p.add_argument("--factor", type=int, default=50, help="synthetic copies of each seed account")
    p.add_argument("--tools-dir", default=None)
    p.add_argument("--out", default=str(ROOT / "docs" / "phase-10" / "evidence"))
    p.add_argument("--keep", action="store_true", help="keep the restored drill database")
    args = p.parse_args(argv)
    import logging
    logging.disable(logging.INFO)
    report = run(args)
    paths = write(report, Path(args.out))
    print(json.dumps({"result": report["result"], "timings_seconds": report["timings_seconds"],
                      "evidence": [str(x) for x in paths]}, indent=2))
    return 0 if report["result"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
