"""V2 Phase 1 gate: tenant control plane, database-per-tenant routing and isolation (guide V2 Phase 1).

Two synthetic tenants run side by side on one platform: "Test Tenant" (the `db` fixture, default CRM fixture) and
"Example Labs" (the `labs` CRM fixture, whose CRM ids overlap the first tenant's). Some people are members of both,
with different roles.
"""
from __future__ import annotations

import json
import pathlib
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from csp.db import migrations, utcnow
from csp.integration import receiver, worker
from csp.services import survey_sends
from csp.tenancy import crm as tenant_crm
from csp.tenancy import dev
from csp.tenancy.control import ControlPlane
from csp.tenancy.provider import TenantUnavailable
from csp.tenancy.provisioning import ProvisioningError, db_name, provision

from .conftest import csrf_of, make_tenant
from .test_integration import event, signed

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "csp"
HEALTH_SECRET, LABS_SECRET = "evt-health-test", "evt-labs-test"


def tid_of(db) -> str:
    return db.meta.find_one({"_id": "tenant"})["tenant_id"]


@pytest.fixture
def labs(platform, db):
    """The second tenant, on the same platform (and the same mock cluster) as `db`."""
    ldb = make_tenant(platform, dev.LABS, fixture="labs", members=dev.LABS_MEMBERS)
    from csp.web.app import bootstrap_fake_cache
    ctx = platform.context_for_background(tid_of(ldb))
    bootstrap_fake_cache(ldb, ctx.crm)
    return ldb


@pytest.fixture
def app(app_factory, labs):
    return app_factory()


