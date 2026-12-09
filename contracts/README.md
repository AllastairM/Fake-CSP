# Contracts between Fake-CSP and Fake-CRM

**Status: approved in Phase 1 (version 1.0.0-draft).** Nothing here is implemented in Fake-CRM yet; the CSP's fake CRM client and contract tests are held to it. Fake-CRM builds its side in guide Phase 3 through its own pull requests. The documents that explain these files are in [docs/phase-1/](../docs/phase-1/).

| File | Direction | What it is | Explained in |
|---|---|---|---|
| [`crm-api/openapi.yaml`](crm-api/openapi.yaml) | CSP → CRM | The CRM service API: reads, batch sync, and the three approved writes (CSM assignment, health summary, CSQL opportunity) | [CRM_API_CONTRACT.md](../docs/phase-1/CRM_API_CONTRACT.md), [BATCH_SYNC_CONTRACT.md](../docs/phase-1/BATCH_SYNC_CONTRACT.md) |
| [`events/crm-change-event.schema.json`](events/crm-change-event.schema.json) | CRM → CSP | The signed change event the CRM sends when a record changes | [WEBHOOK_EVENT_CONTRACTS.md](../docs/phase-1/WEBHOOK_EVENT_CONTRACTS.md) |

## Rules

1. **The CSP reads CRM data only through this API.** Neither app reads the other's database.
2. **Every API call carries two credentials:** a per-integration service key (`Authorization: Bearer`) and a signed, single-use acting-user assertion (`X-CSP-Assertion`). The CRM applies that user's record scope and field redaction. The earlier `X-Acting-User` header is withdrawn (PRD 14.3).
3. **Restricted CRM data classes are not part of any contract:** PHI, support content, engineering notes, call content, quota. A contract test fails if a schema gains one of those fields.
4. **The CSP writes to the CRM in three ways only:** CSM assignment projection, health summary projection, CSQL expansion opportunity (PRD 14.2). Each needs an `Idempotency-Key`. Anything else needs a new approved contract.
5. **Events carry references, not data.** The CSP re-reads the record through the API.

## Changing a contract

- **Additive changes** (a new optional field or endpoint) need a PR here plus a matching Fake-CRM PR, and a minor version bump in `info.version`.
- **Breaking changes** need a new version path (`/api/service/v2`), an entry in [ARCHITECTURE_DECISIONS.md](../docs/phase-1/ARCHITECTURE_DECISIONS.md), and both versions served until the CSP has moved.
- Each PR that changes a contract says whether the CRM side exists yet.
