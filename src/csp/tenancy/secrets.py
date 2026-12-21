"""Secret references and the secret store (V2 architecture §5.1, §10; CSP-D-119, CSP-D-164).

Tenant records, CRM connection settings and tenant integrations hold a *reference* to a secret, never its value.
A reference is `<scheme>:<name>`:

* `env:NAME` reads the environment variable NAME. Operators set these; development and the single-company
  deployment keep their existing variables (`CRM_SERVICE_KEY`, `CRM_EVENT_SECRET`, ...) and refer to them this way.
* `aws-sm:fake-csp/t/<tenant id>/<owner id>/<field>` is a tenant's secret in AWS Secrets Manager, written when a
  tenant administrator connects an email provider or AI engine (V2 Phase 8).
* `aws-sm:fake-csp/platform/<name>` is a platform secret in AWS Secrets Manager (the Gmail sender's app password).
* `mem:t/<tenant id>/<owner id>/<field>` is the same as a tenant `aws-sm:` secret, kept in this process's memory.
  Development and tests only: it is refused in production, and it is gone when the process stops.

**Binding.** A tenant secret names its tenant, and `resolve` returns it only to code acting for that tenant
(`tenant_id`), so one tenant's provider credentials can never be read for another tenant, even when a reference is
copied between databases. Platform secrets are returned only outside any tenant (`tenant_id=None`).

Any other scheme is refused, so a reference can never silently resolve to nothing. Errors never echo a reference
or a value: a pasted secret must not reach a page, a log or the audit trail.
"""
from __future__ import annotations

import os
import re
import threading
from typing import Protocol

_ENV = re.compile(r"^env:([A-Z][A-Z0-9_]{0,99})$")
_ID = r"[A-Za-z0-9_-]{1,64}"
_TENANT = re.compile(rf"^(aws-sm|mem):(?:fake-csp/)?t/({_ID})/({_ID})/({_ID})$")
_PLATFORM = re.compile(rf"^aws-sm:fake-csp/platform/({_ID})$")
PREFIX = "fake-csp"
STORES = ("memory", "aws-sm")


class SecretError(RuntimeError):
    pass


def valid_ref(ref: str | None) -> bool:
    return bool(ref and (_ENV.match(ref) or _TENANT.match(ref) or _PLATFORM.match(ref)))


def valid_env_ref(ref: str | None) -> bool:
    return bool(ref and _ENV.match(ref))


def tenant_of_ref(ref: str | None) -> str | None:
    m = _TENANT.match(ref or "")
    return m.group(2) if m else None


# ---- stores -----------------------------------------------------------------------------------------------------

class Store(Protocol):
    scheme: str

    def put(self, name: str, value: str, tenant_id: str | None) -> None: ...
    def get(self, name: str) -> str | None: ...
    def delete(self, name: str) -> None: ...


class MemoryStore:
    """Development and tests. Values live only in this process."""
    scheme = "mem"

    def __init__(self):
        self._values: dict[str, str] = {}
        self._lock = threading.Lock()

    def put(self, name: str, value: str, tenant_id: str | None) -> None:
        with self._lock:
            self._values[name] = value

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def delete(self, name: str) -> None:
        with self._lock:
            self._values.pop(name, None)

    def names(self) -> list[str]:  # tests
        return sorted(self._values)


class AwsSecretsManagerStore:
    """AWS Secrets Manager in the cell's own region. One secret per credential field, tagged with its tenant, so
    an IAM policy can limit the application to `fake-csp/*` and a review can list a tenant's secrets."""
    scheme = "aws-sm"

    def __init__(self, region: str, client=None):
        if client is None:
            import boto3
            client = boto3.client("secretsmanager", region_name=region)
        self.region, self._client = region, client

    def put(self, name: str, value: str, tenant_id: str | None) -> None:
        sm = self._client
        try:
            sm.put_secret_value(SecretId=name, SecretString=value)
        except sm.exceptions.ResourceNotFoundException:
            tags = [{"Key": "app", "Value": PREFIX}] + ([{"Key": "tenant", "Value": tenant_id}] if tenant_id else [])
            sm.create_secret(Name=name, SecretString=value, Tags=tags,
                             Description="Fake-CSP tenant integration credential")

    def get(self, name: str) -> str | None:
        sm = self._client
        try:
            return sm.get_secret_value(SecretId=name).get("SecretString")
        except sm.exceptions.ResourceNotFoundException:
            return None

    def delete(self, name: str) -> None:
        sm = self._client
        try:
            sm.delete_secret(SecretId=name, RecoveryWindowInDays=7)
        except sm.exceptions.ResourceNotFoundException:
            return


