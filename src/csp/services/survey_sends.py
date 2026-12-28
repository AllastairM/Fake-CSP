"""Survey distribution: invitations, shareable links, reminders and expiry (PRD 12.3; guide Phase 9).

Every way a survey reaches someone is a **distribution** in `survey_distributions`, pinned to one published
version, with a channel and an audience:

* channels: ``email`` (sent by a person), ``link`` (a shareable link a person copies), ``in_app`` (shown inside an
  approved customer application, see `survey_inapp`) and ``playbook`` (sent by a playbook step or an automation);
* audiences: ``contact`` (one CRM contact, one response), ``account`` (anyone at one account, up to a cap, no
  contact kept) and ``open`` (anyone, fully anonymous surveys only).

A link carries a 256-bit random token. Only its SHA-256 hash is stored (`survey_tokens`), so the CSP cannot show a
link twice: a shareable link is shown once when it is made, and each email carries a token of its own (a reminder
gets a new one; the first stays valid). Tokens stop working when the distribution expires, is cancelled or, for a
contact, has been answered.

Email delivery and reminders are durable work items (`survey.message`, `survey.reminder`), so a restart loses
neither. A **quiet period** (default 30 days) stops any contact being invited to surveys more often than that.

V2 Phase 6: every channel applies the version's eligibility (`survey_logic.ineligible`); a version's schedule sends
it again to each eligible account every N days (`run_schedules`, idempotent per account and cycle); a send made by
a person is idempotent on the form's request key; email carries the tenant's sender name and reply-to through the
one platform sender (D-09, `survey_branding.identity`).
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..access import Grant
from ..audit import audit
from ..db import as_utc, new_id, utcnow
from ..security import CurrentUser, Forbidden, can, require
from . import Invalid, integrations, survey_branding, survey_logic, survey_mail, surveys, workflow, workqueue
from .assignments import may_write

CHANNELS = {"email": "Email", "link": "Shareable link", "in_app": "In-app", "playbook": "Playbook or automation"}
AUDIENCES = {"contact": "One contact", "account": "Anyone at the account", "open": "Anyone (fully anonymous)"}
STATUSES = {"pending": "Waiting to send", "sent": "Sent", "delivered": "Delivered", "invited": "Invited", "opened": "Opened",
            "responded": "Responded", "dismissed": "Dismissed", "expired": "Expired", "cancelled": "Cancelled",
            "failed": "Failed"}
OPEN = ("pending", "sent", "delivered", "opened")
MAX_ACCOUNTS = 200
# CSP-D-174: every invitation and reminder tells respondents not to include health information. The platform adds it
# after the tenant's own text, which cannot remove it; the survey form says the same.
RESPONDENT_NOTICE = "Please do not include health, payment or identity information in your answers."
MAX_RECIPIENTS = 1000
DEFAULT_SETTINGS = {"quiet_days": 30, "max_account_link_responses": 50}
LINK_NOTE = "[survey link]"
MAX_SCHEDULED = 500  # accounts one scheduled survey reaches per pass; the rest follow on the next pass
_REQUEST_KEY = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


# ---- settings -----------------------------------------------------------------------------------------

def settings(db: Database) -> dict:
    doc = db.meta.find_one({"_id": "survey_settings"})
    return {**DEFAULT_SETTINGS, **{k: v for k, v in (doc or {}).items() if k in DEFAULT_SETTINGS}}


def save_settings(db: Database, user: CurrentUser, form: dict) -> dict:
    if not can(user, "survey_template", "write"):
        require(db, user, "survey_template", "write")
    out = {}
    for key, lo, hi, label in (("quiet_days", 0, 365, "The quiet period"),
                               ("max_account_link_responses", 1, 500, "Responses per account link")):
        try:
            v = int(str(form.get(key) or "").strip())
        except ValueError:
            raise Invalid(f"{label} must be a whole number.") from None
        if not lo <= v <= hi:
            raise Invalid(f"{label} must be from {lo} to {hi}.")
        out[key] = v
    before = settings(db)
    db.meta.update_one({"_id": "survey_settings"}, {"$set": {**out, "updated_at": utcnow(), "updated_by": user.id}},
                       upsert=True)
    audit(db, user, "survey_settings_changed", "survey_settings", "survey_settings",
          changes={k: {"from": before[k], "to": v} for k, v in out.items() if before[k] != v})
    return out


# ---- tokens -------------------------------------------------------------------------------------------

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(db: Database, distribution_id: str, now: datetime) -> str:
    token = secrets.token_urlsafe(32)  # 256 bits
    db.survey_tokens.insert_one({"_id": _hash(token), "distribution_id": distribution_id, "created_at": now})
    return token


def by_token(db: Database, token: str) -> dict | None:
    if not token or len(token) > 100:
        return None
    t = db.survey_tokens.find_one({"_id": _hash(token)})
    return db.survey_distributions.find_one({"_id": t["distribution_id"]}) if t else None


def link_for(token: str, embed: bool = False, db: Database | None = None) -> str:
    """The respondent link. In a tenant database the link names the tenant (`/t/<tenant id>/s/<token>`), so the
    public page opens that tenant's database; the token is still the only secret (V2 architecture §8)."""
    marker = db.meta.find_one({"_id": "tenant"}) if db is not None else None
    prefix = f"/t/{marker['tenant_id']}" if marker else ""
    return f"{survey_mail.base_url()}{prefix}/s/{token}" + ("?embed=1" if embed else "")


