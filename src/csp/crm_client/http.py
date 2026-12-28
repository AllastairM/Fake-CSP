"""HTTP client for the Fake-CRM service API, /api/service/v1 (guide Phase 3).

Every request carries:

* `Authorization: Bearer <CRM_SERVICE_KEY>`: the CSP's own integration key.
* `X-CSP-Assertion`: a compact JWS signed with the CSP's Ed25519 key
  (`CRM_ASSERTION_PRIVATE_KEY`), naming the acting CRM user (`sub`, `email`, `ctx`,
  optional `act`), valid for 55 seconds, single use (`jti`) and bound to the method
  and path (`htm`, `htu`). A new assertion is signed for every attempt.
* `X-Request-Id` from the current CSP request, so both systems' logs line up.

Responses are validated against `contracts/crm-api/openapi.yaml`. Reads and the
three writes (all keyed by `Idempotency-Key`) are retried on 429, 502, 503, 504 and
network errors with exponential backoff that honours `Retry-After`.
"""
from __future__ import annotations

import base64
import json
import time
import uuid
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from .. import log
from . import (
    Acting,
    CrmConflict,
    CrmContractError,
    CrmCursorExpired,
    CrmError,
    CrmForbidden,
    CrmNotFound,
    CrmNotLinked,
    CrmRejected,
    CrmUnavailable,
    integration,
    scrub,
)
from . import contract as contract_check

ISSUER = "fake-csp"
AUDIENCE = "fake-crm-service-api"
ASSERTION_LIFETIME_S = 55
RETRY_STATUSES = {429, 502, 503, 504}
USER_REJECTIONS = {"assertion_user", "assertion_email"}  # the acting person is not valid in the CRM
logger = log.get_logger("crm_client")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def load_signing_key(value: str) -> Ed25519PrivateKey:
    """PEM (PKCS#8) or the base64url raw 32-byte seed printed by Fake-CRM's credentials script."""
    text = (value or "").strip().replace("\\n", "\n")
    try:
        if text.startswith("-----BEGIN"):
            key = load_pem_private_key(text.encode(), password=None)
        else:
            raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
            if len(raw) != 32:
                raise ValueError("expected 32 bytes")
            key = Ed25519PrivateKey.from_private_bytes(raw)
    except (ValueError, TypeError) as exc:
        raise ValueError(str(exc) or "unreadable key") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("the key is not Ed25519")
    return key


