"""Health model simulation (V2 Phase 7, PRD 5.3; CSP-D-162).

A simulation scores every account the change can touch twice, at one fixed moment: once with the live models and
once with the proposal (a model's draft, or an earlier version being rolled back to, put in place of that model's
live version). Both runs read the same inputs, through the same engine, so the difference is the model change and
nothing else, and the same database, proposal and moment always give the same rows and the same digest.

It stores nothing in the score history. The result (counts and the accounts whose model, score or status would
change, as account ids and CSP scores only) is kept in `health_simulations` in the home region, and the version
published from it names it, so a reviewer can see what the change did when it went live. A simulation covers the
accounts of the region it runs in: account data never leaves its region (CSP-D-112).
"""
from __future__ import annotations

from datetime import datetime

from pymongo.database import Database

from ..audit import audit
from ..db import new_id, utcnow
from ..integration import cache
from ..integration.cache import CACHE
from ..security import CurrentUser, Forbidden, can
from . import Invalid
from .health_engine import STATUS_RANK, evaluate, spec_hash, validate
from .health_signals import SIGNALS, collect, unavailable

MAX_ROWS = 500  # changed accounts kept with a simulation; the counts cover all of them


def _side(model: dict | None, version: int | None, result: dict | None) -> dict:
    if model is None or result is None:
        return {"model_id": None, "model_name": None, "version": None, "scored": False, "score": None, "status": None}
    return {"model_id": model["_id"], "model_name": model["name"], "version": version, "scored": result["scored"],
            "score": result["score"], "status": result["status"]}


def _kinds(a: dict, b: dict) -> list[str]:
    out = []
    if a["model_id"] != b["model_id"]:
        out.append("model")
    if a["scored"] and not b["scored"]:
        out.append("unscored")
    elif b["scored"] and not a["scored"]:
        out.append("scored")
    if a["status"] != b["status"] and a["scored"] and b["scored"]:
        out.append("status")
    if a["score"] != b["score"] and a["scored"] and b["scored"]:
        out.append("score")
    return out


def compute(db: Database, model: dict, spec: dict, now: datetime) -> dict:
    """The simulation itself: no writes, no clock. `spec` replaces `model`'s live version (with its scope)."""
    from .health import ELIGIBLE, _last_inputs, _products, latest
    from .health_models import active_models, filled, model_for, placement, version
    spec = filled(spec, model)
    errors = validate(spec, SIGNALS)
    if errors:
        raise Invalid("This draft cannot be simulated yet: " + " ".join(errors))
    live = active_models(db)
    specs = {m["_id"]: (version(db, m["_id"], m["current_version"]) or {}).get("spec") for m in live}
    scope, priority, is_default = placement(spec, model)
    target = {**model, "assignment": scope, "priority": priority, "is_default": is_default,
              "status": "active" if model["status"] in ("draft", "active") else model["status"],
              "current_version": int(model.get("current_version") or 0) + 1}
    proposed = [({**m, "is_default": False} if is_default else m) for m in live if m["_id"] != model["_id"]]
    if target["status"] == "active":
        proposed.append(target)
    proposed.sort(key=lambda m: (bool(m.get("is_default")), m.get("priority", 100), m["name"]))
    gone = frozenset(unavailable(db))
    rows, total = [], 0
    for acc in db[CACHE["account"]].find(ELIGIBLE).sort("_id", 1):
        total += 1
        aid, record = acc["_id"], acc["record"]
        products = _products(db, aid)
        cur_m, new_m = model_for(db, record, products, live), model_for(db, record, products, proposed)
        if model["_id"] not in ((cur_m or {}).get("_id"), (new_m or {}).get("_id")):
            continue  # neither side uses the model being changed: nothing can move
        inputs, last = collect(db, acc, now), _last_inputs(latest(db, aid))
        a = evaluate(specs[cur_m["_id"]], inputs, now, SIGNALS, last, gone) if cur_m else None
        b = evaluate(spec if new_m is target else specs[new_m["_id"]], inputs, now, SIGNALS, last, gone) \
            if new_m else None
        before = _side(cur_m, cur_m and cur_m["current_version"], a)
        after = _side(new_m, new_m and new_m["current_version"], b)
        kinds = _kinds(before, after)
        change = after["score"] - before["score"] if before["scored"] and after["scored"] else None
        rows.append({"account_id": aid, "before": before, "after": after, "kinds": kinds, "change": change})
    changed = [r for r in rows if r["kinds"]]
    counts = {
        "accounts": total, "affected": len(rows), "changed": len(changed),
        "scored_before": sum(1 for r in rows if r["before"]["model_id"] == model["_id"]),
        "scored_after": sum(1 for r in rows if r["after"]["model_id"] == model["_id"]),
        "status_changed": sum(1 for r in changed if "status" in r["kinds"]),
        "worse": sum(1 for r in changed if "status" in r["kinds"]
                     and STATUS_RANK[r["after"]["status"]] > STATUS_RANK[r["before"]["status"]]),
        "better": sum(1 for r in changed if "status" in r["kinds"]
                      and STATUS_RANK[r["after"]["status"]] < STATUS_RANK[r["before"]["status"]]),
        "score_up": sum(1 for r in changed if (r["change"] or 0) > 0),
        "score_down": sum(1 for r in changed if (r["change"] or 0) < 0),
        "moved": sum(1 for r in changed if "model" in r["kinds"]),
        "unscored": sum(1 for r in changed if "unscored" in r["kinds"]),
        "newly_scored": sum(1 for r in changed if "scored" in r["kinds"]),
    }
    changed.sort(key=lambda r: ("status" not in r["kinds"], -abs(r["change"] or 0), r["account_id"]))
    sh = spec_hash(spec)
    return {"model_id": model["_id"], "spec_hash": sh, "live": {m["_id"]: m["current_version"] for m in live},
            "as_of": now, "counts": counts, "rows": changed, "unavailable": sorted(gone),
            "digest": spec_hash({"spec": sh, "as_of": now.isoformat(), "rows": rows})}


