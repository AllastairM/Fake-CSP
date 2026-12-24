"""V2 Phase 7: Health Score Studio. The signal catalogue, rules as data, scope in the draft, templates, simulation
against the live models, publishing from a simulation, rollback, history that keeps its model version, home-region
authoring with fan-out, migration step 8 and the pages. Runs on mongomock with the fake CRM."""
from __future__ import annotations

import copy
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from csp.config_studio import fanout
from csp.db import utcnow
from csp.security import CurrentUser, Forbidden
from csp.services import Invalid, health, health_models, health_signals, health_simulation, health_templates
from csp.services.health_engine import Input, evaluate, spec_hash, validate, warnings
from csp.services.health_signals import SIGNALS

from .conftest import csrf_of, make_tenant

OPS, LEADER, CSM = "csu_ops1", "csu_vpcx", "csu_csm1"
NOVAGEN = "acc_00001"   # At Risk 49 on the fixture's data
SUPPORT = {"support_csat_90d", "open_tickets", "open_high_urgent", "escalations_open", "sla_breaches_90d",
           "resolution_hours_90d"}


@pytest.fixture
def app(app_factory):
    return app_factory()


def _login(app, uid):
    c = TestClient(app)
    assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False).status_code == 303
    return c


def _post(c, path, **data):
    return c.post(path, data={"csrf_token": csrf_of(c, "/health"), **data}, follow_redirects=False)


def _default(db):
    return next(m for m in health_models.models(db) if m["is_default"])


def _settings(db, user, model_id, **th):
    spec = health_models.get(db, model_id)["draft"]
    health_models.update_settings(db, user, model_id, {
        "missing_data": spec["missing_data"], "last_known_max_days": spec["last_known_max_days"],
        "stale_after_days": spec["stale_after_days"], "min_coverage_pct": spec["min_coverage_pct"],
        **{f"threshold_{k}": v for k, v in {**spec["thresholds"], **th}.items()}})


def _stricter(db, user, model_id):
    _settings(db, user, model_id, Healthy=90, Monitor=75, **{"At Risk": 55})


# ---- the signal catalogue -------------------------------------------------------------------------------------

def test_every_signal_names_its_source_class_and_freshness(app, db):
    for key, sig in SIGNALS.items():
        assert sig.source in health_signals.SOURCES and sig.freshness_days >= 1, key
        assert health_signals.data_class(sig)
        if sig.field_class == "COMMERCIAL":
            assert health_signals.data_class(sig) == "COMMERCIAL"
    # the fixture's CRM has no support summaries: exactly those inputs are unavailable
    assert health_signals.unavailable(db) == SUPPORT
    avail = health_signals.availability(db)
    assert not avail["crm:support_summary"]["available"] and avail["crm:usage_summary"]["accounts"] > 0
    assert avail["csp:activities"]["available"]  # a CSP source is never unavailable, only empty


def test_unavailable_inputs_are_left_out_not_scored_zero():
    spec = health_models.default_spec()
    spec["missing_data"] = "score_as_zero"
    now = utcnow()
    inputs = {"active_user_pct": Input(70, now, "crm:usage_summary"), "feature_adoption_pct": Input(70, now, "x"),
              "usage_trend_pct": Input(10, now, "x"), "days_since_last_touch": Input(10, now, "x"),
              "meetings_90d": Input(3, now, "x"), "exec_sponsor_engaged": Input(True, now, "x"),
              "support_csat_90d": Input(4.8, now, "x"), "weak_relationships": Input(0, now, "x"),
              "renewal_confidence": Input("High", now, "x"), "billing_status": Input("Current", now, "x"),
              "renewal_change_pct": Input(5, now, "x")}
    gone = frozenset(SUPPORT)
    r = evaluate(spec, inputs, now, SIGNALS, None, gone)
    support = next(c for c in r["categories"] if c["key"] == "support")
    assert support["score"] is None and {k["problem"] for k in support["criteria"]} == {"unavailable"}
    assert r["coverage_pct"] == 100 and r["score"] == 100  # neither zero nor a gap in coverage
    zeroed = evaluate(spec, inputs, now, SIGNALS)  # the same inputs, merely missing: scored 0 in this mode
    assert zeroed["score"] < 100 and next(c for c in zeroed["categories"] if c["key"] == "support")["score"] == 0
    assert evaluate(spec, inputs, now, SIGNALS, None, gone) == r  # deterministic


