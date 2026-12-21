"""Tenant integrations: the tenant's own email providers and AI engines (V2 Phase 8; CSP-D-150, CSP-D-151,
CSP-D-164 to CSP-D-168).

A tenant administrator connects, tests, switches on, switches off and disconnects a provider or engine on the
Integrations page. Each one is a document in the tenant-region database's `integrations` collection:

* `kind` (`email` or `ai`) and `type` (one of `TYPES`), a name, and the type's **settings**: plain, non-secret values
  (a host, a From address, a region, a model), each checked against the type's fields;
* `secret_refs`: references to the credentials in the secret store (`tenancy.secrets`), bound to this tenant. The
  values are written to the store when the form is submitted and never read back for a page: pages, audit entries,
  logs, exports and configuration packages see only which credentials are set;
* `status` (`connected` or `disconnected`) and `active`: the email provider the tenant's survey email goes through
  (at most one; none means the platform's sender), or an AI engine prompts may choose;
* `last_test`, `last_failure`, `last_success_at`, `failures`: what the page shows about its health.

An email provider is switched on only after a successful test. An AI engine also needs the administrator's
processing approval (OI-06: the tenant's agreement with the engine's provider, and the region it processes in), and
reads at most the classes an external provider may (`ai.EXTERNAL_CLASSES`) through `services/prompts.run`.

Integrations live in each region's database, like the CRM connection (CSP-D-119): an administrator connects them in
the region they serve, and they are never copied between regions or tenants.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from pymongo.database import Database

from ..audit import audit
from ..db import new_id, utcnow
from ..log import get_logger
from ..security import CurrentUser, require
from ..tenancy import secrets
from . import ai

logger = get_logger("integrations")

OBJ = "tenant_integrations"
KINDS = {"email": "Email providers", "ai": "AI engines"}
AWS_REGIONS = ("us-east-1", "us-east-2", "us-west-2", "eu-west-1", "eu-central-1")


class Invalid(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(errors.values()))
        self.errors = errors


class NotFound(LookupError):
    pass


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    check: str  # name, host, port, email, https_url, aws_region, data_region, model, ident, access_key, api_version
    help: str = ""
    default: str = ""
    required: bool = True


@dataclass(frozen=True)
class IType:
    key: str
    kind: str
    label: str
    fields: tuple[Field, ...]
    secrets: tuple[tuple[str, str], ...]  # (field, label)
    note: str = ""


_FROM = Field("from_address", "From address", "email", "The address messages are sent from. Your provider must "
                                                        "allow it.")
_REGION = Field("processing_region", "Processes data in", "data_region",
                "The data region where the engine's provider processes requests. Only accounts held in this region "
                "are sent to it.")

TYPES: dict[str, IType] = {t.key: t for t in (
    IType("smtp", "email", "SMTP server",
          (Field("host", "Server host", "host", "For example smtp.office365.com. TLS (STARTTLS) is always used."),
           Field("port", "Port", "port", default="587"),
           Field("username", "User name", "name"), _FROM),
          (("password", "Password"),),
          "Any provider that accepts SMTP with STARTTLS and a login."),
    IType("ses", "email", "Amazon SES",
          (Field("aws_region", "AWS region", "aws_region", default="us-east-1"),
           Field("access_key_id", "Access key ID", "access_key", "An IAM user's key allowed ses:SendEmail and "
                                                                    "ses:GetAccount only."), _FROM),
          (("secret_access_key", "Secret access key"),),
          "Sends with SES API v2 in the region you choose."),
    IType("m365", "email", "Microsoft 365 (Graph)",
          (Field("directory_id", "Directory (tenant) ID", "ident"),
           Field("client_id", "Application (client) ID", "ident",
                 "An app registration with the Mail.Send application permission."), _FROM),
          (("client_secret", "Client secret"),),
          "Sends through Microsoft Graph as the From mailbox."),
    IType("sendgrid", "email", "SendGrid", (_FROM,), (("api_key", "API key"),),
          "Sends with the SendGrid v3 Mail Send API. The key needs the Mail Send scope."),
    IType("bedrock", "ai", "Amazon Bedrock",
          (Field("aws_region", "AWS region", "data_region",
                 "Bedrock runs in this region, so it processes only accounts held there."),
           Field("model", "Model ID", "model", "A Bedrock model or inference profile ID available in that region."),
           Field("access_key_id", "Access key ID", "access_key", "An IAM user's key allowed bedrock:InvokeModel "
                                                                    "for this model only.")),
          (("secret_access_key", "Secret access key"),),
          "Bedrock's Converse API in your AWS account."),
    IType("anthropic", "ai", "Anthropic API",
          (Field("model", "Model", "model", "For example claude-sonnet-5-5."), _REGION),
          (("api_key", "API key"),),
          "Claude through the Anthropic Messages API with your API key."),
    IType("azure_openai", "ai", "Azure OpenAI",
          (Field("endpoint", "Endpoint", "https_url", "https://<resource>.openai.azure.com"),
           Field("deployment", "Deployment name", "ident"),
           Field("api_version", "API version", "api_version", default="2024-10-21"), _REGION),
          (("api_key", "API key"),),
          "Your Azure OpenAI deployment's chat completions."),
    IType("openai_compatible", "ai", "OpenAI-compatible endpoint",
          (Field("base_url", "Base URL", "https_url", "The URL before /chat/completions, for example "
                                                      "https://models.example.com/v1"),
           Field("model", "Model", "model"), _REGION),
          (("api_key", "API key"),),
          "Any HTTPS service that speaks the OpenAI chat completions format, including self-hosted models."),
)}

_NAME = re.compile(r"^[^\x00-\x1f<>]{1,80}$")
_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}"
                   r"[A-Za-z0-9])?)+$")
_EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}$")
_IDENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_ACCESS_KEY = re.compile(r"^[A-Z0-9]{16,128}$")
_API_VERSION = re.compile(r"^\d{4}-\d{2}-\d{2}(-preview)?$")
_BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa")
_STATE: dict = {"http": None, "boto": None, "smtp": None, "check_dns": False}


def configure(settings) -> None:
    """Production resolves a tenant's host before each connection and refuses private addresses (CSP-D-166)."""
    _STATE["check_dns"] = bool(getattr(settings, "is_production", False))