class HttpCrmClient:
    mode = "http"

    def __init__(self, base_url: str, service_key: str, assertion_key: str, kid: str = "csp-1",
                 http: httpx.Client | None = None, max_retries: int = 2, sleep=time.sleep, timeout: float = 10.0):
        self.base_url = (base_url or "").rstrip("/")
        self._service_key = service_key
        try:  # settings validation refuses a bad key at start-up; this keeps the app up if one slips through
            self._signing_key = load_signing_key(assertion_key) if assertion_key else None
        except ValueError:
            self._signing_key = None
            logger.error("crm_signing_key_unusable", extra={"error": "CRM_ASSERTION_PRIVATE_KEY is not Ed25519"})
        self._kid = kid
        self._http = http or httpx.Client(timeout=timeout)
        self._max_retries = max_retries
        self._sleep = sleep
        self._base_path = urlsplit(self.base_url).path

    # ---- credentials -----------------------------------------------------------------------
    def assertion(self, acting: Acting, method: str, path: str, now: float | None = None) -> str:
        now = int(time.time() if now is None else now)
        claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": acting.crm_user_id, "email": acting.email,
                  "ctx": acting.ctx, "iat": now, "exp": now + ASSERTION_LIFETIME_S, "jti": uuid.uuid4().hex,
                  "htm": method.upper(), "htu": path}
        if acting.csp_user_id:
            claims["act"] = {"csp_user_id": acting.csp_user_id, "crm_user_id": acting.act_crm_user_id}
        header = {"alg": "EdDSA", "typ": "JWT", "kid": self._kid}
        signing_input = (_b64url(json.dumps(header, separators=(",", ":")).encode()) + "."
                         + _b64url(json.dumps(claims, separators=(",", ":")).encode()))
        return signing_input + "." + _b64url(self._signing_key.sign(signing_input.encode("ascii")))

    # ---- transport -------------------------------------------------------------------------
    def _request(self, method: str, path: str, acting: Acting | None, params: dict | None = None,
                 body: dict | None = None, idempotency_key: str | None = None):
        if acting is None:
            raise CrmNotLinked("Your CSP account is not linked to a CRM user, so CRM data cannot be shown.")
        if not (self.base_url and self._service_key and self._signing_key):
            raise CrmUnavailable("The CRM connection is not configured.")
        url = self.base_url + path
        params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        content = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
        attempt = 0
        while True:
            attempt += 1
            headers = {"Authorization": f"Bearer {self._service_key}", "Accept": "application/json",
                       "X-CSP-Assertion": self.assertion(acting, method, self._base_path + path),
                       "X-Request-Id": log.REQUEST_ID.get() or f"csp-{uuid.uuid4().hex[:16]}"}
            if content is not None:
                headers["Content-Type"] = "application/json"
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            try:
                resp = self._http.request(method, url, params=params, content=content, headers=headers)
            except httpx.HTTPError as exc:
                if attempt <= self._max_retries:
                    self._sleep(self._backoff(attempt, None))
                    continue
                logger.warning("crm_unreachable", extra={"path": path, "error": type(exc).__name__})
                raise CrmUnavailable("The CRM cannot be reached right now.") from None
            if resp.status_code in RETRY_STATUSES and attempt <= self._max_retries:
                self._sleep(self._backoff(attempt, resp.headers.get("Retry-After")))
                continue
            return self._handle(resp, path)

    @staticmethod
    def _backoff(attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 10.0)
            except ValueError:
                pass
        return min(0.5 * 2 ** (attempt - 1), 8.0)

    def _handle(self, resp: httpx.Response, path: str):
        status = resp.status_code
        try:
            data = resp.json() if resp.content else None
        except ValueError:
            data = None
        if 200 <= status < 300:
            return data
        err = data if isinstance(data, dict) else {}
        code, detail = err.get("code", "error"), err.get("detail") or f"CRM answered HTTP {status}"
        logger.info("crm_error", extra={"path": path, "status": status, "code": code})
        if status == 401:
            if code in USER_REJECTIONS:
                raise CrmForbidden("The CRM does not recognise this user.")
            raise CrmUnavailable("The CRM rejected the CSP's credentials.")
        if status == 403:
            raise CrmForbidden(detail)
        if status == 404:
            raise CrmNotFound("No such record, or the CRM does not let you see it.")
        if status == 409:
            raise CrmConflict(detail, code, err.get("current_version"))
        if status == 410:
            raise CrmCursorExpired(detail)
        if status in (400, 415, 422):
            raise CrmRejected(detail, err.get("errors") or [], code)
        raise CrmUnavailable("The CRM is unavailable right now.")

    def _get(self, path: str, acting: Acting | None, schema: str, array: bool = False, params: dict | None = None):
        data = self._request("GET", path, acting, params=params)
        return self._checked(data, schema, array, path)

    @staticmethod
    def _checked(data, schema: str, array: bool, path: str):
        found = contract_check.problems(schema, data, array)
        if found:
            logger.error("crm_contract_violation", extra={"path": path, "schema": schema, "problems": found[:5]})
            raise CrmContractError(f"The CRM response for {schema} does not match the contract.")
        if isinstance(data, list):
            return [scrub(d) if isinstance(d, dict) else d for d in data]
        return scrub(data) if isinstance(data, dict) else data

    # ---- interface -------------------------------------------------------------------------
    def status(self) -> dict:
        try:
            meta = self.get_meta()
        except CrmError as exc:
            return {"ok": False, "mode": self.mode, "detail": exc.message, "contract_version": None}
        return {"ok": True, "mode": self.mode, "detail": f"Connected to {self.base_url}",
                "contract_version": meta["contract_version"], "server_time": meta["server_time"],
                "ownership": meta["ownership"]}

    def get_meta(self) -> dict:
        return self._get("/meta", integration(), "Meta")

    def get_access(self, acting) -> dict:
        return self._get("/me/access", acting, "AccessGrant")

    def list_accounts(self, acting, q="", cursor=None, limit=50, updated_since=None) -> dict:
        page = self._get("/accounts", acting, "AccountPage",
                         params={"q": q, "cursor": cursor, "limit": limit, "updated_since": updated_since})
        page["items"] = [scrub(a) for a in page["items"]]
        return page

    def get_account(self, acting, account_id) -> dict:
        return self._get(f"/accounts/{account_id}", acting, "Account")

    def list_contacts(self, acting, account_id) -> list[dict]:
        return self._get(f"/accounts/{account_id}/contacts", acting, "Contact", array=True)

    def list_renewals(self, acting, account_id) -> list[dict]:
        return self._get(f"/accounts/{account_id}/renewals", acting, "Renewal", array=True)

    def list_subscriptions(self, acting, account_id) -> list[dict]:
        return self._get(f"/accounts/{account_id}/subscriptions", acting, "Subscription", array=True)

    def get_usage(self, acting, account_id) -> dict | None:
        return self._get(f"/accounts/{account_id}/usage", acting, "UsageSummary")

    def list_users(self, acting) -> list[dict]:
        return self._get("/users", acting, "User", array=True)

    def list_hierarchy(self, acting, account_id) -> list[dict]:
        return self._get(f"/accounts/{account_id}/hierarchy", acting, "HierarchyEdge", array=True)

    def list_contracts(self, acting, account_id) -> list[dict]:
        return self._get(f"/accounts/{account_id}/contracts", acting, "Contract", array=True)

    def list_arr_movements(self, acting, account_id, start=None, end=None) -> list[dict]:
        return self._get(f"/accounts/{account_id}/arr-movements", acting, "ArrMovement", array=True,
                         params={"from": start, "to": end})

    def get_support_summary(self, acting, account_id) -> dict:
        return self._get(f"/accounts/{account_id}/support-summary", acting, "SupportSummary")

    def list_onboarding(self, acting, account_id) -> list[dict]:
        return self._get(f"/accounts/{account_id}/onboarding", acting, "OnboardingProject", array=True)

    def list_products(self, acting) -> list[dict]:
        return self._get("/products", acting, "Product", array=True)

    def sync_page(self, acting, obj, updated_since=None, cursor=None, ids=None, limit=200, region=None,
                  account_types=None) -> dict:
        page = self._get(f"/sync/{obj}", acting, "SyncPage",
                         params={"updated_since": updated_since, "cursor": cursor, "limit": limit,
                                 "ids": ",".join(ids) if ids else None, "region": region,
                                 "account_types": ",".join(account_types) if account_types else None})
        record_schema = RECORD_SCHEMAS.get(obj)
        for item in page["items"]:
            if item.get("record") is not None and record_schema:
                item["record"] = self._checked(item["record"], record_schema, False, f"/sync/{obj}")
        return page

    def sync_ids(self, acting, obj, cursor=None, limit=1000, region=None, account_types=None) -> dict:
        return self._get(f"/sync/{obj}/ids", acting, "SyncIdsPage",
                         params={"cursor": cursor, "limit": limit, "region": region,
                                 "account_types": ",".join(account_types) if account_types else None})

    def put_csm_assignment(self, acting, account_id, body, idempotency_key) -> dict:
        self._check_body("CsmAssignmentWrite", body)
        data = self._request("PUT", f"/accounts/{account_id}/csm-assignment", acting, body=body,
                             idempotency_key=idempotency_key)
        return self._checked(data, "ProjectionResult", False, "csm-assignment")

    def put_health_summary(self, acting, account_id, body, idempotency_key) -> dict:
        self._check_body("HealthSummaryWrite", body)
        data = self._request("PUT", f"/accounts/{account_id}/health-summary", acting, body=body,
                             idempotency_key=idempotency_key)
        return self._checked(data, "ProjectionResult", False, "health-summary")

    def create_expansion(self, acting, body) -> dict:
        self._check_body("ExpansionOpportunityCreate", body)
        data = self._request("POST", "/opportunities/expansion", acting, body=body, idempotency_key=body["csql_id"])
        return self._checked(data, "ExpansionOpportunityResult", False, "expansion")

    def put_survey(self, acting, survey_id, body, idempotency_key) -> dict:
        self._check_body("SurveyWrite", body)
        data = self._request("PUT", f"/surveys/{survey_id}", acting, body=body, idempotency_key=idempotency_key)
        return self._checked(data, "SurveyProjectionResult", False, "survey")

    def put_survey_result(self, acting, result_id, body, idempotency_key) -> dict:
        self._check_body("SurveyResultWrite", body)
        data = self._request("PUT", f"/survey-results/{result_id}", acting, body=body,
                             idempotency_key=idempotency_key)
        return self._checked(data, "SurveyProjectionResult", False, "survey-result")

    def survey_versions(self, acting, obj, after=None, limit=500) -> dict:
        return self._get("/survey-sync/versions", acting, "SurveyVersionPage",
                         params={"object": obj, "after": after, "limit": limit})

    @staticmethod
    def _check_body(schema: str, body: dict) -> None:
        """Never send the CRM a write the contract does not allow (e.g. an extra field)."""
        found = contract_check.problems(schema, body)
        if found:
            raise CrmRejected(f"The {schema} body does not match the contract", found, "csp_contract")


RECORD_SCHEMAS = {"account": "Account", "hierarchy_edge": "HierarchyEdge", "contact": "Contact", "product": "Product",
                  "contract": "Contract", "subscription": "Subscription", "renewal": "Renewal",
                  "arr_movement": "ArrMovement", "opportunity": "Opportunity", "usage_summary": "UsageSummary",
                  "support_summary": "SupportSummary", "onboarding_project": "OnboardingProject", "user": "User",
                  "success_plan": "MigrationSuccessPlan", "risk_play": "MigrationRiskPlay"}
