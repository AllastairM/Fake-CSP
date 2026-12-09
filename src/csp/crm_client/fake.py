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

from . import INTEGRATION_USER_ID, Acting, CrmForbidden, CrmNotFound, CrmNotLinked, scrub

FIXTURE = Path(__file__).parent / "fixtures" / "crm_fixture.json"
CONTRACT_VERSION = "1.0.0-draft"

ALL, ASSIGNED = "all", "assigned"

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
}
COMMERCIAL_ROLES = {"ceo", "coo", "vp_sales", "vp_cx", "ae", "csm", "sdr", "onboarding", "finance", "vp_marketing",
                    "integration_csp"}
COMMERCIAL_FIELDS = {
    "account": ("arr_usd", "billing_status"),
    "renewal": ("current_arr_usd", "expected_arr_usd", "renewal_arr_usd"),
    "subscription": ("arr_usd",),
}
OWNER_FIELDS = ("owner_id", "sdr_id", "ae_id", "csm_id", "onboarding_owner_id")
INTEGRATION_USER = {"id": INTEGRATION_USER_ID, "email": "csp-integration@example.com", "role": "integration_csp",
                    "active": True}
GRANT_MINUTES = 15


@cache
def _load() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class FakeCrmClient:
    mode = "fake"

    def __init__(self, data: dict | None = None):
        self._data = data or _load()
        self._users = {u["id"]: u for u in self._data["users"]}
        self._accounts = {a["id"]: a for a in self._data["accounts"]}
        self._usage = {u["account_id"]: u for u in self._data.get("usage", [])}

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
        mine = {a["id"] for a in self._accounts.values() if any(a.get(f) == user["id"] for f in OWNER_FIELDS)}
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

    def _children(self, user: dict, obj: str, account_id: str, rows: list[dict]) -> list[dict]:
        self._account_or_404(user, account_id)
        visible = self._visible(user, obj)
        if visible is not None and account_id not in visible:
            return []
        return [self._redact(user, obj, r) for r in rows if r["account_id"] == account_id]

    # ---- interface ------------------------------------------------------------------------
    def status(self) -> dict:
        return {"ok": True, "mode": self.mode, "detail": "Synthetic fixture (no live CRM)",
                "as_of": self._data.get("as_of"), "accounts": len(self._accounts),
                "contract_version": CONTRACT_VERSION}

    def get_meta(self) -> dict:
        return {"contract_version": CONTRACT_VERSION,
                "server_time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "ownership": {"csm_assignment": "crm", "health": "crm", "success_plans": "crm", "risk_plays": "crm"}}

    def get_access(self, acting: Acting | None) -> dict:
        user = self._user(acting)
        if acting.ctx != "user":
            raise CrmForbidden("The access grant is for signed-in users only.")
        scope = self._scope(user, "account")
        ids = sorted(self._assigned(user)) if scope == ASSIGNED else []
        expires = datetime.now(timezone.utc) + timedelta(minutes=GRANT_MINUTES)
        return {"crm_user_id": user["id"], "crm_role": user["role"], "account_scope": scope, "account_ids": ids,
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
