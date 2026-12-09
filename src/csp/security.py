"""CSP roles and object permissions.

Two layers decide what a user sees:

1. **CRM records** (accounts, contacts, renewals): the CRM decides. The CSP
   asks the CRM *as the signed-in user* (`crm_user_id`), so record scope and
   field redaction are the CRM's own rules. The CSP never widens them.
2. **CSP-owned objects** (health, success plans, playbooks, CS tasks): the
   tables below. Phase 1 defines them; the features arrive in phase 4.
"""
from __future__ import annotations

from dataclasses import dataclass

from pymongo.database import Database

ROLES = {
    "executive": "Executive",
    "cs_leader": "Customer Success Leader",
    "csm": "Customer Success Manager",
    "onboarding": "Onboarding Specialist",
    "support": "Support",
    "sales": "Sales (read-only)",
    "cs_ops": "CS Operations",
}

ALL_ROLES = frozenset(ROLES)

READ_ROLES: dict[str, frozenset[str]] = {
    "account": ALL_ROLES,  # record scope is applied by the CRM, per user
    "health": ALL_ROLES,
    "success_plan": frozenset({"executive", "cs_leader", "csm", "onboarding", "cs_ops"}),
    "playbook": frozenset({"executive", "cs_leader", "csm", "cs_ops"}),
    "cs_task": frozenset({"cs_leader", "csm", "onboarding", "cs_ops"}),
}

WRITE_ROLES: dict[str, frozenset[str]] = {
    "account": frozenset({"cs_leader", "csm", "onboarding", "cs_ops"}),  # Need to restrict what fields can be edited
    "health": frozenset({"cs_leader", "csm"}),  # manual override with reason (phase 4)
    "success_plan": frozenset({"cs_leader", "csm"}),
    "playbook": frozenset({"cs_leader", "cs_ops"}),
    "cs_task": frozenset({"cs_leader", "csm", "onboarding"}),
}

ADMIN_ONLY = frozenset({"config", "audit", "user_admin"})


class Forbidden(Exception):
    def __init__(self, message: str = "You do not have access to this."):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class CurrentUser:
    id: str
    name: str
    email: str
    role: str
    is_admin: bool = False
    timezone: str = "America/New_York"
    crm_user_id: str | None = None

    @classmethod
    def from_doc(cls, doc: dict) -> CurrentUser:
        return cls(id=doc["_id"], name=doc["name"], email=doc["email"], role=doc["role"],
                   is_admin=bool(doc.get("is_admin")), timezone=doc.get("timezone", "America/New_York"),
                   crm_user_id=doc.get("crm_user_id"))

    @property
    def role_label(self) -> str:
        return ROLES.get(self.role, self.role)


def can(user: CurrentUser | None, obj: str, action: str = "read") -> bool:
    if user is None:
        return False
    if obj in ADMIN_ONLY:
        return user.is_admin
    table = WRITE_ROLES if action == "write" else READ_ROLES
    return user.role in table.get(obj, frozenset())


def require(db: Database, user: CurrentUser, obj: str, action: str = "read", record_id: str | None = None) -> None:
    """Raise Forbidden (and audit the denial) unless `user` may perform `action` on `obj`."""
    if can(user, obj, action):
        return
    from .audit import audit
    audit(db, user, "permission_denied", obj, record_id, detail={"action": action})
    raise Forbidden()