_STATE: dict = {"store": MemoryStore(), "production": False}


def configure(settings) -> None:
    """Called at start-up by the web app and the worker (`SECRET_STORE`)."""
    kind = getattr(settings, "credential_store", "memory") or "memory"
    if kind == "aws-sm":
        _STATE["store"] = AwsSecretsManagerStore(settings.credential_store_region or settings.aws_region)
    elif not isinstance(_STATE["store"], MemoryStore):
        _STATE["store"] = MemoryStore()
    _STATE["production"] = bool(getattr(settings, "is_production", False))


def store() -> Store:
    return _STATE["store"]


def set_store(s: Store) -> None:  # tests
    _STATE["store"] = s


def kind() -> str:
    return "AWS Secrets Manager" if store().scheme == "aws-sm" else "In-process memory (development only)"


# ---- tenant secrets ---------------------------------------------------------------------------------------------

def _name(tenant_id: str, owner_id: str, field: str) -> str:
    for part in (tenant_id, owner_id, field):
        if not re.fullmatch(_ID, part or ""):
            raise SecretError("Secret names use letters, digits, '-' and '_' only")
    return f"{PREFIX}/t/{tenant_id}/{owner_id}/{field}"


def put(tenant_id: str, owner_id: str, field: str, value: str) -> str:
    """Store a tenant's secret and return its reference. The value is never returned again."""
    if not value or not isinstance(value, str):
        raise SecretError("A secret cannot be empty")
    if len(value) > 8000:
        raise SecretError("A secret is at most 8,000 characters")
    s = store()
    name = _name(tenant_id, owner_id, field)
    s.put(name, value, tenant_id)
    return f"aws-sm:{name}" if s.scheme == "aws-sm" else f"mem:{name.removeprefix(PREFIX + '/')}"


def delete(ref: str | None, tenant_id: str) -> None:
    """Remove a tenant's secret (AWS keeps it recoverable for 7 days). Only the owning tenant may."""
    m = _TENANT.match(ref or "")
    if not m:
        return
    if m.group(2) != tenant_id:
        raise SecretError("This secret belongs to another workspace")
    s = store()
    if s.scheme == m.group(1):
        s.delete(f"{PREFIX}/t/{m.group(2)}/{m.group(3)}/{m.group(4)}")


def resolve(ref: str | None, tenant_id: str | None = None) -> str | None:
    """The secret a reference names, or None for no reference. Unknown schemes, missing values and secrets of
    another tenant raise."""
    if not ref:
        return None
    m = _ENV.match(ref)
    if m:
        value = os.environ.get(m.group(1))
        if not value:
            raise SecretError(f"Secret {m.group(1)} is not set")
        return value
    t = _TENANT.match(ref)
    p = _PLATFORM.match(ref)
    if not (t or p):
        raise SecretError("Unsupported secret reference")  # never echo the reference: it may be a pasted secret
    if t:
        if not tenant_id or t.group(2) != tenant_id:
            raise SecretError("This secret belongs to another workspace")
        if t.group(1) == "mem" and _STATE["production"]:
            raise SecretError("In-memory secrets are not used in production")
        name = f"{PREFIX}/t/{t.group(2)}/{t.group(3)}/{t.group(4)}"
    else:
        if tenant_id:
            raise SecretError("Platform secrets are not read for a workspace")
        name = f"{PREFIX}/platform/{p.group(1)}"
    s = store()
    scheme = (t or p).group(1)
    if s.scheme != scheme:
        raise SecretError("The secret store that holds this secret is not configured")
    value = s.get(name)
    if not value:
        raise SecretError("The secret is not in the secret store")
    return value