# ---- contacts -----------------------------------------------------------------------------------------

def stakeholder_roles(db: Database) -> list[str]:
    roles: set[str] = set()
    for c in db.crm_contacts.find({"deleted": False}, {"record.accounts": 1}):
        roles.update(a.get("stakeholder_role") for a in (c.get("record") or {}).get("accounts") or []
                     if a.get("stakeholder_role"))
    return sorted(roles)


def check_rule(db: Database, rule: str | None) -> str:
    rule = (rule or "").strip()
    if rule in ("primary", "all") or (rule.startswith("role:") and rule[5:] in stakeholder_roles(db)):
        return rule
    raise Invalid("Choose who at the account receives the survey.")


def audience_options(db: Database) -> list[tuple[str, str]]:
    return [(r, rule_label(r)) for r in ("primary", "all", *(f"role:{x}" for x in stakeholder_roles(db)))]


def rule_label(rule: str | None) -> str:
    if rule == "primary":
        return "Primary contacts"
    if rule == "all":
        return "All contacts"
    if rule and rule.startswith("role:"):
        return f"Contacts with the role {rule[5:]}"
    return "—"


def contacts_for(db: Database, account_id: str, rule: str) -> list[dict]:
    out = []
    for d in db.crm_contacts.find({"deleted": False, "record.accounts.account_id": account_id}).sort("_id", 1):
        rec = d.get("record") or {}
        link = next((a for a in rec.get("accounts") or [] if a.get("account_id") == account_id), {})
        if rule == "primary" and not link.get("is_primary"):
            continue
        if rule.startswith("role:") and link.get("stakeholder_role") != rule[5:]:
            continue
        out.append({"id": d["_id"], "first_name": rec.get("first_name"), "last_name": rec.get("last_name"),
                    "email": rec.get("email"), "role": link.get("stakeholder_role")})
    return out


def contact_name(db: Database, contact_id: str | None) -> str:
    d = db.crm_contacts.find_one({"_id": contact_id}, {"record.first_name": 1, "record.last_name": 1}) if contact_id else None
    rec = (d or {}).get("record") or {}
    return " ".join(x for x in (rec.get("first_name"), rec.get("last_name")) if x) or (contact_id or "—")


def opted_out(db: Database, contact_id: str) -> bool:
    """Whether the contact asked not to be surveyed: an active survey preference (V2 Phase 11, CSP-D-191)."""
    return db.survey_contacts.find_one({"contact_id": contact_id, "do_not_survey": True, "archived_at": None},
                                       {"_id": 1}) is not None


def _skip_reason(db: Database, survey_id: str, contact: dict, now: datetime, quiet_days: int) -> str | None:
    if not contact.get("email"):
        return "no email address"
    if opted_out(db, contact["id"]):
        return "asked not to be surveyed"
    if db.survey_distributions.find_one({"survey_id": survey_id, "contact_id": contact["id"],
                                         "status": {"$in": list(OPEN)}, "expires_at": {"$gt": now}}, {"_id": 1}):
        return "already has an open invitation to this survey"
    if quiet_days and db.survey_distributions.find_one(
            {"contact_id": contact["id"], "created_at": {"$gt": now - timedelta(days=quiet_days)},
             "status": {"$nin": ["cancelled", "failed"]}}, {"_id": 1}):
        return f"invited to a survey in the last {quiet_days} days"
    return None


# ---- creating distributions -----------------------------------------------------------------------------

