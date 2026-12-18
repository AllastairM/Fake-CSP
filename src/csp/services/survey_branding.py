"""Tenant survey branding and the survey email sender model (V2 Phase 6; PRD §5.4; D-09; CSP-D-147).

Branding is one tenant-wide configuration, `survey_branding`, on the shared lifecycle (draft, validate, test,
publish, roll back, fan-out to every region). It holds plain data only:

* the organisation name respondents see, an accent theme from a fixed palette (the pages' Content-Security-Policy
  forbids inline styles, so a theme is a stylesheet class, never a colour value), a footer and a privacy-notice link;
* the default introduction and completion message, used when a survey leaves its own empty;
* for email: the sender name and a reply-to address.

**Sender model (D-09).** Survey email always leaves through the one platform sender (`survey_mail`, the outbox
until a provider is approved). A tenant never configures a mail server or a From address: its messages carry the
platform's From address with the tenant's sender name as the display name, and its reply-to address, so replies
reach the tenant without the platform sending as the tenant's domain. Per-tenant providers are not built; one would
be added only on demand, with its own approval.

Each response records the branding version it was shown with (`branding_version`), like the survey version.
"""
from __future__ import annotations

import copy
import re

from pymongo.database import Database

from . import sensitive

CONFIG_KEY = "survey_branding"
THEMES = {"default": "Platform default", "ocean": "Ocean blue", "forest": "Forest green", "plum": "Plum",
          "slate": "Slate", "sunset": "Sunset orange"}
DEFAULTS = {"display_name": "", "theme": "default", "footer": "", "privacy_url": "", "intro": "",
            "thanks": "Thank you for your feedback.", "sender_name": "", "reply_to": ""}
FIELDS = (("display_name", "Organisation name shown"), ("theme", "Accent theme"), ("footer", "Footer"),
          ("privacy_url", "Privacy notice link"), ("intro", "Default introduction"),
          ("thanks", "Default thank-you message"), ("sender_name", "Email sender name"),
          ("reply_to", "Reply-to address"))
LIMITS = {"display_name": 80, "footer": 300, "privacy_url": 300, "intro": 1000, "thanks": 500, "sender_name": 80,
          "reply_to": 200}
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,180}\.[A-Za-z]{2,24}$")
_URL = re.compile(r"^https://[A-Za-z0-9.-]+(?::\d{2,5})?(?:/[^\s<>\"']*)?$")
_HEADER_UNSAFE = re.compile(r"[\r\n<>\"]")


def defaults() -> dict:
    return copy.deepcopy(DEFAULTS)


def from_form(form: dict) -> dict:
    return {k: str(form.get(k) or "").strip() for k in DEFAULTS}


def validate(p: dict) -> tuple[list[dict], list[dict]]:
    errors: list[dict] = []
    warnings: list[dict] = []
    unknown = sorted(set(p) - set(DEFAULTS))
    if unknown:
        errors.append({"field": "", "message": "Unknown settings: " + ", ".join(unknown)})
    for k, limit in LIMITS.items():
        v = p.get(k, "")
        if not isinstance(v, str):
            errors.append({"field": k, "message": "Must be text."})
            continue
        if len(v) > limit:
            errors.append({"field": k, "message": f"Keep it to {limit} characters."})
        found = sensitive.scan(v) if k not in ("reply_to", "privacy_url") else []
        if found:
            errors.append({"field": k, "message": "Looks like it contains " +
                           ", ".join(sensitive.LABELS[c] for c in found) + "."})
    if p.get("theme") not in THEMES:
        errors.append({"field": "theme", "message": "Choose one of the approved themes."})
    if p.get("privacy_url") and not _URL.match(p["privacy_url"]):
        errors.append({"field": "privacy_url", "message": "Give an https:// address."})
    if p.get("reply_to") and not _EMAIL.match(p["reply_to"]):
        errors.append({"field": "reply_to", "message": "Give one email address."})
    for k in ("display_name", "sender_name"):
        if _HEADER_UNSAFE.search(str(p.get(k) or "")):
            errors.append({"field": k, "message": "Leave out line breaks, quotes and angle brackets."})
    if not p.get("display_name"):
        warnings.append({"field": "display_name", "message": "No organisation name: respondents see only the "
                                                             "survey's own name."})
    if not p.get("reply_to"):
        warnings.append({"field": "reply_to", "message": "No reply-to address: replies go to the platform "
                                                         "sender, which does not read them."})
    return errors, warnings


def preview(db: Database, draft: dict, active: dict | None, grant) -> dict:
    a = active or DEFAULTS

    def sender(p: dict) -> str:
        return identity(p)["from_name"] or "Platform default"

    return {"figures": [
        {"label": "Respondents see", "active": a.get("display_name") or "Survey name only",
         "draft": draft.get("display_name") or "Survey name only"},
        {"label": "Theme", "active": THEMES.get(a.get("theme"), "?"), "draft": THEMES.get(draft.get("theme"), "?")},
        {"label": "Email from", "active": sender(a), "draft": sender(draft)},
        {"label": "Replies go to", "active": a.get("reply_to") or "Nobody (platform sender)",
         "draft": draft.get("reply_to") or "Nobody (platform sender)"}]}


def active(db: Database) -> tuple[dict, dict | None]:
    """(payload, version) in force in this database."""
    from ..config_studio import lifecycle
    cur = lifecycle.active(db, CONFIG_KEY)
    return {**DEFAULTS, **(cur.get("payload") or {})}, cur.get("version")


def identity(p: dict) -> dict:
    """The sender identity for a tenant's survey email (D-09): display name and reply-to only."""
    return {"from_name": (p.get("sender_name") or p.get("display_name") or "").strip(),
            "reply_to": (p.get("reply_to") or "").strip()}


def for_page(db: Database) -> dict:
    p, v = active(db)
    return {**p, "theme_class": f"theme-{p['theme']}" if p.get("theme") in THEMES else "theme-default",
            "version_id": (v or {}).get("_id"), "number": (v or {}).get("number")}


def _register() -> None:
    from ..config_studio import registry
    registry.register(registry.ConfigType(
        key=CONFIG_KEY, title="Survey branding", permission="survey_template", schema_version=1, fields=FIELDS,
        defaults=defaults, from_form=from_form, validate=validate, preview=preview, page="/surveys?view=branding"))


_register()