def sign_in(app, uid: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    return c


def switch(c: TestClient, tenant_id: str, follow: bool = False):
    return c.post("/tenants/switch", data={"csrf_token": csrf_of(c, "/tenants"), "tenant_id": tenant_id},
                  follow_redirects=follow)


# ---- provisioning and routing ----------------------------------------------------------------

def test_provisioning_generates_names_marks_the_database_and_is_idempotent(platform, db):
    tid = tid_of(db)
    tenant = platform.control.tenant(tid)
    assert tenant["status"] == "active" and tenant["regions"]["local"]["db_name"] == db_name(tid, "local")
    assert db.name == db_name(tid, "local") and re.fullmatch(r"csp_t_[0-9a-f]+_local", db.name)
    assert migrations.version(db) == migrations.LATEST
    assert db.meta.find_one({"_id": "tenant"})["region"] == "local"
    again = provision(platform, tenant["name"], regions=["local"], home_region="local", crm={"mode": "fake"})
    assert again["_id"] == tid and platform.control.db.tenants.count_documents({}) == 1


def test_provisioning_resumes_after_a_stop_and_only_then_activates(platform, monkeypatch):
    from csp.tenancy import provisioning
    real = provisioning.set_connection

    def boom(*a, **kw):
        raise RuntimeError("stopped")
    monkeypatch.setattr(provisioning, "set_connection", boom)
    with pytest.raises(RuntimeError):
        provision(platform, "Half Done", regions=["local"], home_region="local", crm={"mode": "fake"})
    t = platform.control.db.tenants.find_one({"name": "Half Done"})
    assert t["status"] == "provisioning" and "schema:local" in t["provisioning"]["steps"]
    with pytest.raises(TenantUnavailable):
        platform.context_for_background(t["_id"])  # not usable until every step has passed
    monkeypatch.setattr(provisioning, "set_connection", real)
    done = provision(platform, "Half Done", regions=["local"], home_region="local", crm={"mode": "fake"})
    assert done["_id"] == t["_id"] and done["status"] == "active"
    assert platform.context_for_background(t["_id"]).db.name == db_name(t["_id"], "local")


def test_provisioning_refuses_bad_names_and_regions(platform):
    with pytest.raises(ProvisioningError):
        provision(platform, "x", regions=["local"], home_region="local", crm={})
    with pytest.raises(ProvisioningError):
        provision(platform, "Elsewhere", regions=["mars-1"], home_region="mars-1", crm={})


def test_migrations_rerun_as_a_no_op_and_refuse_an_edited_step(db):
    before = list(db.schema_migrations.find())
    migrations.migrate(db)
    assert list(db.schema_migrations.find()) == before
    db.schema_migrations.update_one({"_id": 1}, {"$set": {"checksum": "edited"}})
    with pytest.raises(migrations.MigrationError, match="changed after it was applied"):
        migrations.migrate(db)


def test_the_provider_fails_closed(platform, db, labs):
    tid = tid_of(db)
    for bad in (None, "", "tnt_doesnotexist", "x" * 200, {"$ne": None}):
        with pytest.raises(TenantUnavailable):
            platform.context_for_background(bad)
    platform.control.set_status(tid, "suspended", "test")
    with pytest.raises(TenantUnavailable):
        platform.context_for_background(tid)
    platform.control.set_status(tid, "active", "test")
    # a route that points at another tenant's database is refused by the marker check
    platform.control.db.tenants.update_one({"_id": tid}, {"$set": {"regions.local.db_name": labs.name}})
    with pytest.raises(TenantUnavailable, match="marker"):
        platform.context_for_background(tid)


def test_a_cell_serves_only_its_own_region(platform):
    from csp.tenancy.provider import DatabaseProvider
    t = provision(platform, "Euro Only", regions=["eu-west-1"], home_region="eu-west-1", crm={"mode": "fake"})
    us_cell = DatabaseProvider({}, cell="us-east-1", clients={"default": platform.provider.client("default")})
    with pytest.raises(TenantUnavailable):
        us_cell.database(t)
    eu_cell = DatabaseProvider({}, cell="eu-west-1", clients={"default": platform.provider.client("default")})
    assert eu_cell.database(t)[1] == "eu-west-1"


def test_account_data_routes_by_the_accounts_data_region(platform):
    from csp.tenancy.platform import AccountRegionUnknown, account_region
    assert account_region({"data_region": "eu-west-1"}) == "eu-west-1"
    for bad in (None, {}, {"data_region": None}, {"data_region": "local"}, {"data_region": "mars-1"}):
        with pytest.raises(AccountRegionUnknown):
            account_region(bad)
    t = provision(platform, "Two Regions", regions=["us-east-1", "eu-west-1"], home_region="us-east-1",
                  crm={"mode": "fake"})
    home = platform.context_for_background(t["_id"])
    assert home.region == "us-east-1"
    eu = platform.context_for_account(home, {"data_region": "eu-west-1"})
    assert eu.region == "eu-west-1" and eu.db.name == db_name(t["_id"], "eu-west-1") != home.db.name
    assert platform.context_for_account(home, {"data_region": "us-east-1"}) is home
    with pytest.raises(AccountRegionUnknown):
        platform.context_for_account(home, {"data_region": None})


def test_the_control_plane_holds_no_business_data(platform, db, labs, app):
    sign_in(app, "csu_csm1").get("/accounts")
    # guide §5 P1; api_keys (V2 Phase 11, CSP-D-192) holds key names, scopes and secret references only
    allowed = {"tenants", "platform_users", "tenant_memberships", "platform_audit", "migration_jobs", "api_keys"}
    assert set(platform.control.db.list_collection_names()) <= allowed
    for doc in platform.control.db.platform_audit.find():
        assert set(doc["detail"]) <= {"regions", "status", "reason", "membership_id", "role", "is_admin", "method",
                                      "from"}


def test_no_global_database_or_crm_client_in_application_code():
    """Guide V2 §3 rule 2: no get_db(), no module-level database, no app-wide CRM client."""
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "get_db(" not in text, path
        assert "app.state.crm" not in text, path
        assert not re.search(r"^_db\s*=", text, re.M), path


# ---- people, roles and switching -------------------------------------------------------------

def test_one_person_has_a_different_role_in_each_tenant(app, db, labs):
    c = sign_in(app, "csu_csm1")  # Sam Patel: CSM in Test Tenant, CS leader in Example Labs
    me = c.get("/api/v1/me").json()
    assert me["role"] == "csm" and me["email"] == "sam.patel@example.com"
    assert switch(c, tid_of(labs)).status_code == 303
    me = c.get("/api/v1/me").json()
    assert me["role"] == "cs_leader" and me["email"] == "sam.patel@example.com"


def test_the_administrator_flag_is_per_tenant(app, db, labs):
    c = sign_in(app, "csu_ops1")  # Tessa Wright: CS Ops in both, administrator only in Example Labs
    assert c.get("/api/v1/me").json()["is_admin"] is False
    assert c.get("/admin").status_code == 403
    switch(c, tid_of(labs))
    assert c.get("/api/v1/me").json()["is_admin"] is True
    assert c.get("/admin").status_code == 200


def test_switching_shows_no_data_from_the_previous_tenant(app, db, labs):
    c = sign_in(app, "csu_csm1")
    health_page = c.get("/accounts/acc_00001").text
    assert "Novagen Biosciences" in health_page and "Labs Novagen" not in health_page
    switch(c, tid_of(labs))
    labs_page = c.get("/accounts/acc_00001").text  # the same CRM id, another company
    assert "Labs Novagen Biosciences" in labs_page
    assert "Novagen Biosciences Inc." not in labs_page.replace("Labs Novagen Biosciences Inc.", "")
    assert c.get("/").status_code == 200


def test_switching_replaces_the_session_and_its_csrf_token(app, db, labs):
    c = sign_in(app, "csu_csm1")
    old = csrf_of(c, "/tenants")
    switch(c, tid_of(labs))
    assert csrf_of(c, "/tenants") != old
    c.post("/logout", data={"csrf_token": old})  # the old token is dead: "form expired", still signed in
    assert c.get("/api/v1/me").json()["role"] == "cs_leader"


def test_a_person_cannot_enter_a_tenant_they_are_not_a_member_of(app, platform, db, labs):
    c = sign_in(app, "csu_csm3")  # not a member of Example Labs
    assert switch(c, tid_of(labs)).status_code == 403
    assert c.get("/api/v1/me").json()["role"] == "csm"
    assert platform.control.db.platform_audit.find_one({"action": "tenant_switch_denied"})
    page = c.get("/tenants").text
    assert dev.LABS not in page


def test_dev_sign_in_cannot_name_a_tenant_user_of_another_tenant(app, labs):
    c = TestClient(app)
    r = c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": "csu_csm3", "tenant_id": tid_of(labs)},
               follow_redirects=False)
    assert r.status_code == 303  # refused with a message, as V1 does for an unknown user
    assert c.get("/api/v1/me").status_code == 401


