"""Guide Phase 7: revenue reporting (PRD 9.2, 9.4, 9.5). ARR, GRR and NRR per period, from the CRM's ARR ledger.

Rules (docs/phase-1/CSP_DATA_MODEL.md section 6; docs/phase-7/REVENUE_RULES.md):

- Periods are calendar months, quarters and years in UTC. Starting ARR is ARR at 00:00 UTC on the first day;
  ending ARR at 00:00 UTC on the day after the last.
- ARR at a point in time is today's active subscription ARR minus every ARR movement dated on or after that
  point. Movements come only from the CRM ledger (`crm_arr_movements`); nothing is inferred from account ARR.
- Each period starts where the previous one ended, so a frozen period's ending ARR is the next period's
  starting ARR. Anything the ledger cannot explain shows as an unexplained difference, never hidden.
- The GRR and NRR cohort is accounts with starting ARR > 0. New ARR and movements on accounts that started
  at zero are reported but left out of both ratios. With no cohort the ratios are None ("Not applicable").
- A period is complete when the ARR movement sync has run past its end; until then it is provisional.
- Closed periods are frozen. A CRM change to a movement in a closed period (added, changed or removed) is
  not written back: it is carried as a flagged adjustment in the earliest open period after it.
- Reporting currency is USD; the CRM keeps the source currency, amount and rate on each movement.
- By product (contract 1.2.0): each movement says how it splits across products, and each subscription has a
  product, so the same rules run per account and product. Product figures always add up to the company's.
  ARR the CRM did not split goes to "No product recorded" and is flagged.

Snapshots are stored per period and scope (company, segment, csm, product, account) and rewritten only when
their inputs change, so recomputing is idempotent and a frozen snapshot never changes."""
from __future__ import annotations

import copy
import hashlib
import json
from collections import defaultdict
from datetime import date, datetime, timedelta

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..access import Grant
from ..audit import audit
from ..db import as_utc, utcnow
from ..security import CurrentUser, Forbidden, can, require
from . import Invalid

KINDS = ("month", "quarter", "year")
TYPES = ("new", "expansion", "contraction", "churn")
SCOPES = ("company", "segment", "csm", "product", "account")
UNASSIGNED = "unassigned"  # ARR the CRM did not attribute to a product
UNASSIGNED_NAME = "No product recorded"
SEGMENT_FIELDS = {"employee_band": "Company size", "region": "Region", "industry": "Industry"}
CLOSING_LEASE = timedelta(minutes=10)
COMPONENTS = ("starting_arr", "new_arr", "expansion_arr", "contraction_arr", "churn_arr", "adjustments_arr",
              "ending_arr", "unexplained_arr", "cohort_starting_arr", "cohort_expansion_arr",
              "cohort_contraction_arr", "cohort_churn_arr", "cohort_lost_arr")
COUNTS = ("accounts", "cohort_accounts", "churned_logos", "new_logos")

DEFAULT_SETTINGS = {"segment_field": "employee_band", "history_months": 12, "close_grace_days": 5,
                    "auto_close": True, "renewal_horizon_days": 180, "utilisation_signal_pct": 90,
                    "qualification": {"min_estimated_arr": 1000, "max_close_days": 365, "min_components": 4,
                                      "required_components": ["economic_buyer", "identify_pain", "champion"]}}  # MEDDPIC order


# ---- settings: the Configuration Studio pilot (V2 Phase 3, CSP-D-129) -------------------------------------
#
# The settings are a lifecycle-managed configuration (csp.config_studio): each save publishes an immutable version
# and activates it, and the active version is copied to every regional database. `settings(db)` reads the version
# active in this database. V1 tenants start from their `revenue_settings` document (its version number carries on).

CONFIG_KEY = "revenue_settings"
SETTINGS_FIELDS = (("segment_field", "Segment revenue by"), ("history_months", "History kept, in months"),
                   ("auto_close", "Close periods automatically"),
                   ("close_grace_days", "Days after a period ends before it closes"),
                   ("renewal_horizon_days", "Renewal dashboard horizon, in days"),
                   ("utilisation_signal_pct", "Seat utilisation that counts as an expansion signal, %"),
                   ("qualification.min_estimated_arr", "CSQL minimum estimated ARR (USD)"),
                   ("qualification.max_close_days", "CSQL latest expected close, in days"),
                   ("qualification.min_components", "MEDDPIC components that must be identified"),
                   ("qualification.required_components", "MEDDPIC components always required"))
_TOP_KEYS = {"segment_field", "history_months", "close_grace_days", "auto_close", "renewal_horizon_days",
             "utilisation_signal_pct", "qualification"}
_QUAL_KEYS = {"min_estimated_arr", "max_close_days", "min_components", "required_components"}


def _components() -> tuple[str, ...]:
    from .expansion import COMPONENTS
    return tuple(COMPONENTS)


def settings(db: Database) -> dict:
    """The revenue settings in force here, with V1's `version`, `updated_at` and `updated_by`."""
    from ..config_studio import lifecycle
    cur = lifecycle.active(db, CONFIG_KEY)
    act, version = cur["activation"] or {}, cur["version"] or {}
    return {"_id": "default", **copy.deepcopy(cur["payload"]), "version": version.get("number", 1),
            "version_id": version.get("_id"), "updated_at": act.get("at") if act.get("by") else None,
            "updated_by": act.get("by")}


def _legacy_settings(db: Database) -> tuple[dict, int] | None:
    doc = db.revenue_settings.find_one({"_id": "default"})
    if not doc:
        return None
    payload = {k: copy.deepcopy(doc[k]) for k in _TOP_KEYS if k in doc}
    payload = {**copy.deepcopy(DEFAULT_SETTINGS), **payload}
    req = (payload.get("qualification") or {}).get("required_components")
    if isinstance(req, list):  # the order the settings form uses, so equal settings compare equal
        order = _components()
        payload["qualification"]["required_components"] = sorted(
            req, key=lambda c: order.index(c) if c in order else len(order))
    return payload, int(doc.get("version") or 1)