# ---- rules are data, never code -------------------------------------------------------------------------------

def _bad(mutate):
    spec = health_models.default_spec()
    mutate(spec)
    return validate(spec, SIGNALS)


@pytest.mark.parametrize("mutate", [
    lambda s: s.update(expression="__import__('os').system('x')"),
    lambda s: s.update(**{"$where": "this.score > 1"}),
    lambda s: s["categories"][0].update(code="lambda a: 100"),
    lambda s: s["categories"][0]["criteria"][0].update(query={"$gt": 1}),
    lambda s: s["categories"][0]["criteria"][0]["rules"][0].update(op="$where"),
    lambda s: s["categories"][0]["criteria"][0]["rules"][0].update(op="eval"),
    lambda s: s["categories"][0]["criteria"][0]["rules"][0].update(value={"$gt": 0}),
    lambda s: s["categories"][0]["criteria"][0]["rules"][0].update(value=[["nested"]]),
    lambda s: s["categories"][0]["criteria"][0]["rules"][0].update(fn="len"),
    lambda s: s["categories"][0]["criteria"][0].update(signal={"$ne": None}),
    lambda s: s["thresholds"].update(Excellent=95),
    lambda s: s.update(scope={"lifecycle_stages": [{"$in": ["x"]}]}),
    lambda s: s.update(scope={"where": ["x"]}),
    lambda s: s.update(missing_data={"$exists": True}),
])
def test_anything_but_plain_rules_is_refused(mutate):
    assert _bad(mutate)


def test_weights_thresholds_and_references_are_checked():
    assert any("total 100" in e for e in _bad(lambda s: s["categories"][0].update(weight=31)))
    assert any("Thresholds" in e for e in _bad(lambda s: s["thresholds"].update(Monitor=85)))
    assert any("choose an input" in e for e in _bad(
        lambda s: s["categories"][0]["criteria"][0].update(signal="credit_score")))
    assert any("choose from" in e for e in _bad(
        lambda s: s["categories"][4]["criteria"][0]["rules"][0].update(value="Excellent")))
    assert any("default model" in e for e in _bad(lambda s: s.update(is_default=True,
                                                                     scope={"industries": ["Finance"]})))
    assert validate(health_models.default_spec(), SIGNALS) == []


def test_warnings_flag_dead_rules_late_data_and_an_empty_scope():
    spec = health_models.default_spec()
    spec["categories"][0]["criteria"][0]["rules"] = [{"op": "gte", "value": 20, "value2": None, "score": 50},
                                                     {"op": "gte", "value": 60, "value2": None, "score": 100}]
    spec["stale_after_days"] = 3
    w = warnings(spec, SIGNALS, frozenset(SUPPORT))
    assert any("rule 2 can never apply" in x for x in w)
    assert any("refreshes about every 7 days" in x for x in w)  # renewal inputs
    assert any("does not provide" in x for x in w)
    assert any("scores no accounts" in x for x in w)
    assert validate(spec, SIGNALS) == []  # warnings never stop publishing


def test_a_published_spec_that_is_not_plain_rules_never_goes_live(app, db, user):
    ops = user(OPS)
    m = _default(db)
    bad = copy.deepcopy(m["draft"])
    bad["categories"][0]["criteria"][0]["rules"][0]["value"] = {"$where": "sleep(1000)"}
    db.health_models.update_one({"_id": m["_id"]}, {"$set": {"draft": bad}})  # as if stored by other means
    with pytest.raises(Invalid, match="values must be numbers"):
        health_models.publish(db, ops, m["_id"])
    with pytest.raises(Invalid):
        health_simulation.run(db, ops, m["_id"])
    assert health_models.get(db, m["_id"])["current_version"] == 1


# ---- templates and scope --------------------------------------------------------------------------------------

