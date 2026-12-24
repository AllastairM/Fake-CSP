"""In-app surveys: embedding a survey in an approved customer-facing application (PRD 12.3 in-app; CSP-D-094).

1. **Approved apps.** CS Ops register each application: its name, the web origin it runs on and its Ed25519
   public key. Only the public key is stored. An app can be switched off at once.
2. **Placements** say when an app may show a survey: an app, a published survey, a *context* the app reports
   (for example ``ticket_closed`` or ``dashboard_view``) and optional account conditions.
3. **The signed request.** When something happens in the app, its server asks the CSP, server to server,
   ``POST /api/inapp/v1/survey`` with ``{"account_id", "contact_id" or "email", "context"}``. Headers
   ``X-CSP-App``, ``X-CSP-Timestamp`` (Unix seconds) and ``X-CSP-Signature`` (base64url Ed25519 signature of
   ``"{timestamp}." + body``) prove it is the app. Requests older than 5 minutes, or seen before, are refused.
4. **The answer** is either ``{"survey": null}`` or a survey with a one-response link that only that app's origin
   may frame (``Content-Security-Policy: frame-ancestors``). The quiet period applies, and "Not now" closes it.

No app is registered in production. In development with the fake CRM a sample customer page
(`/demo/customer-app`) plays the app, with a key pair made for it at start-up.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timedelta
from urllib.parse import urlparse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_public_key,
)
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..audit import audit
from ..db import as_utc, new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, conditions, survey_logic, survey_sends, surveys, workflow

MAX_SKEW = timedelta(minutes=5)
CONTEXT = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,59}$")
DEMO_KEY = "survey_inapp_demo"


class Unauthorized(Exception):
    """The request is not from an approved app. The reason is logged, not returned in detail."""


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def parse_public_key(text: str) -> str:
    """A public key as base64url raw bytes, from PEM or base64url raw input."""
    text = (text or "").strip()
    try:
        if text.startswith("-----BEGIN"):
            key = load_pem_public_key(text.encode())
            if not isinstance(key, Ed25519PublicKey):
                raise ValueError("not Ed25519")
        else:
            key = Ed25519PublicKey.from_public_bytes(_b64d(text))
    except Exception:  # noqa: BLE001 - any parse failure is the same user-facing message
        raise Invalid("Give the app's Ed25519 public key, as PEM or base64url.") from None
    return _b64e(key.public_bytes(Encoding.Raw, PublicFormat.Raw))


def check_origin(origin: str, allow_http: bool) -> str:
    origin = (origin or "").strip().rstrip("/")
    p = urlparse(origin)
    ok = p.scheme == "https" or (allow_http and p.scheme == "http")
    if not ok or not p.netloc or p.path or p.query or p.fragment or any(c in origin for c in " ;,'\""):
        raise Invalid("Give the app's origin, for example https://app.example.com (https only in production).")
    return f"{p.scheme}://{p.netloc}"


def _require(db: Database, user: CurrentUser, action: str, record_id: str | None = None) -> None:
    if not can(user, "integration_health", "write"):
        audit(db, user, "permission_denied", "survey_app", record_id, detail={"action": action})
        raise Forbidden("Only CS leaders, CS managers and CS Ops can manage in-app survey apps.")


# ---- apps and placements -------------------------------------------------------------------------------

def apps(db: Database) -> list[dict]:
    return list(db.survey_apps.find().sort("name", 1))


def placements(db: Database, app_id: str = "") -> list[dict]:
    return list(db.survey_placements.find({"app_id": app_id} if app_id else {}).sort("created_at", 1))


def register_app(db: Database, user: CurrentUser, form: dict, allow_http: bool) -> str:
    _require(db, user, "register")
    name = workflow.clean_text(form.get("name"), "app name", 80, required=True)
    doc = {"_id": new_id("sapp"), "name": name, "origin": check_origin(form.get("origin"), allow_http),
           "public_key": parse_public_key(form.get("public_key")), "active": True, "demo": False,
           "created_at": utcnow(), "created_by": user.id}
    if db.survey_apps.find_one({"name": name}, {"_id": 1}):
        raise Invalid("Another app already has this name.")
    db.survey_apps.insert_one(doc)
    audit(db, user, "survey_app_registered", "survey_app", doc["_id"], detail={"name": name, "origin": doc["origin"]})
    return doc["_id"]


def set_app_active(db: Database, user: CurrentUser, app_id: str, active: bool) -> None:
    _require(db, user, "activate" if active else "deactivate", app_id)
    res = db.survey_apps.update_one({"_id": app_id}, {"$set": {"active": active}})
    if not res.matched_count:
        raise LookupError(app_id)
    audit(db, user, "survey_app_activated" if active else "survey_app_deactivated", "survey_app", app_id)


def save_placement(db: Database, user: CurrentUser, form: dict) -> str:
    _require(db, user, "placement")
    app = db.survey_apps.find_one({"_id": form.get("app_id")})
    if app is None:
        raise Invalid("Choose an app.")
    if surveys.current(db, form.get("survey_id") or "") is None:
        raise Invalid("Choose a published survey.")
    ctx = (form.get("context") or "").strip().lower()
    if not CONTEXT.match(ctx):
        raise Invalid("Give the context as the app reports it: lower-case letters, digits, dots, dashes or "
                      "underscores, for example ticket_closed.")
    doc = {"_id": new_id("spl"), "app_id": app["_id"], "survey_id": form["survey_id"], "context": ctx,
           "conditions": conditions.from_form(form), "active": True, "created_at": utcnow(), "created_by": user.id}
    db.survey_placements.insert_one(doc)
    audit(db, user, "survey_placement_created", "survey_placement", doc["_id"],
          detail={"app_id": app["_id"], "survey_id": doc["survey_id"], "context": ctx})
    return doc["_id"]


def set_placement_active(db: Database, user: CurrentUser, placement_id: str, active: bool) -> None:
    _require(db, user, "placement", placement_id)
    res = db.survey_placements.update_one({"_id": placement_id}, {"$set": {"active": active}})
    if not res.matched_count:
        raise LookupError(placement_id)
    audit(db, user, "survey_placement_" + ("activated" if active else "deactivated"), "survey_placement", placement_id)


# ---- the signed request --------------------------------------------------------------------------------

def verify(db: Database, app_id: str, timestamp: str, signature: str, body: bytes, now: datetime | None = None) -> dict:
    now = now or utcnow()
    app = db.survey_apps.find_one({"_id": app_id or "", "active": True})
    if app is None:
        raise Unauthorized("unknown or inactive app")
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        raise Unauthorized("bad timestamp") from None
    if abs(now.timestamp() - ts) > MAX_SKEW.total_seconds():
        raise Unauthorized("timestamp outside the allowed window")
    try:
        Ed25519PublicKey.from_public_bytes(_b64d(app["public_key"])).verify(_b64d(signature or ""),
                                                                            f"{ts}.".encode() + body)
    except (InvalidSignature, ValueError):
        raise Unauthorized("bad signature") from None
    nonce = hashlib.sha256((signature or "").encode()).hexdigest()
    try:
        db.survey_api_nonces.insert_one({"_id": nonce, "app_id": app_id, "expires_at": now + 2 * MAX_SKEW})
    except DuplicateKeyError:
        raise Unauthorized("replayed request") from None
    return app


def _contact(db: Database, account_id: str, payload: dict) -> dict | None:
    q: dict = {"deleted": False, "record.accounts.account_id": account_id}
    if payload.get("contact_id"):
        q["_id"] = str(payload["contact_id"])
    elif payload.get("email"):
        q["record.email"] = {"$regex": f"^{re.escape(str(payload['email']).strip())}$", "$options": "i"}
    else:
        return None
    d = db.crm_contacts.find_one(q)
    if d is None:
        return None
    rec = d.get("record") or {}
    return {"id": d["_id"], "email": rec.get("email"), "first_name": rec.get("first_name")}


def request_survey(db: Database, app: dict, payload: dict, now: datetime | None = None) -> dict:
    """The survey this contact should see now in this app, or none. Never raises for an unknown contact or
    account: the app learns only "no survey" (it must not be able to probe the CRM through the CSP)."""
    now = now or utcnow()
    none = {"survey": None}
    ctx = str(payload.get("context") or "").strip().lower()
    aid = str(payload.get("account_id") or "")
    if not CONTEXT.match(ctx) or not aid:
        raise Invalid("Send account_id, contact_id or email, and context.")
    acc = db.crm_accounts.find_one({"_id": aid, "deleted": False})
    if acc is None or (acc.get("record") or {}).get("account_type") != "Customer":
        return none
    contact = _contact(db, aid, payload)
    if contact is None:
        return none
    quiet = survey_sends.settings(db)["quiet_days"]
    for p in db.survey_placements.find({"app_id": app["_id"], "context": ctx, "active": True}).sort("created_at", 1):
        v = surveys.current(db, p["survey_id"])
        if v is None:
            continue
        if not conditions.evaluate(p.get("conditions"), conditions.context(db, aid, {"type": "in_app", "kind": ctx})):
            continue
        if survey_logic.ineligible(db, v, aid):  # the version's eligible audience (V2 Phase 6)
            continue
        open_dist = db.survey_distributions.find_one({
            "survey_id": v["survey_id"], "contact_id": contact["id"], "channel": "in_app", "app_id": app["_id"],
            "status": {"$in": list(survey_sends.OPEN)}, "expires_at": {"$gt": now}})
        if open_dist is None:
            if quiet and db.survey_distributions.find_one({
                    "contact_id": contact["id"], "created_at": {"$gt": now - timedelta(days=quiet)},
                    "status": {"$nin": ["cancelled", "failed"]}}, {"_id": 1}):
                return none
            open_dist = survey_sends._distribution(
                db, v, None, "in_app", "contact", aid, contact, now + timedelta(days=v["expires_after_days"]), None,
                {"kind": "in_app", "placement_id": p["_id"], "context": ctx}, now, extra={"app_id": app["_id"]})
            db.survey_distributions.update_one({"_id": open_dist["_id"]}, {"$set": {"status": "sent", "sent_at": now}})
            audit(db, None, "survey_inapp_offered", "survey_distribution", open_dist["_id"],
                  detail={"app_id": app["_id"], "survey_id": v["survey_id"], "context": ctx})
        token = survey_sends.new_token(db, open_dist["_id"], now)
        return {"survey": {"id": open_dist["_id"], "name": v["name"], "url": survey_sends.link_for(token, embed=True, db=db),
                           "expires_at": as_utc(open_dist["expires_at"]).isoformat()}}
    return none


def frame_origins(db: Database, dist: dict) -> list[str]:
    """Who may frame this survey: only the app that asked for it (in-app invitations), nobody otherwise."""
    if dist.get("channel") != "in_app" or not dist.get("app_id"):
        return []
    app = db.survey_apps.find_one({"_id": dist["app_id"], "active": True})
    if app is None:
        return []
    return ["'self'", app["origin"]] if app.get("demo") else [app["origin"]]


# ---- the development sample app ------------------------------------------------------------------------

def ensure_demo_app(db: Database, origin: str) -> dict:
    """Development with the fake CRM only: a sample customer app with a key pair made here, and two placements.
    Never called in production (the private key would be stored, which no real app's key ever is)."""
    app = db.survey_apps.find_one({"demo": True})
    if app is not None:
        return app
    key = Ed25519PrivateKey.generate()
    pub = _b64e(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    app = {"_id": new_id("sapp"), "name": "Sample customer portal (development)", "origin": origin.rstrip("/"),
           "public_key": pub, "active": True, "demo": True, "created_at": utcnow(), "created_by": None}
    db.survey_apps.insert_one(app)
    db.meta.update_one({"_id": DEMO_KEY}, {"$set": {"app_id": app["_id"], "private_key": _b64e(
        key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()))}}, upsert=True)
    for lib, ctx in (("relationship_nps", "dashboard_view"), ("post_support_csat", "ticket_closed")):
        s = db.surveys.find_one({"library_key": lib, "status": "published"})
        if s:
            db.survey_placements.insert_one({"_id": new_id("spl"), "app_id": app["_id"], "survey_id": s["_id"],
                                             "context": ctx, "conditions": conditions.empty(), "active": True,
                                             "created_at": utcnow(), "created_by": None})
    audit(db, None, "survey_app_registered", "survey_app", app["_id"], detail={"name": app["name"], "demo": True})
    return app


def demo_signed(db: Database, payload: dict, now: datetime | None = None) -> tuple[str, dict[str, str]]:
    """Body and headers the sample app sends, signed with its development key."""
    now = now or utcnow()
    meta = db.meta.find_one({"_id": DEMO_KEY})
    if meta is None:
        raise LookupError("demo app")
    body = json.dumps(payload, separators=(",", ":"))
    ts = str(int(now.timestamp()))
    sig = Ed25519PrivateKey.from_private_bytes(_b64d(meta["private_key"])).sign(f"{ts}.".encode() + body.encode())
    return body, {"X-CSP-App": meta["app_id"], "X-CSP-Timestamp": ts, "X-CSP-Signature": _b64e(sig),
                  "Content-Type": "application/json"}
