"""Guide Phase 7: revenue formulas, periods, snapshots, closing, late corrections and access.
The formula cases are read from docs/phase-7/REVENUE_RULES.md. mongomock + fake CRM."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from csp import access
from csp.security import Forbidden
from csp.services import Invalid, expansion, revenue

from .conftest import csrf_of

RULES = Path(__file__).resolve().parents[1] / "docs" / "phase-7" / "REVENUE_RULES.md"
CASES = json.loads(re.search(r"```json\n(.*?)```", RULES.read_text(encoding="utf-8"), re.S).group(1))


def _login(app, uid):
    c = TestClient(app)
    assert c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False).status_code == 303
    return c


def _user(db, uid):
    from csp.security import CurrentUser
    return CurrentUser.from_doc(db.users.find_one({"_id": uid}))


def _at(y, m, d, h=12):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


# ---- the formulas (defined test cases) ------------------------------------------------------------------

@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_revenue_formula_cases_from_the_rules(case):
    figs = [revenue.account_figures(a["starting_arr"], a["movements"], a.get("adjustments", 0.0))
            for a in case["accounts"]]
    total = revenue.combine(figs)
    for key, want in case["expected"].items():
        got = total[key]
        if want is None:
            assert got is None, (key, got)
        elif key in ("grr", "nrr"):
            assert got == pytest.approx(want, abs=5e-7), (key, got)
        else:
            assert got == pytest.approx(want, abs=0.005), (key, got)


def test_the_rules_table_and_the_test_cases_list_the_same_cases():
    table = re.findall(r"^\| (RC-\d+) \|", RULES.read_text(encoding="utf-8"), re.M)
    assert table == [c["id"] for c in CASES] and len(table) >= 10


def test_ratios_are_not_applicable_without_a_cohort_and_never_averaged():
    assert revenue.ratios(revenue.account_figures(0, [])) == (None, None)
    small = revenue.account_figures(10_000, [{"type": "churn", "arr_usd": -10_000}])      # 0% on its own
    big = revenue.account_figures(990_000, [])                                            # 100% on its own
    assert revenue.combine([small, big])["grr"] == pytest.approx(0.99)  # weighted by ARR, not (0 + 1) / 2


def test_movements_with_the_wrong_sign_are_reported_as_data_issues():
    assert revenue.movement_issues({"type": "churn", "arr_usd": 500}) == "churn movement is positive"
    assert revenue.movement_issues({"type": "new", "arr_usd": -1}) == "new movement is negative"
    assert revenue.movement_issues({"type": "expansion", "arr_usd": None}) == "no ARR amount"
    assert revenue.movement_issues({"type": "contraction", "arr_usd": -5}) is None


@pytest.mark.parametrize("kind,label,first,last", [
    ("month", "2026-02", date(2026, 2, 1), date(2026, 2, 28)), ("month", "2028-02", date(2028, 2, 1), date(2028, 2, 29)),
    ("month", "2026-12", date(2026, 12, 1), date(2026, 12, 31)), ("quarter", "2026-Q4", date(2026, 10, 1),
                                                                  date(2026, 12, 31)),
    ("quarter", "2027-Q1", date(2027, 1, 1), date(2027, 3, 31)), ("year", "2026", date(2026, 1, 1), date(2026, 12, 31))])
def test_period_bounds_are_calendar_periods(kind, label, first, last):
    assert revenue.bounds(kind, label) == (first, last)
    assert revenue.period_of(kind, first) == revenue.period_of(kind, last) == label


def test_period_lists_cover_the_range_in_order():
    assert revenue.periods("quarter", date(2025, 12, 1), date(2026, 12, 11)) == [
        "2025-Q4", "2026-Q1", "2026-Q2", "2026-Q3", "2026-Q4"]
    assert revenue.periods("month", date(2026, 11, 30), date(2027, 1, 1)) == ["2026-11", "2026-12", "2027-01"]


def test_money_and_ratios_display():
    from csp.web.deps import money, pct
    assert [money(v) for v in (-0.0, -0.3, 0, -5900, 1234.5)] == ["$0", "$0", "$0", "−$5,900", "$1,234"]
    assert money(-0.01, 2) == "−$0.01" and money(None) == "—"
    assert pct(None) == "Not applicable" and pct(0.92631) == "92.6%"


# ---- snapshots on the synced CRM data ------------------------------------------------------------------

@pytest.fixture
def app(app_factory):
    return app_factory()  # start-up builds snapshots and closes the periods that have ended


def _company(db, kind, period):
    return db.revenue_snapshots.find_one({"_id": f"{kind}:{period}:company:all"})


def _ordered(db, kind):
    return [p["period"] for p in db.revenue_periods.find({"kind": kind}).sort("start", 1)]


def test_start_up_builds_snapshots_and_closes_ended_periods(app, db):
    assert db.revenue_snapshots.count_documents({}) > 100
    today = datetime.now(timezone.utc).date()
    current = revenue.period_of("month", today)
    cur = db.revenue_periods.find_one({"_id": f"month:{current}"})
    assert cur["status"] == "open" and _company(db, "month", current)["in_progress"] is True
    closed = list(db.revenue_periods.find({"status": "closed"}))
    assert closed and all(p["end"] < today.isoformat() for p in closed)
    assert all(s["frozen"] and s["complete"] for s in db.revenue_snapshots.find({"period": {"$in": [
        p["period"] for p in closed if p["kind"] == "month"]}, "kind": "month"}))
    assert db.audit_log.count_documents({"action": "revenue_period_closed"}) == len(closed)


def test_each_period_starts_where_the_last_ended_and_reconciles_with_the_ledger(app, db):
    for kind in revenue.KINDS:
        rows = [_company(db, kind, p) for p in _ordered(db, kind)]
        for before, after in zip(rows, rows[1:], strict=False):
            assert after["starting_arr"] == before["ending_arr"]
        for s in rows:
            assert s["ending_arr"] == pytest.approx(s["starting_arr"] + s["new_arr"] + s["expansion_arr"]
                                                    - s["contraction_arr"] - s["churn_arr"] + s["adjustments_arr"])
            assert abs(s["unexplained_arr"]) < 1  # one cent of rounding in the CRM seed (acc_00016), shown
    # today's ending ARR equals today's active subscription ARR in the CRM
    subs = sum(d["record"]["arr_usd"] for d in db.crm_subscriptions.find({"deleted": False, "record.status": "Active"}))
    latest = _company(db, "quarter", _ordered(db, "quarter")[-1])
    assert latest["ending_arr"] + latest["unexplained_arr"] == pytest.approx(subs, abs=0.005)


def test_movements_drive_every_type_and_retention(app, db):
    year = _company(db, "year", "2026")
    assert year["new_arr"] > 0 and year["expansion_arr"] == pytest.approx(21_800)
    assert year["contraction_arr"] == pytest.approx(5_900) and year["churn_arr"] == pytest.approx(70_600)
    assert year["churned_logos"] == 2 and 0 < year["grr"] < 1 and year["grr"] < year["nrr"]
    assert year["grr"] == pytest.approx((year["cohort_starting_arr"] - year["cohort_lost_arr"])
                                        / year["cohort_starting_arr"], abs=1e-6)


def test_scopes_add_up_to_the_company(app, db):
    q = _ordered(db, "quarter")[-1]
    company = _company(db, "quarter", q)
    for scope in ("segment", "csm", "account"):
        rows = list(db.revenue_snapshots.find({"kind": "quarter", "period": q, "scope": scope}))
        assert rows and sum(r["ending_arr"] for r in rows) == pytest.approx(company["ending_arr"])
        assert revenue.combine(rows)["grr"] == pytest.approx(company["grr"])


SUMMED = ("starting_arr", "new_arr", "expansion_arr", "contraction_arr", "churn_arr", "adjustments_arr", "ending_arr",
          "unexplained_arr")


def _sums_match(rows, whole):
    for k in SUMMED:
        assert sum(r[k] for r in rows) == pytest.approx(whole[k], abs=0.02), k


def test_products_add_up_to_the_company_and_each_account_in_every_period(app, db):
    inp = revenue._inputs(db, "employee_band")
    assert not inp["issues"]  # the seed ledger, split by product, agrees with the subscriptions (Fake-CRM T-29)
    for kind in revenue.KINDS:
        for q in _ordered(db, kind):
            rows = list(db.revenue_snapshots.find({"kind": kind, "period": q, "scope": "product"}))
            company = _company(db, kind, q)
            if company is None:
                continue
            assert rows and revenue.UNASSIGNED not in {r["scope_id"] for r in rows}
            _sums_match(rows, company)
            assert all(abs(r["unexplained_arr"]) < 0.01 for r in rows)
            for acc in db.revenue_snapshots.find({"kind": kind, "period": q, "scope": "account"}):
                _sums_match(list(acc["products"].values()), acc)
    catalog = {d["_id"]: d["record"]["name"] for d in db.crm_products.find({"deleted": False})}
    for r in db.revenue_snapshots.find({"scope": "product"}):
        assert r["scope_name"] == catalog[r["scope_id"]]  # named from the CRM product catalog


def _sub(db, sid, account_id, product_id, arr):
    from csp.integration import cache
    cache.upsert(db, "subscription", {"id": sid, "version": 1, "updated_at": "2026-12-10T00:00:00Z", "deleted": False,
                                      "record": {"id": sid, "account_id": account_id, "product_id": product_id,
                                                 "arr_usd": arr, "status": "Active"}}, "event")


def test_a_product_ratio_uses_only_accounts_that_had_the_product(app, db):
    """A cross-sell is expansion for the account but outside the new product's cohort; a contraction on a product
    the account had counts against that product."""
    acc = next(a for a in db.revenue_snapshots.find({"kind": "quarter", "period": "2026-Q4", "scope": "account"})
               if a["cohort_starting_arr"] > 0 and a["products"])
    aid = acc["scope_id"]
    had = sorted(acc["products"])
    catalog = sorted({d["record"]["product_id"] for d in db.crm_subscriptions.find({"deleted": False})})
    new_pid = next(p for p in catalog if p not in had)
    _sub(db, "sub_cross01", aid, new_pid, 3000.0)
    assert _bump(db, aid, -1000) in had
    shrunk = _bump(db, aid, 0)
    _move(db, "arm_cross01", aid, "expansion", 3000.0, "2026-11-15", version=1, products={new_pid: 3000.0})
    _move(db, "arm_shrink01", aid, "contraction", -1000.0, "2026-11-16", version=1, products={shrunk: -1000.0})
    revenue.refresh(db)
    a = db.revenue_snapshots.find_one({"_id": f"quarter:2026-Q4:account:{aid}"})
    cross, kept = a["products"][new_pid], a["products"][shrunk]
    assert cross["starting_arr"] == 0 and cross["expansion_arr"] == 3000 and cross["cohort_starting_arr"] == 0
    assert kept["cohort_contraction_arr"] == pytest.approx(acc["products"][shrunk]["cohort_contraction_arr"] + 1000)
    assert a["cohort_expansion_arr"] == pytest.approx(acc["cohort_expansion_arr"] + 3000)  # the account's NRR counts it
    _sums_match(list(a["products"].values()), a)
    assert abs(a["unexplained_arr"]) < 0.01 and all(abs(u["unexplained_arr"]) < 0.01 for u in a["products"].values())


def test_arr_the_crm_did_not_split_is_flagged_and_shown_as_no_product(app, db):
    aid = db.crm_subscriptions.find_one({"deleted": False, "record.status": "Active"})["record"]["account_id"]
    _bump(db, aid, 700)
    _move(db, "arm_nosplit01", aid, "expansion", 700.0, "2026-11-20", version=1)
    revenue.refresh(db)
    issues = revenue._inputs(db, "employee_band")["issues"]
    assert {"account_id": aid, "movement_id": "arm_nosplit01", "issue": "no product split recorded"} in issues
    rows = list(db.revenue_snapshots.find({"kind": "quarter", "period": "2026-Q4", "scope": "product"}))
    none = next(r for r in rows if r["scope_id"] == revenue.UNASSIGNED)
    assert none["scope_name"] == "No product recorded" and none["expansion_arr"] == 700
    _sums_match(rows, _company(db, "quarter", "2026-Q4"))  # still adds up: the ARR is shown, not lost


def test_a_late_correction_that_only_moves_arr_between_products_is_carried(app, db):
    closed = db.revenue_periods.find_one({"_id": "quarter:2026-Q3"})
    mid, old = next((k, v) for k, v in closed["movements"].items() if len(v["products"]) >= 2)
    a, b = sorted(old["products"])[:2]
    shift = 400.0
    for pid, delta in ((a, -shift), (b, shift)):
        sub = db.crm_subscriptions.find_one({"account_id": old["account_id"], "deleted": False,
                                             "record.status": "Active", "record.product_id": pid})
        db.crm_subscriptions.update_one({"_id": sub["_id"]}, {"$inc": {"record.arr_usd": delta}})
    lines = dict(old["products"])
    lines[a] -= shift
    lines[b] += shift
    day = db.crm_arr_movements.find_one({"_id": mid})["record"]["date"]
    _move(db, mid, old["account_id"], old["type"], old["arr_usd"], day, products=lines)
    frozen = {d["_id"]: d for d in db.revenue_snapshots.find({"kind": "quarter", "period": "2026-Q3"})}
    revenue.refresh(db)
    assert {d["_id"]: d for d in db.revenue_snapshots.find({"kind": "quarter", "period": "2026-Q3"})} == frozen
    q4 = _company(db, "quarter", "2026-Q4")
    assert q4["adjustments_arr"] == 0 and [x["products"] for x in q4["adjustments"]] == [{a: -shift, b: shift}]
    by = {r["scope_id"]: r for r in db.revenue_snapshots.find({"kind": "quarter", "period": "2026-Q4",
                                                                "scope": "product"})}
    assert by[a]["adjustments_arr"] == pytest.approx(-shift) and by[b]["adjustments_arr"] == pytest.approx(shift)
    assert all(abs(r["unexplained_arr"]) < 0.01 for r in by.values())  # explained, so nothing unexplained
    assert db.revenue_adjustments.count_documents({"kind": "quarter", "movement_id": mid, "arr_usd": 0}) == 1
    revenue.refresh(db)
    assert db.revenue_adjustments.count_documents({"kind": "quarter", "movement_id": mid}) == 1


def test_recomputing_is_idempotent(app, db):
    before = {d["_id"]: d for d in db.revenue_snapshots.find({})}
    out = revenue.refresh(db)
    assert out["written"] == 0 and out["unchanged"] == len([d for d in before.values() if not d["frozen"]])
    assert {d["_id"]: d for d in db.revenue_snapshots.find({})} == before


def _move(db, mid, account_id, kind, amount, day, version=2, products=None):
    """A CRM movement as the cache holds it; `products` is its product split ({product_id: ARR})."""
    from csp.integration import cache
    lines = [{"product_id": k, "arr_usd": v} for k, v in (products or {}).items()] or None
    cache.upsert(db, "arr_movement", {"id": mid, "version": version, "updated_at": "2026-12-10T00:00:00Z",
                                      "deleted": False, "record": {"id": mid, "account_id": account_id, "type": kind,
                                                                   "arr_usd": amount, "date": day,
                                                                   "products": lines}}, "event")


def _bump(db, account_id, extra) -> str:
    """Raise one of the account's active subscriptions, as the CRM does with a movement; returns its product."""
    sub = db.crm_subscriptions.find_one({"account_id": account_id, "deleted": False, "record.status": "Active"},
                                        sort=[("_id", 1)])
    db.crm_subscriptions.update_one({"_id": sub["_id"]}, {"$inc": {"record.arr_usd": extra}})
    return sub["record"]["product_id"]