def _num(form: dict, key: str):
    raw = form.get(key)
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return "" if raw is None else str(raw)[:40]


def settings_from_form(form: dict, components: tuple[str, ...] | None = None) -> dict:
    components = components or _components()
    req = form.get("required_components") or []
    req = req if isinstance(req, list) else [req]
    return {"segment_field": form.get("segment_field"), "history_months": _num(form, "history_months"),
            "close_grace_days": _num(form, "close_grace_days"), "auto_close": bool(form.get("auto_close")),
            "renewal_horizon_days": _num(form, "renewal_horizon_days"),
            "utilisation_signal_pct": _num(form, "utilisation_signal_pct"),
            "qualification": {"min_estimated_arr": _num(form, "min_estimated_arr"),
                              "max_close_days": _num(form, "max_close_days"),
                              "min_components": _num(form, "min_components"),
                              "required_components": [c for c in components if c in req]}}


def validate_settings(payload: dict) -> tuple[list[dict], list[dict]]:
    """Field-level errors and warnings. Messages are V1's."""
    components = _components()
    errors: list[dict] = []
    warnings: list[dict] = []

    def err(path: str, message: str) -> None:
        errors.append({"field": path, "message": message})

    def num(value, path: str, low: int, high: int, label: str) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            err(path, f"{label} must be between {low} and {high}.")

    for k in sorted(set(payload) - _TOP_KEYS):
        err(k, f"{k} is not a revenue setting.")
    if payload.get("segment_field") not in SEGMENT_FIELDS:
        err("segment_field", "Choose what segments revenue by.")
    num(payload.get("history_months"), "history_months", 3, 36, "History")
    num(payload.get("close_grace_days"), "close_grace_days", 0, 30, "Days before a period closes")
    if not isinstance(payload.get("auto_close"), bool):
        err("auto_close", "Say whether periods close automatically.")
    num(payload.get("renewal_horizon_days"), "renewal_horizon_days", 30, 730, "The renewal horizon")
    num(payload.get("utilisation_signal_pct"), "utilisation_signal_pct", 50, 100, "The seat utilisation signal")
    q = payload.get("qualification")
    if not isinstance(q, dict):
        err("qualification", "The CSQL qualification rules are missing.")
        return errors, warnings
    for k in sorted(set(q) - _QUAL_KEYS):
        err(f"qualification.{k}", f"{k} is not a CSQL qualification rule.")
    req = q.get("required_components")
    if not isinstance(req, list) or any(c not in components for c in req) or len(set(req)) != len(req):
        err("qualification.required_components", "Choose the always-required components from the MEDDPIC list.")
        req = []
    num(q.get("min_components"), "qualification.min_components", 0, len(components), "Components needed")
    if isinstance(q.get("min_components"), int) and len(req) > q["min_components"]:
        err("qualification.min_components",
            "Components needed cannot be fewer than the components that are always required.")
    num(q.get("min_estimated_arr"), "qualification.min_estimated_arr", 0, 10_000_000, "Minimum ARR")
    num(q.get("max_close_days"), "qualification.max_close_days", 30, 730, "Latest close date")
    if payload.get("auto_close") is False:
        warnings.append({"field": "auto_close", "message": "Periods will close only when CS Ops closes them."})
    if not errors and q.get("min_components") == 0 and not req:
        warnings.append({"field": "qualification.min_components",
                         "message": "No MEDDPIC component is needed, so any CSQL with a business need, enough ARR "
                                    "and a close date in range qualifies."})
    return errors, warnings


def preview_settings(db: Database, draft: dict, current: dict | None, grant: Grant | None) -> dict:
    """What the draft would change, as counts over the records the person's CRM grant shows in this region's
    database: open renewals within the horizon, draft CSQLs that qualify, and revenue segments."""
    from . import expansion
    from .renewals import OPEN_OUTCOMES
    current = current or DEFAULT_SETTINGS
    out = {"figures": [], "region_only": True}
    if grant is None:
        out["note"] = "Checked against the rules only: no CRM grant was given for a data preview."
        return out
    today = utcnow().date()
    renewals_flt = grant.account_filter("renewal")
    if renewals_flt is not None:
        def due(days: int) -> int:
            return db.crm_renewals.count_documents({
                "deleted": False, "record.outcome": {"$in": list(OPEN_OUTCOMES)},
                "record.renewal_date": {"$lte": (today + timedelta(days=days)).isoformat()}, **renewals_flt})
        out["figures"].append({"label": "Open renewals on the renewal dashboard",
                               "active": due(current["renewal_horizon_days"]), "draft": due(draft["renewal_horizon_days"])})
    csql_flt = grant.account_filter("account")
    if csql_flt is not None:
        drafts = list(db.csqls.find({"status": "draft", **csql_flt}))
        out["figures"].append({
            "label": "Draft CSQLs that would qualify",
            "active": sum(1 for c in drafts if expansion.qualification(db, c, today, current["qualification"])["qualified"]),
            "draft": sum(1 for c in drafts if expansion.qualification(db, c, today, draft["qualification"])["qualified"])})
    acc_flt = grant.account_filter("account", key="_id")
    if acc_flt is not None:
        def segments(field: str) -> int:
            return len({(d.get("record") or {}).get(field) or "Not set"
                        for d in db.crm_accounts.find({"deleted": False, **acc_flt}, {f"record.{field}": 1})})
        out["figures"].append({"label": "Revenue segments", "active": segments(current["segment_field"]),
                               "draft": segments(draft["segment_field"])})
    return out


