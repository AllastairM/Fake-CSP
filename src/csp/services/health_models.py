"""Health model administration (PRD 7.1): models, drafts, published versions, assignment.

A model has one editable draft and any number of published versions. Publishing validates the
draft and stores it as the next version in `health_model_versions`, which is never changed
afterwards; scores name the version they used, so a change never rewrites history (PRD 7.1).
Which accounts a model scores (`assignment`, `priority`, `is_default`) is model-level and takes
effect at once; every change is audited and queues recalculation.

Only `health_model` writers (CS Ops) change models; CS leaders and managers can read them.
"""
from __future__ import annotations

import copy
import re
from datetime import datetime

from pymongo.database import Database

from ..audit import audit
from ..db import new_id, utcnow
from ..security import CurrentUser, require
from . import Invalid
from .health_engine import KEY_RE, MAX_CATEGORIES, MAX_CRITERIA, MAX_RULES, MISSING_DATA, OPS_BY_TYPE, validate
from .health_signals import CATEGORIES, SIGNALS

ASSIGNMENT_FIELDS = {"lifecycle_stages": "Lifecycle stage", "industries": "Industry", "regions": "Region",
                     "product_ids": "Product"}
MODEL_STATUSES = ("draft", "active", "retired")


def _rule(op, value, score, value2=None) -> dict:
    return {"op": op, "value": value, "value2": value2, "score": score}


def _crit(key, signal, weight, rules, else_score, critical=False, name=None) -> dict:
    return {"key": key, "name": name or SIGNALS[signal].label, "signal": signal, "weight": weight,
            "critical": critical, "rules": rules, "else_score": else_score}


def default_spec() -> dict:
    """PRD 7.2 categories and weights and PRD 7.4 thresholds: starting defaults, not fixed values."""
    return {
        "categories": [
            {"key": "adoption", "name": CATEGORIES["adoption"], "weight": 30, "active": True, "criteria": [
                _crit("active_users", "active_user_pct", 3, [_rule("gte", 60, 100), _rule("gte", 40, 75),
                                                             _rule("gte", 20, 45)], 15, critical=True),
                _crit("features", "feature_adoption_pct", 2, [_rule("gte", 60, 100), _rule("gte", 35, 70),
                                                              _rule("gte", 15, 40)], 15),
                _crit("trend", "usage_trend_pct", 1, [_rule("gte", 5, 100), _rule("gte", -5, 70),
                                                      _rule("gte", -20, 35)], 10),
            ]},
            {"key": "engagement", "name": CATEGORIES["engagement"], "weight": 20, "active": True, "criteria": [
                _crit("last_touch", "days_since_last_touch", 2, [_rule("lte", 30, 100), _rule("lte", 60, 70),
                                                                 _rule("lte", 90, 40)], 10),
                _crit("meetings", "meetings_90d", 1, [_rule("gte", 3, 100), _rule("gte", 1, 70)], 30),
                _crit("sponsor", "exec_sponsor_engaged", 1, [_rule("is_true", None, 100)], 40),
            ]},
            {"key": "sentiment", "name": CATEGORIES["sentiment"], "weight": 20, "active": True, "criteria": [
                _crit("csat", "support_csat_90d", 2, [_rule("gte", 4.5, 100), _rule("gte", 4, 80),
                                                      _rule("gte", 3, 50)], 20),
                _crit("relationships", "weak_relationships", 1, [_rule("eq", 0, 100), _rule("eq", 1, 60)], 25),
            ]},
            {"key": "support", "name": CATEGORIES["support"], "weight": 15, "active": True, "criteria": [
                _crit("escalations", "escalations_open", 2, [_rule("eq", 0, 100), _rule("eq", 1, 50)], 10),
                _crit("severe", "open_high_urgent", 2, [_rule("eq", 0, 100), _rule("lte", 2, 60)], 20),
                _crit("sla", "sla_breaches_90d", 1, [_rule("eq", 0, 100), _rule("lte", 2, 60)], 25),
            ]},
            {"key": "commercial", "name": CATEGORIES["commercial"], "weight": 15, "active": True, "criteria": [
                _crit("confidence", "renewal_confidence", 2, [_rule("eq", "High", 100), _rule("eq", "Medium", 60),
                                                              _rule("eq", "Low", 20)], 50),
                _crit("billing", "billing_status", 1, [_rule("eq", "Current", 100), _rule("eq", "Overdue", 40)], 10),
                _crit("expansion", "renewal_change_pct", 1, [_rule("gt", 0, 100), _rule("gte", -5, 70)], 30),
            ]},
        ],
        "thresholds": {"Healthy": 80, "Monitor": 60, "At Risk": 40},
        "missing_data": "exclude_and_reweight", "last_known_max_days": 30, "stale_after_days": 7,
        "min_coverage_pct": 40,
    }


