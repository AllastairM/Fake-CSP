"""V2 Phase 4: the Dashboard Builder and metric catalog (V2 guide §5 Phase 4; CSP-D-134 to CSP-D-138).

Gate: every widget enforces the viewer's access through `csp.security` and the viewer's CRM grant, whoever owns
the dashboard; metric values match the V1 reports exactly; every query is bounded.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from csp.access import grant_for
from csp.config_studio import fanout, lifecycle, registry
from csp.crm_client import make_client
from csp.db import migrations, utcnow
from csp.security import CurrentUser, Forbidden
from csp.services import Invalid, dashboards, metrics, region_aggregates, reports, revenue
from csp.services.metrics import DISTRIBUTION, GROUPS, SERIES, VALUE

from .conftest import app_for, csrf_of, make_platform, make_settings

ROLES = ["csu_ceo", "csu_vpcx", "csu_csm5", "csu_csm1", "csu_ops1", "csu_onb1", "csu_sup1", "csu_ae1"]
LEADER, OPS, CSM, CSM3, SUPPORT, EXEC = "csu_vpcx", "csu_ops1", "csu_csm1", "csu_csm3", "csu_sup1", "csu_ceo"


def _as(db, uid):
    user = CurrentUser.from_doc(db.users.find_one({"_id": uid}))
    return user, grant_for(db, make_client(make_settings()), user)


@pytest.fixture
def app(app_factory):
    return app_factory()  # fills the CRM cache and the revenue snapshots, as SEED_ON_START does


def sign_in(app, uid: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/auth/dev", data={"csrf_token": csrf_of(c), "user_id": uid}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    return c


def post(c: TestClient, path: str, data=None):
    return c.post(path, data={"csrf_token": csrf_of(c, "/dashboards"), **(data or {})}, follow_redirects=False)


def compute(db, uid, metric, shape=VALUE, opts=None, group_by="", filters=None, now=None, regions=()):
    user, grant = _as(db, uid)
    run = metrics.Run(metrics.Viewer(db, user, grant, now or utcnow(), regions), filters)
    m = metrics.BY_ID[metric]
    return run.compute(m, shape, {**{k: metrics.OPTION_DEFAULTS[k] for k in m.options}, **(opts or {})}, group_by)


def outcome(fn):
    try:
        return ("ok", fn())
    except metrics.Denied:
        return ("denied", None)
    except metrics.NoData:
        return ("empty", None)


def shared(db, uid, widgets, audience=None, filters=None, name="Shared board"):
    """A shared dashboard built by `uid` (who must have dashboard library write)."""
    user, _ = _as(db, uid)
    did = dashboards.create(db, user, name)

    def change(p):
        p["visibility"] = "shared"
        p["audience"] = audience or {"everyone": True, "roles": [], "teams": []}
        p["filters"] = filters or {}
        p["widgets"] = [dashboards.new_widget(**w) for w in widgets]
    dashboards.save(db, user, did, change)
    return did


# ---- metric values match V1 exactly --------------------------------------------------------------------------

def _filter_sets(db):
    _, g = _as(db, EXEC)
    opts = reports.filter_options(db, g)
    return [{}, {"segment": opts["segments"][0]}, {"data_region": "eu-west-1"}, {"team": opts["teams"][0][0]},
            {"health_status": "At Risk"}]


V1_DASH = {"customer_accounts": lambda o: o["accounts"], "at_risk_accounts": lambda o: o["risky"],
           "renewals_due": lambda o: o["renewals"]["count"] if o["renewals"] else None,
           "renewal_arr_due": lambda o: (o["renewals"] or {}).get("arr"),
           "arr_at_risk": lambda o: o.get("arr_at_risk"), "overdue_tasks": lambda o: o.get("overdue_tasks"),
           "open_playbooks": lambda o: o.get("open_playbooks"), "open_success_plans": lambda o: o.get("open_plans"),
           "nps": lambda o: ((o.get("surveys") or {}).get("nps") or {}).get("value"),
           "csat": lambda o: ((o.get("surveys") or {}).get("csat") or {}).get("value")}


@pytest.mark.parametrize("uid", ROLES)
def test_every_value_metric_matches_the_v1_executive_dashboard(db, app, uid):
    user, grant = _as(db, uid)
    now = utcnow()
    for flt in _filter_sets(db):
        v1 = reports.dashboard(db, user, grant, reports.parse_filters(flt, today=now.date()), now)
        rev = (v1["revenue"] or {}).get("figures")
        for m in metrics.CATALOG:
            if VALUE not in m.shapes:
                continue
            state, got = outcome(lambda m=m, flt=flt: compute(db, uid, m.id, filters=flt, now=now))
            if m.family == "revenue":
                if m.id == "churned_logos" and rev:  # shown on the V1 revenue page (revenue.report), not the dashboard
                    total = revenue.report(db, grant, "quarter", v1["revenue"]["period"])["total"] if not \
                        reports.narrowed(reports.parse_filters(flt)) else revenue.combine(reports.account_snapshots(
                            db, grant, [a["id"] for a in reports.scope(db, grant, reports.parse_filters(flt)).accounts],
                            "quarter", v1["revenue"]["period"]))
                    rev = {**rev, "churned_logos": total["churned_logos"]}
                want = rev[m.figure] if rev else None
                assert (state, got and got["value"]) == (("ok", want) if rev else (state, None)), (m.id, flt)
                if v1["revenue"] is None:
                    assert state == "denied", (m.id, flt)
                continue
            want = V1_DASH[m.id](v1)
            if state == "ok":
                assert got["value"] == want, (m.id, flt, got, want)
            elif state == "denied":
                assert want is None, (m.id, flt, want)
            else:
                assert want is None and m.family == "surveys", (m.id, flt)


@pytest.mark.parametrize("uid", ["csu_ceo", "csu_vpcx", "csu_csm5", "csu_csm1", "csu_ae1", "csu_sup1"])
@pytest.mark.parametrize("kind", ["month", "quarter", "year"])
def test_revenue_trends_match_the_v1_revenue_report(db, app, uid, kind):
    user, grant = _as(db, uid)
    for flt in _filter_sets(db)[:3]:
        f = reports.parse_filters({**flt, "kind": kind})
        try:
            v1 = reports.run(db, user, grant, "revenue_trend", f)["rows"]
        except (reports.ReportDenied, Forbidden):
            v1 = None
        for mid in ("arr", "starting_arr", "new_arr", "expansion_arr", "contraction_arr", "churn_arr", "grr", "nrr"):
            state, got = outcome(lambda mid=mid, flt=flt: compute(db, uid, mid, SERIES, {"kind": kind}, filters=flt))
            if v1 is None:
                assert state == "denied"
                continue
            figure = metrics.BY_ID[mid].figure
            want = [(r["period"], r[figure], r["status"]) for r in v1][-metrics.MAX_SERIES:]
            if not want:
                assert state == "empty", (mid, flt)
                continue
            assert state == "ok" and [(r["label"], r["value"], r["status"]) for r in got["rows"]] == want, (mid, flt)


def test_previous_period_figures_match_v1_for_that_period(db, app):
    user, grant = _as(db, EXEC)
    for kind in revenue.KINDS:
        f = reports.parse_filters({"kind": kind})
        rows = reports.run(db, user, grant, "revenue_trend", f)["rows"]
        got = compute(db, EXEC, "nrr", opts={"kind": kind, "period": "previous"})
        prev = next(r for r in rows if r["period"] == got["label"])
        assert got["value"] == prev["nrr"]
        assert rows.index(prev) == len(rows) - 2  # the period before the current one


@pytest.mark.parametrize("uid", ["csu_ceo", "csu_csm5", "csu_csm1", "csu_sup1", "csu_onb1"])
def test_health_figures_match_the_v1_health_reports(db, app, uid):
    user, grant = _as(db, uid)
    for flt in _filter_sets(db):
        f = reports.parse_filters(flt)
        v1 = reports.run(db, user, grant, "health_distribution", f)
        got = compute(db, uid, "health_distribution", DISTRIBUTION, filters=flt)
        assert [(r["label"], r["value"]) for r in got["rows"]] == [(r["status"], r["accounts"]) for r in v1["rows"]]
        assert got["value"] == v1["total"]["accounts"]
        for by in reports.GROUPS:
            v1g = reports.run(db, user, grant, "health_by_group", {**f, "group_by": by})["rows"]
            for mid in ("health_distribution", "customer_accounts", "at_risk_accounts"):
                got = compute(db, uid, mid, GROUPS, group_by=by, filters=flt)
                mine = {r["label"]: r for r in got["rows"]}
                assert set(mine) == {r["group"] for r in v1g}, (mid, by, flt)
                for r in v1g:
                    want = (r["At Risk"] + r["Critical"]) if mid == "at_risk_accounts" else r["accounts"]
                    assert mine[r["group"]]["value"] == want, (mid, by, flt, r["group"])
                    if mid == "health_distribution":
                        assert mine[r["group"]]["counts"] == {s: r[s] for s in (*reports.STATUSES, "Not scored")}


@pytest.mark.parametrize("uid", ["csu_ceo", "csu_csm5", "csu_ae1"])
def test_grouped_revenue_matches_v1_figures_filtered_to_each_group(db, app, uid):
    """Each group's figure is what V1 shows for the same scope filtered to that group."""
    user, grant = _as(db, uid)
    for by in ("segment", "csm", "team", "region", "data_region"):
        for mid in ("arr", "grr", "nrr", "churn_arr"):
            got = compute(db, uid, mid, GROUPS, group_by=by)
            for row in got["rows"]:
                if not row["filter"]:
                    continue
                f = reports.parse_filters(row["filter"])
                sc = reports.scope(db, grant, f)
                period = reports.current_period(db, "quarter", utcnow().date())
                v1 = reports.revenue_figures(db, grant, sc, f, "quarter", period)
                assert row["value"] == v1[metrics.BY_ID[mid].figure], (mid, by, row["label"])