def test_templates_are_valid_and_change_nothing_live(app, db, user):
    ops = user(OPS)
    for key in health_templates.TEMPLATES:
        assert validate(health_templates.build(key), SIGNALS) == [], key
    before = {d["_id"]: (d["score"], d["model_version"]) for d in db.health_current.find()}
    m = health_models.create(db, ops, "Onboarding accounts", template="onboarding")
    assert m["status"] == "draft" and m["current_version"] == 0 and m["draft"]["scope"]["lifecycle_stages"] == [
        "Onboarding"]
    d = _default(db)
    health_models.apply_template(db, ops, d["_id"], "adoption_led")
    d = health_models.get(db, d["_id"])
    assert d["draft"]["is_default"] and d["draft"]["priority"] == 999  # the template keeps the model's scope
    assert health_models.draft_changed(db, d) and d["current_version"] == 1
    health.process_queue(db, app.state.crm)
    assert {d["_id"]: (d["score"], d["model_version"]) for d in db.health_current.find()} == before
    with pytest.raises(Invalid, match="template"):
        health_models.apply_template(db, ops, d["_id"], "no_such_template")


def test_scope_is_published_with_the_rules(app, db, user):
    ops = user(OPS)
    big = health_models.create(db, ops, "Large companies", copy_from=_default(db)["_id"])
    assert not big["draft"]["is_default"]  # a copy of the default is not a second default
    health_models.set_assignment(db, ops, big["_id"], 20, False, {"employee_bands": ["5000+"]})
    assert health_models.get(db, big["_id"])["assignment"]["employee_bands"] == []  # not live yet
    health_models.publish(db, ops, big["_id"], "Enterprise")
    health.process_queue(db, app.state.crm)
    bands = {d["_id"]: d["record"].get("employee_band") for d in db.crm_accounts.find()}
    by_model = {c["_id"]: c["model_name"] for c in db.health_current.find()}
    assert by_model and all((by_model[a] == "Large companies") == (bands[a] == "5000+") for a in by_model)
    assert any(v == "Large companies" for v in by_model.values())


# ---- simulation -----------------------------------------------------------------------------------------------

def test_simulation_is_deterministic_stores_no_scores_and_predicts_the_publication(app, db, user):
    ops = user(OPS)
    m = _default(db)
    _stricter(db, ops, m["_id"])
    m = health_models.get(db, m["_id"])
    now = utcnow()
    scores = list(db.health_scores.find())
    a = health_simulation.compute(db, m, m["draft"], now)
    b = health_simulation.compute(db, m, copy.deepcopy(m["draft"]), now)
    assert a == b and a["digest"] == b["digest"]
    assert list(db.health_scores.find()) == scores  # nothing stored in the history
    assert a["counts"]["status_changed"] > 0 and a["counts"]["worse"] == a["counts"]["status_changed"]
    nov = next(r for r in a["rows"] if r["account_id"] == NOVAGEN)
    assert (nov["before"]["status"], nov["after"]["status"], nov["change"]) == ("At Risk", "Critical", 0)
    assert health_simulation.compute(db, m, m["draft"], now + timedelta(seconds=1))["digest"] != a["digest"]
    sim = health_simulation.run(db, ops, m["_id"], now=now)
    assert sim["digest"] == a["digest"] and sim["rows_total"] == len(a["rows"])
    v = health_models.publish(db, ops, m["_id"], "Stricter", simulation_id=sim["_id"])
    assert v["simulation_id"] == sim["_id"] and health_simulation.get(db, sim["_id"])["published_version"] == 2
    for r in a["rows"]:  # scoring for real at the same moment gives what the simulation said
        cur = health.score_account(db, None, r["account_id"], "scheduled", now=now)
        assert (cur["score"], cur["status"], cur["model_version"]) == (
            r["after"]["score"], r["after"]["status"], r["after"]["version"])


def test_publishing_rests_on_a_simulation_of_exactly_what_goes_live(app, db, user):
    ops = user(OPS)
    m = _default(db)
    _stricter(db, ops, m["_id"])
    sim = health_simulation.run(db, ops, m["_id"])
    _settings(db, ops, m["_id"], Healthy=85)  # the draft moves on
    with pytest.raises(Invalid, match="changed after that simulation"):
        health_models.publish(db, ops, m["_id"], simulation_id=sim["_id"])
    other = health_models.create(db, ops, "Finance", copy_from=m["_id"])
    health_models.set_assignment(db, ops, other["_id"], 10, False, {"industries": ["Finance"]})
    sim2 = health_simulation.run(db, ops, m["_id"])
    health_models.publish(db, ops, other["_id"])  # the live models move on
    with pytest.raises(Invalid, match="changed after that simulation"):
        health_models.publish(db, ops, m["_id"], simulation_id=sim2["_id"])
    v = health_models.publish(db, ops, m["_id"])  # without one, the publication simulates first
    assert v["simulation_id"] and db.health_simulations.find_one({"_id": v["simulation_id"]})["label"] == "publication"
    assert health_models.version(db, other["_id"], 1)["simulation_id"]