# ---- reading ------------------------------------------------------------------------------------

def models(db: Database) -> list[dict]:
    return list(db.health_models.find().sort([("status", 1), ("priority", 1), ("name", 1)]))


def get(db: Database, model_id: str) -> dict | None:
    return db.health_models.find_one({"_id": model_id})


def versions(db: Database, model_id: str) -> list[dict]:
    return list(db.health_model_versions.find({"model_id": model_id}).sort("version", -1))


def version(db: Database, model_id: str, number: int) -> dict | None:
    return db.health_model_versions.find_one({"model_id": model_id, "version": number})


def active_models(db: Database) -> list[dict]:
    """Active models in matching order: by priority, the default model last."""
    rows = list(db.health_models.find({"status": "active", "current_version": {"$gt": 0}}))
    return sorted(rows, key=lambda m: (bool(m.get("is_default")), m.get("priority", 100), m["name"]))


def matches_account(model: dict, record: dict, product_ids: set[str]) -> bool:
    a = model.get("assignment") or {}
    if model.get("is_default") and not any(a.get(f) for f in ASSIGNMENT_FIELDS):
        return True
    checks = {"lifecycle_stages": record.get("lifecycle_stage"), "industries": record.get("industry"),
              "regions": record.get("region")}
    if not any(a.get(f) for f in ASSIGNMENT_FIELDS):
        return False  # a non-default model with no assignment scores nothing
    for field, value in checks.items():
        if a.get(field) and value not in a[field]:
            return False
    return not (a.get("product_ids") and not (set(a["product_ids"]) & product_ids))


def model_for(db: Database, record: dict, product_ids: set[str], active: list[dict] | None = None) -> dict | None:
    """The first active model whose assignment matches the account, else the default model."""
    rows = active if active is not None else active_models(db)
    for m in rows:
        if not m.get("is_default") and matches_account(m, record, product_ids):
            return m
    return next((m for m in rows if m.get("is_default")), None)


# ---- writing ------------------------------------------------------------------------------------

def _guard(db: Database, user: CurrentUser, model_id: str | None = None) -> None:
    require(db, user, "health_model", "write", model_id)


def _model_or_404(db: Database, model_id: str) -> dict:
    m = get(db, model_id)
    if not m:
        raise LookupError("No such health model.")
    return m


def _clean_name(name: str, label: str = "Name", limit: int = 80) -> str:
    name = (name or "").strip()
    if not name or len(name) > limit:
        raise Invalid(f"{label} must be 1 to {limit} characters.")
    return name


def create(db: Database, user: CurrentUser | None, name: str, description: str = "", copy_from: str | None = None,
           now: datetime | None = None) -> dict:
    if user is not None:
        _guard(db, user)
    name = _clean_name(name)
    if db.health_models.find_one({"name": name}):
        raise Invalid("A health model with that name already exists.")
    spec = default_spec()
    if copy_from:
        src = _model_or_404(db, copy_from)
        spec = copy.deepcopy(src["draft"])
    now = now or utcnow()
    doc = {"_id": new_id("hmd"), "name": name, "description": (description or "").strip()[:500], "status": "draft",
           "priority": 100, "is_default": False, "assignment": {f: [] for f in ASSIGNMENT_FIELDS},
           "draft": spec, "draft_updated_at": now, "draft_updated_by": getattr(user, "id", None),
           "current_version": 0, "created_at": now, "created_by": getattr(user, "id", None)}
    db.health_models.insert_one(doc)
    audit(db, user, "health_model_created", "health_model", doc["_id"], detail={"name": name, "copy_from": copy_from})
    return doc