def _distribution(db: Database, v: dict, send_id: str | None, channel: str, audience: str, account_id: str | None,
                  contact: dict | None, expires_at: datetime, by: str | None, source: dict, now: datetime,
                  max_responses: int | None = None, extra: dict | None = None) -> dict:
    doc = {"_id": new_id("sdi"), "survey_id": v["survey_id"], "survey_name": v["name"], "version": v["version"],
           "version_id": v["_id"], "anonymity": v["anonymity"], "send_id": send_id, "channel": channel,
           "audience": audience, "account_id": account_id, "contact_id": (contact or {}).get("id"),
           "to": (contact or {}).get("email"), "status": "pending", "created_at": now, "created_by": by,
           "expires_at": expires_at, "sent_at": None, "opened_at": None, "responded": False, "responded_on": None,
           "responded_at": None, "response_count": 0, "max_responses": max_responses, "reminders_sent": 0,
           "source": source, "data_region": workflow.data_region(db, account_id), **(extra or {})}
    db.survey_distributions.insert_one(doc)
    return doc


def queue_message(db: Database, dist: dict, kind: str, now: datetime) -> str:
    """Write an invitation or reminder for a contact distribution and queue its delivery."""
    v = surveys.version_by_id(db, dist["version_id"])
    token = new_token(db, dist["_id"], now)
    link = link_for(token, db=db)
    first = ((db.crm_contacts.find_one({"_id": dist["contact_id"]}) or {}).get("record") or {}).get("first_name")
    values = {"first_name": first or "there", "account_name": workflow.account_name(db, dist["account_id"]),
              "survey_name": v["name"], "link": link, "expires": as_utc(dist["expires_at"]).strftime("%d %b %Y")}
    subject = surveys.render_text(v["email_subject"], values)
    if kind == "reminder":
        subject = f"Reminder: {subject}"
    brand, brand_version = survey_branding.active(db)
    ident = survey_branding.identity(brand)
    msg = {"_id": new_id("smsg"), "distribution_id": dist["_id"], "send_id": dist.get("send_id"),
           "from_name": ident["from_name"][:80], "reply_to": ident["reply_to"][:200],
           "branding_version": (brand_version or {}).get("_id"),
           "survey_id": dist["survey_id"], "account_id": dist["account_id"], "kind": kind, "to": dist["to"],
           "subject": subject[:200],
           "body": surveys.render_text(v["email_body"], values)[:4900] + "\n\n" + RESPONDENT_NOTICE, "link": link,
           "status": "queued", "sender": survey_mail.describe(db)["name"], "created_at": now, "sent_at": None,
           "error": None,
           "data_region": dist.get("data_region")}
    db.survey_messages.insert_one(msg)
    workqueue.enqueue(db, "survey.message", {"message_id": msg["_id"]}, dedupe_key=f"smsg:{msg['_id']}",
                      account_id=dist["account_id"], ref={"survey_id": dist["survey_id"], "send_id": dist.get("send_id")},
                      now=now)
    return msg["_id"]


def _queue_reminders(db: Database, dist: dict, v: dict, now: datetime) -> None:
    for i, days in enumerate(v.get("reminder_days") or []):
        when = now + timedelta(days=days)
        if when < as_utc(dist["expires_at"]):
            workqueue.enqueue(db, "survey.reminder", {"distribution_id": dist["_id"], "number": i + 1},
                              run_after=when, dedupe_key=f"srem:{dist['_id']}:{i + 1}", account_id=dist["account_id"],
                              ref={"survey_id": dist["survey_id"], "send_id": dist.get("send_id")}, now=now)


def _invite(db: Database, v: dict, send_id: str, channel: str, account_id: str, contacts: list[dict], by: str | None,
            source: dict, now: datetime, quiet_days: int, out: dict) -> None:
    expires = now + timedelta(days=v["expires_after_days"])
    for c in contacts:
        if out["invited"] >= MAX_RECIPIENTS:
            out["skipped"].append({"account_id": account_id, "contact_id": c["id"], "reason": "send limit reached"})
            continue
        why = _skip_reason(db, v["survey_id"], c, now, quiet_days)
        if why:
            out["skipped"].append({"account_id": account_id, "contact_id": c["id"], "reason": why})
            continue
        dist = _distribution(db, v, send_id, channel, "contact", account_id, c, expires, by, source, now)
        queue_message(db, dist, "invite", now)
        _queue_reminders(db, dist, v, now)
        out["invited"] += 1


