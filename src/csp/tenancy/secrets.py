"""Secret references (V2 architecture §5.1, §10).

Tenant records and CRM connection settings hold a *reference* to a secret, never its value. A reference is
`<scheme>:<name>`. Phase 1 supports one scheme:

* `env:NAME` reads the environment variable NAME. Development and the single-company deployment keep their
  existing variables (`CRM_SERVICE_KEY`, `CRM_EVENT_SECRET`, ...) and refer to them this way.

A secrets-manager scheme (for example `aws-sm:<arn>`) is added when a deployment needs it; until then any other
scheme is refused, so a reference can never silently resolve to nothing.
"""
from __future__ import annotations

import os
import re

_REF = re.compile(r"^(env):([A-Z][A-Z0-9_]{0,99})$")


class SecretError(RuntimeError):
    pass


def valid_ref(ref: str | None) -> bool:
    return bool(ref and _REF.match(ref))


def resolve(ref: str | None) -> str | None:
    """The secret a reference names, or None for no reference. Unknown schemes and missing values raise."""
    if not ref:
        return None
    m = _REF.match(ref)
    if not m:
        raise SecretError("Unsupported secret reference")  # never echo the reference: it may be pasted secret
    value = os.environ.get(m.group(2))
    if not value:
        raise SecretError(f"Secret {m.group(2)} is not set")
    return value
