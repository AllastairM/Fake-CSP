"""Survey analytics (PRD 12.4; guide Phase 9). The formulas, with worked cases, are in docs/phase-9/SURVEY_RULES.md;
the tests read those cases.

* **NPS** = % Promoters - % Detractors over the NPS responses, rounded to a whole number (-100 to 100).
* **CSAT** = % of CSAT responses that are Satisfied (4 or 5), one decimal; the average (1-5) is shown beside it.
* **CES** = the average CES rating (1-7, higher is easier), two decimals; % Easy (5-7) beside it.
* **Response rate** = invitations to one contact that were answered / invitations to one contact that were sent
  (sent, delivered, opened, responded, dismissed or expired). Links for an account or for anyone have no
  denominator, so their responses are counted but have no rate.

Scope: a person sees responses on accounts their CRM grant shows, plus fully anonymous responses (which carry no
account). Anonymous responses count in survey-wide figures only, never by account, segment or product.

V2 Phase 6 (CSP-D-148): a group (account, segment or product) holding "hide the person" responses shows its figures
only when it holds at least `MIN_GROUP` of them; below that it says "too few to show", so a breakdown cannot point
at the one or two people who answered there.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from pymongo.database import Database

from ..access import Grant
from ..db import as_utc, utcnow
from . import surveys
from .playbooks import SEGMENT_FIELDS

SENT = ("sent", "delivered", "opened", "responded", "dismissed", "expired")
SNIPPET = 200
MIN_GROUP = 3


def metric_summary(metric: str, scores: list[int]) -> dict:
    """Counts and the headline figure for one metric (see the module docstring)."""
    n = len(scores)
    out = {"metric": metric, "label": surveys.METRICS[metric]["label"], "n": n, "value": None, "display": "No responses"}
    if not n:
        return out
    cats = [surveys.category(metric, s) for s in scores]
    first, mid, last = surveys.CATEGORIES[metric]
    out["counts"] = {first: cats.count(first), mid: cats.count(mid), last: cats.count(last)}
    out["pct"] = {k: round(100 * c / n, 1) for k, c in out["counts"].items()}
    avg = sum(scores) / n
    if metric == "nps":
        out["value"] = round(100 * (out["counts"]["Promoter"] - out["counts"]["Detractor"]) / n)
        out["display"] = f"{out['value']:+d}" if out["value"] else "0"
    elif metric == "csat":
        out["value"] = round(100 * out["counts"]["Satisfied"] / n, 1)
        out["average"] = round(avg, 2)
        out["display"] = f"{out['value']:g}% satisfied"
    else:
        out["value"] = round(avg, 2)
        out["easy_pct"] = out["pct"]["Easy"]
        out["display"] = f"{out['value']:.2f} of 7"
    return out


def _window(start: date | None, end: date | None) -> dict:
    q: dict = {}
    if start:
        q["$gte"] = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    if end:
        nxt = end + timedelta(days=1)
        q["$lt"] = datetime(nxt.year, nxt.month, nxt.day, tzinfo=timezone.utc)
    return q


def responses(db: Database, grant: Grant, survey_id: str = "", start: date | None = None, end: date | None = None,
              account_id: str = "") -> list[dict]:
    q: dict = {}
    if survey_id:
        q["survey_id"] = survey_id
    if account_id:
        q["account_id"] = account_id
    w = _window(start, end)
    if w:
        q["submitted_at"] = w
    return [r for r in db.survey_responses.find(q).sort("submitted_at", -1)
            if r.get("account_id") is None or grant.sees(r["account_id"])]


def response_rate(db: Database, grant: Grant, survey_id: str = "", start: date | None = None, end: date | None = None,
                  account_id: str = "") -> dict:
    q: dict = {"audience": "contact", "status": {"$in": list(SENT)}}
    if survey_id:
        q["survey_id"] = survey_id
    if account_id:
        q["account_id"] = account_id
    w = _window(start, end)
    if w:
        q["created_at"] = w
    invited = answered = 0
    for d in db.survey_distributions.find(q, {"account_id": 1, "responded": 1}):
        if d.get("account_id") and not grant.sees(d["account_id"]):
            continue
        invited += 1
        answered += 1 if d.get("responded") else 0
    return {"invited": invited, "responded": answered, "rate": answered / invited if invited else None}


def _by_metric(rows: list[dict]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = defaultdict(list)
    for r in rows:
        if r.get("metric") in surveys.METRICS and isinstance(r.get("score"), int):
            out[r["metric"]].append(r["score"])
    return out


def headline(rows: list[dict]) -> list[dict]:
    m = _by_metric(rows)
    return [metric_summary(k, m[k]) for k in ("nps", "csat", "ces") if m.get(k)]


def trend(rows: list[dict], months: int = 12, today: date | None = None) -> list[dict]:
    """One row per month (oldest first) with each metric's figure that month."""
    today = today or utcnow().date()
    keys = []
    y, mth = today.year, today.month
    for _ in range(months):
        keys.append(f"{y:04d}-{mth:02d}")
        y, mth = (y - 1, 12) if mth == 1 else (y, mth - 1)
    keys.reverse()
    buckets: dict[str, list[dict]] = {k: [] for k in keys}
    for r in rows:
        k = as_utc(r["submitted_at"]).strftime("%Y-%m")
        if k in buckets:
            buckets[k].append(r)
    out = []
    for k in keys:
        m = _by_metric(buckets[k])
        out.append({"month": k, "n": len(buckets[k]),
                    "metrics": {mk: metric_summary(mk, m[mk]) for mk in ("nps", "csat", "ces") if m.get(mk)}})
    return out


