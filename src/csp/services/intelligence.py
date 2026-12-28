"""Guide Phase 6: customer intelligence (PRD 8).

Two kinds of content, never mixed:
- **Verified facts**: values read from source records (the CRM cache and CSP records), each with its source
  and as-of time. They are shown as they are, filtered by the person's CRM grant.
- **AI interpretation**: summaries, sentiment, topics, signals and recommended actions produced by the AI
  service (`services/ai.py`) from those facts and approved CSP notes. Each item cites its sources, and each
  run records the provider, model version, processing region, period, the classes sent and what was left out.

Insights never change CRM records or verified CSP data and never act on their own (PRD 8.4). People can mark
insights helpful or not, correct a sentiment, dismiss a topic and close or reject a recommended action; the
original output is kept and every change is audited.

V2 Phase 5: each capability runs with its published prompt (`services/prompts.py`). A run records, per capability,
the prompt version and template hash it used and its status; each insight names its capability and prompt version."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta

from pymongo.database import Database

from ..access import Grant
from ..audit import audit
from ..db import as_utc, new_id, utcnow
from ..integration import cache
from ..integration.cache import CACHE
from ..security import CurrentUser, Forbidden, can, require
from . import Invalid, ai, prompts
from .ai import COMMERCIAL, CS_INTERNAL, CUSTOMER_SUBMITTED, INTERNAL, Document, Fact, Ref
from .assignments import may_write
from .health_signals import collect

QUEUE_LEASE = timedelta(minutes=5)
REFRESH_AFTER = timedelta(hours=24)
ELIGIBLE = {"deleted": False, "record.account_type": "Customer", "record.status": "active",
            "record.org_role": {"$ne": "Site"}}

DEFAULT_TOPICS: dict[str, dict] = {
    "product_concern": {"label": "Product concerns", "active": True, "keywords": [
        "bug", "defect", "missing feature", "not working", "doesn't work", "workaround", "performance", "slow",
        "feature request", "limitation", "crash", "error"]},
    "support_frustration": {"label": "Support frustration", "active": True, "keywords": [
        "waiting on support", "no response", "slow response", "escalated", "escalation", "frustrated with support",
        "support ticket", "sla", "chasing support"]},
    "unresolved_issue": {"label": "Unresolved issues", "active": True, "keywords": [
        "still open", "unresolved", "not fixed", "still waiting", "outstanding", "recurring", "keeps happening"]},
    "renewal_objection": {"label": "Renewal objections", "active": True, "keywords": [
        "too expensive", "budget cut", "budget cuts", "price increase", "competitor", "alternative vendor",
        "reconsider", "not renew", "procurement pushback", "cheaper"]},
    "satisfaction": {"label": "Satisfaction signals", "active": True, "keywords": [
        "happy", "pleased", "love", "great value", "impressed", "thank", "well received", "recommend", "delighted"]},
    "expansion_interest": {"label": "Expansion interest", "active": True, "keywords": [
        "more seats", "additional licenses", "additional licences", "new team", "another site", "expand",
        "expansion", "upgrade", "roll out to", "new module", "add users"]},
}
DEFAULT_SETTINGS = {"enabled": True, "regions_enabled": list(ai.REGIONS), "sources": {"activities": True, "surveys": False},
                    "send_cs_internal": True, "send_commercial_banded": True, "period_days": 90,
                    "topics": DEFAULT_TOPICS, "external_approved": False}
SOURCE_NAMES = {"crm_accounts": "CRM account", "crm_usage": "CRM usage summary", "crm_support_summaries":
                "CRM support summary", "crm_renewals": "CRM renewal", "crm_arr_movements": "CRM ARR movement",
                "crm_onboarding_projects": "CRM onboarding project", "crm_subscriptions": "CRM subscriptions",
                "health_current": "CSP health score", "health_alerts": "CSP health alerts", "activities":
                "CSP activities", "contact_relationships": "CSP relationship context",
                "renewal_assessments": "CSP renewal assessment", "csqls": "CSP CSQLs",
                "survey_responses": "CSP survey responses"}
SOURCE_TABS = {"crm_accounts": "overview", "crm_usage": "overview", "crm_support_summaries": "overview",
               "crm_renewals": "revenue", "crm_arr_movements": "revenue", "crm_onboarding_projects": "overview",
               "crm_subscriptions": "products", "health_current": "health", "health_alerts": "health",
               "activities": "timeline", "contact_relationships": "contacts", "renewal_assessments": "revenue",
               "csqls": "revenue", "survey_responses": "surveys"}
FUTURE_SOURCES = (("Playbook and success plan history", 8),)
ACTION_STATES = ("open", "done", "not_relevant")


# ---- settings ---------------------------------------------------------------------------------------

def settings(db: Database) -> dict:
    doc = db.intelligence_settings.find_one({"_id": "default"})
    if doc is None:
        doc = {"_id": "default", **copy.deepcopy(DEFAULT_SETTINGS), "version": 1, "updated_at": None,
               "updated_by": None}
        db.intelligence_settings.update_one({"_id": "default"}, {"$setOnInsert": doc}, upsert=True)
    return doc


def save_settings(db: Database, user: CurrentUser, form: dict) -> dict:
    require(db, user, "ai_settings", "write")
    before = settings(db)
    new = copy.deepcopy(before)
    new["enabled"] = bool(form.get("enabled"))
    regions = [r for r in form.get("regions_enabled") or [] if r in ai.REGIONS]
    new["regions_enabled"] = regions
    new["sources"] = {"activities": bool(form.get("source_activities")), "surveys": bool(form.get("source_surveys"))}
    new["send_cs_internal"] = bool(form.get("send_cs_internal"))
    new["send_commercial_banded"] = bool(form.get("send_commercial_banded"))
    try:
        period = int(form.get("period_days") or 0)
    except (TypeError, ValueError):
        period = 0
    if not 7 <= period <= 365:
        raise Invalid("The period must be between 7 and 365 days.")
    new["period_days"] = period
    topics = {}
    for key, t in before["topics"].items():
        raw = form.get(f"topic_{key}")
        words = [w.strip().lower() for w in (raw if raw is not None else ",".join(t["keywords"])).split(",")]
        words = sorted({w for w in words if w})
        if any(len(w) > 60 for w in words) or len(words) > 60:
            raise Invalid(f"{t['label']}: keep to 60 keywords of up to 60 characters.")
        active = bool(form.get(f"topic_{key}_active"))
        if active and not words:
            raise Invalid(f"{t['label']}: give at least one keyword, or switch the topic off.")
        topics[key] = {**t, "keywords": words, "active": active}
    new["topics"] = topics
    keys = ("enabled", "regions_enabled", "sources", "send_cs_internal", "send_commercial_banded", "period_days",
            "topics")
    changed = {k: {"from": before.get(k), "to": new[k]} for k in keys if before.get(k) != new[k]}
    if not changed:
        return before
    new.update(version=int(before.get("version") or 1) + 1, updated_at=utcnow(), updated_by=user.id)
    db.intelligence_settings.replace_one({"_id": "default"}, new)
    audit(db, user, "intelligence_settings_changed", "intelligence_settings", "default",
          changes={k: v for k, v in changed.items() if k != "topics"},
          detail={"version": new["version"], "topics_changed": "topics" in changed})
    enqueue_all(db, "intelligence settings changed")
    return new


# ---- verified facts -----------------------------------------------------------------------------------

def _band_arr(v) -> str | None:
    if not isinstance(v, (int, float)):
        return None
    for limit, label in ((50_000, "under 50k"), (100_000, "50k to 100k"), (250_000, "100k to 250k"),
                         (1_000_000, "250k to 1M")):
        if v < limit:
            return label
    return "over 1M"


def _band_days(d) -> str | None:
    if not isinstance(d, int):
        return None
    return "overdue" if d < 0 else "within 90 days" if d <= 90 else "in 90 to 180 days" if d <= 180 else \
        "more than 180 days away"


def _band_change(p) -> str | None:
    if not isinstance(p, (int, float)):
        return None
    return "decrease" if p < -2 else "increase" if p > 2 else "flat"


def _pct(v) -> str:
    return "No data" if v is None else f"{v:g}%"


def gather(db: Database, account_doc: dict, now: datetime, period_days: int) -> tuple[list[Fact], list[Document]]:
    """Verified facts and CSP notes for one account, from the integration-scope cache and CSP records.
    Who may see which fact is decided when it is shown (`view`), not here."""
    aid, rec = account_doc["_id"], account_doc["record"]
    acc_ref = Ref("crm_accounts", aid, as_utc(account_doc.get("synced_at")))
    facts: list[Fact] = []

    def add(key, label, value, ref, cls=INTERNAL, obj="account", display=None, band=None):
        facts.append(Fact(key, label, value, ref, cls, obj, display if display is not None else
                          ("No data" if value is None else str(value)), band))

    if rec.get("lifecycle_stage"):
        add("lifecycle_stage", "Lifecycle stage", rec["lifecycle_stage"], acc_ref)
    if rec.get("industry"):
        add("industry", "Industry", rec["industry"], acc_ref)
    add("arr", "ARR", rec.get("arr_usd"), acc_ref, COMMERCIAL, display=f"${rec['arr_usd']:,.0f}"
        if isinstance(rec.get("arr_usd"), (int, float)) else "No data", band=_band_arr(rec.get("arr_usd")))
    if rec.get("billing_status"):
        add("billing_status", "Billing status", rec["billing_status"], acc_ref, COMMERCIAL, band=rec["billing_status"])

    subs = [d for d in db[CACHE["subscription"]].find({"account_id": aid, "deleted": False})
            if (d["record"].get("status") or "Active") == "Active"]
    if subs:
        names = sorted({d["record"].get("product_name") or d["record"].get("product_id") for d in subs})
        latest = max((as_utc(d.get("synced_at")) for d in subs if d.get("synced_at")), default=None)
        add("products", "Products", ", ".join(names), Ref("crm_subscriptions", aid, latest), obj="subscription")

    cur = db.health_current.find_one({"_id": aid})
    if cur and cur.get("scored"):
        href = Ref("health_current", aid, as_utc(cur.get("calculated_at")))
        add("health_status", "Health status", cur.get("effective_status"), href)
        add("health_score", "Health score", cur.get("effective_score"), href)
        add("health_trend", "Health trend (7 days)", cur.get("trend"), href,
            display={"up": "Up", "down": "Down", "flat": "Flat"}.get(cur.get("trend"), "Not enough history"))
    alerts = db.health_alerts.count_documents({"account_id": aid, "status": "open"})
    add("open_alerts", "Open health alerts", alerts, Ref("health_alerts", aid, now))

    inputs = collect(db, account_doc, now)
    obj_of = {"crm:usage_summary": ("crm_usage", "usage_summary"), "crm:support_summary":
              ("crm_support_summaries", "support_summary"), "crm:renewal": ("crm_renewals", "renewal")}
    for key, label, kind in (("active_user_pct", "Active users (% of licensed)", "pct"),
                             ("feature_adoption_pct", "Feature adoption", "pct"),
                             ("usage_trend_pct", "Usage trend", "pct"),
                             ("open_tickets", "Open support tickets", "n"),
                             ("open_high_urgent", "Open high or urgent tickets", "n"),
                             ("escalations_open", "Open escalations", "n"),
                             ("sla_breaches_90d", "SLA breaches (90 days)", "n"),
                             ("support_csat_90d", "Support CSAT (90 days)", "n")):
        inp = inputs.get(key)
        if inp is None or inp.source not in obj_of:
            continue
        coll, obj = obj_of[inp.source]
        add(key, label, inp.value, Ref(coll, inp.ref, inp.as_of), obj=obj,
            display=_pct(inp.value) if kind == "pct" else None)
    for key, label in (("days_to_renewal", "Next renewal"), ("renewal_confidence", "Renewal confidence (CRM)"),
                       ("renewal_change_pct", "Renewal change")):
        inp = inputs.get(key)
        if inp is None or inp.value is None:
            continue
        ref = Ref("crm_renewals", inp.ref, inp.as_of)
        if key == "days_to_renewal":
            add(key, label, inp.value, ref, COMMERCIAL, "renewal", display=f"in {inp.value} days" if inp.value >= 0
                else f"{-inp.value} days overdue", band=_band_days(inp.value))
        elif key == "renewal_confidence":
            add(key, label, inp.value, ref, COMMERCIAL, "renewal", band=inp.value)
        else:
            add("renewal_change", label, inp.value, ref, COMMERCIAL, "renewal", display=f"{inp.value:+g}%",
                band=_band_change(inp.value))

    year_ago = (now - timedelta(days=365)).date().isoformat()
    moves = sorted((d for d in db[CACHE["arr_movement"]].find({"account_id": aid, "deleted": False})
                    if (d["record"].get("date") or "") >= year_ago), key=lambda d: d["record"].get("date") or "")
    if moves:
        m = moves[-1]
        add("arr_movement_recent", "Latest ARR movement (12 months)", m["record"].get("type"),
            Ref("crm_arr_movements", m["_id"], as_utc(m.get("synced_at"))), COMMERCIAL, "arr_movement",
            display=f"{(m['record'].get('type') or '').capitalize()} on {m['record'].get('date')}",
            band=m["record"].get("type"))
    # guide Phase 7: the CS assessment of the next open renewal, and CSQLs in progress
    open_ids = [d["_id"] for d in db[CACHE["renewal"]].find({"account_id": aid, "deleted": False,
                                                             "record.outcome": {"$in": ["Open", "Delayed"]}})
                .sort("record.renewal_date", 1)]
    assessment = db.renewal_assessments.find_one({"crm_renewal_id": {"$in": open_ids}}) if open_ids else None
    if assessment:
        add("renewal_cs_risk", "Renewal risk (CS assessment)", assessment["risk"],
            Ref("renewal_assessments", assessment["_id"], as_utc(assessment.get("updated_at"))), CS_INTERNAL,
            "renewal", display=f"{assessment['risk'].capitalize()} ({assessment['confidence']}% confident)")
    csqls = db.csqls.count_documents({"account_id": aid, "status": {"$in": ["draft", "submitted", "created"]}})
    if csqls:
        add("open_csqls", "CSQLs in progress", csqls, Ref("csqls", aid, now))
    projects = sorted(db[CACHE["onboarding_project"]].find({"account_id": aid, "deleted": False}),
                      key=lambda d: d["record"].get("kickoff_date") or "")
    if projects:
        p = projects[-1]
        add("onboarding_status", "Onboarding", p["record"].get("status"),
            Ref("crm_onboarding_projects", p["_id"], as_utc(p.get("synced_at"))), obj="onboarding_project")

    since = now - timedelta(days=period_days)
    acts = list(db.activities.find({"account_id": aid, "archived_at": None, "occurred_at": {"$gte": since, "$lte": now}})
                .sort("occurred_at", -1).limit(100))
    last_any = db.activities.find_one({"account_id": aid, "archived_at": None, "occurred_at": {"$lte": now}}, sort=[("occurred_at", -1)])
    aref = Ref("activities", aid, now)
    add("activity_count", f"CS activities ({period_days} days)", len(acts), aref)
    days = (now - as_utc(last_any["occurred_at"])).days if last_any else None
    add("days_since_last_touch", "Days since last CS activity", days, aref,
        display="No activity recorded" if days is None else str(days))
    rels = [r for r in db.contact_relationships.find({"account_id": aid}) if r.get("roles")]
    rref = Ref("contact_relationships", aid, max((as_utc(r.get("updated_at")) for r in rels if r.get("updated_at")),
                                                 default=None))
    add("exec_sponsor", "Executive sponsor recorded", any("executive_sponsor" in r["roles"] for r in rels)
        if rels else None, rref, display="No relationship roles recorded" if not rels else None)
    if rels:
        add("weak_relationships", "Weak relationships", sum(1 for r in rels if r.get("relationship_status") == "weak"),
            rref)

    # guide Phase 9: survey scores are verified facts; free-text answers are documents that reach the AI service only
    # when CS Ops approve survey comments as a source (never with the respondent's identity)
    from .survey_analytics import account_scores
    sc = account_scores(db, aid, now)
    sref = Ref("survey_responses", aid, sc["as_of"])
    add("survey_responses_180d", "Survey responses (180 days)", sc["n"], sref)
    if sc["n"]:
        for key, label in (("nps", "Survey NPS (180 days)"), ("csat", "Survey CSAT, % satisfied (180 days)"),
                           ("ces", "Survey CES (180 days)")):
            if sc[key] is not None:
                add(f"survey_{key}_180d", label, sc[key], sref)
        add("survey_negative_90d", "Negative survey responses (90 days)", sc["negative_90d"], sref)

    docs = [Document(Ref("activities", a["_id"], as_utc(a["occurred_at"])), a["type"],
                     f"{a.get('subject') or ''}. {a.get('body') or ''}".strip(" ."), as_utc(a["occurred_at"]),
                     CS_INTERNAL, "account") for a in acts]
    since = now - timedelta(days=period_days)
    for r in db.survey_responses.find({"account_id": aid, "submitted_at": {"$gte": since}}).sort("submitted_at", -1):
        text = " ".join(v for v in (r.get("answers") or {}).values() if isinstance(v, str))
        if text:
            docs.append(Document(Ref("survey_responses", r["_id"], as_utc(r["submitted_at"])), "survey", text,
                                 as_utc(r["submitted_at"]), CUSTOMER_SUBMITTED, "account"))
    return facts, docs


# ---- generation ---------------------------------------------------------------------------------------

def eligible(acc_doc: dict | None) -> bool:
    if not acc_doc or acc_doc.get("deleted"):
        return False
    r = acc_doc["record"]
    return r.get("account_type") == "Customer" and r.get("status") == "active" and r.get("org_role") != "Site"


_PROVIDER = {"name": "local"}


def configure(provider_name: str) -> None:
    """Set the AI provider from `AI_PROVIDER` (the web app and the worker call this at start-up)."""
    _PROVIDER["name"] = provider_name


def _provider(db: Database):
    return ai.provider_for(_PROVIDER["name"])


def generate(db: Database, account_id: str, trigger: str, by: str | None = None, now: datetime | None = None,
             provider=None) -> dict | None:
    """Build verified facts and, where AI processing is allowed, a new set of insights for one account."""
    now = now or utcnow()
    acc = cache.get(db, "account", account_id)
    if not eligible(acc):
        return None
    st = settings(db)
    region = acc["record"].get("data_region")
    period = int(st.get("period_days") or 90)
    facts, docs = gather(db, acc, now, period)
    provider = provider if provider is not None else _provider(db)
    run = {"_id": new_id("irun"), "account_id": account_id, "trigger": trigger, "by": by, "processed_at": now,
           "period_from": now - timedelta(days=period), "period_to": now, "region": region, "data_region": region,
           "settings_version": st.get("version"),
           "facts": [{"key": f.key, "label": f.label, "value": f.value, "display": f.display, "ref": f.ref.to_doc(),
                      "ref_key": f.ref.key, "cls": f.cls, "obj": f.obj} for f in facts],
           "documents": [{"ref": d.ref.to_doc(), "ref_key": d.ref.key, "kind": d.kind, "at": d.at} for d in docs]}
    meta_of = {ai.fact_ref(f.key): (f.cls, f.obj) for f in facts} | {d.ref.key: (d.cls, d.obj) for d in docs}
    insights: list[dict] = []
    try:
        outcome = prompts.run(db, provider, account_id, region, facts, docs, st, prompts.active_configs(db), now,
                              run["_id"])
    except ai.AIUnavailable as exc:
        run.update(status="ai_off", reason=str(exc), provider=getattr(provider, "name", None),
                   model_version=getattr(provider, "version", None), classes_sent=[], excluded=[], prompts=[])
    except Exception as exc:  # noqa: BLE001 - a failure must not break the page; it is recorded
        run.update(status="failed", reason=f"The AI service failed ({type(exc).__name__}). Facts are still shown.",
                   provider=provider.name, model_version=provider.version, classes_sent=[], excluded=[], prompts=[])
    else:
        run.update(status=outcome.status, reason=outcome.reason, provider=provider.name,
                   model_version=provider.version, external=provider.external, classes_sent=outcome.classes_sent,
                   excluded=outcome.excluded, withheld_facts=outcome.withheld, flagged=outcome.flagged,
                   prompts=outcome.prompts)
        if outcome.status == "ok":
            insights = _insights(run, outcome.out, meta_of)
    db.intelligence_runs.insert_one(run)
    if insights:
        db.intelligence_insights.insert_many(insights)
    _set_current(db, account_id, run)
    # this run read everything changed before `now`, so a refresh queued earlier is already done
    db.intelligence_queue.delete_one({"_id": account_id, "queued_at": {"$lte": now}})
    audit(db, None, "intelligence_generated", "account", account_id,
          detail={"run_id": run["_id"], "status": run["status"], "trigger": trigger, "by": by,
                  "insights": len(insights), "classes_sent": run["classes_sent"],
                  "documents_excluded": len(run["excluded"]), "provider": run.get("provider"),
                  "model_version": run.get("model_version"), "region": region})
    return run


def _classes(refs: list[str], meta_of: dict) -> tuple[list[str], list[str]]:
    cls = sorted({meta_of[r][0] for r in refs if r in meta_of})
    objs = sorted({meta_of[r][1] for r in refs if r in meta_of})
    return cls, objs


def _insights(run: dict, out: dict, meta_of: dict) -> list[dict]:
    versions = {p["capability"]: p.get("number") for p in run.get("prompts") or []}
    base = {"run_id": run["_id"], "account_id": run["account_id"], "label": "ai_interpretation",
            "provider": run["provider"], "model_version": run["model_version"], "processed_at": run["processed_at"],
            "processing_region": run["region"], "period_from": run["period_from"], "period_to": run["period_to"],
            "data_region": run["data_region"], "feedback": []}

    def doc(kind, key, content, refs, **extra):
        cls, objs = _classes(refs, meta_of)
        cap = prompts.KIND_CAPABILITY[f"signal:{extra['signal_kind']}" if kind == "signal" else kind]
        return {"_id": new_id("ins"), **base, "kind": kind, "key": key, "content": content, "refs": refs,
                "classes": cls, "objects": objs, "capability": cap, "prompt_version": versions.get(cap), **extra}

    items = []
    for sec in out["summary"]:
        sec_items = []
        for i in sec["items"]:
            cls, objs = _classes(i["refs"], meta_of)
            sec_items.append({"text": i["text"], "refs": i["refs"], "classes": cls, "objects": objs})
        all_refs = sorted({r for i in sec["items"] for r in i["refs"]})
        items.append(doc("summary", sec["key"], sec["title"], all_refs, items=sec_items))
    for d in out["documents"]:
        items.append(doc("sentiment", d["ref"], d["sentiment"], [d["ref"]], confidence=d["confidence"],
                         matched=d.get("matched") or []))
    for t in out["topics"]:
        items.append(doc("topic", t["key"], t["label"], sorted({e["ref"] for e in t["evidence"]}),
                         evidence=t["evidence"]))
    for s in out["signals"]:
        items.append(doc("signal", f"{s['kind']}:{s['direction']}", s["text"], s["refs"], signal_kind=s["kind"],
                         direction=s["direction"]))
    for a in out["actions"]:
        items.append(doc("next_action", a["key"], a["text"], a["refs"], why=a.get("why")))
    return items


def _set_current(db: Database, account_id: str, run: dict) -> None:
    ins = list(db.intelligence_insights.find({"run_id": run["_id"]}))
    corr = _corrections(db, account_id)
    labels = [corr.get(("sentiment", i["key"]), {}).get("value", i["content"]) for i in ins if i["kind"] == "sentiment"]
    states = _action_states(db, account_id)
    dismissed = {k for (kind, k), c in corr.items() if kind == "topic" and c["value"] == "not_relevant"}
    db.intelligence_current.replace_one({"_id": account_id}, {
        "_id": account_id, "run_id": run["_id"], "processed_at": run["processed_at"], "status": run["status"],
        "reason": run.get("reason"), "provider": run.get("provider"), "model_version": run.get("model_version"),
        "overall_sentiment": ai.overall_sentiment(labels),
        "signals": [{"kind": i["signal_kind"], "direction": i["direction"], "text": i["content"],
                     "classes": i["classes"], "objects": i["objects"]} for i in ins if i["kind"] == "signal"],
        "actions": [{"key": i["key"], "text": i["content"], "classes": i["classes"], "objects": i["objects"],
                     "status": states.get(i["key"], {}).get("status", "open")} for i in ins if i["kind"] == "next_action"],
        "topics": [i["key"] for i in ins if i["kind"] == "topic" and i["key"] not in dismissed],
        "data_region": run["data_region"]}, upsert=True)


# ---- corrections, feedback, action state ------------------------------------------------------------

def _corrections(db: Database, account_id: str) -> dict:
    return {(c["kind"], c["key"]): c for c in db.intelligence_corrections.find({"account_id": account_id})}


def _action_states(db: Database, account_id: str) -> dict:
    return {s["key"]: s for s in db.intelligence_action_state.find({"account_id": account_id})}


def _check_write(db: Database, user: CurrentUser, grant: Grant, account: dict) -> None:
    if not grant.sees(account["id"]):
        raise Forbidden("The CRM does not let you see this account.")
    if not may_write(db, user, "ai_feedback", account):
        audit(db, user, "permission_denied", "ai_feedback", account["id"], detail={"action": "write"})
        raise Forbidden("You cannot give feedback on this account's insights.")


def _insight_or_404(db: Database, account_id: str, insight_id: str) -> dict:
    ins = db.intelligence_insights.find_one({"_id": insight_id, "account_id": account_id})
    if ins is None:
        raise Invalid("That insight no longer exists. Refresh the page.")
    return ins


def give_feedback(db: Database, user: CurrentUser, grant: Grant, account: dict, insight_id: str, helpful: str,
                  comment: str = "") -> dict:
    _check_write(db, user, grant, account)
    ins = _insight_or_404(db, account["id"], insight_id)
    if helpful not in ("yes", "no"):
        raise Invalid("Say whether the insight was helpful.")
    comment = (comment or "").strip()
    if len(comment) > 500:
        raise Invalid("Keep the comment under 500 characters.")
    entry = {"by": user.id, "at": utcnow(), "helpful": helpful == "yes", "comment": comment or None}
    db.intelligence_insights.update_one({"_id": insight_id}, {"$push": {"feedback": entry}})
    audit(db, user, "intelligence_feedback", "account", account["id"],
          detail={"insight_id": insight_id, "kind": ins["kind"], "helpful": entry["helpful"],
                  "has_comment": bool(comment)})
    return entry


def correct(db: Database, user: CurrentUser, grant: Grant, account: dict, insight_id: str, value: str,
            reason: str = "") -> dict:
    """Correct a sentiment classification or dismiss a topic. Kept for later runs; the original stays."""
    _check_write(db, user, grant, account)
    ins = _insight_or_404(db, account["id"], insight_id)
    if ins["kind"] == "sentiment":
        if value not in ai.SENTIMENTS:
            raise Invalid("Choose positive, neutral or negative.")
    elif ins["kind"] == "topic":
        if value not in ("not_relevant", "relevant"):
            raise Invalid("Choose whether the topic is relevant.")
    else:
        raise Invalid("Only sentiment and topics can be corrected; use feedback for the rest.")
    reason = (reason or "").strip()
    if len(reason) > 300:
        raise Invalid("Keep the reason under 300 characters.")
    key = {"account_id": account["id"], "kind": ins["kind"], "key": ins["key"]}
    before = db.intelligence_corrections.find_one(key)
    if value in ("relevant",) or (ins["kind"] == "sentiment" and value == ins["content"]):
        db.intelligence_corrections.delete_one(key)  # back to the AI's own reading
        doc = None
    else:
        doc = {**key, "value": value, "original": ins["content"], "reason": reason or None, "by": user.id,
               "at": utcnow(), "insight_id": insight_id, "data_region": account.get("data_region")}
        db.intelligence_corrections.update_one(key, {"$set": doc, "$setOnInsert": {"_id": new_id("icr")}}, upsert=True)
    audit(db, user, "intelligence_corrected", "account", account["id"],
          changes={"value": {"from": (before or {}).get("value", ins["content"]),
                             "to": doc["value"] if doc else ins["content"]}},
          detail={"insight_id": insight_id, "kind": ins["kind"], "key": ins["key"]})
    run = db.intelligence_runs.find_one({"_id": ins["run_id"]})
    if run and (db.intelligence_current.find_one({"_id": account["id"]}) or {}).get("run_id") == run["_id"]:
        _set_current(db, account["id"], run)
    return doc or {}


def set_action(db: Database, user: CurrentUser, grant: Grant, account: dict, key: str, status: str,
               note: str = "") -> dict:
    """Record what happened to a recommended action. Nothing is done automatically (PRD 8.4)."""
    _check_write(db, user, grant, account)
    if status not in ACTION_STATES:
        raise Invalid("Choose open, done or not relevant.")
    cur = db.intelligence_current.find_one({"_id": account["id"]}) or {}
    if key not in {a["key"] for a in cur.get("actions") or []}:
        raise Invalid("That recommendation is not current. Refresh the page.")
    note = (note or "").strip()[:300]
    before = db.intelligence_action_state.find_one({"account_id": account["id"], "key": key})
    doc = {"account_id": account["id"], "key": key, "status": status, "note": note or None, "by": user.id,
           "at": utcnow()}
    db.intelligence_action_state.update_one({"account_id": account["id"], "key": key},
                                            {"$set": doc, "$setOnInsert": {"_id": new_id("ias")}}, upsert=True)
    db.intelligence_current.update_one({"_id": account["id"], "actions.key": key}, {"$set": {"actions.$.status": status}})
    audit(db, user, "intelligence_action_updated", "account", account["id"],
          changes={"status": {"from": (before or {}).get("status", "open"), "to": status}}, detail={"key": key})
    return doc


# ---- reading --------------------------------------------------------------------------------------------

def visible(item: dict, grant: Grant, account_id: str) -> bool:
    if COMMERCIAL in (item.get("classes") or []) and not grant.commercial:
        return False
    return all(grant.sees(account_id, o) for o in item.get("objects") or [])


def view(db: Database, grant: Grant, user: CurrentUser, account: dict) -> dict:
    """Everything the account's intelligence tab shows, filtered for this person."""
    aid = account["id"]
    cur = db.intelligence_current.find_one({"_id": aid})
    run = db.intelligence_runs.find_one({"_id": cur["run_id"]}) if cur else None
    out = {"run": run, "current": cur, "facts": [], "hidden_facts": 0, "summary": [], "sentiment": [],
           "topics": [], "signals": [], "actions": [], "hidden_insights": 0, "overall": None,
           "can_feedback": can(user, "ai_feedback", "write") and may_write(db, user, "ai_feedback", account),
           "future_sources": FUTURE_SOURCES, "settings": settings(db), "documents": {}, "excluded": {}, "flagged": {},
           "cite": {}}
    if run is None:
        return out
    for f in run["facts"]:
        meta = {"classes": [f["cls"]], "objects": [f["obj"]]}
        if visible(meta, grant, aid):
            out["facts"].append({**f, "source": SOURCE_NAMES.get(f["ref"]["collection"], f["ref"]["collection"]),
                                 "tab": SOURCE_TABS.get(f["ref"]["collection"])})
            out["cite"][ai.fact_ref(f["key"])] = {"label": f["label"], "anchor": f"fact-{f['key']}",
                                                   "title": f"Verified fact: {f['display']}"}
        else:
            out["hidden_facts"] += 1
    ids = [d["ref"]["id"] for d in run["documents"]]
    acts = {a["_id"]: a for a in db.activities.find({"_id": {"$in": ids}})}
    resps = {r["_id"]: r for r in db.survey_responses.find({"_id": {"$in": ids}}, {"survey_name": 1, "category": 1})}
    out["documents"] = {d["ref_key"]: {**d, "activity": acts.get(d["ref"]["id"])} for d in run["documents"]}
    for k, d in out["documents"].items():
        if d["kind"] == "survey":
            r = resps.get(d["ref"]["id"]) or {}
            subject = f"{r.get('survey_name') or 'Survey response'}" + (f" ({r['category']})" if r.get("category") else "")
            d["link"] = f"/surveys/responses/{d['ref']['id']}"
        else:
            subject = (d["activity"] or {}).get("subject") or "Activity no longer exists"
            d["link"] = None
        d["title"] = subject
        out["cite"][k] = {"label": f"{d['kind'].capitalize()} {as_utc(d['at']).strftime('%d %b')}",
                          "anchor": f"doc-{d['ref']['id']}", "title": f"CSP {d['kind']}: {subject}"}
    out["excluded"] = {e["ref"]: e["reason"] for e in run.get("excluded") or []}
    out["flagged"] = {e["ref"]: e["reason"] for e in run.get("flagged") or []}
    corr = _corrections(db, aid)
    states = _action_states(db, aid)
    labels = []
    for ins in db.intelligence_insights.find({"run_id": run["_id"]}):
        if ins["kind"] == "summary":
            items = [i for i in ins.get("items") or [] if visible(i, grant, aid)]
            out["hidden_insights"] += len(ins.get("items") or []) - len(items)
            out["summary"].append({**ins, "items": items})
            continue
        if not visible(ins, grant, aid):
            out["hidden_insights"] += 1
            continue
        c = corr.get((ins["kind"], ins["key"]))
        if ins["kind"] == "sentiment":
            labels.append(c["value"] if c else ins["content"])
            out["sentiment"].append({**ins, "correction": c})
        elif ins["kind"] == "topic":
            out["topics"].append({**ins, "correction": c})
        elif ins["kind"] == "signal":
            out["signals"].append(ins)
        elif ins["kind"] == "next_action":
            out["actions"].append({**ins, "state": states.get(ins["key"])})
    order = [s for s in ("status", "objectives", "accomplishments", "issues", "adoption", "sentiment", "renewal",
                         "expansion")]
    out["summary"].sort(key=lambda s: order.index(s["key"]) if s["key"] in order else 99)
    out["sentiment"].sort(key=lambda s: as_utc((out["documents"].get(s["key"]) or {}).get("at"))
                          or as_utc(s["processed_at"]), reverse=True)
    out["overall"] = ai.overall_sentiment(labels)
    return out


