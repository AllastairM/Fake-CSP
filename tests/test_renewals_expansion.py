"""Guide Phase 7: renewal assessments (linked to, never duplicating, CRM renewals), expansion signals and CSQLs
(exactly one CRM opportunity each). mongomock + fake CRM."""
from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from csp import access
from csp.integration import outbox, sync
from csp.security import Forbidden
from csp.services import Invalid, customers, expansion, renewals, revenue

from .conftest import csrf_of

COMMERCIAL = ("current_arr_usd", "expected_arr_usd", "renewal_date", "outcome", "forecast_confidence", "arr_usd")


@pytest.fixture
def app(app_factory):
    return app_factory()


def _login(app, uid):
    c = TestClient(app)
    assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False).status_code == 303
    return c


def _post(c, path, **data):
    return c.post(path, data={"csrf_token": csrf_of(c, "/accounts"), **data}, follow_redirects=False)


def _ctx(app, db, user, uid, account_id):
    u = user(uid)
    grant = access.grant_for(db, app.state.crm, u)
    return u, grant, customers.get_account(db, grant, account_id)


def _assessment(**kw):
    form = {"risk": "medium", "confidence": "70", "sentiment": "neutral", "owner_id": "csu_csm1",
            "review_date": (date.today() + timedelta(days=14)).isoformat(), "strategy": "Exec review in January",
            "next_action": "Book the QBR", "notes": "", "version": "0"}
    return {**form, **kw}


# ---- renewal assessments -----------------------------------------------------------------------------------

def test_an_assessment_links_to_the_crm_renewal_and_copies_no_commercial_fields(app, db, user):
    c = _login(app, "csu_csm1")
    r = _post(c, "/accounts/acc_00112/renewals/ren_00084/assessment", **_assessment())
    assert r.status_code == 303
    doc = db.renewal_assessments.find_one({"crm_renewal_id": "ren_00084"})
    assert doc["account_id"] == "acc_00112" and doc["current_arr_ref"] == "crm_renewals:ren_00084"
    assert doc["version"] == 1 and doc["risk"] == "medium"
    assert not set(COMMERCIAL) & set(doc)
    assert db.renewal_assessment_history.count_documents({"crm_renewal_id": "ren_00084"}) == 1
    assert db.audit_log.find_one({"action": "renewal_assessed", "record_id": doc["_id"]})
    page = c.get("/accounts/acc_00112?tab=revenue").text
    assert 'id="ren-ren_00084"' in page and "Book the QBR" in page and "Update the assessment" in page


def test_one_assessment_per_crm_renewal_with_optimistic_locking(app, db, user):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00112")
    renewals.save(db, u, grant, acc, "ren_00084", _assessment())
    with pytest.raises(Invalid, match="while you were editing"):
        renewals.save(db, u, grant, acc, "ren_00084", _assessment(risk="high"))  # a second "new" assessment
    with pytest.raises(Invalid, match="changed this assessment"):
        renewals.save(db, u, grant, acc, "ren_00084", _assessment(risk="high", version="7"))
    renewals.save(db, u, grant, acc, "ren_00084", _assessment(risk="high", version="1"))
    assert db.renewal_assessments.count_documents({"crm_renewal_id": "ren_00084"}) == 1
    assert db.renewal_assessments.find_one({"crm_renewal_id": "ren_00084"})["version"] == 2
    assert [h["risk"] for h in renewals.history(db, "ren_00084")] == ["high", "medium"]


def test_the_crm_commercial_record_is_shown_live_not_stored(app, db, user):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00112")
    renewals.save(db, u, grant, acc, "ren_00084", _assessment())
    db.crm_renewals.update_one({"_id": "ren_00084"}, {"$set": {"record.expected_arr_usd": 12_345.0}})
    row = next(r for r in renewals.for_account(db, u, grant, acc) if r["id"] == "ren_00084")
    assert row["renewal"]["expected_arr_usd"] == 12_345.0 and row["assessment"]["risk"] == "medium"