def save_settings(db: Database, user: CurrentUser, form: dict, components: tuple[str, ...],
                  grant: Grant | None = None) -> dict:
    """The revenue settings page: validate, test and publish in one step (V1 behaviour), as a new version."""
    from ..config_studio import lifecycle
    require(db, user, "revenue_settings", "write")
    before = settings(db)
    payload = settings_from_form(form, components)
    errors, _ = validate_settings(payload)
    if errors:
        raise Invalid(errors[0]["message"])
    changed = {k: {"from": before.get(k), "to": payload[k]} for k in sorted(_TOP_KEYS) if before.get(k) != payload[k]}
    if not changed:
        return before
    version = lifecycle.publish_payload(db, user, CONFIG_KEY, payload, note="Saved on the revenue settings page",
                                        source="settings_page", grant=grant)
    audit(db, user, "revenue_settings_changed", "revenue_settings", "default", changes=changed,
          detail={"version": version["number"]})
    return settings(db)


def _register() -> None:
    from ..config_studio import registry
    registry.register(registry.ConfigType(
        key=CONFIG_KEY, title="Revenue settings", permission="revenue_settings", schema_version=1,
        fields=SETTINGS_FIELDS, defaults=lambda: copy.deepcopy(DEFAULT_SETTINGS), from_form=settings_from_form,
        validate=validate_settings, preview=preview_settings, legacy=_legacy_settings, page="/revenue/settings"))


_register()


# ---- periods ----------------------------------------------------------------------------------------------

def period_of(kind: str, d: date) -> str:
    if kind == "month":
        return f"{d.year}-{d.month:02d}"
    if kind == "quarter":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    return str(d.year)


def bounds(kind: str, label: str) -> tuple[date, date]:
    """First and last day (inclusive) of the period."""
    if kind == "month":
        y, m = (int(x) for x in label.split("-"))
        first = date(y, m, 1)
        nxt = date(y + (m == 12), m % 12 + 1, 1)
    elif kind == "quarter":
        y, q = label.split("-Q")
        first = date(int(y), (int(q) - 1) * 3 + 1, 1)
        m = first.month + 3
        nxt = date(first.year + (m > 12), (m - 1) % 12 + 1, 1)
    else:
        first, nxt = date(int(label), 1, 1), date(int(label) + 1, 1, 1)
    return first, nxt - timedelta(days=1)


def periods(kind: str, first: date, last: date) -> list[str]:
    """Labels of every period of `kind` that overlaps first..last, oldest first."""
    out, d = [], first
    while d <= last:
        label = period_of(kind, d)
        out.append(label)
        d = bounds(kind, label)[1] + timedelta(days=1)
    return out


def label(kind: str, period: str) -> str:
    if kind == "month":
        return bounds(kind, period)[0].strftime("%b %Y")
    return period.replace("-", " ")


# ---- the formulas (pure; docs/phase-7/REVENUE_RULES.md test cases) ------------------------------------------

def _r(x: float) -> float:
    return round(x + 0.0, 2)


def account_figures(starting_arr: float, movements: list[dict], adjustments: float = 0.0,
                    expected_ending: float | None = None) -> dict:
    """One account in one period. `movements` are ledger rows ({type, arr_usd}) dated in the period, signed as the
    CRM records them (contraction and churn negative). `adjustments` are late corrections to closed periods."""
    by = {t: 0.0 for t in TYPES}
    for m in movements:
        by[m["type"]] += float(m.get("arr_usd") or 0)
    start = _r(starting_arr)
    ending = _r(start + sum(by.values()) + adjustments)
    cohort = start > 0
    out = {"starting_arr": start, "new_arr": _r(by["new"]), "expansion_arr": _r(by["expansion"]),
           "contraction_arr": _r(-by["contraction"]), "churn_arr": _r(-by["churn"]), "adjustments_arr": _r(adjustments),
           "ending_arr": ending, "unexplained_arr": _r((expected_ending if expected_ending is not None else ending)
                                                     - ending),
           "cohort_starting_arr": start if cohort else 0.0,
           "cohort_expansion_arr": _r(by["expansion"]) if cohort else 0.0,
           "cohort_contraction_arr": _r(-by["contraction"]) if cohort else 0.0,
           "cohort_churn_arr": _r(-by["churn"]) if cohort else 0.0,
           # an account cannot lose more than it started with (it expanded, then churned everything)
           "cohort_lost_arr": min(start, _r(-by["contraction"] - by["churn"])) if cohort else 0.0,
           "accounts": int(start > 0 or ending > 0 or bool(movements)), "cohort_accounts": int(cohort),
           "churned_logos": int(cohort and ending <= 0 and by["churn"] < 0),
           "new_logos": int(not cohort and by["new"] > 0)}
    return out


def ratios(fig: dict) -> tuple[float | None, float | None]:
    """GRR = (cohort start - contraction - churn) / cohort start, each account's loss capped at its starting ARR.
    NRR = (cohort start - contraction - churn + expansion) / cohort start. None with no cohort."""
    base = fig["cohort_starting_arr"]
    if base <= 0:
        return None, None
    grr = (base - fig["cohort_lost_arr"]) / base
    nrr = (base - fig["cohort_contraction_arr"] - fig["cohort_churn_arr"] + fig["cohort_expansion_arr"]) / base
    return round(grr, 6), round(nrr, 6)


def combine(rows: list[dict]) -> dict:
    """Sum account figures into a scope (portfolio, CSM, segment, company) and recompute the ratios."""
    out = {k: _r(sum(r[k] for r in rows)) for k in COMPONENTS}
    out.update({k: sum(int(r[k]) for r in rows) for k in COUNTS})
    out["grr"], out["nrr"] = ratios(out)
    return out


def movement_issues(m: dict) -> str | None:
    v = float(m.get("arr_usd") or 0)
    if m.get("arr_usd") is None:
        return "no ARR amount"
    if m["type"] in ("new", "expansion") and v < 0:
        return f"{m['type']} movement is negative"
    if m["type"] in ("contraction", "churn") and v > 0:
        return f"{m['type']} movement is positive"
    return None