def test_ending_a_membership_or_suspending_a_tenant_takes_effect_on_the_next_request(app, platform, db, labs):
    c = sign_in(app, "csu_csm1")
    switch(c, tid_of(labs))
    assert c.get("/api/v1/me").json()["role"] == "cs_leader"
    platform.control.set_status(tid_of(labs), "suspended", "test")
    assert c.get("/api/v1/me").status_code == 403  # back to choosing a workspace; Example Labs is not offered
    assert dev.LABS not in c.get("/tenants").text
    platform.control.set_status(tid_of(labs), "active", "test")
    person = platform.control.platform_user_by_email("sam.patel@example.com")
    platform.control.db.tenant_memberships.update_many({"platform_user_id": person["_id"]},
                                                      {"$set": {"status": "disabled"}})
    assert c.get("/api/v1/me").status_code == 401  # no tenant left: signed out


def test_the_session_tenant_is_only_a_hint(platform, db, labs):
    """Even with a tenant id in a valid session, entering it needs an active membership there."""
    m = platform.control.db.tenant_memberships.find_one({"tenant_id": tid_of(db), "tenant_user_id": "csu_csm3"})
    assert platform.context_for_user(tid_of(db), m["platform_user_id"]).tenant_role == "csm"
    with pytest.raises(TenantUnavailable):
        platform.context_for_user(tid_of(labs), m["platform_user_id"])


# ---- ids, URLs, headers and payloads cannot cross tenants ------------------------------------

def test_a_record_id_from_another_tenant_is_not_found(app, db, labs):
    labs_model = labs.health_models.find_one()["_id"]
    assert db.health_models.find_one({"_id": labs_model}) is None
    c = sign_in(app, "csu_ops1")
    assert c.get(f"/health/models/{db.health_models.find_one()['_id']}").status_code == 200
    assert c.get(f"/health/models/{labs_model}").status_code == 404


