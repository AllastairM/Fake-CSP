# Contracts between Fake-CSP and Fake-CRM

**Status: version 1.4.0.** 1.0.0 was approved in Phase 1 and implemented in guide Phase 3; 1.1.0 (guide Phase 4) adds the optional `object_scopes` to the access grant; 1.2.0 (guide Phase 7 review) adds the optional `products` split to ARR movements, so revenue can be reported by product; 1.3.0 (guide Phase 8) documents the migration-only success plan and risk play records (`MigrationSuccessPlan`, `MigrationRiskPlay`) and adds objective `evidence` and risk play `updates` to them, so the cutover keeps that history; 1.4.0 (V2, CSP-D-125) adds the optional `region` filter to both batch sync routes, so a regional cell receives only its own region's records. All are additive changes. As CSP-D-125 decided, 1.4.0 was made in Fake-CRM first (its T-31, PR #17) and copied here. Fake-CRM serves it at `/api/service/v1` and publishes an exact copy in its `contracts/csp-service-api/`; `tests/test_live_crm.py` fails if the copies differ. The CSP's HTTP client validates every response against these files, and its fake client and contract tests are held to them too. Change them here first, then in Fake-CRM in the same release. The documents that explain these files are in [docs/phase-1/](../docs/phase-1/).

| File | Direction | What it is | Explained in |
|---|---|---|---|
| [`crm-api/openapi.yaml`](crm-api/openapi.yaml) | CSP → CRM | The CRM service API: reads, batch sync, and the four approved writes (CSM assignment, health summary, CSQL opportunity, and since 1.5.0 the survey result projection) | [CRM_API_CONTRACT.md](../docs/phase-1/CRM_API_CONTRACT.md), [BATCH_SYNC_CONTRACT.md](../docs/phase-1/BATCH_SYNC_CONTRACT.md) |
| [`events/crm-change-event.schema.json`](events/crm-change-event.schema.json) | CRM → CSP | The signed change event the CRM sends when a record changes | [WEBHOOK_EVENT_CONTRACTS.md](../docs/phase-1/WEBHOOK_EVENT_CONTRACTS.md) |

## Rules

1. **The CSP reads CRM data only through this API.** Neither app reads the other's database.
2. **Every API call carries two credentials:** a per-integration service key (`Authorization: Bearer`) and a signed, single-use acting-user assertion (`X-CSP-Assertion`). The CRM applies that user's record scope and field redaction. The earlier `X-Acting-User` header is withdrawn (PRD 14.3).
3. **Restricted CRM data classes are not part of any contract:** PHI, support content, engineering notes, call content, quota. A contract test fails if a schema gains one of those fields.
4. **The CSP writes to the CRM in four ways only:** CSM assignment projection, health summary projection, CSQL expansion opportunity (PRD 14.2), and since contract 1.5.0 the survey result projection (survey header and result, read-only in the CRM; addendum section 6, CSP-D-173, Fake-CRM T-32). Each needs an `Idempotency-Key`. Anything else needs a new approved contract.
5. **Events carry references, not data.** The CSP re-reads the record through the API.

## Changing a contract

- **Additive changes** (a new optional field or endpoint) need a PR here plus a matching Fake-CRM PR, and a minor version bump in `info.version`.
- **Breaking changes** need a new version path (`/api/service/v2`), an entry in [ARCHITECTURE_DECISIONS.md](../docs/phase-1/ARCHITECTURE_DECISIONS.md), and both versions served until the CSP has moved.
- Each PR that changes a contract says whether the CRM side exists yet.