def product_lines(r: dict) -> tuple[dict[str, float], str | None]:
    """How a CRM movement's ARR splits across products ({product_id: arr}), and any problem with the split. Whatever
    the lines do not cover goes to UNASSIGNED, so the lines always add up to the movement."""
    amount = float(r.get("arr_usd") or 0)
    lines: dict[str, float] = defaultdict(float)
    for line in r.get("products") or []:
        lines[line.get("product_id") or UNASSIGNED] += float(line.get("arr_usd") or 0)
    rest, issue = _r(amount - sum(lines.values())), None
    if rest:
        issue = "its product lines do not add up to its ARR" if r.get("products") else "no product split recorded"
        lines[UNASSIGNED] += rest
    return {pid: _r(v) for pid, v in sorted(lines.items()) if _r(v)}, issue


# ---- inputs from the cache ---------------------------------------------------------------------------------

def _day(value) -> str:
    return str(value or "")[:10]


def _inputs(db: Database, segment_field: str) -> dict:
    """Ledger, current ARR and attribution per account, from the CRM cache and CSP assignments."""
    accounts = {}
    for d in db.crm_accounts.find({"deleted": False}, {"record": 1}):
        r = d["record"] or {}
        accounts[d["_id"]] = {"name": r.get("display_name") or d["_id"], "segment": r.get(segment_field) or "Not set",
                              "account_arr": r.get("arr_usd"), "type": r.get("account_type")}
    names = {d["_id"]: (d.get("record") or {}).get("name") or d["_id"]
             for d in db.crm_products.find({"deleted": False}, {"record.name": 1})}
    names[UNASSIGNED] = UNASSIGNED_NAME
    current = defaultdict(float)
    current_p: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for s in db.crm_subscriptions.find({"deleted": False, "record.status": "Active"}, {"record": 1}):
        r = s["record"]
        current[r["account_id"]] += float(r.get("arr_usd") or 0)
        current_p[r["account_id"]][r.get("product_id") or UNASSIGNED] += float(r.get("arr_usd") or 0)
    ledger = defaultdict(list)
    for m in db.crm_arr_movements.find({"deleted": False}, {"record": 1}).sort("_id", 1):
        r = m["record"]
        lines, line_issue = product_lines(r)
        ledger[r["account_id"]].append({"id": m["_id"], "type": r["type"], "arr_usd": float(r.get("arr_usd") or 0),
                                        "date": _day(r.get("date")), "products": lines,
                                        "issue": movement_issues(r) or line_issue})
    csm = {a["_id"]: a.get("primary_csm_id") for a in db.csm_assignments.find({}, {"primary_csm_id": 1})}
    ids = sorted(set(current) | set(ledger))
    issues = []
    for aid in ids:
        acc = accounts.get(aid, {})
        if acc.get("account_arr") is not None and abs(float(acc["account_arr"]) - current[aid]) > 1:
            issues.append({"account_id": aid, "issue": "account ARR differs from its active subscriptions"})
        issues += [{"account_id": aid, "movement_id": m["id"], "issue": m["issue"]} for m in ledger[aid] if m["issue"]]
        # rolling today's ARR back through the ledger must never go below zero
        later, later_p = 0.0, defaultdict(float)
        for m in sorted(ledger[aid], key=lambda m: m["date"], reverse=True):
            later += m["arr_usd"]
            for pid, v in m["products"].items():
                later_p[pid] += v
            if current[aid] - later < -0.5:
                issues.append({"account_id": aid, "movement_id": m["id"], "issue": "the ledger implies negative ARR "
                               f"before {m['date']}: its movements and active subscriptions disagree"})
                break
            short = sorted(pid for pid, v in later_p.items() if current_p[aid][pid] - v < -0.5)
            if short:
                issues.append({"account_id": aid, "movement_id": m["id"], "issue": "the ledger implies negative "
                               f"{names.get(short[0], short[0])} ARR before {m['date']}: its product lines and active "
                               "subscriptions disagree"})
                break
    return {"accounts": accounts, "current": current, "current_p": current_p, "ledger": ledger, "csm": csm,
            "ids": ids, "issues": issues, "products": names}


def arr_at(inp: dict, account_id: str, day: date) -> float:
    """ARR at 00:00 UTC on `day`: today's subscription ARR minus movements dated on or after it."""
    iso = day.isoformat()
    return _r(inp["current"][account_id] - sum(m["arr_usd"] for m in inp["ledger"][account_id] if m["date"] >= iso))


def arr_at_product(inp: dict, account_id: str, product_id: str, day: date) -> float:
    """The same for one product of one account."""
    iso = day.isoformat()
    return _r(inp["current_p"][account_id][product_id]
              - sum(m["products"].get(product_id, 0.0) for m in inp["ledger"][account_id] if m["date"] >= iso))


def product_name(inp: dict, product_id: str) -> str:
    return inp["products"].get(product_id) or product_id


def watermark(db: Database) -> str | None:
    cp = db.sync_checkpoints.find_one({"_id": "arr_movement"}, {"watermark": 1}) or {}
    return cp.get("watermark")


def _complete(wm: str | None, end: date) -> bool:
    return bool(wm) and wm >= (end + timedelta(days=1)).isoformat()


def _hash(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:20]


# ---- snapshots ----------------------------------------------------------------------------------------------

def _period_doc(db: Database, kind: str, period: str) -> dict:
    first, last = bounds(kind, period)
    _id = f"{kind}:{period}"
    db.revenue_periods.update_one({"_id": _id}, {"$setOnInsert": {
        "kind": kind, "period": period, "start": first.isoformat(), "end": last.isoformat(), "status": "open",
        "closed_at": None, "closed_by": None, "movements": None, "lease_until": None}}, upsert=True)
    return db.revenue_periods.find_one({"_id": _id})


