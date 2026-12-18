"""V2 Phase 4: the canonical metric catalog (V2 PRD §5.6; architecture §11.4 "Dashboards"; CSP-D-134).

A dashboard widget names a metric from this catalog by its id: never a field, a collection or a query. Each metric
documents its definition and calculation, its sources, how it aggregates, the dimensions and options it supports,
the permission and CRM access it needs, how fresh it is, and whether a combined figure across the tenant's regions
is approved for it (D-11, CSP-D-137). `docs/v2/phase-4/METRIC_CATALOG.md` lists the same entries for people.

**The calculations are V1's.** Each metric calls the function the V1 report or executive dashboard uses
(`services/reports.py`, `services/revenue.py`): ARR, GRR, NRR, churn, contraction and expansion are the revenue
engine's period figures (CSP-D-062 to CSP-D-066), combined with `revenue.combine` (sums of account figures, ratios
from the sums, never averaged). Nothing here is a new formula.

**A metric runs as the person viewing it** (CSP-D-136): their role decides whether they may see it at all, and their
CRM access grant decides which accounts, objects and field classes it covers, exactly as on the V1 pages. A
dashboard's owner and its sharing never change that.

**Every computation is bounded** (CSP-D-138): at most `MAX_SCOPE_ACCOUNTS` customer accounts in a widget's scope
(checked with one count before any work), at most `MAX_GROUPS` groups and `MAX_SERIES` periods shown, date ranges of
at most a year, revenue periods within the revenue history window, and one scope computation per filter set for a
whole dashboard (`Run`, which lives for one request: nothing is reused across tenants, people or grants).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from pymongo.database import Database

from ..access import Grant
from ..audit import audit
from ..db import utcnow
from ..security import CurrentUser, Forbidden, can
from . import reports, revenue

MAX_SCOPE_ACCOUNTS = reports.MAX_ROWS  # 10,000: the V1 report and export ceiling
MAX_GROUPS = 25
MAX_SERIES = 12

VALUE, GROUPS, SERIES, DISTRIBUTION = "value", "groups", "series", "distribution"
SHAPES = (VALUE, GROUPS, SERIES, DISTRIBUTION)
UNITS = ("money", "ratio", "count", "survey", "distribution")
FAMILIES = {"revenue": "Revenue", "portfolio": "Portfolio", "health": "Health", "renewals": "Renewals",
            "work": "Work", "surveys": "Surveys"}

# Widget options, with their allowed values and defaults. Anything else is refused by validation.
OPTION_VALUES: dict[str, tuple] = {
    "kind": revenue.KINDS,
    "period": ("current", "previous"),
    "renewal_days": reports.RENEWAL_DAYS,
    "date_range": (30, 90, 180, 365),
    "regions": ("here", "all"),
}
OPTION_DEFAULTS = {"kind": "quarter", "period": "current", "renewal_days": 90, "date_range": 90, "regions": "here"}
OPTION_LABELS = {"kind": "Reporting period", "period": "Which period", "renewal_days": "Renewals due within (days)",
                 "date_range": "Responses in the last (days)", "regions": "Regions", "group_by": "Group by"}
REVENUE_DIMS = ("segment", "csm", "team", "region", "data_region")
HEALTH_DIMS = ("segment", "product", "csm", "team", "region", "data_region")


@dataclass(frozen=True)
class Metric:
    id: str
    title: str
    family: str
    unit: str
    definition: str
    calculation: str
    source: tuple[str, ...]
    aggregation: str
    permission: str  # csp.security object the viewer's role needs
    access: str  # the CRM access the viewer's grant needs
    freshness: str
    v1: str  # where V1 computes the same figure
    report: str  # V1 report for drill-down
    shapes: tuple[str, ...]
    dimensions: tuple[str, ...] = ()
    options: tuple[str, ...] = ()
    cross_region: bool = False  # D-11: a combined figure across the tenant's regions is approved
    figure: str = ""  # the key of the V1 figure this metric reads


_REV_SOURCE = ("revenue_snapshots", "revenue_periods", "crm_arr_movements", "crm_subscriptions")
_REV_ACCESS = ("COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR "
               "movements the grant shows")
_REV_FRESH = ("Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is "
              "provisional until the ARR movement sync has passed its end, and frozen once closed")
_REV_AGG = ("Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the "
            "grant shows every account and no filter narrows the scope")
_REV_OPTS = ("kind", "period", "regions")
_HEALTH_SOURCE = ("crm_accounts", "health_current", "csm_assignments", "cs_teams")
_HEALTH_ACCESS = "Customer accounts the CRM grant shows"
_HEALTH_FRESH = "Current health from `health_current`, recalculated on change and at least daily"


def _rev(mid: str, title: str, figure: str, unit: str, definition: str, calculation: str) -> Metric:
    return Metric(mid, title, "revenue", unit, definition, calculation, _REV_SOURCE, _REV_AGG, "revenue", _REV_ACCESS,
                  _REV_FRESH, f"revenue.account_figures / revenue.ratios; reports.revenue_figures → `{figure}`",
                  "revenue_trend", (VALUE, GROUPS, SERIES), REVENUE_DIMS, _REV_OPTS, True, figure)


CATALOG: tuple[Metric, ...] = (
    _rev("arr", "ARR", "ending_arr", "money",
         "Annual recurring revenue at the end of the period (today, for the period in progress).",
         "Starting ARR + new + expansion − contraction − churn + late adjustments (CSP-D-062, CSP-D-066)."),
    _rev("starting_arr", "Starting ARR", "starting_arr", "money",
         "ARR at 00:00 UTC on the first day of the period.",
         "Today's active subscription ARR minus every ARR movement dated on or after that day; each period then "
         "starts where the previous one ended (CSP-D-062)."),
    _rev("new_arr", "New ARR", "new_arr", "money",
         "ARR from new customers in the period.", "Sum of the CRM's `new` ARR movements dated in the period."),
    _rev("expansion_arr", "Expansion ARR", "expansion_arr", "money",
         "ARR added by existing customers in the period.",
         "Sum of the CRM's `expansion` ARR movements dated in the period."),
    _rev("contraction_arr", "Contraction ARR", "contraction_arr", "money",
         "ARR lost to downgrades in the period, as a positive amount.",
         "Minus the sum of the CRM's `contraction` ARR movements (recorded negative) dated in the period."),
    _rev("churn_arr", "Churn ARR", "churn_arr", "money",
         "ARR lost to customers leaving in the period, as a positive amount.",
         "Minus the sum of the CRM's `churn` ARR movements (recorded negative) dated in the period."),
    _rev("grr", "Gross revenue retention (GRR)", "grr", "ratio",
         "Share of the starting cohort's ARR kept, ignoring expansion.",
         "(cohort starting ARR − cohort losses) ÷ cohort starting ARR; the cohort is accounts with starting "
         "ARR > 0 and each account's loss is capped at its starting ARR. No cohort: Not applicable (CSP-D-065)."),
    _rev("nrr", "Net revenue retention (NRR)", "nrr", "ratio",
         "Share of the starting cohort's ARR kept, including expansion.",
         "(cohort start − contraction − churn + expansion) ÷ cohort start, over the same cohort as GRR. No "
         "cohort: Not applicable (CSP-D-065)."),
    _rev("churned_logos", "Churned customers", "churned_logos", "count",
         "Customers in the starting cohort that churned to zero ARR in the period.",
         "Count of cohort accounts whose ending ARR is zero or less and that have a churn movement in the period."),
    Metric("customer_accounts", "Customer accounts", "portfolio", "count",
           "Customer accounts in scope.", "Count of CRM accounts of type Customer the grant shows, after the "
           "dashboard filters.", _HEALTH_SOURCE, "Count", "crm_data", _HEALTH_ACCESS, _HEALTH_FRESH,
           "reports.dashboard → `accounts`; reports.health_by_group → `accounts`", "portfolio", (VALUE, GROUPS),
           HEALTH_DIMS, ("regions",), True, "accounts"),
    Metric("health_distribution", "Health distribution", "health", "distribution",
           "Customer accounts in each health status (Healthy, Monitor, At Risk, Critical, Not scored).",
           "Count of customer accounts in scope by effective health status; unscored accounts are Not scored.",
           _HEALTH_SOURCE, "Count per status", "health", _HEALTH_ACCESS, _HEALTH_FRESH,
           "reports.health_distribution and reports.health_by_group (status columns)", "health_distribution",
           (DISTRIBUTION, GROUPS), HEALTH_DIMS, ("regions",), True, "statuses"),
    Metric("at_risk_accounts", "At Risk or Critical accounts", "health", "count",
           "Customer accounts whose effective health status is At Risk or Critical.",
           "Count of customer accounts in scope with status At Risk or Critical.", _HEALTH_SOURCE, "Count",
           "health", _HEALTH_ACCESS, _HEALTH_FRESH, "reports.dashboard → `risky`", "health_distribution",
           (VALUE, GROUPS), HEALTH_DIMS, ("regions",), True, "risky"),
    Metric("renewals_due", "Renewals due", "renewals", "count",
           "Open and delayed CRM renewals due within the window, and any overdue.",
           "Count of CRM renewals with outcome Open or Delayed and a renewal date on or before today + the window.",
           ("crm_renewals",), "Count", "crm_data", "Renewals in the CRM grant",
           "Synced from the CRM (incremental sync every 15 minutes, plus change events)",
           "reports.dashboard → `renewals.count`", "renewal_forecast", (VALUE,), (), ("renewal_days",), False,
           "count"),
    Metric("renewal_arr_due", "Renewal ARR due", "renewals", "money",
           "Current ARR of the open and delayed renewals due within the window.",
           "Sum of `current_arr_usd` over the renewals counted by Renewals due.", ("crm_renewals",), "Sum",
           "crm_data", "Renewals and the COMMERCIAL field class in the CRM grant",
           "Synced from the CRM (incremental sync every 15 minutes, plus change events)",
           "reports.dashboard → `renewals.arr`", "renewal_forecast", (VALUE,), (), ("renewal_days",), False, "arr"),
    Metric("arr_at_risk", "ARR at risk", "renewals", "money",
           "ARR of customers that are At Risk or Critical, or whose next renewal is assessed high risk.",
           "Sum of account ARR over the accounts in the ARR at risk report.",
           ("crm_accounts", "health_current", "crm_renewals", "renewal_assessments"), "Sum", "revenue",
           "The COMMERCIAL field class in the CRM grant", _HEALTH_FRESH,
           "reports.dashboard → `arr_at_risk` (reports.at_risk_rows)", "arr_at_risk", (VALUE,), (), (), False,
           "arr_at_risk"),
    Metric("overdue_tasks", "Overdue tasks", "work", "count",
           "Open tasks past their due date on accounts in scope.", "Count of open tasks with a due date before "
           "today.", ("tasks",), "Count", "task", _HEALTH_ACCESS, "Live", "reports.dashboard → `overdue_tasks`",
           "tasks", (VALUE,), (), (), False, "overdue_tasks"),
    Metric("open_playbooks", "Open playbooks", "work", "count",
           "Playbooks running, waiting or paused on accounts in scope.", "Count of playbook executions with "
           "status running, waiting or paused.", ("playbook_executions",), "Count", "playbook_execution",
           _HEALTH_ACCESS, "Live", "reports.dashboard → `open_playbooks`", "playbooks", (VALUE,), (), (), False,
           "open_playbooks"),
    Metric("open_success_plans", "Open success plans", "work", "count",
           "Success plans in draft, active or at risk on accounts in scope.", "Count of success plans with status "
           "draft, active or at_risk.", ("success_plans",), "Count", "success_plan", _HEALTH_ACCESS, "Live",
           "reports.dashboard → `open_plans`", "success_plans", (VALUE,), (), (), False, "open_plans"),
    Metric("nps", "NPS", "surveys", "survey",
           "Net promoter score of the responses in the date range.",
           "Promoters minus detractors, as a share of responses (−100 to +100) (docs/phase-9/SURVEY_RULES.md).",
           ("survey_responses",), "Over attributed responses in scope, plus fully anonymous ones when no filter "
           "is set", "survey_response", "Attributed responses follow the CRM grant", "Live",
           "reports.dashboard → `surveys.nps`", "surveys", (VALUE,), (), ("date_range",), False, "nps"),
    Metric("csat", "CSAT", "surveys", "survey",
           "Customer satisfaction of the responses in the date range.",
           "Share of 4 and 5 ratings (docs/phase-9/SURVEY_RULES.md).", ("survey_responses",),
           "Over attributed responses in scope, plus fully anonymous ones when no filter is set", "survey_response",
           "Attributed responses follow the CRM grant", "Live", "reports.dashboard → `surveys.csat`", "surveys",
           (VALUE,), (), ("date_range",), False, "csat"),
)
BY_ID = {m.id: m for m in CATALOG}
assert len(BY_ID) == len(CATALOG), "metric ids are unique"
assert all(m.unit in UNITS and set(m.shapes) <= set(SHAPES) and m.family in FAMILIES for m in CATALOG)


def available(user: CurrentUser) -> list[Metric]:
    """The metrics the person's role may read (the catalog shown when adding a widget)."""
    return [m for m in CATALOG if can(user, m.permission)]


