"""The only code in the CSP allowed to talk to the CRM.

Every call names the CRM user it is made for (`acting_crm_user_id`). The CRM
applies its own record scope and field redaction for that user, so a CSM sees
in the CSP exactly what they could see in the CRM, and never more.

Two implementations share one interface:

* `FakeCrmClient` serves a bundled synthetic fixture and imitates the CRM's
  read rules. Used in development, tests and demos until the CRM service API
  exists (phase 2).
* `HttpCrmClient` will call the CRM service API described in
  `contracts/crm-api/openapi.yaml`. It is a stub in phase 1.

The shapes returned are the contract's schemas (plain dicts).
"""
from __future__ import annotations

from typing import Protocol

# CRM data classes the CSP must never receive or store (Phase 0, risk R3).
# The clients strip these keys even if the CRM were to send them.
RESTRICTED_FIELDS = frozenset({"phi_notes", "content", "engineering_notes", "call_content", "quota_usd"})


class CrmError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class CrmUnavailable(CrmError):
    """The CRM cannot be reached or the API is not built yet."""


class CrmNotLinked(CrmError):
    """The signed-in CSP user has no CRM identity, so nothing can be read on their behalf."""


class CrmForbidden(CrmError):
    """The CRM refused: the acting user may not see this record."""


class CrmNotFound(CrmError, LookupError):
    """The CRM has no such record."""


class CrmClient(Protocol):
    mode: str

    def status(self) -> dict: ...

    def list_accounts(self, acting_crm_user_id: str | None, q: str = "", cursor: str | None = None,
                      limit: int = 50, updated_since: str | None = None) -> dict: ...

    def get_account(self, acting_crm_user_id: str | None, account_id: str) -> dict: ...

    def list_contacts(self, acting_crm_user_id: str | None, account_id: str) -> list[dict]: ...

    def list_renewals(self, acting_crm_user_id: str | None, account_id: str) -> list[dict]: ...

    def list_subscriptions(self, acting_crm_user_id: str | None, account_id: str) -> list[dict]: ...

    def list_users(self, acting_crm_user_id: str | None) -> list[dict]: ...


def scrub(doc: dict) -> dict:
    """Drop restricted CRM fields (defence in depth; the contract never includes them)."""
    return {k: v for k, v in doc.items() if k not in RESTRICTED_FIELDS}


def make_client(settings) -> CrmClient:
    if settings.crm_mode == "http":
        from .http import HttpCrmClient
        return HttpCrmClient(settings.crm_base_url, settings.crm_service_token)
    from .fake import FakeCrmClient
    return FakeCrmClient()


__all__ = ["RESTRICTED_FIELDS", "CrmClient", "CrmError", "CrmForbidden", "CrmNotFound", "CrmNotLinked",
           "CrmUnavailable", "make_client", "scrub"]