def _new_send(db: Database, v: dict, channel: str, account_ids: list[str], rule: str, by: str | None, source: dict,
              now: datetime, source_key: str | None = None) -> dict:
    doc = {"_id": new_id("ssn"), "survey_id": v["survey_id"], "survey_name": v["name"], "version": v["version"],
           "channel": channel, "account_ids": account_ids, "rule": rule, "created_by": by, "created_at": now,
           "source": source, "invited": 0, "skipped": []}
    if source_key:
        doc["source_key"] = source_key
    db.survey_sends.insert_one(doc)
    return doc


def send_email(db: Database, user: CurrentUser, grant: Grant, survey_id: str, account_ids: list[str], rule: str,
               now: datetime | None = None, request_key: str = "") -> dict:
    """A person emails a published survey to contacts at accounts they may survey. Idempotent on `request_key`
    (the send form's one-time key): submitting the same form twice makes one send."""
    require(db, user, "survey_distribution", "write")
    now = now or utcnow()
    source_key = None
    if request_key:
        if not _REQUEST_KEY.match(request_key):
            raise Invalid("The form has expired. Open it again.")
        source_key = f"manual:{user.id}:{request_key}"
        existing = db.survey_sends.find_one({"source_key": source_key})
        if existing:
            return {**existing, "repeated": True}
    v = surveys.current(db, survey_id)
    if v is None:
        raise Invalid("Choose a published survey.")
    rule = check_rule(db, rule)
    account_ids = list(dict.fromkeys(a for a in account_ids if a))
    if not account_ids:
        raise Invalid("Choose at least one account.")
    if len(account_ids) > MAX_ACCOUNTS:
        raise Invalid(f"Send to at most {MAX_ACCOUNTS} accounts at a time.")
    quiet = settings(db)["quiet_days"]
    try:
        send = _new_send(db, v, "email", account_ids, rule, user.id, {"kind": "manual"}, now, source_key)
    except DuplicateKeyError:
        return {**db.survey_sends.find_one({"source_key": source_key}), "repeated": True}
    out = {"invited": 0, "skipped": []}
    for aid in account_ids:
        acc = db.crm_accounts.find_one({"_id": aid, "deleted": False})
        if acc is None or not grant.sees(aid):
            out["skipped"].append({"account_id": aid, "contact_id": None, "reason": "not an account you can see"})
            continue
        if not grant.sees(aid, "contact"):  # the CRM decides who may see contacts (CS Ops may not)
            out["skipped"].append({"account_id": aid, "contact_id": None,
                                   "reason": "the CRM does not let you see this account's contacts"})
            continue
        if not may_write(db, user, "survey_distribution", {"id": aid, **acc["record"]}):
            audit(db, user, "permission_denied", "survey_distribution", aid, detail={"action": "send"})
            out["skipped"].append({"account_id": aid, "contact_id": None, "reason": "you cannot survey this account"})
            continue
        why = survey_logic.ineligible(db, v, aid)
        if why:
            out["skipped"].append({"account_id": aid, "contact_id": None, "reason": why})
            continue
        contacts = contacts_for(db, aid, rule)
        if not contacts:
            out["skipped"].append({"account_id": aid, "contact_id": None, "reason": f"no {rule_label(rule).lower()}"})
        _invite(db, v, send["_id"], "email", aid, contacts, user.id, {"kind": "manual", "send_id": send["_id"]}, now,
                quiet, out)
    db.survey_sends.update_one({"_id": send["_id"]}, {"$set": {"invited": out["invited"],
                                                              "skipped": out["skipped"][:500]}})
    audit(db, user, "survey_sent", "survey", survey_id, detail={"send_id": send["_id"], "version": v["version"],
                                                                 "accounts": len(account_ids), "invited": out["invited"],
                                                                 "skipped": len(out["skipped"])})
    return {**send, **out}


