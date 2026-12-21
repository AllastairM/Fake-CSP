"""Health model administration (PRD 7.1): models, drafts, published versions, assignment.

A model has one editable draft and any number of published versions. Publishing validates the
draft and stores it as the next version in `health_model_versions`, which is never changed
afterwards; scores name the version they used, so a change never rewrites history (PRD 7.1).
Which accounts a model scores (`assignment`, `priority`, `is_default`) is model-level and takes
effect at once; every change is audited and queues recalculation.

Only `health_model` writers (CS Ops) change models; CS leaders and managers can read them.

V2 Phase 7, Health Score Studio (CSP-D-159, CSP-D-160):

* Which accounts a model scores (scope, priority, default) is part of the draft and goes live only on publication,
  like the rules, so a template or a scope change never touches a live score before it is simulated and published.
* Publishing runs a simulation of the draft against the live models first (`health_simulation`) and keeps it with the
  version; rolling back publishes an earlier version's content as a new version, so history only grows.
* Models are changed in the tenant's home region only. Every published version and model-level change is queued in
  `health_publications`, and `config_studio.fanout` copies it, insert-only, to the tenant's other regions.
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
from .health_engine import (
    KEY_RE,
    MAX_CATEGORIES,
    MAX_CRITERIA,
    MAX_RULES,
    MISSING_DATA,
    OPS_BY_TYPE,
    SCOPE_FIELDS,
    spec_hash,
    validate,
)
from .health_signals import CATEGORIES, SIGNALS

ASSIGNMENT_FIELDS = {"lifecycle_stages": "Lifecycle stage", "industries": "Industry", "regions": "Region",
                     "product_ids": "Product", "employee_bands": "Company size"}
MODEL_STATUSES = ("draft", "active", "retired")
# What other regions receive of a model (never its draft, which stays in the home region)
HEADER = ("name", "description", "status", "priority", "is_default", "assignment", "current_version",
          "current_version_id", "created_at", "created_by", "synthetic")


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
        "scope": {f: [] for f in SCOPE_FIELDS}, "priority": 100, "is_default": False,
    }


def placement(spec: dict, model: dict) -> tuple[dict, int, bool]:
    """(scope, priority, is_default) a spec puts live. A spec from before V2 Phase 7 has none: the model keeps its."""
    if "scope" in spec:
        return ({f: list((spec.get("scope") or {}).get(f) or []) for f in ASSIGNMENT_FIELDS},
                int(spec.get("priority") or 100), bool(spec.get("is_default")))
    a = model.get("assignment") or {}
    return ({f: list(a.get(f) or []) for f in ASSIGNMENT_FIELDS}, int(model.get("priority") or 100),
            bool(model.get("is_default")))


def filled(spec: dict, model: dict) -> dict:
    """The spec with its placement spelled out (the model's own for a spec from before V2 Phase 7)."""
    scope, priority, is_default = placement(spec, model)
    return {**spec, "scope": scope, "priority": priority, "is_default": is_default}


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
              "regions": record.get("region"), "employee_bands": record.get("employee_band")}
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

def _guard(db: Database, user: CurrentUser | None, model_id: str | None = None) -> None:
    if user is not None:
        require(db, user, "health_model", "write", model_id)
    require_home(db)


def is_home(db: Database) -> bool:
    from .surveys import is_home as home
    return home(db)


def require_home(db: Database) -> None:
    if not is_home(db):
        home = (db.meta.find_one({"_id": "tenant"}) or {}).get("home_region")
        raise Invalid(f"Health models are changed in the tenant's home region ({home}). This region scores with the "
                      "versions published there.")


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
           now: datetime | None = None, template: str | None = None) -> dict:
    """A new model in draft. It starts from the PRD's model, a template or a copy of another model's draft; nothing is
    live until it is published."""
    _guard(db, user)
    name = _clean_name(name)
    if db.health_models.find_one({"name": name}):
        raise Invalid("A health model with that name already exists.")
    spec = default_spec()
    if template:
        from .health_templates import build
        try:
            spec = build(template)
        except LookupError:
            raise Invalid("Choose a template from the list.") from None
    elif copy_from:
        src = _model_or_404(db, copy_from)
        spec = {**filled(copy.deepcopy(src["draft"]), src), "is_default": False}
    now = now or utcnow()
    doc = {"_id": new_id("hmd"), "name": name, "description": (description or "").strip()[:500], "status": "draft",
           "priority": 100, "is_default": False, "assignment": {f: [] for f in ASSIGNMENT_FIELDS},
           "draft": spec, "draft_updated_at": now, "draft_updated_by": getattr(user, "id", None),
           "current_version": 0, "current_version_id": None, "rev": 0, "created_at": now,
           "created_by": getattr(user, "id", None)}
    db.health_models.insert_one(doc)
    audit(db, user, "health_model_created", "health_model", doc["_id"],
          detail={"name": name, "copy_from": copy_from, "template": template})
    return doc