def test_survey_links_name_their_tenant_and_open_only_there(app, db, labs):
    from csp import access
    from csp.security import CurrentUser
    csm = CurrentUser.from_doc(db.users.find_one({"_id": "csu_csm1"}))
    grant = access.grant_for(db, app.state.crm, csm)
    sid = db.surveys.find_one({"library_key": "csat"})["_id"]
    token, _ = survey_sends.create_link(db, csm, grant, sid, "account", "acc_00112", "", 7)
    link = survey_sends.link_for(token, db=db)
    assert f"/t/{tid_of(db)}/s/{token}" in link
    c = TestClient(app)
    assert c.get(f"/t/{tid_of(db)}/s/{token}").status_code == 200
    assert c.get(f"/t/{tid_of(labs)}/s/{token}").status_code == 404  # another tenant's path: not found there
    assert c.get(f"/t/tnt_nosuchtenant/s/{token}").status_code == 404
    assert c.get(f"/s/{token}").status_code == 200  # the legacy path serves the legacy tenant only


def test_legacy_public_paths_are_closed_without_a_legacy_tenant(app_factory, db, labs):
    app = app_factory(legacy_tenant_id=None)
    c = TestClient(app)
    assert c.get("/s/anything").status_code == 404
    assert c.post("/api/inapp/v1/survey", content=b"{}").status_code == 401
    headers, body = signed(event("acc_00001", 2), secret=HEALTH_SECRET)
    assert c.post("/integrations/crm/events", content=body, headers=headers).status_code == 401