def test_the_dashboard_lists_each_crm_renewal_once(app, db, user):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00112")
    renewals.save(db, u, grant, acc, "ren_00084", _assessment(risk="high"))
    vp = user("csu_vpcx")
    data = renewals.dashboard(db, access.grant_for(db, app.state.crm, vp), 3650)
    ids = [r["id"] for r in data["rows"]]
    crm_open = db.crm_renewals.count_documents({"deleted": False, "record.outcome": {"$in": ["Open", "Delayed"]}})
    assert len(ids) == len(set(ids)) == crm_open
    assert data["counts"]["by_risk"]["high"] == 1 and data["counts"]["assessed"] == 1
    html = _login(app, "csu_vpcx").get("/revenue/renewals?horizon=3650").text
    assert html.count("ren_00084") >= 1 and "Silverline" in html


def test_a_closed_crm_renewal_is_read_only(app, db, user):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00112")
    with pytest.raises(Invalid, match="read-only"):
        renewals.save(db, u, grant, acc, "ren_00083", _assessment())  # Renewed in the CRM
    page = _login(app, "csu_csm1").get("/accounts/acc_00112?tab=revenue").text
    assert "has closed this renewal (Renewed)" in page


def test_assessment_permissions_follow_role_and_assignment(app, db, user):
    _, grant2, acc = _ctx(app, db, user, "csu_csm2", "acc_00112")
    assert acc is None  # Sam's account is not in the other CSM's CRM grant
    exe, grant, acc = _ctx(app, db, user, "csu_ceo", "acc_00112")
    with pytest.raises(Forbidden):
        renewals.save(db, exe, grant, acc, "ren_00084", _assessment())  # executives read, never write
    lead, grant, acc = _ctx(app, db, user, "csu_vpcx", "acc_00112")
    renewals.save(db, lead, grant, acc, "ren_00084", _assessment())
    assert _post(_login(app, "csu_csm2"), "/accounts/acc_00112/renewals/ren_00084/assessment",
                 **_assessment(version="1")).status_code in (403, 404)


@pytest.mark.parametrize("field,text", [("notes", "Patient ID 4471 called about MRN 123456"),
                                        ("strategy", "Call 555-123-4567 first"),
                                        ("next_action", "Email jane.doe@example.org")])
def test_assessments_refuse_patient_and_personal_details(app, db, user, field, text):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00112")
    with pytest.raises(Invalid, match="looks like it contains"):
        renewals.save(db, u, grant, acc, "ren_00084", _assessment(**{field: text}))
    assert db.renewal_assessments.count_documents({}) == 0


def test_suggested_risk_is_labelled_rules_from_crm_and_health(app, db, user):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00112")
    row = next(r for r in renewals.for_account(db, u, grant, acc) if r["id"] == "ren_00084")
    s = row["suggestion"]
    assert s["risk"] in renewals.RISKS
    assert any(w["source"].startswith("CRM") and "Low" in w["text"] for w in s["reasons"])  # forecast confidence


# ---- expansion signals -------------------------------------------------------------------------------------

def test_signals_come_from_usage_renewals_and_labelled_ai(app, db, user):
    u, grant, _ = _ctx(app, db, user, "csu_vpcx", "acc_00001")
    sig = expansion.signals(db, grant)
    keys = {s["key"].split(":")[0] for s in sig}
    assert "renewal" in keys
    assert all(s["label"] in ("verified_fact", "ai_interpretation") for s in sig)
    uplift = next(s for s in sig if s["key"] == "renewal:ren_00001:uplift")
    assert uplift["account_id"] == "acc_00001" and uplift["label"] == "verified_fact"
    # a person without the CRM's commercial class gets no commercial signal
    ops, ops_grant, _ = _ctx(app, db, user, "csu_ops1", "acc_00001")
    assert not [s for s in expansion.signals(db, ops_grant) if s["key"].startswith("renewal:")]


