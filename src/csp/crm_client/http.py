"""HTTP client for the CRM service API (contracts/crm-api/openapi.yaml).

Stub until guide Phase 3, when Fake-CRM gains the service API. Every data call
raises `CrmUnavailable`. Phase 3 implements the calls with `httpx`, sending on
each request (docs/phase-1/CRM_API_CONTRACT.md section 2):

* `Authorization: Bearer <CRM_SERVICE_KEY>`: identifies the CSP integration.
* `X-CSP-Assertion: <JWT>`: an EdDSA-signed, single-use, 60-second assertion
  naming the acting CRM user (`sub`, `email`, `ctx`, optional `act`), bound to
  the request's method and path. Signed with `CRM_ASSERTION_PRIVATE_KEY`.

No plain user-id header is ever sent (PRD 14.3). The key and private key are
never logged, rendered or written to the audit log.
"""
from __future__ import annotations

from . import CrmUnavailable

NOT_BUILT = "The CRM service API is not available yet (guide Phase 3)."


class HttpCrmClient:
    mode = "http"

    def __init__(self, base_url: str | None, service_key: str | None, assertion_key: str | None):
        self.base_url = base_url
        self._service_key = service_key
        self._assertion_key = assertion_key

    def status(self) -> dict:
        return {"ok": False, "mode": self.mode, "detail": NOT_BUILT, "base_url": self.base_url}

    def _unavailable(self, *_args, **_kwargs):
        raise CrmUnavailable(NOT_BUILT)

    get_meta = get_access = list_accounts = get_account = list_contacts = _unavailable
    list_renewals = list_subscriptions = get_usage = list_users = _unavailable
