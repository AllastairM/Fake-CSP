"""Export the synthetic CRM fixture used by the CSP's fake CRM client.

Run from a Fake-CRM checkout with its virtualenv (this imports Fake-CRM code):
    cd ../Fake-CRM
    PYTHONPATH=src .venv/Scripts/python.exe ../Fake-CSP/scripts/export_crm_fixture.py ../Fake-CSP/src/csp/crm_client/fixtures/crm_fixture.json

The CRM seed is synthetic and deterministic for a given seed day. Not part of the CSP app or its CI."""
import json
import sys
from datetime import date

from crm import seed
from crm.db import connect

AS_OF = "2026-12-08T09:00:00Z"
db = connect(None, "fixture")
seed.run(db, force=True, on=date(2026, 12, 8))
customers = list(db.accounts.find({"account_type": "Customer", "status": "active"}).sort("_id", 1))
picked, per_csm = [], {}
for a in customers:
    c = a.get("csm_id")
    st = (a.get("health") or {}).get("status")
    quota = {"Green": 2, "Yellow": 2, "Red": 2}
    if c and st and per_csm.get((c, st), 0) < quota[st]:
        per_csm[(c, st)] = per_csm.get((c, st), 0) + 1
        picked.append(a)
top = {a["_id"] for a in picked}
kids = {}
for e in db.hierarchy_edges.find({"active": True}).sort("_id", 1):
    if e["parent_id"] in top and kids.get(e["parent_id"], 0) < 1:
        child = db.accounts.find_one({"_id": e["child_id"], "status": "active"})
        if child:
            kids[e["parent_id"]] = kids.get(e["parent_id"], 0) + 1
            picked.append(child)
ids = {a["_id"] for a in picked}
parents = {e["child_id"]: e["parent_id"] for e in db.hierarchy_edges.find({"active": True})}

COLOUR = {"Green", "Yellow", "Red"}


def iso(d):
    return d.isoformat() if hasattr(d, "isoformat") else d


def acct(a):
    h = a.get("health")
    return {"id": a["_id"], "display_name": a["display_name"], "legal_name": a.get("legal_name"),
            "account_type": a["account_type"], "lifecycle_stage": a.get("lifecycle_stage"), "status": a.get("status"),
            "industry": a.get("industry"), "sub_industry": a.get("sub_industry"),
            "employee_band": a.get("employee_band"), "region": a.get("region"), "hq_country": a.get("hq_country"),
            "data_region": a.get("data_region") or "us-east-1", "domain": a.get("domain"), "website": a.get("website"),
            "org_role": a.get("org_role"),
            "parent_id": parents.get(a["_id"]) if parents.get(a["_id"]) in ids else None,
            "owner_id": a.get("owner_id"), "ae_id": a.get("ae_id"), "sdr_id": a.get("sdr_id"),
            "csm_id": a.get("csm_id"), "onboarding_owner_id": a.get("onboarding_owner_id"), "cs_assignment": None,
            "customer_since": iso(a.get("customer_since")), "go_live_date": iso(a.get("go_live_date")),
            "churned_at": iso(a.get("churned_at")), "arr_usd": a.get("arr_usd"),
            "billing_status": a.get("billing_status"),
            # Before the health cutover the CRM computes health: status (CSP scale) is null, crm_status is its colour.
            "health": None if not h or h.get("status") not in COLOUR else {
                "score": h["score"], "status": None, "crm_status": h["status"], "trend": h.get("trend"),
                "computed_at": AS_OF, "source": "crm", "model_id": None, "model_version": None, "csp_url": None},
            "external_ids": a.get("external_ids") or {}, "version": 1, "updated_at": AS_OF,
            "redacted_fields": [], "synthetic": True}


usage = []
for a in picked:
    u = a.get("usage")
    if u:
        usage.append({"account_id": a["_id"], **{k: u.get(k) for k in ("licensed_users", "active_users",
                      "feature_adoption_pct", "trend_pct", "docs_processed_30d")}, "source": "pendo",
                      "as_of": AS_OF})

contacts, per_account = {}, {}
for link in db.account_contacts.find({"account_id": {"$in": sorted(ids)}}).sort("_id", 1):
    if per_account.get(link["account_id"], 0) >= 3:
        continue
    per_account[link["account_id"]] = per_account.get(link["account_id"], 0) + 1
    c = db.contacts.find_one({"_id": link["contact_id"]})
    row = contacts.setdefault(c["_id"], {"id": c["_id"], "first_name": c["first_name"], "last_name": c["last_name"],
                                         "title": c.get("title"), "email": c.get("email"), "phone": c.get("phone"),
                                         "accounts": [], "version": 1, "updated_at": AS_OF, "synthetic": True})
    row["accounts"].append({"account_id": link["account_id"], "stakeholder_role": c.get("stakeholder_role"),
                            "is_primary": bool(link.get("is_primary"))})
renewals = [{"id": r["_id"], "account_id": r["account_id"], "contract_id": r["contract_id"], "owner_id": r.get("owner_id"),
             "renewal_date": iso(r["renewal_date"]), "current_arr_usd": r.get("current_arr_usd"),
             "expected_arr_usd": r.get("expected_arr_usd"), "renewal_arr_usd": r.get("renewal_arr_usd"),
             "forecast_confidence": r.get("forecast_confidence"), "outcome": r.get("outcome"),
             "outcome_reason": r.get("outcome_reason"), "version": 1, "updated_at": AS_OF, "redacted_fields": [],
             "synthetic": True}
            for r in db.renewals.find({"account_id": {"$in": sorted(ids)}}).sort("_id", 1)]
products = {p["_id"]: p["name"] for p in db.products.find()}
subs = [{"id": s["_id"], "account_id": s["account_id"], "contract_id": s.get("contract_id"), "product_id": s["product_id"],
         "product_name": products.get(s["product_id"]), "site_id": s.get("site_id"), "quantity": s.get("quantity"),
         "arr_usd": s.get("arr_usd"), "start_date": iso(s.get("start_date")), "end_date": iso(s.get("end_date")),
         "status": s.get("status"), "version": 1, "updated_at": AS_OF, "redacted_fields": [], "synthetic": True}
        for s in db.subscriptions.find({"account_id": {"$in": sorted(ids)}}).sort("_id", 1)]
users = [{"id": u["_id"], "email": u["email"], "name": u["name"], "role": u["role"], "department": u.get("department"),
          "manager_id": u.get("manager_id"), "active": bool(u.get("active")), "version": 1, "updated_at": AS_OF,
          "synthetic": True}
         for u in db.users.find().sort("_id", 1)]
out = {"_comment": "Synthetic fixture exported from the Fake-CRM seed (SEED_VERSION 4, seed day 2026-12-08). "
                   "Shapes follow contracts/crm-api/openapi.yaml 1.0.0-draft. Contains no real data.",
       "as_of": AS_OF, "contract_version": "1.0.0-draft", "accounts": [acct(a) for a in picked],
       "contacts": list(contacts.values()), "renewals": renewals, "subscriptions": subs, "usage": usage,
       "users": users}
json.dump(out, open(sys.argv[1], "w", encoding="utf-8"), indent=1, sort_keys=False)
print({k: len(v) for k, v in out.items() if isinstance(v, list)})
