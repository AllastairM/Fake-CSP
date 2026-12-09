"""HTTP client for the CRM service API (contracts/crm-api/openapi.yaml).

Phase 1 stub. The CRM does not expose the service API yet (planned for
phase 2), so every data call raises `CrmUnavailable`. Phase 3 implements the
calls with `httpx`, sending:

* `Authorization: Bearer <CRM_SERVICE_TOKEN>`
* `X-Acting-User: <crm user id>` so the CRM applies that user's scope

The token is never logged, rendered or written to the audit log.
"""
from __future__ import annotations

from . import CrmUnavailable

NOT_BUILT = "The CRM service API is not available yet (planned for phase 2)."


class HttpCrmClient:
    mode = "http"

    def __init__(self, base_url: str | None, token: str | None):
        self.base_url = base_url
        self._token = token

    def headers(self, acting_crm_user_id: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "X-Acting-User": acting_crm_user_id,
                "Accept": "application/json"}

    def status(self) -> dict:
        return {"ok": False, "mode": self.mode, "detail": NOT_BUILT, "base_url": self.base_url}

    def _unavailable(self, *_args, **_kwargs):
        raise CrmUnavailable(NOT_BUILT)

    list_accounts = get_account = list_contacts = list_renewals = list_subscriptions = list_users = _unavailable