def _save_draft(db: Database, user: CurrentUser, model: dict, spec: dict, action: str, detail: dict) -> None:
    db.health_models.update_one({"_id": model["_id"]}, {"$set": {
        "draft": spec, "draft_updated_at": utcnow(), "draft_updated_by": user.id}})
    audit(db, user, "health_model_draft_changed", "health_model", model["_id"], detail={"change": action, **detail})


def _int(value, label: str, lo: int, hi: int) -> int:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        raise Invalid(f"{label} must be a whole number.") from None
    if not lo <= n <= hi:
        raise Invalid(f"{label} must be from {lo} to {hi}.")
    return n


def _key_from(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:30] or "item"
    if not base[0].isalpha():
        base = "k_" + base
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


def update_settings(db: Database, user: CurrentUser, model_id: str, form: dict) -> None:
    """Model-level settings in the draft: thresholds and data treatment."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    spec = copy.deepcopy(m["draft"])
    if form.get("missing_data") not in MISSING_DATA:
        raise Invalid("Choose how missing data is treated.")
    spec["missing_data"] = form["missing_data"]
    spec["last_known_max_days"] = _int(form.get("last_known_max_days"), "Last known value age", 1, 365)
    spec["stale_after_days"] = _int(form.get("stale_after_days"), "Stale after", 1, 365)
    spec["min_coverage_pct"] = _int(form.get("min_coverage_pct"), "Minimum data coverage", 0, 100)
    spec["thresholds"] = {s: _int(form.get(f"threshold_{s}"), f"{s} threshold", 1, 100)
                          for s in ("Healthy", "Monitor", "At Risk")}
    _save_draft(db, user, m, spec, "settings", {"thresholds": spec["thresholds"], "missing_data": spec["missing_data"]})


def add_category(db: Database, user: CurrentUser, model_id: str, name: str, weight) -> str:
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    spec = copy.deepcopy(m["draft"])
    if len(spec["categories"]) >= MAX_CATEGORIES:
        raise Invalid(f"A model can have at most {MAX_CATEGORIES} categories.")
    name = _clean_name(name, "Category name", 60)
    key = _key_from(name, {c["key"] for c in spec["categories"]})
    spec["categories"].append({"key": key, "name": name, "weight": _int(weight, "Weight", 1, 100), "active": True,
                               "criteria": []})
    _save_draft(db, user, m, spec, "category_added", {"category": key})
    return key


def update_category(db: Database, user: CurrentUser, model_id: str, key: str, action: str, name: str = "",
                    weight=None) -> None:
    """action: save (rename and weight), deactivate, activate, delete."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    spec = copy.deepcopy(m["draft"])
    cat = next((c for c in spec["categories"] if c["key"] == key), None)
    if cat is None:
        raise LookupError("No such category.")
    if action == "save":
        cat["name"] = _clean_name(name, "Category name", 60)
        cat["weight"] = _int(weight, "Weight", 1, 100)
    elif action in ("deactivate", "activate"):
        cat["active"] = action == "activate"
    elif action == "delete":
        spec["categories"] = [c for c in spec["categories"] if c["key"] != key]
    else:
        raise Invalid("Unknown change.")
    _save_draft(db, user, m, spec, f"category_{action}", {"category": key})


