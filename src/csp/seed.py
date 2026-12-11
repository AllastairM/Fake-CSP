"""Synthetic seed for the CSP's own database.

Seeds CSP users and CS teams only. Users are **not** linked to CRM users here: the link is
made at sign-in by matching the verified email against the CRM user directory
(`csp.identity`, ROLE_MAPPING section 2). Each seeded email exists in the
Fake-CRM seed, except the CSP administrator's, so the administrator stays
unlinked and sees no CRM data (CSP-D-008). CRM records themselves are never
seeded here: they come from the CRM through `csp.crm_client`.

All data is synthetic (`synthetic: true`, example.com addresses).
"""
from __future__ import annotations

from pymongo.database import Database

from .db import utcnow

SEED_VERSION = 4

# (csp id, name, email, csp role, department, is_admin)
USERS: list[tuple[str, str, str, str, str, bool]] = [
    ("csu_ceo", "Morgan Hale", "morgan.hale@example.com", "executive", "Executive", False),
    ("csu_coo", "Priya Raman", "priya.raman@example.com", "executive", "Executive", False),
    ("csu_vpcx", "Elena Petrova", "elena.petrova@example.com", "cs_leader", "Customer Experience", False),
    # Team lead promoted by an administrator (CRM role is still csm; see ROLE_MAPPING section 8, R3).
    ("csu_csm5", "Erik Lund", "erik.lund@example.com", "cs_manager", "Customer Success", False),
    ("csu_csm1", "Sam Patel", "sam.patel@example.com", "csm", "Customer Success", False),
    ("csu_csm2", "Laura Jensen", "laura.jensen@example.com", "csm", "Customer Success", False),
    ("csu_csm3", "Diego Santos", "diego.santos@example.com", "csm", "Customer Success", False),
    ("csu_csm4", "Amara Obi", "amara.obi@example.com", "csm", "Customer Success", False),
    ("csu_onb1", "Isla Murphy", "isla.murphy@example.com", "onboarding", "Onboarding", False),
    ("csu_onb2", "Kofi Asante", "kofi.asante@example.com", "onboarding", "Onboarding", False),
    ("csu_sup1", "Zoe Hart", "zoe.hart@example.com", "support", "Support", False),
    ("csu_sup2", "Ahmed Farouk", "ahmed.farouk@example.com", "support", "Support", False),
    ("csu_vps", "Rachel Kim", "rachel.kim@example.com", "sales", "Sales", False),
    ("csu_ae1", "Sofia Marquez", "sofia.marquez@example.com", "sales", "Sales", False),
    ("csu_ops1", "Tessa Wright", "tessa.wright@example.com", "cs_ops", "Operations", False),
    # CSP administrator: no CRM user has this email, so it is never linked and sees no CRM records.
    ("csu_admin", "CSP Administrator", "csp.admin@example.com", "cs_ops", "Operations", True),
]


# CS teams are CSP-owned (PRD 5.2). (id, name, manager CSP id, member CSP ids). Visibility still comes
# from the CRM: a team lead sees a member's accounts only where the CRM's access grant allows it.
TEAMS: list[tuple[str, str, str, list[str]]] = [
    ("cst_enterprise", "Enterprise", "csu_csm5", ["csu_csm5", "csu_csm3", "csu_csm4"]),
    ("cst_growth", "Growth", "csu_vpcx", ["csu_csm1", "csu_csm2"]),
]


def run(db: Database, force: bool = False) -> bool:
    """Load the seed once per SEED_VERSION. Returns True if it wrote anything."""
    meta = db.meta.find_one({"_id": "seed"})
    if meta and meta.get("version") == SEED_VERSION and not force:
        return False
    now = utcnow()
    for uid, name, email, role, dept, admin in USERS:
        db.users.update_one({"_id": uid}, {"$set": {
            "name": name, "email": email, "role": role, "department": dept,
            "is_admin": admin, "active": True, "timezone": "America/New_York", "synthetic": True,
        }, "$setOnInsert": {"_id": uid, "created_at": now}}, upsert=True)
    for tid, name, manager, members in TEAMS:
        db.cs_teams.update_one({"_id": tid}, {"$set": {
            "name": name, "manager_id": manager, "member_ids": members, "active": True, "synthetic": True,
        }, "$setOnInsert": {"_id": tid, "created_at": now}}, upsert=True)
    # guide Phase 5: the PRD's suggested health model (published as version 1) and alert rules, once
    from .services import health_alerts, health_models
    health_models.ensure_default(db)
    health_alerts.ensure_defaults(db)
    # guide Phase 8: the starter playbook library (PRD 10.1), published as version 1
    from .services import playbook_library, survey_library
    playbook_library.ensure(db)
    survey_library.ensure(db)  # guide Phase 9: starter surveys, published as version 1
    db.meta.update_one({"_id": "seed"}, {"$set": {"version": SEED_VERSION, "seeded_at": now, "synthetic": True}},
                       upsert=True)
    return True