def set_transports(http=None, boto=None, smtp=None) -> None:  # tests: no request ever leaves the test process
    _STATE.update(http=http, boto=boto, smtp=smtp)


# ---- checking what the form says ---------------------------------------------------------------------------------

def _public_host(host: str) -> bool:
    """A host a tenant may make the CSP connect to: a public name or address, never this machine, a private network
    or a cloud metadata address (no server-side request forgery)."""
    h = host.lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(h.strip("[]"))
    except ValueError:
        return bool(_HOST.match(h)) and h != "localhost" and not h.endswith(_BLOCKED_SUFFIXES)
    return ip.is_global


def check_resolves_public(host: str) -> None:
    """In production, every address the name resolves to must be public (checked again at each connection, so a
    name that later points inside the network is refused too)."""
    if not _STATE["check_dns"]:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        raise ConnectionError("The host name does not resolve") from None
    if not infos or any(not ipaddress.ip_address(i[4][0]).is_global for i in infos):
        raise ConnectionError("The host resolves to a private address")


def _check(f: Field, raw: str) -> tuple[object, str | None]:
    v = (raw or "").strip()
    if not v:
        return None, (f"{f.label} is required." if f.required else None)
    c = f.check
    if c == "name":
        return (v, None) if _NAME.match(v) else (None, f"{f.label}: up to 80 characters, no '<' or '>'.")
    if c == "host":
        return (v.lower(), None) if _public_host(v) else (None, f"{f.label}: a public host name, without "
                                                                "https:// or a port.")
    if c == "port":
        return (int(v), None) if v.isdigit() and int(v) in (25, 587, 2525) else \
            (None, f"{f.label}: 587, 25 or 2525 (STARTTLS ports).")
    if c == "email":
        return (v, None) if _EMAIL.match(v) and _public_host(v.split("@", 1)[1]) else \
            (None, f"{f.label}: one email address, such as surveys@example.com.")
    if c == "https_url":
        u = urlsplit(v)
        ok = (u.scheme == "https" and u.hostname and _public_host(u.hostname) and not u.username and not u.password
              and not u.query and not u.fragment and len(v) <= 300)
        return (v.rstrip("/"), None) if ok else (None, f"{f.label}: an https:// address of a public host, with no "
                                                       "user name, query or fragment.")
    if c == "aws_region":
        return (v, None) if v in AWS_REGIONS else (None, f"{f.label}: one of {', '.join(AWS_REGIONS)}.")
    if c == "data_region":
        return (v, None) if v in ai.REGIONS else (None, f"{f.label}: one of {', '.join(ai.REGIONS)}.")
    if c == "model":
        return (v, None) if _MODEL.match(v) else (None, f"{f.label}: letters, digits and . _ : / @ - only.")
    if c == "ident":
        return (v, None) if _IDENT.match(v) else (None, f"{f.label}: letters, digits, '.', '_' and '-' only.")
    if c == "access_key":
        return (v, None) if _ACCESS_KEY.match(v) else (None, f"{f.label}: capital letters and digits, as AWS "
                                                             "shows it.")
    if c == "api_version":
        return (v, None) if _API_VERSION.match(v) else (None, f"{f.label}: a date such as 2024-10-21.")
    raise AssertionError(c)


