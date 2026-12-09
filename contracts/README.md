# Contracts between Fake-CSP and Fake-CRM

**Status: draft (phase 1).** Nothing here is implemented in Fake-CRM yet. The CRM side is built in phase 2 through Fake-CRM pull requests. Until then the CSP's `FakeCrmClient` returns these shapes from a synthetic fixture, and the contract tests in `tests/test_contracts.py` check that it does.

| File | Direction | What it is |
|---|---|---|
| [`crm-api/openapi.yaml`](crm-api/openapi.yaml) | CSP → CRM | The CRM service API the CSP calls: accounts, contacts, renewals, subscriptions, users, and the health write-back |
| [`events/crm-change-event.schema.json`](events/crm-change-event.schema.json) | CRM → CSP | The change event the CRM sends when a record changes |

## Rules

1. **The CSP reads CRM data only through this API.** It never connects to the CRM database.
2. **Every API call carries two credentials**: the CSP's service token (`Authorization: Bearer`) and the CRM user the call is for (`X-Acting-User`). The CRM applies that user's record scope and field redaction.
3. **Restricted CRM data classes are not part of the contract**: PHI, support content, engineering notes, call content, quota. A contract test fails if a schema gains one of those fields.
4. **Today the CSP writes back only health** (`PUT /accounts/{id}/health`). Limited account edits are approved in principle (`docs/DECISIONS.md`, CSP-D-014) but have no endpoint yet; adding one is a contract change.

## Change events

- Delivered by `POST` to the CSP's event endpoint (built in phase 3).
- Headers:
  - `X-CRM-Event-Id`: same as the body's `id`
  - `X-CRM-Timestamp`: Unix seconds when sent
  - `X-CRM-Signature`: `sha256=` followed by the hex HMAC-SHA256 of `"{timestamp}.{raw body}"`, keyed with `CRM_EVENT_SECRET`
- The CSP rejects a bad signature, or a timestamp more than 5 minutes from its own clock.
- Delivery is at least once. The CSP deduplicates on the event `id`, then re-reads the record through the API.
- A nightly reconciliation pull using `updated_since` catches anything missed.

## Changing a contract

- **Additive changes**, such as a new optional field or endpoint, need a PR here plus a matching Fake-CRM PR.
- **Breaking changes** need a new version path (`/api/service/v2`) and a decision recorded in `docs/DECISIONS.md`.
