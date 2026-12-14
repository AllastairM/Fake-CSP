"""Receiver for signed CRM change events: `POST /integrations/crm/events`
(docs/phase-1/WEBHOOK_EVENT_CONTRACTS.md; schema in contracts/events/).

Checks, in the contract's order:

1. body at most 64 KB and valid JSON, else 400
2. `X-CRM-Timestamp` within 5 minutes of now, else 401
3. `X-CRM-Signature`: `v1=` HMAC-SHA256 of "{timestamp}.{raw body}" with the current or the
   previous secret, compared in constant time, else 401
4. `X-CRM-Event-Id` equals the body's `id`, else 400
5. the body matches the event schema, else 422 (recorded in `event_rejections`, without the body)
6. an event already in the inbox: 200 `{"duplicate": true}`
7. otherwise stored in `event_inbox` (unique on the event id) and 202

Nothing is processed here: the inbox worker does that, so a slow CRM read never holds
up the CRM's delivery and nothing is lost if the CSP restarts mid-way.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from datetime import timedelta

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from .. import log, residency
from ..crm_client.contract import event_problems
from ..db import new_id, utcnow

MAX_BODY = 64 * 1024
TOLERANCE_S = 300
REJECTION_TTL = timedelta(days=30)
logger = log.get_logger("crm_events")


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return "v1=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def _signature_ok(settings, timestamp: str, body: bytes, header: str) -> bool:
    supplied = [v.strip() for v in header.split(",") if v.strip()]
    secrets = [s for s in (settings.crm_event_secret, settings.crm_event_secret_previous) if s]
    ok = False
    for secret in secrets:
        expected = sign(secret, timestamp, body)
        for value in supplied:
            ok |= hmac.compare_digest(value, expected)
    return ok


def receive(db: Database, settings, headers: Mapping[str, str], body: bytes,
            now: float | None = None) -> tuple[int, dict]:
    now = time.time() if now is None else now
    if not settings.crm_event_secret:
        return 503, {"detail": "Event receiver is not configured"}
    if len(body) > MAX_BODY:
        return 400, {"detail": "Body larger than 64 KB"}
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return 400, {"detail": "Body is not valid JSON"}
    timestamp = headers.get("x-crm-timestamp", "")
    if not timestamp.isdigit() or abs(now - int(timestamp)) > TOLERANCE_S:
        return 401, {"detail": "Timestamp missing or outside the 5-minute window"}
    if not _signature_ok(settings, timestamp, body, headers.get("x-crm-signature", "")):
        logger.warning("crm_event_bad_signature", extra={"event_id": headers.get("x-crm-event-id", "")[:40]})
        return 401, {"detail": "Signature does not match"}
    event_id = headers.get("x-crm-event-id", "")
    if not isinstance(payload, dict) or payload.get("id") != event_id:
        return 400, {"detail": "X-CRM-Event-Id does not match the body"}
    problems = event_problems(payload)
    received = utcnow()
    if problems:
        db.event_rejections.insert_one({"_id": new_id("rej"), "event_id": event_id[:64], "problems": problems,
                                        "received_at": received, "expires_at": received + REJECTION_TTL})
        logger.warning("crm_event_rejected", extra={"event_id": event_id[:40], "problems": problems[:3]})
        return 422, {"detail": "Event does not match the schema", "errors": problems}
    if residency.cell() and payload.get("data_region") and payload["data_region"] != residency.cell():
        logger.info("crm_event_other_region", extra={"event_id": event_id[:40], "region": payload["data_region"]})
        return 200, {"ignored": "other_region"}  # guide Phase 10: never stored in this cell
    record = payload["record"]
    doc = {"_id": payload["id"], "type": payload["type"], "record": record, "account_id": record.get("account_id"),
           "data_region": payload.get("data_region"), "occurred_at": payload["occurred_at"],
           "changed_fields": payload.get("changed_fields") or [], "synthetic": bool(payload.get("synthetic")),
           "received_at": received, "status": "received", "attempts": 0, "next_attempt_at": received,
           "lease_owner": None, "lease_expires_at": None, "last_error": None, "expires_at": None}
    try:
        db.event_inbox.insert_one(doc)
    except DuplicateKeyError:
        return 200, {"duplicate": True}
    return 202, {"accepted": True, "id": payload["id"]}