def send_for_workflow(db: Database, config: dict, account_id: str, source: dict, source_key: str,
                      now: datetime | None = None) -> tuple[dict | None, str]:
    """A playbook step or automation action emails a survey. Idempotent on `source_key`.
    Returns (send or None, what happened)."""
    now = now or utcnow()
    existing = db.survey_sends.find_one({"source_key": source_key})
    if existing:
        return existing, f"Survey “{existing['survey_name']}” already sent to {existing['invited']}"
    s = surveys.resolve(db, config)
    v = surveys.current(db, s["_id"]) if s else None
    if v is None:
        return None, f"No published survey “{config.get('survey') or config.get('survey_id') or ''}”; nothing sent"
    rule = config.get("audience") or "primary"
    try:
        send = _new_send(db, v, "playbook", [account_id], rule, None, source, now, source_key)
    except DuplicateKeyError:
        existing = db.survey_sends.find_one({"source_key": source_key})
        return existing, f"Survey “{existing['survey_name']}” already sent to {existing['invited']}"
    out = {"invited": 0, "skipped": []}
    why = survey_logic.ineligible(db, v, account_id)
    if why:
        out["skipped"].append({"account_id": account_id, "contact_id": None, "reason": why})
    else:
        _invite(db, v, send["_id"], "playbook", account_id, contacts_for(db, account_id, rule), None,
                {**source, "send_id": send["_id"]}, now, settings(db)["quiet_days"], out)
    db.survey_sends.update_one({"_id": send["_id"]}, {"$set": {"invited": out["invited"], "skipped": out["skipped"]}})
    audit(db, None, "survey_sent", "survey", v["survey_id"], detail={"send_id": send["_id"], "version": v["version"],
                                                                      "invited": out["invited"], "source": source})
    send.update(out)
    note = "" if out["invited"] else " (" + "; ".join(sorted({s["reason"] for s in out["skipped"]}) or
                                                      {f"no {rule_label(rule).lower()}"}) + ")"
    return send, f"Survey “{v['name']}” sent to {out['invited']} contact{'s' if out['invited'] != 1 else ''}{note}"


def create_link(db: Database, user: CurrentUser, grant: Grant, survey_id: str, audience: str, account_id: str = "",
                contact_id: str = "", expires_in_days: int | str = 14, max_responses: int | str | None = None,
                now: datetime | None = None) -> tuple[str, dict]:
    """A shareable link. Returns (token, distribution); the token is shown once and never stored."""
    require(db, user, "survey_distribution", "write")
    now = now or utcnow()
    v = surveys.current(db, survey_id)
    if v is None:
        raise Invalid("Choose a published survey.")
    if audience not in AUDIENCES:
        raise Invalid("Choose who the link is for.")
    try:
        days = int(expires_in_days)
    except (TypeError, ValueError):
        days = 0
    if not 1 <= days <= surveys.MAX_EXPIRY_DAYS:
        raise Invalid(f"The link must expire within 1 to {surveys.MAX_EXPIRY_DAYS} days.")
    contact = None
    cap = None
    if audience == "open":
        if v["anonymity"] != "anonymous":
            raise Invalid("A link for anyone is only possible for a fully anonymous survey.")
        if not can(user, "survey_template", "write"):
            audit(db, user, "permission_denied", "survey_distribution", survey_id, detail={"action": "open_link"})
            raise Forbidden("You do not have survey access.")
        account_id = ""
        cap = _cap(max_responses, 5000)
    else:
        acc = db.crm_accounts.find_one({"_id": account_id, "deleted": False}) if account_id else None
        if acc is None or not grant.sees(account_id):
            raise Invalid("Choose an account you can see.")
        if not may_write(db, user, "survey_distribution", {"id": account_id, **acc["record"]}):
            audit(db, user, "permission_denied", "survey_distribution", account_id, detail={"action": "link"})
            raise Forbidden("You cannot survey this account.")
        why = survey_logic.ineligible(db, v, account_id)
        if why:
            raise Invalid(f"This account is {why}.")
        if audience == "contact":
            if not grant.sees(account_id, "contact"):
                raise Invalid("You cannot see this account's contacts.")
            contact = next((c for c in contacts_for(db, account_id, "all") if c["id"] == contact_id), None)
            if contact is None:
                raise Invalid("Choose a contact at the account.")
        else:
            cap = _cap(max_responses, 500, settings(db)["max_account_link_responses"])
    dist = _distribution(db, v, None, "link", audience, account_id or None, contact, now + timedelta(days=days),
                         user.id, {"kind": "manual"}, now, cap)
    db.survey_distributions.update_one({"_id": dist["_id"]}, {"$set": {"status": "sent", "sent_at": now}})
    dist.update(status="sent", sent_at=now)
    token = new_token(db, dist["_id"], now)
    audit(db, user, "survey_link_created", "survey", survey_id, detail={"distribution_id": dist["_id"],
                                                                         "audience": audience, "expires_days": days})
    return token, dist


def _cap(value, hi: int, default: int | None = None) -> int:
    if value in (None, "") and default is not None:
        return default
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise Invalid(f"The response limit must be a whole number from 1 to {hi}.") from None
    if not 1 <= v <= hi:
        raise Invalid(f"The response limit must be from 1 to {hi}.")
    return v


# ---- delivery ---------------------------------------------------------------------------------------

def _redact(msg: dict) -> dict:
    if survey_mail.keep_links():
        return {}
    return {"body": (msg.get("body") or "").replace(msg.get("link") or "\0", LINK_NOTE), "link": None}


