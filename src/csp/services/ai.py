"""The CSP's one AI interface (P1-AD-18; SECURITY_AND_DATA_BOUNDARIES section 8).

Every AI call goes through `process`:
  1. the policy step builds the input only from classes the settings allow (commercial values banded, never
     raw; contact identity never; restricted classes never exist in the CSP), screens free text and records
     what was sent and what was left out;
  2. the account's data region must be enabled and served by the provider, or nothing is processed;
  3. the provider adapter runs; its output is checked so every item cites sources that were in the input;
  4. `ai_requests` keeps metadata only (no prompt or response text), for 30 days.

Providers are adapters behind `Provider`, so one can be replaced without redesigning the CSP (guide Phase 6).
No external provider is connected: OI-06 (which provider, and regional processing) is still open. The
built-in `LocalRulesProvider` runs inside the CSP process, so nothing leaves the CSP or its region.

V2 Phase 5 (`services/prompts.py`) runs each Customer Intelligence capability through here with its published
prompt: `prepare` also drops classes the provider is not approved for, and `process` checks the output against the
capability's schema before the citation check, logging an invalid output or a timeout as such."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from pymongo.database import Database

from ..db import new_id, utcnow
from ..log import get_logger
from . import sensitive

logger = get_logger("ai")

SENTIMENTS = ("positive", "neutral", "negative")
INTERNAL, CS_INTERNAL, COMMERCIAL, CONTACT = "INTERNAL", "CS_INTERNAL", "COMMERCIAL", "CONTACT"
CUSTOMER_SUBMITTED = "CUSTOMER_SUBMITTED"  # survey free text (SECURITY_AND_DATA_BOUNDARIES section 1)
COMMERCIAL_BANDED = "COMMERCIAL_BANDED"  # how a COMMERCIAL fact is sent: its band, never its value
REGIONS = ("us-east-1", "eu-west-1")
# The classes an in-process provider may read, and the most an external provider may ever read: no CS notes, no
# customer-submitted text, no contact identity (SECURITY_AND_DATA_BOUNDARIES section 8; PRD 5.5).
IN_PROCESS_CLASSES = (INTERNAL, CS_INTERNAL, COMMERCIAL_BANDED, CUSTOMER_SUBMITTED)
EXTERNAL_CLASSES = (INTERNAL, COMMERCIAL_BANDED)


@dataclass(frozen=True)
class Ref:
    collection: str
    id: str
    as_of: datetime | None = None

    @property
    def key(self) -> str:
        return f"{self.collection}:{self.id}"

    def to_doc(self) -> dict:
        return {"collection": self.collection, "id": self.id, "as_of": self.as_of}


@dataclass
class Fact:
    """A verified fact from a source record. `value` is shown to people allowed to see it; `band` is the
    only form a COMMERCIAL fact may take in AI input."""
    key: str
    label: str
    value: object
    ref: Ref
    cls: str = INTERNAL
    obj: str = "account"
    display: str | None = None
    band: object | None = None


@dataclass
class Document:
    """CSP-authored free text (an activity's subject and notes)."""
    ref: Ref
    kind: str
    text: str
    at: datetime
    cls: str = CS_INTERNAL
    obj: str = "cs_activity"


@dataclass
class AIRequest:
    account_id: str
    region: str
    purpose: str
    facts: dict[str, dict]           # key -> {"value", "ref"}; commercial facts already banded
    documents: list[dict]            # {"ref", "kind", "text", "at"}
    topics: dict[str, dict]          # key -> {"label", "keywords"}
    period_days: int
    capabilities: tuple[str, ...] = ()   # V2 Phase 5: the capabilities this request serves (empty: all, V1)
    prompts: dict[str, str] = field(default_factory=dict)  # capability -> composed prompt (never stored or logged)


@dataclass
class Prepared:
    request: AIRequest
    classes_sent: list[str]
    excluded: list[dict] = field(default_factory=list)   # {"ref", "reason"}
    withheld_facts: list[str] = field(default_factory=list)


class Provider(Protocol):
    name: str
    version: str
    regions: tuple[str, ...]
    external: bool

    def analyze(self, req: AIRequest) -> dict: ...


class AIUnavailable(Exception):
    """AI processing is off for this account (settings, provider or region). The reason is user-facing."""


class InvalidOutput(ValueError):
    """The provider's output does not match the capability's output schema. The message names the rule broken,
    never the output's content."""


def provider_classes(provider) -> tuple[str, ...]:
    """The data classes `provider` is approved to read: its own declaration, never more than the platform allows."""
    ceiling = EXTERNAL_CLASSES if getattr(provider, "external", True) else IN_PROCESS_CLASSES
    declared = getattr(provider, "classes", None)
    return tuple(c for c in (declared if declared is not None else ceiling) if c in ceiling)


# ---- policy -----------------------------------------------------------------------------------------

def fact_ref(key: str) -> str:
    """How AI output cites a verified fact: by the fact, not the record, so each citation keeps its class."""
    return f"fact:{key}"


def prepare(account_id: str, region: str, facts: list[Fact], documents: list[Document], settings: dict,
            purpose: str = "account_intelligence", provider_classes: tuple[str, ...] | None = None) -> Prepared:
    """The request: only classes the settings allow (and, when given, the provider is approved for), commercial
    facts banded, free text screened. Records what was sent and what was left out."""
    approved = set(provider_classes) if provider_classes is not None else None
    allowed = {INTERNAL}
    if settings.get("send_cs_internal", True):
        allowed.add(CS_INTERNAL)
    send_commercial = bool(settings.get("send_commercial_banded", True))
    sent: set[str] = set()
    out_facts: dict[str, dict] = {}
    withheld = []
    for f in facts:
        if f.cls == COMMERCIAL:
            if not send_commercial or f.band is None or (approved is not None and COMMERCIAL_BANDED not in approved):
                withheld.append(f.key)
                continue
            out_facts[f.key] = {"value": f.band, "ref": fact_ref(f.key)}
            sent.add(COMMERCIAL_BANDED)
        elif approved is not None and f.cls not in approved:
            withheld.append(f.key)
        elif f.cls in allowed:
            out_facts[f.key] = {"value": f.value, "ref": fact_ref(f.key)}
            sent.add(f.cls)
        else:  # CONTACT identity, or a class the settings do not allow
            withheld.append(f.key)
    excluded: list[dict] = []
    out_docs: list[dict] = []
    sources = settings.get("sources") or {}
    for d in documents:
        if d.kind == "survey":  # customer-submitted text: only when CS Ops approve the source, never with identity
            if not sources.get("surveys", False):
                excluded.append({"ref": d.ref.key, "reason": "Survey comments are not an approved AI source"})
                continue
        elif not sources.get("activities", True):
            excluded.append({"ref": d.ref.key, "reason": "Activity notes are not an approved AI source"})
            continue
        if d.cls not in allowed and not (d.kind == "survey" and d.cls == CUSTOMER_SUBMITTED):
            excluded.append({"ref": d.ref.key, "reason": "Class not approved for AI processing"})
            continue
        if approved is not None and d.cls not in approved:
            excluded.append({"ref": d.ref.key, "reason": "Class not approved for this AI provider"})
            continue
        found = sensitive.scan(d.text)
        if found:
            excluded.append({"ref": d.ref.key, "reason": "Left out: " + ", ".join(sensitive.LABELS[c] for c in found)})
            continue
        out_docs.append({"ref": d.ref.key, "kind": d.kind, "text": d.text, "at": d.at})
        sent.add(d.cls)
    topics = {k: {"label": t["label"], "keywords": list(t.get("keywords") or [])}
              for k, t in (settings.get("topics") or {}).items() if t.get("active", True)}
    req = AIRequest(account_id, region, purpose, out_facts, out_docs, topics, int(settings.get("period_days") or 90))
    return Prepared(req, sorted(sent), excluded, withheld)


def check_available(settings: dict, provider: Provider | None, region: str | None) -> None:
    if provider is None:
        raise AIUnavailable("AI processing is switched off for this CSP (AI_PROVIDER=off).")
    if not settings.get("enabled", True):
        raise AIUnavailable("AI processing is switched off in the intelligence settings.")
    if region not in (settings.get("regions_enabled") or []):
        raise AIUnavailable(f"AI processing is off for accounts in {region or 'an unknown region'}.")
    if region not in provider.regions:
        raise AIUnavailable(f"{provider.name} has no processing in {region}.")
    if provider.external and not (getattr(provider, "approved", False) or settings.get("external_approved")):
        raise AIUnavailable(f"{getattr(provider, 'label', provider.name)} sends data outside the CSP and has not been "
                            "approved (OI-06).")


def validate(out: dict, req: AIRequest) -> dict:
    """Keep only output items that cite at least one source from the input, with known labels."""
    known = {d["ref"] for d in req.documents} | {f["ref"] for f in req.facts.values()}

    def cited(item: dict) -> list[str]:
        return [r for r in item.get("refs") or [] if r in known]

    clean: dict = {"documents": [], "topics": [], "objectives": [], "summary": [], "signals": [], "actions": []}
    for d in out.get("documents") or []:
        if d.get("ref") in known and d.get("sentiment") in SENTIMENTS:
            clean["documents"].append({**d, "confidence": round(float(d.get("confidence") or 0), 2)})
    for t in out.get("topics") or []:
        ev = [e for e in t.get("evidence") or [] if e.get("ref") in known]
        if t.get("key") in req.topics and ev:
            clean["topics"].append({**t, "evidence": ev})
    for kind in ("objectives", "signals", "actions"):
        for item in out.get(kind) or []:
            refs = cited(item)
            if refs and item.get("text"):
                clean[kind].append({**item, "refs": refs})
    for sec in out.get("summary") or []:
        items = [{**i, "refs": cited(i)} for i in sec.get("items") or [] if cited(i) and i.get("text")]
        clean["summary"].append({**sec, "items": items})
    return clean


def overall_sentiment(labels: list[str]) -> str | None:
    """The account's overall sentiment from item labels (corrections already applied): the majority of
    positive and negative items; a tie, or only neutral items, is neutral."""
    if not labels:
        return None
    pos, neg = labels.count("positive"), labels.count("negative")
    return "positive" if pos > neg else "negative" if neg > pos else "neutral"


def _status_of(exc: Exception) -> str:
    if isinstance(exc, InvalidOutput):
        return "invalid_output"
    if isinstance(exc, TimeoutError):
        return "timeout"
    return "failed"


def process(db: Database, provider: Provider, prepared: Prepared, now: datetime | None = None,
            run_id: str | None = None, check=None, meta: dict | None = None) -> dict:
    """Run the provider and log the request's metadata. Raises on provider failure, timeout or (with `check`, the
    capability's output schema) invalid output, each logged with its status and error type only. `meta` adds
    metadata to the log (capabilities, prompt versions), never text."""
    started = time.perf_counter()
    log = {"_id": new_id("air"), "run_id": run_id, "account_id": prepared.request.account_id,
           "purpose": prepared.request.purpose,
           "provider": provider.name, "model_version": provider.version, "region": prepared.request.region,
           "external": provider.external, "field_classes_sent": prepared.classes_sent,
           "documents_sent": len(prepared.request.documents), "facts_sent": len(prepared.request.facts),
           "documents_excluded": len(prepared.excluded), "processed_at": now or utcnow(), **(meta or {})}
    try:
        raw = provider.analyze(prepared.request)
        if check is not None:
            check(raw)
        out = validate(raw, prepared.request)
    except Exception as exc:
        status = _status_of(exc)
        db.ai_requests.insert_one({**log, "status": status, "error": type(exc).__name__,
                                   "latency_ms": int((time.perf_counter() - started) * 1000)})
        logger.warning("AI request not completed", extra={
            "event": "ai_request_" + status, "code": status, "error": type(exc).__name__, "run_id": run_id,
            "region": prepared.request.region, "object": prepared.request.purpose})
        raise
    db.ai_requests.insert_one({**log, "status": "ok", "latency_ms": int((time.perf_counter() - started) * 1000)})
    return out


# ---- the built-in provider ----------------------------------------------------------------------------

POSITIVE = ("happy", "pleased", "great", "excellent", "love", "loves", "impressed", "smooth", "valuable", "thank",
            "thanks", "satisfied", "success", "successful", "improved", "praised", "enthusiastic", "positive",
            "delighted", "easy", "helpful", "win", "wins", "on track", "ahead of schedule", "well received")
NEGATIVE = ("frustrated", "frustration", "unhappy", "disappointed", "angry", "concern", "concerned", "concerns",
            "issue", "issues", "problem", "problems", "slow", "broken", "fails", "failing", "failed", "escalate",
            "escalated", "escalation", "complain", "complained", "complaint", "churn", "cancel", "risk", "delay",
            "delayed", "blocker", "blocked", "unresolved", "poor", "worse", "negative", "too expensive",
            "budget cut", "pushback", "not renew", "behind schedule")
NEGATORS = ("not", "no", "never", "isn't", "wasn't", "aren't", "don't", "doesn't", "didn't", "hardly", "without")
OBJECTIVE = re.compile(r"\b(goals?|objectives?|priorit(y|ies)|aims?|plans? to|want(s)? to|looking to|targets?)\b", re.I)
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE.split(text) if s.strip()]