def _parse_rules(signal_key: str, rows: list[dict]) -> list[dict]:
    sig = SIGNALS[signal_key]
    rules = []
    for i, r in enumerate(rows, 1):
        op = (r.get("op") or "").strip()
        if not op:
            continue
        if op not in OPS_BY_TYPE[sig.type]:
            raise Invalid(f"Rule {i}: that comparison does not apply to {sig.label}.")
        score = _int(r.get("score"), f"Rule {i} score", 0, 100)
        value = value2 = None
        if sig.type == "number":
            try:
                value = float(str(r.get("value")).strip())
                if op == "between":
                    value2 = float(str(r.get("value2")).strip())
            except (TypeError, ValueError):
                raise Invalid(f"Rule {i}: enter a number.") from None
            value = int(value) if value == int(value) else value
            if value2 is not None:
                value2 = int(value2) if value2 == int(value2) else value2
        elif sig.type == "choice":
            raw = [v.strip() for v in str(r.get("value") or "").split(",") if v.strip()]
            bad = [v for v in raw if v not in sig.options]
            if not raw or bad:
                raise Invalid(f"Rule {i}: choose from {', '.join(sig.options)}.")
            value = raw if op == "in" else raw[0]
        rules.append(_rule(op, value, score, value2))
    if not rules:
        raise Invalid("Add at least one rule.")
    if len(rules) > MAX_RULES:
        raise Invalid(f"At most {MAX_RULES} rules.")
    return rules


def save_criterion(db: Database, user: CurrentUser, model_id: str, category_key: str, form: dict,
                   criterion_key: str | None = None) -> str:
    """Add (criterion_key None) or replace a criterion. `form` has signal, name, weight, else_score,
    critical and rules (a list of {op, value, value2, score})."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    spec = copy.deepcopy(m["draft"])
    cat = next((c for c in spec["categories"] if c["key"] == category_key), None)
    if cat is None:
        raise LookupError("No such category.")
    signal = form.get("signal")
    if signal not in SIGNALS:
        raise Invalid("Choose an input from the list.")
    crit = {"name": (form.get("name") or "").strip()[:60] or SIGNALS[signal].label, "signal": signal,
            "weight": _int(form.get("weight"), "Weight", 1, 100),
            "else_score": _int(form.get("else_score"), "Score when no rule matches", 0, 100),
            "critical": bool(form.get("critical")), "rules": _parse_rules(signal, form.get("rules") or [])}
    if criterion_key is None:
        if len(cat["criteria"]) >= MAX_CRITERIA:
            raise Invalid(f"A category can have at most {MAX_CRITERIA} criteria.")
        crit["key"] = _key_from(crit["name"], {k["key"] for k in cat["criteria"]})
        cat["criteria"].append(crit)
        action = "criterion_added"
    else:
        idx = next((i for i, k in enumerate(cat["criteria"]) if k["key"] == criterion_key), None)
        if idx is None:
            raise LookupError("No such criterion.")
        crit["key"] = criterion_key
        cat["criteria"][idx] = crit
        action = "criterion_changed"
    _save_draft(db, user, m, spec, action, {"category": category_key, "criterion": crit["key"], "signal": signal})
    return crit["key"]


def delete_criterion(db: Database, user: CurrentUser, model_id: str, category_key: str, criterion_key: str) -> None:
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    spec = copy.deepcopy(m["draft"])
    cat = next((c for c in spec["categories"] if c["key"] == category_key), None)
    if cat is None or not any(k["key"] == criterion_key for k in cat["criteria"]):
        raise LookupError("No such criterion.")
    cat["criteria"] = [k for k in cat["criteria"] if k["key"] != criterion_key]
    _save_draft(db, user, m, spec, "criterion_deleted", {"category": category_key, "criterion": criterion_key})


def discard_draft(db: Database, user: CurrentUser, model_id: str) -> None:
    """Reset the draft to the current published version."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    v = version(db, model_id, m["current_version"])
    if not v:
        raise Invalid("Nothing is published yet, so there is nothing to go back to.")
    _save_draft(db, user, m, copy.deepcopy(v["spec"]), "draft_discarded", {"back_to": v["version"]})