@workqueue.handler("survey.message", "Send a survey invitation or reminder")
def _send_message(db: Database, item: dict, now: datetime) -> None:
    msg = db.survey_messages.find_one({"_id": item["args"]["message_id"]})
    if msg is None or msg["status"] != "queued":
        return
    dist = db.survey_distributions.find_one({"_id": msg["distribution_id"]}) or {}
    if dist.get("survey_id") and surveys.is_paused(db, dist["survey_id"]):
        _hold(db, item, now)  # paused (CSP-D-172): the message waits and goes once the survey is resumed
        return
    if dist.get("status") not in OPEN:
        db.survey_messages.update_one({"_id": msg["_id"]}, {"$set": {"status": "skipped", **_redact(msg),
                                                                     "error": f"invitation {dist.get('status')}"}})
        return
    integration = None
    try:
        sender, integration = survey_mail.sender_for(db)
        status = sender.send(survey_mail.Message(msg["to"], msg["subject"], msg["body"], msg["_id"],
                                                 msg.get("from_name") or "", msg.get("reply_to") or ""))
    except survey_mail.Rejected as exc:
        db.survey_messages.update_one({"_id": msg["_id"]}, {"$set": {"status": "bounced", "error": str(exc)[:200],
                                                                     **_redact(msg)}})
        if msg["kind"] == "invite":
            db.survey_distributions.update_one({"_id": dist["_id"], "status": "pending"},
                                               {"$set": {"status": "failed", "error": str(exc)[:200]}})
        return
    except survey_mail.DeliveryFailed as exc:
        # V2 Phase 8 (CSP-D-165): the provider could not take it now. The message stays queued, shows why, and the
        # work queue retries it with backoff; after the last attempt `_on_dead` marks it failed.
        db.survey_messages.update_one({"_id": msg["_id"], "status": "queued"}, {
            "$set": {"error": str(exc)[:200], "last_attempt_at": now,
                     "integration_id": (integration or {}).get("_id")}, "$inc": {"attempts": 1}})
        integrations.record_outcome(db, (integration or {}).get("_id") or _active_email_id(db), False, exc)
        raise
    integrations.record_outcome(db, (integration or {}).get("_id"), True)
    db.survey_messages.update_one({"_id": msg["_id"]}, {"$set": {
        "status": status, "sent_at": now, "error": None, "sender": sender.name,
        "integration_id": (integration or {}).get("_id"), **_redact(msg)}})
    db.survey_distributions.update_one({"_id": dist["_id"], "status": "pending"},
                                       {"$set": {"status": status, "sent_at": now}})


PAUSE_RECHECK = timedelta(hours=1)


def _hold(db: Database, item: dict, now: datetime) -> None:
    """Queue this message or reminder again for later, while its survey is paused."""
    workqueue.enqueue(db, item["kind"], item["args"], run_after=now + PAUSE_RECHECK, account_id=item.get("account_id"),
                      ref=item.get("ref"), now=now)


def _active_email_id(db: Database) -> str | None:
    doc = integrations.active_email(db)
    return doc["_id"] if doc else None


@workqueue.handler("survey.reminder", "Send a survey reminder")
def _remind(db: Database, item: dict, now: datetime) -> None:
    dist = db.survey_distributions.find_one({"_id": item["args"]["distribution_id"]})
    if dist is None or dist["status"] not in OPEN or as_utc(dist["expires_at"]) <= now:
        return
    if surveys.is_paused(db, dist["survey_id"]):
        _hold(db, item, now)  # paused: the reminder waits (and lapses if the invitation expires first)
        return
    if db.survey_messages.find_one({"distribution_id": dist["_id"], "kind": "reminder",
                                    "number": item["args"]["number"]}, {"_id": 1}):
        return  # this reminder was already written (the item ran twice)
    mid = queue_message(db, dist, "reminder", now)
    db.survey_messages.update_one({"_id": mid}, {"$set": {"number": item["args"]["number"]}})
    db.survey_distributions.update_one({"_id": dist["_id"]}, {"$inc": {"reminders_sent": 1},
                                                             "$set": {"last_reminder_at": now}})


def _on_dead(db: Database, item: dict, error: str, now: datetime) -> None:
    if item["kind"] != "survey.message":
        return
    msg = db.survey_messages.find_one({"_id": item["args"]["message_id"]})
    if msg is None:
        return
    db.survey_messages.update_one({"_id": msg["_id"], "status": "queued"},
                                  {"$set": {"status": "failed", "error": error[:200], **_redact(msg)}})
    if msg["kind"] == "invite":
        db.survey_distributions.update_one({"_id": msg["distribution_id"], "status": "pending"},
                                           {"$set": {"status": "failed", "error": error[:200]}})