def _frozen_accounts(db: Database, kind: str, period: str) -> dict[str, dict]:
    return {s["scope_id"]: s for s in db.revenue_snapshots.find({"kind": kind, "period": period, "scope": "account",
                                                                 "frozen": True})}


def _late(inp: dict, closed: list[dict], absorbed: dict[str, float]) -> list[dict]:
    """Movements in closed periods that differ from what the period froze (added, changed or removed), less what
    later closed periods have already carried as adjustments. Each carries its per-product part too, so a
    correction that only moves ARR between products is carried as well (with a zero account amount)."""
    out = []
    by_id = {m["id"]: (aid, m) for aid, ms in inp["ledger"].items() for m in ms}
    for p in closed:
        frozen = p.get("movements") or {}
        now_in = {mid: (aid, m) for mid, (aid, m) in by_id.items() if p["start"] <= m["date"] <= p["end"]}
        for mid in sorted(set(frozen) | set(now_in)):
            before = frozen.get(mid, {}).get("arr_usd", 0.0)
            after = now_in[mid][1]["arr_usd"] if mid in now_in else 0.0
            remaining = _r(after - before - absorbed.get(f"{p['period']}|{mid}", 0.0))
            before_p = frozen.get(mid, {}).get("products") or ({UNASSIGNED: before} if before else {})
            after_p = now_in[mid][1]["products"] if mid in now_in else {}
            remaining_p = {pid: _r(after_p.get(pid, 0.0) - before_p.get(pid, 0.0)
                                   - absorbed.get(f"{p['period']}|{mid}|{pid}", 0.0))
                           for pid in sorted(set(before_p) | set(after_p))}
            remaining_p = {pid: v for pid, v in remaining_p.items() if v}
            if remaining or remaining_p:
                aid = now_in[mid][0] if mid in now_in else frozen[mid]["account_id"]
                mtype = now_in[mid][1]["type"] if mid in now_in else frozen[mid]["type"]
                out.append({"movement_id": mid, "account_id": aid, "type": mtype, "original_period": p["period"],
                            "arr_usd": remaining, "products": remaining_p,
                            "change": "added" if mid not in frozen else "removed" if mid not in now_in else "changed"})
    return out


def compute(db: Database, kind: str, now: datetime | None = None, inp: dict | None = None) -> list[dict]:
    """Figures for every period of `kind` in the history window, oldest first. Frozen periods are read back, not
    recomputed; open periods chain from the period before them."""
    now = now or utcnow()
    cfg = settings(db)
    inp = inp or _inputs(db, cfg["segment_field"])
    today = now.date()
    first_day = date(today.year, today.month, 1) - timedelta(days=31 * (cfg["history_months"] - 1))
    labels = periods(kind, date(first_day.year, first_day.month, 1), today)
    docs = [_period_doc(db, kind, p) for p in labels]
    wm = watermark(db)
    closed_all = list(db.revenue_periods.find({"kind": kind, "status": "closed"}))
    absorbed: dict[str, float] = defaultdict(float)
    for c in closed_all:
        for key, v in (c.get("absorbed") or {}).items():
            absorbed[key] += v
    out, prev_end, prev_units, first_open = [], None, None, True
    for p in docs:
        first, last = date.fromisoformat(p["start"]), date.fromisoformat(p["end"])
        in_progress = first <= today <= last
        if p["status"] == "closed":
            frozen = _frozen_accounts(db, kind, p["period"])
            prev_end = {aid: s["ending_arr"] for aid, s in frozen.items()}
            prev_units = {aid: {pid: u["ending_arr"] for pid, u in (s.get("products") or {}).items()}
                          for aid, s in frozen.items()}
            out.append({"period": p, "accounts": None, "frozen": True, "in_progress": False,
                        "complete": True, "adjustments": []})
            continue
        pending = []
        if first_open:  # the earliest open period carries every late correction to the closed periods before it
            pending = _late(inp, [c for c in closed_all if c["end"] < p["start"]], absorbed)
            first_open = False
        adj_by = defaultdict(float)
        adj_p: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for a in pending:
            adj_by[a["account_id"]] += a["arr_usd"]
            for pid, v in (a.get("products") or {}).items():
                adj_p[a["account_id"]][pid] += v
        end_day = min(last, today) + timedelta(days=1) if in_progress else last + timedelta(days=1)
        figs = {}
        for aid in inp["ids"]:
            start = prev_end.get(aid, 0.0) if prev_end is not None else arr_at(inp, aid, first)
            moves = [m for m in inp["ledger"][aid] if p["start"] <= m["date"] < end_day.isoformat()]
            fig = account_figures(start, moves, adj_by.get(aid, 0.0), arr_at(inp, aid, end_day))
            # the same account, product by product (contract 1.2.0)
            units = {}
            pids = (set(inp["current_p"][aid]) | {pid for m in inp["ledger"][aid] for pid in m["products"]}
                    | set(adj_p.get(aid, {})) | set((prev_units or {}).get(aid, {})))
            for pid in sorted(pids):
                ustart = ((prev_units or {}).get(aid, {}).get(pid, 0.0) if prev_end is not None
                          else arr_at_product(inp, aid, pid, first))
                umoves = [{"type": m["type"], "arr_usd": m["products"][pid]} for m in moves if pid in m["products"]]
                uf = account_figures(ustart, umoves, adj_p.get(aid, {}).get(pid, 0.0),
                                     arr_at_product(inp, aid, pid, end_day))
                if uf["accounts"] or uf["adjustments_arr"]:
                    units[pid] = uf
            if fig["accounts"] or fig["adjustments_arr"] or units:
                figs[aid] = {**fig, "movement_ids": [m["id"] for m in moves], "products": units}
        prev_end = {aid: f["ending_arr"] for aid, f in figs.items()}
        prev_units = {aid: {pid: u["ending_arr"] for pid, u in f["products"].items()} for aid, f in figs.items()}
        out.append({"period": p, "accounts": figs, "frozen": False, "in_progress": in_progress,
                    "complete": not in_progress and _complete(wm, last), "adjustments": pending, "end_day": end_day})
    return out