def portfolio(db: Database, grant: Grant, signal: str | None = None, sentiment: str | None = None) -> dict:
    flt = grant.account_filter("account", "_id")
    if flt is None:
        return {"rows": [], "counts": {}, "total": 0}
    rows = []
    counts = {"negative": 0, "renewal_risk": 0, "expansion": 0, "open_actions": 0, "ai_off": 0}
    names = {d["_id"]: d["record"].get("display_name") for d in db.crm_accounts.find(
        {**ELIGIBLE, **({"_id": flt["_id"]} if flt else {})}, {"record.display_name": 1})}
    for cur in db.intelligence_current.find({"_id": {"$in": list(names)}}):
        aid = cur["_id"]
        sigs = [s for s in cur.get("signals") or [] if visible(s, grant, aid)]
        acts = [a for a in cur.get("actions") or [] if visible(a, grant, aid) and a.get("status") == "open"]
        row = {"id": aid, "name": names[aid], "sentiment": cur.get("overall_sentiment"), "status": cur["status"],
               "renewal_risk": sum(1 for s in sigs if s["kind"] == "renewal"),
               "expansion": sum(1 for s in sigs if s["kind"] == "expansion"), "actions": acts,
               "topics": cur.get("topics") or [], "processed_at": cur["processed_at"], "reason": cur.get("reason")}
        counts["negative"] += row["sentiment"] == "negative"
        counts["renewal_risk"] += bool(row["renewal_risk"])
        counts["expansion"] += bool(row["expansion"])
        counts["open_actions"] += len(acts)
        counts["ai_off"] += row["status"] != "ok"
        if signal == "renewal_risk" and not row["renewal_risk"]:
            continue
        if signal == "expansion" and not row["expansion"]:
            continue
        if sentiment and row["sentiment"] != sentiment:
            continue
        rows.append(row)
    rows.sort(key=lambda r: (-r["renewal_risk"], r["sentiment"] != "negative", -len(r["actions"]), r["name"] or ""))
    return {"rows": rows, "counts": counts, "total": len(names)}