# ---- versions, rollback and history ---------------------------------------------------------------------------

def test_rollback_adds_a_version_and_history_keeps_its_model_version(app, db, user):
    ops = user(OPS)
    m = _default(db)
    history = {d["_id"]: d for d in db.health_scores.find()}
    v1 = health_models.version(db, m["_id"], 1)
    _stricter(db, ops, m["_id"])
    health_models.publish(db, ops, m["_id"], "Stricter")
    health.process_queue(db, app.state.crm)
    assert db.health_current.find_one({"_id": NOVAGEN})["status"] == "Critical"
    v2 = health_models.version(db, m["_id"], 2)
    with pytest.raises(Invalid, match="already the live version"):
        health_models.rollback(db, ops, m["_id"], 2)
    v3 = health_models.rollback(db, ops, m["_id"], 1, "Too strict")
    assert (v3["version"], v3["rolled_back_from"], v3["spec"]) == (3, 1, v1["spec"])
    assert v3["note"] == "Too strict" and v3["simulation_id"]
    model = health_models.get(db, m["_id"])
    assert model["current_version"] == 3 and model["current_version_id"] == v3["_id"]
    assert not health_models.draft_changed(db, model)
    health.process_queue(db, app.state.crm)
    cur = db.health_current.find_one({"_id": NOVAGEN})
    assert (cur["status"], cur["model_version"], cur["model_version_id"]) == ("At Risk", 3, v3["_id"])
    # nothing published earlier and no stored score was rewritten
    assert health_models.version(db, m["_id"], 1) == v1 and health_models.version(db, m["_id"], 2) == v2
    for _id, doc in history.items():
        assert db.health_scores.find_one({"_id": _id}) == doc
    assert {d["model_version"] for d in db.health_scores.find({"account_id": NOVAGEN})} == {1, 2, 3}


def test_a_stored_score_replays_to_the_same_result(app, db, user):
    ops = user(OPS)
    m = _default(db)
    _stricter(db, ops, m["_id"])
    health_models.publish(db, ops, m["_id"])
    health.process_queue(db, app.state.crm)
    docs = list(db.health_scores.find())
    assert {d["model_version"] for d in docs} == {1, 2}
    for d in docs:
        r = health.replay(db, d)
        assert (r["score"], r["status"], r["coverage_pct"]) == (d["score"], d["status"], d["coverage_pct"]), d["_id"]
        assert [c["score"] for c in r["categories"]] == [c["score"] for c in d["category_scores"]]


# ---- permissions and tenants ----------------------------------------------------------------------------------

def test_only_full_access_roles_simulate_publish_and_roll_back(app, db, user):
    m = _default(db)
    for uid in (CSM,):  # CS leaders and managers may since CSP-D-170
        with pytest.raises(Forbidden):
            health_simulation.run(db, user(uid), m["_id"])
        with pytest.raises(Forbidden):
            health_models.rollback(db, user(uid), m["_id"], 1)
        with pytest.raises(Forbidden):
            health_models.apply_template(db, user(uid), m["_id"], "standard")
    sim = health_simulation.run(db, user(OPS), m["_id"])
    assert health_simulation.run(db, user(LEADER), m["_id"])
    vp, sam = _login(app, LEADER), _login(app, CSM)
    page = vp.get(f"/health/models/{m['_id']}/simulations/{sim['_id']}")
    assert page.status_code == 200
    assert vp.get("/health/signals").status_code == 200
    assert _post(sam, f"/health/models/{m['_id']}/simulate").status_code == 403
    assert _post(sam, f"/health/models/{m['_id']}/rollback", version="1").status_code == 403
    assert sam.get("/health/signals").status_code == 403
    assert sam.get(f"/health/models/{m['_id']}/simulations/{sim['_id']}").status_code == 403