workqueue.DEAD_HOOKS.append(_on_dead)


def new_request_key() -> str:
    """A one-time key for a send form, so submitting it twice makes one send."""
    return secrets.token_urlsafe(18)


def run_schedules(db: Database, now: datetime | None = None) -> dict:
    """Send each published survey whose current version has a schedule to every eligible customer account in this
    database that has not had it in the current cycle. Idempotent: the send's key names the survey, account and
    cycle, so a second pass (or a second worker) in the same cycle sends nothing."""
    now = now or utcnow()
    out = {"surveys": 0, "sent": 0, "skipped": 0}
    for s in db.surveys.find({"status": "published"}, {"current_version": 1}):
        v = surveys.current(db, s["_id"])
        sched = (v or {}).get("schedule") or {}
        days = int(sched.get("every_days") or 0)
        if not days or v.get("anonymity") == "anonymous":
            continue
        out["surveys"] += 1
        cycle = survey_logic.cycle(days, now.date())
        n = 0
        for a in db.crm_accounts.find({"deleted": False, "record.account_type": "Customer"}, {"_id": 1}).sort("_id", 1):
            if n >= MAX_SCHEDULED:
                break
            key = f"schedule:{s['_id']}:{a['_id']}:{cycle}"
            if db.survey_sends.find_one({"source_key": key}, {"_id": 1}) or survey_logic.ineligible(db, v, a["_id"]):
                continue
            n += 1
            send, _ = send_for_workflow(db, {"survey_id": s["_id"], "audience": sched.get("audience") or "primary"},
                                        a["_id"], {"kind": "schedule", "every_days": days, "cycle": cycle}, key, now)
            out["sent" if send and send.get("invited") else "skipped"] += 1
    return out


def expire_due(db: Database, now: datetime | None = None) -> int:
    """Close distributions whose expiry has passed (the response page checks expiry too)."""
    now = now or utcnow()
    res = db.survey_distributions.update_many({"status": {"$in": list(OPEN)}, "expires_at": {"$lte": now}},
                                              {"$set": {"status": "expired"}})
    return res.modified_count


def cancel_send(db: Database, user: CurrentUser, send_id: str) -> int:
    send = db.survey_sends.find_one({"_id": send_id})
    if send is None:
        raise LookupError(send_id)
    if send.get("created_by") != user.id and not can(user, "survey_template", "write"):
        audit(db, user, "permission_denied", "survey_send", send_id, detail={"action": "cancel"})
        raise Forbidden("You do not have survey access.")
    res = db.survey_distributions.update_many({"send_id": send_id, "status": {"$in": list(OPEN)}},
                                              {"$set": {"status": "cancelled", "cancelled_by": user.id}})
    db.survey_messages.update_many({"send_id": send_id, "status": "queued"}, {"$set": {"status": "skipped",
                                                                                     "error": "send cancelled"}})
    audit(db, user, "survey_send_cancelled", "survey_send", send_id, detail={"cancelled": res.modified_count})
    return res.modified_count


def cancel_distribution(db: Database, user: CurrentUser, grant: Grant, distribution_id: str) -> None:
    d = db.survey_distributions.find_one({"_id": distribution_id})
    if d is None or (d.get("account_id") and not grant.sees(d["account_id"])):
        raise LookupError(distribution_id)
    if d.get("created_by") != user.id and not can(user, "survey_template", "write"):
        audit(db, user, "permission_denied", "survey_distribution", distribution_id, detail={"action": "cancel"})
        raise Forbidden("You do not have survey access.")
    res = db.survey_distributions.update_one({"_id": distribution_id, "status": {"$in": list(OPEN)}},
                                             {"$set": {"status": "cancelled", "cancelled_by": user.id}})
    if not res.modified_count:
        raise Invalid("Only an open invitation or link can be cancelled.")
    audit(db, user, "survey_distribution_cancelled", "survey_distribution", distribution_id)


# ---- reading ----------------------------------------------------------------------------------------

def visible_sends(db: Database, grant: Grant, survey_id: str = "", limit: int = 100) -> list[dict]:
    q: dict = {"survey_id": survey_id} if survey_id else {}
    out = []
    for s in db.survey_sends.find(q).sort("created_at", -1).limit(limit * 3):
        if any(grant.sees(a) for a in s.get("account_ids") or []):
            out.append(s)
        if len(out) >= limit:
            break
    return out