def apply_template(db: Database, user: CurrentUser, model_id: str, key: str) -> None:
    """Replace the draft's categories and settings with a template's. The draft keeps its own scope: a template
    changes how the model scores, not which accounts it scores. The live version is untouched."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    from .health_templates import build
    try:
        spec = build(key)
    except LookupError:
        raise Invalid("Choose a template from the list.") from None
    scope, priority, is_default = placement(m["draft"], m)
    _save_draft(db, user, m, {**spec, "scope": scope, "priority": priority, "is_default": is_default},
                "template_applied", {"template": key})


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
    _save_draft(db, user, m, filled(copy.deepcopy(v["spec"]), m), "draft_discarded", {"back_to": v["version"]})


def draft_changed(db: Database, model: dict) -> bool:
    v = version(db, model["_id"], model["current_version"]) if model.get("current_version") else None
    return v is None or filled(v["spec"], model) != filled(model["draft"], model)


def live_versions(db: Database) -> dict[str, int]:
    """Which version of each model is live: what a simulation was run against."""
    return {m["_id"]: m["current_version"] for m in active_models(db)}


def record_publication(db: Database, model_id: str, version_id: str | None, now: datetime) -> None:
    """Queue the model's header (and a new version) for the tenant's other regions (`fanout.deliver_health`)."""
    m = get(db, model_id)
    if m is None or not m.get("current_version"):
        return  # nothing published: other regions have nothing to score with
    db.health_publications.insert_one({
        "_id": new_id("hpub"), "model_id": model_id, "seq": int(m.get("rev") or 0), "version_id": version_id,
        "header": {k: copy.deepcopy(m.get(k)) for k in HEADER}, "created_at": now, "delivered": {}, "failed": {},
        "done": False, "attempts": 0})


def _bump(db: Database, model_id: str, sets: dict, now: datetime, version_id: str | None = None) -> None:
    db.health_models.update_one({"_id": model_id}, {"$set": sets, "$inc": {"rev": 1}})
    record_publication(db, model_id, version_id, now)


def publish(db: Database, user: CurrentUser | None, model_id: str, note: str = "", now: datetime | None = None,
            simulation_id: str | None = None) -> dict:
    """Validate the draft, simulate it against the live models (or use the simulation of exactly this draft that
    `simulation_id` names) and store it as the next immutable version."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    if m.get("current_version") and not draft_changed(db, m):
        raise Invalid("The draft is the same as the published version.")
    return _publish_spec(db, user, m, copy.deepcopy(filled(m["draft"], m)), note, now or utcnow(), simulation_id)


