"""CSP roles and object permissions (docs/phase-1/ROLE_MAPPING.md).

Two layers decide what a user sees:

1. **CRM records** (accounts, contacts, renewals, subscriptions): the CRM decides.
   The CSP asks the CRM as the signed-in user, so record scope and field
   redaction are the CRM's own rules. The CSP never widens them. CRM-owned
   fields are read-only here for every role (PRD 5.1, 14.2; P1-AD-21).
2. **CSP objects**: the matrix below. A cell is one of
   - `R`  read,
   - `W`  read and write on every account the user can see,
   - `WT` write only on the user's team's accounts (cs_manager),
   - `WA` write only on accounts the user is assigned to (primary or backup
     CSM, or onboarding owner).
   Record-level checks (`in_scope`) apply `WT` and `WA` once CSP-owned account
   data exists (guide Phase 4 onwards).

Admin is the `is_admin` flag, not a role. Admin-only objects need it whatever the role.
"""
from __future__ import annotations

from dataclasses import dataclass

from pymongo.database import Database

ROLES = {
    "executive": "Executive",
    "cs_leader": "Customer Success Leader",
    "cs_manager": "CS Manager",
    "csm": "Customer Success Manager",
    "cs_ops": "CS Operations",
    "onboarding": "Onboarding",
    "support": "Support",
    "sales": "Sales",
}

# Column order for the matrix rows below.
_COLS = ("executive", "cs_leader", "cs_manager", "csm", "cs_ops", "onboarding", "support", "sales")
_ = None  # no access

# object: (executive, cs_leader, cs_manager, csm, cs_ops, onboarding, support, sales)
_MATRIX: dict[str, tuple] = {
    "crm_data":             ("R", "R",  "R",  "R",  "R",  "R",  "R", "R"),
    "crm_account_fields":   ("R", "R",  "R",  "R",  "R",  "R",  "R", "R"),  # never writable: CRM-owned
    "csm_assignment":       ("R", "W",  "WT", "R",  "W",  "R",  "R", "R"),
    "cs_segment":           ("R", "W",  "R",  "R",  "W",  "R",  _,   _),
    "contact_relationship": ("R", "W",  "WT", "WA", "R",  "WA", "R", "R"),
    "health":               ("R", "R",  "R",  "R",  "R",  "R",  "R", "R"),
    "health_recalculate":   (_,   "W",  "WT", "WA", "W",  _,    _,   _),
    "health_override":      (_,   "W",  "WT", _,    _,    _,    _,   _),
    "health_model":         ("R", "R",  "R",  _,    "W",  _,    _,   _),
    "health_alert":         (_,   "W",  "R",  _,    "W",  _,    _,   _),
    "cs_activity":          ("R", "W",  "WT", "WA", "R",  "WA", "R", "R"),
    "task":                 ("R", "W",  "WT", "WA", "W",  "WA", _,   _),
    "intelligence":         ("R", "R",  "R",  "R",  "R",  "R",  _,   _),
    "ai_feedback":          (_,   "W",  "WT", "WA", "W",  _,    _,   _),
    "ai_settings":          ("R", "R",  "R",  _,    "W",  _,    _,   _),
    "renewal_assessment":   ("R", "W",  "WT", "WA", "R",  _,    _,   "R"),
    "csql":                 ("R", "W",  "WT", "WA", "R",  _,    _,   "R"),
    "revenue":              ("R", "R",  "R",  "R",  "R",  _,    _,   "R"),
    "revenue_settings":     ("R", "R",  "R",  _,    "W",  _,    _,   _),
    "playbook_template":    ("R", "W",  "R",  "R",  "W",  "R",  _,   _),
    "playbook_execution":   ("R", "W",  "WT", "WA", "W",  "WA", _,   _),
    "success_plan":         ("R", "W",  "WT", "WA", "R",  "WA", _,   _),
    "automation":           (_,   "R",  "R",  _,    "W",  _,    _,   _),
    "survey_template":      ("R", "W",  "R",  "R",  "W",  _,    _,   _),
    "survey_distribution":  (_,   "W",  "WT", "WA", "W",  _,    _,   _),
    "survey_response":      ("R", "R",  "R",  "R",  "R",  "R",  "R", _),
    "saved_view":           ("W", "W",  "W",  "W",  "W",  "W",  "W", "W"),
    "dashboard":            ("W", "W",  "W",  "W",  "W",  "W",  "W", "W"),  # V2 Phase 4: own personal dashboards
    "dashboard_library":    ("R", "W",  "R",  _,    "W",  _,    _,   _),    # share dashboards, set defaults
    "integration_health":   (_,   "R",  _,    _,    "W",  _,    _,   _),
}

PERMISSIONS: dict[str, dict[str, str]] = {
    obj: {role: cell for role, cell in zip(_COLS, cells, strict=True) if cell} for obj, cells in _MATRIX.items()
}
# tenant_integrations (V2 Phase 8, CSP-D-166): connect, test, switch and disconnect the tenant's own email providers
# and AI engines, whose credentials go to the secret store.
ADMIN_ONLY = frozenset({"config", "audit", "user_admin", "tenant_integrations"})
WRITE_SCOPE = {"W": "all", "WT": "team", "WA": "assigned"}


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


def write_scope(user: CurrentUser | None, obj: str) -> str | None:
    """'all', 'team', 'assigned', or None when the user may not write `obj` at all."""
    if user is None:
        return None
    if obj in ADMIN_ONLY:
        return "all" if user.is_admin else None
    return WRITE_SCOPE.get(PERMISSIONS.get(obj, {}).get(user.role, ""))


def can(user: CurrentUser | None, obj: str, action: str = "read") -> bool:
    """Role-level check. For writes limited to team or assigned accounts, also call `in_scope`."""
    if user is None:
        return False
    if obj in ADMIN_ONLY:
        return user.is_admin
    if action == "write":
        return write_scope(user, obj) is not None
    return user.role in PERMISSIONS.get(obj, {})


def in_scope(user: CurrentUser, obj: str, assignment: dict | None, team_member_ids: frozenset[str] = frozenset(),
             onboarding_owner_id: str | None = None) -> bool:
    """Record-level write check against the account's CSP assignment (ROLE_MAPPING section 4).

    `assignment` holds CSP user ids: `primary_csm_id`, `backup_csm_id`, `cs_team_manager_id`.
    `team_member_ids` are the CSP users who report to this user. `onboarding_owner_id` is the
    CSP user matched to the CRM onboarding owner.
    """
    scope = write_scope(user, obj)
    if scope == "all":
        return True
    a = assignment or {}
    if scope == "assigned":
        return user.id in {a.get("primary_csm_id"), a.get("backup_csm_id"), onboarding_owner_id} - {None}
    if scope == "team":
        return a.get("cs_team_manager_id") == user.id or a.get("primary_csm_id") in team_member_ids
    return False


def require(db: Database, user: CurrentUser, obj: str, action: str = "read", record_id: str | None = None) -> None:
    """Raise Forbidden (and audit the denial) unless `user` may perform `action` on `obj`."""
    if can(user, obj, action):
        return
    from .audit import audit
    audit(db, user, "permission_denied", obj, record_id, detail={"action": action})
    raise Forbidden()