def test_a_closed_period_never_changes_and_a_late_correction_is_carried_forward_once(app, db):
    closed = db.revenue_periods.find_one({"_id": "quarter:2026-Q3"})
    assert closed["status"] == "closed"
    frozen = {d["_id"]: d for d in db.revenue_snapshots.find({"kind": "quarter", "period": "2026-Q3"})}
    # the CRM corrects Q3: one movement changes, one is added; it updates the subscriptions to match, as it would
    mid, old = next((k, v) for k, v in closed["movements"].items() if db.crm_subscriptions.find_one(
        {"account_id": v["account_id"], "deleted": False, "record.status": "Active"}))
    pid_a, pid_b = _bump(db, old["account_id"], 1000), _bump(db, "acc_00073", 2500)
    lines = dict(old["products"])
    lines[pid_a] = lines.get(pid_a, 0.0) + 1000
    day = db.crm_arr_movements.find_one({"_id": mid})["record"]["date"]
    _move(db, mid, old["account_id"], old["type"], old["arr_usd"] + 1000, day, products=lines)
    _move(db, "arm_late01", "acc_00073", "expansion", 2500.0, "2026-09-15", version=1, products={pid_b: 2500.0})
    revenue.refresh(db)
    assert {d["_id"]: d for d in db.revenue_snapshots.find({"kind": "quarter", "period": "2026-Q3"})} == frozen
    q4 = _company(db, "quarter", "2026-Q4")
    assert q4["adjustments_arr"] == pytest.approx(3500)
    assert {(a["movement_id"], a["change"], a["original_period"]) for a in q4["adjustments"]} == {
        (mid, "changed", "2026-Q3"), ("arm_late01", "added", "2026-Q3")}
    assert q4["grr"] == pytest.approx((q4["cohort_starting_arr"] - q4["cohort_lost_arr"]) / q4["cohort_starting_arr"])
    assert abs(q4["unexplained_arr"]) < 1  # the adjustment explains the difference
    assert db.revenue_adjustments.count_documents({"kind": "quarter"}) == 2
    revenue.refresh(db)
    assert db.audit_log.count_documents({"action": "revenue_adjustment_detected",
                                         "detail.kind": "quarter"}) == 2  # recorded once
    # Q4 closes with the adjustment; Q1 does not count it again
    db.sync_checkpoints.update_one({"_id": "arr_movement"}, {"$set": {"watermark": "2027-01-20T00:00:00Z"}})
    revenue.close(db, "quarter", "2026-Q4", now=_at(2027, 1, 21))
    assert db.revenue_periods.find_one({"_id": "quarter:2026-Q4"})["absorbed"] == {
        f"2026-Q3|{mid}": 1000.0, "2026-Q3|arm_late01": 2500.0,  # per movement, and per product
        f"2026-Q3|{mid}|{pid_a}": 1000.0, f"2026-Q3|arm_late01|{pid_b}": 2500.0}
    revenue.refresh(db, _at(2027, 1, 21))
    assert _company(db, "quarter", "2027-Q1")["adjustments_arr"] == 0
    # a further change to the same movement carries only the new difference
    assert _bump(db, old["account_id"], 500) == pid_a
    lines[pid_a] += 500
    _move(db, mid, old["account_id"], old["type"], old["arr_usd"] + 1500, day, version=3, products=lines)
    revenue.refresh(db, _at(2027, 1, 21))
    assert _company(db, "quarter", "2027-Q1")["adjustments_arr"] == pytest.approx(500)