def _group(rows: list[dict], key_of) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("account_id") is None:
            continue  # fully anonymous: survey-wide only
        for k in key_of(r):
            groups[k].append(r)
    out = []
    for k, rs in groups.items():
        hidden = sum(1 for r in rs if r.get("anonymity") == "hide_person")
        if 0 < hidden < MIN_GROUP:  # too few unattributed answers to show without pointing at someone
            out.append({"key": k, "n": len(rs), "negative": None, "metrics": {}, "suppressed": True,
                        "last": None})
            continue
        m = _by_metric(rs)
        out.append({"key": k, "n": len(rs), "negative": sum(1 for r in rs if r.get("negative")),
                    "metrics": {mk: metric_summary(mk, m[mk]) for mk in ("nps", "csat", "ces") if m.get(mk)},
                    "last": max(as_utc(r["submitted_at"]) for r in rs)})
    out.sort(key=lambda g: (-g["n"], g["key"]))
    return out


def by_account(db: Database, rows: list[dict]) -> list[dict]:
    out = _group(rows, lambda r: [r["account_id"]])
    names = {a["_id"]: (a.get("record") or {}).get("display_name") for a in
             db.crm_accounts.find({"_id": {"$in": [g["key"] for g in out]}}, {"record.display_name": 1})}
    for g in out:
        g["label"] = names.get(g["key"]) or g["key"]
    return out


def by_segment(db: Database, rows: list[dict], field: str) -> list[dict]:
    field = field if field in SEGMENT_FIELDS else "employee_band"
    ids = {r["account_id"] for r in rows if r.get("account_id")}
    val = {a["_id"]: str((a.get("record") or {}).get(field) or "Not set") for a in
           db.crm_accounts.find({"_id": {"$in": list(ids)}}, {f"record.{field}": 1})}
    out = _group(rows, lambda r: [val.get(r["account_id"], "Not set")])
    for g in out:
        g["label"] = g["key"]
    return out


def by_product(db: Database, rows: list[dict]) -> list[dict]:
    """A response counts under every product its account had an active subscription to."""
    ids = {r["account_id"] for r in rows if r.get("account_id")}
    prods: dict[str, set] = defaultdict(set)
    for s in db.crm_subscriptions.find({"account_id": {"$in": list(ids)}, "deleted": False},
                                       {"account_id": 1, "record.product_id": 1, "record.status": 1}):
        rec = s.get("record") or {}
        if (rec.get("status") or "").lower() == "active" and rec.get("product_id"):
            prods[s["account_id"]].add(rec["product_id"])
    names = {p["_id"]: (p.get("record") or {}).get("name") for p in db.crm_products.find({}, {"record.name": 1})}
    out = _group(rows, lambda r: sorted(prods.get(r["account_id"]) or {"No active subscription"}))
    for g in out:
        g["label"] = names.get(g["key"]) or g["key"]
    return out