def parse(t: IType, form: dict, need_secrets: bool = True) -> tuple[dict, dict, dict]:
    """(settings, secret values, errors) from a submitted form."""
    errors: dict[str, str] = {}
    name, err = _check(Field("name", "Name", "name"), str(form.get("name") or ""))
    if err:
        errors["name"] = err
    settings = {}
    for f in t.fields:
        v, err = _check(f, str(form.get(f.key) or ""))
        if err:
            errors[f.key] = err
        elif v is not None:
            settings[f.key] = v
    values = {}
    for key, label in t.secrets:
        v = str(form.get(key) or "")
        if v.strip():
            if len(v) > 8000 or any(ch in v for ch in "\r\n\x00"):
                errors[key] = f"{label}: one line, at most 8,000 characters."
            else:
                values[key] = v.strip()
        elif need_secrets:
            errors[key] = f"{label} is required."
    return {"name": name, **settings}, values, errors


# ---- reading ------------------------------------------------------------------------------------------------------

def tenant_id(db: Database) -> str:
    tid = (db.meta.find_one({"_id": "tenant"}) or {}).get("tenant_id")
    if not tid:
        raise secrets.SecretError("This database belongs to no workspace")
    return tid


def get(db: Database, integration_id: str) -> dict:
    doc = db.integrations.find_one({"_id": integration_id})
    if doc is None:
        raise NotFound(integration_id)
    return doc


def listing(db: Database) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k in KINDS}
    for d in db.integrations.find({"status": "connected"}).sort("created_at", 1):
        out[d["kind"]].append(public(d))
    return out


def public(doc: dict) -> dict:
    """What a page may show: everything but the secret references, plus which credentials are set."""
    t = TYPES[doc["type"]]
    out = {k: v for k, v in doc.items() if k != "secret_refs"}
    out["type_label"] = t.label
    out["credentials"] = [{"key": k, "label": label, "set": bool((doc.get("secret_refs") or {}).get(k))}
                          for k, label in t.secrets]
    out["fields"] = [{"label": f.label, "value": (doc.get("settings") or {}).get(f.key)} for f in t.fields]
    out["health"] = health(doc)
    return out


def health(doc: dict) -> dict:
    """The status the page shows, with an icon and a word (never colour alone)."""
    if doc.get("status") != "connected":
        return {"word": "Disconnected", "icon": "–", "cls": "muted"}
    fail, ok_at = doc.get("last_failure"), doc.get("last_success_at")
    if fail and (not ok_at or fail["at"] >= ok_at):
        return {"word": "Failing", "icon": "!", "cls": "bad", "reason": fail.get("reason")}
    test = doc.get("last_test") or {}
    if not test:
        return {"word": "Not tested", "icon": "?", "cls": "warn"}
    if not test.get("ok"):
        return {"word": "Test failed", "icon": "!", "cls": "bad", "reason": test.get("reason")}
    return {"word": "Working", "icon": "✓", "cls": "good"}


def active_email(db: Database) -> dict | None:
    return db.integrations.find_one({"kind": "email", "status": "connected", "active": True})


def active_engines(db: Database) -> list[dict]:
    return list(db.integrations.find({"kind": "ai", "status": "connected", "active": True,
                                      "approved": {"$ne": None}}).sort("created_at", 1))


# ---- changing -----------------------------------------------------------------------------------------------------

def _guard(db: Database, user: CurrentUser) -> None:
    require(db, user, OBJ, "write")


def _audit(db: Database, user, action: str, doc: dict, **detail) -> None:
    audit(db, user, action, "integration", doc["_id"], detail={"kind": doc["kind"], "type": doc["type"], **detail})


def connect(db: Database, user: CurrentUser, type_key: str, form: dict) -> dict:
    _guard(db, user)
    t = TYPES.get(type_key)
    if t is None:
        raise Invalid({"type": "Choose a provider or engine type from the list."})
    settings, values, errors = parse(t, form)
    if errors:
        raise Invalid(errors)
    tid = tenant_id(db)
    now = utcnow()
    doc = {"_id": new_id("intg"), "kind": t.kind, "type": t.key, "name": settings.pop("name"), "settings": settings,
           "secret_refs": {}, "status": "connected", "active": False, "approved": None, "created_at": now,
           "created_by": user.id, "updated_at": now, "last_test": None, "last_failure": None,
           "last_success_at": None, "failures": 0}
    doc["secret_refs"] = {k: secrets.put(tid, doc["_id"], k, v) for k, v in values.items()}
    db.integrations.insert_one(doc)
    _audit(db, user, "integration_connected", doc)
    return doc


