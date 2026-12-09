# CRM integration: what is built

The design is [phase-1/CRM_API_CONTRACT.md](phase-1/CRM_API_CONTRACT.md), [phase-1/WEBHOOK_EVENT_CONTRACTS.md](phase-1/WEBHOOK_EVENT_CONTRACTS.md) and [phase-1/BATCH_SYNC_CONTRACT.md](phase-1/BATCH_SYNC_CONTRACT.md). The machine-readable contract is in [contracts/](../contracts/README.md). This file describes the code as it stands after guide Phase 2.

## Today

- `CRM_MODE=fake` (the default) uses `FakeCrmClient`, which serves `src/csp/crm_client/fixtures/crm_fixture.json`: a synthetic export of the Fake-CRM seed in the contract 1.0.0-draft shapes (33 accounts, 77 contacts, 25 renewals, 64 subscriptions, 22 usage summaries, 39 users, as of 2026-12-08).
- `CRM_MODE=http` uses `HttpCrmClient`, a stub. The CRM service API is built in guide Phase 3, so data pages show "CRM unavailable" (HTTP 503).
- Nothing read from the CRM is stored, except the user directory (`crm_users`) refreshed at sign-in.

## Acting identity

Every call takes an `Acting(crm_user_id, email, ctx, csp_user_id)`:

- `ctx="user"`: the signed-in person, as matched by verified email. Used for every page.
- `ctx="integration"`: the CSP integration user `usr_csp_integration`. Used only for background work; today that is reading the user directory for matching.

In Phase 3 these become the `sub`, `email`, `ctx` and `act` claims of the signed `X-CSP-Assertion`, sent with the service key. No plain user-id header is sent.

## Client interface

| Method | Contract operation | Context |
|---|---|---|
| `status()` | — (local) | — |
| `get_meta()` | `GET /meta` | any |
| `get_access(acting)` | `GET /me/access` | user |
| `list_accounts(acting, q, cursor, limit, updated_since)` | `GET /accounts` | user |
| `get_account(acting, id)` | `GET /accounts/{id}` | user |
| `list_contacts(acting, account_id)` | `GET /accounts/{id}/contacts` | user |
| `list_renewals(acting, account_id)` | `GET /accounts/{id}/renewals` | user |
| `list_subscriptions(acting, account_id)` | `GET /accounts/{id}/subscriptions` | user |
| `get_usage(acting, account_id)` | `GET /accounts/{id}/usage` | user |
| `list_users(acting)` | `GET /users` | integration only |

The other contract operations (hierarchy, contracts, ARR movements, support summary, onboarding, products, sync and the three writes) are added to the client in the phase that first needs them.

Errors: `CrmNotLinked` (no CRM identity), `CrmForbidden` (bad acting identity or context), `CrmNotFound` (missing **or hidden**: the contract does not tell them apart) and `CrmUnavailable` (5xx, timeouts, not built). The web layer turns them into 403, 403, 404 and 503 pages.

## Refreshing the fixture

From a Fake-CRM checkout (reads the CRM seed only; changes nothing in Fake-CRM):

```powershell
cd ..\Fake-CRM
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe ..\Fake-CSP\scripts\export_crm_fixture.py ..\Fake-CSP\src\csp\crm_client\fixtures\crm_fixture.json
```

Then run the contract tests. If the CRM seed changed shape, they tell you which field no longer matches.