def rollback(db: Database, user: CurrentUser, model_id: str, number, note: str = "",
             now: datetime | None = None) -> dict:
    """Publish an earlier version's content again, as a new version: history only grows (PRD 5.3, 7.1)."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    old = version(db, model_id, _int(number, "Version", 1, 100000))
    if old is None:
        raise LookupError("No such version.")
    if old["version"] == m.get("current_version"):
        raise Invalid(f"Version {old['version']} is already the live version.")
    spec = filled(copy.deepcopy(old["spec"]), m)
    v = _publish_spec(db, user, m, spec, (note or "").strip() or f"Rolled back to version {old['version']}",
                      now or utcnow(), None, rolled_back_from=old["version"])
    db.health_models.update_one({"_id": model_id}, {"$set": {"draft": copy.deepcopy(spec), "draft_updated_at": now
                                                             or utcnow(), "draft_updated_by": user.id}})
    return v


def _publish_spec(db: Database, user: CurrentUser | None, m: dict, spec: dict, note: str, now: datetime,
                  simulation_id: str | None, rolled_back_from: int | None = None) -> dict:
    model_id = m["_id"]
    errors = validate(spec, SIGNALS)
    if errors:
        raise Invalid("This draft cannot be published yet: " + " ".join(errors))
    scope, priority, is_default = placement(spec, m)
    if m.get("is_default") and not is_default and m["status"] == "active":
        raise Invalid("This is the default model. Publish another model as the default first.")
    if is_default and m["status"] == "retired":
        raise Invalid("A retired model cannot be the default.")
    sim = None
    if user is not None:  # the seeded starter model has nothing to compare with
        from . import health_simulation
        sim = health_simulation.for_publish(db, user, m, spec, simulation_id, now)
    number = int(m.get("current_version") or 0) + 1
    doc = {"_id": new_id("hmv"), "model_id": model_id, "version": number, "spec": spec,
           "hash": spec_hash(spec), "note": (note or "").strip()[:300], "published_at": now,
           "published_by": getattr(user, "id", None), "simulation_id": sim["_id"] if sim else None,
           "rolled_back_from": rolled_back_from}
    db.health_model_versions.insert_one(doc)
    if sim:
        db.health_simulations.update_one({"_id": sim["_id"]}, {"$set": {"published_version": number}})
    if is_default:  # exactly one default model
        for other in db.health_models.find({"_id": {"$ne": model_id}, "is_default": True}):
            _bump(db, other["_id"], {"is_default": False,
                                     "draft": {**filled(other["draft"], other), "is_default": False}}, now)
            audit(db, user, "health_model_default_moved", "health_model", other["_id"], detail={"to": model_id})
    status = "active" if m["status"] == "draft" else m["status"]
    _bump(db, model_id, {"current_version": number, "current_version_id": doc["_id"], "status": status,
                         "assignment": scope, "priority": priority, "is_default": is_default}, now, doc["_id"])
    audit(db, user, "health_model_published", "health_model", model_id,
          detail={"version": number, "rolled_back_from": rolled_back_from, "simulation_id": doc["simulation_id"]})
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
    _bump(db, model_id, {"status": status}, utcnow())
    audit(db, user, "health_model_status", "health_model", model_id, changes={"status": {"from": m["status"],
                                                                                         "to": status}})
    from .health import enqueue_all
    enqueue_all(db, f"model {m['name']} {status}")


def set_assignment(db: Database, user: CurrentUser, model_id: str, priority, is_default: bool,
                   assignment: dict[str, list[str]]) -> None:
    """Which accounts the model scores (PRD 7.1), saved in the draft: it goes live when the draft is simulated and
    published (CSP-D-160). Exactly one default model may exist."""
    _guard(db, user, model_id)
    m = _model_or_404(db, model_id)
    clean = {f: sorted({v.strip() for v in (assignment.get(f) or []) if v and v.strip()})[:50]
             for f in ASSIGNMENT_FIELDS}
    if is_default and any(clean.values()):
        raise Invalid("The default model scores every account no other model matches; leave its scope empty.")
    if not is_default and not any(clean.values()):
        raise Invalid("Choose at least one lifecycle stage, industry, region, product or company size, or make this "
                      "the default.")
    if is_default and m["status"] == "retired":
        raise Invalid("A retired model cannot be the default.")
    pr = _int(priority, "Priority", 1, 999)
    spec = {**copy.deepcopy(m["draft"]), "scope": clean, "priority": pr, "is_default": bool(is_default)}
    _save_draft(db, user, m, spec, "scope", {"priority": pr, "is_default": bool(is_default), "scope": clean})


def ensure_default(db: Database) -> None:
    """Seed the PRD's suggested model as version 1, once (idempotent), in the home region; other regions receive it
    by fan-out."""
    if db.health_models.count_documents({}) or not is_home(db):
        return
    m = create(db, None, "Standard health model",
               "PRD 7.2 suggested categories and weights. Change them freely; publish to apply.")
    spec = {**m["draft"], "is_default": True, "priority": 999}
    db.health_models.update_one({"_id": m["_id"]}, {"$set": {"draft": spec, "synthetic": True}})
    publish(db, None, m["_id"], "Initial version from the PRD's suggested model")


def key_ok(key: str) -> bool:
    return bool(KEY_RE.match(key or ""))