def test_a_removed_movement_in_a_closed_period_is_a_negative_adjustment(app, db):
    closed = db.revenue_periods.find_one({"_id": "month:2026-10"})
    mid, old = next(iter(closed["movements"].items()))
    from csp.integration import cache
    cache.mark_deleted(db, "arr_movement", mid)
    revenue.refresh(db)
    open_month = next(p for p in _ordered(db, "month") if db.revenue_periods.find_one({"_id": f"month:{p}"})["status"]
                      != "closed")
    adj = _company(db, "month", open_month)["adjustments"]
    assert [(a["movement_id"], a["change"], a["arr_usd"]) for a in adj] == [(mid, "removed", -old["arr_usd"])]


def test_periods_close_only_when_ended_synced_past_and_in_order(app, db):
    later = _at(2027, 1, 3)
    dec = db.revenue_periods.find_one({"_id": "month:2026-12"})
    db.sync_checkpoints.update_one({"_id": "arr_movement"}, {"$set": {"watermark": "2026-12-30T00:00:00Z"}})
    assert revenue.closable(db, dec, _at(2026, 12, 20), 5) == "the period has not ended"
    assert revenue.closable(db, dec, later, 5) == "ARR movements have not synced past the period end"
    db.sync_checkpoints.update_one({"_id": "arr_movement"}, {"$set": {"watermark": "2027-01-02T00:00:00Z"}})
    assert revenue.closable(db, dec, later, 5) == "the period closes 5 days after it ends"
    assert revenue.closable(db, dec, _at(2027, 1, 7), 5) is None
    revenue.refresh(db, later)
    jan = db.revenue_periods.find_one({"_id": "month:2027-01"})
    assert revenue.closable(db, jan, _at(2027, 2, 20), 0) == "ARR movements have not synced past the period end"
    db.sync_checkpoints.update_one({"_id": "arr_movement"}, {"$set": {"watermark": "2027-02-02T00:00:00Z"}})
    assert revenue.closable(db, jan, _at(2027, 2, 20), 0) == "the period before it is still open"


