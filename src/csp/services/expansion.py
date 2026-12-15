"""Guide Phase 7: expansion signals and CSQLs (PRD 9.6, 9.7; OWNERSHIP_AND_MIGRATION_PLAN section 3.3).

- **Signals** come from verified facts (seat utilisation, a renewal the CRM expects to grow) and from Phase 6 AI
  interpretation, each labelled as what it is. People dismiss a signal or turn it into a CSQL.
- **CSQLs** are owned by the CSP until they are submitted. Qualification rules (CS Ops settings) decide when one
  may be submitted. Submitting queues one outbox write keyed by the CSQL id, so the CRM creates exactly one
  standard Expansion opportunity however often it is retried. After that the CRM opportunity is authoritative:
  the CSP shows its stage and outcome and never edits it.

Text sent to the CRM is screened first: anything that looks like health information, a government id, contact or
payment details is refused (the CSP never sends PHI or restricted content)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from pymongo.database import Database

from ..access import Grant
from ..audit import audit
from ..db import as_utc, new_id, utcnow
from ..integration import outbox
from ..security import CurrentUser, Forbidden, can, require
from . import Invalid, sensitive
from .assignments import may_write

TYPES = {"upsell": "Upsell", "cross-sell": "Cross-sell", "additional users": "Additional users",
         "additional sites": "Additional sites"}
COMPONENTS = {"metrics": "Metrics", "economic_buyer": "Economic buyer", "decision_criteria": "Decision criteria",
              "decision_process": "Decision process", "paper_process": "Paper process",
              "identify_pain": "Identified pain", "champion": "Champion"}
LEVELS = ("unknown", "identified", "validated")
STATUSES = ("draft", "submitted", "created", "failed", "won", "lost", "withdrawn")
OPEN = ("draft", "submitted", "created", "failed")
STAGE_STATUS = {"Closed Won": "won", "Closed Lost": "lost"}


# ---- signals -----------------------------------------------------------------------------------------------

def signals(db: Database, grant: Grant, account_ids: list[str] | None = None, now: datetime | None = None) -> list[dict]:
    """Expansion signals on the accounts the grant shows, newest first. Dismissed or converted ones carry
    their state."""
    from . import intelligence
    from .revenue import settings as revenue_settings
    now = now or utcnow()
    pct = revenue_settings(db)["utilisation_signal_pct"]
    flt = grant.account_filter("account", "_id")
    if flt is None:
        return []
    query = {"deleted": False, "record.account_type": "Customer", "record.status": "active", **flt}
    if account_ids is not None:
        query["_id"] = {"$in": account_ids} if not flt else {"$in": [a for a in account_ids if grant.sees(a)]}
    names = {d["_id"]: d["record"].get("display_name") for d in db.crm_accounts.find(query, {"record.display_name": 1})}
    out = []
    for u in db.crm_usage.find({"deleted": False, "account_id": {"$in": list(names)}}):
        r = u["record"] or {}
        lic, act = r.get("licensed_users"), r.get("active_users")
        if grant.sees(u["account_id"], "usage_summary") and lic and act is not None and act * 100 >= pct * lic:
            out.append({"account_id": u["account_id"], "key": "usage:seat_utilisation", "label": "verified_fact",
                        "text": f"{act} of {lic} licensed users are active ({round(act * 100 / lic)}%), at or above "
                                f"the {pct}% signal level.", "source": "CRM usage summary", "as_of": r.get("as_of")})
    if grant.commercial:
        for rn in db.crm_renewals.find({"deleted": False, "account_id": {"$in": list(names)},
                                        "record.outcome": {"$in": ["Open", "Delayed"]}}):
            r = rn["record"]
            cur, exp = r.get("current_arr_usd"), r.get("expected_arr_usd")
            if grant.sees(rn["account_id"], "renewal") and cur and exp and exp > cur:
                out.append({"account_id": rn["account_id"], "key": f"renewal:{rn['_id']}:uplift",
                            "label": "verified_fact", "text": f"The CRM expects this renewal to grow from "
                            f"${cur:,.0f} to ${exp:,.0f}.", "source": "CRM renewal", "as_of": r.get("renewal_date")})
    for cur in db.intelligence_current.find({"_id": {"$in": list(names)}}):
        for s in cur.get("signals") or []:
            if s.get("kind") == "expansion" and intelligence.visible(s, grant, cur["_id"]):
                out.append({"account_id": cur["_id"], "key": f"ai:expansion:{s.get('direction') or 'up'}",
                            "label": "ai_interpretation", "text": s.get("text") or "", "source": "Customer Intelligence",
                            "as_of": cur.get("processed_at")})
    states = {s["_id"]: s for s in db.expansion_signal_states.find(
        {"_id": {"$in": [f"{x['account_id']}|{x['key']}" for x in out]}})}
    for x in out:
        x["name"] = names.get(x["account_id"])
        st = states.get(f"{x['account_id']}|{x['key']}") or {}
        x["state"], x["csql_id"], x["state_reason"] = st.get("status", "new"), st.get("csql_id"), st.get("reason")
    out.sort(key=lambda x: (x["state"] != "new", x["name"] or "", x["key"]))
    return out


def dismiss_signal(db: Database, user: CurrentUser, grant: Grant, account: dict, key: str, reason: str) -> None:
    _check_write(db, user, grant, account)
    reason = (reason or "").strip()[:300]
    _screen(reason=reason)
    db.expansion_signal_states.update_one({"_id": f"{account['id']}|{key}"}, {"$set": {
        "account_id": account["id"], "key": key, "status": "dismissed", "reason": reason or None, "by": user.id,
        "at": utcnow()}}, upsert=True)
    audit(db, user, "expansion_signal_dismissed", "account", account["id"], detail={"signal": key})


# ---- CSQLs -----------------------------------------------------------------------------------------------

def _touch(db: Database, account_id: str, why: str) -> None:
    """Customer Intelligence shows CSQLs in progress as a verified fact: refresh it."""
    from . import intelligence
    intelligence.enqueue(db, account_id, why)


def _event(db: Database, csql_id: str, account_id: str, status: str, created: bool = False) -> None:
    """Playbooks and automations react to CSQLs (guide Phase 8)."""
    from . import events
    events.emit(db, "csql.created" if created else "csql.updated", account_id,
                {"csql_id": csql_id, "status": status, "kind": status}, f"csql:{csql_id}:{status}")


def _check_write(db: Database, user: CurrentUser, grant: Grant, account: dict) -> None:
    if not grant.sees(account["id"]):
        raise Forbidden("The CRM does not let you see this account.")
    if not may_write(db, user, "csql", account):
        audit(db, user, "permission_denied", "csql", account["id"], detail={"action": "write"})
        raise Forbidden("You cannot create or change CSQLs on this account.")


def _screen(**fields: str | None) -> None:
    for name, text in fields.items():
        found = sensitive.scan(text)
        if found:
            what = ", ".join(sensitive.LABELS[c] for c in found)
            raise Invalid(f"{name.replace('_', ' ').capitalize()} looks like it contains {what}. Remove it: CSQL "
                          "details go to the CRM, which must not receive it.")


def _money(value) -> float | None:
    try:
        v = round(float(str(value).replace(",", "").replace("$", "").strip()), 2)
    except (TypeError, ValueError):
        return None
    return v if v >= 0 else None


def _parse(form: dict, products: set[str]) -> dict:
    name = (form.get("name") or "").strip()
    if not 1 <= len(name) <= 200:
        raise Invalid("Give the CSQL a name of up to 200 characters.")
    kind = form.get("type")
    if kind not in TYPES:
        raise Invalid("Choose the expansion type.")
    est = _money(form.get("estimated_arr_usd"))
    if est is None:
        raise Invalid("Estimated ARR must be a number of zero or more.")
    try:
        close = date.fromisoformat(form.get("expected_close_date") or "")
    except ValueError:
        raise Invalid("Give the expected close date.") from None
    units = form.get("additional_units") or ""
    if units and (not str(units).isdigit() or int(units) < 1):
        raise Invalid("Additional units must be a whole number of 1 or more.")
    need, notes = (form.get("business_need") or "").strip(), (form.get("qualification_notes") or "").strip()
    if len(need) > 2000 or len(notes) > 4000:
        raise Invalid("Keep the business need to 2000 and the notes to 4000 characters.")
    chosen = [p for p in form.get("product_ids") or [] if p]
    if any(p not in products for p in chosen):
        raise Invalid("Choose products from the catalog.")
    meddpic = {}
    for key, title in COMPONENTS.items():
        level = form.get(f"m_{key}") or "unknown"
        if level not in LEVELS:
            raise Invalid(f"{title}: choose unknown, identified or validated.")
        evidence = (form.get(f"m_{key}_evidence") or "").strip()
        if len(evidence) > 2000:
            raise Invalid(f"{title}: keep the evidence to 2000 characters.")
        _screen(**{f"{title} evidence": evidence})
        meddpic[key] = {"status": level, "evidence": evidence or None}
    _screen(name=name, business_need=need, qualification_notes=notes)
    return {"name": name, "type": kind, "estimated_arr_usd": est, "expected_close_date": close.isoformat(),
            "additional_units": int(units) if units else None, "business_need": need, "qualification_notes": notes or None,
            "product_ids": chosen, "meddpic": meddpic}


def qualification(db: Database, csql: dict, today: date | None = None, rules: dict | None = None) -> dict:
    """The checks a CSQL must pass before it can be submitted (CS Ops settings; `rules` to preview others)."""
    if rules is None:
        from .revenue import settings as revenue_settings
        rules = revenue_settings(db)["qualification"]
    today = today or utcnow().date()
    m = csql.get("meddpic") or {}
    known = [k for k in COMPONENTS if (m.get(k) or {}).get("status") in ("identified", "validated")]
    try:
        close = date.fromisoformat(csql.get("expected_close_date") or "")
    except ValueError:
        close = None
    checks = [
        {"key": "business_need", "label": "The business need is described", "ok": bool(csql.get("business_need"))},
        {"key": "arr", "label": f"Estimated ARR is at least ${rules['min_estimated_arr']:,}",
         "ok": (csql.get("estimated_arr_usd") or 0) >= rules["min_estimated_arr"] and
         (csql.get("estimated_arr_usd") or 0) > 0},
        {"key": "close", "label": f"Expected to close within {rules['max_close_days']} days",
         "ok": bool(close) and today < close <= today + timedelta(days=rules["max_close_days"])},
        {"key": "components", "label": f"At least {rules['min_components']} of {len(COMPONENTS)} MEDDPIC components "
                                       f"identified ({len(known)} now)", "ok": len(known) >= rules["min_components"]},
    ]
    for k in rules["required_components"]:
        checks.append({"key": f"component:{k}", "label": f"{COMPONENTS[k]} is identified", "ok": k in known})
    return {"checks": checks, "qualified": all(c["ok"] for c in checks), "rules": rules}


def _account_ok(db: Database, account_id: str) -> dict:
    doc = db.crm_accounts.find_one({"_id": account_id, "deleted": False})
    rec = (doc or {}).get("record") or {}
    if rec.get("account_type") != "Customer" or rec.get("status") != "active":
        raise Invalid("A CSQL can only be raised on an active customer account.")
    return rec


def create(db: Database, user: CurrentUser, grant: Grant, account: dict, form: dict, products: set[str]) -> dict:
    _check_write(db, user, grant, account)
    _account_ok(db, account["id"])
    fields = _parse(form, products)
    now = utcnow()
    doc = {"_id": new_id("csq"), "account_id": account["id"], **fields, "owner_id": user.id, "status": "draft",
           "signal_key": form.get("signal_key") or None, "crm": None,
           "submission": None, "last_error": None, "version": 1, "created_at": now, "created_by": user.id,
           "updated_at": now, "updated_by": user.id,
           "history": [{"at": now, "by": user.id, "status": "draft", "note": "Created"}]}
    db.csqls.insert_one(doc)
    if doc["signal_key"]:
        db.expansion_signal_states.update_one({"_id": f"{account['id']}|{doc['signal_key']}"}, {"$set": {
            "account_id": account["id"], "key": doc["signal_key"], "status": "converted", "csql_id": doc["_id"],
            "by": user.id, "at": now}}, upsert=True)
    audit(db, user, "csql_created", "csql", doc["_id"], detail={"account_id": account["id"], "type": doc["type"]})
    _touch(db, account["id"], "CSQL created")
    _event(db, doc["_id"], account["id"], "draft", created=True)
    return doc


def get(db: Database, csql_id: str) -> dict:
    doc = db.csqls.find_one({"_id": csql_id})
    if doc is None:
        raise LookupError(csql_id)
    return doc


def update(db: Database, user: CurrentUser, grant: Grant, account: dict, csql_id: str, form: dict,
           products: set[str]) -> dict:
    _check_write(db, user, grant, account)
    cur = get(db, csql_id)
    if cur["account_id"] != account["id"]:
        raise LookupError(csql_id)
    if cur["status"] != "draft":
        raise Invalid("Only a draft CSQL can be changed. After submission the CRM opportunity is authoritative.")
    fields = _parse(form, products)
    version = int(form.get("version") or 0)
    now = utcnow()
    res = db.csqls.update_one({"_id": csql_id, "status": "draft", "version": version}, {
        "$set": {**fields, "updated_at": now, "updated_by": user.id}, "$inc": {"version": 1},
        "$push": {"history": {"at": now, "by": user.id, "status": "draft", "note": "Edited"}}})
    if not res.matched_count:
        raise Invalid("Someone changed this CSQL while you were editing. Reload it and try again.")
    changes = {k: {"from": cur.get(k), "to": v} for k, v in fields.items() if cur.get(k) != v and k != "meddpic"}
    audit(db, user, "csql_updated", "csql", csql_id, changes=changes,
          detail={"meddpic_changed": cur.get("meddpic") != fields["meddpic"]})
    return get(db, csql_id)


def withdraw(db: Database, user: CurrentUser, grant: Grant, account: dict, csql_id: str, reason: str) -> None:
    _check_write(db, user, grant, account)
    reason = (reason or "").strip()[:300]
    _screen(reason=reason)
    now = utcnow()
    res = db.csqls.update_one({"_id": csql_id, "account_id": account["id"], "status": {"$in": ["draft", "failed"]}},
                              {"$set": {"status": "withdrawn", "updated_at": now, "updated_by": user.id},
                               "$push": {"history": {"at": now, "by": user.id, "status": "withdrawn",
                                                     "note": reason or "Withdrawn"}}})
    if not res.matched_count:
        raise Invalid("Only a draft or failed CSQL can be withdrawn.")
    audit(db, user, "csql_withdrawn", "csql", csql_id, detail={"account_id": account["id"]})
    _touch(db, account["id"], "CSQL withdrawn")
    _event(db, csql_id, account["id"], "withdrawn")


def body_for(db: Database, csql: dict, user: CurrentUser) -> dict:
    """The ExpansionOpportunityCreate body (CRM API contract section 5.3)."""
    return {"account_id": csql["account_id"], "csql_id": csql["_id"], "name": csql["name"],
            "expansion_type": TYPES[csql["type"]], "product_ids": csql.get("product_ids") or [],
            "additional_units": csql.get("additional_units"), "estimated_arr_usd": csql["estimated_arr_usd"],
            "expected_close_date": csql["expected_close_date"], "business_need": csql["business_need"],
            "qualification_notes": csql.get("qualification_notes"),
            "meddpic": {k: {"status": v["status"], "evidence": v.get("evidence")} for k, v in csql["meddpic"].items()},
            "originator_id": user.crm_user_id, "primary_contact_id": None}


def submit(db: Database, user: CurrentUser, grant: Grant, account: dict, csql_id: str) -> dict:
    """Queue the CRM write once. A second submit (double click, two tabs) finds the CSQL no longer a draft."""
    _check_write(db, user, grant, account)
    if not user.crm_user_id:
        raise Invalid("Your CSP account is not linked to a CRM user, so the CRM cannot record you as originator.")
    cur = get(db, csql_id)
    if cur["account_id"] != account["id"]:
        raise LookupError(csql_id)
    if cur["status"] != "draft":
        raise Invalid("This CSQL has already been submitted.")
    _account_ok(db, account["id"])
    q = qualification(db, cur)
    if not q["qualified"]:
        raise Invalid("This CSQL is not qualified yet: " + "; ".join(c["label"] for c in q["checks"] if not c["ok"]))
    now = utcnow()
    got = db.csqls.find_one_and_update({"_id": csql_id, "status": "draft", "version": cur["version"]}, {
        "$set": {"status": "submitted", "last_error": None, "submission": {
            "submitted_at": now, "submitted_by": user.id, "idempotency_key": csql_id, "outbox_id": None},
                 "updated_at": now, "updated_by": user.id},
        "$inc": {"version": 1},
        "$push": {"history": {"at": now, "by": user.id, "status": "submitted", "note": "Sent to the CRM"}}})
    if got is None:
        raise Invalid("This CSQL changed or was submitted a moment ago. Reload it.")
    _event(db, csql_id, account["id"], f"submitted_{got['version']}")
    body = body_for(db, cur, user)
    prior = db.crm_outbox.find_one({"kind": "csql", "idempotency_key": csql_id})
    if prior and prior["status"] == "failed" and prior.get("error_kind") == "rejected":
        # The CRM refused the last version and recorded nothing, so the corrected one goes under the same key.
        db.crm_outbox.update_one({"_id": prior["_id"], "status": "failed"}, {"$set": {
            "body": body, "status": "pending", "attempts": 0, "next_attempt_at": now, "last_error": None,
            "error_kind": None, "result": None, "finished_at": None, "created_by": user.id,
            "created_by_crm_user_id": user.crm_user_id}})
        audit(db, user, "csql_writeback_queued", "account", account["id"],
              detail={"outbox_id": prior["_id"], "idempotency_key": csql_id, "resubmitted": True})
        entry = prior
    else:
        entry = outbox.queue_csql(db, user, body)
    db.csqls.update_one({"_id": csql_id}, {"$set": {"submission.outbox_id": entry["_id"]}})
    audit(db, user, "csql_submitted", "csql", csql_id, detail={"account_id": account["id"], "outbox_id": entry["_id"],
                                                               "idempotency_key": csql_id})
    return get(db, csql_id)


def resend(db: Database, user: CurrentUser, grant: Grant, account: dict, csql_id: str) -> None:
    """Send a failed CSQL again with the same body and key, so the CRM still makes at most one opportunity."""
    _check_write(db, user, grant, account)
    cur = get(db, csql_id)
    if cur["account_id"] != account["id"] or cur["status"] != "failed":
        raise Invalid("Only a CSQL whose delivery failed can be sent again.")
    oid = (cur.get("submission") or {}).get("outbox_id")
    res = db.crm_outbox.update_one({"_id": oid, "status": "failed"}, {"$set": {
        "status": "pending", "attempts": 0, "next_attempt_at": utcnow(), "last_error": None, "error_kind": None}})
    if not res.matched_count:
        raise Invalid("The delivery record for this CSQL is not in a failed state.")
    now = utcnow()
    db.csqls.update_one({"_id": csql_id, "status": "failed"}, {"$set": {"status": "submitted", "last_error": None},
                                                                 "$push": {"history": {"at": now, "by": user.id,
                                                                                       "status": "submitted",
                                                                                       "note": "Sent again"}}})
    audit(db, user, "csql_resent", "csql", csql_id, detail={"outbox_id": oid})


# ---- following the CRM ------------------------------------------------------------------------------------

def on_outbox(db: Database, entry: dict, status: str) -> None:
    """Called by the outbox when a CSQL write-back finishes (sent, failed)."""
    csql = db.csqls.find_one({"_id": entry["idempotency_key"]})
    if csql is None:
        return
    _apply_outbox(db, csql, db.crm_outbox.find_one({"_id": entry["_id"]}) or {**entry, "status": status})


def _apply_outbox(db: Database, csql: dict, entry: dict) -> bool:
    now = utcnow()
    if entry.get("status") == "sent" and csql["status"] in ("submitted", "failed"):
        r = entry.get("result") or {}
        db.csqls.update_one({"_id": csql["_id"], "status": csql["status"]}, {"$set": {
            "status": "created", "crm_opportunity_id": r.get("opportunity_id"), "last_error": None,
            "crm": {"lead_id": r.get("lead_id"), "owner_id": r.get("owner_id"), "stage": r.get("stage"),
                    "created_at": r.get("created_at"), "amount_usd": None, "close_date": None, "loss_reason": None}},
            "$push": {"history": {"at": now, "by": None, "status": "created",
                                  "note": f"CRM opportunity {r.get('opportunity_id')} created"}}})
        audit(db, None, "csql_opportunity_created", "csql", csql["_id"],
              detail={"opportunity_id": r.get("opportunity_id"), "replayed": bool(r.get("replayed"))})
        _event(db, csql["_id"], csql["account_id"], "created")
        return True
    finished, submitted = entry.get("finished_at"), (csql.get("submission") or {}).get("submitted_at")
    if finished and submitted and as_utc(finished) < as_utc(submitted):
        return False  # an earlier attempt's outcome; the current submission is still on its way
    if entry.get("status") == "failed" and csql["status"] == "submitted":
        rejected = entry.get("error_kind") == "rejected"
        new = "draft" if rejected else "failed"
        db.csqls.update_one({"_id": csql["_id"], "status": "submitted"}, {
            "$set": {"status": new, "last_error": entry.get("last_error")},
            "$push": {"history": {"at": now, "by": None, "status": new,
                                  "note": ("The CRM refused it: " if rejected else "Delivery failed: ")
                                  + (entry.get("last_error") or "")[:200]}}})
        audit(db, None, "csql_returned_to_draft" if rejected else "csql_delivery_failed", "csql", csql["_id"],
              detail={"error": (entry.get("last_error") or "")[:300]})
        return True
    return False


def _apply_opportunity(db: Database, csql: dict, opp: dict) -> bool:
    rec = opp.get("record") or {}
    status = STAGE_STATUS.get(rec.get("stage"), "created")
    crm = {**(csql.get("crm") or {}), "stage": rec.get("stage"), "amount_usd": rec.get("amount_usd"),
           "close_date": rec.get("close_date"), "owner_id": rec.get("owner_id"), "loss_reason": rec.get("loss_reason"),
           "version": opp.get("version")}
    if crm == csql.get("crm") and status == csql["status"]:
        return False
    update = {"$set": {"crm": crm, "status": status, "crm_opportunity_id": opp["_id"]}}
    if status != csql["status"]:
        update["$push"] = {"history": {"at": utcnow(), "by": None, "status": status,
                                       "note": f"CRM stage: {rec.get('stage')}"}}
        audit(db, None, f"csql_{status}" if status in ("won", "lost") else "csql_stage_changed", "csql", csql["_id"],
              detail={"opportunity_id": opp["_id"], "stage": rec.get("stage")})
        _touch(db, csql["account_id"], f"CSQL {status}")
        _event(db, csql["_id"], csql["account_id"], status)
    db.csqls.update_one({"_id": csql["_id"]}, update)
    return True


def on_opportunity(db: Database, opportunity_id: str) -> None:
    opp = db.crm_opportunities.find_one({"_id": opportunity_id, "deleted": False})
    csql_id = ((opp or {}).get("record") or {}).get("csql_id")
    csql = db.csqls.find_one({"_id": csql_id}) if csql_id else None
    if csql and csql["status"] in ("created", "won", "lost", "submitted"):
        _apply_opportunity(db, csql, opp)


def reconcile(db: Database, now: datetime | None = None) -> int:
    """Catch up from the outbox and the opportunity cache (sync as well as events), so a crash between steps
    or a missed event cannot leave a CSQL behind. Idempotent."""
    n = 0
    for csql in db.csqls.find({"status": {"$in": ["submitted", "failed", "created", "won", "lost"]}}):
        oid = (csql.get("submission") or {}).get("outbox_id")
        entry = db.crm_outbox.find_one({"_id": oid}) if oid else None
        if entry and csql["status"] in ("submitted", "failed") and _apply_outbox(db, csql, entry):
            n += 1
            csql = db.csqls.find_one({"_id": csql["_id"]})
        opp = db.crm_opportunities.find_one({"deleted": False, "record.csql_id": csql["_id"]})
        if opp and csql["status"] in ("created", "won", "lost") and _apply_opportunity(db, csql, opp):
            n += 1
    return n


# ---- reading ------------------------------------------------------------------------------------------------

def visible_csqls(db: Database, user: CurrentUser, grant: Grant, account_id: str | None = None,
                  status: str | None = None) -> list[dict] | None:
    if not can(user, "csql"):
        return None
    flt = grant.account_filter("account")
    if flt is None:
        return []
    q = {**flt}
    if account_id:
        if not grant.sees(account_id):
            return []
        q["account_id"] = account_id
    if status == "open":
        q["status"] = {"$in": list(OPEN)}
    elif status in STATUSES:
        q["status"] = status
    rows = list(db.csqls.find(q).sort("updated_at", -1))
    for r in rows:
        if not grant.commercial:  # estimated and CRM amounts are commercial figures
            r["estimated_arr_usd"] = None
            if r.get("crm"):
                r["crm"]["amount_usd"] = None
            r["redacted"] = True
    return rows


def summary(rows: list[dict]) -> dict:
    out = {s: 0 for s in STATUSES}
    for r in rows:
        out[r["status"]] += 1
    out["pipeline_arr"] = sum((r.get("crm") or {}).get("amount_usd") or r.get("estimated_arr_usd") or 0
                              for r in rows if r["status"] == "created")
    out["won_arr"] = sum((r.get("crm") or {}).get("amount_usd") or 0 for r in rows if r["status"] == "won")
    return out


def require_read(db: Database, user: CurrentUser) -> None:
    require(db, user, "csql", "read")
