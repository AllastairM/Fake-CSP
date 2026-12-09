"""The only code in the CSP allowed to talk to the CRM.

Every call says who it is made for, as an `Acting` identity:

* `ctx="user"`: the signed-in person, by their matched CRM user id and verified
  email. The CRM applies that user's own record scope and field redaction, so a
  CSM sees in the CSP exactly what they could see in the CRM, never more.
* `ctx="integration"`: the CSP's own integration user in the CRM, used only for
  background work such as matching CSP users to CRM users, sync and the three
  approved writes. It never serves a page a person is looking at.

Two implementations share one interface (contract: `contracts/crm-api/openapi.yaml`,
rules: `docs/phase-1/CRM_API_CONTRACT.md`):

* `FakeCrmClient` serves a bundled synthetic fixture and imitates the CRM's
  read rules. Used in development, tests and demos until the CRM service API
  exists (guide Phase 3).
* `HttpCrmClient` will call the CRM with a service key and a signed acting-user
  assertion. It is a stub until guide Phase 3.

Shapes returned are the contract's schemas (plain dicts).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

# CRM data classes the CSP must never receive or store. The contract excludes them;
# the clients also strip these keys defensively.
RESTRICTED_FIELDS = frozenset({"phi_notes", "content", "engineering_notes", "call_content", "quota_usd",
                               "contains_phi"})

INTEGRATION_USER_ID = "usr_csp_integration"


@dataclass(frozen=True)
class Acting:
    """Who a CRM call is made for. Becomes the signed assertion's sub, email and ctx claims."""
    crm_user_id: str
    email: str
    ctx: str = "user"  # "user" | "integration"
    csp_user_id: str | None = None  # the person behind an integration call, for the CRM's audit (act claim)

    def __post_init__(self):
        if self.ctx not in {"user", "integration"}:
            raise ValueError("ctx must be 'user' or 'integration'")


def integration(on_behalf_of: str | None = None) -> Acting:
    """The CSP integration user. Background work only."""
    return Acting(INTEGRATION_USER_ID, "csp-integration@example.com", "integration", on_behalf_of)


class CrmError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class CrmUnavailable(CrmError):
    """The CRM cannot be reached or the API is not built yet."""


class CrmNotLinked(CrmError):
    """The signed-in CSP user has no CRM identity, so nothing can be read on their behalf."""


class CrmForbidden(CrmError):
    """The CRM refused the call (unknown or inactive acting user, or an action the user may not take)."""


class CrmNotFound(CrmError, LookupError):
    """No such record, or one the acting user may not see (the contract does not distinguish them)."""


class CrmClient(Protocol):
    mode: str

    def status(self) -> dict: ...

    def get_meta(self) -> dict: ...

    def get_access(self, acting: Acting | None) -> dict: ...

    def list_accounts(self, acting: Acting | None, q: str = "", cursor: str | None = None,
                      limit: int = 50, updated_since: str | None = None) -> dict: ...

    def get_account(self, acting: Acting | None, account_id: str) -> dict: ...

    def list_contacts(self, acting: Acting | None, account_id: str) -> list[dict]: ...

    def list_renewals(self, acting: Acting | None, account_id: str) -> list[dict]: ...

    def list_subscriptions(self, acting: Acting | None, account_id: str) -> list[dict]: ...

    def get_usage(self, acting: Acting | None, account_id: str) -> dict | None: ...

    def list_users(self, acting: Acting) -> list[dict]: ...


def scrub(doc: dict) -> dict:
    """Drop restricted CRM fields (defence in depth; the contract never includes them)."""
    return {k: v for k, v in doc.items() if k not in RESTRICTED_FIELDS}


def make_client(settings) -> CrmClient:
    if settings.crm_mode == "http":
        from .http import HttpCrmClient
        return HttpCrmClient(settings.crm_base_url, settings.crm_service_key, settings.crm_assertion_key)
    from .fake import FakeCrmClient
    return FakeCrmClient()


__all__ = ["INTEGRATION_USER_ID", "RESTRICTED_FIELDS", "Acting", "CrmClient", "CrmError", "CrmForbidden",
           "CrmNotFound", "CrmNotLinked", "CrmUnavailable", "integration", "make_client", "scrub"]