def stats(db: Database) -> dict:
    """Processing and feedback figures for the intelligence page (ids and counts only)."""
    since = utcnow() - timedelta(days=30)
    reqs = list(db.ai_requests.find({"processed_at": {"$gte": since}}, {"status": 1, "documents_excluded": 1}))
    fb = [f for i in db.intelligence_insights.find({"feedback.0": {"$exists": True}}, {"feedback": 1})
          for f in i["feedback"]]
    return {"requests_30d": len(reqs), "failed_30d": sum(1 for r in reqs if r["status"] != "ok"),
            "excluded_30d": sum(r.get("documents_excluded") or 0 for r in reqs), "feedback": len(fb),
            "helpful": sum(1 for f in fb if f["helpful"]),
            "corrections": db.intelligence_corrections.count_documents({})}


# ---- recalculation queue (same pattern as health: durable, leased, generation-counted) ------------------

def enqueue(db: Database, account_id: str, reason: str) -> None:
    db.intelligence_queue.update_one({"_id": account_id}, {"$set": {"queued_at": utcnow(), "lease_until": None},
                                                           "$addToSet": {"reasons": reason[:80]}, "$inc": {"gen": 1}},
                                     upsert=True)


def enqueue_all(db: Database, reason: str) -> int:
    ids = [d["_id"] for d in db.crm_accounts.find(ELIGIBLE, {"_id": 1})]
    for aid in ids:
        enqueue(db, aid, reason)
    return len(ids)


