"""V2 Phase 11: per-tenant API keys and the data management API (addendum §7; CSP-D-178, CSP-D-190 to CSP-D-195).

Covers the gate: the first object group (tasks, activities, success plans, survey preferences) can be created,
read, updated, archived and restored through the API and by CSV, with validation, permissions, stable ids,
duplicate detection and history; every API call carries its tenant and is audited; a key never reaches another
tenant.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from csp.security import CurrentUser
from csp.services import api_keys, survey_sends
from csp.tenancy import secrets

from .conftest import app_for, make_tenant

ALL_WRITE = {"tasks": "write", "activities": "write", "success_plans": "write", "survey_contacts": "write"}


@pytest.fixture
def app(platform, db, monkeypatch):
    api_keys.clear_cache()
    return app_for(platform, db, monkeypatch)


@pytest.fixture
def admin(db):
    return CurrentUser.from_doc(db.users.find_one({"_id": "csu_admin"}))


@pytest.fixture
def tid(db):
    return db.meta.find_one({"_id": "tenant"})["tenant_id"]


def issue(platform, db, tid, admin, scopes=None, name="Ticketing sync"):
    _, token = api_keys.issue(platform.control, db, tid, admin, {"name": name, "scopes": scopes or ALL_WRITE})
    return token


def key_client(app, token) -> TestClient:
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def customer(db, n: int = 0) -> str:
    """A kept customer account in the cache (not a site), the nth one."""
    ids = [d["_id"] for d in db.crm_accounts.find({"deleted": False, "record.account_type": "Customer",
                                                   "record.org_role": {"$ne": "Site"}}, {"_id": 1}).sort("_id", 1)]
    return ids[n]


def contact_of(db, account_id: str) -> str:
    d = db.crm_contacts.find_one({"deleted": False, "record.accounts.account_id": account_id})
    return d["_id"]


# ---- keys ---------------------------------------------------------------------------------------------------

def test_a_key_is_shown_once_and_only_its_digest_is_kept(platform, db, tid, admin):
    rec, token = api_keys.issue(platform.control, db, tid, admin, {"name": "Ticketing sync", "scopes": ALL_WRITE})
    assert token.startswith(f"cspk_{rec['_id']}_") and "secret_ref" not in rec
    stored = platform.control.db.api_keys.find_one({"_id": rec["_id"]})
    assert token not in str(stored) and stored["tenant_id"] == tid and stored["status"] == "active"
    digest = secrets.resolve(stored["secret_ref"], tid)
    assert digest != token and len(digest) == 64
    entry = db.audit_log.find_one({"action": "api_key_issued"})
    assert entry["record_id"] == rec["_id"] and token not in str(entry)
    assert platform.control.db.platform_audit.find_one({"action": "api_key_issued", "tenant_id": tid})


def test_only_tenant_administrators_issue_keys(platform, db, tid):
    csm = CurrentUser.from_doc(db.users.find_one({"_id": "csu_csm1"}))
    with pytest.raises(PermissionError):
        api_keys.issue(platform.control, db, tid, csm, {"name": "x", "scopes": ALL_WRITE})


@pytest.mark.parametrize("form, message", [
    ({"name": "", "scopes": ALL_WRITE}, "Name the key"),
    ({"name": "x", "scopes": {}}, "at least one scope"),
    ({"name": "x", "scopes": {"tasks": "admin"}}, "read or write"),
    ({"name": "x", "scopes": {"health": "read"}}, "Unknown scope"),
])
def test_keys_need_a_name_and_known_scopes(platform, db, tid, admin, form, message):
    from csp.services import Invalid
    with pytest.raises(Invalid, match=message):
        api_keys.issue(platform.control, db, tid, admin, form)


def test_bad_and_revoked_keys_are_refused_and_recorded_without_the_key(app, platform, db, tid, admin):
    token = issue(platform, db, tid, admin)
    assert key_client(app, token).get("/api/v1/tasks").status_code == 200
    for bad in ("cspk_nonsense", token[:-4] + "AAAA", "cspk_apk_000000000000_" + "A" * 48):
        r = key_client(app, bad).get("/api/v1/tasks")
        assert r.status_code == 401 and r.json() == {"detail": "Invalid or revoked API key"}
    key_id = token.split("_")[1] + "_" + token.split("_")[2]
    api_keys.revoke(platform.control, db, tid, admin, key_id)
    assert key_client(app, token).get("/api/v1/tasks").status_code == 401
    refused = list(platform.control.db.platform_audit.find({"action": "api_key_refused"}))
    assert {r["detail"]["reason"] for r in refused} >= {"malformed", "mismatch", "unknown", "revoked"}
    assert all(token not in str(r) for r in refused)
    assert platform.control.db.api_keys.find_one({"_id": key_id})["status"] == "revoked"


def test_every_key_call_is_audited_in_its_tenant(app, platform, db, tid, admin):
    token = issue(platform, db, tid, admin)
    c = key_client(app, token)
    c.get("/api/v1/tasks")
    c.post("/api/v1/tasks", json={"account_id": customer(db), "title": "Audited call"})
    calls = list(db.audit_log.find({"action": "api_call"}).sort("at", 1))
    assert [(x["detail"]["method"], x["detail"]["route"], x["detail"]["status"]) for x in calls] == [
        ("GET", "/api/v1/{object}", 200), ("POST", "/api/v1/{object}", 201)]
    assert all(x["source"] == "api" and x["actor_id"] == calls[0]["record_id"] for x in calls)
    created = db.audit_log.find_one({"action": "task_created"})
    assert created["source"] == "api" and created["actor_name"].startswith("API key")


def test_a_persons_api_calls_are_audited_too(app, db, client_for):
    c = client_for("csu_ops1")
    c.get("/api/v1/me")
    c.get("/api/v1/tasks")
    c.get("/api/v1/automations")
    calls = [(x["detail"]["method"], x["detail"]["route"], x["detail"]["status"], x["actor_id"], x["object"])
             for x in db.audit_log.find({"action": "api_call"}).sort("at", 1)]
    assert calls == [("GET", "/api/v1/me", 200, "csu_ops1", "api"), ("GET", "/api/v1/{object}", 200, "csu_ops1", "api"),
                     ("GET", "/api/v1/automations", 200, "csu_ops1", "api")]
    assert client_for(None).get("/api/v1/tasks").status_code == 401  # signed out: no tenant, nothing to audit in one


def test_a_keys_scopes_are_all_it_can_do(app, platform, db, tid, admin):
    token = issue(platform, db, tid, admin, scopes={"tasks": "read"})
    c = key_client(app, token)
    assert c.get("/api/v1/tasks").status_code == 200
    assert c.post("/api/v1/tasks", json={"account_id": customer(db), "title": "No"}).status_code == 403
    assert c.get("/api/v1/activities").status_code == 403
    assert c.get("/api/v1/me").status_code == 401  # a key is not a person: no session endpoints
    assert c.get("/api/v1/automations").status_code == 401
    assert c.get("/accounts", follow_redirects=False).status_code == 303  # and no pages


def test_a_key_needs_no_csrf_but_a_session_write_does(app, platform, db, tid, admin, client_for):
    token = issue(platform, db, tid, admin)
    assert key_client(app, token).post("/api/v1/tasks", json={"account_id": customer(db),
                                                              "title": "From a key"}).status_code == 201
    c = client_for("csu_ops1")
    assert c.post("/api/v1/tasks", json={"account_id": customer(db), "title": "No token"}).status_code == 403
    csrf = c.get("/api/v1/me").json()["csrf_token"]
    r = c.post("/api/v1/tasks", json={"account_id": customer(db), "title": "With token"},
               headers={"X-CSRF-Token": csrf})
    assert r.status_code == 201 and r.json()["owner_id"] == "csu_ops1"


# ---- cross-tenant isolation ------------------------------------------------------------------------------------

def test_a_key_never_reaches_another_tenant(platform, db, tid, admin, monkeypatch, client_for):
    from csp.web.app import bootstrap_fake_cache
    other = make_tenant(platform, "Second Workspace")
    other_tid = other.meta.find_one({"_id": "tenant"})["tenant_id"]
    bootstrap_fake_cache(other, platform.context_for_background(other_tid).crm)
    assert other_tid != tid
    app = app_for(platform, db, monkeypatch)
    token = issue(platform, db, tid, admin)
    other_admin = CurrentUser.from_doc(other.users.find_one({"_id": "csu_admin"}))
    other_token = issue(platform, other, other_tid, other_admin, name="Other sync")
    theirs = key_client(app, other_token).post("/api/v1/tasks", json={
        "account_id": customer(other), "title": "Second workspace task"}).json()
    ours = key_client(app, token)
    assert ours.get(f"/api/v1/tasks/{theirs['id']}").status_code == 404
    assert theirs["id"] not in {t["id"] for t in ours.get("/api/v1/tasks?limit=200").json()["items"]}
    assert ours.patch(f"/api/v1/tasks/{theirs['id']}", json={"title": "Hijack"}).status_code == 404
    # A session of the other tenant does not move the key: the tenant comes from the key's record.
    session = client_for("csu_ops1")
    session.headers["Authorization"] = f"Bearer {token}"
    assert session.get(f"/api/v1/tasks/{theirs['id']}").status_code == 404
    # The key's digest is resolved for its own tenant only.
    ref = platform.control.db.api_keys.find_one({"tenant_id": tid})["secret_ref"]
    with pytest.raises(secrets.SecretError):
        secrets.resolve(ref, other_tid)
    # Another tenant's administrator cannot revoke it.
    with pytest.raises(LookupError):
        api_keys.revoke(platform.control, other, other_tid, other_admin, token.split("_", 2)[1] + "_" +
                        token.split("_")[2])
    assert other.audit_log.count_documents({"action": "api_call", "record_id": {"$regex": "^apk_"},
                                            "actor_id": ref.split("/")[-2]}) == 0


def test_a_suspended_tenants_keys_stop_working(app, platform, db, tid, admin):
    token = issue(platform, db, tid, admin)
    platform.control.db.tenants.update_one({"_id": tid}, {"$set": {"status": "suspended"}})
    assert key_client(app, token).get("/api/v1/tasks").status_code == 401
    assert platform.control.db.platform_audit.find_one({"action": "api_key_refused",
                                                        "detail.reason": "tenant_inactive"})


# ---- records: create, read, update, archive, restore, history ---------------------------------------------------

def test_task_lifecycle_with_versions_archive_and_history(app, platform, db, tid, admin):
    c = key_client(app, issue(platform, db, tid, admin))
    acc = customer(db)
    t = c.post("/api/v1/tasks", json={"account_id": acc, "title": "Kickoff call", "priority": "high",
                                      "due_date": (date.today() + timedelta(days=3)).isoformat(),
                                      "owner_id": "csu_csm1", "external_id": "TCK-1"})
    assert t.status_code == 201, t.text
    task = t.json()
    assert task["version"] == 1 and task["status"] == "open" and task["external_id"] == "TCK-1"
    assert c.get(f"/api/v1/tasks/{task['id']}").json()["title"] == "Kickoff call"
    assert c.get("/api/v1/tasks?external_id=TCK-1").json()["items"][0]["id"] == task["id"]
    up = c.patch(f"/api/v1/tasks/{task['id']}", json={"title": "Kickoff meeting", "version": 1})
    assert up.status_code == 200 and up.json()["version"] == 2
    stale = c.patch(f"/api/v1/tasks/{task['id']}", json={"title": "Stale", "version": 1})
    assert stale.status_code == 409 and stale.json()["code"] == "version_conflict"
    assert stale.json()["current_version"] == 2
    arch = c.post(f"/api/v1/tasks/{task['id']}/archive", json={})
    assert arch.status_code == 200 and arch.json()["archived"] is True
    assert c.patch(f"/api/v1/tasks/{task['id']}", json={"title": "x"}).json()["code"] == "archived"
    assert task["id"] not in {x["id"] for x in c.get(f"/api/v1/tasks?account_id={acc}").json()["items"]}
    assert task["id"] in {x["id"] for x in
                          c.get(f"/api/v1/tasks?account_id={acc}&include_archived=true").json()["items"]}
    assert db.tasks.find_one({"_id": task["id"]})  # archived, never deleted
    assert c.post(f"/api/v1/tasks/{task['id']}/restore", json={}).json()["archived"] is False
    done = c.patch(f"/api/v1/tasks/{task['id']}", json={"status": "done"})
    assert done.json()["status"] == "done" and done.json()["completed_at"]
    hist = c.get(f"/api/v1/tasks/{task['id']}/history").json()["items"]
    actions = [h["action"] for h in reversed(hist)]
    assert actions == ["task_created", "task_updated", "task_archived", "task_restored", "task_completed"]
    assert hist[-2]["changes"]["title"] == {"from": "Kickoff call", "to": "Kickoff meeting"}
    assert {h["source"] for h in hist} == {"api"}


def test_long_text_is_recorded_as_changed_without_its_content(app, platform, db, tid, admin):
    c = key_client(app, issue(platform, db, tid, admin))
    t = c.post("/api/v1/tasks", json={"account_id": customer(db), "title": "Notes", "description": "First"}).json()
    c.patch(f"/api/v1/tasks/{t['id']}", json={"description": "Second private wording"})
    entry = db.audit_log.find_one({"action": "task_updated", "record_id": t["id"]})
    assert entry["changes"]["description"] == {"from": "[text]", "to": "[text]"}
    assert "private wording" not in str(entry)


@pytest.mark.parametrize("body, message", [
    ({"title": "No account"}, "Give the account id"),
    ({"account_id": "acc_99999", "title": "x"}, "no account with that id"),
    ({"account_id": "@", "title": ""}, "Give the title"),
    ({"account_id": "@", "title": "x", "priority": "urgent"}, "Priority: one of"),
    ({"account_id": "@", "title": "x", "due_date": "next week"}, "YYYY-MM-DD"),
    ({"account_id": "@", "title": "x", "owner_id": "csu_nobody"}, "active CSP user"),
    ({"account_id": "@", "title": "x", "colour": "red"}, "Unknown field"),
    ({"account_id": "@", "title": "x", "status": "done"}, "a new task is open"),
])
def test_invalid_records_are_refused_with_the_reason(app, platform, db, tid, admin, body, message):
    c = key_client(app, issue(platform, db, tid, admin))
    body = {k: (customer(db) if v == "@" else v) for k, v in body.items()}
    r = c.post("/api/v1/tasks", json=body)
    assert r.status_code == 422 and message in r.json()["detail"]


def test_duplicates_are_detected(app, platform, db, tid, admin):
    c = key_client(app, issue(platform, db, tid, admin))
    acc = customer(db)
    first = c.post("/api/v1/tasks", json={"account_id": acc, "title": "Send QBR deck", "external_id": "X-1"}).json()
    again = c.post("/api/v1/tasks", json={"account_id": acc, "title": "Other", "external_id": "X-1"})
    assert again.status_code == 409 and again.json()["code"] == "duplicate"
    assert again.json()["existing_id"] == first["id"]
    likely = c.post("/api/v1/tasks", json={"account_id": acc, "title": "send qbr DECK "})
    assert likely.status_code == 409 and likely.json()["code"] == "possible_duplicate"
    forced = c.post("/api/v1/tasks", json={"account_id": acc, "title": "send qbr DECK", "allow_duplicate": True})
    assert forced.status_code == 201


def test_activities_through_the_api(app, platform, db, tid, admin):
    c = key_client(app, issue(platform, db, tid, admin))
    acc = customer(db)
    day = (date.today() - timedelta(days=2)).isoformat()
    a = c.post("/api/v1/activities", json={"account_id": acc, "type": "call", "subject": "Renewal check-in",
                                           "body": "Agreed next steps.", "occurred_on": day,
                                           "contact_id": contact_of(db, acc)})
    assert a.status_code == 201, a.text
    assert a.json()["occurred_on"] == day and a.json()["author_id"].startswith("apk_")
    dup = c.post("/api/v1/activities", json={"account_id": acc, "type": "call", "subject": "renewal check-in",
                                             "occurred_on": day})
    assert dup.json()["code"] == "possible_duplicate"
    future = c.post("/api/v1/activities", json={"account_id": acc, "type": "note", "subject": "Later",
                                                "occurred_on": (date.today() + timedelta(days=2)).isoformat()})
    assert future.status_code == 422
    linked = set(db.crm_contacts.find_one({"_id": contact_of(db, acc)})["record"].get("account_ids") or []) | {
        x["account_id"] for x in db.crm_contacts.find_one({"_id": contact_of(db, acc)})["record"]["accounts"]}
    other = next(a for a in (customer(db, n) for n in range(1, 30)) if a not in linked)
    wrong = c.post("/api/v1/activities", json={"account_id": other, "type": "note", "subject": "x",
                                               "contact_id": contact_of(db, acc)})
    assert wrong.status_code == 422 and "does not belong" in wrong.json()["detail"]
    c.post(f"/api/v1/activities/{a.json()['id']}/archive", json={})
    from csp.services import engagement
    assert a.json()["id"] not in {x["_id"] for x in engagement.activities(db, acc)}
    hist = c.get(f"/api/v1/activities/{a.json()['id']}/history").json()["items"]
    assert [h["action"] for h in hist] == ["activity_archived", "activity_created"]
    assert "Agreed" not in str(hist)


def test_success_plans_one_per_account(platform, db, tid, admin, monkeypatch):
    app = app_for(platform, db, monkeypatch, csp_owns=("success_plans",))  # after the success plan cutover
    c = key_client(app, issue(platform, db, tid, admin))
    planned = {d["account_id"] for d in db.success_plans.find({}, {"account_id": 1})}
    acc = next(a for a in (customer(db, n) for n in range(30)) if a not in planned)
    p = c.post("/api/v1/success-plans", json={"account_id": acc, "status": "active", "summary": "Adoption",
                                              "owner_id": "csu_csm1"})
    assert p.status_code == 201, p.text
    assert p.json()["version"] == 1 and p.json()["status"] == "active"
    again = c.post("/api/v1/success-plans", json={"account_id": acc, "owner_id": "csu_csm1"})
    assert again.status_code == 409 and again.json()["existing_id"] == p.json()["id"]
    up = c.patch(f"/api/v1/success-plans/{p.json()['id']}", json={"status": "at_risk", "version": 1})
    assert up.json()["status"] == "at_risk" and up.json()["version"] == 2
    assert c.post(f"/api/v1/success-plans/{p.json()['id']}/archive", json={}).json()["archived"]
    assert c.patch(f"/api/v1/success-plans/{p.json()['id']}", json={"status": "active"}).status_code == 409


def test_survey_preferences_stop_sends(app, platform, db, tid, admin):
    c = key_client(app, issue(platform, db, tid, admin))
    contact = contact_of(db, customer(db))
    p = c.post("/api/v1/survey-contacts", json={"contact_id": contact, "reason": "asked", "note": "Prefers calls"})
    assert p.status_code == 201, p.text
    assert p.json()["do_not_survey"] is True
    from csp.db import utcnow
    assert survey_sends._skip_reason(db, "srv_x", {"id": contact, "email": "a@example.com"}, utcnow(), 0) == \
        "asked not to be surveyed"
    assert c.post("/api/v1/survey-contacts", json={"contact_id": contact}).json()["code"] == "duplicate"
    c.patch(f"/api/v1/survey-contacts/{p.json()['id']}", json={"do_not_survey": False})
    assert survey_sends._skip_reason(db, "srv_x", {"id": contact, "email": "a@example.com"}, utcnow(), 0) is None
    assert c.post("/api/v1/survey-contacts", json={"contact_id": contact, "reason": "angry"}).status_code == 422
    assert db.crm_contacts.find_one({"_id": contact})["record"].get("do_not_survey") is None  # no CRM field touched


# ---- people through the API keep their own permissions ---------------------------------------------------------

def test_people_keep_their_role_and_account_rules(app, db, client_for):
    c = client_for("csu_sup1")
    csrf = c.get("/api/v1/me").json()["csrf_token"]
    assert c.post("/api/v1/tasks", json={"account_id": customer(db), "title": "x"},
                  headers={"X-CSRF-Token": csrf}).status_code == 403
    assert db.audit_log.find_one({"action": "permission_denied", "actor_id": "csu_sup1"})
    csm = client_for("csu_csm1")
    csrf = csm.get("/api/v1/me").json()["csrf_token"]
    mine = db.csm_assignments.find_one({"primary_csm_id": "csu_csm1"})["_id"]
    other = db.csm_assignments.find_one({"primary_csm_id": {"$nin": ["csu_csm1", None]},
                                         "backup_csm_id": {"$ne": "csu_csm1"}})["_id"]
    assert csm.post("/api/v1/tasks", json={"account_id": mine, "title": "Mine"},
                    headers={"X-CSRF-Token": csrf}).status_code == 201
    assert csm.post("/api/v1/tasks", json={"account_id": other, "title": "Not mine"},
                    headers={"X-CSRF-Token": csrf}).status_code in (403, 404)


# ---- CSV import ----------------------------------------------------------------------------------------------

def test_csv_import_preview_then_apply_with_per_row_results(app, platform, db, tid, admin):
    c = key_client(app, issue(platform, db, tid, admin))
    acc = customer(db)
    existing = c.post("/api/v1/tasks", json={"account_id": acc, "title": "Existing", "external_id": "EXT-9"}).json()
    csv = ("id,account_id,title,priority,due_date,external_id\n"
           f",{acc},Imported one,high,,IMP-1\n"
           f",{acc},Existing,,,\n"  # likely duplicate of an open task
           f",acc_99999,Bad account,,,\n"
           f",{acc},Bad date,,soon,\n"
           f",,Renamed by external id,,,EXT-9\n"
           f"{existing['id']},,,low,,\n")
    pv = c.post("/api/v1/imports?object=tasks&filename=tasks.csv", content=csv,
                headers={"Content-Type": "text/csv"})
    assert pv.status_code == 201, pv.text
    plans = [(r["row"], r["plan"]) for r in pv.json()["rows"]]
    assert plans == [(2, "create"), (3, "duplicate"), (4, "error"), (5, "error"), (6, "update"), (7, "update")]
    assert db.tasks.count_documents({"title": "Imported one"}) == 0  # the preview changes nothing
    ap = c.post(f"/api/v1/imports/{pv.json()['id']}/apply", json={})
    assert ap.status_code == 200
    outcomes = [(r["row"], r["outcome"]) for r in ap.json()["results"]]
    assert outcomes == [(2, "created"), (3, "skipped"), (4, "skipped"), (5, "skipped"), (6, "updated"),
                        (7, "updated")]
    assert db.tasks.find_one({"_id": existing["id"]})["title"] == "Renamed by external id"
    assert db.tasks.find_one({"_id": existing["id"]})["priority"] == "low"
    assert db.tasks.find_one({"external_id": "IMP-1"})["priority"] == "high"
    again = c.post(f"/api/v1/imports/{pv.json()['id']}/apply", json={})
    assert again.status_code == 422 and "already been applied" in again.json()["detail"]
    sources = {e["source"] for e in db.audit_log.find({"record_id": existing["id"], "action": "task_updated"})}
    assert sources == {f"import:{pv.json()['id']}"}


def test_csv_import_refuses_unknown_columns_and_oversized_files(app, platform, db, tid, admin):
    c = key_client(app, issue(platform, db, tid, admin))
    r = c.post("/api/v1/imports?object=tasks", content="account_id,title,colour\n", headers={"Content-Type": "text/csv"})
    assert r.status_code == 422 and "Unknown column" in r.json()["detail"]
    big = "account_id,title\n" + "".join(f"{customer(db)},Row {i}\n" for i in range(1001))
    r = c.post("/api/v1/imports?object=tasks", content=big, headers={"Content-Type": "text/csv"})
    assert r.status_code == 422 and "at most 1000 rows" in r.json()["detail"]
    ro = key_client(app, issue(platform, db, tid, admin, scopes={"tasks": "read"}, name="Read only"))
    assert ro.post("/api/v1/imports?object=tasks", content="account_id,title\n",
                   headers={"Content-Type": "text/csv"}).status_code == 403


def test_another_persons_import_is_not_visible(app, platform, db, tid, admin, client_for):
    c = key_client(app, issue(platform, db, tid, admin))
    pv = c.post("/api/v1/imports?object=tasks", content=f"account_id,title\n{customer(db)},One\n",
                headers={"Content-Type": "text/csv"}).json()
    csm = client_for("csu_csm1")
    assert csm.get(f"/api/v1/imports/{pv['id']}").status_code == 404
