"""Structured logging: one JSON object per line, with the request id.

Logs hold ids, actions, outcomes and timings only. Never request or response
bodies, record content, cookies, tokens, assertions or keys
(docs/phase-1/SECURITY_AND_DATA_BOUNDARIES.md section 2).
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import sys
from contextvars import ContextVar
from datetime import datetime, timezone

REQUEST_ID: ContextVar[str | None] = ContextVar("csp_request_id", default=None)
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
# Extra keys allowed onto a log line; anything else passed as `extra` is dropped.
ALLOWED_FIELDS = ("method", "path", "status", "duration_ms", "user_id", "event", "crm_mode", "env", "error",
                  "code", "schema", "problems", "object", "run_id", "count", "event_id",
                  # guide Phase 10: operational metrics (counts and ages only) and residency
                  "detail", "region", "inbox_backlog", "inbox_oldest_minutes", "dead_letters", "outbox_failed",
                  "work_queued", "dead_work_items", "open_alerts", "survey_bounces_24h",
                  # V2 architecture §16: the opaque tenant id is a correlation field, never a name
                  "tenant_id")


def new_request_id(incoming: str | None = None) -> str:
    """Reuse a well-formed incoming X-Request-Id, otherwise make one."""
    if incoming and _VALID_ID.match(incoming):
        return incoming
    return secrets.token_hex(8)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": REQUEST_ID.get(),
        }
        for key in ALLOWED_FIELDS:
            if hasattr(record, key):
                line[key] = getattr(record, key)
        if record.exc_info:
            line["error"] = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
        return json.dumps(line, default=str)


def configure(level: str = "INFO") -> None:
    root = logging.getLogger("csp")
    root.setLevel(level)
    if not any(isinstance(h.formatter, JsonFormatter) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
    root.propagate = False


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"csp.{name}")
