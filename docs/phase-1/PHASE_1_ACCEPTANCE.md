# Phase 1: acceptance report

| | |
|---|---|
| Phase | 1: Architecture and data contracts |
| Status | **Gate criteria met.** The five decisions were approved on 2026-12-09. Not yet committed or merged |
| Branch | `docs/phase-1-architecture-contracts` (from `main` at `49c8d50`) |
| Written | 2026-12-09 |

This follows the guide's required phase completion report (section 5 of the [implementation guide](../CLAUDE_CODE_IMPLEMENTATION_GUIDE.md)).

## 1. Phase name and status

Phase 1, Architecture and data contracts. All required documents and contracts are written and checked for internal consistency, and the decisions in section 12 were approved on 2026-12-09. The phase is complete once this branch is merged to `main`.

**Sequencing note.** The application skeleton in PR #3 (`feature/phase-1-skeleton`) was built before the guide reached `main`. In the guide's numbering it is Phase 2 work. It is on hold and will be revised to match these documents once they are approved (section 11).

## 2. Requirements addressed

| Guide Phase 1 work item | Where |
|---|---|
| 1. CSP application architecture | [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md) sections 1–3 |
| 2. Data ownership and field-level synchronization matrix | [OWNERSHIP_AND_MIGRATION_PLAN.md](OWNERSHIP_AND_MIGRATION_PLAN.md) section 2 |
| 3. MongoDB collections and indexes | [CSP_DATA_MODEL.md](CSP_DATA_MODEL.md) |
| 4. Google identity matching and CRM delegated authorization | [ROLE_MAPPING.md](ROLE_MAPPING.md) sections 2 and 4; [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 2 |
| 5. CRM REST API contracts | [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md); [openapi.yaml](../../contracts/crm-api/openapi.yaml) |
| 6. Webhook schemas, signing, replay protection, retries | [WEBHOOK_EVENT_CONTRACTS.md](WEBHOOK_EVENT_CONTRACTS.md); [crm-change-event.schema.json](../../contracts/events/crm-change-event.schema.json) |
| 7. Batch sync, checkpointing, reconciliation | [BATCH_SYNC_CONTRACT.md](BATCH_SYNC_CONTRACT.md) |
| 8. Secure CSM assignment synchronization | [OWNERSHIP_AND_MIGRATION_PLAN.md](OWNERSHIP_AND_MIGRATION_PLAN.md) section 3.1; [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 5.1 |
| 9. Health summary write-back | [OWNERSHIP_AND_MIGRATION_PLAN.md](OWNERSHIP_AND_MIGRATION_PLAN.md) section 3.2; [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 5.2 |
| 10. CSQL opportunity creation | [OWNERSHIP_AND_MIGRATION_PLAN.md](OWNERSHIP_AND_MIGRATION_PLAN.md) section 3.3; [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 5.3 |
| 11. Field classification, data minimization, regional boundaries | [SECURITY_AND_DATA_BOUNDARIES.md](SECURITY_AND_DATA_BOUNDARIES.md) sections 1, 2 and 6 |
| 12. Durable background processing and job recovery | [SECURITY_AND_DATA_BOUNDARIES.md](SECURITY_AND_DATA_BOUNDARIES.md) section 7 |
| 13. Demo versus production infrastructure | [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md) section 4 |

PRD items Phase 1 must settle: role mapping and visibility (PRD 2.2) in [ROLE_MAPPING.md](ROLE_MAPPING.md); GRR and NRR period, cohort, currency and zero-start rules (PRD 9.4) in [CSP_DATA_MODEL.md](CSP_DATA_MODEL.md) section 6; AWS, regions and recovery design (PRD 15.3, 15.4) in [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md) section 4 and [SECURITY_AND_DATA_BOUNDARIES.md](SECURITY_AND_DATA_BOUNDARIES.md) section 6.

## 3. Files created

- `docs/phase-1/ARCHITECTURE_DECISIONS.md`
- `docs/phase-1/CSP_DATA_MODEL.md`
- `docs/phase-1/CRM_API_CONTRACT.md`
- `docs/phase-1/WEBHOOK_EVENT_CONTRACTS.md`
- `docs/phase-1/BATCH_SYNC_CONTRACT.md`
- `docs/phase-1/SECURITY_AND_DATA_BOUNDARIES.md`
- `docs/phase-1/OWNERSHIP_AND_MIGRATION_PLAN.md`
- `docs/phase-1/ROLE_MAPPING.md`
- `docs/phase-1/PHASE_1_ACCEPTANCE.md`
- `contracts/crm-api/openapi.yaml`, `contracts/events/crm-change-event.schema.json`, `contracts/README.md`: new on `main`. Earlier drafts of these exist only on the unmerged PR #3 branch; these versions replace them.

## 4. Files modified

- `README.md`: link to the Phase 1 documents.

No application code, configuration or Fake-CRM file was created or changed.

## 5. Database and schema changes

None made. The proposed CSP collections, indexes, validators and retention are in [CSP_DATA_MODEL.md](CSP_DATA_MODEL.md). Proposed CRM-side schema changes (`version` and `updated_at` on more collections, tombstones, `cs_assignment` block, `external_ids.csp`) are CRM dependencies C4, C5, C9 and C10.

## 6. API and integration changes

None implemented. Contracts drafted:

| Contract | Content |
|---|---|
| CRM service API, OpenAPI 3.1, `1.0.0-draft` | 20 operations: 17 reads (including access grant and batch sync), 3 writes (CSM assignment, health summary, CSQL opportunity); 39 schemas |
| CRM change event, JSON Schema 2020-12, `1.0` | Envelope with 19 event types, reference-only, HMAC-signed delivery |

**Changes from the draft on the PR #3 branch:**
- The `X-Acting-User` header is replaced by a signed assertion (PRD 14.3).
- Health write-back is now a summary with the PRD's statuses and a CRM colour.
- New: CSM assignment projection, CSQL creation, access grant, sync endpoints, contracts, ARR movements, usage, support summary, onboarding, hierarchy and products.
- Every record now carries a `version`.

## 7. Tests executed

Phase 1 has no application code, so there are no unit tests. Checks run on the contracts (a script outside the repository, using the dev dependencies `PyYAML` and `jsonschema`):

| Check | Result |
|---|---|
| OpenAPI YAML and event JSON parse | Pass |
| Every `$ref` in the OpenAPI file resolves | Pass |
| Every component schema is valid JSON Schema 2020-12 | Pass (39 schemas) |
| Schema examples validate (Account, CSM assignment, health summary, CSQL, both event examples) | Pass |
| No restricted field name (`phi_notes`, `content`, `engineering_notes`, `call_content`, `quota_usd`, `contains_phi`, `body`) in any schema | Pass |
| Exactly three write operations, each requiring `Idempotency-Key` | Pass |
| `operationId`s unique | Pass |
| Negative cases rejected: Account with `phi_notes`, event with an extra record field, account event with null `account_id`, malformed event id | Pass |
| Every cross-document section reference and decision id resolves | Pass (manual and scripted) |

Format checks (`date-time`, `uri`) are not asserted by the validator. They will be covered by contract tests in Phase 3.

## 8. Tests passed and failed

All checks in section 7 passed. None failed. The contract tests on the PR #3 branch (`tests/test_contracts.py`) were written against the earlier draft and **will fail** against these contracts until PR #3 is revised. That is expected and is part of the PR #3 rework.

## 9. Security and data-residency implications

- Restricted classes stay out of the CSP by contract (PHI, support content, engineering notes, call content, quota).
- CRM record and field rules stay in the CRM. The CSP enforces CRM-issued access grants that fail closed.
- Delegated calls use signed, single-use assertions instead of plain user ids.
- Production regional design: one cell per data region (`us-east-1`, `eu-west-1`), aggregates only across regions, regional AI. **Designed, not built or verified.**
- The demo stays single-region and synthetic and must not be described as region-compliant.
- AI: no provider connected; restricted classes never sent; approval required (OI-06).

## 10. Cross-repository changes required (Fake-CRM, guide Phase 3)

| Group | Items |
|---|---|
| API and auth | C1–C14 in [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 7 |
| Events | E1–E5 in [WEBHOOK_EVENT_CONTRACTS.md](WEBHOOK_EVENT_CONTRACTS.md) section 8 |
| Batch sync | B1–B3 in [BATCH_SYNC_CONTRACT.md](BATCH_SYNC_CONTRACT.md) section 8 |
| Roles | R1–R4 in [ROLE_MAPPING.md](ROLE_MAPPING.md) section 8 |

The largest are service authentication with assertions (C1–C3), `version` fields and tombstones (C4, C5), and the outbound event sender (E1–E4). None has started. Each is a separate Fake-CRM pull request.

## 11. Outstanding issues and risks

| # | Issue or risk | Effect | Handling |
|---|---|---|---|
| 1 | PR #3 (the skeleton) predates these documents | It uses `X-Acting-User`, lacks `cs_manager`, records CSP-D-014 as broad account write, and its contract tests target the old draft | After approval: rebase PR #3 on `main`, relabel as Phase 2, update roles, client, contracts tests and decisions to match |
| 2 | CSP-D-014 conflicts with the PRD as recorded | CRM-owned fields would be editable in the CSP | P1-AD-21 narrows it to CSP-owned fields (approved 2026-12-09); PR #3 must be updated to match |
| 3 | CRM visibility drives CSP visibility | A backup CSM or team lead cannot see accounts until CRM dependencies R2 and R3 land | Listed as CRM dependencies; until then backup CSMs and team leads see only what the CRM allows today |
| 4 | MongoDB transactions need a replica set | The outbox's atomic write is not available on mongomock | Sweeper job repairs missing outbox messages (SECURITY section 7); Atlas supports transactions |
| 5 | Free Render services sleep (Phase 0 R5) | Webhooks to a sleeping CSP time out | CRM retries for 72 hours; reconciliation nightly |
| 6 | AWS design is unverified and IaC tool undecided (OI-07) | Production claims are not possible yet | Phase 10 verifies; nothing is claimed before then |
| 7 | Two sources of user roles (CRM role and CSP role) | Role drift | CSP role is suggested from the CRM role and confirmed by an admin; `user.updated` events trigger re-review |

## 12. Acceptance criteria status

| Gate criterion (guide Phase 1) | Status |
|---|---|
| All schemas documented | Met |
| API contracts documented | Met |
| Event contracts documented | Met |
| Ownership rules documented | Met |
| Security boundaries documented | Met |
| Unresolved CRM dependencies documented | Met (section 10) |
| Internally consistent | Met by the checks in section 7 and the 2026-12-09 review |
| No application feature code or CRM changes in this phase | Met |
| Approval of decisions that change or interpret earlier approvals | Met (approved 2026-12-09) |

Decisions approved on 2026-12-09:

| ID | Decision | Outcome |
|---|---|---|
| OI-01 / P1-AD-06 | Service key plus signed EdDSA acting-user assertion; `X-Acting-User` withdrawn | Approved |
| OI-02 / P1-AD-16 | CRM colour mapping: Healthy Green, Monitor Yellow, At Risk Red, Critical Red | Approved |
| OI-03 / P1-AD-17 | Production: one regional cell per data region, global directory without customer data | Approved |
| OI-04 / P1-AD-21 | CSP-D-014 narrowed to CSP-owned account fields | Approved |
| — / ROLE_MAPPING section 1 | Add the `cs_manager` role | Approved |

Other open items (OI-05 to OI-07, OM-01 to OM-04) have recommended defaults and can be confirmed later in the phase that needs them.

Next: commit this branch and merge it through a pull request. Phase 2 (reworking PR #3 to match) starts only when requested.
