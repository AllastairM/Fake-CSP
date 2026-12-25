"""Survey results to the CRM: the fourth contract write (V2 Phase 10; contract 1.5.0; CSP-D-173, CSP-D-188).

The CSP keeps every survey, version, invitation and response. The CRM receives only the approved projection, read-
only there (Fake-CRM T-32):

* a survey's header (name, type, metric, anonymity, status, current version), sent from the tenant's home region
  only, where surveys are changed;
* one result per named contact invitation, keyed by the invitation id (`sdi_`), carrying the response once it
  arrives;
* one result per response that has no contact invitation, keyed by the response id (`srr_`): a named response to a
  shared link or other non-contact audience, and every response to a survey that hides the person.

Rules (CSP-D-188):

* A survey that hides the person sends the account and site only: never a contact, an invitation or a time of day.
  Its results are sent only once their day has ended, by the periodic job, so nothing the sync records (outbox,
  audit, the CRM's ledger) is finer than the day.
* Fully anonymous responses keep no account, so they have nothing to show on an account and are never sent.
* Drafts are never sent. Results answered for a Site account carry the site and its parent account.

Each record's last sent body is fingerprinted in `survey_projection_state`. A record is queued again only when its
projection changes, with the next per-record version (`projection_versions`), so reprocessing never duplicates and
an older body never overwrites a newer one. `reconcile` compares the CRM's stored versions with ours and re-sends
what is missing, older, or asked for by a CRM administrator. Delivery, retries and their audit are the outbox's.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime

from pymongo.database import Database

from .. import log
from ..crm_client import CrmClient, integration
from ..db import utcnow
from ..integration import outbox
from . import surveys

logger = log.get_logger("survey_projection")

STATE = "survey_projection_state"
INVITATION_STATUSES = {"pending", "sent", "delivered", "invited", "opened", "responded", "dismissed", "expired",
                       "cancelled", "failed"}
SENT_STATUSES = ("published", "paused", "archived")
MAX_QUESTION_TEXT, MAX_OPTION, MAX_TEXT = 500, 200, 2000
VERSION_FIELD = {"survey": "survey_version", "survey_result": "result_version"}


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _url(path: str) -> str | None:
    base = (os.environ.get("CSP_PUBLIC_URL") or "").rstrip("/")
    return f"{base}{path}" if base.startswith(("http://", "https://")) else None


def _fingerprint(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


# ---- building the projection -------------------------------------------------------------------------------

def survey_body(db: Database, s: dict) -> dict | None:
    """The header of a survey that has been published; None for drafts."""
    if s.get("status") not in SENT_STATUSES:
        return None
    v = db.survey_versions.find_one({"survey_id": s["_id"]}, sort=[("version", -1)])
    if v is None:
        return None
    return {"name": s["name"][:200], "survey_type": (s.get("type") or "custom")[:40],
            "metric": v.get("metric") or "none", "anonymity": v["anonymity"], "status": s["status"],
            "current_version": s.get("current_version"), "csp_url": _url(f"/surveys/{s['_id']}")}


def _place(db: Database, account_id: str) -> tuple[str, str | None]:
    """(account_id, site_id): a Site account is sent as its parent with the site (CSP-D-188)."""
    acc = db.crm_accounts.find_one({"_id": account_id}, {"record.org_role": 1, "record.parent_id": 1})
    rec = (acc or {}).get("record") or {}
    if rec.get("org_role") != "Site":
        return account_id, None
    edge = db.crm_hierarchy_edges.find_one({"deleted": False, "record.child_id": account_id, "record.type": "Site"})
    parent = (edge or {}).get("record", {}).get("parent_id") or rec.get("parent_id")
    return (parent, account_id) if parent else (account_id, None)


def _answers(version: dict | None, answers: dict) -> list[dict]:
    out = []
    for q in (version or {}).get("questions") or []:
        if q["key"] not in answers:
            continue
        value = answers[q["key"]]
        if isinstance(value, str):
            value = value[:MAX_OPTION] if q["kind"] == "single" else value[:MAX_TEXT]
        elif isinstance(value, list):
            value = [str(o)[:MAX_OPTION] for o in value[:10]]
        out.append({"question_key": q["key"][:40], "question_text": (q.get("text") or q["key"])[:MAX_QUESTION_TEXT],
                    "kind": q["kind"], "value": value})
    return out[:25]


def _response_block(db: Database, resp: dict) -> dict:
    named = resp.get("anonymity") == "none"
    submitted = resp["submitted_at"]
    return {"response_id": resp["_id"], "completed_on": submitted.date().isoformat(),
            "completed_at": _iso(submitted) if named else None,
            "score": resp.get("score"), "category": resp.get("category"),
            "answers": _answers(surveys.version_by_id(db, resp["version_id"]), resp.get("answers") or {})}


def _base(db: Database, src: dict, account_id: str) -> dict:
    account, site = _place(db, account_id)
    return {"survey_id": src["survey_id"], "survey_version_id": src["version_id"], "survey_version": src["version"],
            "anonymity": src["anonymity"], "account_id": account, "site_id": site, "contact_id": None,
            "invitation": None, "response": None,
            "csp_url": _url(f"/surveys/{src['survey_id']}/results")}


def is_contact_invitation(dist: dict) -> bool:
    return (dist.get("audience") == "contact" and dist.get("anonymity") == "none" and bool(dist.get("contact_id"))
            and bool(dist.get("account_id")))


def invitation_body(db: Database, dist: dict) -> dict | None:
    """A named contact's invitation, with its response if there is one."""
    if not is_contact_invitation(dist):
        return None
    body = _base(db, dist, dist["account_id"])
    status = dist.get("status") if dist.get("status") in INVITATION_STATUSES else "failed"
    resp = db.survey_responses.find_one({"distribution_id": dist["_id"]})
    body.update(contact_id=dist["contact_id"], invitation={
        "invitation_id": dist["_id"], "channel": dist["channel"], "status": "responded" if resp else status,
        "sent_at": _iso(dist.get("sent_at")), "opened_at": _iso(dist.get("opened_at")),
        "responded_at": _iso(dist.get("responded_at")), "expires_at": _iso(dist.get("expires_at"))})
    if resp:
        body["response"] = _response_block(db, resp)
    return body


