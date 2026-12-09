"""Synthetic seed for the CSP's own database.

Phase 1 seeds CSP users only. Each user is linked to a Fake-CRM user by
`crm_user_id`, and uses the same email, so the CRM can apply that user's
access rules. CRM records themselves are never seeded here: they come from
the CRM through `csp.crm_client`.

All data is synthetic (`synthetic: true`, example.com addresses).
"""
from __future__ import annotations

from pymongo.database import Database

from .db import utcnow

SEED_VERSION = 1

# (csp id, crm user id, name, email, csp role, department, is_admin)
USERS: list[tuple[str, str | None, str, str, str, str, bool]] = [
    ("csu_ceo", "usr_ceo", "Morgan Hale", "morgan.hale@example.com", "executive", "Executive", False),
    ("csu_coo", "usr_coo", "Priya Raman", "priya.raman@example.com", "executive", "Executive", False),
    ("csu_vpcx", "usr_vpcx", "Elena Petrova", "elena.petrova@example.com", "cs_leader", "Customer Experience", False),
    ("csu_csm1", "usr_csm1", "Sam Patel", "sam.patel@example.com", "csm", "Customer Success", False),
    ("csu_csm2", "usr_csm2", "Laura Jensen", "laura.jensen@example.com", "csm", "Customer Success", False),
    ("csu_csm3", "usr_csm3", "Diego Santos", "diego.santos@example.com", "csm", "Customer Success", False),
    ("csu_csm4", "usr_csm4", "Amara Obi", "amara.obi@example.com", "csm", "Customer Success", False),
    ("csu_csm5", "usr_csm5", "Erik Lund", "erik.lund@example.com", "csm", "Customer Success", False),
    ("csu_onb1", "usr_onb1", "Isla Murphy", "isla.murphy@example.com", "onboarding", "Onboarding", False),
    ("csu_onb2", "usr_onb2", "Kofi Asante", "kofi.asante@example.com", "onboarding", "Onboarding", False),
    ("csu_sup1", "usr_sup1", "Zoe Hart", "zoe.hart@example.com", "support", "Support", False),
    ("csu_sup2", "usr_sup2", "Ahmed Farouk", "ahmed.farouk@example.com", "support", "Support", False),
    ("csu_vps", "usr_vps", "Rachel Kim", "rachel.kim@example.com", "sales", "Sales", False),
    ("csu_ae1", "usr_ae1", "Sofia Marquez", "sofia.marquez@example.com", "sales", "Sales", False),
    ("csu_ops1", "usr_ops1", "Tessa Wright", "tessa.wright@example.com", "cs_ops", "Operations", False),
    # CSP administrator: deliberately not linked to a CRM user, so it sees no CRM records.
    ("csu_admin", None, "CSP Administrator", "csp.admin@example.com", "cs_ops", "Operations", True),
]


def run(db: Database, force: bool = False) -> bool:
    """Load the seed once per SEED_VERSION. Returns True if it wrote anything."""
    meta = db.meta.find_one({"_id": "seed"})
    if meta and meta.get("version") == SEED_VERSION and not force:
        return False
    now = utcnow()
    for uid, crm_id, name, email, role, dept, admin in USERS:
        db.users.update_one({"_id": uid}, {"$set": {
            "crm_user_id": crm_id, "name": name, "email": email, "role": role, "department": dept,
            "is_admin": admin, "active": True, "timezone": "America/New_York", "synthetic": True,
        }, "$setOnInsert": {"_id": uid, "created_at": now}}, upsert=True)
    db.meta.update_one({"_id": "seed"}, {"$set": {"version": SEED_VERSION, "seeded_at": now, "synthetic": True}},
                       upsert=True)
    return True
