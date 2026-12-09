# CRM integration

The CSP reads from the CRM and writes back only health. The contract is in [contracts/](../contracts/README.md).

## Today (phase 1)

- `CRM_MODE=fake` (the default) uses `FakeCrmClient`, which serves `src/csp/crm_client/fixtures/crm_fixture.json`. That file is a synthetic export of the Fake-CRM seed: 33 accounts, 77 contacts, 25 renewals, 64 subscriptions and 39 users, as of 2026-12-08.
- `CRM_MODE=http` uses `HttpCrmClient`, a stub. The CRM service API does not exist yet, so data pages show "CRM unavailable" (HTTP 503) and the home page shows the reason.
- Nothing from the CRM is stored in the CSP database.

## Client interface

| Method | Contract operation |
|---|---|
| `status()` | — (local health of the connection) |
| `list_accounts(acting, q, cursor, limit, updated_since)` | `GET /accounts` |
| `get_account(acting, id)` | `GET /accounts/{id}` |
| `list_contacts(acting, account_id)` | `GET /accounts/{id}/contacts` |
| `list_renewals(acting, account_id)` | `GET /accounts/{id}/renewals` |
| `list_subscriptions(acting, account_id)` | `GET /accounts/{id}/subscriptions` |
| `list_users(acting)` | `GET /users` |
| (phase 4) `put_health(...)` | `PUT /accounts/{id}/health` |

Errors map to `CrmNotLinked` (no CRM identity), `CrmForbidden` (403), `CrmNotFound` (404) and `CrmUnavailable` (5xx, timeouts, not built). The web layer turns them into 403, 403, 404 and 503 pages.

## Next phases

- **Phase 2 (Fake-CRM PRs):**
  - service token authentication plus `X-Acting-User`
  - the endpoints in `openapi.yaml`
  - `updated_at` on the collections that lack it
  - signed outbound change events
  - a `csp` connector entry
  - webhook hardening
- **Phase 3 (here):**
  - implement `HttpCrmClient` against the real API
  - an event receiver that verifies the HMAC signature and timestamp and deduplicates
  - nightly reconciliation with `updated_since`
  - `account_refs` cache
- **Phase 4 (both):**
  - the CSP computes health and calls `PUT /accounts/{id}/health`
  - the CRM's own health becomes read-only

## Refreshing the fixture

From a Fake-CRM checkout:

```powershell
cd ..\Fake-CRM
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe ..\Fake-CSP\scripts\export_crm_fixture.py ..\Fake-CSP\src\csp\crm_client\fixtures\crm_fixture.json
```

Then run the contract tests. If the CRM seed changed shape, they tell you which field no longer matches.
