"""Command line for the V1-to-V2 migration (migration plan §7). Prints counts and check names only, never records.

    python -m csp.migration check   --source-uri URI --source-db NAME            # freeze and plan coverage
    python -m csp.migration copy    --source-uri URI --source-db NAME --tenant NAME --home REGION
                                    [--regions R1,R2] [--cell REGION]               # start or resume, then copy
    python -m csp.migration reconcile --source-uri URI --source-db NAME --job ID
    python -m csp.migration switch    --source-uri URI --source-db NAME --job ID
    python -m csp.migration rollback  --job ID
    python -m csp.migration status    [--job ID]

The control plane and the tenant's CRM connection come from the usual settings (CSP_CONTROL_MONGODB_URI,
CSP_CONTROL_DB, CSP_CRM_MODE and the CRM_* secret references, as for a development tenant). Nothing here writes to
the source.
"""
from __future__ import annotations

import argparse
import json
import sys

from pymongo import MongoClient

from ..config import load_settings
from ..tenancy import dev
from ..tenancy.platform import Platform
from . import reconcile, v1


def _source(args):
    if not args.source_uri or not args.source_db:
        raise SystemExit("--source-uri and --source-db are required")
    return MongoClient(args.source_uri, tz_aware=True)[args.source_db]


def _summary(job: dict) -> dict:
    return {"job": job["_id"], "tenant": job["tenant_id"], "status": job["status"], "mode": job["mode"],
            "regions": job["regions"], "unroutable": {c: f["count"] for c, f in job.get("unroutable", {}).items()},
            "conflicts": {c: f["count"] for c, f in job.get("conflicts", {}).items()},
            "collections": len(job.get("collections", {})),
            "reconciliation": None if not job.get("reconciliation") else {
                c["name"]: c["ok"] for c in job["reconciliation"]["checks"]}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m csp.migration")
    ap.add_argument("command", choices=["check", "copy", "reconcile", "switch", "rollback", "status"])
    ap.add_argument("--source-uri")
    ap.add_argument("--source-db")
    ap.add_argument("--tenant")
    ap.add_argument("--home")
    ap.add_argument("--regions", default="")
    ap.add_argument("--cell")
    ap.add_argument("--job")
    args = ap.parse_args(argv)
    settings = load_settings()
    platform = Platform.from_settings(settings)
    try:
        if args.command == "check":
            src = _source(args)
            out = {"uncovered": v1.plan.check_plan(src.list_collection_names()), "pending": v1.freeze_findings(src)}
        elif args.command == "copy":
            src = _source(args)
            job = v1.start(platform, src, tenant_name=args.tenant, home_region=args.home,
                           regions=[r for r in args.regions.split(",") if r] or None,
                           crm=dev.crm_settings(settings, "default"), cell=args.cell,
                           actor="cli")
            out = _summary(v1.copy(platform, src, job["_id"]))
        elif args.command == "reconcile":
            report = reconcile.run(platform, _source(args), args.job)
            out = {"ok": report["ok"], "checks": {c["name"]: c["ok"] for c in report["checks"]}}
        elif args.command == "switch":
            out = _summary(v1.switch(platform, _source(args), args.job, actor="cli"))
        elif args.command == "rollback":
            res = v1.rollback(platform, args.job, actor="cli")
            out = {k: v for k, v in res.items() if k != "changes"}
        else:
            jobs = [v1.job(platform, args.job)] if args.job else list(platform.control.db.migration_jobs.find())
            out = [_summary(j) for j in jobs]
    except v1.MigrationRefused as exc:
        print(json.dumps({"refused": str(exc)}))
        return 2
    print(json.dumps(out, default=str, indent=2))
    return 0 if not (isinstance(out, dict) and out.get("ok") is False) else 1


if __name__ == "__main__":
    sys.exit(main())
