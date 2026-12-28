"""Fake CRM client backed by a bundled synthetic fixture.

The fixture (`fixtures/crm_fixture.json`) was exported from the Fake-CRM seed
with `scripts/export_crm_fixture.py`. Record ids, user ids and emails match
the CRM seed, so the same CSP users work later against the real CRM.

The checks below imitate what the CRM will do behind the service API
(docs/phase-1/CRM_API_CONTRACT.md): verify the acting user (exists, active,
email matches), apply its READ_SCOPE and the COMMERCIAL field class, return
404 for records the user may not see, and allow the user directory only to
the integration context. They are a stand-in for the CRM, not a second copy
of its policy: with `CRM_MODE=http` the CRM itself decides.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from functools import cache
from pathlib import Path

from . import INTEGRATION_USER_ID, Acting, CrmConflict, CrmForbidden, CrmNotFound, CrmNotLinked, CrmRejected, scrub

FIXTURE = Path(__file__).parent / "fixtures" / "crm_fixture.json"
CONTRACT_VERSION = "1.6.0"

ALL, ASSIGNED = "all", "assigned"

# Contract 1.4.0 region filter on batch sync, imitating Fake-CRM's (its T-31)
SYNC_REGIONS = ("eu-west-1", "us-east-1")
ACCOUNT_TYPES = ("Prospect", "Customer", "Former Customer", "Partner", "Other")  # contract AccountType
UNREGIONED = ("product", "user")  # catalogue and directory: the same for every region

# CRM role -> scope, per object (mirrors Fake-CRM READ_SCOPE for the objects the contract exposes)
CRM_SCOPE: dict[str, dict[str, str]] = {
    "account": {"ceo": ALL, "coo": ALL, "head_eng": ALL, "vp_sales": ALL, "vp_marketing": ALL, "vp_cx": ALL,
                "sdr": ASSIGNED, "ae": ASSIGNED, "marketing": ALL, "onboarding": ASSIGNED, "csm": ASSIGNED,
                "support": ALL, "finance": ALL, "ops": ALL, "integration_csp": ALL},
    "contact": {"ceo": ALL, "coo": ALL, "vp_sales": ALL, "vp_marketing": ALL, "vp_cx": ALL, "sdr": ASSIGNED,
                "ae": ASSIGNED, "marketing": ALL, "onboarding": ASSIGNED, "csm": ASSIGNED, "support": ALL,
                "integration_csp": ALL},
    "renewal": {"ceo": ALL, "coo": ALL, "vp_sales": ALL, "vp_cx": ALL, "ae": ASSIGNED, "csm": ASSIGNED,
                "finance": ALL, "integration_csp": ALL},
    "subscription": {"ceo": ALL, "coo": ALL, "vp_sales": ALL, "vp_cx": ALL, "ae": ASSIGNED, "csm": ASSIGNED,
                     "onboarding": ASSIGNED, "finance": ALL, "integration_csp": ALL},
    "onboarding": {"ceo": ALL, "coo": ALL, "vp_sales": ALL, "vp_cx": ALL, "ae": ASSIGNED, "csm": ASSIGNED,
                   "onboarding": ASSIGNED, "integration_csp": ALL},
    "support": {"ceo": ALL, "coo": ALL, "head_eng": ALL, "vp_cx": ALL, "vp_sales": ALL, "ae": ASSIGNED,
                "csm": ASSIGNED, "onboarding": ASSIGNED, "support": ALL, "integration_csp": ALL},
    "opportunity": {"ceo": ALL, "coo": ALL, "vp_sales": ALL, "vp_marketing": ALL, "vp_cx": ALL, "sdr": ASSIGNED,
                    "ae": ASSIGNED, "csm": ASSIGNED, "finance": ALL, "integration_csp": ALL},
}
# Contract 1.1.0 object_scopes: contract object -> the scope rule above that governs it (as in Fake-CRM)
GRANT_OBJECTS = {"account": "account", "hierarchy_edge": "account", "usage_summary": "account", "contact": "contact",
                 "contract": "subscription", "subscription": "subscription", "arr_movement": "subscription",
                 "renewal": "renewal", "opportunity": "opportunity", "support_summary": "support",
                 "onboarding_project": "onboarding"}
COMMERCIAL_ROLES = {"ceo", "coo", "vp_sales", "vp_cx", "ae", "csm", "sdr", "onboarding", "finance", "vp_marketing",
                    "integration_csp"}
COMMERCIAL_FIELDS = {
    "account": ("arr_usd", "billing_status"),
    "renewal": ("current_arr_usd", "expected_arr_usd", "renewal_arr_usd"),
    "subscription": ("arr_usd",),
    "contract": ("arr_usd", "total_value_usd"),
    "arr_movement": ("arr_usd", "amount", "fx_rate", "products"),
    "opportunity": ("amount_usd",),
}
OWNER_FIELDS = ("owner_id", "sdr_id", "ae_id", "csm_id", "onboarding_owner_id")
INTEGRATION_USER = {"id": INTEGRATION_USER_ID, "email": "csp-integration@example.com", "role": "integration_csp",
                    "active": True}
GRANT_MINUTES = 15


@cache
def _load() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


FIXTURES = ("default", "labs")


def fixture(name: str = "default") -> dict:
    """A synthetic CRM dataset. `labs` is a second company for V2 tenant-isolation work (guide V2 Phase 1): the same
    record ids, users and emails as `default` (so ids overlap across tenants, as they do between two real CRM
    deployments) but different account names, so a leak between tenants shows on every page. Commercial figures are
    left as they are, so the revenue ledger stays consistent."""
    if name == "default":
        return _load()  # cached and shared: callers copy before changing it (FakeCrmClient does)
    if name != "labs":
        raise ValueError(f"unknown fake CRM fixture {name}")
    data = copy.deepcopy(_load())  # never change the cached default fixture
    for acc in data["accounts"]:
        acc["display_name"] = f"Labs {acc['display_name']}"
        acc["legal_name"] = f"Labs {acc['legal_name']}"
    data["_comment"] = "Synthetic 'labs' variant of the fixture, derived in code. Contains no real data."
    return data


class FakeCrmClient:
    mode = "fake"

    def __init__(self, data: dict | None = None, variant: str = "default"):
        self.variant = variant
        self._data = copy.deepcopy(data or fixture(variant))  # writes below change it; never share the fixture
        self._users = {u["id"]: u for u in self._data["users"]}
        self._accounts = {a["id"]: a for a in self._data["accounts"]}
        self._usage = {u["account_id"]: u for u in self._data.get("usage", [])}
        self._former_regions: dict[str, set[str]] = {}  # account id -> regions it has left (CRM-internal)
        if data is None:  # the product analytics connector refreshes daily: keep the demo's usage current
            today = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
            for u in self._usage.values():
                u["as_of"] = max(u.get("as_of") or "", today)

    # ---- the CRM's checks on the acting identity -----------------------------------------
    def _user(self, acting: Acting | None) -> dict:
        if acting is None:
            raise CrmNotLinked("Your CSP account is not linked to a CRM user, so CRM data cannot be shown.")
        if acting.ctx == "integration":
            if acting.crm_user_id != INTEGRATION_USER_ID:
                raise CrmForbidden("Integration calls must run as the CSP integration user.")
            return INTEGRATION_USER
        user = self._users.get(acting.crm_user_id)
        if not user or not user.get("active") or user["email"].lower() != acting.email.lower():
            raise CrmForbidden("The CRM does not recognise this user.")
        return user

    def _assigned(self, user: dict) -> set[str]:
        mine = {a["id"] for a in self._accounts.values()
                if any(a.get(f) == user["id"] for f in OWNER_FIELDS)
                or (a.get("cs_assignment") or {}).get("backup_csm_id") == user["id"]}  # C13
        children = {a["id"] for a in self._accounts.values() if a.get("parent_id") in mine}
        return mine | children

    def _scope(self, user: dict, obj: str) -> str:
        return CRM_SCOPE[obj].get(user["role"], "none")

    def _visible(self, user: dict, obj: str) -> set[str] | None:
        """Account ids the user may see for `obj`; None means all; empty set means none."""
        scope = self._scope(user, obj)
        if scope == ALL:
            return None
        if scope == ASSIGNED:
            return self._assigned(user)
        return set()

    def _redact(self, user: dict, obj: str, row: dict) -> dict:
        out = scrub(copy.deepcopy(row))
        redacted = []
        if user["role"] not in COMMERCIAL_ROLES:
            for f in COMMERCIAL_FIELDS.get(obj, ()):
                out[f] = None
                redacted.append(f)
        if "redacted_fields" in row or redacted:
            out["redacted_fields"] = redacted
        return out

    def _account_or_404(self, user: dict, account_id: str) -> dict:
        acc = self._accounts.get(account_id)
        visible = self._visible(user, "account")
        if acc is None or (visible is not None and account_id not in visible):
            # Contract: a record the acting user may not see is indistinguishable from a missing one.
            raise CrmNotFound("No such account, or the CRM does not let you see it.")
        return acc

    def _children(self, user: dict, obj: str, account_id: str, rows: list[dict], kind: str | None = None) -> list[dict]:
        """`obj` is the scope rule that governs the rows; `kind` the contract object, for redaction."""
        self._account_or_404(user, account_id)
        visible = self._visible(user, obj)
        if visible is not None and account_id not in visible:
            return []
        return [self._redact(user, kind or obj, r) for r in rows if r["account_id"] == account_id]

    # ---- interface ------------------------------------------------------------------------
    def status(self) -> dict:
        return {"ok": True, "mode": self.mode, "detail": "Synthetic fixture (no live CRM)",
                "as_of": self._data.get("as_of"), "accounts": len(self._accounts),
                "contract_version": CONTRACT_VERSION}

    def get_meta(self) -> dict:
        return {"contract_version": CONTRACT_VERSION,
                "server_time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "ownership": dict(self.ownership)}

    def get_access(self, acting: Acting | None) -> dict:
        user = self._user(acting)
        if acting.ctx != "user":
            raise CrmForbidden("The access grant is for signed-in users only.")
        scope = self._scope(user, "account")
        ids = sorted(self._assigned(user)) if scope == ASSIGNED else []
        expires = datetime.now(timezone.utc) + timedelta(minutes=GRANT_MINUTES)
        objects = {"product": "all"}
        for obj, rule in GRANT_OBJECTS.items():
            s = CRM_SCOPE[rule].get(user["role"], "none")
            objects[obj] = "none" if "none" in (s, scope) else ("all" if s == scope == ALL else ASSIGNED)
        return {"crm_user_id": user["id"], "crm_role": user["role"], "account_scope": scope, "account_ids": ids,
                "object_scopes": objects,
                "field_classes": ["COMMERCIAL"] if user["role"] in COMMERCIAL_ROLES else [],
                "etag": hashlib.sha256(f"{user['id']}|{scope}|{ids}".encode()).hexdigest()[:16],
                "expires_at": expires.isoformat().replace("+00:00", "Z")}

    def list_accounts(self, acting, q="", cursor=None, limit=50, updated_since=None) -> dict:
        user = self._user(acting)
        visible = self._visible(user, "account")
        rows = sorted(self._accounts.values(), key=lambda a: a["display_name"].lower())
        if visible is not None:
            rows = [a for a in rows if a["id"] in visible]
        if q:
            rows = [a for a in rows if q.lower() in a["display_name"].lower()]
        if updated_since:
            rows = [a for a in rows if a["updated_at"] >= updated_since]
        limit = max(1, min(int(limit), 200))
        start = int(cursor) if cursor and str(cursor).isdigit() else 0
        page = rows[start:start + limit]
        nxt = str(start + limit) if start + limit < len(rows) else None
        return {"items": [self._redact(user, "account", a) for a in page], "next_cursor": nxt, "total": len(rows)}

    def get_account(self, acting, account_id) -> dict:
        user = self._user(acting)
        return self._redact(user, "account", self._account_or_404(user, account_id))

    def list_contacts(self, acting, account_id) -> list[dict]:
        user = self._user(acting)
        self._account_or_404(user, account_id)
        visible = self._visible(user, "contact")
        if visible is not None and account_id not in visible:
            return []
        return [scrub(copy.deepcopy(c)) for c in self._data["contacts"]
                if any(link["account_id"] == account_id for link in c["accounts"])]

    def list_renewals(self, acting, account_id) -> list[dict]:
        return self._children(self._user(acting), "renewal", account_id, self._data["renewals"])

    def list_subscriptions(self, acting, account_id) -> list[dict]:
        return self._children(self._user(acting), "subscription", account_id, self._data["subscriptions"])

    def get_usage(self, acting, account_id) -> dict | None:
        user = self._user(acting)
        self._account_or_404(user, account_id)
        row = self._usage.get(account_id)
        return copy.deepcopy(row) if row else None

    def list_users(self, acting) -> list[dict]:
        user = self._user(acting)
        if user is not INTEGRATION_USER:
            raise CrmForbidden("The CRM user directory is available to the integration context only.")
        return [scrub(copy.deepcopy(u)) for u in self._data["users"]]

    # ---- guide Phase 3: sync, more reads and the three writes ------------------------------
    # The fixture has no onboarding projects or product catalog; those reads return empty or derived
    # results after the same visibility checks. Contracts and ARR movements came with guide Phase 7. Writes are kept in memory and follow the
    # CRM's rules: integration context only, ownership flags, versions and idempotency.

    def _integration_only(self, acting) -> None:
        if self._user(acting) is not INTEGRATION_USER:
            raise CrmForbidden("This CRM endpoint is for the integration context only.")

    def list_hierarchy(self, acting, account_id) -> list[dict]:
        user = self._user(acting)
        acc = self._account_or_404(user, account_id)
        visible = self._visible(user, "account")
        edges = []
        for child in self._accounts.values():
            if child.get("parent_id") and account_id in (child["id"], child["parent_id"]):
                if visible is None or (child["id"] in visible and child["parent_id"] in visible):
                    edges.append({"id": f"hie_{child['id']}", "parent_id": child["parent_id"], "child_id": child["id"],
                                  "type": "Site", "effective_from": None, "effective_to": None, "version": 1,
                                  "updated_at": child.get("updated_at") or acc["updated_at"]})
        return edges

    def list_contracts(self, acting, account_id) -> list[dict]:
        return self._children(self._user(acting), "subscription", account_id, self._data.get("contracts", []),
                              "contract")

    def list_arr_movements(self, acting, account_id, start=None, end=None) -> list[dict]:
        rows = [m for m in self._data.get("arr_movements", [])
                if (not start or m["date"] >= start) and (not end or m["date"] <= end)]
        return self._children(self._user(acting), "subscription", account_id, rows, "arr_movement")

    def get_support_summary(self, acting, account_id) -> dict:
        self._account_or_404(self._user(acting), account_id)
        return {"account_id": account_id, "open_by_severity": {"Critical": 0, "High": 0, "Medium": 0, "Low": 0},
                "escalations_open": 0, "sla_breaches_90d": 0, "median_resolution_hours_90d": None, "csat_90d": None,
                "as_of": self._data.get("as_of") or "2026-12-08T00:00:00Z"}

    def list_onboarding(self, acting, account_id) -> list[dict]:
        self._account_or_404(self._user(acting), account_id)
        return []

    def _products(self) -> list[dict]:
        """The fixture has no catalog: derive one product per product id on its subscriptions."""
        seen: dict[str, dict] = {}
        for sub in self._data["subscriptions"]:
            seen.setdefault(sub["product_id"], {
                "id": sub["product_id"], "name": sub.get("product_name") or sub["product_id"], "category": None,
                "description": None, "status": "Active", "owner_id": None, "version": 1,
                "updated_at": self._data.get("as_of") or "2026-12-08T00:00:00Z"})
        return sorted(seen.values(), key=lambda r: r["id"])

    def _edges(self) -> list[dict]:
        return [{"id": f"hie_{a['id']}", "parent_id": a["parent_id"], "child_id": a["id"], "type": "Site",
                 "effective_from": None, "effective_to": None, "version": 1, "updated_at": a["updated_at"]}
                for a in self._accounts.values() if a.get("parent_id")]

    def list_products(self, acting) -> list[dict]:
        self._user(acting)
        return copy.deepcopy(self._products())

    def _sync_rows(self, obj: str) -> list[dict]:
        source = {"account": "accounts", "contact": "contacts", "renewal": "renewals", "subscription": "subscriptions",
                  "user": "users", "contract": "contracts", "arr_movement": "arr_movements",
                  "opportunity": "opportunities"}.get(obj)
        if obj == "usage_summary":
            acc = self._accounts
            return [{"id": u["account_id"], "version": acc[u["account_id"]]["version"],
                     "updated_at": acc[u["account_id"]]["updated_at"], "record": u}
                    for u in self._data.get("usage", []) if u["account_id"] in acc]
        if obj == "health_history":  # migration-only object: the CRM's own score history
            return [{"id": f"hh_{a['id']}", "version": 1, "updated_at": a["health"].get("computed_at"),
                     "record": {"id": f"hh_{a['id']}", "account_id": a["id"], "at": a["health"].get("computed_at"),
                                "score": a["health"].get("score"), "status": a["health"].get("crm_status")}}
                    for a in self._accounts.values() if (a.get("health") or {}).get("source", "crm") == "crm"
                    and (a.get("health") or {}).get("score") is not None]
        if obj in ("success_plan", "risk_play"):  # migration-only (contract 1.3.0 shapes)
            acc = self._accounts
            return [{"id": r["id"], "version": r.get("version", 1), "updated_at": r.get("updated_at"),
                     "record": {k: v for k, v in r.items() if k not in ("version", "updated_at", "synthetic")}}
                    for r in self._data.get(obj + "s", []) if r["account_id"] in acc]
        if obj == "product":
            rows = self._products()
        elif obj == "hierarchy_edge":
            rows = self._edges()
        else:
            rows = self._data.get(source, []) if source else []
        return [{"id": r["id"], "version": r.get("version", 1), "updated_at": r.get("updated_at"), "record": r}
                for r in rows]

    # ---- contract 1.4.0: the region filter ------------------------------------------------
    def move_account(self, account_id: str, region: str) -> dict:
        """Tests: the CRM moves an account to another data region (a new version). Like Fake-CRM, it remembers the
        region the account left, so that region's filtered sync pages still send it once, with its new region."""
        acc = self._accounts[account_id]
        if acc.get("data_region") and acc["data_region"] != region:
            self._former_regions.setdefault(account_id, set()).add(acc["data_region"])
        acc["data_region"] = region
        acc["version"] = int(acc.get("version") or 1) + 1
        acc["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return acc

    @staticmethod
    def _sync_region(region: str | None) -> str | None:
        if not region:
            return None
        if region not in SYNC_REGIONS:
            raise CrmRejected(f"region must be one of {', '.join(SYNC_REGIONS)}", code="invalid_parameter")
        return region

    @staticmethod
    def _sync_types(types) -> tuple[str, ...] | None:
        if not types:
            return None
        bad = [t for t in types if t not in ACCOUNT_TYPES]
        if bad:
            raise CrmRejected(f"account_types must list values of {', '.join(ACCOUNT_TYPES)}", code="invalid_parameter")
        return tuple(sorted(set(types)))

    def _typed(self, types: tuple[str, ...]) -> set[str]:
        """Accounts of these types with their sites (contract 1.6.0): a Site whose parent is kept goes with it."""
        kept = {a["id"] for a in self._accounts.values() if a.get("account_type") in types}
        return kept | {a["id"] for a in self._accounts.values()
                       if a.get("org_role") == "Site" and a.get("parent_id") in kept}

    @staticmethod
    def _cursor_start(cursor: str | None, region: str | None) -> int:
        """A cursor is bound to its region (`{region}:{n}`; plain `{n}` without one), as the CRM binds its kind."""
        if not cursor:
            return 0
        prefix, _, n = str(cursor).rpartition(":")
        if (prefix or None) != region:
            raise CrmRejected("The cursor belongs to a different query", code="cursor_invalid")
        return int(n) if n.isdigit() else 0

    @staticmethod
    def _cursor(n: int, region: str | None) -> str:
        return f"{region}:{n}" if region else str(n)

    def _in_region(self, obj: str, rows: list[dict], region: str | None, moved: bool,
                   types: tuple[str, ...] | None = None) -> list[dict]:
        """The rows that belong to `region` and the account types (all rows without either), contacts' account links
        trimmed to them. With `moved` (sync pages, not the id list), accounts that have left the region are included
        too."""
        if (region is None and types is None) or obj in UNREGIONED:
            return rows
        here = {a["id"] for a in self._accounts.values() if region is None or a.get("data_region") == region}
        typed = self._typed(types) if types else None
        if typed is not None:
            here &= typed
        if obj == "account":
            return [r for r in rows if r["id"] in here or (moved and region in self._former_regions.get(r["id"], ())
                                                            and (typed is None or r["id"] in typed))]
        if obj == "hierarchy_edge":
            return [r for r in rows if r["record"]["parent_id"] in here or r["record"]["child_id"] in here]
        if obj == "contact":
            out = []
            for r in rows:
                links = [link for link in r["record"].get("accounts") or [] if link.get("account_id") in here]
                if links:
                    out.append({**r, "record": {**r["record"], "accounts": links}})
            return out
        return [r for r in rows if r["record"].get("account_id") in here]

    def sync_page(self, acting, obj, updated_since=None, cursor=None, ids=None, limit=200, region=None,
                  account_types=None) -> dict:
        self._integration_only(acting)
        region, types = self._sync_region(region), self._sync_types(account_types)
        rows = self._in_region(obj, sorted(self._sync_rows(obj), key=lambda r: (r["updated_at"] or "", r["id"])),
                               region, moved=True, types=types)
        bound = self._bound(region, types)
        snapshot = datetime.now(timezone.utc)
        if ids:
            rows = [r for r in rows if r["id"] in set(ids)]
            start, limit = 0, len(rows) or 1
        else:
            if updated_since:
                rows = [r for r in rows if (r["updated_at"] or "") >= updated_since]
            start = self._cursor_start(cursor, bound)
        page = rows[start:start + limit]
        more = not ids and start + limit < len(rows)
        return {"object": obj, "next_cursor": self._cursor(start + limit, bound) if more else None,
                "high_watermark": None if more else (snapshot - timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
                "snapshot_at": snapshot.isoformat().replace("+00:00", "Z"),
                "items": [{"id": r["id"], "version": r["version"], "updated_at": r["updated_at"], "deleted": False,
                           "record": scrub(copy.deepcopy(r["record"]))} for r in page]}

    def sync_ids(self, acting, obj, cursor=None, limit=1000, region=None, account_types=None) -> dict:
        """With a region or account types: the records that belong in it now (accounts that left it are not
        listed)."""
        self._integration_only(acting)
        region, types = self._sync_region(region), self._sync_types(account_types)
        rows = self._in_region(obj, sorted(self._sync_rows(obj), key=lambda r: r["id"]), region, moved=False,
                               types=types)
        bound = self._bound(region, types)
        start = self._cursor_start(cursor, bound)
        page = rows[start:start + limit]
        return {"object": obj, "items": [{"id": r["id"], "version": r["version"]} for r in page],
                "next_cursor": self._cursor(start + limit, bound) if start + limit < len(rows) else None}

    @staticmethod
    def _bound(region: str | None, types: tuple[str, ...] | None) -> str | None:
        """What a cursor is bound to: the region and the account types (as the CRM binds its kind)."""
        return "|".join(x for x in (region, ",".join(types) if types else None) if x) or None

    # writes ------------------------------------------------------------------------------
    @property
    def ownership(self) -> dict:
        if not hasattr(self, "_ownership"):
            self._ownership = {"csm_assignment": "crm", "health": "crm", "success_plans": "crm", "risk_plays": "crm"}
        return self._ownership

    def _store(self) -> dict:
        if not hasattr(self, "_writes"):
            self._writes = {"idem": {}, "csm": {}, "health": {}, "csql": {}, "survey": {}, "survey_result": {},
                            "resend": set()}
        return self._writes

    def _projection(self, kind: str, flag: str, version_field: str, acting, account_id, body, key) -> dict:
        self._integration_only(acting)
        if account_id not in self._accounts:
            raise CrmNotFound("No such account.")
        store = self._store()
        digest = json.dumps(body, sort_keys=True)
        prior = store["idem"].get((kind, account_id, key))
        if prior:
            if prior[0] != digest:
                raise CrmConflict("This Idempotency-Key was used with a different body", "idempotency_mismatch")
            return {**prior[1], "replayed": True}
        if self.ownership[flag] != "csp":
            raise CrmConflict(f"The CRM still owns {flag}", "not_owner")
        stored = store[kind].get(account_id, {}).get(version_field, 0)
        if body[version_field] <= stored:
            raise CrmConflict("A newer version is already stored", "version_conflict", stored)
        store[kind][account_id] = body
        result = {"account_id": account_id, "stored_version": body[version_field],
                  "stored_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "replayed": False}
        store["idem"][(kind, account_id, key)] = (digest, result)
        return result

    def put_csm_assignment(self, acting, account_id, body, idempotency_key) -> dict:
        result = self._projection("csm", "csm_assignment", "assignment_version", acting, account_id, body,
                                  idempotency_key)
        if not result.get("replayed"):  # as the CRM does: the projection drives csm_id and therefore access
            acc = self._accounts[account_id]
            acc["csm_id"] = body["primary_csm_id"]
            acc["cs_assignment"] = {k: body.get(k) for k in ("primary_csm_id", "backup_csm_id", "cs_team",
                                                             "effective_at", "assignment_version")}
            acc["version"] = int(acc.get("version") or 1) + 1
            acc["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return result

    def put_health_summary(self, acting, account_id, body, idempotency_key) -> dict:
        result = self._projection("health", "health", "summary_version", acting, account_id, body, idempotency_key)
        if not result.get("replayed"):  # as the CRM does: the account shows the CSP's read-only summary
            acc = self._accounts[account_id]
            acc["health"] = {**{k: body.get(k) for k in ("score", "status", "crm_status", "trend", "computed_at",
                                                         "model_id", "model_version", "csp_url")}, "source": "csp"}
            acc["version"] = int(acc.get("version") or 1) + 1
            acc["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return result

    def create_expansion(self, acting, body) -> dict:
        self._integration_only(acting)
        store = self._store()
        digest = json.dumps(body, sort_keys=True)
        if body["csql_id"] in store["csql"]:
            prior_digest, result = store["csql"][body["csql_id"]]
            if prior_digest != digest:
                raise CrmConflict("This csql_id was used with a different body", "idempotency_mismatch")
            return {**result, "replayed": True}
        acc = self._accounts.get(body["account_id"])
        if not acc or acc["account_type"] != "Customer":
            raise CrmRejected("A CSQL must be linked to an existing customer account")
        n = len(store["csql"]) + 1
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        result = {"opportunity_id": f"opp_fake{n:05d}", "lead_id": f"led_fake{n:05d}", "csql_id": body["csql_id"],
                  "owner_id": acc.get("ae_id"), "stage": "Qualification", "created_at": now, "replayed": False}
        store["csql"][body["csql_id"]] = (digest, result)
        # as the CRM does: a standard Expansion opportunity, which sync and events then return
        self._data.setdefault("opportunities", []).append({
            "id": result["opportunity_id"], "account_id": body["account_id"], "csql_id": body["csql_id"],
            "name": body["name"], "stage": "Qualification", "amount_usd": body["estimated_arr_usd"],
            "close_date": body["expected_close_date"], "owner_id": acc.get("ae_id"), "loss_reason": None,
            "version": 1, "updated_at": now, "redacted_fields": []})
        return result

    # survey result projection (contract 1.5.0), as Fake-CRM T-32 does it -------------------------------
    def _survey_write(self, kind: str, version_field: str, acting, record_id, body, key) -> dict:
        self._integration_only(acting)
        store = self._store()
        digest = json.dumps(body, sort_keys=True)
        prior = store["idem"].get((kind, record_id, key))
        if prior:
            if prior[0] != digest:
                raise CrmConflict("This Idempotency-Key was used with a different body", "idempotency_mismatch")
            return {**prior[1], "replayed": True}
        if kind == "survey_result":
            if body["account_id"] not in self._accounts:
                raise CrmRejected("Unknown account")
            if body["anonymity"] == "hide_person" and (body.get("contact_id") or body.get("invitation")
                                                       or (body.get("response") or {}).get("completed_at")):
                raise CrmRejected("A result of a survey that hides the person never carries a contact, an "
                                  "invitation or a time of day")
        stored = store[kind].get(record_id, {}).get(version_field, 0)
        if body[version_field] <= stored:
            raise CrmConflict("A newer version is already stored", "version_conflict", stored)
        store[kind][record_id] = copy.deepcopy(body)
        store["resend"].discard((kind, record_id))
        result = {"id": record_id, "stored_version": body[version_field],
                  "stored_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "replayed": False}
        store["idem"][(kind, record_id, key)] = (digest, result)
        return result

    def put_survey(self, acting, survey_id, body, idempotency_key) -> dict:
        return self._survey_write("survey", "survey_version", acting, survey_id, body, idempotency_key)

    def put_survey_result(self, acting, result_id, body, idempotency_key) -> dict:
        return self._survey_write("survey_result", "result_version", acting, result_id, body, idempotency_key)

    def survey_versions(self, acting, obj, after=None, limit=500) -> dict:
        self._integration_only(acting)
        field = "survey_version" if obj == "survey" else "result_version"
        ids = sorted(i for i in self._store()[obj] if after is None or i > after)
        page = ids[:limit]
        resend = [] if after else sorted(r for k, r in self._store()["resend"] if k == obj)
        return {"object": obj, "items": [{"id": i, "version": self._store()[obj][i][field]} for i in page],
                "next_after": page[-1] if len(ids) > limit else None, "resend": resend}

    def request_survey_resend(self, obj: str, record_id: str) -> None:
        """Stand-in for a CRM administrator's Retry on a refused survey sync (tests only)."""
        self._store()["resend"].add((obj, record_id))

    def set_opportunity_stage(self, opportunity_id: str, stage: str, loss_reason: str | None = None) -> dict:
        """Stand-in for a seller moving the opportunity on in the CRM (tests and the fake demo only)."""
        opp = next(o for o in self._data.get("opportunities", []) if o["id"] == opportunity_id)
        opp.update(stage=stage, loss_reason=loss_reason, version=opp["version"] + 1,
                   updated_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))
        return copy.deepcopy(opp)
