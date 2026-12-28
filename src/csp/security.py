"""CSP roles and object permissions (docs/phase-1/ROLE_MAPPING.md).

Two layers decide what a user sees:

1. **CRM records** (accounts, contacts, renewals, subscriptions): the CRM decides.
   The CSP asks the CRM as the signed-in user, so record scope and field
   redaction are the CRM's own rules. The CSP never widens them. CRM-owned
   fields are read-only here for every role (PRD 5.1, 14.2; P1-AD-21).
2. **CSP objects**: the matrix below. A cell is one of
   - `R`  read,
   - `W`  read and write on every account the user can see,
   - `WT` write only on the user's team's accounts (unused since V2 Phase 9, CSP-D-170),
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
}
# Roles with full write on every CSP object, on every account (addendum §2.1, CSP-D-170). Sales has no CSP access
# (CSP-D-171): the role is gone, and migration step 10 deactivates any tenant user who still had it.
FULL_ACCESS_ROLES = frozenset({"cs_leader", "cs_manager", "cs_ops"})

# Column order for the matrix rows below.
_COLS = ("executive", "cs_leader", "cs_manager", "csm", "cs_ops", "onboarding", "support")
_ = None  # no access

# object: (executive, cs_leader, cs_manager, csm, cs_ops, onboarding, support)
# Every user has every survey action (CSP-D-172); who answered stays restricted (SURVEY_IDENTITY, CSP-D-169).
_MATRIX: dict[str, tuple] = {
    "crm_data":             ("R", "R",  "R",  "R",  "R",  "R",  "R"),
    "crm_account_fields":   ("R", "R",  "R",  "R",  "R",  "R",  "R"),  # never writable: CRM-owned
    "csm_assignment":       ("R", "W",  "W",  "R",  "W",  "R",  "R"),
    "cs_segment":           ("R", "W",  "W",  "R",  "W",  "R",  _),
    "contact_relationship": ("R", "W",  "W",  "WA", "W",  "WA", "R"),
    "health":               ("R", "R",  "R",  "R",  "R",  "R",  "R"),
    "health_recalculate":   (_,   "W",  "W",  "WA", "W",  _,    _),
    "health_override":      (_,   "W",  "W",  _,    "W",  _,    _),
    "health_model":         ("R", "W",  "W",  _,    "W",  _,    _),
    "health_alert":         (_,   "W",  "W",  _,    "W",  _,    _),
    "cs_activity":          ("R", "W",  "W",  "WA", "W",  "WA", "R"),
    "task":                 ("R", "W",  "W",  "WA", "W",  "WA", _),
    "intelligence":         ("R", "R",  "R",  "R",  "R",  "R",  _),
    "ai_feedback":          (_,   "W",  "W",  "WA", "W",  _,    _),
    "ai_settings":          ("R", "W",  "W",  _,    "W",  _,    _),
    "renewal_assessment":   ("R", "W",  "W",  "WA", "W",  _,    _),
    "csql":                 ("R", "W",  "W",  "WA", "W",  _,    _),
    "revenue":              ("R", "R",  "R",  "R",  "R",  _,    _),
    "revenue_settings":     ("R", "W",  "W",  _,    "W",  _,    _),
    "playbook_template":    ("R", "W",  "W",  "R",  "W",  "R",  _),
    "playbook_execution":   ("R", "W",  "W",  "WA", "W",  "WA", _),
    "success_plan":         ("R", "W",  "W",  "WA", "W",  "WA", _),
    "automation":           (_,   "W",  "W",  _,    "W",  _,    _),
    "survey_template":      ("W", "W",  "W",  "W",  "W",  "W",  "W"),
    "survey_distribution":  ("W", "W",  "W",  "W",  "W",  "W",  "W"),  # only to accounts the user's grant shows
    "survey_response":      ("W", "W",  "W",  "W",  "W",  "W",  "W"),
    "survey_contact":       ("W", "W",  "W",  "W",  "W",  "W",  "W"),  # V2 Phase 11: survey preferences (CSP-D-191)
    "saved_view":           ("W", "W",  "W",  "W",  "W",  "W",  "W"),
    "dashboard":            ("W", "W",  "W",  "W",  "W",  "W",  "W"),  # V2 Phase 4: own personal dashboards
    "dashboard_library":    ("R", "W",  "W",  _,    "W",  _,    _),    # share dashboards, set defaults
    "integration_health":   (_,   "W",  "W",  _,    "W",  _,    _),
}

PERMISSIONS: dict[str, dict[str, str]] = {
    obj: {role: cell for role, cell in zip(_COLS, cells, strict=True) if cell} for obj, cells in _MATRIX.items()
}
# tenant_integrations (V2 Phase 8, CSP-D-166): connect, test, switch and disconnect the tenant's own email providers
# and AI engines, whose credentials go to the secret store. api_keys (V2 Phase 11, CSP-D-178, CSP-D-192): issue and
# revoke the tenant's integration keys.
ADMIN_ONLY = frozenset({"config", "audit", "user_admin", "tenant_integrations", "api_keys"})

# V2 Phase 11 (CSP-D-178, CSP-D-192): what an API key may be given, per object. The key's integration identity has
# exactly the scopes its administrator chose (`CurrentUser.scopes`), on every account of its tenant, and nothing
# else: no page, no administrator object, no other CSP object.
API_SCOPE_OBJECTS = {"tasks": "task", "activities": "cs_activity", "success_plans": "success_plan",
                     "survey_contacts": "survey_contact"}
API_LEVELS = ("read", "write")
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
    # An API key's integration identity (V2 Phase 11): (security object, "read" | "write") pairs. None for people.
    scopes: frozenset[tuple[str, str]] | None = None

    @property
    def is_api_key(self) -> bool:
        return self.scopes is not None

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
    if user.scopes is not None:
        return "all" if (obj, "write") in user.scopes else None
    if obj in ADMIN_ONLY:
        return "all" if user.is_admin else None
    return WRITE_SCOPE.get(PERMISSIONS.get(obj, {}).get(user.role, ""))


def can(user: CurrentUser | None, obj: str, action: str = "read") -> bool:
    """Role-level check. For writes limited to team or assigned accounts, also call `in_scope`."""
    if user is None:
        return False
    if user.scopes is not None:  # an API key: its scopes only (write includes read)
        return (obj, "write") in user.scopes or (action != "write" and (obj, "read") in user.scopes)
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
