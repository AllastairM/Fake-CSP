"""Fake CRM client backed by a bundled synthetic fixture.

The fixture (`fixtures/crm_fixture.json`) was exported from the Fake-CRM seed
with `scripts/export_crm_fixture.py`. Record ids, user ids and emails match
the CRM seed, so the same CSP users work later against the real CRM.

The read rules below imitate Fake-CRM's `security.py` (READ_SCOPE and the
COMMERCIAL field class) closely enough for development. They are a stand-in
for the CRM, not a second copy of its policy: with `CRM_MODE=http` the CRM
itself decides.
"""
from __future__ import annotations

import copy
import json
from functools import cache
from pathlib import Path

from . import CrmForbidden, CrmNotFound, CrmNotLinked, scrub

FIXTURE = Path(__file__).parent / "fixtures" / "crm_fixture.json"

ALL, ASSIGNED = "all", "assigned"

# CRM role -> scope, per object (mirrors Fake-CRM READ_SCOPE for the objects the contract exposes)
CRM_SCOPE: dict[str, dict[str, str]] = {
    "account": {"ceo": ALL, "coo": ALL, "head_eng": ALL, "vp_sales": ALL, "vp_marketing": ALL, "vp_cx": ALL,
                "sdr": ASSIGNED, "ae": ASSIGNED, "marketing": ALL, "onboarding": ASSIGNED, "csm": ASSIGNED,
                "support": ALL, "finance": ALL, "ops": ALL},
    "contact": {"ceo": ALL, "coo": ALL, "vp_sales": ALL, "vp_marketing": ALL, "vp_cx": ALL, "sdr": ASSIGNED,
                "ae": ASSIGNED, "marketing": ALL, "onboarding": ASSIGNED, "csm": ASSIGNED, "support": ALL},
    "renewal": {"ceo": ALL, "coo": ALL, "vp_sales": ALL, "vp_cx": ALL, "ae": ASSIGNED, "csm": ASSIGNED,
                "finance": ALL},
    "subscription": {"ceo": ALL, "coo": ALL, "vp_sales": ALL, "vp_cx": ALL, "ae": ASSIGNED, "csm": ASSIGNED,
                     "onboarding": ASSIGNED, "finance": ALL},
}
COMMERCIAL_ROLES = {"ceo", "coo", "vp_sales", "vp_cx", "ae", "csm", "sdr", "onboarding", "finance", "vp_marketing"}
COMMERCIAL_ACCOUNT_FIELDS = ("arr_usd", "billing_status")
OWNER_FIELDS = ("owner_id", "sdr_id", "ae_id", "csm_id", "onboarding_owner_id")


@cache
def _load() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class FakeCrmClient:
    mode = "fake"

    def __init__(self, data: dict | None = None):
        self._data = data or _load()
        self._users = {u["id"]: u for u in self._data["users"]}
        self._accounts = {a["id"]: a for a in self._data["accounts"]}

    # ---- helpers --------------------------------------------------------------------
    def _user(self, acting: str | None) -> dict:
        if not acting:
            raise CrmNotLinked("Your CSP account is not linked to a CRM user, so CRM data cannot be shown.")
        user = self._users.get(acting)
        if not user or not user.get("active"):
            raise CrmForbidden("The CRM does not recognise this user.")
        return user

    def _assigned(self, user: dict) -> set[str]:
        mine = {a["id"] for a in self._accounts.values() if any(a.get(f) == user["id"] for f in OWNER_FIELDS)}
        children = {a["id"] for a in self._accounts.values() if a.get("parent_id") in mine}
        return mine | children

    def _visible(self, user: dict, obj: str) -> set[str] | None:
        """Account ids the user may see for `obj`; None means all; empty set means none."""
        scope = CRM_SCOPE[obj].get(user["role"])
        if scope == ALL:
            return None
        if scope == ASSIGNED:
            return self._assigned(user)
        return set()

    def _redact_account(self, user: dict, acc: dict) -> dict:
        out = scrub(copy.deepcopy(acc))
        redacted = []
        if user["role"] not in COMMERCIAL_ROLES:
            for f in COMMERCIAL_ACCOUNT_FIELDS:
                out[f] = None
                redacted.append(f)
        out["redacted_fields"] = redacted
        return out

    def _account_or_raise(self, user: dict, account_id: str, obj: str = "account") -> dict:
        acc = self._accounts.get(account_id)
        if acc is None:
            raise CrmNotFound("No such account in the CRM.")
        visible = self._visible(user, obj)
        if visible is not None and account_id not in visible:
            raise CrmForbidden("The CRM does not allow you to see this record.")
        return acc

    def _children(self, user: dict, obj: str, account_id: str, rows: list[dict]) -> list[dict]:
        self._account_or_raise(user, account_id, "account")
        visible = self._visible(user, obj)
        if visible is not None and account_id not in visible:
            return []
        return [scrub(copy.deepcopy(r)) for r in rows if r["account_id"] == account_id]

    # ---- interface --------------------------------------------------------------------
    def status(self) -> dict:
        return {"ok": True, "mode": self.mode, "detail": "Synthetic fixture (no live CRM)",
                "as_of": self._data.get("as_of"), "accounts": len(self._accounts)}

    def list_accounts(self, acting_crm_user_id, q="", cursor=None, limit=50, updated_since=None) -> dict:
        user = self._user(acting_crm_user_id)
        visible = self._visible(user, "account")
        rows = sorted(self._accounts.values(), key=lambda a: a["display_name"].lower())
        if visible is not None:
            rows = [a for a in rows if a["id"] in visible]
        if q:
            rows = [a for a in rows if q.lower() in a["display_name"].lower()]
        if updated_since:
            rows = [a for a in rows if a["updated_at"] > updated_since]
        limit = max(1, min(int(limit), 200))
        start = int(cursor or 0)
        page = rows[start:start + limit]
        nxt = str(start + limit) if start + limit < len(rows) else None
        return {"items": [self._redact_account(user, a) for a in page], "next_cursor": nxt, "total": len(rows)}

    def get_account(self, acting_crm_user_id, account_id) -> dict:
        user = self._user(acting_crm_user_id)
        return self._redact_account(user, self._account_or_raise(user, account_id))

    def list_contacts(self, acting_crm_user_id, account_id) -> list[dict]:
        return self._children(self._user(acting_crm_user_id), "contact", account_id, self._data["contacts"])

    def list_renewals(self, acting_crm_user_id, account_id) -> list[dict]:
        return self._children(self._user(acting_crm_user_id), "renewal", account_id, self._data["renewals"])

    def list_subscriptions(self, acting_crm_user_id, account_id) -> list[dict]:
        return self._children(self._user(acting_crm_user_id), "subscription", account_id,
                              self._data["subscriptions"])

    def list_users(self, acting_crm_user_id) -> list[dict]:
        self._user(acting_crm_user_id)
        return [scrub(copy.deepcopy(u)) for u in self._data["users"]]
