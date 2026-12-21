"""Health Scores module (guide Phase 5): portfolio health, model administration, alerts.

Reading needs `health` (every role). Models are read by leaders and managers and changed by CS Ops
(`health_model`); alert rules are changed by CS leaders and CS Ops (`health_alert`). Account-level
recalculation and overrides are in `customer_routes`-style account routes below and check the
record-level rule in the service. Every page shows only accounts the person's CRM grant shows.

V2 Phase 7 (Health Score Studio): the signal catalogue, templates, simulation against the live models, publishing from
a simulation, and rollback. Models are changed in the tenant's home region only; other regions show them read-only.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from ..config_studio import fanout
from ..security import ROLES, can, require, write_scope
from ..services import health, health_alerts, health_models, health_signals, health_simulation, health_templates
from ..services.health_engine import MISSING_DATA, OPS, OPS_BY_TYPE, STATUSES, describe_rule, validate, warnings
from ..services.health_signals import CATEGORIES, SIGNALS
from .customer_routes import _account_for_write, _grant
from .deps import current_user, flash, form_data, render, tcrm, tdb, tenant

router = APIRouter()


def _list(form: dict, key: str) -> list[str]:
    v = form.get(key)
    if v is None:
        return []
    return [x for x in (v if isinstance(v, list) else [v]) if x]


# ---- portfolio health --------------------------------------------------------------------------

@router.get("/health")
async def health_home(request: Request, status: str = "", model: str = "", sort: str = "score"):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health")
    grant = _grant(request, user)
    status = status if status in STATUSES else ""
    data = health.portfolio(db, grant, status, model, sort)
    owner = health.ownership(db, tcrm(request), capability="health")
    shadow = health.shadow_compare(db, grant) if owner != "csp" and can(user, "health_model") else []
    return render(request, "health.html", user, data=data, status=status, model=model, sort=sort,
                  statuses=STATUSES, models=health_models.models(db), owner=owner, shadow=shadow[:15],
                  alerts=health_alerts.visible(db, grant, user, limit=10),
                  can_recalc_all=write_scope(user, "health_recalculate") == "all",
                  can_import=write_scope(user, "health_model") == "all",
                  legacy=db.meta.find_one({"_id": "health_legacy_import"}),
                  queued=db.health_queue.count_documents({}))


@router.post("/health/recalculate")
async def health_recalculate_all(request: Request):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_recalculate", "write")
    n = health.recalculate_all(db, user)
    flash(request, f"{n} accounts queued for recalculation. Scores update within a minute.", "success")
    return RedirectResponse("/health", status_code=303)


@router.post("/health/legacy-import")
async def health_legacy_import(request: Request):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_model", "write")
    res = health.import_legacy(db, tcrm(request), user)
    flash(request, f"Imported {res['rows']} rows of the CRM's health history.", "success")
    return RedirectResponse("/health", status_code=303)


# ---- models ------------------------------------------------------------------------------------

@router.get("/health/models")
async def models_list(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_model")
    rows = health_models.models(db)
    for m in rows:
        m["_changed"] = health_models.draft_changed(db, m)
    return render(request, "health_models.html", user, models=rows, counts=health.model_counts(db),
                  can_edit=can(user, "health_model", "write") and health_models.is_home(db),
                  templates=health_templates.TEMPLATES, home=health_models.is_home(db))


@router.post("/health/models")
async def model_create(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_model", "write")
    start = form.get("start", "") or ""
    m = health_models.create(db, user, form.get("name", ""), form.get("description", ""),
                             template=start[9:] if start.startswith("template:") else None,
                             copy_from=start[5:] if start.startswith("copy:") else form.get("copy_from") or None)
    flash(request, "Model created as a draft. Simulate and publish it to start scoring.", "success")
    return RedirectResponse(f"/health/models/{m['_id']}", status_code=303)


def _other_regions(request: Request) -> bool:
    t = request.app.state.platform.control.tenant(tenant(request).tenant_id) or {}
    return len(t.get("regions") or {}) > 1


def _model_ctx(db, model: dict) -> dict:
    spec = health_models.filled(model["draft"], model)
    errors = validate(spec, SIGNALS)
    active = [c for c in spec["categories"] if c.get("active", True)]
    rules_text = {f"{c['key']}.{k['key']}": [describe_rule(r, SIGNALS.get(k["signal"])) + f" → {r['score']}"
                                             for r in k["rules"]]
                  for c in spec["categories"] for k in c["criteria"]}
    return {"model": model, "spec": spec, "errors": errors, "weight_total": sum(c["weight"] for c in active),
            "versions": health_models.versions(db, model["_id"]), "changed": health_models.draft_changed(db, model),
            "signals": SIGNALS, "categories_hint": CATEGORIES, "ops": OPS, "ops_by_type": OPS_BY_TYPE,
            "missing_modes": MISSING_DATA, "rules_text": rules_text, "fields": health_models.ASSIGNMENT_FIELDS,
            "warnings": [] if errors else warnings(spec, SIGNALS, health_signals.unavailable(db)),
            "scope": spec["scope"]}


@router.get("/health/models/{model_id}")
async def model_detail(request: Request, model_id: str, edit: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_model")
    model = health_models.get(db, model_id)
    if not model:
        raise LookupError(model_id)
    grant = _grant(request, user)
    from ..services.customers import filter_options
    opts = filter_options(db, grant)
    products = sorted(db.crm_products.find({"deleted": False}, {"record.name": 1}), key=lambda d: d["record"]["name"]) \
        if grant.object_scope("product") != "none" else []
    opts["employee_band"] = sorted(v for v in db.crm_accounts.distinct("record.employee_band", {"deleted": False})
                                   if v)
    home = health_models.is_home(db)
    return render(request, "health_model.html", user, **_model_ctx(db, model), edit=edit,
                  can_edit=can(user, "health_model", "write") and home, home=home, options=opts, products=products,
                  scored=health.model_counts(db).get(model_id, 0), templates=health_templates.TEMPLATES,
                  simulations=health_simulation.recent(db, model_id, 5) if home else [],
                  pending=len(fanout.health_pending(db, model_id)) if home and _other_regions(request) else 0)


@router.get("/health/models/{model_id}/versions/{number}")
async def model_version(request: Request, model_id: str, number: int):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_model")
    model = health_models.get(db, model_id)
    ver = health_models.version(db, model_id, number)
    if not model or not ver:
        raise LookupError(model_id)
    ctx = _model_ctx(db, {**model, "draft": ver["spec"]})
    return render(request, "health_model_version.html", user, **ctx, version=ver,
                  can_edit=can(user, "health_model", "write") and health_models.is_home(db),
                  simulation=health_simulation.get(db, ver["simulation_id"]) if ver.get("simulation_id") else None)


@router.get("/health/models/{model_id}/preview")
async def model_preview(request: Request, model_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_model")
    model = health_models.get(db, model_id)
    if not model:
        raise LookupError(model_id)
    grant = _grant(request, user)
    ids = [i for i in request.query_params.getlist("account") if i][:25] or health.sample_accounts(db, grant, 15)
    errors = validate(model["draft"], SIGNALS)
    rows = [] if errors else health.preview(db, grant, model["draft"], ids)
    return render(request, "health_preview.html", user, model=model, rows=rows, errors=errors,
                  categories=[c for c in model["draft"]["categories"] if c.get("active", True)])


@router.post("/health/models/{model_id}/settings")
async def model_settings(request: Request, model_id: str):
    form = await form_data(request)
    user = current_user(request)
    health_models.update_settings(tdb(request), user, model_id, form)
    flash(request, "Draft settings saved.", "success")
    return RedirectResponse(f"/health/models/{model_id}", status_code=303)


@router.post("/health/models/{model_id}/categories")
async def category_add(request: Request, model_id: str):
    form = await form_data(request)
    user = current_user(request)
    health_models.add_category(tdb(request), user, model_id, form.get("name", ""), form.get("weight"))
    flash(request, "Category added to the draft. Add criteria and rebalance the weights to 100.", "success")
    return RedirectResponse(f"/health/models/{model_id}", status_code=303)


@router.post("/health/models/{model_id}/categories/{key}")
async def category_update(request: Request, model_id: str, key: str):
    form = await form_data(request)
    user = current_user(request)
    health_models.update_category(tdb(request), user, model_id, key, form.get("action", "save"), form.get("name", ""),
                                  form.get("weight"))
    flash(request, "Draft updated.", "success")
    return RedirectResponse(f"/health/models/{model_id}#cat-{key}", status_code=303)


def _criterion_form(form: dict) -> dict:
    rules = []
    for i in range(8):
        rules.append({"op": form.get(f"op_{i}", ""), "value": form.get(f"value_{i}", ""),
                      "value2": form.get(f"value2_{i}", ""), "score": form.get(f"score_{i}", "")})
    return {"signal": form.get("signal"), "name": form.get("name", ""), "weight": form.get("weight"),
            "else_score": form.get("else_score"), "critical": form.get("critical"), "rules": rules}


@router.post("/health/models/{model_id}/categories/{key}/criteria")
async def criterion_add(request: Request, model_id: str, key: str):
    form = await form_data(request)
    user = current_user(request)
    health_models.save_criterion(tdb(request), user, model_id, key, _criterion_form(form))
    flash(request, "Criterion added to the draft.", "success")
    return RedirectResponse(f"/health/models/{model_id}#cat-{key}", status_code=303)


@router.post("/health/models/{model_id}/categories/{key}/criteria/{ckey}")
async def criterion_save(request: Request, model_id: str, key: str, ckey: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    if form.get("action") == "delete":
        health_models.delete_criterion(db, user, model_id, key, ckey)
        flash(request, "Criterion removed from the draft.", "success")
    else:
        health_models.save_criterion(db, user, model_id, key, _criterion_form(form), ckey)
        flash(request, "Criterion saved in the draft.", "success")
    return RedirectResponse(f"/health/models/{model_id}#cat-{key}", status_code=303)


@router.post("/health/models/{model_id}/publish")
async def model_publish(request: Request, model_id: str):
    form = await form_data(request)
    user = current_user(request)
    v = health_models.publish(tdb(request), user, model_id, form.get("note", ""),
                              simulation_id=form.get("simulation_id") or None)
    flash(request, f"Version {v['version']} published. Accounts are being rescored with it.", "success")
    return RedirectResponse(f"/health/models/{model_id}", status_code=303)


@router.post("/health/models/{model_id}/simulate")
async def model_simulate(request: Request, model_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    spec = None
    if form.get("version"):  # simulate rolling back to an earlier version
        model = health_models.get(db, model_id)
        ver = health_models.version(db, model_id, int(form["version"])) if str(form["version"]).isdigit() else None
        if not model or not ver:
            raise LookupError(model_id)
        spec = health_models.filled(ver["spec"], model)
    sim = health_simulation.run(db, user, model_id, spec,
                                label=f"version {form['version']}" if spec is not None else "draft")
    return RedirectResponse(f"/health/models/{model_id}/simulations/{sim['_id']}", status_code=303)


@router.get("/health/models/{model_id}/simulations/{sim_id}")
async def model_simulation(request: Request, model_id: str, sim_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_model")
    model = health_models.get(db, model_id)
    sim = health_simulation.get(db, sim_id)
    if not model or not sim or sim["model_id"] != model_id:
        raise LookupError(sim_id)
    grant = _grant(request, user)
    draft_hash = health_simulation.spec_hash(health_models.filled(model["draft"], model))
    fresh = sim["live"] == health_models.live_versions(db) and not sim.get("published_version")
    return render(request, "health_simulation.html", user, model=model, sim=sim,
                  rows=health_simulation.visible_rows(db, user, grant, sim),
                  can_publish=(can(user, "health_model", "write") and health_models.is_home(db) and fresh
                               and sim["label"] == "draft" and sim["spec_hash"] == draft_hash),
                  stale=not fresh and not sim.get("published_version"),
                  draft_moved=sim["label"] == "draft" and sim["spec_hash"] != draft_hash,
                  names={u["_id"]: u["name"] for u in db.users.find({}, {"name": 1})})


@router.post("/health/models/{model_id}/rollback")
async def model_rollback(request: Request, model_id: str):
    form = await form_data(request)
    user = current_user(request)
    v = health_models.rollback(tdb(request), user, model_id, form.get("version"), form.get("note", ""))
    flash(request, f"Version {v['rolled_back_from']} published again as version {v['version']}. Accounts are being "
                   "rescored with it.", "success")
    return RedirectResponse(f"/health/models/{model_id}", status_code=303)


@router.post("/health/models/{model_id}/template")
async def model_template(request: Request, model_id: str):
    form = await form_data(request)
    health_models.apply_template(tdb(request), current_user(request), model_id, form.get("template", ""))
    flash(request, "The draft now holds the template's categories and settings. Its scope is unchanged; nothing "
                   "is live until you simulate and publish.", "success")
    return RedirectResponse(f"/health/models/{model_id}", status_code=303)


@router.get("/health/signals")
async def signal_catalog(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_model")
    avail = health_signals.availability(db)
    used: dict[str, list[str]] = {}
    for m in health_models.models(db):
        live = health_models.version(db, m["_id"], m["current_version"]) if m.get("current_version") else None
        for c in ((live or {}).get("spec") or {}).get("categories") or []:
            for k in c.get("criteria") or []:
                if c.get("active", True) and m["name"] not in used.setdefault(k["signal"], []):
                    used[k["signal"]].append(m["name"])
    rows = [{"sig": s, "data_class": health_signals.data_class(s), "category": CATEGORIES[s.category],
             "source": health_signals.SOURCES[s.source][0], "available": avail[s.source]["available"],
             "accounts": avail[s.source]["accounts"], "used_by": used.get(k, [])} for k, s in SIGNALS.items()]
    return render(request, "health_signals.html", user, rows=rows)


@router.post("/health/models/{model_id}/discard")
async def model_discard(request: Request, model_id: str):
    await form_data(request)
    health_models.discard_draft(tdb(request), current_user(request), model_id)
    flash(request, "Draft reset to the published version.", "success")
    return RedirectResponse(f"/health/models/{model_id}", status_code=303)


@router.post("/health/models/{model_id}/status")
async def model_status(request: Request, model_id: str):
    form = await form_data(request)
    health_models.set_status(tdb(request), current_user(request), model_id, form.get("status", ""))
    flash(request, "Model status changed.", "success")
    return RedirectResponse(f"/health/models/{model_id}", status_code=303)


@router.post("/health/models/{model_id}/assignment")
async def model_assignment(request: Request, model_id: str):
    form = await form_data(request)
    health_models.set_assignment(tdb(request), current_user(request), model_id, form.get("priority", "100"),
                                 bool(form.get("is_default")),
                                 {f: _list(form, f) for f in health_models.ASSIGNMENT_FIELDS})
    flash(request, "Scope saved in the draft. Simulate and publish to apply it.", "success")
    return RedirectResponse(f"/health/models/{model_id}", status_code=303)


# ---- alerts ------------------------------------------------------------------------------------

@router.get("/health/alerts")
async def alerts_page(request: Request, view: str = "mine", status: str = "open", edit: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health")
    grant = _grant(request, user)
    see_all = can(user, "health_alert")
    view = view if see_all and view == "all" else "mine"
    status = status if status in ("open", "resolved", "dismissed", "") else "open"
    return render(request, "health_alerts.html", user,
                  alerts=health_alerts.visible(db, grant, user, mine_only=view == "mine", status=status),
                  view=view, status=status, see_all=see_all, edit=edit,
                  rules=health_alerts.rules(db) if see_all else [], can_edit=can(user, "health_alert", "write"),
                  kinds=health_alerts.KINDS, recipients=health_alerts.RECIPIENTS, roles=health_alerts.ROLES,
                  role_names=ROLES, statuses=STATUSES, severities=health_alerts.SEVERITIES,
                  names={u["_id"]: u["name"] for u in db.users.find({}, {"name": 1})},
                  people=list(db.users.find({"active": True}, {"name": 1}).sort("name", 1)))


@router.post("/health/alerts/rules")
async def alert_rule_create(request: Request):
    form = await form_data(request)
    health_alerts.save_rule(tdb(request), current_user(request), _alert_form(form))
    flash(request, "Alert rule added. It applies from the next calculation.", "success")
    return RedirectResponse("/health/alerts?view=all", status_code=303)


@router.post("/health/alerts/rules/{rule_id}")
async def alert_rule_save(request: Request, rule_id: str):
    form = await form_data(request)
    db = tdb(request)
    user = current_user(request)
    if form.get("action") in ("pause", "resume"):
        health_alerts.set_active(db, user, rule_id, form["action"] == "resume")
        flash(request, "Alert rule " + ("resumed." if form["action"] == "resume" else "paused."), "success")
    else:
        health_alerts.save_rule(db, user, _alert_form(form), rule_id)
        flash(request, "Alert rule saved.", "success")
    return RedirectResponse("/health/alerts?view=all", status_code=303)


def _alert_form(form: dict) -> dict:
    return {**form, "statuses": _list(form, "statuses"), "roles": _list(form, "roles"),
            "user_ids": _list(form, "user_ids")}


@router.post("/health/alerts/{alert_id}")
async def alert_act(request: Request, alert_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health")
    grant = _grant(request, user)
    health_alerts.acknowledge(db, grant, user, alert_id, close=form.get("action") == "dismiss")
    flash(request, "Alert dismissed." if form.get("action") == "dismiss" else "Alert acknowledged.", "success")
    return RedirectResponse(form.get("back") if str(form.get("back", "")).startswith("/") else "/health/alerts",
                            status_code=303)


# ---- account actions ---------------------------------------------------------------------------

@router.post("/accounts/{account_id}/health/recalculate")
async def account_recalculate(request: Request, account_id: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_recalculate", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    cur = health.recalculate(db, tcrm(request), user, grant, account)
    flash(request, f"Recalculated: {cur['status']} {cur['score']}." if cur["scored"]
          else "Recalculated: not enough data to score.", "success")
    return RedirectResponse(f"/accounts/{account_id}?tab=health", status_code=303)


@router.post("/accounts/{account_id}/health/override")
async def account_override(request: Request, account_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "health_override", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    if form.get("action") == "clear":
        health.clear_override(db, tcrm(request), user, grant, account)
        flash(request, "Override removed; the calculated score applies again.", "success")
    else:
        health.set_override(db, tcrm(request), user, grant, account, form.get("status", ""),
                            form.get("score"), form.get("reason", ""), form.get("days", "30"))
        flash(request, "Override saved. It ends on its expiry date.", "success")
    return RedirectResponse(f"/accounts/{account_id}?tab=health", status_code=303)