def dimension_label(dim: str, segment_label: str = "Segment") -> str:
    return segment_label if dim == "segment" else reports.GROUPS.get(dim, dim)


# ---- running metrics as a viewer --------------------------------------------------------------------------

class Denied(Exception):
    """The viewer may not see this metric; the message says why (shown on the widget)."""


class NoData(Exception):
    """Nothing to show yet (no revenue period computed, no responses)."""


class TooBroad(Exception):
    """The widget's scope is larger than the bound."""


@dataclass
class Viewer:
    db: Database
    user: CurrentUser
    grant: Grant
    now: datetime = field(default_factory=utcnow)
    regions: tuple[str, ...] = ()  # the tenant's regions, for combined figures (D-11)


class Run:
    """One dashboard render as one viewer. Caches what several widgets share (the scope of each filter set, and
    each permission gate, so a refusal is audited once per render). It lives for one request only, so nothing is
    ever reused across tenants, people or grants (architecture §11.4: cache by tenant and authorization context)."""

    def __init__(self, viewer: Viewer, filters: dict | None = None):
        self.v = viewer
        self.base = {k: v for k, v in (filters or {}).items() if k in reports.ACCOUNT_FILTERS and v}
        self._scopes: dict[tuple, reports.Scope] = {}
        self._gates: dict[str, str | None] = {}
        self._products: dict[str, str] | None = None

    @property
    def today(self) -> date:
        return self.v.now.date()

    # -- filters and scope --
    def filters(self, opts: dict) -> dict:
        """The V1 report filters for a widget: the dashboard's account filters plus the widget's options."""
        params = {**self.base, "kind": opts.get("kind", OPTION_DEFAULTS["kind"]),
                  "renewal_days": str(opts.get("renewal_days", OPTION_DEFAULTS["renewal_days"]))}
        days = int(opts.get("date_range", OPTION_DEFAULTS["date_range"]))
        params.update(start=(self.today - timedelta(days=days)).isoformat(), end=self.today.isoformat())
        return reports.parse_filters(params, today=self.today)

    def scope(self, f: dict) -> reports.Scope:
        key = tuple(sorted((k, str(f.get(k) or "")) for k in reports.ACCOUNT_FILTERS))
        if key not in self._scopes:
            flt = self.v.grant.account_filter("account", key="_id")
            if flt is not None:
                n = self.v.db.crm_accounts.count_documents({"deleted": False, "record.account_type": "Customer",
                                                            **flt})
                if n > MAX_SCOPE_ACCOUNTS:
                    raise TooBroad(f"More than {MAX_SCOPE_ACCOUNTS:,} customer accounts are in scope. Add a "
                                   "dashboard filter to narrow it.")
            self._scopes[key] = reports.scope(self.v.db, self.v.grant, f)
        return self._scopes[key]

    def products(self) -> dict[str, str]:
        if self._products is None:  # as reports.health_by_group reads them
            self._products = {p["_id"]: (p.get("record") or {}).get("name") or p["_id"]
                              for p in self.v.db.crm_products.find({}, {"record.name": 1})}
        return self._products

    # -- permission gates (each decided once per render) --
    def gate(self, m: Metric) -> None:
        key = "revenue" if m.family == "revenue" else m.permission
        if key not in self._gates:
            self._gates[key] = self._decide(m)
        if self._gates[key]:
            raise Denied(self._gates[key])

    def _decide(self, m: Metric) -> str | None:
        db, user, grant = self.v.db, self.v.user, self.v.grant
        if m.family == "revenue":
            try:
                return revenue.check_read(db, user, grant)  # V1's rule; audits each refusal
            except Forbidden:
                return "Your role does not include revenue reporting."
        if not can(user, m.permission):
            audit(db, user, "permission_denied", m.permission, None, detail={"action": "read", "via": "dashboard"})
            return "Your role does not include this figure."
        return None

    # -- the widget --
    def compute(self, m: Metric, shape: str, opts: dict, group_by: str = "") -> dict:
        """The figure for one widget as this viewer. Raises Denied, NoData or TooBroad."""
        self.gate(m)
        f = self.filters(opts)
        if opts.get("regions") == "all":
            return self._combined(m, shape, f, opts)
        if m.family == "revenue":
            return self._revenue(m, shape, f, opts, group_by)
        if m.family in ("portfolio", "health"):
            return self._health(m, shape, f, group_by)
        return self._dashboard_figure(m, f)

    # revenue: reports.revenue_figures, the V1 dashboard and revenue trend report
    def period(self, kind: str, which: str) -> str:
        cur = reports.current_period(self.v.db, kind, self.today)
        if cur is None:
            raise NoData("No revenue period has been computed yet.")
        if which == "previous":
            start = revenue.bounds(kind, cur)[0].isoformat()
            prev = self.v.db.revenue_periods.find_one({"kind": kind, "start": {"$lt": start}}, sort=[("start", -1)])
            if prev is None:
                raise NoData("There is no earlier revenue period.")
            return prev["period"]
        return cur

    def _revenue(self, m: Metric, shape: str, f: dict, opts: dict, group_by: str) -> dict:
        db, grant = self.v.db, self.v.grant
        kind = f["kind"]
        sc = self.scope(f)
        if shape == SERIES:
            rows = []
            periods = list(db.revenue_periods.find({"kind": kind}, {"period": 1, "status": 1})
                           .sort("start", -1).limit(MAX_SERIES))
            for p in reversed(periods):
                figs = self._figures(sc, f, kind, p["period"], m.figure)
                if figs:
                    rows.append({"key": p["period"], "label": revenue.label(kind, p["period"]),
                                 "value": figs[m.figure], "status": "Closed" if p["status"] == "closed" else "Open"})
            if not rows:
                raise NoData("No revenue figures yet.")
            return {"rows": rows}
        period = self.period(kind, opts.get("period", "current"))
        label = revenue.label(kind, period)
        if shape == GROUPS:
            snaps = {s["scope_id"]: s for s in reports.account_snapshots(db, grant, [a["id"] for a in sc.accounts],
                                                                         kind, period)}
            groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
            for a in sc.accounts:
                if a["id"] in snaps:
                    for k in reports._group_keys(a, group_by, self.products(), sc):
                        groups[k].append(snaps[a["id"]])
            rows = [{"key": gid, "label": name, "value": revenue.combine(rs)[m.figure],
                     "filter": {group_by: gid} if gid else None}
                    for (gid, name), rs in groups.items()]
            return {"label": label, **_top(rows, m)}
        figs = self._figures(sc, f, kind, period, m.figure)
        if not figs:
            raise NoData(f"No revenue figures for {label} yet.")
        return {"label": label, "value": figs[m.figure]}

    def _figures(self, sc: reports.Scope, f: dict, kind: str, period: str, figure: str) -> dict | None:
        """`reports.revenue_figures`. Its company-snapshot path keeps the report's columns only, so a count it
        leaves out (churned customers) is read from the same stored snapshot, as the V1 revenue page reads it."""
        figs = reports.revenue_figures(self.v.db, self.v.grant, sc, f, kind, period)
        if figs is not None and figure not in figs:
            s = self.v.db.revenue_snapshots.find_one({"_id": f"{kind}:{period}:company:all"}) or {}
            figs = {**figs, figure: s.get(figure)}
        return figs

    # health and portfolio: reports.dashboard, reports.health_distribution, reports.health_by_group
    def _health(self, m: Metric, shape: str, f: dict, group_by: str) -> dict:
        sc = self.scope(f)
        if shape == GROUPS:
            groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
            for a in sc.accounts:
                for k in reports._group_keys(a, group_by, self.products(), sc):
                    groups[k].append(a)
            rows = []
            for (gid, name), accs in groups.items():
                c = Counter(a["status"] for a in accs)
                row = {"key": gid, "label": name, "value": _health_value(m, c, len(accs)),
                       "filter": {group_by: gid} if gid and group_by in reports.ACCOUNT_FILTERS else None}
                if m.unit == "distribution":
                    row["counts"] = {s: c.get(s, 0) for s in (*reports.STATUSES, "Not scored")}
                rows.append(row)
            out = _top(rows, m)
            if group_by == "product":
                out["notes"] = ["An account with several active products counts once under each product."]
            return out
        c = Counter(a["status"] for a in sc.accounts)
        if m.unit == "distribution":
            return {"rows": [{"key": s, "label": s, "value": c.get(s, 0), "filter": {"health_status": s}}
                             for s in (*reports.STATUSES, "Not scored")], "value": len(sc.accounts)}
        return {"value": _health_value(m, c, len(sc.accounts))}

    # renewals, ARR at risk, work and surveys: the V1 executive dashboard's own functions
    def _dashboard_figure(self, m: Metric, f: dict) -> dict:
        db, grant = self.v.db, self.v.grant
        sc = self.scope(f)
        ids = [a["id"] for a in sc.accounts]
        if m.family == "renewals" and m.id != "arr_at_risk":
            ren = reports._renewals(db, grant, ids, f["renewal_days"], self.today)
            if ren is None:
                raise Denied("The CRM does not let you see renewals.")
            summary = reports.renewals_summary(ren, sc.commercial)
            if summary[m.figure] is None:
                raise Denied("The CRM does not give you access to commercial figures.")
            return {"value": summary[m.figure], "label": f"Due within {f['renewal_days']} days"}
        if m.id == "arr_at_risk":
            if not sc.commercial:
                raise Denied("The CRM does not give you access to commercial figures.")
            return {"value": reports._sum(reports.at_risk_rows(db, grant, sc, f, self.today), "arr")}
        if m.id == "overdue_tasks":
            _, overdue = reports._task_counts(db, ids, self.today)
            return {"value": sum(overdue.values())}
        if m.id == "open_playbooks":
            return {"value": reports.open_playbooks(db, ids)}
        if m.id == "open_success_plans":
            return {"value": reports.open_plans(db, ids)}
        if m.family == "surveys":
            heads = reports.survey_headlines(db, grant, ids, f)
            label = f"Last {(f['end'] - f['start']).days} days"
            if m.id not in heads:
                raise NoData(f"No {m.title} responses in the last {(f['end'] - f['start']).days} days.")
            h = heads[m.id]
            return {"value": h.get("value"), "display": h.get("display"), "n": h.get("n"), "label": label}
        raise LookupError(m.id)

    # D-11: combined figures across the tenant's regions, from aggregate-only documents (CSP-D-137)
    def _combined(self, m: Metric, shape: str, f: dict, opts: dict) -> dict:
        from . import region_aggregates
        grant = self.v.grant
        if not m.cross_region or shape not in (VALUE, DISTRIBUTION):
            raise Denied("A combined figure across regions is not approved for this metric.")
        if reports.narrowed(f):
            raise Denied("Combined figures across regions are company-wide, so dashboard filters cannot apply. "
                         "Remove the filters, or show this region only.")
        obj = "arr_movement" if m.family == "revenue" else "account"
        if grant.object_scope(obj) != "all":
            raise Denied("Combined figures across regions cover every account, and your CRM access covers only "
                         "some of them.")
        regions = self.v.regions or ()
        if m.family == "revenue":
            period = self.period(f["kind"], opts.get("period", "current"))
            agg = region_aggregates.combined(self.v.db, regions, "revenue", f["kind"], period, self.v.now)
            label = revenue.label(f["kind"], period)
        else:
            agg = region_aggregates.combined(self.v.db, regions, "health", now=self.v.now)
            label = "All regions"
        parts = [{"region": p["region"], "computed_at": p["computed_at"],
                  "value": _aggregate_value(m, p["values"])} for p in agg["parts"]]
        out = {"label": label, "regions": parts, "missing": agg["missing"], "combined": True}
        if agg["total"] is None:
            return {**out, "incomplete": True}
        if m.unit == "distribution":
            out["rows"] = [{"key": s, "label": s, "value": agg["total"].get(s, 0)}
                           for s in (*reports.STATUSES, "Not scored")]
        out["value"] = _aggregate_value(m, agg["total"])
        return out


def _health_value(m: Metric, c: Counter, n: int):
    if m.id == "at_risk_accounts":
        return sum(c.get(s, 0) for s in reports.RISKY)
    return n  # customer_accounts, and the total of a distribution


def _aggregate_value(m: Metric, values: dict):
    if m.family == "revenue":
        return values.get(m.figure)
    if m.id == "at_risk_accounts":
        return sum(values.get(s, 0) for s in reports.RISKY)
    return values.get("accounts")


def _top(rows: list[dict], m: Metric) -> dict:
    """Groups ordered as the V1 grouped report orders them (named groups by name, then the unnamed one), at most
    MAX_GROUPS shown; for money, largest first."""
    if m.unit == "money":
        rows.sort(key=lambda r: (-(r["value"] or 0), r["label"]))
    else:
        rows.sort(key=lambda r: (not r["key"], r["label"]))
    return {"rows": rows[:MAX_GROUPS], "more": max(0, len(rows) - MAX_GROUPS)}