def test_cs_ops_can_close_an_ended_period_early_and_others_cannot(app, db):
    db.sync_checkpoints.update_one({"_id": "arr_movement"}, {"$set": {"watermark": "2027-01-02T00:00:00Z"}})
    with pytest.raises(Forbidden):
        revenue.close(db, "month", "2026-12", _user(db, "csu_csm1"), now=_at(2027, 1, 2), ignore_grace=True)
    with pytest.raises(Invalid, match="has not ended"):
        revenue.close(db, "month", "2026-12", _user(db, "csu_ops1"), now=_at(2026, 12, 30), ignore_grace=True)
    out = revenue.close(db, "month", "2026-12", _user(db, "csu_ops1"), now=_at(2027, 1, 2), ignore_grace=True)
    assert out["snapshots"] > 0 and db.revenue_periods.find_one({"_id": "month:2026-12"})["closed_by"] == "csu_ops1"
    with pytest.raises(Invalid, match="already closed"):
        revenue.close(db, "month", "2026-12", _user(db, "csu_ops1"), now=_at(2027, 1, 2), ignore_grace=True)


def test_an_interrupted_close_is_finished_by_the_next_run_and_a_live_lease_blocks_a_second(app, db):
    db.sync_checkpoints.update_one({"_id": "arr_movement"}, {"$set": {"watermark": "2027-01-02T00:00:00Z"}})
    now = _at(2027, 1, 10)
    revenue.refresh(db, now)
    db.revenue_periods.update_one({"_id": "month:2026-12"}, {"$set": {"status": "closing",
                                                                       "lease_until": now + timedelta(minutes=5)}})
    with pytest.raises(Invalid, match="being closed"):
        revenue.close(db, "month", "2026-12", now=now)
    dec = next(r for r in revenue.compute(db, "month", now) if r["period"]["period"] == "2026-12")
    assert dec["frozen"] is False  # a half-closed period still counts as open
    db.revenue_periods.update_one({"_id": "month:2026-12"}, {"$set": {"lease_until": now - timedelta(minutes=1)}})
    assert "month:2026-12" in revenue.auto_close(db, now)
    assert db.revenue_periods.find_one({"_id": "month:2026-12"})["status"] == "closed"