def test_the_in_app_api_refuses_an_unknown_tenant_like_a_bad_signature(app):
    c = TestClient(app)
    a = c.post("/api/inapp/v1/t/tnt_nosuchtenant/survey", content=b"{}")
    b = c.post("/api/inapp/v1/survey", content=b"{}", headers={"x-csp-app": "nope"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


@pytest.fixture
def secrets(monkeypatch, db, labs):
    monkeypatch.setenv("CSP_TEST_HEALTH_EVENTS", HEALTH_SECRET)
    monkeypatch.setenv("CSP_TEST_LABS_EVENTS", LABS_SECRET)
    tenant_crm.set_connection(db, event_secret_ref="env:CSP_TEST_HEALTH_EVENTS")
    tenant_crm.set_connection(labs, event_secret_ref="env:CSP_TEST_LABS_EVENTS")


def test_crm_events_are_checked_with_the_tenants_own_secret(app, db, labs, secrets):
    c = TestClient(app)
    ev = event("acc_00001", 2)
    headers, body = signed(ev, secret=LABS_SECRET)
    # signed by Example Labs' CRM, posted to Test Tenant's address: refused, nothing stored anywhere
    assert c.post(f"/integrations/crm/t/{tid_of(db)}/events", content=body, headers=headers).status_code == 401
    assert db.event_inbox.count_documents({}) == 0 and labs.event_inbox.count_documents({}) == 0
    r = c.post(f"/integrations/crm/t/{tid_of(labs)}/events", content=body, headers=headers)
    assert r.status_code == 202
    assert labs.event_inbox.count_documents({}) == 1 and db.event_inbox.count_documents({}) == 0
    unknown = c.post("/integrations/crm/t/tnt_nosuchtenant/events", content=body, headers=headers)
    assert unknown.status_code == 401 and unknown.json() == {"detail": "Signature does not match"}


def test_event_secrets_are_references_never_values(db):
    with pytest.raises(ValueError):
        tenant_crm.set_connection(db, event_secret_ref="a-pasted-secret")
    assert tenant_crm.event_secrets(db).crm_event_secret is None  # unset reference: receiver not configured
    assert receiver.receive(db, tenant_crm.event_secrets(db), {}, b"{}")[0] == 503


# ---- background work is bound to its tenant --------------------------------------------------

def test_the_worker_runs_each_tenants_jobs_in_that_tenant(platform, db, labs):
    ran = worker.run_due_all(platform, "test-worker")
    assert set(ran) == {tid_of(db), tid_of(labs)}
    for tdb in (db, labs):
        assert tdb.jobs.count_documents({"last_status": "succeeded"}) == len(worker.JOBS)
    # Example Labs' sync wrote only Example Labs' CRM data into its own database
    assert labs.crm_accounts.find_one({"_id": "acc_00001"})["record"]["display_name"].startswith("Labs ")
    assert not db.crm_accounts.find_one({"_id": "acc_00001"})["record"]["display_name"].startswith("Labs ")


def test_a_suspended_tenant_gets_no_background_work(platform, db, labs):
    platform.control.set_status(tid_of(labs), "suspended", "test")
    assert set(worker.run_due_all(platform, "test-worker")) == {tid_of(db)}
    assert labs.jobs.count_documents({"last_status": {"$ne": None}}) == 0


# ---- concurrency ----------------------------------------------------------------------------

def test_two_tenants_serve_requests_concurrently_without_mixing(app, db, labs):
    from concurrent.futures import ThreadPoolExecutor
    a = sign_in(app, "csu_csm1")
    b = sign_in(app, "csu_csm1")
    switch(b, tid_of(labs))

    def look(c):
        return [c.get("/accounts/acc_00001").text for _ in range(6)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        pages_a, pages_b = pool.map(look, (a, b))
    assert all("Labs Novagen" not in p for p in pages_a)
    assert all("Labs Novagen" in p for p in pages_b)


def test_every_labs_member_can_use_their_workspace(app, labs):
    for uid, _, _ in dev.LABS_MEMBERS:
        c = sign_in(app, uid)
        assert switch(c, tid_of(labs)).status_code == 303, uid
        for path in ("/", "/accounts", "/health", "/surveys", "/reports"):
            assert c.get(path).status_code in (200, 403), (uid, path)


def test_control_plane_indexes(platform):
    names = {tuple(ix["key"].items()) for ix in platform.control.db.tenant_memberships.list_indexes()}
    assert (("tenant_id", 1), ("platform_user_id", 1)) in names
    assert isinstance(platform.control, ControlPlane)


def test_development_tenants_provision_and_seed(platform):
    from .conftest import make_settings
    ids = dev.ensure_dev_tenants(platform, make_settings())
    again = dev.ensure_dev_tenants(platform, make_settings())
    assert ids == again and len(ids) == 2
    labs_db = platform.context_for_background(ids[1]).db
    assert {u["_id"] for u in labs_db.users.find()} == {m[0] for m in dev.LABS_MEMBERS}
    assert json.dumps(platform.control.tenants(), default=str).count('"synthetic": true') == 2


def test_control_plane_leases_are_exclusive_and_expire(platform):
    c, ttl = platform.control, timedelta(minutes=5)
    assert c.acquire_lease("t", "a", ttl)
    assert c.acquire_lease("t", "a", ttl)  # the holder may renew
    assert not c.acquire_lease("t", "b", ttl)
    c.release_lease("t", "b")  # not b's lease: nothing changes
    assert not c.acquire_lease("t", "b", ttl)
    c.release_lease("t", "a")
    assert c.acquire_lease("t", "b", ttl)
    c.db.leases.update_one({"_id": "t"}, {"$set": {"expires_at": utcnow() - timedelta(seconds=1)}})
    assert c.acquire_lease("t", "a", ttl)  # a crashed holder's lease is taken over once it expires


def test_a_second_process_waits_for_the_start_up_seed_and_then_finds_it_done(platform):
    """Two web tasks starting together on an empty database (V2 Phase 9 rehearsal, CSP-D-187): the second waits
    for the first instead of racing it on unique names, then provisions and seeds nothing twice."""
    from .conftest import make_settings
    assert platform.control.acquire_lease(dev.SEED_LEASE, "first-process", dev.SEED_LEASE_TTL)
    waits = []

    def first_process_finishes(_seconds):
        waits.append(1)
        dev.ensure_dev_tenants(platform, make_settings())
        platform.control.release_lease(dev.SEED_LEASE, "first-process")

    with dev.seed_lock(platform, sleep=first_process_finishes):
        ids = dev.ensure_dev_tenants(platform, make_settings())
    assert waits == [1] and len(ids) == 2
    names = [t["name"] for t in platform.control.tenants()]
    assert names.count(dev.HEALTH) == 1 and names.count(dev.LABS) == 1
    for tid in ids:
        assert platform.context_for_background(tid).db.health_models.count_documents({}) <= 1
    assert platform.control.db.leases.find_one({"_id": dev.SEED_LEASE})["owner"] is None
    assert utcnow()