def test_the_catalog_document_lists_every_metric():
    doc = (Path(__file__).resolve().parents[1] / "docs" / "v2" / "phase-4" / "METRIC_CATALOG.md").read_text("utf-8")
    for m in metrics.CATALOG:
        assert f"`{m.id}`" in doc, m.id


# ---- the viewer's access, whoever owns the dashboard ----------------------------------------------------------

ALL_WIDGETS = [{"metric": "arr", "viz": "number", "size": "small"},
               {"metric": "customer_accounts", "viz": "number", "size": "small"},
               {"metric": "health_distribution", "viz": "status_mix", "size": "medium"},
               {"metric": "renewal_arr_due", "viz": "number", "size": "small"},
               {"metric": "arr_at_risk", "viz": "number", "size": "small"},
               {"metric": "overdue_tasks", "viz": "number", "size": "small"},
               {"metric": "nps", "viz": "number", "size": "small"},
               {"metric": "grr", "viz": "trend", "size": "medium"}]


@pytest.mark.parametrize("uid", ROLES)
def test_a_shared_dashboard_shows_each_viewer_their_own_figures(db, app, uid):
    did = shared(db, LEADER, ALL_WIDGETS)
    user, grant = _as(db, uid)
    d = dashboards.get(db, user, did)
    now = utcnow()
    for r in dashboards.render(db, user, grant, d, now):
        w = r["widget"]
        state, want = outcome(lambda w=w, r=r: compute(db, uid, w["metric"], r["shape"], now=now))
        assert r["status"] == state, (uid, w["metric"], r["message"])
        if state == "ok":
            assert r["data"] == want, (uid, w["metric"])
    c = sign_in(app, uid)
    page = c.get(f"/dashboards/{did}")
    assert page.status_code in (200, 403), page.status_code
    if page.status_code == 200:
        assert "Not available to you" in page.text or grant.commercial