def test_the_revenue_job_stops_at_a_period_another_process_is_closing(app, db):
    """Seen in the V2 Phase 9 rehearsal (CSP-D-187): the worker's first run met a period that a web process was
    closing at start-up and failed. It now stops there and leaves that period, and the ones after it, to the
    process that holds the lease."""
    db.sync_checkpoints.update_one({"_id": "arr_movement"}, {"$set": {"watermark": "2027-01-02T00:00:00Z"}})
    now = _at(2027, 1, 10)
    revenue.refresh(db, now)
    still_open = [p["_id"] for p in db.revenue_periods.find({"kind": "month", "status": {"$ne": "closed"}})
                  .sort("start", 1)]
    first = still_open[0]
    closed_before = db.revenue_periods.count_documents({"kind": "month", "status": "closed"})
    db.revenue_periods.update_one({"_id": first}, {"$set": {"status": "closing",
                                                              "lease_until": now + timedelta(minutes=5)}})
    revenue.run(db, lambda: now)  # no exception
    assert not any(p.startswith("month:") for p in revenue.auto_close(db, now))
    assert db.revenue_periods.find_one({"_id": first})["status"] == "closing"
    assert db.revenue_periods.count_documents({"kind": "month", "status": "closed"}) == closed_before
    assert len(still_open) > 1  # later months were closable and were left to the lease holder
    with pytest.raises(Invalid, match="being closed already"):  # a manual close still says why
        revenue.close(db, "month", first.split(":")[1], now=now)


