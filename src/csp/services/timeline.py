"""Customer timeline (PRD 5.6): one chronological, filterable feed per account.

Built on read from the CSP's own records and the synced CRM cache, so it is always
consistent with what each person may see: every CRM entry is taken from an object the
person's access grant allows on the account, and amounts appear only with the
COMMERCIAL class. Entries carry summaries, never restricted text (no support ticket
content, call content or PHI ever reaches the CSP). CRM activities (emails, calls,
meetings logged in the CRM) are not synced in the MVP (open item OM-04).

Health score changes, survey activity, renewal assessments, CSQLs and playbook runs
join the feed in the phases that build them (5, 9, 7, 7 and 8).
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from pymongo.database import Database

from ..access import Grant
from ..db import as_utc, utcnow
from . import customers
from .assignments import names
from .engagement import ACTIVITY_TYPES

KINDS = {"activity": "CS activities", "assignment": "CSM assignment", "lifecycle": "Lifecycle",
         "health": "Health", "renewal": "Renewals", "subscription": "Subscriptions", "contract": "Contracts",
         "arr": "ARR movements", "onboarding": "Onboarding", "usage": "Usage", "support": "Support",
         "survey": "Surveys"}
MAX_ENTRIES = 300


def _when(value) -> tuple[datetime | None, bool]:
    """(UTC datetime, all_day) from a datetime or an ISO date / date-time string."""
    if value is None or value == "":
        return None, False
    if isinstance(value, datetime):
        return as_utc(value), False
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc), True
    text = str(value)
    try:
        if len(text) == 10:
            d = date.fromisoformat(text)
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc), True
        return as_utc(datetime.fromisoformat(text.replace("Z", "+00:00"))), False
    except ValueError:
        return None, False


def _money(value) -> str:
    return f"${value:,.0f}" if isinstance(value, (int, float)) else ""


def build(db: Database, grant: Grant, account: dict, kinds: set[str] | None = None, source: str | None = None,
          start: date | None = None, end: date | None = None) -> dict:
    """{entries, hidden}: entries newest first; `hidden` lists kinds the CRM does not let the person see."""
    aid = account["id"]
    now = utcnow()
    who = names(db)
    entries: list[dict] = []
    hidden: list[str] = []

    def add(kind: str, src: str, when, title: str, detail: str = "", link: str | None = None) -> None:
        at, all_day = _when(when)
        if at is not None:
            # An all-day CRM date is a calendar day, shown as-is (never shifted into the viewer's time zone).
            entries.append({"at": at, "all_day": all_day, "day": at.date().isoformat() if all_day else None, "kind": kind, "kind_label": KINDS[kind], "source": src,
                            "title": title, "detail": detail, "link": link, "upcoming": at > now})

    for a in db.activities.find({"account_id": aid, "archived_at": None}):
        add("activity", "CSP", a["occurred_at"], f"{ACTIVITY_TYPES.get(a['type'], a['type'])}: {a['subject']}",
            (a.get("body") or "")[:500] + (f" — {who.get(a['user_id'], a['user_id'])}" if a.get("user_id") else ""),
            f"/data/activities/{a['_id']}")
    for h in db.csm_assignment_history.find({"account_id": aid}):
        to, frm = h.get("to") or {}, h.get("from") or {}
        title = ("CSM assignment imported from the CRM" if h.get("source") == "migration"
                 else "CSM assignment changed")
        parts = [f"Primary: {who.get(frm.get('primary_csm_id'), '—') if frm.get('primary_csm_id') else '—'} → "
                 f"{who.get(to.get('primary_csm_id'), '—') if to.get('primary_csm_id') else 'Unassigned'}"]
        if to.get("backup_csm_id") or frm.get("backup_csm_id"):
            parts.append(f"backup: {who.get(to.get('backup_csm_id'), '—') if to.get('backup_csm_id') else 'none'}")
        if h.get("reason") and h.get("source") != "migration":
            parts.append(f"reason: {h['reason']}")
        add("assignment", "CSP", h["effective_at"], title, "; ".join(parts))

    # surveys (guide Phase 9): sends and attributed responses; never who answered
    for s in db.survey_sends.find({"account_ids": aid}, {"survey_name": 1, "created_at": 1, "channel": 1}):
        add("survey", "CSP", s["created_at"], f"Survey sent: {s['survey_name']}",
            "By a playbook or automation" if s.get("channel") == "playbook" else "", f"/surveys/sends/{s['_id']}")
    for r in db.survey_responses.find({"account_id": aid}, {"survey_name": 1, "submitted_at": 1, "score": 1,
                                                            "category": 1, "anonymity": 1, "metric": 1}):
        got = f"{r['category']} ({r['score']})" if r.get("category") else "comment received"
        when = r["submitted_at"].date() if r.get("anonymity") != "none" else r["submitted_at"]
        add("survey", "CSP", when, f"Survey response: {r['survey_name']}, {got}",
            "The respondent is not recorded." if r.get("anonymity") != "none" else "", f"/surveys/responses/{r['_id']}")

    add("lifecycle", "CRM", account.get("customer_since"), "Became a customer")
    add("lifecycle", "CRM", account.get("go_live_date"), "Went live")
    add("lifecycle", "CRM", account.get("churned_at"), "Churned")
    # CSP health: status changes and moves of 5 points or more (guide Phase 5); CRM history from migration
    last = None
    for sc in sorted(db.health_scores.find({"account_id": aid, "scored": True},
                                           {"score": 1, "status": 1, "calculated_at": 1, "model_name": 1,
                                            "model_version": 1, "trigger": 1}), key=lambda d: d["calculated_at"]):
        if last is None or sc["status"] != last["status"] or abs(sc["score"] - last["score"]) >= 5:
            moved = f" (from {last['status']} {last['score']})" if last else ""
            add("health", "CSP", sc["calculated_at"], f"Health {sc['status']} {sc['score']}{moved}",
                f"{sc.get('model_name')} v{sc.get('model_version')}, {sc.get('trigger')} calculation.")
        last = sc
    for lh in db.health_legacy_history.find({"account_id": aid}).sort("at", -1).limit(20):
        add("health", "CRM", lh.get("at"), f"Health (CRM, before the CSP took over): {lh.get('status') or '—'} "
            f"{lh.get('score', '')}", "Imported from the CRM's health history.")

    renewals = customers.records(db, grant, "renewal", aid)
    if renewals is None:
        hidden.append("renewal")
    for r in renewals or []:
        amount = _money(r.get("expected_arr_usd")) if "expected_arr_usd" not in r["redacted_fields"] else ""
        title = "Renewal due" if r.get("outcome") == "Open" else f"Renewal outcome: {r.get('outcome')}"
        detail = ", ".join(x for x in (f"confidence {r['forecast_confidence']}" if r.get("forecast_confidence") else "",
                                       f"expected {amount}" if amount else "",
                                       r.get("outcome_reason") or "") if x)
        add("renewal", "CRM", r.get("renewal_date"), title, detail, f"/accounts/{aid}?tab=revenue")
    subs = customers.records(db, grant, "subscription", aid)
    if subs is None:
        hidden.append("subscription")
    for s in subs or []:
        name = s.get("product_name") or s.get("product_id")
        add("subscription", "CRM", s.get("start_date"), f"Subscription started: {name}",
            f"Quantity {s['quantity']}" if s.get("quantity") is not None else "", f"/accounts/{aid}?tab=products")
        add("subscription", "CRM", s.get("end_date"), f"Subscription {'ends' if _when(s.get('end_date'))[0] and _when(s.get('end_date'))[0] > now else 'ended'}: {name}",
            f"Status {s.get('status')}", f"/accounts/{aid}?tab=products")
    contracts = customers.records(db, grant, "contract", aid)
    if contracts is None:
        hidden.append("contract")
    for c in contracts or []:
        add("contract", "CRM", c.get("start_date"), f"Contract started: {c.get('name') or c['id']}",
            f"{c.get('term_months')} months" if c.get("term_months") else "")
    movements = customers.records(db, grant, "arr_movement", aid)
    if movements is None:
        hidden.append("arr")
    for m in movements or []:
        amount = _money(m.get("arr_usd")) if "arr_usd" not in m["redacted_fields"] else ""
        add("arr", "CRM", m.get("date"), f"ARR {m.get('type')}", amount, f"/accounts/{aid}?tab=revenue")
    projects = customers.records(db, grant, "onboarding_project", aid)
    if projects is None:
        hidden.append("onboarding")
    for p in projects or []:
        add("onboarding", "CRM", p.get("kickoff_date"), f"Onboarding kickoff: {p.get('name') or p['id']}")
        add("onboarding", "CRM", p.get("actual_go_live") or p.get("target_go_live"),
            "Onboarding go-live" if p.get("actual_go_live") else "Onboarding target go-live")
        for ms in p.get("milestones") or []:
            add("onboarding", "CRM", ms.get("completed_at") or ms.get("due_date"),
                f"Milestone {'completed' if ms.get('completed_at') else 'due'}: {ms.get('name')}", ms.get("status") or "")
    usage = customers.one(db, grant, "usage_summary", aid)
    if usage is False:
        hidden.append("usage")
    elif usage:
        bits = []
        if usage.get("active_users") is not None and usage.get("licensed_users"):
            bits.append(f"{usage['active_users']} of {usage['licensed_users']} licensed users active")
        if usage.get("feature_adoption_pct") is not None:
            bits.append(f"adoption {usage['feature_adoption_pct']}%")
        if usage.get("trend_pct") is not None:
            bits.append(f"trend {usage['trend_pct']:+}%")
        add("usage", "CRM", usage.get("as_of"), "Usage summary", ", ".join(bits))
    support = customers.one(db, grant, "support_summary", aid)
    if support is False:
        hidden.append("support")
    elif support:
        open_ = support.get("open_by_severity") or {}
        add("support", "CRM", support.get("as_of"), "Support summary",
            f"{sum(open_.values())} open ({', '.join(f'{v} {k}' for k, v in open_.items() if v) or 'none'}), "
            f"{support.get('escalations_open', 0)} escalations, {support.get('sla_breaches_90d', 0)} SLA breaches in 90 days")

    if kinds:
        entries = [e for e in entries if e["kind"] in kinds]
    if source in ("CSP", "CRM"):
        entries = [e for e in entries if e["source"] == source]
    if start:
        entries = [e for e in entries if e["at"].date() >= start]
    if end:
        entries = [e for e in entries if e["at"].date() <= end]
    entries.sort(key=lambda e: e["at"], reverse=True)
    total = len(entries)
    return {"entries": entries[:MAX_ENTRIES], "total": total, "truncated": total > MAX_ENTRIES, "hidden": hidden}
