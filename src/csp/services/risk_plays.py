"""Importing the CRM's risk plays (OWNERSHIP_AND_MIGRATION_PLAN 4.1, guide Phase 8).

Each CRM risk play becomes an execution of the hidden "At-Risk Customer (imported)" template, version 1.
Open plays stay open: the execution waits at "Work the risk play" with a task due on the play's next review
date. Resolved plays and plays whose churn risk was accepted are completed with that outcome. Escalations
keep who they went to, and the play's updates become step-log entries (an update whose text looks like it
holds sensitive personal information is imported without its text).

Imports are idempotent on the CRM play id. Until the CRM's `risk_plays` flag says `csp`, imported plays are
read-only in the CSP; the CSP's own At-Risk playbooks run regardless, because the CSP owns playbooks.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from pymongo.database import Database

from .. import residency
from ..audit import audit
from ..crm_client import CrmClient, integration
from ..db import new_id, utcnow
from ..integration.cache import KEPT_ACCOUNT_TYPES
from ..security import CurrentUser, Forbidden, can
from . import playbook_library, playbooks, sensitive, tasks, workflow

OUTCOMES = {"Resolved": "Resolved", "Churn risk accepted": "Churn risk accepted"}


def _when(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def import_from_crm(db: Database, crm: CrmClient, user: CurrentUser | None) -> dict:
    if user is not None and not can(user, "automation", "write"):
        audit(db, user, "permission_denied", "playbook_execution", None, detail={"action": "import_risk_plays"})
        raise Forbidden("Only CS leaders, CS managers and CS Ops can import the CRM's risk plays.")
    t = playbook_library.imported_template(db)
    v = playbooks.version(db, t["_id"], 1)
    by_crm = {u["crm_user_id"]: u["_id"] for u in db.users.find({"crm_user_id": {"$ne": None}}, {"crm_user_id": 1})}
    acting, cursor = integration(getattr(user, "id", None)), None
    out = {"imported": 0, "already": 0, "open": 0}
    now = utcnow()
    while True:
        page = crm.sync_page(acting, "risk_play", cursor=cursor, limit=200, region=residency.cell(),
                             account_types=KEPT_ACCOUNT_TYPES)
        for item in page["items"]:
            rec = item.get("record")
            if item.get("deleted") or not rec:
                continue
            if db.playbook_executions.find_one({"crm_risk_play_id": rec["id"]}, {"_id": 1}):
                out["already"] += 1
                continue
            _import_one(db, v, rec, by_crm, now)
            out["imported"] += 1
            out["open"] += rec.get("status") == "Open"
        cursor = page.get("next_cursor")
        if not cursor:
            break
    db.meta.replace_one({"_id": "risk_play_import"}, {"_id": "risk_play_import", "at": now, **out,
                                                       "by": getattr(user, "id", None)}, upsert=True)
    audit(db, user, "risk_plays_imported", "playbook_execution", None, detail=out)
    return out


def _import_one(db: Database, v: dict, rec: dict, by_crm: dict, now: datetime) -> None:
    aid = rec["account_id"]
    owner = by_crm.get(rec.get("owner_id")) or workflow.resolve_person(db, "account_csm", aid)
    opened = _when(rec.get("opened_at")) or now
    log = [{"at": opened, "node_id": "start", "type": "start", "label": "Opened in the CRM", "outcome": "imported",
            "detail": f"Risk reason: {rec.get('risk_reason') or '—'}", "by": by_crm.get(rec.get("opened_by"))}]
    for u in rec.get("updates") or []:
        note = u.get("note") or ""
        text = "[text withheld: looked like sensitive personal information]" if sensitive.scan(note) else note[:300]
        log.append({"at": _when(u.get("at")) or opened, "node_id": "work", "type": "update", "label": "CRM update",
                    "outcome": (u.get("status") or "update").lower(), "detail": text, "by": by_crm.get(u.get("by"))})
    if rec.get("escalated"):
        log.append({"at": opened, "node_id": "work", "type": "escalation", "label": "Escalated in the CRM",
                    "outcome": "escalated", "detail": "", "by": None})
    status = rec.get("status") or "Open"
    done = status in OUTCOMES
    plan = sensitive.scan(rec.get("action_plan") or "")
    doc = {"_id": new_id("pbx"), "account_id": aid, "template_id": v["template_id"], "template_name": v["name"],
           "category": v["category"], "version": v["version"], "version_id": v["_id"],
           "status": "completed" if done else "running", "owner_id": owner, "started_by": None, "run_as": None,
           "trigger": {"kind": "migration", "summary": "Imported from the CRM"}, "event": {},
           "current": None if done else "work", "waiting": None, "epoch": 0, "escalated": bool(rec.get("escalated")),
           "escalated_to": by_crm.get(rec.get("escalated_to")) or rec.get("escalated_to"), "step_log": log,
           "notes": [] if plan or not rec.get("action_plan") else [
               {"at": opened, "by": owner, "text": f"Action plan (from the CRM): {rec['action_plan'][:1500]}"}],
           "started_at": opened, "updated_at": now, "completed_at": now if done else None,
           "outcome": OUTCOMES.get(status), "error": None, "source": "migration", "crm_risk_play_id": rec["id"],
           "risk_reason": rec.get("risk_reason"), "data_region": workflow.data_region(db, aid)}
    db.playbook_executions.insert_one(doc)
    if done:
        return
    try:
        due = date.fromisoformat(str(rec.get("next_review"))[:10])
    except ValueError:
        due = now.date() + timedelta(days=14)
    task = tasks.create(db, aid, f"Risk play: {rec.get('risk_reason') or 'review'}", owner, due, "high",
                        "Imported from the CRM. Complete this when the risk is resolved.", "playbook",
                        {"execution_id": doc["_id"], "node_id": "work", "template_name": v["name"]},
                        f"pbx:{doc['_id']}:work", now=now)
    db.playbook_executions.update_one({"_id": doc["_id"]}, {"$set": {
        "waiting": {"kind": "task", "node_id": "work", "task_id": task["_id"]}}})