def run(db: Database, user: CurrentUser, model_id: str, spec: dict | None = None, now: datetime | None = None,
        label: str = "draft") -> dict:
    """Simulate a model's draft (or `spec`) and keep the result."""
    from .health_models import _guard, _model_or_404
    _guard(db, user, model_id)
    model = _model_or_404(db, model_id)
    return _store(db, user, model, compute(db, model, spec if spec is not None else model["draft"],
                                           now or utcnow()), label)


def _store(db: Database, user: CurrentUser, model: dict, result: dict, label: str) -> dict:
    doc = {"_id": new_id("hsim"), **result, "rows": result["rows"][:MAX_ROWS], "rows_total": len(result["rows"]),
           "label": label, "ran_at": utcnow(), "ran_by": user.id, "published_version": None}
    db.health_simulations.insert_one(doc)
    audit(db, user, "health_model_simulated", "health_model", model["_id"],
          detail={"simulation_id": doc["_id"], "changed": result["counts"]["changed"], "label": label})
    return doc


def for_publish(db: Database, user: CurrentUser, model: dict, spec: dict, simulation_id: str | None,
                now: datetime) -> dict:
    """The simulation a publication rests on: the one named, if it simulated exactly this content against the models
    live now; otherwise a new one, run here (CSP-D-162)."""
    if simulation_id:
        sim = db.health_simulations.find_one({"_id": simulation_id, "model_id": model["_id"]})
        if sim is None:
            raise LookupError("No such simulation.")
        from .health_models import live_versions
        if sim["spec_hash"] != spec_hash(spec) or sim["live"] != live_versions(db):
            raise Invalid("The draft or the live models changed after that simulation. Simulate again, then publish.")
        if sim.get("published_version"):
            raise Invalid(f"That simulation was already published as version {sim['published_version']}.")
        return sim
    return _store(db, user, model, compute(db, model, spec, now), "publication")


def get(db: Database, sim_id: str) -> dict | None:
    return db.health_simulations.find_one({"_id": sim_id})


def recent(db: Database, model_id: str, limit: int = 10) -> list[dict]:
    return list(db.health_simulations.find({"model_id": model_id}, {"rows": 0}).sort("ran_at", -1).limit(limit))


def visible_rows(db: Database, user: CurrentUser, grant, sim: dict) -> list[dict]:
    """The changed accounts the person's CRM grant shows, with their names from the CRM cache."""
    if not can(user, "health_model"):
        raise Forbidden("You cannot see health models.")
    out = []
    for r in sim.get("rows") or []:
        if not grant.sees(r["account_id"]):
            continue
        acc = cache.get(db, "account", r["account_id"])
        out.append({**r, "name": ((acc or {}).get("record") or {}).get("display_name") or r["account_id"]})
    return out
