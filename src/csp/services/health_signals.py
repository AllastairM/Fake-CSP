"""Scoring inputs (PRD 7.3): what a health rule can look at, and how each value is read.

The catalogue is code because each input needs code to read it. Which inputs a model uses, with
what rules, weights and thresholds, is configuration (guide rule 12): administrators choose from
this list in the model editor. Values come from the CSP's synced copy of CRM data (read as the
integration user, never shown raw) and from CSP-owned records. Each input carries `as_of`, so
the engine can treat old data as stale, and its source record, so a score can be traced.

Survey inputs (guide Phase 9) read the last 180 days of responses attributed to the account: fully anonymous
responses have no account and never count. They are offered in the model editor; the starter model does not use
them, so adding them is a new model version that CS Ops publish.

V2 Phase 7 (CSP-D-159): this list is the controlled signal catalogue of the Health Score Studio. Each input names its
source, data class and how often the source refreshes, and `availability` says per tenant region whether the source is
there at all. A model can only use inputs from this list; adding one is a code change with a decision, like the AI
source catalogue.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

from pymongo.database import Database

from ..db import as_utc
from ..integration.cache import CACHE
from .health_engine import Input, Signal

CATEGORIES = {"adoption": "Product Adoption", "engagement": "Customer Engagement", "sentiment": "Customer Sentiment",
              "support": "Support Experience", "commercial": "Commercial Health"}

SIGNALS: dict[str, Signal] = {s.key: s for s in [
    # Product adoption (CRM usage summary, from the product analytics connector)
    Signal("active_user_pct", "Active users as % of licensed", "adoption", "number", "%", object="usage_summary",
           help="Active users divided by licensed users, in the last 30 days."),
    Signal("active_users", "Active users", "adoption", "number", "users", object="usage_summary"),
    Signal("feature_adoption_pct", "Feature adoption", "adoption", "number", "%", object="usage_summary"),
    Signal("usage_trend_pct", "Usage trend", "adoption", "number", "%", object="usage_summary",
           help="Change in usage against the previous period."),
    Signal("docs_processed_30d", "Documents processed (30 days)", "adoption", "number", "documents",
           object="usage_summary"),
    # Customer engagement (CSP activities and relationship context)
    Signal("days_since_last_touch", "Days since last meeting, call or email", "engagement", "number", "days",
           help="From activities logged in the CSP. No data until one is logged."),
    Signal("meetings_90d", "Meetings and calls (90 days)", "engagement", "number", "meetings",
           help="From activities logged in the CSP. No data until one is logged."),
    Signal("exec_sponsor_engaged", "Executive sponsor engaged", "engagement", "bool",
           help="A contact holds the executive sponsor role with a strong or neutral relationship. "
                "No data until a relationship role is recorded."),
    # Customer sentiment
    Signal("support_csat_90d", "Support CSAT (90 days)", "sentiment", "number", "of 5", object="support_summary"),
    Signal("survey_nps_180d", "Survey NPS (180 days)", "sentiment", "number", "",
           help="NPS from this account's survey responses in the last 180 days, -100 to 100. No data without responses."),
    Signal("survey_csat_180d", "Survey CSAT, % satisfied (180 days)", "sentiment", "number", "%",
           help="Share of CSAT responses scoring 4 or 5 in the last 180 days."),
    Signal("survey_ces_180d", "Survey CES (180 days)", "sentiment", "number", "of 7",
           help="Average customer effort rating in the last 180 days; higher is easier."),
    Signal("survey_detractors_90d", "NPS detractors (90 days)", "sentiment", "number", "responses",
           help="NPS responses scoring 0 to 6 in the last 90 days."),
    Signal("weak_relationships", "Key contacts with a weak relationship", "sentiment", "number", "contacts",
           help="Contacts with a CSP relationship role whose relationship is marked weak. "
                "No data until a relationship role is recorded."),
    # Support experience (CRM support summary)
    Signal("open_tickets", "Open tickets", "support", "number", "tickets", object="support_summary"),
    Signal("open_high_urgent", "Open High or Urgent tickets", "support", "number", "tickets", object="support_summary"),
    Signal("escalations_open", "Open escalations", "support", "number", "escalations", object="support_summary"),
    Signal("sla_breaches_90d", "SLA breaches (90 days)", "support", "number", "breaches", object="support_summary"),
    Signal("resolution_hours_90d", "Median resolution time (90 days)", "support", "number", "hours",
           object="support_summary"),
    # Commercial health (COMMERCIAL class: values are hidden from people without it)
    Signal("days_to_renewal", "Days to next renewal", "commercial", "number", "days", field_class="COMMERCIAL",
           object="renewal"),
    Signal("renewal_confidence", "Renewal forecast confidence", "commercial", "choice",
           options=("High", "Medium", "Low"), field_class="COMMERCIAL", object="renewal"),
    Signal("renewal_change_pct", "Expected renewal ARR change", "commercial", "number", "%",
           field_class="COMMERCIAL", object="renewal",
           help="Expected renewal ARR against current ARR on the next open renewal."),
    Signal("billing_status", "Billing status", "commercial", "choice", options=("Current", "Overdue", "Collections"),
           field_class="COMMERCIAL", object="account"),
]}

# source: (label, data class, refreshes about every N days). CRM sources are absent when the tenant's CRM does not
# provide that object at all; CSP sources are always there (no record is no data, not an unavailable source).
SOURCES = {
    "crm:usage_summary": ("Product usage summary (CRM, from product analytics)", "CRM usage summary", 2),
    "crm:support_summary": ("Support summary (CRM)", "CRM support summary", 2),
    "crm:renewal": ("Renewals (CRM)", "COMMERCIAL", 7),
    "crm:account": ("Account (CRM)", "COMMERCIAL", 2),
    "csp:activities": ("Activities logged in the CSP", "CSP record", 1),
    "csp:contact_relationships": ("Relationship roles recorded in the CSP", "CSP record", 1),
    "csp:survey_responses": ("Survey responses attributed to the account", "CSP survey data", 1),
}
_CSP_SOURCE = {"days_since_last_touch": "csp:activities", "meetings_90d": "csp:activities",
               "exec_sponsor_engaged": "csp:contact_relationships", "weak_relationships": "csp:contact_relationships",
               "survey_nps_180d": "csp:survey_responses", "survey_csat_180d": "csp:survey_responses",
               "survey_ces_180d": "csp:survey_responses", "survey_detractors_90d": "csp:survey_responses"}
SIGNALS = {k: replace(s, source=(src := _CSP_SOURCE.get(k) or f"crm:{s.object}"), freshness_days=SOURCES[src][2])
           for k, s in SIGNALS.items()}


def data_class(sig) -> str:
    return SOURCES[sig.source][1]


def unavailable(db: Database) -> frozenset[str]:
    """Inputs whose CRM source this tenant region has no record of at all (CSP-D-161). Before the first sync there
    are no accounts to score either, so this never hides a slow first sync."""
    missing = {src for src in SOURCES if src.startswith("crm:")
               and db[CACHE[src[4:]]].find_one({"deleted": False}, {"_id": 1}) is None}
    return frozenset(k for k, s in SIGNALS.items() if s.source in missing)


def availability(db: Database) -> dict[str, dict]:
    """Per source: how many accounts have a record of it, and whether it is there at all (catalogue page)."""
    out = {}
    for src in SOURCES:
        if src.startswith("crm:"):
            ids = db[CACHE[src[4:]]].distinct("_id" if src == "crm:account" else "account_id", {"deleted": False})
        else:
            ids = db[src[4:]].distinct("account_id", {"account_id": {"$ne": None}})
        out[src] = {"accounts": len(ids), "available": bool(ids) or src.startswith("csp:")}
    return out


TOUCH_TYPES = ("meeting", "call", "email")


def _ts(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return as_utc(value)
    try:
        return as_utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except ValueError:
        return None


def _one(db: Database, obj: str, account_id: str) -> dict | None:
    return db[CACHE[obj]].find_one({"account_id": account_id, "deleted": False})


def collect(db: Database, account_doc: dict, now: datetime) -> dict[str, Input]:
    """Every input for one account (a `crm_accounts` cache document). Missing data is value None."""
    acc = account_doc["record"]
    aid = account_doc["_id"]
    out: dict[str, Input] = {}

    usage = _one(db, "usage_summary", aid)
    if usage:
        u = usage["record"]
        as_of = _ts(u.get("as_of")) or as_utc(usage.get("synced_at"))
        src, ref = "crm:usage_summary", usage["_id"]
        lic, act = u.get("licensed_users"), u.get("active_users")
        pct = round(act / lic * 100, 1) if isinstance(lic, int) and lic > 0 and isinstance(act, int) else None
        out["active_user_pct"] = Input(pct, as_of, src, ref)
        out["active_users"] = Input(act, as_of, src, ref)
        out["feature_adoption_pct"] = Input(u.get("feature_adoption_pct"), as_of, src, ref)
        out["usage_trend_pct"] = Input(u.get("trend_pct"), as_of, src, ref)
        out["docs_processed_30d"] = Input(u.get("docs_processed_30d"), as_of, src, ref)

    acts = list(db.activities.find({"account_id": aid, "archived_at": None, "type": {"$in": list(TOUCH_TYPES)},
                                    "occurred_at": {"$lte": now}}, {"occurred_at": 1, "type": 1})
                .sort("occurred_at", -1))
    last = as_utc(acts[0]["occurred_at"]) if acts else None
    out["days_since_last_touch"] = Input((now - last).days if last else None, now, "csp:activities",
                                         acts[0]["_id"] if acts else None)
    # Nothing logged in the CSP is no data, not zero engagement: the CSP may simply not be in use yet.
    since = now - timedelta(days=90)
    out["meetings_90d"] = Input(sum(1 for a in acts if a["type"] in ("meeting", "call")
                                    and as_utc(a["occurred_at"]) >= since) if acts else None, now, "csp:activities")
    rels = [r for r in db.contact_relationships.find({"account_id": aid}, {"roles": 1, "relationship_status": 1})
            if r.get("roles")]
    out["exec_sponsor_engaged"] = Input(any("executive_sponsor" in r["roles"]
                                            and r.get("relationship_status") in ("strong", "neutral") for r in rels)
                                        if rels else None, now, "csp:contact_relationships")
    out["weak_relationships"] = Input(sum(1 for r in rels if r.get("relationship_status") == "weak")
                                      if rels else None, now, "csp:contact_relationships")

    from .survey_analytics import account_scores
    sc = account_scores(db, aid, now)
    s_as_of = sc["as_of"] or now
    out["survey_nps_180d"] = Input(sc["nps"], s_as_of, "csp:survey_responses")
    out["survey_csat_180d"] = Input(sc["csat"], s_as_of, "csp:survey_responses")
    out["survey_ces_180d"] = Input(sc["ces"], s_as_of, "csp:survey_responses")
    out["survey_detractors_90d"] = Input(sc["detractors_90d"], s_as_of, "csp:survey_responses")

    support = _one(db, "support_summary", aid)
    if support:
        s = support["record"]
        as_of = _ts(s.get("as_of")) or as_utc(support.get("synced_at"))
        src, ref = "crm:support_summary", support["_id"]
        sev = s.get("open_by_severity") or {}
        out["open_tickets"] = Input(sum(v for v in sev.values() if isinstance(v, int)), as_of, src, ref)
        out["open_high_urgent"] = Input(int(sev.get("High") or 0) + int(sev.get("Urgent") or 0), as_of, src, ref)
        out["escalations_open"] = Input(s.get("escalations_open"), as_of, src, ref)
        out["sla_breaches_90d"] = Input(s.get("sla_breaches_90d"), as_of, src, ref)
        out["resolution_hours_90d"] = Input(s.get("median_resolution_hours_90d"), as_of, src, ref)
        out["support_csat_90d"] = Input(s.get("csat_90d"), as_of, src, ref)

    renewals = [d for d in db[CACHE["renewal"]].find({"account_id": aid, "deleted": False})
                if (d["record"].get("outcome") or "Open") == "Open" and d["record"].get("renewal_date")]
    renewals.sort(key=lambda d: d["record"]["renewal_date"])
    if renewals:
        r, doc = renewals[0]["record"], renewals[0]
        as_of = as_utc(doc.get("synced_at"))
        src, ref = "crm:renewal", doc["_id"]
        days = (date.fromisoformat(r["renewal_date"][:10]) - now.date()).days
        out["days_to_renewal"] = Input(days, as_of, src, ref)
        out["renewal_confidence"] = Input(r.get("forecast_confidence"), as_of, src, ref)
        cur, exp = r.get("current_arr_usd"), r.get("expected_arr_usd")
        change = round((exp - cur) / cur * 100, 1) if isinstance(cur, (int, float)) and cur and \
            isinstance(exp, (int, float)) else None
        out["renewal_change_pct"] = Input(change, as_of, src, ref)
    out["billing_status"] = Input(acc.get("billing_status"), as_utc(account_doc.get("synced_at")), "crm:account", aid)
    return out


def display(signal_key: str, value) -> str:
    sig = SIGNALS.get(signal_key)
    if value is None:
        return "No data"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    unit = f" {sig.unit}" if sig and sig.unit and sig.unit != "%" else ("%" if sig and sig.unit == "%" else "")
    if isinstance(value, float):
        value = f"{value:g}"
    return f"{value}{unit}"