def test_settings_are_validated_versioned_and_audited(app, db):
    ops = _user(db, "csu_ops1")
    form = {"segment_field": "region", "history_months": "6", "close_grace_days": "3", "auto_close": "1",
            "renewal_horizon_days": "120", "utilisation_signal_pct": "85", "min_estimated_arr": "5000",
            "max_close_days": "180", "min_components": "3", "required_components": ["champion"]}
    with pytest.raises(Forbidden):
        revenue.save_settings(db, _user(db, "csu_csm1"), form, tuple(expansion.COMPONENTS))
    with pytest.raises(Invalid):
        revenue.save_settings(db, ops, {**form, "history_months": "40"}, tuple(expansion.COMPONENTS))
    with pytest.raises(Invalid):
        revenue.save_settings(db, ops, {**form, "min_components": "0"}, tuple(expansion.COMPONENTS))
    saved = revenue.save_settings(db, ops, form, tuple(expansion.COMPONENTS))
    assert saved["version"] == 2 and saved["segment_field"] == "region"
    assert db.audit_log.find_one({"action": "revenue_settings_changed"})["detail"]["version"] == 2
    revenue.refresh(db)
    q = _ordered(db, "quarter")[-1]
    assert {s["scope_id"] for s in db.revenue_snapshots.find({"kind": "quarter", "period": q, "scope": "segment"})} <= {
        "US", "EU", "CA", "UK", "Not set"}


