"""Operator command: run the schema migrations for tenant databases (CSP-D-115). Never run by a web request.

    python -m csp.db.migrations status            # every tenant: region, database, version, latest
    python -m csp.db.migrations run <tenant id>   # one tenant, every region it has a database in
    python -m csp.db.migrations run --all         # every active or provisioning tenant
"""
from __future__ import annotations

import argparse
import sys

from . import LATEST, MigrationError, mark_home_region, migrate, version


def main(argv: list[str] | None = None) -> int:
    from ...config import load_settings
    from ...tenancy.platform import Platform
    parser = argparse.ArgumentParser(prog="python -m csp.db.migrations")
    parser.add_argument("command", choices=["status", "run"])
    parser.add_argument("tenant", nargs="?")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args(argv)
    platform = Platform.from_settings(load_settings())
    if args.command == "run" and not (args.tenant or args.all):
        parser.error("run needs a tenant id or --all")
    tenants = ([platform.control.tenant(args.tenant)] if args.tenant else
               [t for t in platform.control.tenants() if t["status"] in ("active", "provisioning")])
    if not tenants or tenants[0] is None:
        print("No such tenant")  # noqa: T201 - CLI output
        return 1
    failed = False
    for t in tenants:
        for region, route in t["regions"].items():
            db = platform.provider.client(route.get("cluster") or "default")[route["db_name"]]
            if args.command == "run":
                mark_home_region(db, t["home_region"])
                try:
                    migrate(db)
                except MigrationError as exc:
                    failed = True
                    print(t["_id"], region, "FAILED", exc)  # noqa: T201 - CLI output
                    continue
            print(t["_id"], region, route["db_name"], f"version {version(db)} of {LATEST}")  # noqa: T201
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