def test_a_simulation_from_another_tenant_is_not_found(app, db, platform, user):
    labs = make_tenant(platform, "Labs Co")
    lm = _default(labs)
    lops = CurrentUser.from_doc(labs.users.find_one({"_id": OPS}))
    labs_sim = health_simulation.run(labs, lops, lm["_id"])
    c = _login(app, OPS)
    m = _default(db)
    assert c.get(f"/health/models/{m['_id']}/simulations/{labs_sim['_id']}").status_code == 404
    assert c.get(f"/health/models/{lm['_id']}/simulations/{labs_sim['_id']}").status_code == 404
    assert db.health_simulations.count_documents({}) == 0


# ---- regions --------------------------------------------------------------------------------------------------

@pytest.fixture
def two_regions(platform):
    from csp import seed
    from csp.tenancy import dev
    from csp.tenancy.provisioning import provision
    t = provision(platform, "Two Region Health", regions=["us-east-1", "eu-west-1"], home_region="us-east-1",
                  crm={"mode": "fake", "fixture": "default"}, synthetic=True, starter=False)
    home = platform.context_for_background(t["_id"]).db
    seed.run(home, force=True)
    dev.seed_members(platform, t["_id"], home)
    eu = platform.provider.replica_database(platform.control.tenant(t["_id"]), "eu-west-1")
    return t["_id"], home, eu


def _ops():
    return CurrentUser(id=OPS, name="Ops", email="tessa.wright@example.com", role="cs_ops")


def test_models_change_in_the_home_region_and_reach_every_region(platform, two_regions):
    tid, home, eu = two_regions
    health_models.ensure_default(eu)
    assert eu.health_models.count_documents({}) == 0  # the starter model is made in the home region only
    # a model the region made itself before V2 Phase 7, with the same name as the home region's
    eu.health_models.insert_one({**copy.deepcopy(_default(home)), "_id": "hmd_regional1", "replica": False})
    m = _default(home)
    out = fanout.deliver_health(platform, tid)
    assert out == {"delivered": 1, "pending": 0, "failed": 0}
    copy_ = eu.health_models.find_one({"_id": m["_id"]})
    assert copy_["replica"] and copy_["is_default"] and copy_["current_version_id"] == m["current_version_id"]
    assert eu.health_model_versions.find_one({"_id": m["current_version_id"]}) == \
        home.health_model_versions.find_one({"_id": m["current_version_id"]})
    old = eu.health_models.find_one({"_id": "hmd_regional1"})
    assert old["status"] == "retired" and not old["is_default"] and "(regional" in old["name"]
    assert fanout.deliver_health(platform, tid) == {"delivered": 0, "pending": 0, "failed": 0}
    for change in (lambda: health_models.publish(eu, _ops(), m["_id"]),
                   lambda: health_models.create(eu, _ops(), "EU only"),
                   lambda: health_simulation.run(eu, _ops(), m["_id"]),
                   lambda: health_models.rollback(eu, _ops(), m["_id"], 1)):
        with pytest.raises(Invalid, match="home region"):
            change()
    _stricter(home, _ops(), m["_id"])
    health_models.publish(home, _ops(), m["_id"], "Stricter")
    assert fanout.health_pending(home, m["_id"])
    assert fanout.deliver_health(platform, tid)["delivered"] == 1
    assert eu.health_models.find_one({"_id": m["_id"]})["current_version"] == 2
    assert eu.health_model_versions.count_documents({"model_id": m["_id"]}) == 2


def test_a_region_refuses_a_version_that_is_not_plain_rules(platform, two_regions):
    tid, home, eu = two_regions
    m = _default(home)
    home.health_model_versions.update_one({"_id": m["current_version_id"]},
                                          {"$set": {"spec.categories.0.criteria.0.rules.0.op": "$where"}})
    out = fanout.deliver_health(platform, tid)
    assert out["failed"] == 1 and out["pending"] == 1
    assert eu.health_model_versions.count_documents({}) == 0 and eu.health_models.count_documents({}) == 0
    assert home.health_publications.find_one({"model_id": m["_id"]})["failed"]["eu-west-1"]["error"] == \
        "ReplicaConflict"


# ---- migration step 8 -----------------------------------------------------------------------------------------