def replace_credentials(db: Database, user: CurrentUser, integration_id: str, form: dict) -> dict:
    _guard(db, user)
    doc = get(db, integration_id)
    if doc["status"] != "connected":
        raise Invalid({"status": "This connection is disconnected. Connect it again."})
    t = TYPES[doc["type"]]
    _, values, errors = parse(t, {**form, "name": doc["name"], **(doc.get("settings") or {})}, need_secrets=False)
    errors = {k: v for k, v in errors.items() if k in dict(t.secrets)}
    if not values and not errors:
        errors["credentials"] = "Enter the new credential."
    if errors:
        raise Invalid(errors)
    tid = tenant_id(db)
    refs = dict(doc.get("secret_refs") or {})
    for k, v in values.items():
        refs[k] = secrets.put(tid, doc["_id"], k, v)
    db.integrations.update_one({"_id": doc["_id"]}, {"$set": {"secret_refs": refs, "updated_at": utcnow(),
                                                              "last_test": None}})
    _audit(db, user, "integration_credentials_replaced", doc, fields=", ".join(sorted(values)))
    return get(db, integration_id)


def test(db: Database, user: CurrentUser, integration_id: str) -> dict:
    """Check the connection without sending anything real: an email provider logs in (or asks its account); an AI
    engine answers one request made of synthetic text only. Records and audits the outcome."""
    _guard(db, user)
    doc = get(db, integration_id)
    if doc["status"] != "connected":
        raise Invalid({"status": "This connection is disconnected."})
    from . import ai_engines, survey_mail
    try:
        if doc["kind"] == "email":
            build_email_sender(db, doc).check()
        else:
            ai_engines.build(db, doc).check()
        ok, reason = True, None
    except (survey_mail.DeliveryFailed, ai_engines.EngineError, TimeoutError, ai.InvalidOutput) as exc:
        ok, reason = False, _reason(exc)
    now = utcnow()
    db.integrations.update_one({"_id": doc["_id"]}, {"$set": {"last_test": {"at": now, "ok": ok, "reason": reason,
                                                                           "by": user.id}}})
    _audit(db, user, "integration_tested", doc, ok=ok)
    return {"ok": ok, "reason": reason}


def activate(db: Database, user: CurrentUser, integration_id: str) -> dict:
    """Email: make this the provider the tenant's survey email goes through (the others stop). AI: let prompts
    choose this engine. Needs a successful test, and for an engine its processing approval."""
    _guard(db, user)
    doc = get(db, integration_id)
    if doc["status"] != "connected":
        raise Invalid({"status": "This connection is disconnected."})
    if not (doc.get("last_test") or {}).get("ok"):
        raise Invalid({"test": "Test the connection successfully before switching it on."})
    if doc["kind"] == "ai" and not doc.get("approved"):
        raise Invalid({"approval": "Record the processing approval before switching the engine on."})
    if doc["kind"] == "email":
        db.integrations.update_many({"kind": "email", "_id": {"$ne": doc["_id"]}, "active": True},
                                    {"$set": {"active": False, "updated_at": utcnow()}})
    db.integrations.update_one({"_id": doc["_id"]}, {"$set": {"active": True, "updated_at": utcnow()}})
    _audit(db, user, "integration_activated", doc)
    return get(db, integration_id)


def deactivate(db: Database, user: CurrentUser, integration_id: str) -> dict:
    """Email: survey email goes back to the platform's sender. AI: prompts that chose the engine stop running
    (each capability ends `ai_off`) until it is switched on again."""
    _guard(db, user)
    doc = get(db, integration_id)
    db.integrations.update_one({"_id": doc["_id"]}, {"$set": {"active": False, "updated_at": utcnow()}})
    _audit(db, user, "integration_deactivated", doc)
    return get(db, integration_id)


