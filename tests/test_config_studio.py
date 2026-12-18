"""V2 Phase 3: the configuration lifecycle foundation, with revenue settings as the pilot (CSP-D-129..133).

Gate: the pilot cannot be published while invalid; publishing in one tenant changes no other tenant; rollback creates
a new activation, not a rewrite; every action is audited. Also: publish fan-out to every regional database,
versioned export and import packages, and the V1 settings page still working through the lifecycle."""
from __future__ import annotations

import copy
import json

import pytest
from fastapi.testclient import TestClient

from csp import seed
from csp.config_studio import fanout, lifecycle, packages, registry
from csp.config_studio.lifecycle import ConfigInvalid
from csp.db import migrations
from csp.security import CurrentUser, Forbidden
from csp.services import Invalid, expansion, revenue
from csp.tenancy import dev
from csp.tenancy.provisioning import provision

from .conftest import app_for, csrf_of, make_platform, make_tenant

KEY = "revenue_settings"
OPS, LEADER, CSM = "csu_ops1", "csu_vpcx", "csu_csm1"
FORM = {"segment_field": "region", "history_months": "6", "close_grace_days": "3", "auto_close": "1",
        "renewal_horizon_days": "120", "utilisation_signal_pct": "85", "min_estimated_arr": "5000",
        "max_close_days": "180", "min_components": "3", "required_components": ["champion"]}


def who(db, uid: str) -> CurrentUser:
    return CurrentUser.from_doc(db.users.find_one({"_id": uid}))


def tested_draft(db, form=None, uid=OPS):
    lifecycle.save_draft(db, who(db, uid), KEY, form=form or FORM)
    lifecycle.test(db, who(db, uid), KEY)