def process_queue(db: Database, now_fn=utcnow, limit: int = 200) -> dict:
    done = 0
    for _ in range(limit):
        now = now_fn()
        item = db.intelligence_queue.find_one_and_update(
            {"$or": [{"lease_until": None}, {"lease_until": {"$lt": now}}]},
            {"$set": {"lease_until": now + QUEUE_LEASE}}, sort=[("queued_at", 1)])
        if item is None:
            break
        generate(db, item["_id"], "event", now=now)
        done += 1
        if db.intelligence_queue.delete_one({"_id": item["_id"], "gen": item.get("gen")}).deleted_count == 0:
            db.intelligence_queue.update_one({"_id": item["_id"]}, {"$set": {"lease_until": None}})
    return {"generated": done}


def run_daily(db: Database, now_fn=utcnow) -> dict:
    now = now_fn()
    fresh = {d["_id"] for d in db.intelligence_current.find({"processed_at": {"$gte": now - REFRESH_AFTER}}, {"_id": 1})}
    n = 0
    for d in db.crm_accounts.find(ELIGIBLE, {"_id": 1}):
        if d["_id"] not in fresh:
            generate(db, d["_id"], "scheduled", now=now)
            n += 1
    return {"generated": n}


def refresh(db: Database, user: CurrentUser, grant: Grant, account: dict) -> dict:
    require(db, user, "intelligence", "read", account["id"])
    if not grant.sees(account["id"]):
        raise Forbidden("The CRM does not let you see this account.")
    run = generate(db, account["id"], "manual", by=user.id)
    if run is None:
        raise Invalid("Intelligence is kept for active customer accounts; for a site, open its parent account.")
    audit(db, user, "intelligence_refreshed", "account", account["id"], detail={"run_id": run["_id"],
                                                                              "status": run["status"]})
    return run