def response_body(db: Database, resp: dict) -> dict | None:
    """A response with no contact invitation: a named response to a link, or any response that hides the person.
    None for fully anonymous responses (no account) and for responses their invitation already carries."""
    if not resp.get("account_id") or resp.get("anonymity") not in ("none", "hide_person"):
        return None
    if resp.get("distribution_id"):
        dist = db.survey_distributions.find_one({"_id": resp["distribution_id"]})
        if dist and is_contact_invitation(dist):
            return None
    body = _base(db, resp, resp["account_id"])
    body["response"] = _response_block(db, resp)
    if resp["anonymity"] == "none" and resp.get("contact_id"):
        body["contact_id"] = resp["contact_id"]
    return body


def _day_over(resp: dict, now: datetime) -> bool:
    return resp["submitted_at"].date() < now.date()


# ---- queuing -----------------------------------------------------------------------------------------------

def _offer(db: Database, kind: str, record_id: str, body: dict | None, force: bool = False) -> bool:
    """Queue `body` for `record_id` unless the CRM was already sent exactly this. True when queued."""
    if body is None:
        return False
    fp = _fingerprint(body)
    state = db[STATE].find_one({"_id": record_id})
    if state and state.get("fingerprint") == fp and not force:
        return False
    version = outbox._next_version(db, kind, record_id)
    sent = {**body, VERSION_FIELD[kind]: version}
    entry = outbox.queue_survey(db, kind, record_id, body.get("account_id"), sent, version)
    db[STATE].update_one({"_id": record_id}, {"$set": {
        "kind": kind, "fingerprint": fp, "version": version, "account_id": body.get("account_id"),
        "survey_id": body.get("survey_id") or record_id, "outbox_id": entry["_id"], "status": "pending",
        "error": None, "queued_on": utcnow().date().isoformat()}}, upsert=True)
    return True


def project_survey(db: Database, survey_id: str, force: bool = False) -> bool:
    if not surveys.is_home(db):  # headers are sent from where surveys are changed (CSP-D-113)
        return False
    s = surveys.get(db, survey_id)
    return _offer(db, "survey", survey_id, survey_body(db, s) if s else None, force)


def project_distribution(db: Database, dist_id: str, force: bool = False) -> bool:
    dist = db.survey_distributions.find_one({"_id": dist_id})
    return _offer(db, "survey_result", dist_id, invitation_body(db, dist) if dist else None, force)


def project_response(db: Database, resp_id: str, now: datetime | None = None, force: bool = False) -> bool:
    resp = db.survey_responses.find_one({"_id": resp_id})
    if resp is None:
        return False
    if resp.get("anonymity") != "none" and not _day_over(resp, now or utcnow()):
        return False  # hidden respondents: only once the day is over (see the module notes)
    return _offer(db, "survey_result", resp_id, response_body(db, resp), force)