def sign_in(app, uid: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    return c


def post(c: TestClient, path: str, data=None, **kw):
    return c.post(path, data={"csrf_token": csrf_of(c, "/config/revenue_settings"), **(data or {})},
                  follow_redirects=False, **kw)


# ---- starting versions --------------------------------------------------------------------------------------------

def test_step_3_is_registered_and_creates_the_indexes(db):
    assert migrations.STEPS[2].number == 3 and migrations.STEPS[2].name == "config_lifecycle"
    assert migrations.version(db) == migrations.LATEST >= 3
    assert any(i.get("unique") for i in db.config_activations.index_information().values())


def test_the_first_read_starts_from_defaults_with_a_content_derived_id(platform, db):
    cur = lifecycle.active(db, KEY)
    assert cur["version"]["number"] == 1 and cur["version"]["source"] == "default"
    assert cur["activation"]["kind"] == "bootstrap" and cur["activation"]["seq"] == 1
    assert cur["payload"] == revenue.DEFAULT_SETTINGS
    other = make_tenant(platform, "Other Tenant")
    assert lifecycle.active(other, KEY)["version"]["_id"] == cur["version"]["_id"]  # same settings, same id
    lifecycle.active(db, KEY)
    assert db.config_versions.count_documents({}) == 1 and db.config_activations.count_documents({}) == 1


def test_v1_settings_become_the_starting_version_and_keep_their_number(db):
    v1 = {"_id": "default", **copy.deepcopy(revenue.DEFAULT_SETTINGS), "history_months": 6, "version": 3,
          "updated_at": None, "updated_by": "csu_ops1"}
    db.revenue_settings.insert_one(v1)
    s = revenue.settings(db)
    assert s["version"] == 3 and s["history_months"] == 6
    assert lifecycle.active(db, KEY)["version"]["source"] == "v1"


# ---- gate: invalid configuration cannot be published --------------------------------------------------------------

def test_an_invalid_draft_cannot_be_published(db):
    ops = who(db, OPS)
    lifecycle.save_draft(db, ops, KEY, form={**FORM, "history_months": "40", "min_components": "0"})
    res = lifecycle.validate(db, ops, KEY)
    assert not res["ok"] and {e["field"] for e in res["errors"]} == {"history_months", "qualification.min_components"}
    with pytest.raises(ConfigInvalid) as exc:
        lifecycle.test(db, ops, KEY)
    assert len(exc.value.errors) == 2
    with pytest.raises(ConfigInvalid):
        lifecycle.publish(db, ops, KEY)
    db.config_items.update_one({"_id": KEY}, {"$set": {"draft.test": {"hash": lifecycle.draft(db, KEY)["hash"]}}})
    with pytest.raises(ConfigInvalid):  # even with a forged test result: validation runs again at publish
        lifecycle.publish(db, ops, KEY)
    assert lifecycle.active(db, KEY)["version"]["number"] == 1 and db.config_versions.count_documents({}) == 1
    assert db.audit_log.count_documents({"action": "config_publish_refused", "detail.why": "invalid"}) == 2


@pytest.mark.parametrize("bad", [
    {"history_months": 3.5}, {"history_months": True}, {"segment_field": "owner_email"}, {"auto_close": "yes"},
    {"qualification": {"min_estimated_arr": 0, "max_close_days": 60, "min_components": 1,
                       "required_components": ["champion", "champion"]}},
    {"qualification": {"min_estimated_arr": 0, "max_close_days": 60, "min_components": 1, "required_components": [],
                       "expression": "__import__('os')"}},
    {"script": "drop everything"},
])
def test_payloads_outside_the_schema_are_refused(db, bad):
    payload = {**copy.deepcopy(revenue.DEFAULT_SETTINGS), **bad}
    with pytest.raises(ConfigInvalid):
        lifecycle.publish_payload(db, who(db, OPS), KEY, payload)
    assert revenue.settings(db)["version"] == 1


def test_a_draft_must_be_tested_as_it_is_now(db):
    ops = who(db, OPS)
    lifecycle.save_draft(db, ops, KEY, form=FORM)
    with pytest.raises(Invalid, match="Test the draft"):
        lifecycle.publish(db, ops, KEY)
    lifecycle.test(db, ops, KEY)
    lifecycle.save_draft(db, ops, KEY, form={**FORM, "history_months": "7"})  # changed after the test
    with pytest.raises(Invalid, match="Test the draft"):
        lifecycle.publish(db, ops, KEY)
    lifecycle.test(db, ops, KEY)
    version = lifecycle.publish(db, ops, KEY, "Quarterly review")
    assert version["number"] == 2 and revenue.settings(db)["history_months"] == 7
    assert lifecycle.draft(db, KEY) is None


def test_publishing_the_same_settings_again_is_refused(db):
    tested_draft(db, form={"segment_field": "employee_band", "history_months": "12", "close_grace_days": "5",
                           "auto_close": "1", "renewal_horizon_days": "180", "utilisation_signal_pct": "90",
                           "min_estimated_arr": "1000", "max_close_days": "365", "min_components": "4",
                           "required_components": ["identify_pain", "champion", "economic_buyer"]})
    with pytest.raises(Invalid, match="Nothing has changed"):
        lifecycle.publish(db, who(db, OPS), KEY)


# ---- versions are immutable; rollback is a new activation ----------------------------------------------------------

def test_rollback_appends_an_activation_and_rewrites_nothing(db):
    ops = who(db, OPS)
    tested_draft(db)
    v2 = lifecycle.publish(db, ops, KEY)
    before = {v["_id"]: copy.deepcopy(v) for v in db.config_versions.find()}
    v1_id = next(i for i, v in before.items() if v["number"] == 1)
    act = lifecycle.rollback(db, ops, KEY, v1_id, "Undo the review")
    assert act["seq"] == 3 and act["kind"] == "rollback" and act["version_id"] == v1_id
    assert {v["_id"]: v for v in db.config_versions.find()} == before  # no version created, changed or removed
    assert [a["seq"] for a in db.config_activations.find().sort("seq", 1)] == [1, 2, 3]
    assert revenue.settings(db)["history_months"] == 12 and revenue.settings(db)["version"] == 1
    with pytest.raises(Invalid, match="already active"):
        lifecycle.rollback(db, ops, KEY, v1_id)
    lifecycle.rollback(db, ops, KEY, v2["_id"])
    assert revenue.settings(db)["history_months"] == 6
    assert db.config_versions.count_documents({}) == 2 and db.config_activations.count_documents({}) == 4


def test_a_version_that_no_longer_validates_is_quarantined(db):
    ops = who(db, OPS)
    bad = {"_id": "cfv_badold000001", "config_id": KEY, "type": KEY, "number": 9, "schema_version": 1,
           "payload": {**copy.deepcopy(revenue.DEFAULT_SETTINGS), "history_months": 99}, "hash": "x"}
    db.config_versions.insert_one(bad)
    with pytest.raises(Invalid, match="not valid under the current rules"):
        lifecycle.rollback(db, ops, KEY, bad["_id"])
    assert db.audit_log.find_one({"action": "config_rollback_refused"})
    # an activation pointing at it (say, copied from elsewhere) is skipped, never applied
    db.config_activations.insert_one({"_id": "cfa_forced", "config_id": KEY, "seq": 50, "version_id": bad["_id"],
                                      "number": 9, "kind": "publish"})
    assert revenue.settings(db)["history_months"] == 12
    with pytest.raises(ValueError, match="newer"):  # a newer schema than the application knows is quarantined
        registry.migrate(registry.get(KEY), {}, 2)


def test_versions_compare_field_by_field(db):
    tested_draft(db)
    v2 = lifecycle.publish(db, who(db, OPS), KEY)
    v1 = db.config_versions.find_one({"number": 1})
    out = lifecycle.compare(db, KEY, v1["_id"], v2["_id"])
    labels = {c["label"] for c in out["changes"]}
    assert "History kept, in months" in labels and "MEDDPIC components always required" in labels
    with pytest.raises(LookupError):
        lifecycle.compare(db, KEY, v1["_id"], "cfv_nope")


# ---- gate: every action is audited ---------------------------------------------------------------------------------

def test_every_lifecycle_action_is_audited_with_its_actor(platform, db):
    ops = who(db, OPS)
    lifecycle.save_draft(db, ops, KEY, form=FORM)
    lifecycle.validate(db, ops, KEY)
    lifecycle.test(db, ops, KEY)
    v2 = lifecycle.publish(db, ops, KEY)
    lifecycle.rollback(db, ops, KEY, db.config_versions.find_one({"number": 1})["_id"])
    lifecycle.draft_from_version(db, ops, KEY, v2["_id"])
    lifecycle.discard_draft(db, ops, KEY)
    pkg = packages.export_package(db, ops, KEY, v2["_id"])
    packages.import_package(db, ops, KEY, json.dumps(pkg))
    with pytest.raises(Invalid):
        packages.import_package(db, ops, KEY, "not json")
    with pytest.raises(Invalid):
        lifecycle.publish(db, ops, KEY)  # imported but not tested
    entries = list(db.audit_log.find({"object": "config"}))
    assert {e["action"] for e in entries} == {
        "config_draft_saved", "config_validated", "config_tested", "config_published", "config_rolled_back",
        "config_draft_discarded", "config_exported", "config_imported", "config_import_refused",
        "config_publish_refused"}
    assert all(e["actor_id"] == OPS and e["record_id"] == KEY for e in entries)
    published = db.audit_log.find_one({"action": "config_published"})
    assert published["changes"]["history_months"] == {"from": 12, "to": 6}
    assert published["detail"]["version"] == 2


# ---- permissions -------------------------------------------------------------------------------------------------

def test_read_and_write_follow_the_types_permission(db):
    for uid in (LEADER, CSM):
        with pytest.raises(Forbidden):
            lifecycle.save_draft(db, who(db, uid), KEY, form=FORM)
        with pytest.raises(Forbidden):
            lifecycle.publish_payload(db, who(db, uid), KEY, revenue.DEFAULT_SETTINGS)
    with pytest.raises(Forbidden):
        packages.export_package(db, who(db, CSM), KEY)
    assert packages.export_package(db, who(db, LEADER), KEY)["type"] == KEY  # read is enough to export


def test_the_studio_pages_enforce_permissions(app_factory):
    app = app_factory()
    assert sign_in(app, CSM).get("/config/revenue_settings").status_code == 403
    leader = sign_in(app, LEADER)
    page = leader.get("/config/revenue_settings")
    assert page.status_code == 200 and "Active: version 1" in page.text
    assert 'action="/config/revenue_settings/draft"' not in page.text and "Roll back to this" not in page.text
    r = leader.post("/config/revenue_settings/draft", data={"csrf_token": csrf_of(leader, "/config"), **FORM},
                    follow_redirects=False)
    assert r.status_code == 403
    assert "Configuration" in leader.get("/config").text
    # V2 Phase 6: CSMs read survey templates, so they may read the survey branding (read-only); support reads no
    # configuration type at all
    assert 'href="/config"' not in sign_in(app, "csu_sup1").get("/").text


def test_the_studio_flow_through_the_pages(app_factory, db):
    app = app_factory()
    c = sign_in(app, OPS)
    assert post(c, "/config/revenue_settings/draft", {**FORM, "history_months": "40"}).status_code == 303
    post(c, "/config/revenue_settings/validate")
    page = c.get("/config/revenue_settings").text
    assert "History must be between 3 and 36." in page and 'aria-invalid="true"' in page
    post(c, "/config/revenue_settings/publish")
    assert revenue.settings(db)["version"] == 1  # refused
    post(c, "/config/revenue_settings/draft", FORM)
    post(c, "/config/revenue_settings/test")
    page = c.get("/config/revenue_settings").text
    assert "Test preview" in page and "Revenue segments" in page and "Draft CSQLs that would qualify" in page
    post(c, "/config/revenue_settings/publish", {"note": "Review"})
    assert revenue.settings(db)["version"] == 2
    v1 = db.config_versions.find_one({"config_id": KEY, "number": 1})["_id"]
    post(c, f"/config/revenue_settings/versions/{v1}/rollback", {"reason": "Back out"})
    assert revenue.settings(db)["version"] == 1
    exported = c.get(f"/config/revenue_settings/export?version={db.config_versions.find_one({'config_id': KEY, 'number': 2})['_id']}")
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    r = post(c, "/config/revenue_settings/import", files={"package": ("p.json", exported.content, "application/json")})
    assert r.status_code == 303 and lifecycle.draft(db, KEY)["source"] == "import"
    v2 = db.config_versions.find_one({"number": 2})["_id"]
    assert "compared with version" in c.get(f"/config/revenue_settings?a={v1}&b={v2}").text
    assert c.get("/config/revenue_settings?a=cfv_nope&b=cfv_nope").status_code == 404
    assert c.get("/config/no_such_type").status_code == 404


def test_the_v1_settings_page_still_saves_in_one_step(app_factory, db):
    c = sign_in(app_factory(), OPS)
    r = c.post("/revenue/settings", data={"csrf_token": csrf_of(c, "/revenue/settings"), **FORM},
               follow_redirects=False)
    assert r.status_code == 303
    s = revenue.settings(db)
    assert s["version"] == 2 and s["segment_field"] == "region" and s["updated_by"] == OPS
    assert db.audit_log.find_one({"action": "revenue_settings_changed"})["detail"]["version"] == 2
    assert db.config_versions.find_one({"number": 2})["source"] == "settings_page"
    assert "Version history, drafts, rollback and export" in c.get("/revenue/settings").text


def test_qualification_uses_the_active_version(db):
    csql = {"business_need": "Seats", "estimated_arr_usd": 2000, "expected_close_date": "2099-01-01",
            "meddpic": {}}
    assert expansion.qualification(db, csql)["rules"] == revenue.DEFAULT_SETTINGS["qualification"]
    tested_draft(db)
    lifecycle.publish(db, who(db, OPS), KEY)
    assert expansion.qualification(db, csql)["rules"]["min_estimated_arr"] == 5000


# ---- gate: publishing in one tenant changes no other tenant --------------------------------------------------------

def test_publishing_in_one_tenant_changes_no_other_tenant(platform, db, app_factory):
    other = make_tenant(platform, "Second Tenant")
    lifecycle.active(other, KEY)
    snapshot = {c: list(other[c].find()) for c in ("config_versions", "config_activations", "config_items",
                                                     "config_publications", "audit_log")}
    tested_draft(db)
    v2 = lifecycle.publish(db, who(db, OPS), KEY)
    fanout.deliver(platform, db.meta.find_one({"_id": "tenant"})["tenant_id"])
    assert {c: list(other[c].find()) for c in snapshot} == snapshot
    assert revenue.settings(other)["version"] == 1 and revenue.settings(db)["version"] == 2
    # another tenant's version id reaches nothing here: the studio answers 404
    c = sign_in(app_factory(), OPS)
    other_v1 = other.config_versions.find_one()["_id"]
    db.config_versions.delete_many({"_id": other_v1})  # the shared starting id, removed so the probe is foreign
    assert post(c, f"/config/revenue_settings/versions/{other_v1}/rollback").status_code == 404
    assert c.get(f"/config/revenue_settings/export?version={other_v1}").status_code == 404
    assert revenue.settings(db)["version"] == v2["number"]


# ---- packages ------------------------------------------------------------------------------------------------------

def test_a_package_moves_between_tenants_as_a_draft(platform, db):
    tested_draft(db)
    v2 = lifecycle.publish(db, who(db, OPS), KEY)
    pkg = packages.export_package(db, who(db, OPS), KEY, v2["_id"])
    assert set(pkg) == packages.KEYS and "tnt_" not in json.dumps(pkg) and OPS not in json.dumps(pkg)
    other = make_tenant(platform, "Importing Tenant")
    d = packages.import_package(other, who(other, OPS), KEY, json.dumps(pkg).encode())
    assert d["payload"] == v2["payload"] and d["source"] == "import" and d["source_version"] == 2
    assert revenue.settings(other)["version"] == 1  # nothing activated by an import


@pytest.mark.parametrize("change, message", [
    (lambda p: p.update(sha256="0" * 64), "checksum"),
    (lambda p: p["payload"].update(history_months=7), "checksum"),
    (lambda p: p.update(format_version=2), "not supported"),
    (lambda p: p.update(format="something-else"), "not a configuration package"),
    (lambda p: p.update(extra="x"), "does not read"),
    (lambda p: p.update(type="health_model"), "is for"),
    (lambda p: p.update(schema_version=2, sha256=packages.checksum(KEY, 2, p["payload"])), "newer"),
    (lambda p: p.update(schema_version="1"), "incomplete"),
])
def test_damaged_or_foreign_packages_are_refused(db, change, message):
    pkg = packages.export_package(db, who(db, OPS), KEY)
    change(pkg)
    with pytest.raises(Invalid, match=message):
        packages.import_package(db, who(db, OPS), KEY, json.dumps(pkg))
    assert lifecycle.draft(db, KEY) is None


def test_an_invalid_or_oversized_package_is_refused(db):
    pkg = packages.export_package(db, who(db, OPS), KEY)
    pkg["payload"]["history_months"] = 99
    pkg["sha256"] = packages.checksum(KEY, 1, pkg["payload"])
    with pytest.raises(ConfigInvalid) as exc:
        packages.import_package(db, who(db, OPS), KEY, json.dumps(pkg))
    assert exc.value.errors[0]["field"] == "history_months"
    with pytest.raises(Invalid, match="larger"):
        packages.import_package(db, who(db, OPS), KEY, "x" * (packages.MAX_BYTES + 1))
    with pytest.raises(Forbidden):
        packages.import_package(db, who(db, LEADER), KEY, json.dumps(pkg))


# ---- fan-out to every regional database (CSP-D-113) ----------------------------------------------------------------

@pytest.fixture
def two_regions(platform):
    t = provision(platform, "Two Region Co", regions=["us-east-1", "eu-west-1"], home_region="us-east-1",
                  crm={"mode": "fake", "fixture": "default"}, synthetic=True, starter=False)
    home = platform.context_for_background(t["_id"]).db
    seed.run(home, force=True)
    dev.seed_members(platform, t["_id"], home)
    eu = platform.provider.replica_database(platform.control.tenant(t["_id"]), "eu-west-1")
    return t["_id"], home, eu


def test_a_publish_reaches_every_region_with_the_same_ids(platform, two_regions):
    tid, home, eu = two_regions
    tested_draft(home)
    v2 = lifecycle.publish(home, who(home, OPS), KEY)
    assert eu.config_versions.count_documents({}) == 0
    out = fanout.deliver(platform, tid)
    assert out == {"delivered": 1, "pending": 0, "failed": 0}
    assert lifecycle.active(eu, KEY)["version"]["_id"] == v2["_id"] and revenue.settings(eu)["history_months"] == 6
    assert home.config_publications.find_one()["done"] is True
    assert fanout.check(platform, tid)[KEY]["ok"]
    assert eu.config_items.count_documents({}) == 0  # drafts stay in the home region
    fanout.deliver(platform, tid)  # nothing pending: nothing copied twice
    lifecycle.rollback(home, who(home, OPS), KEY, home.config_versions.find_one({"number": 1})["_id"])
    fanout.deliver(platform, tid)
    assert revenue.settings(eu)["version"] == 1 and eu.config_activations.count_documents({"kind": "rollback"}) == 1
    assert fanout.check(platform, tid)[KEY]["ok"]


def test_an_unreachable_region_keeps_its_version_until_a_later_pass(platform, two_regions, monkeypatch):
    from csp.integration import worker
    from csp.tenancy.provider import TenantUnavailable
    tid, home, eu = two_regions
    lifecycle.active(eu, KEY)
    real = platform.provider.replica_database

    def down(tenant, region):
        raise TenantUnavailable("region down")
    monkeypatch.setattr(platform.provider, "replica_database", down)
    tested_draft(home)
    lifecycle.publish(home, who(home, OPS), KEY)
    assert fanout.deliver(platform, tid)["failed"] == 1
    pub = home.config_publications.find_one({"done": False})
    assert pub["failed"]["eu-west-1"]["error"] == "TenantUnavailable" and pub["attempts"] == 1
    assert revenue.settings(eu)["version"] == 1 and revenue.settings(home)["version"] == 2
    monkeypatch.setattr(platform.provider, "replica_database", real)
    worker.run_due_all(platform)  # the worker pass retries it
    assert revenue.settings(eu)["version"] == 2 and not fanout.pending(home, KEY)


def test_a_conflicting_copy_in_a_region_is_reported_not_overwritten(platform, two_regions):
    tid, home, eu = two_regions
    tested_draft(home)
    v2 = lifecycle.publish(home, who(home, OPS), KEY)
    eu.config_versions.insert_one({**v2, "hash": "different", "payload": {"history_months": 3}})
    assert fanout.deliver(platform, tid)["failed"] == 1
    assert eu.config_versions.find_one({"_id": v2["_id"]})["hash"] == "different"
    assert home.config_publications.find_one({"done": False})["failed"]["eu-west-1"]["error"] == "ReplicaConflict"


def test_out_of_order_delivery_ends_on_the_latest_activation(platform, two_regions):
    tid, home, eu = two_regions
    ops = who(home, OPS)
    tested_draft(home)
    lifecycle.publish(home, ops, KEY)
    tested_draft(home, form={**FORM, "history_months": "9"})
    v3 = lifecycle.publish(home, ops, KEY)
    pubs = list(home.config_publications.find().sort("created_at", -1))  # newest first
    for pub in pubs:
        fanout._copy(eu.config_versions, home.config_versions.find_one({"_id": pub["version_id"]}))
        fanout._copy(eu.config_activations, home.config_activations.find_one({"_id": pub["activation_id"]}))
    assert lifecycle.active(eu, KEY)["version"]["_id"] == v3["_id"]


def test_only_the_home_region_changes_configuration(platform, two_regions, monkeypatch):
    """In the Ireland cell of a US-home tenant: the studio is read-only, the settings page refuses, nothing is
    delivered from there, and the version shown is the one the home region sent."""
    tid, home, eu = two_regions
    tested_draft(home)
    v2 = lifecycle.publish(home, who(home, OPS), KEY)
    fanout.deliver(platform, tid)
    cell = make_platform(platform.provider.client("default"), cell_region="eu-west-1")
    cell.control = platform.control
    assert fanout.deliver(cell, tid) == {"delivered": 0, "pending": 0, "failed": 0}
    assert fanout.check(cell, tid) == {}
    from csp import residency
    residency.set_cell("eu-west-1")
    app = app_for(cell, eu, monkeypatch, sync_cache=False, cell_region="eu-west-1")
    c = sign_in(app, OPS)
    page = c.get("/config/revenue_settings")
    assert page.status_code == 200 and "home region (us-east-1)" in page.text
    assert 'action="/config/revenue_settings/draft"' not in page.text and f"Active: version {v2['number']}" in page.text
    r = c.post("/revenue/settings", data={"csrf_token": csrf_of(c, "/revenue/settings"), **FORM,
                                          "history_months": "20"}, follow_redirects=False)
    assert r.status_code == 303 and revenue.settings(eu)["history_months"] == 6
    assert post(c, "/config/revenue_settings/draft", FORM).status_code == 303
    assert eu.config_items.count_documents({}) == 0


def test_replica_access_is_limited_to_configuration(platform, two_regions):
    tid, home, eu = two_regions
    rep = fanout.replica(platform, platform.control.tenant(tid), "eu-west-1")
    assert rep.versions.name == "config_versions" and rep.activations.name == "config_activations"
    assert not hasattr(rep, "users") and not hasattr(rep, "crm_accounts")
    platform.control.db.tenants.update_one({"_id": tid}, {"$set": {"status": "suspended"}})
    from csp.tenancy.provider import TenantUnavailable
    with pytest.raises(TenantUnavailable):
        fanout.replica(platform, platform.control.tenant(tid), "eu-west-1")
    assert fanout.deliver(platform, tid) == {"delivered": 0, "pending": 0, "failed": 0}


def test_the_control_plane_gets_no_configuration(platform, two_regions):
    tid, home, eu = two_regions
    tested_draft(home)
    lifecycle.publish(home, who(home, OPS), KEY)
    fanout.deliver(platform, tid)
    assert not {c for c in platform.control.db.list_collection_names() if c.startswith("config")}


def test_a_database_without_the_lifecycle_schema_is_read_and_never_written(platform):
    """A V1 database (the migration tool's source) is read from its V1 settings; nothing is added to it."""
    v1 = platform.provider.client("default")["csp_v1_config_probe"]
    v1.revenue_settings.insert_one({"_id": "default", **copy.deepcopy(revenue.DEFAULT_SETTINGS), "history_months": 9,
                                    "version": 4})
    s = revenue.settings(v1)
    assert s["history_months"] == 9 and s["version"] == 4
    with pytest.raises(Invalid, match="schema migrations"):
        lifecycle.publish_payload(v1, CurrentUser(id="csu_ops1", name="Ops", email="ops@example.com", role="cs_ops"),
                                  KEY, {**copy.deepcopy(revenue.DEFAULT_SETTINGS), "history_months": 7})
    assert sorted(v1.list_collection_names()) == ["revenue_settings"]