def _hits(text: str, phrases: tuple[str, ...] | list[str]) -> list[tuple[str, bool]]:
    """(phrase, negated) for each phrase found, whole words, with a negator in the three words before it."""
    low = text.lower()
    found = []
    for p in phrases:
        for m in re.finditer(r"(?<![\w-])" + re.escape(p.lower()) + r"(?![\w-])", low):
            before = re.findall(r"[\w']+", low[:m.start()])[-3:]
            found.append((p, any(w in NEGATORS for w in before)))
    return found


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _snip(s: str, n: int = 220) -> str:
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


class LocalRulesProvider:
    """Deterministic lexicon and rule based analysis, run inside the CSP. It is labelled AI interpretation
    like any provider's output: it reads and interprets, it does not verify. It reads structured settings only:
    a prompt's free-text instructions are composed for it (V2 Phase 5) but never interpreted."""
    name = "csp-local-rules"
    version = "1.0.0"
    regions = REGIONS
    external = False
    classes = IN_PROCESS_CLASSES
    combined = True  # one analysis serves every capability, so capabilities with the same sources share a request

    def analyze(self, req: AIRequest) -> dict:
        docs = [self._document(d) for d in req.documents]
        topics = self._topics(req)
        objectives = [{"text": _snip(s), "refs": [d["ref"]]}
                      for d in req.documents for s in _sentences(d["text"]) if OBJECTIVE.search(s)][:6]
        f = {k: v["value"] for k, v in req.facts.items()}
        ref = {k: v["ref"] for k, v in req.facts.items()}
        signals = self._signals(f, ref, topics)
        return {"documents": docs, "topics": topics, "objectives": objectives,
                "summary": self._summary(req, f, ref, docs, topics, objectives, signals),
                "signals": signals, "actions": self._actions(req, f, ref, docs, topics)}

    def _document(self, d: dict) -> dict:
        pos = [(p, n) for p, n in _hits(d["text"], POSITIVE)]
        neg = [(p, n) for p, n in _hits(d["text"], NEGATIVE)]
        # a negated compliment ("not happy") counts against; a negated complaint ("no issues") counts for nothing
        p_score = sum(1 for _, n in pos if not n)
        n_score = sum(1 for _, n in neg if not n) + sum(1 for _, n in pos if n)
        total = p_score + n_score
        net = (p_score - n_score) / total if total else 0.0
        label = "positive" if net > 0.2 else "negative" if net < -0.2 else "neutral"
        confidence = 0.5 if not total else min(0.95, 0.55 + 0.1 * abs(p_score - n_score))
        matched = [("not " if n else "") + p for p, n in pos + neg]
        return {"ref": d["ref"], "sentiment": label, "confidence": confidence, "matched": sorted(set(matched))[:8]}

    def _topics(self, req: AIRequest) -> list[dict]:
        out = []
        for key, t in req.topics.items():
            ev = []
            for d in req.documents:
                for s in _sentences(d["text"]):
                    if _hits(s, t["keywords"]):
                        ev.append({"ref": d["ref"], "snippet": _snip(s)})
                        break
            if ev:
                out.append({"key": key, "label": t["label"], "evidence": ev})
        return out

    @staticmethod
    def _signals(f: dict, ref: dict, topics: list[dict]) -> list[dict]:
        out = []
        tkeys = {t["key"]: t for t in topics}

        def add(kind, direction, text, *keys, extra_refs=()):
            refs = [ref[k] for k in keys if k in ref] + list(extra_refs)
            if refs:
                out.append({"kind": kind, "direction": direction, "text": text, "refs": refs})

        soon = f.get("days_to_renewal") in ("within 90 days", "overdue")
        if soon and f.get("health_status") in ("At Risk", "Critical"):
            add("renewal", "risk", f"The renewal is {f['days_to_renewal']} while health is {f['health_status']}.",
                "days_to_renewal", "health_status")
        if f.get("renewal_confidence") == "Low":
            add("renewal", "risk", "The CRM's renewal confidence is Low.", "renewal_confidence")
        if f.get("renewal_change") == "decrease":
            add("renewal", "risk", "The renewal is forecast below the current value.", "renewal_change")
        if f.get("billing_status") in ("Overdue", "Collections"):
            add("renewal", "risk", f"Billing status is {f['billing_status']}.", "billing_status")
        if "renewal_objection" in tkeys:
            add("renewal", "risk", "Renewal objections were raised in recent notes.",
                extra_refs=[e["ref"] for e in tkeys["renewal_objection"]["evidence"]])
        if isinstance(f.get("active_user_pct"), (int, float)) and f["active_user_pct"] >= 90:
            add("expansion", "opportunity", f"{f['active_user_pct']:g}% of licensed users are active.",
                "active_user_pct")
        if isinstance(f.get("usage_trend_pct"), (int, float)) and f["usage_trend_pct"] >= 10:
            add("expansion", "opportunity", f"Usage is up {f['usage_trend_pct']:g}% on the previous period.",
                "usage_trend_pct")
        if "expansion_interest" in tkeys:
            add("expansion", "opportunity", "Expansion interest was mentioned in recent notes.",
                extra_refs=[e["ref"] for e in tkeys["expansion_interest"]["evidence"]])
        if f.get("arr_movement_recent") == "expansion":
            add("expansion", "opportunity", "The account expanded in the last year.", "arr_movement_recent")
        return out

    @staticmethod
    def _summary(req, f, ref, docs, topics, objectives, signals) -> list[dict]:
        def item(text, *keys, refs=()):
            return {"text": text, "refs": [ref[k] for k in keys if k in ref] + list(refs)}

        sections = []
        status = []
        if "health_status" in f:
            trend = {"up": ", improving", "down": ", declining"}.get(f.get("health_trend"), "")
            status.append(item(f"Health is {f['health_status']} ({f.get('health_score')}){trend}.", "health_status"))
        if "lifecycle_stage" in f:
            status.append(item(f"Lifecycle stage: {f['lifecycle_stage']}.", "lifecycle_stage"))
        if "products" in f:
            status.append(item(f"Uses {f['products']}.", "products"))
        sections.append({"key": "status", "title": "Current status", "items": status})
        sections.append({"key": "objectives", "title": "Objectives and priorities", "items": objectives[:3]})
        wins = []
        if f.get("onboarding_status") in ("Live", "Completed", "Complete"):
            wins.append(item("Onboarding is complete.", "onboarding_status"))
        if f.get("health_trend") == "up":
            wins.append(item("Health improved over the last week.", "health_trend"))
        wins += [{"text": "Positive feedback in a recent note.", "refs": [d["ref"]]} for d in docs
                 if d["sentiment"] == "positive"][:2]
        sections.append({"key": "accomplishments", "title": "Recent accomplishments", "items": wins})
        issues = []
        if f.get("open_high_urgent"):
            issues.append(item(_n(f["open_high_urgent"], "high or urgent support ticket is", "high or urgent support "
                                  "tickets are") + " open.", "open_high_urgent"))
        if f.get("escalations_open"):
            issues.append(item(_n(f["escalations_open"], "support escalation is", "support escalations are") + " open.",
                               "escalations_open"))
        if f.get("open_alerts"):
            issues.append(item(_n(f["open_alerts"], "health alert is", "health alerts are") + " open.", "open_alerts"))
        for t in topics:
            if t["key"] in ("unresolved_issue", "product_concern", "support_frustration"):
                issues.append({"text": f"{t['label']} raised in notes.", "refs": [e["ref"] for e in t["evidence"]]})
        sections.append({"key": "issues", "title": "Outstanding issues", "items": issues})
        adoption = []
        if isinstance(f.get("active_user_pct"), (int, float)) and f["active_user_pct"] < 50:
            adoption.append(item(f"Only {f['active_user_pct']:g}% of licensed users are active.", "active_user_pct"))
        if isinstance(f.get("feature_adoption_pct"), (int, float)) and f["feature_adoption_pct"] < 40:
            adoption.append(item(f"Feature adoption is {f['feature_adoption_pct']:g}%.", "feature_adoption_pct"))
        if isinstance(f.get("usage_trend_pct"), (int, float)) and f["usage_trend_pct"] <= -10:
            adoption.append(item(f"Usage fell {abs(f['usage_trend_pct']):g}% on the previous period.", "usage_trend_pct"))
        sections.append({"key": "adoption", "title": "Product adoption concerns", "items": adoption})
        labels = [d["sentiment"] for d in docs]
        overall = overall_sentiment(labels)
        sent = [{"text": f"Notes read as {overall} overall ({labels.count('positive')} positive, "
                         f"{labels.count('neutral')} neutral, {labels.count('negative')} negative).",
                 "refs": [d["ref"] for d in docs]}] if overall else []
        sections.append({"key": "sentiment", "title": "Customer sentiment", "items": sent})
        outlook = []
        if "days_to_renewal" in f:
            outlook.append(item(f"The next renewal is {f['days_to_renewal']}"
                                + (f"; CRM confidence {f['renewal_confidence']}." if "renewal_confidence" in f else "."),
                                "days_to_renewal", "renewal_confidence"))
        outlook += [{"text": s["text"], "refs": s["refs"]} for s in signals if s["kind"] == "renewal"]
        sections.append({"key": "renewal", "title": "Renewal outlook", "items": outlook})
        sections.append({"key": "expansion", "title": "Expansion signals",
                         "items": [{"text": s["text"], "refs": s["refs"]} for s in signals if s["kind"] == "expansion"]})
        return sections

    @staticmethod
    def _actions(req, f, ref, docs, topics) -> list[dict]:
        out = []
        tkeys = {t["key"]: t for t in topics}

        def add(key, text, why, *keys, extra_refs=()):
            refs = [ref[k] for k in keys if k in ref] + list(extra_refs)
            if refs:
                out.append({"key": key, "text": text, "why": why, "refs": refs})

        if f.get("health_status") in ("At Risk", "Critical"):
            add("risk_review", "Hold a risk review with the account team",
                f"Health is {f['health_status']}.", "health_status")
        if f.get("escalations_open") or f.get("open_high_urgent"):
            add("support_review", "Review open escalations and urgent tickets with Support",
                "Serious support issues are open.", "escalations_open", "open_high_urgent")
        if f.get("days_to_renewal") in ("within 90 days", "overdue", "in 90 to 180 days"):
            add("renewal_plan", "Start renewal planning", f"The renewal is {f['days_to_renewal']}.", "days_to_renewal")
        if (isinstance(f.get("active_user_pct"), (int, float)) and f["active_user_pct"] < 50) or \
                (isinstance(f.get("feature_adoption_pct"), (int, float)) and f["feature_adoption_pct"] < 40):
            add("adoption_session", "Plan an adoption session on underused features",
                "Active users or feature adoption are low.", "active_user_pct", "feature_adoption_pct")
        if f.get("exec_sponsor") is False:
            add("find_sponsor", "Identify an executive sponsor", "No executive sponsor is recorded.", "exec_sponsor")
        elif "exec_sponsor" in f and f["exec_sponsor"] is None:
            add("map_stakeholders", "Record the key stakeholders (executive sponsor, champion)",
                "No relationship roles are recorded in the CSP.", "exec_sponsor")
        last = f.get("days_since_last_touch")
        if last is None or (isinstance(last, (int, float)) and last > 30):
            add("check_in", "Schedule a check-in with the customer",
                "No CS activity in the last 30 days." if last is not None else "No CS activity is recorded.",
                "days_since_last_touch", "activity_count")
        neg = [d for d in docs if d["sentiment"] == "negative"]
        if neg:
            add("follow_up_concerns", "Follow up on the concerns raised in recent notes",
                _n(len(neg), "recent note reads", "recent notes read") + " as negative.",
                extra_refs=[d["ref"] for d in neg])
        if "expansion_interest" in tkeys:
            add("qualify_expansion", "Qualify the expansion interest (CSQLs arrive in guide Phase 7)",
                "Expansion interest was mentioned.", extra_refs=[e["ref"] for e in tkeys["expansion_interest"]["evidence"]])
        if "renewal_objection" in tkeys:
            add("address_objections", "Address the renewal objections before the renewal conversation",
                "Renewal objections were mentioned.", extra_refs=[e["ref"] for e in tkeys["renewal_objection"]["evidence"]])
        return out


def provider_for(name: str | None) -> Provider | None:
    """The configured provider (`AI_PROVIDER`). Only the built-in one exists until OI-06 approves another."""
    name = (name or "local").lower()
    if name == "off":
        return None
    if name == "local":
        return LocalRulesProvider()
    raise ValueError(f"Unknown AI provider {name!r}: only 'local' and 'off' are approved (OI-06)")