def draft_changed(db: Database, model: dict) -> bool:
    v = version(db, model["_id"], model["current_version"]) if model.get("current_version") else None
    return v is None or v["spec"] != model["draft"]


def publish(db: Database, user: CurrentUser | None, model_id: str, note: str = "", now: datetime | None = None) -> dict:
    """Validate the draft and store it as the next immutable version."""
    if user is not None:
        _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    errors = validate(m["draft"], SIGNALS)
    if errors:
        raise Invalid("This draft cannot be published yet: " + " ".join(errors))
    if m.get("current_version") and not draft_changed(db, m):
        raise Invalid("The draft is the same as the published version.")
    now = now or utcnow()
    number = int(m.get("current_version") or 0) + 1
    doc = {"_id": new_id("hmv"), "model_id": model_id, "version": number, "spec": copy.deepcopy(m["draft"]),
           "note": (note or "").strip()[:300], "published_at": now, "published_by": getattr(user, "id", None)}
    db.health_model_versions.insert_one(doc)
    status = "active" if m["status"] == "draft" else m["status"]
    db.health_models.update_one({"_id": model_id}, {"$set": {"current_version": number, "status": status}})
    audit(db, user, "health_model_published", "health_model", model_id, detail={"version": number})
    from .health import enqueue_all
    enqueue_all(db, f"model {m['name']} v{number} published")
    return doc


def set_status(db: Database, user: CurrentUser, model_id: str, status: str) -> None:
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    if status not in ("active", "retired"):
        raise Invalid("Unknown status.")
    if status == "active" and not m.get("current_version"):
        raise Invalid("Publish a version before activating this model.")
    if status == "retired" and m.get("is_default"):
        raise Invalid("Make another model the default before retiring this one.")
    db.health_models.update_one({"_id": model_id}, {"$set": {"status": status}})
    audit(db, user, "health_model_status", "health_model", model_id, changes={"status": {"from": m["status"],
                                                                                         "to": status}})
    from .health import enqueue_all
    enqueue_all(db, f"model {m['name']} {status}")


def set_assignment(db: Database, user: CurrentUser, model_id: str, priority, is_default: bool,
                   assignment: dict[str, list[str]]) -> None:
    """Which accounts the model scores (PRD 7.1). Exactly one default model may exist."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    clean = {f: sorted({v.strip() for v in (assignment.get(f) or []) if v and v.strip()})[:50]
             for f in ASSIGNMENT_FIELDS}
    if is_default and any(clean.values()):
        raise Invalid("The default model scores every account no other model matches; leave its assignment empty.")
    if not is_default and not any(clean.values()):
        raise Invalid("Choose at least one lifecycle stage, industry, region or product, or make this the default.")
    if is_default and m["status"] == "retired":
        raise Invalid("A retired model cannot be the default.")
    pr = _int(priority, "Priority", 1, 999)
    if is_default:
        db.health_models.update_many({"_id": {"$ne": model_id}, "is_default": True}, {"$set": {"is_default": False}})
    db.health_models.update_one({"_id": model_id}, {"$set": {"priority": pr, "is_default": bool(is_default),
                                                             "assignment": clean}})
    audit(db, user, "health_model_assignment", "health_model", model_id,
          detail={"priority": pr, "is_default": bool(is_default), "assignment": clean})
    from .health import enqueue_all
    enqueue_all(db, f"model {m['name']} assignment changed")


def ensure_default(db: Database) -> None:
    """Seed the PRD's suggested model as version 1, once (idempotent)."""
    if db.health_models.count_documents({}):
        return
    m = create(db, None, "Standard health model",
               "PRD 7.2 suggested categories and weights. Change them freely; publish to apply.")
    db.health_models.update_one({"_id": m["_id"]}, {"$set": {"is_default": True, "priority": 999, "synthetic": True}})
    publish(db, None, m["_id"], "Initial version from the PRD's suggested model")


def key_ok(key: str) -> bool:
    return bool(KEY_RE.match(key or ""))
