"""Synthetic CS notes for development with the fake CRM (`CSP_DEMO_ACTIVITIES`, never in production).

The fixture has no CSP activities, so without these the intelligence pages would have no text to read.
Every note is invented. One deliberately contains a synthetic patient reference so the screening step that
keeps sensitive text away from AI processing can be seen working."""
from __future__ import annotations

from datetime import timedelta

from pymongo.database import Database

from ..db import new_id, utcnow

NOTES: tuple[tuple[str, int, str, str, str], ...] = (
    # account, days ago, type, subject, body
    ("acc_00001", 6, "meeting", "Quarterly review with the compliance team",
     "The team is frustrated that the evidence export still fails for large audits; the issue is unresolved "
     "after two support tickets. Their priority this quarter is to cut audit preparation time by half."),
    ("acc_00001", 20, "call", "Renewal check-in",
     "Finance raised a budget cut for next year and asked whether a cheaper tier exists. Procurement pushback "
     "is likely. They are still pleased with the horizon scanning content."),
    ("acc_00001", 34, "email", "Follow-up on export problem",
     "Sent the workaround for the export problem. Customer replied that the workaround is slow and they are "
     "concerned it will delay their audit."),
    ("acc_00004", 9, "meeting", "Executive business review",
     "Very positive review. The VP said the team loves the new dashboards and the rollout went smoothly. They "
     "want to roll out to the clinical operations team next quarter and asked about additional licenses."),
    ("acc_00004", 40, "note", "Adoption update",
     "Usage is up across both sites; the champion thanked us for the training sessions, which were well received."),
    ("acc_00117", 12, "call", "Escalation call",
     "Customer escalated the SSO login loop again. They are unhappy with the slow response from support and "
     "said the problem keeps happening. Their goal is a stable rollout before the inspection in March."),
    ("acc_00117", 25, "note", "Case notes from the site visit",
     "[Synthetic] Nurse manager mentioned patient ID SYN-48213 while describing the workflow; do not copy "
     "such details into notes."),
    ("acc_00121", 15, "meeting", "Monthly check-in",
     "Neutral meeting. Reviewed open items and the training plan. No new issues raised."),
)


def add_activities(db: Database) -> int:
    """Insert the synthetic notes once, for accounts present in the cache, as the account's primary CSM."""
    if db.activities.count_documents({"source": "demo_seed"}):
        return 0
    now = utcnow()
    n = 0
    for aid, days, kind, subject, body in NOTES:
        acc = db.crm_accounts.find_one({"_id": aid})
        if acc is None:
            continue
        a = db.csm_assignments.find_one({"_id": aid}) or {}
        db.activities.insert_one({"_id": new_id("act"), "account_id": aid, "type": kind, "subject": subject,
                                  "body": body, "occurred_at": now - timedelta(days=days),
                                  "user_id": a.get("primary_csm_id") or "csu_vpcx", "created_at": now,
                                  "data_region": acc["record"].get("data_region"), "source": "demo_seed"})
        n += 1
    return n
