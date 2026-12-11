"""Guide Phase 8: condition rules (PRD 11.2) and the workflow events that start automations and playbooks
(PRD 11.1)."""
from datetime import date, timedelta

import pytest

from csp import access
from csp.db import utcnow
from csp.services import Invalid, conditions, events, expansion

ACC = "acc_00112"


def _r(field, op, value=None):
    return {"field": field, "op": op, "value": value}


CTX = {"account": {"industry": "Healthcare", "arr_usd": 120000, "region": "EMEA"},
       "health": {"status": "At Risk", "score": 48, "trend": "down"}, "usage": {"trend_pct": -15},
       "renewal": {}, "plan": {}, "event": {"status": "At Risk"}}


@pytest.mark.parametrize("rule, expected", [
    (_r("health.status", "eq", "At Risk"), True), (_r("health.status", "ne", "At Risk"), False),
    (_r("health.score", "gt", 40), True), (_r("health.score", "lt", 40), False),
    (_r("account.industry", "contains", "health"), True), (_r("account.industry", "not_contains", "Fin"), True),
    (_r("renewal.days_to_renewal", "empty"), True), (_r("renewal.days_to_renewal", "not_empty"), False),
    (_r("usage.trend_pct", "lt", -10), True), (_r("health.status", "eq", "at risk"), True),
])
def test_each_operator(rule, expected):
    group = conditions.validate({"match": "all", "rules": [rule]})
    assert conditions.evaluate(group, CTX) is expected


def test_and_or_groups_nest():
    g = conditions.validate({"match": "any", "rules": [
        _r("health.status", "eq", "Critical"),
        {"match": "all", "rules": [_r("health.trend", "eq", "down"), _r("usage.trend_pct", "lt", -10)]}]})
    assert conditions.evaluate(g, CTX)
    g["rules"][1]["rules"][0]["value"] = "up"
    assert not conditions.evaluate(g, CTX)
    assert conditions.evaluate(conditions.empty(), CTX)  # no rules: always


def test_validation_limits():
    with pytest.raises(Invalid):
        conditions.validate({"match": "some", "rules": []})
    with pytest.raises(Invalid):
        conditions.validate({"rules": [_r("account.secret", "eq", "x")]})
    with pytest.raises(Invalid):
        conditions.validate({"rules": [_r("health.score", "gt", "lots")]})
    with pytest.raises(Invalid):
        conditions.validate({"rules": [_r("health.status", "eq", "")]})
    deep = {"match": "all", "rules": [{"match": "all", "rules": [{"match": "all", "rules": [
        {"match": "all", "rules": [_r("health.status", "eq", "Critical")]}]}]}]}
    with pytest.raises(Invalid, match="nest"):
        conditions.validate(deep)
    with pytest.raises(Invalid, match="at most"):
        conditions.validate({"rules": [_r("health.score", "gt", i) for i in range(26)]})
    assert conditions.from_form({"c_match": "any", "c_field_1": "health.status", "c_op_1": "eq",
                                 "c_value_1": "Critical", "c_field_2": ""}) == {
        "match": "any", "rules": [_r("health.status", "eq", "Critical")]}
    with pytest.raises(Invalid, match="JSON"):
        conditions.from_form({"c_json": "{not json"})


def test_explanations_hide_commercial_values_from_those_who_cannot_see_them():
    g = conditions.validate({"rules": [_r("account.arr_usd", "gt", 100000), _r("health.score", "lt", 50)]})
    hidden = conditions.explain(g, CTX, commercial=False)
    assert hidden[0]["seen"] == "[commercial]" and hidden[0]["holds"] is True
    assert hidden[1]["seen"] == 48
    assert conditions.explain(g, CTX, commercial=True)[0]["seen"] == 120000


def test_context_reads_the_csp_cache(app_factory, db):
    app_factory()
    ctx = conditions.context(db, ACC, {"type": "x"}, date(2026, 12, 11))
    assert ctx["account"]["display_name"] and ctx["event"]["type"] == "x"
    assert set(ctx) == {"event", "account", "health", "renewal", "usage", "plan", "survey"}
    assert ctx["survey"]["responded"] == "No"  # no survey responses in the seed (Phase 9)


# ---- producers --------------------------------------------------------------------------------

def _doc(rid, account_id, version, **record):
    return {"_id": rid, "account_id": account_id, "version": version, "record": record}


def test_no_events_during_the_initial_load(app_factory, db):
    app_factory(sync_cache=False)
    events.on_cache_change(db, "subscription", None, _doc("sub_1", ACC, 1, status="Active"), "inserted")
    assert db.workflow_events.count_documents({"type": "subscription.changed"}) == 0