def test_a_dismissed_signal_stays_dismissed_and_is_audited(app, db, user):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00001")
    expansion.dismiss_signal(db, u, grant, acc, "renewal:ren_00001:uplift", "Price rise only")
    s = next(s for s in expansion.signals(db, grant, ["acc_00001"]) if s["key"] == "renewal:ren_00001:uplift")
    assert s["state"] == "dismissed"
    assert db.audit_log.find_one({"action": "expansion_signal_dismissed"})


# ---- CSQLs -------------------------------------------------------------------------------------------------

def _product(db):
    return db.crm_products.find_one({"deleted": False})["_id"]


def _csql_form(db, **kw):
    form = {"name": "Silverline - extra sites", "type": "additional sites", "estimated_arr_usd": "18000",
            "expected_close_date": (date.today() + timedelta(days=60)).isoformat(), "additional_units": "2",
            "product_ids": [_product(db)], "business_need": "Two new hospitals join the network in Q2",
            "qualification_notes": "Agreed with the COO at the QBR",
            "m_identify_pain": "validated", "m_identify_pain_evidence": "Manual reporting across sites",
            "m_champion": "identified", "m_champion_evidence": "Director of operations",
            "m_economic_buyer": "identified", "m_economic_buyer_evidence": "COO signs",
            "m_metrics": "identified", "m_metrics_evidence": "Hours saved per site"}
    return {**form, **kw}


def _create(app, db, user, **kw):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00112")
    return u, grant, acc, expansion.create(db, u, grant, acc, _csql_form(db, **kw), {_product(db)})


def test_qualification_follows_the_configured_rules(app, db, user):
    u, grant, acc, q = _create(app, db, user, m_champion="unknown", estimated_arr_usd="500")
    check = expansion.qualification(db, q)
    assert not check["qualified"]
    failed = {c["key"] for c in check["checks"] if not c["ok"]}
    assert failed == {"arr", "components", "component:champion"}
    with pytest.raises(Invalid, match="not qualified yet"):
        expansion.submit(db, u, grant, acc, q["_id"])
    assert db.crm_outbox.count_documents({"kind": "csql"}) == 0


def test_a_csql_creates_exactly_one_crm_opportunity(app, db, user):
    crm = app.state.crm
    c = _login(app, "csu_csm1")
    r = _post(c, "/accounts/acc_00112/csqls", **_csql_form(db))
    assert r.status_code == 303
    cid = re.search(r"/csqls/(csq_[^/]+)$", r.headers["location"]).group(1)
    assert "Qualified" in c.get(r.headers["location"]).text
    # double click, two tabs: one CRM write is queued
    assert _post(c, f"/accounts/acc_00112/csqls/{cid}/submit").status_code == 303
    second = _post(c, f"/accounts/acc_00112/csqls/{cid}/submit")
    assert second.status_code in (303, 400)
    assert db.crm_outbox.count_documents({"kind": "csql", "idempotency_key": cid}) == 1
    entry = db.crm_outbox.find_one({"idempotency_key": cid})
    assert entry["body"]["originator_id"] == "usr_csm1" and entry["body"]["expansion_type"] == "Additional sites"
    assert outbox.deliver(db, crm) == {"sent": 1}
    q = db.csqls.find_one({"_id": cid})
    assert q["status"] == "created" and q["crm_opportunity_id"].startswith("opp_fake")
    # the write is replayed (a crash after the CRM answered): the CRM returns the same opportunity
    db.crm_outbox.update_one({"_id": entry["_id"]}, {"$set": {"status": "pending", "attempts": 0}})
    assert outbox.deliver(db, crm) == {"sent": 1}
    assert db.crm_outbox.find_one({"_id": entry["_id"]})["result"]["replayed"] is True
    opps = [o for o in crm._data["opportunities"] if o["csql_id"] == cid]
    assert len(opps) == 1 and opps[0]["id"] == q["crm_opportunity_id"]
    assert db.csqls.find_one({"_id": cid})["crm_opportunity_id"] == q["crm_opportunity_id"]
    # sync brings back the one Expansion opportunity
    sync.sync_object(db, crm, "opportunity")
    assert db.crm_opportunities.count_documents({"record.csql_id": cid}) == 1
    page = c.get(f"/accounts/acc_00112/csqls/{cid}").text
    assert q["crm_opportunity_id"] in page and "Qualification" in page