def test_step_8_moves_the_scope_into_the_draft_and_leaves_history_alone(db):
    from csp.db import migrations
    m = _default(db)
    db.health_models.update_one({"_id": m["_id"]}, {
        "$unset": {"draft.scope": "", "draft.priority": "", "draft.is_default": "", "rev": "",
                   "current_version_id": "", "assignment.employee_bands": ""}})
    versions = list(db.health_model_versions.find())
    scores = list(db.health_scores.find())
    db.schema_migrations.delete_one({"_id": 8})
    assert migrations.migrate(db) == [8]
    after = health_models.get(db, m["_id"])
    assert after["draft"]["scope"]["employee_bands"] == [] and after["draft"]["is_default"] is True
    assert after["draft"]["priority"] == 999 and after["rev"] == 0
    assert after["current_version_id"] == health_models.version(db, m["_id"], 1)["_id"]
    assert not health_models.draft_changed(db, after)
    assert list(db.health_model_versions.find()) == versions and list(db.health_scores.find()) == scores
    assert migrations.migrate(db) == []


def test_a_version_from_before_phase_7_keeps_the_models_scope(app, db, user):
    """Rolling back to a version stored without a scope keeps what the model scores now."""
    ops = user(OPS)
    fin = health_models.create(db, ops, "Finance", copy_from=_default(db)["_id"])
    health_models.set_assignment(db, ops, fin["_id"], 10, False, {"industries": ["Finance"]})
    v1 = health_models.publish(db, ops, fin["_id"])
    for k in ("scope", "priority", "is_default"):
        db.health_model_versions.update_one({"_id": v1["_id"]}, {"$unset": {f"spec.{k}": ""}})
    _stricter(db, ops, fin["_id"])
    health_models.publish(db, ops, fin["_id"])
    v3 = health_models.rollback(db, ops, fin["_id"], 1)
    assert v3["spec"]["scope"]["industries"] == ["Finance"]
    assert health_models.get(db, fin["_id"])["assignment"]["industries"] == ["Finance"]


# ---- pages ----------------------------------------------------------------------------------------------------

def test_studio_pages(app, db):
    ops = _login(app, OPS)
    m = _default(db)
    page = ops.get("/health/models").text
    assert "Signal catalogue" in page and "Onboarding: Early adoption" in page
    cat = ops.get("/health/signals").text
    assert "Unavailable" in cat and "Open escalations" in cat and "Standard health model" in cat
    assert _post(ops, f"/health/models/{m['_id']}/settings", missing_data="exclude_and_reweight",
                 last_known_max_days="30", stale_after_days="7", min_coverage_pct="40", threshold_Healthy="90",
                 threshold_Monitor="75", **{"threshold_At Risk": "55"}).status_code == 303
    page = ops.get(f"/health/models/{m['_id']}").text
    assert "Simulate the draft" in page and "Worth a second look" in page  # support inputs are unavailable
    r = _post(ops, f"/health/models/{m['_id']}/simulate")
    assert r.status_code == 303 and "/simulations/" in r.headers["location"]
    sim_page = ops.get(r.headers["location"]).text
    assert "Publish version 2" in sim_page and "Novagen Biosciences" in sim_page and "Critical" in sim_page
    sim_id = r.headers["location"].rsplit("/", 1)[1]
    assert _post(ops, f"/health/models/{m['_id']}/publish", simulation_id=sim_id).status_code == 303
    assert health_models.get(db, m["_id"])["current_version"] == 2
    assert "Published as version 2" in ops.get(r.headers["location"]).text
    vpage = ops.get(f"/health/models/{m['_id']}/versions/1").text
    assert "Roll back to version 1" in vpage and "Simulate rolling back" in vpage
    r = _post(ops, f"/health/models/{m['_id']}/simulate", version="1")
    assert r.status_code == 303 and "Publish version" not in ops.get(r.headers["location"]).text
    assert _post(ops, f"/health/models/{m['_id']}/rollback", version="1", note="Back").status_code == 303
    assert health_models.version(db, m["_id"], 3)["rolled_back_from"] == 1
    assert _post(ops, "/health/models", name="Onboarding", start="template:onboarding").status_code == 303
    new = db.health_models.find_one({"name": "Onboarding"})
    assert new["draft"]["scope"]["lifecycle_stages"] == ["Onboarding"] and new["current_version"] == 0
    assert _post(ops, f"/health/models/{new['_id']}/template", template="relationship_led").status_code == 303
    assert spec_hash(health_models.get(db, new["_id"])["draft"]) != spec_hash(new["draft"])