def _scope_rows(inp: dict, figs: dict[str, dict]) -> dict[tuple[str, str], tuple[str, list[dict]]]:
    groups: dict[tuple[str, str], tuple[str, list[dict]]] = {("company", "all"): ("All customers", [])}
    for aid, f in figs.items():
        acc = inp["accounts"].get(aid, {})
        seg, csm = acc.get("segment") or "Not set", inp["csm"].get(aid) or "unassigned"
        for key, name in ((("company", "all"), "All customers"), (("segment", seg), seg), (("csm", csm), csm),
                          (("account", aid), acc.get("name") or aid)):
            groups.setdefault(key, (name, []))[1].append(f)
        for pid, u in (f.get("products") or {}).items():
            groups.setdefault(("product", pid), (product_name(inp, pid), []))[1].append(u)
    return groups


def refresh(db: Database, now: datetime | None = None) -> dict:
    """Recompute every open period and write the snapshots whose inputs changed. Idempotent."""
    now = now or utcnow()
    inp = _inputs(db, settings(db)["segment_field"])
    wm = watermark(db)
    written = unchanged = 0
    for kind in KINDS:
        # one read of what is stored, so unchanged snapshots cost no database call
        stored = {d["_id"]: d for d in db.revenue_snapshots.find({"kind": kind}, {"inputs_hash": 1, "frozen": 1})}
        for res in compute(db, kind, now, inp):
            if res["frozen"]:
                continue
            p = res["period"]
            groups = _scope_rows(inp, res["accounts"])
            seen = set()
            for (scope, sid), (name, rows) in groups.items():
                fig = combine(rows)
                if scope == "account":
                    fig["movement_ids"] = rows[0]["movement_ids"]
                    fig["products"] = rows[0].get("products") or {}
                    fig["adjustments"] = [a for a in res["adjustments"] if a["account_id"] == sid]
                elif scope == "company":
                    fig["adjustments"] = res["adjustments"]
                inputs_hash = _hash([fig, res["complete"], res["in_progress"]])
                _id = f"{kind}:{p['period']}:{scope}:{sid}"
                seen.add(_id)
                doc = {"kind": kind, "period": p["period"], "scope": scope, "scope_id": sid, "scope_name": name, **fig,
                       "currency": "USD", "complete": res["complete"], "in_progress": res["in_progress"],
                       "frozen": False, "source_watermark": wm, "inputs_hash": inputs_hash,
                       "as_of_day": (res["end_day"] - timedelta(days=1)).isoformat()}
                old = stored.get(_id)
                if old is None:
                    try:
                        db.revenue_snapshots.insert_one({"_id": _id, **doc, "computed_at": now})
                        written += 1
                    except DuplicateKeyError:  # another worker wrote it a moment ago
                        unchanged += 1
                elif old.get("frozen") or old.get("inputs_hash") == inputs_hash:
                    unchanged += 1
                else:
                    r = db.revenue_snapshots.update_one({"_id": _id, "frozen": False}, {"$set": {**doc, "computed_at": now}})
                    written += 1 if r.matched_count else 0
                    unchanged += 0 if r.matched_count else 1
            # a scope that no longer has figures (an account reassigned to another CSM) is removed while open
            stale = [i for i, d in stored.items() if i.startswith(f"{kind}:{p['period']}:") and i not in seen
                     and not d.get("frozen")]
            if stale:
                db.revenue_snapshots.delete_many({"_id": {"$in": stale}, "frozen": False})
            for a in res["adjustments"]:
                _record_adjustment(db, kind, p["period"], a, now)
    return {"written": written, "unchanged": unchanged}


def _record_adjustment(db: Database, kind: str, applied: str, a: dict, now: datetime) -> None:
    """Keep a history of each late correction the first time it is seen (audited once)."""
    _id = f"{kind}:{a['original_period']}:{a['movement_id']}:{a['arr_usd']}"
    if not a["arr_usd"]:  # only moved between products: the split tells two such corrections apart
        _id += ":" + _hash(a.get("products"))[:8]
    res = db.revenue_adjustments.update_one({"_id": _id}, {"$setOnInsert": {
        "kind": kind, "original_period": a["original_period"], "applied_period": applied, "movement_id": a["movement_id"],
        "account_id": a["account_id"], "type": a["type"], "arr_usd": a["arr_usd"], "products": a.get("products") or {},
        "change": a["change"], "detected_at": now}}, upsert=True)
    if res.upserted_id:
        audit(db, None, "revenue_adjustment_detected", "account", a["account_id"],
              detail={"kind": kind, "original_period": a["original_period"], "applied_period": applied,
                      "movement_id": a["movement_id"], "change": a["change"]})


# ---- closing a period ----------------------------------------------------------------------------------------

def closable(db: Database, p: dict, now: datetime, grace_days: int) -> str | None:
    """None when the period may close, otherwise why not."""
    if p["status"] == "closed":
        return "already closed"
    last = date.fromisoformat(p["end"])
    if last >= now.date():
        return "the period has not ended"
    if not _complete(watermark(db), last):
        return "ARR movements have not synced past the period end"
    if now.date() < last + timedelta(days=1 + grace_days):
        return f"the period closes {grace_days} days after it ends"
    kind = p["kind"]
    prev_end = bounds(kind, p["period"])[0] - timedelta(days=1)
    prev = db.revenue_periods.find_one({"_id": f"{kind}:{period_of(kind, prev_end)}"})
    if prev and prev["status"] != "closed":
        return "the period before it is still open"
    return None