def test_cache_changes_become_events(app_factory, db):
    app_factory()  # synced once, so changes now count
    before = _doc("sub_1", ACC, 1, status="Active", quantity=10, product_id="prd_1", end_date="2027-01-01")
    events.on_cache_change(db, "subscription", before, {**before, "version": 2}, "updated")
    assert db.workflow_events.count_documents({"type": "subscription.changed"}) == 0  # nothing that matters moved
    after = {**before, "version": 3, "record": {**before["record"], "quantity": 4}}
    events.on_cache_change(db, "subscription", before, after, "updated")
    events.on_cache_change(db, "subscription", before, after, "updated")  # redelivered
    assert db.workflow_events.count_documents({"type": "subscription.changed"}) == 1
    u0 = _doc(ACC, ACC, 1, trend_pct=-4)
    events.on_cache_change(db, "usage_summary", u0, {**u0, "version": 2, "record": {"trend_pct": -12}}, "updated")
    u1 = {**u0, "version": 3, "record": {"trend_pct": -20}}
    events.on_cache_change(db, "usage_summary", {**u0, "record": {"trend_pct": -12}}, u1, "updated")
    assert db.workflow_events.count_documents({"type": "usage.declined"}) == 1  # crossing the line, once
    s0 = _doc(ACC, ACC, 1, escalations_open=0, open_by_severity={"Critical": 0})
    s1 = {**s0, "version": 2, "record": {"escalations_open": 1, "open_by_severity": {"Critical": 0}}}
    events.on_cache_change(db, "support_summary", s0, s1, "updated")
    assert db.workflow_events.find_one({"type": "support.escalated"})["kind"] == "escalation"
    events.on_cache_change(db, "account", None, _doc("acc_new", None, 1, display_name="New Co"), "inserted")
    assert db.workflow_events.count_documents({"type": "account.created", "account_id": "acc_new"}) == 1
    events.on_cache_change(db, "subscription", before, {**after, "version": 9}, "stale")
    assert db.workflow_events.count_documents({"type": "subscription.changed"}) == 1


def test_renewal_scan_fires_once_per_threshold(app_factory, db):
    app_factory()
    r = db.crm_renewals.find_one({"record.outcome": "Open"})
    when = date.fromisoformat(r["record"]["renewal_date"][:10])
    mine = {"renewal_id": r["_id"]}
    events.renewal_scan(db, [90, 60, 30], when - timedelta(days=80))
    assert db.workflow_events.count_documents(mine) == 1
    events.renewal_scan(db, [90, 60, 30], when - timedelta(days=79))
    assert db.workflow_events.count_documents(mine) == 1  # once per threshold
    events.renewal_scan(db, [90, 60, 30], when - timedelta(days=50))
    assert {e["kind"] for e in db.workflow_events.find(mine)} == {"90_days", "60_days"}


def test_csql_created_launches_the_expansion_playbook(app_factory, db, user):
    app = app_factory()
    sam = user("csu_csm1")
    grant = access.grant_for(db, app.state.crm, sam)
    account = {"id": ACC, **db.crm_accounts.find_one({"_id": ACC})["record"]}
    from tests.test_renewals_expansion import _csql_form, _product
    expansion.create(db, sam, grant, account, _csql_form(db), {_product(db)})
    assert db.workflow_events.count_documents({"type": "csql.created", "account_id": ACC}) == 1
    out = events.consume(db, "w")
    assert out["playbooks_launched"] == 1
    assert db.playbook_executions.find_one({"account_id": ACC})["template_name"] == "Expansion Opportunity"


def test_events_are_leased_so_two_workers_do_not_take_the_same_one(app_factory, db):
    app_factory()
    events.emit(db, "renewal.approaching", ACC, {"kind": "90_days"}, "lease-test")
    ev = db.workflow_events.find_one_and_update({"dedupe_key": "lease-test"}, {"$set": {
        "lease_owner": "other", "lease_expires_at": utcnow() + timedelta(minutes=5)}})
    assert ev is not None
    before = db.workflow_events.count_documents({"processed_at": None})
    events.consume(db, "me")
    assert db.workflow_events.find_one({"dedupe_key": "lease-test"})["processed_at"] is None
    events.consume(db, "me", lambda: utcnow() + timedelta(minutes=6))  # the other worker died
    assert db.workflow_events.find_one({"dedupe_key": "lease-test"})["processed_at"] is not None
    assert before >= 1


def test_step_logs_record_the_values_seen_with_commercial_values_masked():
    g = conditions.validate({"rules": [_r("account.arr_usd", "gt", 100000), _r("health.status", "eq", "Critical"),
                                       _r("renewal.days_to_renewal", "lt", 90)]})
    line = conditions.saw(g, CTX)
    assert line == ("✓ Account: ARR (USD) is greater than 100000 (saw [commercial]); "
                    "✕ Health: status equals Critical (saw At Risk); "
                    "✕ Renewal: days until the next renewal is less than 90 (saw nothing)")