def approve(db: Database, user: CurrentUser, integration_id: str, form: dict) -> dict:
    """Record the tenant's processing approval for an AI engine (OI-06): the administrator confirms the tenant's
    agreement with the engine's provider covers this use and that it processes in the stated region."""
    _guard(db, user)
    doc = get(db, integration_id)
    if doc["kind"] != "ai" or doc["status"] != "connected":
        raise Invalid({"approval": "Only a connected AI engine needs a processing approval."})
    if not form.get("confirm"):
        raise Invalid({"confirm": "Confirm the processing agreement and region to approve the engine."})
    region = (doc.get("settings") or {}).get("processing_region") or (doc.get("settings") or {}).get("aws_region")
    approval = {"by": user.id, "by_name": user.name, "at": utcnow(), "region": region,
                "classes": list(ai.EXTERNAL_CLASSES)}
    db.integrations.update_one({"_id": doc["_id"]}, {"$set": {"approved": approval, "updated_at": utcnow()}})
    _audit(db, user, "ai_engine_approved", doc, region=region)
    return get(db, integration_id)


def disconnect(db: Database, user: CurrentUser, integration_id: str) -> dict:
    """Switch it off and delete its credentials from the secret store. The record stays, for the audit trail and
    for the messages and AI requests that name it."""
    _guard(db, user)
    doc = get(db, integration_id)
    tid = tenant_id(db)
    for ref in (doc.get("secret_refs") or {}).values():
        try:
            secrets.delete(ref, tid)
        except secrets.SecretError:
            logger.warning("integration secret not deleted", extra={"event": "integration_secret_delete_failed",
                                                                     "object": doc["_id"]})
    db.integrations.update_one({"_id": doc["_id"]}, {"$set": {"status": "disconnected", "active": False,
                                                              "secret_refs": {}, "updated_at": utcnow()}})
    _audit(db, user, "integration_disconnected", doc)
    return get(db, integration_id)


# ---- using --------------------------------------------------------------------------------------------------------

def credentials(db: Database, doc: dict) -> dict[str, str]:
    """The integration's secret values, read for one connection only, for this tenant only."""
    tid = tenant_id(db)
    return {k: secrets.resolve(ref, tid) for k, ref in (doc.get("secret_refs") or {}).items()}


def build_email_sender(db: Database, doc: dict):
    from . import survey_mail as m
    s = doc.get("settings") or {}
    try:
        c = credentials(db, doc)
        if doc["type"] == "smtp":
            check_resolves_public(s["host"])
            kw = {"smtp_class": _STATE["smtp"]} if _STATE["smtp"] else {}
            out = m.SmtpSender(s["host"], int(s.get("port") or 587), s["username"], c["password"], s["from_address"],
                               **kw)
        elif doc["type"] == "ses":
            client = _STATE["boto"]("sesv2", s["aws_region"]) if _STATE["boto"] else None
            out = m.SesSender(s["aws_region"], s["access_key_id"], c["secret_access_key"], s["from_address"],
                              client=client)
        elif doc["type"] == "m365":
            out = m.GraphSender(s["directory_id"], s["client_id"], c["client_secret"], s["from_address"],
                                http=_STATE["http"])
        elif doc["type"] == "sendgrid":
            out = m.SendGridSender(c["api_key"], s["from_address"], http=_STATE["http"])
        else:
            raise m.DeliveryFailed("Unknown provider type")
    except (secrets.SecretError, KeyError):
        raise m.DeliveryFailed("The provider's credentials are not in the secret store") from None
    except ConnectionError as exc:
        raise m.DeliveryFailed(str(exc)) from None
    out.name = doc["type"]
    return out


def _reason(exc: Exception) -> str:
    """A short, safe reason: our own adapters' messages (which never hold credentials), else the error's type."""
    from . import ai_engines, survey_mail
    if isinstance(exc, (survey_mail.DeliveryFailed, ai_engines.EngineError, survey_mail.Rejected)):
        return str(exc)[:200]
    if isinstance(exc, TimeoutError):
        return "Timed out"
    if isinstance(exc, ai.InvalidOutput):
        return "The answer was not valid JSON"
    return type(exc).__name__


def record_outcome(db: Database, integration_id: str | None, ok: bool, exc: Exception | None = None) -> None:
    """After a send or a request: what the page shows as the integration's health."""
    if not integration_id:
        return
    now = utcnow()
    if ok:
        db.integrations.update_one({"_id": integration_id}, {"$set": {"last_success_at": now, "failures": 0}})
        return
    db.integrations.update_one({"_id": integration_id}, {
        "$set": {"last_failure": {"at": now, "reason": _reason(exc) if exc else "Failed"}}, "$inc": {"failures": 1}})
    logger.warning("tenant integration failed", extra={"event": "integration_failed", "object": integration_id,
                                                       "error": type(exc).__name__ if exc else None})