class ClosingElsewhere(Invalid):
    """Another process holds this period's closing lease."""


def close(db: Database, kind: str, period: str, user: CurrentUser | None = None, now: datetime | None = None,
          ignore_grace: bool = False, refreshed: bool = False) -> dict:
    """Freeze a period. Leased, so two workers cannot close it at once; a crash before the last step leaves it
    open and the next run closes it again from current data."""
    now = now or utcnow()
    if user is not None:
        require(db, user, "revenue_settings", "write")
    p = _period_doc(db, kind, period)
    why = closable(db, p, now, 0 if ignore_grace else settings(db)["close_grace_days"])
    if why:
        raise Invalid(f"{label(kind, period)} cannot close: {why}.")
    got = db.revenue_periods.find_one_and_update(
        {"_id": p["_id"], "status": {"$ne": "closed"},
         "$or": [{"lease_until": None}, {"lease_until": {"$lt": now}}]},
        {"$set": {"status": "closing", "lease_until": now + CLOSING_LEASE}})
    if got is None:
        raise ClosingElsewhere(f"{label(kind, period)} is being closed already.")
    if not refreshed:
        refresh(db, now)  # the open snapshots reflect current data before they are frozen
    snaps = list(db.revenue_snapshots.find({"kind": kind, "period": period, "frozen": False}))
    movements, absorbed = {}, defaultdict(float)
    for s in snaps:
        for a in (s.get("adjustments") or []) if s["scope"] == "account" else []:
            absorbed[f"{a['original_period']}|{a['movement_id']}"] += a["arr_usd"]
            for pid, v in (a.get("products") or {}).items():
                absorbed[f"{a['original_period']}|{a['movement_id']}|{pid}"] += v
        if s["scope"] == "account":
            for mid in s.get("movement_ids") or []:
                m = db.crm_arr_movements.find_one({"_id": mid}, {"record": 1})
                movements[mid] = {"account_id": s["scope_id"], "type": m["record"]["type"],
                                  "arr_usd": float(m["record"].get("arr_usd") or 0),
                                  "products": product_lines(m["record"])[0]}
    db.revenue_snapshots.update_many({"kind": kind, "period": period, "frozen": False},
                                     {"$set": {"frozen": True, "frozen_at": now, "complete": True}})
    db.revenue_periods.update_one({"_id": p["_id"], "status": "closing"}, {"$set": {
        "status": "closed", "closed_at": now, "closed_by": user.id if user else None, "movements": movements,
        "absorbed": {k: _r(v) for k, v in absorbed.items()}, "lease_until": None}})
    audit(db, user, "revenue_period_closed", "revenue_period", p["_id"],
          detail={"snapshots": len(snaps), "movements": len(movements), "automatic": user is None})
    return {"snapshots": len(snaps), "movements": len(movements)}


def auto_close(db: Database, now: datetime | None = None, refreshed: bool = False) -> list[str]:
    now = now or utcnow()
    cfg = settings(db)
    if not cfg["auto_close"]:
        return []
    done = []
    if not refreshed:
        refresh(db, now)  # once: closing a period does not change the open periods after it
    for kind in KINDS:
        for p in db.revenue_periods.find({"kind": kind, "status": {"$ne": "closed"}}).sort("start", 1):
            if closable(db, p, now, cfg["close_grace_days"]):
                break  # periods close in order
            try:
                close(db, kind, p["period"], None, now, refreshed=True)
            except ClosingElsewhere:
                break  # another process (a second worker, or a web process at start-up) is closing it, in order
            done.append(p["_id"])
    return done


def run(db: Database, now_fn=utcnow) -> dict:
    """The `revenue` worker job: snapshots, closing, then CSQL status from CRM opportunities."""
    from . import expansion
    now = now_fn()
    result = refresh(db, now)
    closed = auto_close(db, now, refreshed=True)
    if closed:  # the next open period now carries any late corrections
        result = refresh(db, now)
    result["closed"] = len(closed)
    result["csqls_updated"] = expansion.reconcile(db, now)
    db.revenue_state.update_one({"_id": "default"}, {"$set": {"last_run_at": now, "last_result": result}},
                                upsert=True)
    return result


def on_crm_change(db: Database, obj: str, record_id: str) -> None:
    """Called by the inbox after a CRM change event is applied."""
    if obj == "opportunity":
        from . import expansion
        expansion.on_opportunity(db, record_id)
    if obj in ("arr_movement", "subscription", "account"):
        db.jobs.update_one({"_id": "revenue"}, {"$set": {"next_run_at": utcnow()}})  # refresh at the next tick


# ---- reading (access-controlled) ----------------------------------------------------------------------------

def check_read(db: Database, user: CurrentUser, grant: Grant) -> str | None:
    """None when the person may see revenue figures; otherwise why not (audited)."""
    if not can(user, "revenue"):
        audit(db, user, "permission_denied", "revenue", None, detail={"action": "read"})
        raise Forbidden("Your role does not include revenue reporting.")
    if not grant.commercial:
        audit(db, user, "permission_denied", "revenue", None, detail={"action": "read", "reason": "no_commercial"})
        return "The CRM does not give you access to commercial figures, so revenue cannot be shown."
    if grant.object_scope("arr_movement") == "none":
        audit(db, user, "permission_denied", "revenue", None, detail={"action": "read", "reason": "no_arr_movement"})
        return "The CRM does not let you see ARR movements, so revenue cannot be shown."
    return None


def _visible_accounts(grant: Grant, ids: list[str]) -> list[str]:
    return [a for a in ids if grant.sees(a, "arr_movement")]


