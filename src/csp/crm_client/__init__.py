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
* `HttpCrmClient` calls the CRM service API with a service key and a signed
  acting-user assertion (guide Phase 3), and validates every response against
  the contract.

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
    act_crm_user_id: str | None = None  # that person's CRM user id, when they have one

    def __post_init__(self):
        if self.ctx not in {"user", "integration"}:
            raise ValueError("ctx must be 'user' or 'integration'")


def integration(on_behalf_of: str | None = None, crm_user_id: str | None = None) -> Acting:
    """The CSP integration user. Background work only; `on_behalf_of` names the CSP user
    whose action caused the call, recorded by the CRM as `act`."""
    return Acting(INTEGRATION_USER_ID, "csp-integration@example.com", "integration", on_behalf_of, crm_user_id)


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


class CrmConflict(CrmError):
    """409: a newer version is stored, the Idempotency-Key was reused with another body, or the
    CRM still owns the capability. `code` says which; `current_version` is set for version conflicts."""

    def __init__(self, message: str, code: str = "conflict", current_version: int | None = None):
        super().__init__(message)
        self.code, self.current_version = code, current_version


class CrmRejected(CrmError):
    """400 or 422: the CRM rejected the request itself. Retrying the same request will not help."""

    def __init__(self, message: str, errors: list[str] | None = None, code: str = "validation_failed"):
        super().__init__(message)
        self.errors, self.code = errors or [], code


class CrmCursorExpired(CrmError):
    """410: a sync cursor is older than 24 hours; restart from the watermark."""


class CrmContractError(CrmUnavailable):
    """The CRM answered with a shape the contract does not allow. Treated as unavailable."""


SYNC_OBJECTS = ("account", "hierarchy_edge", "contact", "product", "contract", "subscription", "renewal",
                "arr_movement", "opportunity", "usage_summary", "support_summary", "onboarding_project", "user")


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

    # ---- guide Phase 3 ----------------------------------------------------------------
    def list_hierarchy(self, acting: Acting | None, account_id: str) -> list[dict]: ...

    def list_contracts(self, acting: Acting | None, account_id: str) -> list[dict]: ...

    def list_arr_movements(self, acting: Acting | None, account_id: str, start: str | None = None,
                           end: str | None = None) -> list[dict]: ...

    def get_support_summary(self, acting: Acting | None, account_id: str) -> dict: ...

    def list_onboarding(self, acting: Acting | None, account_id: str) -> list[dict]: ...

    def list_products(self, acting: Acting | None) -> list[dict]: ...

    # `region` (contract 1.4.0, CSP-D-125): only that data region's records; None means every region.
    # `account_types` (contract 1.6.0, CSP-D-180): only those account types' accounts, with their sites, and their
    # records; None means every type. A cursor is bound to the filter it was issued for.
    def sync_page(self, acting: Acting, obj: str, updated_since: str | None = None, cursor: str | None = None,
                  ids: list[str] | None = None, limit: int = 200, region: str | None = None,
                  account_types: tuple[str, ...] | None = None) -> dict: ...

    def sync_ids(self, acting: Acting, obj: str, cursor: str | None = None, limit: int = 1000,
                 region: str | None = None, account_types: tuple[str, ...] | None = None) -> dict: ...

    def put_csm_assignment(self, acting: Acting, account_id: str, body: dict, idempotency_key: str) -> dict: ...

    def put_health_summary(self, acting: Acting, account_id: str, body: dict, idempotency_key: str) -> dict: ...

    def create_expansion(self, acting: Acting, body: dict) -> dict: ...

    # Contract 1.5.0 (V2 Phase 10, CSP-D-173): the survey result projection, the fourth write, and its
    # reconciliation read. `record_id` is the survey id (`srv_`) or the result id (`sdi_` invitation, `srr_` response).
    def put_survey(self, acting: Acting, survey_id: str, body: dict, idempotency_key: str) -> dict: ...

    def put_survey_result(self, acting: Acting, result_id: str, body: dict, idempotency_key: str) -> dict: ...

    def survey_versions(self, acting: Acting, obj: str, after: str | None = None, limit: int = 500) -> dict: ...


def scrub(doc: dict) -> dict:
    """Drop restricted CRM fields (defence in depth; the contract never includes them)."""
    return {k: v for k, v in doc.items() if k not in RESTRICTED_FIELDS}


def make_client(settings) -> CrmClient:
    if settings.crm_mode == "http":
        from .http import HttpCrmClient
        return HttpCrmClient(settings.crm_base_url, settings.crm_service_key, settings.crm_assertion_key,
                             kid=settings.crm_assertion_kid)
    from .fake import FakeCrmClient
    return FakeCrmClient()


__all__ = ["INTEGRATION_USER_ID", "RESTRICTED_FIELDS", "SYNC_OBJECTS", "Acting", "CrmClient", "CrmConflict",
           "CrmContractError", "CrmCursorExpired", "CrmError", "CrmForbidden", "CrmNotFound", "CrmNotLinked",
           "CrmRejected", "CrmUnavailable", "integration", "make_client", "scrub"]