# ---- who sees what --------------------------------------------------------------------------------------

def test_revenue_needs_the_role_and_the_crm_commercial_class(app, db):
    assert _login(app, "csu_sup1").get("/revenue").status_code == 403
    page = _login(app, "csu_ops1").get("/revenue")  # CS Ops: role yes, CRM commercial no
    assert page.status_code == 200 and "does not give you access to commercial figures" in page.text
    assert "Starting ARR" not in page.text
    assert db.audit_log.find_one({"action": "permission_denied", "object": "revenue", "actor_id": "csu_ops1"})


def test_a_csm_sees_only_their_own_accounts_combined(app, db):
    sam = _user(db, "csu_csm1")
    grant = access.grant_for(db, app.state.crm, sam)
    q = _ordered(db, "quarter")[-1]
    rep = revenue.report(db, grant, "quarter", q)
    assert not rep["everything"] and rep["segments"] == [] and rep["csms"] == []
    mine = [s for s in db.revenue_snapshots.find({"kind": "quarter", "period": q, "scope": "account"})
            if grant.sees(s["scope_id"], "arr_movement")]
    assert {s["scope_id"] for s in rep["accounts"]} == {s["scope_id"] for s in mine}
    assert rep["total"]["ending_arr"] == pytest.approx(sum(s["ending_arr"] for s in mine))
    assert rep["total"]["ending_arr"] < _company(db, "quarter", q)["ending_arr"]
    _sums_match(rep["products"], rep["total"])  # by product, still only their own accounts
    html = _login(app, "csu_csm1").get(f"/revenue?kind=quarter&period={q}").text
    assert "Your accounts" in html and "All customers" not in html and "Quantia" not in html
    assert "By product" in html and rep["products"][0]["scope_name"] in html


def test_leaders_see_company_segment_and_csm_figures(app, db):
    html = _login(app, "csu_vpcx").get("/revenue?kind=year&period=2026").text
    assert "All customers" in html and "By segment" in html and "By CSM" in html and "Sam Patel" in html
    assert "By product" in html and "Regulatory Horizon Scanning" in html
    assert "Gross revenue retention" in html and "%" in html


def test_a_period_without_a_cohort_shows_not_applicable(app, db):
    db.revenue_snapshots.update_one({"_id": "month:2025-12:company:all"}, {"$set": {"grr": None, "nrr": None}})
    html = _login(app, "csu_vpcx").get("/revenue?kind=month&period=2025-12").text
    assert "Not applicable" in html


def test_the_account_page_shows_its_arr_and_its_products(app, db):
    sam = _user(db, "csu_csm1")
    grant = access.grant_for(db, app.state.crm, sam)
    snap = next(s for s in db.revenue_snapshots.find({"kind": "year", "period": "2026", "scope": "account"})
                if grant.sees(s["scope_id"], "arr_movement") and len(s["products"]) >= 2)
    view = revenue.account_view(db, grant, snap["scope_id"])
    assert [u["ending_arr"] for u in view["products"]] == sorted((u["ending_arr"] for u in view["products"]), reverse=True)
    assert sum(u["ending_arr"] for u in view["products"]) == pytest.approx(snap["ending_arr"])
    html = _login(app, "csu_csm1").get(f"/accounts/{snap['scope_id']}?tab=revenue").text
    assert "ARR and retention" in html and "By product, 2026" in html and view["products"][0]["name"] in html
