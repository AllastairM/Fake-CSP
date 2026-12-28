"""Reports and the executive dashboard (guide Phase 10; PRD sections 4 and 13).

Every report starts from the same **scope**: the customer accounts the person's CRM grant shows, narrowed by
the PRD 4 filters (account, parent, CSM, team, segment, region, data region, product, health model and status).
Totals, charts and exports are computed over that scope only, so a number never includes an account the
person cannot open (ROLE_MAPPING section 4). Field-level rules apply too:

* money columns appear only when the grant holds the CRM COMMERCIAL class;
* renewal rows only where the grant shows renewals, ARR movements only where it shows them;
* a report's own permission object (security.PERMISSIONS) decides whether the person may run it at all.

Shared saved views run with the *viewer's* grant, never their author's (services/saved_views.py).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median

from pymongo.database import Database

from ..access import Grant
from ..db import as_utc, utcnow
from ..security import CurrentUser, can
from . import revenue
from .customers import HEALTH_OPTIONS

STATUSES = ("Healthy", "Monitor", "At Risk", "Critical")
RISKY = ("At Risk", "Critical")
RENEWAL_DAYS = (30, 60, 90, 180, 365)
GROUPS = {"segment": "Segment", "product": "Product", "csm": "CSM", "team": "CS team", "region": "Region",
          "data_region": "Data region"}
DATA_REGIONS = ("us-east-1", "eu-west-1")
MAX_ROWS = 10_000  # report and export ceiling
_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_PERIOD = re.compile(r"^\d{4}(-(0[1-9]|1[0-2])|-Q[1-4])?$")


class ReportDenied(Exception):
    """The person may not run this report; the message says why (shown, and audited by the caller)."""


# ---- filters ------------------------------------------------------------------------------------------------

FILTER_KEYS = ("start", "end", "kind", "period", "account", "parent", "csm", "team", "segment", "region",
               "data_region", "product", "health_model", "health_status", "renewal_days", "group_by")
ACCOUNT_FILTERS = ("account", "parent", "csm", "team", "segment", "region", "data_region", "product",
                   "health_model", "health_status")


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def parse_filters(params, today: date | None = None) -> dict:
    """Validated filters from query parameters or a saved view. Unknown keys and bad values are dropped, never
    passed to a query. Dates default to the last 90 days; the revenue period to the current quarter."""
    today = today or utcnow().date()
    get = params.get
    f: dict = {}
    start, end = _day(get("start")), _day(get("end"))
    if start and end and start > end:
        start, end = end, start
    f["end"] = min(end or today, today + timedelta(days=366))
    f["start"] = start if start and (f["end"] - start).days <= 3 * 366 else f["end"] - timedelta(days=90)
    f["kind"] = get("kind") if get("kind") in revenue.KINDS else "quarter"
    f["period"] = get("period") if _PERIOD.match(get("period") or "") else ""
    for key in ("account", "parent", "csm", "team", "product", "health_model"):
        v = (get(key) or "").strip()
        f[key] = v if _ID.match(v) else ""
    for key in ("segment", "region"):
        f[key] = (get(key) or "").strip()[:80]
    f["data_region"] = get("data_region") if get("data_region") in DATA_REGIONS else ""
    f["health_status"] = get("health_status") if get("health_status") in HEALTH_OPTIONS else ""
    try:
        days = int(get("renewal_days") or 90)
    except ValueError:
        days = 90
    f["renewal_days"] = days if days in RENEWAL_DAYS else 90
    f["group_by"] = get("group_by") if get("group_by") in GROUPS else "segment"
    return f


def to_params(f: dict) -> dict[str, str]:
    """Filters as strings (query string, saved views), leaving out defaults that carry no choice."""
    out = {}
    for k in FILTER_KEYS:
        v = f.get(k)
        if v in (None, ""):
            continue
        out[k] = v.isoformat() if isinstance(v, date) else str(v)
    return out


def narrowed(f: dict) -> bool:
    """True when an account-level filter is set (company-wide snapshots no longer apply)."""
    return any(f.get(k) for k in ACCOUNT_FILTERS)


# ---- scope --------------------------------------------------------------------------------------------------

@dataclass
class Scope:
    accounts: list[dict]  # visible customer accounts after the filters
    by_id: dict[str, dict]
    names: dict[str, str]  # CSP user id or CRM user id -> name
    teams: dict[str, str]
    segment_label: str
    commercial: bool


def _people(db: Database) -> dict[str, str]:
    out = {u["_id"]: u["name"] for u in db.crm_users.find({}, {"name": 1})}
    out.update({u["_id"]: u["name"] for u in db.users.find({}, {"name": 1})})
    return out


def scope(db: Database, grant: Grant, f: dict) -> Scope:
    seg_field = revenue.settings(db)["segment_field"]
    names, teams = _people(db), {t["_id"]: t["name"] for t in db.cs_teams.find({}, {"name": 1})}
    flt = grant.account_filter("account", key="_id")
    if flt is None:
        return Scope([], {}, names, teams, revenue.SEGMENT_FIELDS[seg_field], grant.commercial)
    docs = list(db.crm_accounts.find({"deleted": False, "record.account_type": "Customer", **flt}))
    ids = [d["_id"] for d in docs]
    assign = {a["_id"]: a for a in db.csm_assignments.find({"_id": {"$in": ids}})}
    health = {h["_id"]: h for h in db.health_current.find({"_id": {"$in": ids}})}
    products: dict[str, set[str]] = defaultdict(set)
    if grant.object_scope("subscription") != "none":
        for s in db.crm_subscriptions.find({"deleted": False, "account_id": {"$in": ids},
                                            "record.status": "Active"}, {"account_id": 1, "record.product_id": 1}):
            if grant.sees(s["account_id"], "subscription"):
                products[s["account_id"]].add(s["record"].get("product_id"))
    all_names = {d["_id"]: d["record"].get("display_name") for d in docs}
    rows = []
    for d in docs:
        r, a, h = d["record"], assign.get(d["_id"]) or {}, health.get(d["_id"]) or {}
        status = h.get("effective_status") if h.get("scored") else "Not scored"
        rows.append({
            "id": d["_id"], "name": r.get("display_name") or d["_id"], "parent_id": r.get("parent_id"),
            "parent_name": all_names.get(r.get("parent_id")) or (r.get("parent_id") and "Hidden account"),
            "lifecycle": r.get("lifecycle_stage"), "segment": r.get(seg_field), "region": r.get("region"),
            "data_region": r.get("data_region"), "csm_id": a.get("primary_csm_id"),
            "csm_name": names.get(a.get("primary_csm_id")) if a.get("primary_csm_id") else None,
            "team_id": a.get("cs_team_id"), "team_name": teams.get(a.get("cs_team_id")),
            "status": status or "Not scored", "score": h.get("effective_score") if h.get("scored") else None,
            "trend": h.get("trend"), "model_id": h.get("model_id"), "model_name": h.get("model_name"),
            "arr": r.get("arr_usd") if grant.commercial else None, "products": products.get(d["_id"], set()),
        })
    keep = [x for x in rows if _matches(x, f)]
    keep.sort(key=lambda x: (x["name"].lower(), x["id"]))
    return Scope(keep, {x["id"]: x for x in keep}, names, teams, revenue.SEGMENT_FIELDS[seg_field],
                 grant.commercial)


def _matches(a: dict, f: dict) -> bool:
    return ((not f.get("account") or a["id"] == f["account"])
            and (not f.get("parent") or a["parent_id"] == f["parent"] or a["id"] == f["parent"])
            and (not f.get("csm") or a["csm_id"] == f["csm"])
            and (not f.get("team") or a["team_id"] == f["team"])
            and (not f.get("segment") or a["segment"] == f["segment"])
            and (not f.get("region") or a["region"] == f["region"])
            and (not f.get("data_region") or a["data_region"] == f["data_region"])
            and (not f.get("product") or f["product"] in a["products"])
            and (not f.get("health_model") or a["model_id"] == f["health_model"])
            and (not f.get("health_status") or a["status"] == f["health_status"]))


def filter_options(db: Database, grant: Grant) -> dict:
    """Choices for the filter bar, from the visible accounts only."""
    sc = scope(db, grant, {})
    acc = sc.accounts
    products = {p["_id"]: (p.get("record") or {}).get("name") or p["_id"]
                for p in db.crm_products.find({"deleted": False}, {"record.name": 1})}
    return {
        "accounts": [(a["id"], a["name"]) for a in acc],
        "parents": sorted({(a["parent_id"], a["parent_name"]) for a in acc if a["parent_id"] and a["parent_name"]},
                          key=lambda x: x[1] or ""),
        "csms": sorted({(a["csm_id"], a["csm_name"] or a["csm_id"]) for a in acc if a["csm_id"]}, key=lambda x: x[1]),
        "teams": sorted(sc.teams.items(), key=lambda x: x[1]),
        "segments": sorted({a["segment"] for a in acc if a["segment"]}),
        "regions": sorted({a["region"] for a in acc if a["region"]}),
        "data_regions": list(DATA_REGIONS),
        "products": sorted(((pid, products.get(pid, pid)) for pid in {p for a in acc for p in a["products"] if p}),
                           key=lambda x: x[1]),
        "models": [(m["_id"], m["name"]) for m in db.health_models.find({}, {"name": 1}).sort("name", 1)],
        "statuses": list(HEALTH_OPTIONS), "renewal_days": list(RENEWAL_DAYS), "kinds": list(revenue.KINDS),
        "groups": list(GROUPS.items()), "segment_label": sc.segment_label,
    }


# ---- report registry ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Report:
    key: str
    title: str
    category: str
    permission: str
    summary: str
    uses: tuple[str, ...]  # filter groups the page shows: dates, period, renewal, group


CATEGORIES = ("Portfolio", "Health", "Revenue", "Engagement", "Surveys")
REPORTS: tuple[Report, ...] = (
    Report("portfolio", "Customer portfolio", "Portfolio", "crm_data",
           "Every customer account in scope with its CSM, health, ARR, next renewal and open work.", ("renewal",)),
    Report("portfolio_by_csm", "Portfolio by CSM", "Portfolio", "crm_data",
           "Accounts, health mix, ARR, renewals and overdue tasks for each CSM.", ("renewal",)),
    Report("health_distribution", "Health distribution", "Health", "health",
           "Accounts and ARR in each health status.", ()),
    Report("health_by_group", "Health by segment, product or team", "Health", "health",
           "Health mix and average score grouped by segment, product, CSM, team or region.", ("group",)),
    Report("health_trend", "Health trend", "Health", "health",
           "Average score and status mix month by month, from stored health scores.", ("dates",)),
    Report("health_movers", "Accounts improving and declining", "Health", "health",
           "Score change between the start and end of the date range.", ("dates",)),
    Report("revenue_trend", "ARR, GRR and NRR", "Revenue", "revenue",
           "Starting and ending ARR, new, expansion, contraction and churn, GRR and NRR by period.", ("period",)),
    Report("renewal_forecast", "Renewal forecast", "Revenue", "revenue",
           "Open renewals in the window with current and expected ARR, confidence and risk.", ("renewal",)),
    Report("arr_at_risk", "ARR at risk", "Revenue", "revenue",
           "ARR of accounts that are At Risk or Critical, or whose renewal is assessed high risk.", ("renewal",)),
    Report("activities", "Customer activities", "Engagement", "cs_activity",
           "Meetings, calls, emails and notes logged in the date range, by account.", ("dates",)),
    Report("tasks", "Open and overdue tasks", "Engagement", "task",
           "Open, overdue and completed tasks by owner.", ("dates",)),
    Report("playbooks", "Playbook execution", "Engagement", "playbook_execution",
           "Playbooks started in the date range by template: running, completed, cancelled, failed, time taken.",
           ("dates",)),
    Report("success_plans", "Success plan progress", "Engagement", "success_plan",
           "Each account's success plan: status, objectives, milestones and progress.", ()),
    Report("automations", "Automation runs", "Engagement", "automation",
           "Automation runs in the date range: succeeded, failed, skipped and success rate.", ("dates",)),
    Report("surveys", "Survey participation and results", "Surveys", "survey_response",
           "Invitations, responses, response rate and score for each survey in the date range.", ("dates",)),
)
BY_KEY = {r.key: r for r in REPORTS}


def available(user: CurrentUser) -> list[Report]:
    return [r for r in REPORTS if can(user, r.permission)]


def _col(key: str, label: str, kind: str = "text") -> dict:
    return {"key": key, "label": label, "kind": kind}


def _money_cols(sc: Scope, *cols: dict) -> list[dict]:
    return list(cols) if sc.commercial else []


def run(db: Database, user: CurrentUser, grant: Grant, key: str, f: dict, now: datetime | None = None) -> dict:
    """Run one report: {key, title, columns, rows, total, chart, notes}. Raises ReportDenied."""
    rep = BY_KEY.get(key)
    if rep is None:
        raise KeyError(key)
    if not can(user, rep.permission):
        raise ReportDenied("Your role does not include this report.")
    now = now or utcnow()
    sc = scope(db, grant, f)
    out = {"key": key, "title": rep.title, "category": rep.category, "columns": [], "rows": [], "total": None,
           "chart": None, "notes": [], "scope_count": len(sc.accounts)}
    if not sc.commercial:
        out["notes"].append("ARR and other commercial figures are hidden: the CRM does not give you that field class.")
    BUILDERS[key](db, user, grant, sc, f, now, out)
    if len(out["rows"]) > MAX_ROWS:
        out["rows"] = out["rows"][:MAX_ROWS]
        out["notes"].append(f"Only the first {MAX_ROWS:,} rows are shown. Narrow the filters to see the rest.")
    return out


def _status_chart(counts: Counter, link: str | None = None) -> dict:
    return {"items": [{"label": s, "value": counts.get(s, 0)} for s in (*STATUSES, "Not scored")], "link": link}


# ---- portfolio ----------------------------------------------------------------------------------------------

def _renewals(db: Database, grant: Grant, ids: list[str], days: int, today: date) -> list[dict] | None:
    """Open renewals within `days` (and overdue ones) for the accounts where renewals are visible."""
    flt = grant.account_filter("renewal")
    if flt is None:
        return None
    until = (today + timedelta(days=days)).isoformat()
    docs = db.crm_renewals.find({"deleted": False, "account_id": {"$in": ids}, **flt,
                                 "record.outcome": {"$in": ["Open", "Delayed"]},
                                 "record.renewal_date": {"$lte": until}}).sort("record.renewal_date", 1)
    found = {a["crm_renewal_id"]: a for a in db.renewal_assessments.find({}, {"crm_renewal_id": 1, "risk": 1})}
    out = []
    for d in docs:
        rec = grant.redact("renewal", d["record"])
        out.append({"id": d["_id"], "account_id": d["account_id"], "date": rec.get("renewal_date"),
                    "current": rec.get("current_arr_usd"), "expected": rec.get("expected_arr_usd"),
                    "confidence": rec.get("forecast_confidence"), "outcome": rec.get("outcome"),
                    "risk": (found.get(d["_id"]) or {}).get("risk")})
    return out


def _task_counts(db: Database, ids: list[str], today: date) -> tuple[Counter, Counter]:
    open_, overdue = Counter(), Counter()
    for t in db.tasks.find({"account_id": {"$in": ids}, "status": "open", "archived_at": None}, {"account_id": 1, "due_date": 1}):
        open_[t["account_id"]] += 1
        if t.get("due_date") and t["due_date"] < today.isoformat():
            overdue[t["account_id"]] += 1
    return open_, overdue


def _portfolio(db, user, grant, sc, f, now, out):
    today = now.date()
    ids = [a["id"] for a in sc.accounts]
    ren = _renewals(db, grant, ids, f["renewal_days"], today)
    next_ren = {}
    for r in ren or []:
        next_ren.setdefault(r["account_id"], r)
    open_, overdue = _task_counts(db, ids, today)
    out["columns"] = [_col("name", "Account", "account"), _col("parent_name", "Parent"),
                      _col("segment", sc.segment_label), _col("region", "Region"), _col("data_region", "Data region"),
                      _col("csm_name", "CSM"), _col("team_name", "CS team"), _col("status", "Health", "status"),
                      _col("score", "Score", "int"), _col("trend", "Trend"),
                      *_money_cols(sc, _col("arr", "ARR", "money")),
                      *([_col("next_renewal", "Next renewal", "date")] if ren is not None else []),
                      _col("open_tasks", "Open tasks", "int"), _col("overdue_tasks", "Overdue tasks", "int")]
    for a in sc.accounts:
        out["rows"].append({**{k: a[k] for k in ("id", "name", "parent_name", "segment", "region", "data_region",
                                                 "csm_name", "team_name", "status", "score", "trend", "arr")},
                            "account_id": a["id"], "next_renewal": (next_ren.get(a["id"]) or {}).get("date"),
                            "open_tasks": open_[a["id"]], "overdue_tasks": overdue[a["id"]]})
    out["total"] = {"name": f"{len(out['rows'])} accounts", "arr": _sum(out["rows"], "arr") if sc.commercial else None,
                    "open_tasks": sum(open_.values()), "overdue_tasks": sum(overdue.values())}
    out["chart"] = _status_chart(Counter(a["status"] for a in sc.accounts))
    if ren is None:
        out["notes"].append("Renewals are hidden: the CRM does not let you see renewals.")


def _portfolio_by_csm(db, user, grant, sc, f, now, out):
    today = now.date()
    ids = [a["id"] for a in sc.accounts]
    ren = _renewals(db, grant, ids, f["renewal_days"], today)
    ren_by = Counter(r["account_id"] for r in ren or [])
    _, overdue = _task_counts(db, ids, today)
    groups: dict[str, list[dict]] = defaultdict(list)
    for a in sc.accounts:
        groups[a["csm_id"] or ""].append(a)
    out["columns"] = [_col("csm", "CSM"), _col("accounts", "Accounts", "int"),
                      *[_col(s, s, "int") for s in (*STATUSES, "Not scored")],
                      *_money_cols(sc, _col("arr", "ARR", "money")),
                      *([_col("renewals", f"Renewals in {f['renewal_days']} days", "int")] if ren is not None else []),
                      _col("overdue_tasks", "Overdue tasks", "int")]
    for cid, accs in sorted(groups.items(), key=lambda kv: (not kv[0], sc.names.get(kv[0], kv[0]))):
        c = Counter(a["status"] for a in accs)
        out["rows"].append({"csm": sc.names.get(cid, cid) if cid else "No CSM assigned", "accounts": len(accs),
                            **{s: c.get(s, 0) for s in (*STATUSES, "Not scored")},
                            "arr": _sum(accs, "arr") if sc.commercial else None,
                            "renewals": sum(ren_by[a["id"]] for a in accs),
                            "overdue_tasks": sum(overdue[a["id"]] for a in accs),
                            "filter": {"csm": cid} if cid else None})
    out["total"] = {"csm": "All", "accounts": len(sc.accounts),
                    **{s: sum(r[s] for r in out["rows"]) for s in (*STATUSES, "Not scored")},
                    "arr": _sum(sc.accounts, "arr") if sc.commercial else None,
                    "renewals": sum(r["renewals"] for r in out["rows"]),
                    "overdue_tasks": sum(r["overdue_tasks"] for r in out["rows"])}


def _sum(rows: list[dict], key: str) -> float:
    return round(sum(r.get(key) or 0 for r in rows), 2)


# ---- health -------------------------------------------------------------------------------------------------

def _health_distribution(db, user, grant, sc, f, now, out):
    c = Counter(a["status"] for a in sc.accounts)
    total = len(sc.accounts)
    out["columns"] = [_col("status", "Health", "status"), _col("accounts", "Accounts", "int"),
                      _col("share", "Share", "pct"), *_money_cols(sc, _col("arr", "ARR", "money"))]
    for s in (*STATUSES, "Not scored"):
        accs = [a for a in sc.accounts if a["status"] == s]
        out["rows"].append({"status": s, "accounts": c.get(s, 0), "share": c.get(s, 0) / total if total else None,
                            "arr": _sum(accs, "arr") if sc.commercial else None, "filter": {"health_status": s}})
    out["total"] = {"status": "All", "accounts": total, "share": 1.0 if total else None,
                    "arr": _sum(sc.accounts, "arr") if sc.commercial else None}
    out["chart"] = _status_chart(c)


def _group_keys(a: dict, by: str, products: dict[str, str], sc: Scope) -> list[tuple[str, str]]:
    if by == "product":
        return [(p, products.get(p, p)) for p in sorted(a["products"]) if p] or [("", "No active product")]
    if by == "csm":
        return [(a["csm_id"] or "", a["csm_name"] or "No CSM assigned")]
    if by == "team":
        return [(a["team_id"] or "", a["team_name"] or "No team")]
    value = a.get(by)
    return [(value or "", value or "Not recorded")]


def _health_by_group(db, user, grant, sc, f, now, out):
    by = f["group_by"]
    products = {p["_id"]: (p.get("record") or {}).get("name") or p["_id"]
                for p in db.crm_products.find({}, {"record.name": 1})}
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for a in sc.accounts:
        for k in _group_keys(a, by, products, sc):
            groups[k].append(a)
    label = sc.segment_label if by == "segment" else GROUPS[by]
    out["columns"] = [_col("group", label), _col("accounts", "Accounts", "int"),
                      *[_col(s, s, "int") for s in (*STATUSES, "Not scored")],
                      _col("average", "Average score", "num"), _col("risky_share", "At Risk or Critical", "pct")]
    for (gid, name), accs in sorted(groups.items(), key=lambda kv: (not kv[0][0], kv[0][1])):
        c = Counter(a["status"] for a in accs)
        scores = [a["score"] for a in accs if a["score"] is not None]
        out["rows"].append({"group": name, "accounts": len(accs), **{s: c.get(s, 0) for s in (*STATUSES, "Not scored")},
                            "average": round(sum(scores) / len(scores), 1) if scores else None,
                            "risky_share": sum(c.get(s, 0) for s in RISKY) / len(accs),
                            "filter": {by: gid} if gid and by in ACCOUNT_FILTERS else None})
    if by == "product":
        out["notes"].append("An account with several active products counts once under each product.")


def _scores(db: Database, ids: list[str], start: datetime, end: datetime) -> list[dict]:
    return list(db.health_scores.find({"account_id": {"$in": ids}, "scored": True,
                                       "calculated_at": {"$gte": start, "$lt": end}},
                                      {"account_id": 1, "score": 1, "status": 1, "calculated_at": 1})
                .sort("calculated_at", 1))


def _month_starts(start: date, end: date) -> list[date]:
    out, d = [], date(start.year, start.month, 1)
    while d <= end:
        out.append(d)
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return out


def _dt(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=as_utc(utcnow()).tzinfo)


def _health_trend(db, user, grant, sc, f, now, out):
    ids = [a["id"] for a in sc.accounts]
    start = max(f["start"], f["end"] - timedelta(days=3 * 366))
    rows = _scores(db, ids, _dt(date(start.year, start.month, 1)), _dt(f["end"] + timedelta(days=1)))
    by_month: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in rows:  # the last score of each account in each month
        by_month[as_utc(r["calculated_at"]).strftime("%Y-%m")][r["account_id"]] = r
    out["columns"] = [_col("month", "Month"), _col("accounts", "Accounts scored", "int"),
                      _col("average", "Average score", "num"), *[_col(s, s, "int") for s in STATUSES]]
    for m in _month_starts(start, f["end"]):
        label = m.strftime("%Y-%m")
        last = list(by_month.get(label, {}).values())
        c = Counter(x["status"] for x in last)
        out["rows"].append({"month": label, "accounts": len(last),
                            "average": round(sum(x["score"] for x in last) / len(last), 1) if last else None,
                            **{s: c.get(s, 0) for s in STATUSES}})
    out["notes"].append("Each account counts once a month, with its last score that month.")


def _health_movers(db, user, grant, sc, f, now, out):
    ids = [a["id"] for a in sc.accounts]
    start, end = _dt(f["start"]), _dt(f["end"] + timedelta(days=1))
    before: dict[str, dict] = {}
    for r in db.health_scores.find({"account_id": {"$in": ids}, "scored": True, "calculated_at": {"$lt": start}},
                                   {"account_id": 1, "score": 1, "status": 1, "calculated_at": 1}).sort("calculated_at", 1):
        before[r["account_id"]] = r
    first_in: dict[str, dict] = {}
    last_in: dict[str, dict] = {}
    for r in _scores(db, ids, start, end):
        first_in.setdefault(r["account_id"], r)
        last_in[r["account_id"]] = r
    out["columns"] = [_col("name", "Account", "account"), _col("from_status", "From", "status"),
                      _col("from_score", "Score then", "int"), _col("to_status", "To", "status"),
                      _col("to_score", "Score now", "int"), _col("change", "Change", "signed"),
                      _col("direction", "Direction")]
    for aid, last in last_in.items():
        first = before.get(aid) or first_in[aid]
        change = last["score"] - first["score"]
        if change == 0:
            continue
        out["rows"].append({"account_id": aid, "name": sc.by_id[aid]["name"], "from_status": first["status"],
                            "from_score": first["score"], "to_status": last["status"], "to_score": last["score"],
                            "change": change, "direction": "Improving" if change > 0 else "Declining"})
    out["rows"].sort(key=lambda r: (r["change"], r["name"]))
    improving = sum(1 for r in out["rows"] if r["change"] > 0)
    out["total"] = {"name": f"{improving} improving, {len(out['rows']) - improving} declining"}
    out["notes"].append("Compares each account's score just before the range (or its first score in it) with its "
                        "last score in the range. Unchanged accounts are left out.")


# ---- revenue ------------------------------------------------------------------------------------------------

def _revenue_gate(db: Database, user: CurrentUser, grant: Grant) -> None:
    reason = revenue.check_read(db, user, grant)  # raises Forbidden for roles without revenue; audits denials
    if reason:
        raise ReportDenied(reason)


REV_COLS = (("starting_arr", "Starting ARR", "money"), ("new_arr", "New", "money"),
            ("expansion_arr", "Expansion", "money"), ("contraction_arr", "Contraction", "money"),
            ("churn_arr", "Churn", "money"), ("ending_arr", "Ending ARR", "money"), ("grr", "GRR", "pct"),
            ("nrr", "NRR", "pct"))


def revenue_figures(db: Database, grant: Grant, sc: Scope, f: dict, kind: str, period: str) -> dict | None:
    """One period's figures for the scope: the stored company snapshot when nothing narrows it and the grant
    sees every account; otherwise the account snapshots of the visible scoped accounts, combined."""
    if not narrowed(f) and grant.object_scope("arr_movement") == "all":
        s = db.revenue_snapshots.find_one({"_id": f"{kind}:{period}:company:all"})
        return {k: s.get(k) for k, _, _ in REV_COLS} if s else None
    snaps = account_snapshots(db, grant, [a["id"] for a in sc.accounts], kind, period)
    return revenue.combine(snaps) if snaps else None


def account_snapshots(db: Database, grant: Grant, ids: list[str], kind: str, period: str) -> list[dict]:
    """The stored account snapshots of one period for the accounts in `ids` whose ARR movements the grant shows."""
    ids = [a for a in ids if grant.sees(a, "arr_movement")]
    return list(db.revenue_snapshots.find({"kind": kind, "period": period, "scope": "account",
                                           "scope_id": {"$in": ids}}))


def _revenue_trend(db, user, grant, sc, f, now, out):
    _revenue_gate(db, user, grant)
    kind = f["kind"]
    out["columns"] = [_col("period", "Period"), *[_col(k, lbl, t) for k, lbl, t in REV_COLS], _col("status", "Status")]
    for p in db.revenue_periods.find({"kind": kind}).sort("start", 1):
        figs = revenue_figures(db, grant, sc, f, kind, p["period"])
        if figs:
            out["rows"].append({"period": revenue.label(kind, p["period"]), **figs,
                                "status": "Closed" if p["status"] == "closed" else "Open"})
    out["chart"] = {"items": [{"label": r["period"], "value": r["ending_arr"] or 0} for r in out["rows"][-8:]],
                    "money": True}
    if narrowed(f) or grant.object_scope("arr_movement") != "all":
        out["notes"].append("Figures combine the account snapshots of the accounts in scope; company-wide "
                            "snapshots apply only with no account filter.")


def _renewal_forecast(db, user, grant, sc, f, now, out):
    _revenue_gate(db, user, grant)
    ren = _renewals(db, grant, [a["id"] for a in sc.accounts], f["renewal_days"], now.date())
    if ren is None:
        raise ReportDenied("The CRM does not let you see renewals.")
    out["columns"] = [_col("name", "Account", "account"), _col("date", "Renewal date", "date"),
                      _col("days", "Days", "int"), _col("current", "Current ARR", "money"),
                      _col("expected", "Expected ARR", "money"), _col("confidence", "CRM confidence"),
                      _col("risk", "CSP risk"), _col("status", "Health", "status")]
    today = now.date()
    for r in ren:
        a = sc.by_id[r["account_id"]]
        out["rows"].append({"account_id": a["id"], "name": a["name"], "date": r["date"],
                            "days": (date.fromisoformat(r["date"]) - today).days if r["date"] else None,
                            "current": r["current"], "expected": r["expected"], "confidence": r["confidence"],
                            "risk": (r["risk"] or "not assessed").capitalize(), "status": a["status"]})
    out["total"] = {"name": f"{len(out['rows'])} renewals", "current": _sum(out["rows"], "current"),
                    "expected": _sum(out["rows"], "expected")}
    out["notes"].append(f"Open and delayed renewals due within {f['renewal_days']} days, and any overdue.")


def at_risk_rows(db: Database, grant: Grant, sc: Scope, f: dict, today: date) -> list[dict]:
    ren = _renewals(db, grant, [a["id"] for a in sc.accounts], 3660, today) or []
    next_ren: dict[str, dict] = {}
    for r in ren:
        next_ren.setdefault(r["account_id"], r)
    rows = []
    for a in sc.accounts:
        r = next_ren.get(a["id"]) or {}
        reasons = ([f"Health {a['status']}"] if a["status"] in RISKY else []) + (
            ["Renewal assessed high risk"] if r.get("risk") == "high" else [])
        if reasons:
            rows.append({"account_id": a["id"], "name": a["name"], "status": a["status"], "score": a["score"],
                         "arr": a["arr"], "next_renewal": r.get("date"), "reasons": "; ".join(reasons)})
    return rows


def _arr_at_risk(db, user, grant, sc, f, now, out):
    _revenue_gate(db, user, grant)
    out["columns"] = [_col("name", "Account", "account"), _col("status", "Health", "status"),
                      _col("score", "Score", "int"), _col("arr", "ARR", "money"),
                      _col("next_renewal", "Next renewal", "date"), _col("reasons", "Why")]
    out["rows"] = sorted(at_risk_rows(db, grant, sc, f, now.date()), key=lambda r: (-(r["arr"] or 0), r["name"]))
    out["total"] = {"name": f"{len(out['rows'])} accounts", "arr": _sum(out["rows"], "arr")}


# ---- engagement ---------------------------------------------------------------------------------------------

def _window(f: dict) -> dict:
    return {"$gte": _dt(f["start"]), "$lt": _dt(f["end"] + timedelta(days=1))}


def _activities(db, user, grant, sc, f, now, out):
    from .engagement import ACTIVITY_TYPES
    ids = [a["id"] for a in sc.accounts]
    counts: dict[str, Counter] = defaultdict(Counter)
    last: dict[str, datetime] = {}
    for x in db.activities.find({"account_id": {"$in": ids}, "archived_at": None, "occurred_at": _window(f)},
                                {"account_id": 1, "type": 1, "occurred_at": 1}):
        counts[x["account_id"]][x.get("type")] += 1
        last[x["account_id"]] = max(last.get(x["account_id"], x["occurred_at"]), x["occurred_at"])
    out["columns"] = [_col("name", "Account", "account"), *[_col(k, v + "s", "int") for k, v in ACTIVITY_TYPES.items()],
                      _col("total", "Total", "int"), _col("last", "Last activity", "date")]
    for a in sc.accounts:
        c = counts.get(a["id"], Counter())
        out["rows"].append({"account_id": a["id"], "name": a["name"], **{k: c.get(k, 0) for k in ACTIVITY_TYPES},
                            "total": sum(c.values()),
                            "last": as_utc(last[a["id"]]).date().isoformat() if a["id"] in last else None})
    out["rows"].sort(key=lambda r: (-r["total"], r["name"]))
    out["total"] = {"name": "All accounts", **{k: sum(r[k] for r in out["rows"]) for k in ACTIVITY_TYPES},
                    "total": sum(r["total"] for r in out["rows"])}
    quiet = sum(1 for r in out["rows"] if not r["total"])
    if quiet:
        out["notes"].append(f"{quiet} accounts in scope have no activity logged in the range.")


def _tasks(db, user, grant, sc, f, now, out):
    ids = [a["id"] for a in sc.accounts]
    today = now.date().isoformat()
    soon = (now.date() + timedelta(days=7)).isoformat()
    by: dict[str, Counter] = defaultdict(Counter)
    for t in db.tasks.find({"account_id": {"$in": ids}, "archived_at": None, "$or": [
            {"status": "open"}, {"status": "completed", "completed_at": _window(f)}]},
            {"owner_id": 1, "status": 1, "due_date": 1}):
        c = by[t.get("owner_id") or ""]
        if t["status"] == "completed":
            c["completed"] += 1
            continue
        c["open"] += 1
        due = t.get("due_date")
        if due and due < today:
            c["overdue"] += 1
        elif due and due <= soon:
            c["due_7"] += 1
    out["columns"] = [_col("owner", "Owner"), _col("open", "Open", "int"), _col("overdue", "Overdue", "int"),
                      _col("due_7", "Due in 7 days", "int"), _col("completed", "Completed in range", "int")]
    for oid, c in sorted(by.items(), key=lambda kv: (-kv[1]["overdue"], sc.names.get(kv[0], kv[0]))):
        out["rows"].append({"owner": sc.names.get(oid, oid) if oid else "Unassigned",
                            **{k: c.get(k, 0) for k in ("open", "overdue", "due_7", "completed")}})
    out["total"] = {"owner": "All", **{k: sum(r[k] for r in out["rows"]) for k in ("open", "overdue", "due_7",
                                                                                 "completed")}}


def _playbooks(db, user, grant, sc, f, now, out):
    ids = [a["id"] for a in sc.accounts]
    groups: dict[str, list[dict]] = defaultdict(list)
    for x in db.playbook_executions.find({"account_id": {"$in": ids}, "started_at": _window(f), "test": {"$ne": True}},
                                         {"template_name": 1, "status": 1, "started_at": 1, "completed_at": 1}):
        groups[x.get("template_name") or "Unknown"].append(x)
    cols = ("running", "waiting", "paused", "completed", "cancelled", "failed")
    out["columns"] = [_col("template", "Playbook"), _col("started", "Started", "int"),
                      *[_col(s, s.capitalize(), "int") for s in cols], _col("completion", "Completion rate", "pct"),
                      _col("days", "Median days to complete", "num")]
    for name, xs in sorted(groups.items()):
        c = Counter(x["status"] for x in xs)
        done = [x for x in xs if x["status"] == "completed" and x.get("completed_at")]
        finished = c["completed"] + c["cancelled"] + c["failed"]
        durations = [(as_utc(x["completed_at"]) - as_utc(x["started_at"])).total_seconds() / 86400 for x in done]
        out["rows"].append({"template": name, "started": len(xs), **{s: c.get(s, 0) for s in cols},
                            "completion": c["completed"] / finished if finished else None,
                            "days": round(median(durations), 1) if durations else None})
    out["total"] = {"template": "All", "started": sum(r["started"] for r in out["rows"]),
                    **{s: sum(r[s] for r in out["rows"]) for s in cols}}
    out["notes"].append("Completion rate = completed / (completed + cancelled + failed); running playbooks are "
                        "left out until they finish.")


def _success_plans(db, user, grant, sc, f, now, out):
    from . import success_plans
    plans = {p["account_id"]: p for p in db.success_plans.find({"account_id": {"$in": [a["id"] for a in sc.accounts]}})}
    out["columns"] = [_col("name", "Account", "account"), _col("status", "Plan status"),
                      _col("objectives", "Objectives achieved"), _col("milestones", "Milestones done"),
                      _col("progress", "Progress", "pct"), _col("next_due", "Next milestone due", "date"),
                      _col("overdue", "Overdue milestones", "int")]
    today = now.date().isoformat()
    for a in sc.accounts:
        p = plans.get(a["id"])
        if not p:
            continue
        objs, ms = p.get("objectives") or [], p.get("milestones") or []
        open_ms = sorted((m for m in ms if m.get("status") != "done" and m.get("due_date")),
                         key=lambda m: m["due_date"])
        prog = success_plans.progress(p)
        out["rows"].append({"account_id": a["id"], "name": a["name"],
                            "status": (p.get("status") or "draft").replace("_", " ").capitalize(),
                            "objectives": f"{sum(1 for o in objs if o.get('status') == 'achieved')} of {len(objs)}",
                            "milestones": f"{sum(1 for m in ms if m.get('status') == 'done')} of {len(ms)}",
                            "progress": prog / 100 if prog is not None else None,
                            "next_due": open_ms[0]["due_date"] if open_ms else None,
                            "overdue": sum(1 for m in open_ms if m["due_date"] < today)})
    without = len(sc.accounts) - len(out["rows"])
    if without:
        out["notes"].append(f"{without} accounts in scope have no success plan.")


def _automations(db, user, grant, sc, f, now, out):
    ids = set(a["id"] for a in sc.accounts)
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in db.automation_runs.find({"created_at": _window(f)},
                                     {"automation_name": 1, "status": 1, "account_id": 1, "created_at": 1}):
        if r.get("account_id") and r["account_id"] not in ids:
            continue  # runs about accounts outside the scope
        if not r.get("account_id") and narrowed(f):
            continue
        groups[r.get("automation_name") or "Unknown"].append(r)
    cols = ("succeeded", "failed", "skipped", "queued", "running")
    out["columns"] = [_col("automation", "Automation"), _col("runs", "Runs", "int"),
                      *[_col(s, s.capitalize(), "int") for s in cols], _col("rate", "Success rate", "pct"),
                      _col("last", "Last run", "date")]
    for name, rs in sorted(groups.items()):
        c = Counter(r["status"] for r in rs)
        decided = c["succeeded"] + c["failed"]
        out["rows"].append({"automation": name, "runs": len(rs), **{s: c.get(s, 0) for s in cols},
                            "rate": c["succeeded"] / decided if decided else None,
                            "last": max(as_utc(r["created_at"]) for r in rs).date().isoformat()})
    out["total"] = {"automation": "All", "runs": sum(r["runs"] for r in out["rows"]),
                    **{s: sum(r[s] for r in out["rows"]) for s in cols}}
    dead = db.work_items.count_documents({"status": "dead"})
    if dead:
        out["notes"].append(f"{dead} queued jobs have failed for good; see Automation → Job queue.")
    out["notes"].append("Success rate = succeeded / (succeeded + failed). Skipped runs did not match their "
                        "conditions.")


# ---- surveys ------------------------------------------------------------------------------------------------

def _surveys(db, user, grant, sc, f, now, out):
    from . import survey_analytics
    ids = set(a["id"] for a in sc.accounts)
    narrow = narrowed(f)
    start, end = f["start"], f["end"]
    out["columns"] = [_col("survey", "Survey"), _col("metric", "Metric"), _col("invited", "Invited", "int"),
                      _col("responded", "Responded", "int"), _col("rate", "Response rate", "pct"),
                      _col("responses", "Responses", "int"), _col("score", "Score", "num"),
                      _col("negative", "Negative", "int")]
    for s in db.surveys.find({"status": {"$ne": "draft"}}).sort("name", 1):
        rows = [r for r in survey_analytics.responses(db, grant, s["_id"], start, end)
                if (r.get("account_id") in ids) or (r.get("account_id") is None and not narrow)]
        dists = [d for d in db.survey_distributions.find(
            {"survey_id": s["_id"], "audience": "contact", "status": {"$in": list(survey_analytics.SENT)},
             "created_at": _window(f)}, {"account_id": 1, "responded": 1}) if d.get("account_id") in ids]
        if not rows and not dists:
            continue
        metric = next((r["metric"] for r in rows if r.get("metric")), None) or (s.get("draft") or {}).get("metric")
        head = survey_analytics.metric_summary(metric, [r["score"] for r in rows if r.get("score") is not None]) \
            if metric else {}
        invited, answered = len(dists), sum(1 for d in dists if d.get("responded"))
        out["rows"].append({"survey": s["name"], "metric": (metric or "none").upper() if metric else "None",
                            "invited": invited, "responded": answered, "rate": answered / invited if invited else None,
                            "responses": len(rows), "score": head.get("value"),
                            "negative": sum(1 for r in rows if r.get("negative"))})
    out["total"] = {"survey": "All", "invited": sum(r["invited"] for r in out["rows"]),
                    "responded": sum(r["responded"] for r in out["rows"]),
                    "responses": sum(r["responses"] for r in out["rows"]),
                    "negative": sum(r["negative"] for r in out["rows"])}
    out["notes"].append("NPS is promoters minus detractors (−100 to +100); CSAT is the share of 4 and 5 ratings; "
                        "CES is the average rating (docs/phase-9/SURVEY_RULES.md).")
    if narrow:
        out["notes"].append("Fully anonymous responses carry no account, so they are left out when an account "
                            "filter is set.")


BUILDERS = {
    "portfolio": _portfolio, "portfolio_by_csm": _portfolio_by_csm, "health_distribution": _health_distribution,
    "health_by_group": _health_by_group, "health_trend": _health_trend, "health_movers": _health_movers,
    "revenue_trend": _revenue_trend, "renewal_forecast": _renewal_forecast, "arr_at_risk": _arr_at_risk,
    "activities": _activities, "tasks": _tasks, "playbooks": _playbooks, "success_plans": _success_plans,
    "automations": _automations, "surveys": _surveys,
}
assert set(BUILDERS) == set(BY_KEY), "every report needs a builder"


# ---- the executive dashboard (PRD 4) ------------------------------------------------------------------------

def current_period(db: Database, kind: str, today: date) -> str | None:
    label = revenue.period_of(kind, today)
    if db.revenue_periods.find_one({"_id": f"{kind}:{label}"}):
        return label
    last = db.revenue_periods.find_one({"kind": kind}, sort=[("start", -1)])
    return last["period"] if last else None


def dashboard(db: Database, user: CurrentUser, grant: Grant, f: dict, now: datetime | None = None) -> dict:
    """The PRD 4 portfolio metrics over the filtered scope. Each metric links to the filtered records."""
    now = now or utcnow()
    today = now.date()
    sc = scope(db, grant, f)
    ids = [a["id"] for a in sc.accounts]
    statuses = Counter(a["status"] for a in sc.accounts)
    out: dict = {"accounts": len(ids), "statuses": statuses, "risky": sum(statuses.get(s, 0) for s in RISKY),
                 "commercial": sc.commercial, "renewal_days": f["renewal_days"],
                 "at_risk": sorted((a for a in sc.accounts if a["status"] in RISKY),
                                   key=lambda a: (a["score"] if a["score"] is not None else 101, a["name"]))[:8]}
    ren = _renewals(db, grant, ids, f["renewal_days"], today)
    out["renewals"] = None if ren is None else renewals_summary(ren, sc.commercial)
    out["revenue"] = None
    if can(user, "revenue") and sc.commercial and grant.object_scope("arr_movement") != "none":
        period = f["period"] if f["period"] and db.revenue_periods.find_one(
            {"_id": f"{f['kind']}:{f['period']}"}) else current_period(db, f["kind"], today)
        figs = revenue_figures(db, grant, sc, f, f["kind"], period) if period else None
        out["revenue"] = {"period": period, "label": revenue.label(f["kind"], period) if period else None,
                          "figures": figs, "kind": f["kind"]}
    if can(user, "revenue") and sc.commercial:
        out["arr_at_risk"] = _sum(at_risk_rows(db, grant, sc, f, today), "arr")
    if can(user, "task"):
        _, overdue = _task_counts(db, ids, today)
        out["overdue_tasks"] = sum(overdue.values())
    if can(user, "playbook_execution"):
        out["open_playbooks"] = open_playbooks(db, ids)
    if can(user, "success_plan"):
        out["open_plans"] = open_plans(db, ids)
    if can(user, "survey_response"):
        out["surveys"] = survey_headlines(db, grant, ids, f)
    return out


# The dashboard's figures, one function each, so the V2 metric catalog (services/metrics.py) uses the same code.

def renewals_summary(ren: list[dict], commercial: bool) -> dict:
    return {"count": len(ren), "arr": _sum([{"v": r["current"]} for r in ren], "v") if commercial else None}


def open_playbooks(db: Database, ids: list[str]) -> int:
    return db.playbook_executions.count_documents(
        {"account_id": {"$in": ids}, "status": {"$in": ["running", "waiting", "paused"]}, "test": {"$ne": True}})


def open_plans(db: Database, ids: list[str]) -> int:
    return db.success_plans.count_documents(
        {"account_id": {"$in": ids}, "status": {"$in": ["draft", "active", "at_risk"]}})


def survey_headlines(db: Database, grant: Grant, ids: list[str], f: dict) -> dict:
    """NPS and CSAT over the responses in the date range for the accounts in scope (and fully anonymous ones when
    no account filter is set)."""
    from . import survey_analytics
    rows = [r for r in survey_analytics.responses(db, grant, "", f["start"], f["end"])
            if r.get("account_id") in set(ids) or (r.get("account_id") is None and not narrowed(f))]
    by = defaultdict(list)
    for r in rows:
        if r.get("score") is not None and r.get("metric"):
            by[r["metric"]].append(r["score"])
    return {m: survey_analytics.metric_summary(m, by[m]) for m in ("nps", "csat") if by.get(m)}