def test_the_owners_access_never_reaches_a_viewer(db, app):
    did = shared(db, LEADER, ALL_WIDGETS[:3])
    leader, lg = _as(db, LEADER)
    csm, cg = _as(db, CSM)
    sup, sg = _as(db, SUPPORT)
    as_leader = dashboards.render(db, leader, lg, dashboards.get(db, leader, did))
    as_csm = dashboards.render(db, csm, cg, dashboards.get(db, csm, did))
    as_sup = dashboards.render(db, sup, sg, dashboards.get(db, sup, did))
    assert as_csm[1]["data"]["value"] < as_leader[1]["data"]["value"]  # a CSM's book, not the company
    assert as_csm[1]["data"]["value"] == len(reports.scope(db, cg, reports.parse_filters({})).accounts)
    assert as_sup[0]["status"] == "denied" and as_sup[0]["data"] is None  # support has no commercial access
    assert as_sup[1]["status"] == "ok"
    assert db.audit_log.count_documents({"actor_id": SUPPORT, "action": "permission_denied",
                                         "object": "revenue"}) >= 1


def test_a_personal_dashboard_is_not_found_by_anyone_else(db, app):
    user, _ = _as(db, CSM)
    did = dashboards.create(db, user, "My board", starter="portfolio")
    other = sign_in(app, CSM3)
    for path in (f"/dashboards/{did}", f"/dashboards/{did}/edit",
                 f"/dashboards/{did}/widgets/{dashboards.get(db, user, did)['widgets'][0]['id']}/export"):
        assert other.get(path).status_code == 404, path
    assert post(other, f"/dashboards/{did}/archive").status_code == 404
    assert did not in other.get("/dashboards").text
    boss = sign_in(app, LEADER)  # even a CS leader with library rights cannot open someone's personal board
    assert boss.get(f"/dashboards/{did}").status_code == 404
    mine = sign_in(app, CSM)
    assert mine.get(f"/dashboards/{did}").status_code == 200
    assert mine.get(f"/dashboards/{did}/edit").status_code == 200