def test_won_and_lost_follow_the_crm_opportunity(app, db, user):
    crm = app.state.crm
    u, grant, acc, q = _create(app, db, user)
    expansion.submit(db, u, grant, acc, q["_id"])
    outbox.deliver(db, crm)
    opp_id = db.csqls.find_one({"_id": q["_id"]})["crm_opportunity_id"]
    crm.set_opportunity_stage(opp_id, "Closed Won")
    sync.sync_object(db, crm, "opportunity")
    revenue.on_crm_change(db, "opportunity", opp_id)  # what the inbox does on the change event
    got = db.csqls.find_one({"_id": q["_id"]})
    assert got["status"] == "won" and got["crm"]["stage"] == "Closed Won"
    assert db.audit_log.find_one({"action": "csql_won", "record_id": q["_id"]})
    # a missed event is caught up from the cache by the revenue job
    crm.set_opportunity_stage(opp_id, "Closed Lost", "Budget")
    sync.sync_object(db, crm, "opportunity")
    assert expansion.reconcile(db) == 1 and expansion.reconcile(db) == 0
    got = db.csqls.find_one({"_id": q["_id"]})
    assert got["status"] == "lost" and got["crm"]["loss_reason"] == "Budget"


def test_a_crm_rejection_returns_the_csql_to_draft_and_a_corrected_one_goes_once(app, db, user):
    crm = app.state.crm
    u, grant, acc, q = _create(app, db, user)
    expansion.submit(db, u, grant, acc, q["_id"])
    crm._accounts["acc_00112"]["account_type"] = "Former Customer"  # the CRM now refuses it
    assert outbox.deliver(db, crm) == {"failed": 1}
    got = db.csqls.find_one({"_id": q["_id"]})
    assert got["status"] == "draft" and "existing customer" in got["last_error"]
    assert expansion.reconcile(db) == 0  # the failure is applied once
    crm._accounts["acc_00112"]["account_type"] = "Customer"
    got = expansion.update(db, u, grant, acc, q["_id"], _csql_form(db, estimated_arr_usd="20000",
                                                                    version=str(got["version"])), {_product(db)})
    expansion.submit(db, u, grant, acc, q["_id"])
    assert db.crm_outbox.count_documents({"idempotency_key": q["_id"]}) == 1
    assert expansion.reconcile(db) == 0  # the old failure does not undo the new submission
    assert db.csqls.find_one({"_id": q["_id"]})["status"] == "submitted"
    assert outbox.deliver(db, crm) == {"sent": 1}
    assert db.csqls.find_one({"_id": q["_id"]})["status"] == "created"
    assert len([o for o in crm._data["opportunities"] if o["csql_id"] == q["_id"]]) == 1
    assert [o for o in crm._data["opportunities"] if o["csql_id"] == q["_id"]][0]["amount_usd"] == 20000


def test_a_failed_delivery_is_sent_again_with_the_same_key(app, db, user, monkeypatch):
    from csp.crm_client import CrmUnavailable
    crm = app.state.crm
    u, grant, acc, q = _create(app, db, user)
    expansion.submit(db, u, grant, acc, q["_id"])
    oid = db.csqls.find_one({"_id": q["_id"]})["submission"]["outbox_id"]
    db.crm_outbox.update_one({"_id": oid}, {"$set": {"attempts": outbox.MAX_ATTEMPTS - 1}})

    def down(*a, **k):
        raise CrmUnavailable("CRM down")
    monkeypatch.setattr(crm, "create_expansion", down)
    assert outbox.deliver(db, crm) == {"failed": 1}
    assert db.csqls.find_one({"_id": q["_id"]})["status"] == "failed"
    with pytest.raises(Invalid):
        expansion.update(db, u, grant, acc, q["_id"], _csql_form(db, version="9"), {_product(db)})
    monkeypatch.undo()
    expansion.resend(db, u, grant, acc, q["_id"])
    assert outbox.deliver(db, crm) == {"sent": 1}
    assert db.csqls.find_one({"_id": q["_id"]})["status"] == "created"
    assert db.crm_outbox.count_documents({"idempotency_key": q["_id"]}) == 1