def report(db: Database, grant: Grant, kind: str = "quarter", period: str | None = None) -> dict:
    """The revenue page for one period, filtered to what the grant allows. People who see every account get the
    stored company, segment and CSM snapshots; others get their own accounts, combined from account snapshots."""
    kind = kind if kind in KINDS else "quarter"
    plist = list(db.revenue_periods.find({"kind": kind}).sort("start", -1))
    if not plist:
        return {"kind": kind, "periods": [], "period": None}
    p = next((x for x in plist if x["period"] == period), None)
    if p is None:
        today = utcnow().date().isoformat()
        p = next((x for x in plist if x["start"] <= today <= x["end"]), plist[0])
    everything = grant.object_scope("arr_movement") == "all"
    inp = _inputs(db, settings(db)["segment_field"])
    snaps = list(db.revenue_snapshots.find({"kind": kind, "period": p["period"]}))
    accounts = [s for s in snaps if s["scope"] == "account" and grant.sees(s["scope_id"], "arr_movement")]
    if everything:
        total = next((s for s in snaps if s["scope"] == "company"), None)
        segments = sorted((s for s in snaps if s["scope"] == "segment"), key=lambda s: -s["ending_arr"])
        csms = sorted((s for s in snaps if s["scope"] == "csm"), key=lambda s: -s["ending_arr"])
        products = [s for s in snaps if s["scope"] == "product"]
    else:
        total = {**combine(accounts), "scope_name": "Your accounts"} if accounts else None
        if total is not None:
            any_snap = accounts[0]
            total.update(complete=all(a["complete"] for a in accounts), in_progress=any_snap["in_progress"],
                         frozen=any_snap["frozen"], adjustments=[x for a in accounts for x in a.get("adjustments") or []],
                         as_of_day=any_snap.get("as_of_day"), computed_at=max(a["computed_at"] for a in accounts))
        segments, csms = [], []
        by_product: dict[str, list[dict]] = defaultdict(list)
        for a in accounts:  # the user's own accounts, product by product
            for pid, u in (a.get("products") or {}).items():
                by_product[pid].append(u)
        products = [{**combine(rows), "scope_id": pid, "scope_name": product_name(inp, pid)}
                    for pid, rows in by_product.items()]
    products = sorted(products, key=lambda s: (s["scope_id"] == UNASSIGNED, -s["ending_arr"], s["scope_name"]))
    trend = _trend(db, grant, kind, everything)
    issues = [i for i in inp["issues"] if grant.sees(i["account_id"], "arr_movement")]
    moved = sorted((s for s in accounts if any(s[k] for k in ("new_arr", "expansion_arr", "contraction_arr",
                                                               "churn_arr", "adjustments_arr"))),
                   key=lambda s: s["scope_name"])
    cfg = settings(db)
    return {"kind": kind, "periods": plist, "period": p, "total": total, "segments": segments, "csms": csms,
            "products": products,
            "accounts": accounts, "moved": moved, "segment_label": SEGMENT_FIELDS[cfg["segment_field"]],
            "trend": trend, "everything": everything, "issues": issues, "label": label(kind, p["period"]),
            "watermark": watermark(db), "state": db.revenue_state.find_one({"_id": "default"})}


def _trend(db: Database, grant: Grant, kind: str, everything: bool) -> list[dict]:
    rows = []
    for p in db.revenue_periods.find({"kind": kind}).sort("start", 1):
        if everything:
            s = db.revenue_snapshots.find_one({"_id": f"{kind}:{p['period']}:company:all"})
        else:
            acc = [x for x in db.revenue_snapshots.find({"kind": kind, "period": p["period"], "scope": "account"})
                   if grant.sees(x["scope_id"], "arr_movement")]
            s = {**combine(acc), "frozen": p["status"] == "closed",
                 "in_progress": acc[0]["in_progress"] if acc else False} if acc else None
        if s:
            rows.append({"period": p["period"], "label": label(kind, p["period"]), "status": p["status"], **{
                k: s.get(k) for k in ("starting_arr", "ending_arr", "new_arr", "expansion_arr", "contraction_arr",
                                      "churn_arr", "adjustments_arr", "grr", "nrr", "in_progress", "complete")}})
    return rows


def account_view(db: Database, grant: Grant, account_id: str) -> dict | None:
    """Quarter and year figures for one account (Customer 360 revenue tab). None when not allowed."""
    if not grant.commercial or not grant.sees(account_id, "arr_movement"):
        return None
    out = {}
    today = utcnow().date()
    for kind in ("quarter", "year"):
        s = db.revenue_snapshots.find_one({"_id": f"{kind}:{period_of(kind, today)}:account:{account_id}"})
        out[kind] = {**s, "label": label(kind, s["period"])} if s else None
    names = {d["_id"]: (d.get("record") or {}).get("name") or d["_id"]
             for d in db.crm_products.find({"deleted": False}, {"record.name": 1})}
    names[UNASSIGNED] = UNASSIGNED_NAME
    year = out["year"] or {}
    out["products"] = sorted(({**u, "name": names.get(pid, pid)} for pid, u in (year.get("products") or {}).items()),
                             key=lambda u: (-u["ending_arr"], u["name"]))
    out["adjustments"] = list(db.revenue_adjustments.find({"account_id": account_id}).sort("detected_at", -1).limit(10))
    return out


def periods_admin(db: Database) -> list[dict]:
    """Periods with their status and, for open ones, why they have not closed yet (settings page)."""
    now = utcnow()
    grace = settings(db)["close_grace_days"]
    out = []
    for p in db.revenue_periods.find({}).sort([("kind", 1), ("start", -1)]):
        out.append({**p, "label": label(p["kind"], p["period"]),
                    "why_open": None if p["status"] == "closed" else closable(db, p, now, grace),
                    "manual_ok": p["status"] != "closed" and closable(db, p, now, 0) is None})
    return out


def as_of(doc: dict | None) -> datetime | None:
    return as_utc((doc or {}).get("computed_at"))