def test_the_audience_decides_who_may_open_a_shared_dashboard(db, app):
    by_role = shared(db, LEADER, ALL_WIDGETS[1:2], {"everyone": False, "roles": ["csm"], "teams": []})
    by_team = shared(db, LEADER, ALL_WIDGETS[1:2], {"everyone": False, "roles": [], "teams": ["cst_growth"]})
    assert sign_in(app, CSM).get(f"/dashboards/{by_role}").status_code == 200
    assert sign_in(app, SUPPORT).get(f"/dashboards/{by_role}").status_code == 404
    assert sign_in(app, CSM).get(f"/dashboards/{by_team}").status_code == 200  # csm1 is in cst_growth
    assert sign_in(app, CSM3).get(f"/dashboards/{by_team}").status_code == 404  # csm3 is in cst_enterprise
    listed = dashboards.listing(db, _as(db, SUPPORT)[0])
    assert by_role not in {d["id"] for v in listed.values() for d in v}


def test_sharing_and_editing_shared_dashboards_need_the_library_permission(db, app):
    csm = sign_in(app, CSM)
    r = post(csm, "/dashboards", {"name": "Mine", "starter": "portfolio"})
    did = r.headers["location"].split("/")[2]
    key = dashboards.key_of(did)
    before = lifecycle.active(db, key)["version"]["number"]
    r = post(csm, f"/dashboards/{did}/details", {"name": "Mine", "visibility": "shared", "everyone": "1"})
    assert r.status_code == 403
    assert lifecycle.active(db, key)["version"]["number"] == before
    assert lifecycle.active(db, key)["payload"]["visibility"] == "personal"
    board = shared(db, LEADER, ALL_WIDGETS[:2])
    assert post(csm, f"/dashboards/{board}/widgets", {"metric": "nps", "viz": "number", "size": "small"}
                ).status_code == 403
    assert post(csm, f"/dashboards/{board}/archive").status_code == 403
    assert csm.get(f"/dashboards/{board}/edit").status_code == 403
    ops = sign_in(app, OPS)  # CS Ops has library write: may edit any shared dashboard
    assert post(ops, f"/dashboards/{board}/widgets", {"metric": "nps", "viz": "number", "size": "small"}
                ).status_code == 303
    assert len(lifecycle.active(db, dashboards.key_of(board))["payload"]["widgets"]) == 3
    # and an owner who loses the permission cannot edit their own shared dashboard through the lifecycle either
    user, _ = _as(db, CSM)
    with pytest.raises(Forbidden):
        lifecycle.publish_payload(db, user, dashboards.key_of(board), lifecycle.active_payload(db, dashboards.key_of(
            board)), note="sneak")


def test_owner_is_kept_and_cannot_be_changed_by_editing(db, app):
    user, _ = _as(db, CSM)
    did = dashboards.create(db, user, "Mine")
    dashboards.save(db, user, did, lambda p: p.update(owner_id=CSM3, name="Renamed"))
    assert dashboards.get(db, user, did)["owner_id"] == CSM


def test_the_studio_never_edits_dashboards_directly(db, app):
    user, _ = _as(db, CSM)
    did = dashboards.create(db, user, "Mine")
    ops = sign_in(app, OPS)
    key = dashboards.key_of(did)
    assert ops.get(f"/config/{key}").status_code == 404
    assert ops.post(f"/config/{key}/draft", data={"csrf_token": csrf_of(ops, "/dashboards")}).status_code == 404
    assert ops.get("/config/dashboard").status_code == 404
    listing = ops.get("/config").text
    assert "/config/dashboard_defaults" in listing and 'href="/config/dashboard"' not in listing
    assert sign_in(app, CSM).get("/config/dashboard_defaults").status_code == 403


def test_combined_figures_need_access_to_every_account(db, app):
    for uid in (CSM, "csu_csm5", "csu_ae1"):
        with pytest.raises(metrics.Denied, match="covers only some"):
            compute(db, uid, "arr", opts={"regions": "all"}, regions=("local",))
    with pytest.raises(metrics.Denied, match="filters cannot apply"):
        compute(db, EXEC, "arr", opts={"regions": "all"}, filters={"segment": "Enterprise"}, regions=("local",))
    with pytest.raises(metrics.Denied):
        compute(db, SUPPORT, "arr", opts={"regions": "all"}, regions=("local",))
    assert dashboards.validate_widget({"id": "w_abcdef", "metric": "renewals_due", "viz": "number",
                                       "size": "small", "options": {"regions": "all"}}, "w")