def after_response(db: Database, dist: dict, resp: dict) -> None:
    """Called when a response is stored. Named results go now; hidden ones wait for the periodic job."""
    if resp.get("anonymity") != "none":
        return
    try:
        if is_contact_invitation(dist):
            project_distribution(db, dist["_id"])
        else:
            project_response(db, resp["_id"])
    except Exception:  # noqa: BLE001 - the response is stored; the periodic job queues the projection
        logger.exception("survey_projection_queue_failed", extra={"event": "after_response"})


def run(db: Database, now: datetime | None = None) -> dict[str, int]:
    """Periodic job: queue every projection that changed since it was last sent (also the safety net for invitation
    status changes and hidden responses)."""
    now = now or utcnow()
    out = {"surveys": 0, "invitations": 0, "responses": 0}
    if surveys.is_home(db):
        for s in db.surveys.find({"status": {"$in": list(SENT_STATUSES)}}, {"_id": 1}):
            out["surveys"] += project_survey(db, s["_id"])
    for d in db.survey_distributions.find({"audience": "contact", "anonymity": "none",
                                           "contact_id": {"$ne": None}}, {"_id": 1}):
        out["invitations"] += project_distribution(db, d["_id"])
    for r in db.survey_responses.find({"anonymity": {"$in": ["none", "hide_person"]}, "account_id": {"$ne": None}},
                                      {"_id": 1}):
        out["responses"] += project_response(db, r["_id"], now)
    return out


def reconcile(db: Database, crm: CrmClient, now: datetime | None = None) -> dict[str, int]:
    """Compare with what the CRM holds (FR-091): re-send anything missing there, older than ours, or asked for."""
    now = now or utcnow()
    acting = integration()
    out = {"checked": 0, "resent": 0}
    for kind in ("survey", "survey_result"):
        held: dict[str, int] = {}
        asked: set[str] = set()
        after = None
        while True:
            page = crm.survey_versions(acting, kind, after, 1000)
            held.update({i["id"]: i["version"] for i in page["items"]})
            asked.update(page.get("resend") or [])
            after = page.get("next_after")
            if not after:
                break
        ours = list(db[STATE].find({"kind": kind}))
        out["checked"] += len(ours)
        for st in ours:
            pending = db.crm_outbox.find_one({"_id": st.get("outbox_id"), "status": {"$in": ["pending", "retry_wait",
                                                                                          "sending"]}}, {"_id": 1})
            if pending:
                continue
            behind = held.get(st["_id"], 0) < int(st.get("version") or 0)
            if not (behind or st["_id"] in asked):
                continue
            rid = st["_id"]
            if kind == "survey":
                queued = project_survey(db, rid, force=True)
            elif rid.startswith("sdi_"):
                queued = project_distribution(db, rid, force=True)
            else:
                queued = project_response(db, rid, now, force=True)
            out["resent"] += queued
    return out


def on_outbox(db: Database, entry: dict, status: str) -> None:
    """The outbox finished a delivery: keep the record's CRM sync status for the survey pages."""
    doc = db.crm_outbox.find_one({"_id": entry["_id"]}, {"last_error": 1}) or {}
    upd = {"status": status, "error": None if status == "sent" else doc.get("last_error")}
    db[STATE].update_one({"_id": entry["record_id"], "outbox_id": entry["_id"]}, {"$set": upd})


# ---- status for the survey pages (FR-091 on the CSP side) --------------------------------------------------

def sync_status(db: Database, survey_id: str) -> dict:
    """Counts by delivery status for one survey's projections, its failed ones (retryable), and the last send."""
    rows = list(db[STATE].find({"survey_id": survey_id}))
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.get("status") or "pending"] = counts.get(r.get("status") or "pending", 0) + 1
    failed_ids = [r["outbox_id"] for r in rows if r.get("status") == "failed"]
    failed = list(db.crm_outbox.find({"_id": {"$in": failed_ids}, "status": "failed"},
                                     {"record_id": 1, "kind": 1, "last_error": 1, "attempts": 1}))
    last = db.crm_outbox.find_one({"kind": {"$in": list(outbox.SURVEY_KINDS)}, "status": "sent",
                                   "$or": [{"record_id": survey_id}, {"body.survey_id": survey_id}]},
                                  {"finished_at": 1}, sort=[("finished_at", -1)])
    return {"counts": counts, "failed": failed, "last_sent_on": (last or {}).get("finished_at"),
            "total": len(rows)}