def test_csql_text_bound_for_the_crm_is_screened(app, db, user):
    u, grant, acc = _ctx(app, db, user, "csu_csm1", "acc_00112")
    for field, text in (("business_need", "Patient ID 99812 needs access"), ("qualification_notes", "SSN 123-45-6789"),
                        ("m_champion_evidence", "jane.doe@example.org")):
        with pytest.raises(Invalid, match="looks like it contains"):
            expansion.create(db, u, grant, acc, _csql_form(db, **{field: text}), {_product(db)})
    assert db.csqls.count_documents({}) == 0


def test_csqls_only_on_active_customers_and_by_people_who_may_write(app, db, user):
    # Former Customer: no CSM is assigned one (CSP-D-195), so a CS Leader, who writes on every account, tries
    u, grant, acc = _ctx(app, db, user, "csu_vpcx", "acc_00142")
    with pytest.raises(Invalid, match="active customer"):
        expansion.create(db, u, grant, acc, _csql_form(db), {_product(db)})
    exe, grant, acc = _ctx(app, db, user, "csu_ceo", "acc_00112")
    with pytest.raises(Forbidden):
        expansion.create(db, exe, grant, acc, _csql_form(db), {_product(db)})
    assert _login(app, "csu_sup1").get("/accounts/acc_00112/csqls/new").status_code == 403


def test_withdraw_only_before_the_crm_has_it(app, db, user):
    crm = app.state.crm
    u, grant, acc, q = _create(app, db, user)
    expansion.withdraw(db, u, grant, acc, q["_id"], "Customer paused the project")
    assert db.csqls.find_one({"_id": q["_id"]})["status"] == "withdrawn"
    _, _, _, q2 = _create(app, db, user, name="Second")
    expansion.submit(db, u, grant, acc, q2["_id"])
    outbox.deliver(db, crm)
    with pytest.raises(Invalid, match="draft or failed"):
        expansion.withdraw(db, u, grant, acc, q2["_id"], "")


def test_executives_see_csqls_and_amounts_follow_the_crm_commercial_class(app, db, user):
    _, _, _, q = _create(app, db, user)
    exe = user("csu_ceo")  # Sales left the CSP (CSP-D-171); executives read CSQLs
    rows = expansion.visible_csqls(db, exe, access.grant_for(db, app.state.crm, exe))
    assert [r["_id"] for r in rows] == [q["_id"]] and rows[0]["estimated_arr_usd"] == 18000
    ops = user("csu_ops1")  # CS Ops: no commercial class in the CRM
    rows = expansion.visible_csqls(db, ops, access.grant_for(db, app.state.crm, ops))
    assert rows[0]["redacted"] and rows[0]["estimated_arr_usd"] is None
    html = _login(app, "csu_ceo").get("/revenue/expansion").text
    assert "Silverline - extra sites" in html


def test_intelligence_shows_cs_renewal_risk_and_csqls_as_verified_facts(app, db, user):
    from csp.services import intelligence
    u, grant, acc, _q = _create(app, db, user)
    renewals.save(db, u, grant, acc, "ren_00084", _assessment(risk="high", confidence="80"))
    from csp.db import utcnow
    facts, _ = intelligence.gather(db, db.crm_accounts.find_one({"_id": "acc_00112"}), utcnow(), 90)
    by = {f.key: f for f in facts}
    assert by["renewal_cs_risk"].display == "High (80% confident)"
    assert by["open_csqls"].value == 1
    assert all(name not in ("Renewal assessments", "Expansion activity and CSQLs")
               for name, _ in intelligence.FUTURE_SOURCES)