def test_dashboards_never_cross_tenants(platform, db, app):
    from .conftest import make_tenant
    other = make_tenant(platform, "Other Co")
    user, _ = _as(db, CSM)
    did = shared(db, LEADER, ALL_WIDGETS[:1])
    with pytest.raises(LookupError):
        dashboards.get(other, CurrentUser.from_doc(other.users.find_one({"_id": CSM})), did)
    assert other.config_versions.count_documents({"type": "dashboard"}) == 0
    assert user.id == CSM


def test_widget_export_follows_the_report_permission_and_is_audited(db, app):
    did = shared(db, LEADER, ALL_WIDGETS)
    d = dashboards.get(db, _as(db, LEADER)[0], did)
    arr_w, count_w = d["widgets"][0]["id"], d["widgets"][1]["id"]
    csm = sign_in(app, CSM)
    r = csm.get(f"/dashboards/{did}/widgets/{count_w}/export?format=csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert db.audit_log.find_one({"actor_id": CSM, "action": "dashboard_widget_exported"})
    sup = sign_in(app, SUPPORT)
    assert sup.get(f"/dashboards/{did}/widgets/{arr_w}/export?format=csv").status_code == 403
    assert sup.get(f"/dashboards/{did}/widgets/{count_w}/export?format=xlsx").status_code == 200
    assert sup.get(f"/dashboards/{did}/widgets/{count_w}/export?format=pdf").status_code == 404


# ---- bounds -----------------------------------------------------------------------------------------------------

def test_a_scope_over_the_bound_is_refused_and_the_other_widgets_still_load(db, app, monkeypatch):
    did = shared(db, LEADER, ALL_WIDGETS[:2] + [{"metric": "nps", "viz": "number", "size": "small"}])
    monkeypatch.setattr(metrics, "MAX_SCOPE_ACCOUNTS", 3)
    user, grant = _as(db, EXEC)
    out = dashboards.render(db, user, grant, dashboards.get(db, user, did))
    assert {r["status"] for r in out} == {"too_broad"}
    csm, cg = _as(db, "csu_onb1")  # an onboarding book of three or fewer accounts is within the bound
    if len(reports.scope(db, cg, reports.parse_filters({})).accounts) <= 3:
        assert dashboards.render(db, csm, cg, dashboards.get(db, csm, did))[1]["status"] == "ok"


def test_groups_and_series_are_capped(db, app, monkeypatch):
    monkeypatch.setattr(metrics, "MAX_GROUPS", 2)
    got = compute(db, EXEC, "customer_accounts", GROUPS, group_by="csm")
    assert len(got["rows"]) == 2 and got["more"] > 0
    got = compute(db, EXEC, "arr", SERIES, {"kind": "month"})
    assert len(got["rows"]) <= metrics.MAX_SERIES < db.revenue_periods.count_documents({"kind": "month"}) + 1


def test_definitions_hold_catalog_choices_only(db, app):
    user, _ = _as(db, CSM)
    did = dashboards.create(db, user, "Mine")
    bad = [
        {"metric": "$where", "viz": "number", "size": "small"},
        {"metric": "arr", "viz": "pie", "size": "small"},
        {"metric": "arr", "viz": "number", "size": "huge"},
        {"metric": "arr", "viz": "number", "size": "small", "options": {"kind": "decade"}},
        {"metric": "arr", "viz": "number", "size": "small", "options": {"query": "{}"}},
        {"metric": "arr", "viz": "number", "size": "small", "group_by": "email"},
        {"metric": "nps", "viz": "trend", "size": "medium"},
        {"metric": "arr", "viz": "number", "size": "small", "title": "<script>"},
        {"metric": "arr", "viz": "number", "size": "small", "field": "record.arr"},
    ]
    for w in bad:
        with pytest.raises(lifecycle.ConfigInvalid):
            dashboards.save(db, user, did, lambda p, w=w: p["widgets"].append({"id": "w_abcdef12", "title": "",
                                                                                 "group_by": "", "options": {}, **w}))
    for change in ({"filters": {"$where": "1"}}, {"filters": {"account": "x' || '1"}}, {"extra": 1},
                   {"audience": {"everyone": True, "roles": [], "teams": []}}):
        with pytest.raises(lifecycle.ConfigInvalid):
            dashboards.save(db, user, did, lambda p, c=change: p.update(c))
    assert lifecycle.active(db, dashboards.key_of(did))["version"]["number"] == 1


def test_a_dashboard_holds_at_most_twelve_widgets_and_people_a_bounded_number(db, app, monkeypatch):
    user, _ = _as(db, CSM)
    did = dashboards.create(db, user, "Mine")
    for _ in range(dashboards.MAX_WIDGETS):
        dashboards.save(db, user, did, lambda p: dashboards.add_widget(p, dashboards.new_widget("nps", "number",
                                                                                                "small")))
    with pytest.raises(Invalid):
        dashboards.save(db, user, did, lambda p: dashboards.add_widget(p, dashboards.new_widget("nps", "number",
                                                                                                "small")))
    monkeypatch.setattr(dashboards, "MAX_OWNED", 1)
    with pytest.raises(Invalid):
        dashboards.create(db, user, "Another")


def test_one_failing_widget_never_stops_the_others(db, app, monkeypatch, caplog):
    did = shared(db, LEADER, [{"metric": "open_playbooks", "viz": "number", "size": "small"},
                              {"metric": "customer_accounts", "viz": "number", "size": "small"}])

    def boom(*a, **k):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(reports, "open_playbooks", boom)
    user, grant = _as(db, LEADER)
    with caplog.at_level(logging.WARNING):
        out = dashboards.render(db, user, grant, dashboards.get(db, user, did))
    assert [r["status"] for r in out] == ["error", "ok"]
    assert "synthetic failure" not in out[0]["message"]
    page = sign_in(app, LEADER).get(f"/dashboards/{did}")
    assert page.status_code == 200 and "Not loaded" in page.text


# ---- the lifecycle: versions, archive, regions -----------------------------------------------------------------

def test_every_change_is_a_version_and_earlier_versions_can_be_restored(db, app):
    c = sign_in(app, CSM)
    did = post(c, "/dashboards", {"name": "Book", "starter": "portfolio"}).headers["location"].split("/")[2]
    key = dashboards.key_of(did)
    first = lifecycle.active(db, key)["version"]
    assert first["number"] == 1 and len(first["payload"]["widgets"]) == 9
    w0 = first["payload"]["widgets"][0]["id"]
    assert post(c, f"/dashboards/{did}/widgets/{w0}/remove").status_code == 303
    assert post(c, f"/dashboards/{did}/widgets/{first['payload']['widgets'][1]['id']}/move",
                {"direction": "down"}).status_code == 303
    assert lifecycle.active(db, key)["version"]["number"] == 3
    assert post(c, f"/dashboards/{did}/versions/{first['_id']}/restore").status_code == 303
    cur = lifecycle.active(db, key)
    assert cur["version"]["_id"] == first["_id"] and cur["activation"]["kind"] == "rollback"
    assert db.config_versions.count_documents({"config_id": key}) == 3  # versions are never rewritten
    page = c.get(f"/dashboards/{did}/edit")
    assert page.status_code == 200 and "Restore this version" in page.text


def test_archiving_hides_a_dashboard_until_it_is_restored(db, app):
    did = shared(db, LEADER, ALL_WIDGETS[:1])
    csm = sign_in(app, CSM)
    assert post(csm, f"/dashboards/{did}/default").status_code == 303
    assert dashboards.default_for(db, _as(db, CSM)[0]) == (did, "Your default")
    leader = sign_in(app, LEADER)
    assert post(leader, f"/dashboards/{did}/archive").status_code == 303
    assert csm.get(f"/dashboards/{did}").status_code == 404
    assert dashboards.default_for(db, _as(db, CSM)[0]) == (None, None)
    assert leader.get(f"/dashboards/{did}").status_code == 200  # an editor can still find it to restore it
    with pytest.raises(Invalid):
        dashboards.save(db, _as(db, LEADER)[0], did, lambda p: p.update(name="x"))
    assert post(leader, f"/dashboards/{did}/restore").status_code == 303
    assert csm.get(f"/dashboards/{did}").status_code == 200
    kinds = [a["kind"] for a in db.config_activations.find({"config_id": dashboards.key_of(did)}).sort("seq", 1)]
    assert kinds[-2:] == ["archive", "restore"]


def test_role_and_team_defaults_come_from_the_lifecycle(db, app):
    everyone = shared(db, LEADER, ALL_WIDGETS[:1], name="For everyone")
    csm_only = shared(db, LEADER, ALL_WIDGETS[:1], {"everyone": False, "roles": ["csm"], "teams": []},
                      name="For CSMs")
    leader, _ = _as(db, LEADER)
    with pytest.raises(lifecycle.ConfigInvalid):  # a default must be shared with that role
        lifecycle.publish_payload(db, leader, "dashboard_defaults",
                                  {"roles": {"support": csm_only}, "teams": {}}, note="x")
    lifecycle.publish_payload(db, leader, "dashboard_defaults",
                              {"roles": {"csm": csm_only, "support": everyone}, "teams": {"cst_growth": everyone}},
                              note="Defaults")
    assert dashboards.default_for(db, _as(db, CSM)[0]) == (everyone, "Your CS team's default")
    assert dashboards.default_for(db, _as(db, CSM3)[0]) == (csm_only, "Your role's default")
    assert dashboards.default_for(db, _as(db, SUPPORT)[0]) == (everyone, "Your role's default")
    r = sign_in(app, CSM3).get("/dashboards/default", follow_redirects=False)
    assert r.headers["location"] == f"/dashboards/{csm_only}"
    with pytest.raises(Forbidden):
        lifecycle.publish_payload(db, _as(db, CSM)[0], "dashboard_defaults", {"roles": {}, "teams": {}})
    assert sign_in(app, OPS).get("/config/dashboard_defaults").status_code == 200


@pytest.fixture
def two_regions(platform):
    from csp import seed
    from csp.tenancy import dev
    from csp.tenancy.provisioning import provision
    t = provision(platform, "Two Region Co", regions=["us-east-1", "eu-west-1"], home_region="us-east-1",
                  crm={"mode": "fake", "fixture": "default"}, synthetic=True, starter=False)
    home = platform.context_for_background(t["_id"]).db
    seed.run(home, force=True)
    dev.seed_members(platform, t["_id"], home)
    eu = platform.provider.replica_database(platform.control.tenant(t["_id"]), "eu-west-1")
    return t["_id"], home, eu


def test_dashboards_reach_every_region_and_change_only_at_home(platform, two_regions, monkeypatch):
    tid, home, eu = two_regions
    leader = CurrentUser.from_doc(home.users.find_one({"_id": LEADER}))
    did = dashboards.create(home, leader, "Board", starter="executive")
    dashboards.save(home, leader, did, lambda p: p.update(visibility="shared",
                                                          audience={"everyone": True, "roles": [], "teams": []}))
    key = dashboards.key_of(did)
    assert lifecycle.active(eu, key)["payload"] is None
    assert fanout.deliver(platform, tid)["failed"] == 0
    assert lifecycle.active(eu, key)["version"]["_id"] == lifecycle.active(home, key)["version"]["_id"]
    assert fanout.check(platform, tid)[key]["regions"]["eu-west-1"]["matches"]
    eu_leader = CurrentUser.from_doc(eu.users.find_one({"_id": LEADER}) or home.users.find_one({"_id": LEADER}))
    assert dashboards.get(eu, eu_leader, did)["name"] == "Board"
    # in the eu cell the page shows it, and every change is refused
    from csp import residency
    cell = make_platform(platform.provider.client("default"), cell_region="eu-west-1")
    cell.control = platform.control
    residency.set_cell("eu-west-1")
    app = app_for(cell, eu, monkeypatch, sync_cache=False, cell_region="eu-west-1")
    c = sign_in(app, LEADER)
    assert c.get(f"/dashboards/{did}").status_code == 200
    before = eu.config_versions.count_documents({})
    assert post(c, "/dashboards", {"name": "New"}).status_code == 303
    assert post(c, f"/dashboards/{did}/details", {"name": "Renamed"}).status_code == 303
    assert eu.config_versions.count_documents({}) == before and home.config_versions.count_documents(
        {"config_id": key}) == 2


def test_schema_step_5_is_registered_and_dashboards_are_v2_only():
    from csp.migration import reconcile
    steps = {s.number: s.name for s in migrations.STEPS}
    assert steps[5] == "dashboards" and max(steps) == 5
    assert "region_aggregates" in reconcile.V2_ONLY
    assert registry.get_type("dashboard").multi and not registry.get_type("dashboard").studio
    with pytest.raises(LookupError):
        registry.get("dashboard")
    with pytest.raises(LookupError):
        registry.get("dashboard:../x")


# ---- D-11: approved cross-region aggregates -------------------------------------------------------------------

@pytest.fixture
def split():
    """A V1 baseline with accounts in two data regions, migrated into one tenant split by region."""
    import mongomock

    from csp.migration import v1

    from .test_migration import migrate, source, targets
    client = mongomock.MongoClient(tz_aware=True)
    plat = make_platform(client)
    src = source(client)
    report, job = migrate(plat, src)
    assert report["ok"], report
    v1.switch(plat, src, job["_id"])
    dbs = targets(plat, job)
    assert set(dbs) == {"us-east-1", "eu-west-1"}
    return plat, src, job["tenant_id"], dbs


def _publish(plat, tid, dbs, now):
    for db in dbs.values():
        region_aggregates.refresh(db, now)
    for db in dbs.values():
        region_aggregates.deliver(plat, tid, db, now)


def test_combined_revenue_equals_the_v1_company_figures(split):
    plat, src, tid, dbs = split
    now = utcnow()
    _publish(plat, tid, dbs, now)
    regions = tuple(dbs)
    checked = 0
    for s in src.revenue_snapshots.find({"scope": "company"}):
        for db in dbs.values():
            got = region_aggregates.combined(db, regions, "revenue", s["kind"], s["period"], now)
            assert got["total"] is not None, (s["_id"], got["missing"])
            for k in (*revenue.COMPONENTS, "grr", "nrr"):
                assert got["total"][k] == pytest.approx(s[k]), (s["_id"], k)
        checked += 1
    assert checked > 0


def test_combined_health_counts_every_regions_accounts(split):
    plat, src, tid, dbs = split
    now = utcnow()
    _publish(plat, tid, dbs, now)
    each = {r: len(reports.scope(db, region_aggregates._ALL, {}).accounts) for r, db in dbs.items()}
    for db in dbs.values():
        got = region_aggregates.combined(db, tuple(dbs), "health", now=now)
        assert got["total"]["accounts"] == sum(each.values()) and all(each.values())
        assert sum(got["total"][s] for s in (*reports.STATUSES, "Not scored")) == got["total"]["accounts"]


def test_only_aggregates_cross_regions(split):
    plat, src, tid, dbs = split
    now = utcnow()
    _publish(plat, tid, dbs, now)
    us, eu = dbs["us-east-1"], dbs["eu-west-1"]
    for doc in eu.region_aggregates.find({"region": "us-east-1"}):
        assert set(doc) <= set(region_aggregates.COPY_KEYS)
        assert set(doc["values"]) == set(region_aggregates.FIELDS[doc["family"]])
        assert not any(re.search(r"acc_|@|record", str(v)) for v in doc["values"])
    replica = region_aggregates.AggregateReplica(eu, "us-east-1")
    good = us.region_aggregates.find_one({"family": "health"})
    for bad in ({**good, "region": "eu-west-1"}, {**good, "_id": "eu-west-1:health"},
                {**good, "values": {**good["values"], "acc_1": 5}},
                {**good, "values": {**good["values"], "accounts": "many"}}):
        with pytest.raises(region_aggregates.AggregateRefused):
            replica.put(bad)
    with pytest.raises(region_aggregates.AggregateRefused):  # extra keys are dropped, a forged region is refused
        region_aggregates.check({**{k: good.get(k) for k in region_aggregates.COPY_KEYS}, "accounts": []},
                                "us-east-1")
    assert not replica.put({**good, "computed_at": now - timedelta(hours=1)})  # an older copy never wins


def test_a_region_that_has_not_reported_gives_no_combined_total(split, db, app):
    plat, src, tid, dbs = split
    now = utcnow()
    for db_ in dbs.values():
        region_aggregates.refresh(db_, now)
    us = dbs["us-east-1"]
    got = region_aggregates.combined(us, tuple(dbs), "health", now=now)
    assert got["total"] is None and got["missing"] == ["eu-west-1"]
    region_aggregates.deliver(plat, tid, dbs["eu-west-1"], now)
    assert region_aggregates.combined(us, tuple(dbs), "health", now=now)["total"] is not None
    later = now + region_aggregates.MAX_AGE + timedelta(minutes=1)
    assert set(region_aggregates.combined(us, tuple(dbs), "health", now=later)["missing"]) == {"us-east-1", "eu-west-1"}
    # a widget asking for all regions shows the parts and says what is missing, with no total
    user, grant = _as(db, EXEC)
    region_aggregates.refresh(db, now)
    out = compute(db, EXEC, "customer_accounts", opts={"regions": "all"}, regions=("local", "ap-south-1"), now=now)
    assert out["incomplete"] and out["missing"] == ["ap-south-1"] and "value" not in out
    out = compute(db, EXEC, "customer_accounts", opts={"regions": "all"}, regions=("local",), now=now)
    assert out["value"] == len(reports.scope(db, grant, reports.parse_filters({})).accounts)
    assert user.id == EXEC