def themes(db: Database, rows: list[dict]) -> dict:
    """Topics in the free text of negative responses, from the customer intelligence topic keywords. Runs inside
    the CSP with the built-in lexicon; respondent identity is never part of it."""
    from . import intelligence
    from .ai import _hits
    st = intelligence.settings(db)
    if not st.get("enabled", True):
        return {"off": "Theme analysis is off because AI processing is switched off in the intelligence settings.",
                "topics": [], "negative": 0, "with_text": 0}
    topics = {k: t for k, t in (st.get("topics") or {}).items() if t.get("active", True)}
    neg = [r for r in rows if r.get("negative")]
    texts = [(r, " ".join(v for v in (r.get("answers") or {}).values() if isinstance(v, str))) for r in neg]
    texts = [(r, t) for r, t in texts if t]
    found: dict[str, dict] = {}
    other = 0
    for r, t in texts:
        hit = False
        for key, topic in topics.items():
            if _hits(t, topic.get("keywords") or []):
                hit = True
                f = found.setdefault(key, {"key": key, "label": topic["label"], "n": 0, "examples": []})
                f["n"] += 1
                if len(f["examples"]) < 3:
                    f["examples"].append({"text": t[:SNIPPET] + ("…" if len(t) > SNIPPET else ""), "id": r["_id"]})
        other += 0 if hit else 1
    return {"off": None, "topics": sorted(found.values(), key=lambda f: -f["n"]), "negative": len(neg),
            "with_text": len(texts), "other": other}


def questions(db: Database, survey_id: str, rows: list[dict]) -> list[dict]:
    """Answer counts per question, labelled from the newest version that has the question."""
    texts: dict[str, dict] = {}
    for v in surveys.versions(db, survey_id):
        for q in v["questions"]:
            texts.setdefault(q["key"], q)
    out = []
    for key, q in texts.items():
        vals = [r["answers"][key] for r in rows if key in (r.get("answers") or {})]
        row = {"key": key, "text": q["text"], "kind": q["kind"], "n": len(vals), "counts": []}
        if q["kind"] == "rating":
            lo, hi = q["scale"]["min"], q["scale"]["max"]
            row["counts"] = [(str(i), sum(1 for v in vals if v == i)) for i in range(lo, hi + 1)]
            row["average"] = round(sum(vals) / len(vals), 2) if vals else None
        elif q["kind"] in ("single", "multiple"):
            flat = [x for v in vals for x in (v if isinstance(v, list) else [v])]
            row["counts"] = [(o, flat.count(o)) for o in q["options"]]
        out.append(row)
    return out


def account_scores(db: Database, account_id: str, now: datetime | None = None) -> dict:
    """What account health and intelligence read: the last 180 days of responses attributed to the account."""
    now = now or utcnow()
    rows = list(db.survey_responses.find({"account_id": account_id,
                                          "submitted_at": {"$gte": now - timedelta(days=180)}}))
    m = _by_metric(rows)
    latest = max((as_utc(r["submitted_at"]) for r in rows), default=None)
    out = {"n": len(rows), "as_of": latest, "nps": None, "csat": None, "ces": None,
           "detractors_90d": sum(1 for r in rows if r.get("category") == "Detractor"
                                 and as_utc(r["submitted_at"]) >= now - timedelta(days=90)) if rows else None,
           "negative_90d": sum(1 for r in rows if r.get("negative")
                               and as_utc(r["submitted_at"]) >= now - timedelta(days=90)) if rows else None}
    for k in ("nps", "csat", "ces"):
        if m.get(k):
            out[k] = metric_summary(k, m[k])["value"]
    return out


def overview(db: Database, grant: Grant, survey_id: str = "", start: date | None = None, end: date | None = None,
             segment_field: str = "employee_band") -> dict:
    rows = responses(db, grant, survey_id, start, end)
    return {"rows": rows, "n": len(rows), "anonymous": sum(1 for r in rows if r.get("account_id") is None),
            "headline": headline(rows), "rate": response_rate(db, grant, survey_id, start, end),
            "trend": trend(rows), "accounts": by_account(db, rows), "segments": by_segment(db, rows, segment_field),
            "products": by_product(db, rows), "themes": themes(db, rows), "negative": sum(1 for r in rows
                                                                                       if r.get("negative")),
            "link_responses": sum(1 for r in rows if r.get("channel") == "link")}