def send_detail(db: Database, grant: Grant, send_id: str) -> dict:
    send = db.survey_sends.find_one({"_id": send_id})
    if send is None or not any(grant.sees(a) for a in send.get("account_ids") or []):
        raise LookupError(send_id)
    dists = [d for d in db.survey_distributions.find({"send_id": send_id}).sort("created_at", 1)
             if grant.sees(d["account_id"])]
    msgs: dict[str, list] = {}
    for m in db.survey_messages.find({"send_id": send_id}).sort("created_at", 1):
        msgs.setdefault(m["distribution_id"], []).append(m)
    counts = {k: 0 for k in STATUSES}
    for d in dists:
        counts[d["status"]] = counts.get(d["status"], 0) + 1
    responded = sum(1 for d in dists if d.get("responded"))
    # Anonymous levels: who answered is never shown per person, and a send of fewer than MIN_GROUP invitations
    # shows no response count either (CSP-D-148)
    masked = any(d.get("anonymity", "none") != "none" for d in dists)
    for d in dists:
        d["shown_status"] = masked_status(d)
    from .survey_analytics import MIN_GROUP
    small = masked and len(dists) < MIN_GROUP
    return {"send": send, "distributions": dists, "messages": msgs, "counts": counts, "masked": masked,
            "responded": None if small else responded,
            "rate": None if small or not dists else responded / len(dists)}


def masked_status(d: dict) -> str:
    """The status shown for one invitation: for the anonymous levels, opening and answering show as "invited"."""
    if d.get("anonymity", "none") != "none" and d.get("status") in ("opened", "responded"):
        return "invited"
    return d.get("status")


def for_account(db: Database, account_id: str, limit: int = 100) -> list[dict]:
    return list(db.survey_distributions.find({"account_id": account_id}).sort("created_at", -1).limit(limit))


def outbox(db: Database, limit: int = 100, grant: Grant | None = None) -> list[dict]:
    """The latest messages; with a grant, only those on accounts it shows (CSP-D-172)."""
    if grant is None:
        return list(db.survey_messages.find().sort("created_at", -1).limit(limit))
    out = []
    for m in db.survey_messages.find().sort("created_at", -1):
        if m.get("account_id") and grant.sees(m["account_id"]):
            out.append(m)
            if len(out) >= limit:
                break
    return out


# ---- requests recorded before guide Phase 9 -----------------------------------------------------------

def pending_requests(db: Database, grant: Grant | None = None) -> list[dict]:
    """Requests waiting for a decision; with a grant, only those on accounts it shows (CSP-D-172)."""
    rows = list(db.survey_requests.find({"status": "awaiting_phase_9"}).sort("requested_at", -1))
    return [r for r in rows if grant is None or grant.sees(r["account_id"])]


def resolve_request(db: Database, user: CurrentUser, request_id: str, action: str, survey_id: str = "",
                    rule: str = "primary", grant: Grant | None = None) -> str:
    """Playbook steps and automations that asked for a survey before surveys existed recorded a request. CS Ops
    decide what happens to each: send a survey now, or dismiss it. Nothing is sent without that decision."""
    if not can(user, "survey_template", "write"):
        require(db, user, "survey_template", "write")
    req = db.survey_requests.find_one({"_id": request_id, "status": "awaiting_phase_9"})
    if req is None:
        raise Invalid("That request has already been handled.")
    if grant is not None and not grant.sees(req["account_id"]):
        raise LookupError(request_id)  # sends only to accounts the person can see (CSP-D-172)
    if action == "dismiss":
        db.survey_requests.update_one({"_id": request_id}, {"$set": {"status": "dismissed", "handled_by": user.id,
                                                                     "handled_at": utcnow()}})
        audit(db, user, "survey_request_dismissed", "survey_request", request_id)
        return "Request dismissed."
    if not surveys.current(db, survey_id):
        raise Invalid("Choose a published survey to send.")
    send, what = send_for_workflow(db, {"survey_id": survey_id, "audience": check_rule(db, rule)}, req["account_id"],
                                   {"kind": "request", "request_id": request_id}, f"req:{request_id}")
    db.survey_requests.update_one({"_id": request_id}, {"$set": {
        "status": "sent", "handled_by": user.id, "handled_at": utcnow(), "send_id": (send or {}).get("_id")}})
    audit(db, user, "survey_request_sent", "survey_request", request_id, detail={"send_id": (send or {}).get("_id")})
    return what
