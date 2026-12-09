# Technical decisions

Architecture decisions approved in Phase 0 are in [phase-0/CSP_REPOSITORY_STRATEGY.md](phase-0/CSP_REPOSITORY_STRATEGY.md) (Q1–Q7). This file records implementation decisions.

| ID | Decision | Rationale | Status |
| --- | --- | --- | --- |
| CSP-D-001 | Separate app and database in `Fake-CSP`; same stack as Fake-CRM (Python 3.12+, FastAPI, Jinja, MongoDB/mongomock, pytest, ruff) | Approved in Phase 0 (recommendations 1–2). One maintainer, one set of habits | Accepted |
| CSP-D-002 | All CRM access goes through `csp.crm_client`, one interface with two implementations: `FakeCrmClient` (fixture) and `HttpCrmClient` (service API) | One boundary to test and secure. The app can be built before the CRM API exists (Phase 0 risk R1) | Accepted |
| CSP-D-003 | Every CRM call names the acting CRM user (`crm_user_id`). The CRM applies its own scope and redaction | Keeps CRM permission rules in one place (Phase 0 risk R3). The CSP never copies or re-implements them for real data | Accepted |
| CSP-D-004 | The fake client imitates the CRM's read rules (account, contact, renewal and subscription scope; COMMERCIAL redaction) | Development and tests need realistic per-role results. It is a stand-in for the CRM, not a second policy | Accepted for dev/test |
| CSP-D-005 | The CRM fixture is exported from the Fake-CRM synthetic seed (`scripts/export_crm_fixture.py`, seed day 2026-12-08): 33 accounts covering 5 CSMs, a mix of Green, Yellow and Red, plus child sites | Same ids and emails as the CRM, so CSP users work unchanged against the real CRM later | Accepted |
| CSP-D-006 | CSP roles: executive, cs_leader, csm, onboarding, support, sales (read-only), cs_ops. Admin is the `is_admin` flag | CSP-owned objects need CS-specific roles. Mirrors the CRM's separation of admin from role | Accepted |
| CSP-D-007 | CSP users are provisioned in the CSP (seeded for now) and matched to CRM users by email; `crm_user_id` stores the link | Approved Q7 (shared Google sign-in, match by email). No self-sign-up | Accepted |
| CSP-D-008 | The CSP administrator has no CRM identity and therefore sees no CRM records | Admin rights in the CSP must not grant CRM data access | Accepted |
| CSP-D-009 | Draft contract in `contracts/`: OpenAPI 3.1 for the CRM service API, JSON Schema for change events. Restricted CRM fields can never appear (contract test) | Approved recommendation 5. Machine-checkable, so the fake and the future CRM implementation are held to the same shapes | Draft |
| CSP-D-010 | Change events carry a record reference only; the CSP re-reads the record through the API. HMAC-SHA256 over `timestamp.body`, 5-minute window, dedupe on event id | No record data (or restricted data) in transit outside the API's scope checks; replay-safe | Draft (phase 3) |
| CSP-D-011 | Production refuses dev sign-in, the mock DB, a generated secret, unapproved seed data, the fake CRM, a non-https CRM URL and a missing event secret | Same fail-closed approach as Fake-CRM's `config.validate()` | Accepted |
| CSP-D-012 | `tzdata` is a runtime dependency | Windows has no IANA time-zone database, so `zoneinfo` fails without it. (Fake-CRM has the same gap: its venv has `tzdata` installed, but `requirements.txt` does not list it) | Accepted |
| CSP-D-013 | The CSP runs on port 8100 locally | Runs beside Fake-CRM on 8000 | Accepted |
| CSP-D-014 | CSP roles cs_leader, csm, onboarding and cs_ops have **write** permission on accounts (`security.WRITE_ROLES["account"]`). This changes the Phase 0 decision that accounts are read-only in the CSP | Decided at the Phase 1 review. Account editing from the CSP is wanted, limited to specific fields. Nothing uses it yet: the field allow-list, a CRM write endpoint in the contract, and the CRM's own write check all come later | Accepted (permission only); details open |

## Open items
- **CSP-D-014 follow-ups:** which account fields the CSP may edit (an allow-list), a `PATCH /accounts/{id}` endpoint in the contract limited to those fields, and the CRM applying its own write rules (CRM `WRITE_ROLES`) as the acting user. Until then the CSP builds no account edit.
- **Q8, phase numbering:** the implementation guide (`docs/CLAUDE_CODE_IMPLEMENTATION_GUIDE.md`) and the PRD (`docs/PRD.md`) reached main after this skeleton was built. In the guide, Phase 1 is architecture and data contracts (the documents under `docs/phase-1/`, no feature code) and Phase 2 is the application foundation, which this skeleton covers. The guide's Phase 1 documents have not been written yet, and this work has not been checked against the PRD. CSP-D-014 (account write) also needs checking against guide rule 8 (the CRM owns accounts).
- How the CSP identifies itself to the CRM in phase 2: a static service token (as drafted), or OAuth client credentials.
- Whether `support` and `sales` roles keep read access to CSP health once the CSP owns it.
- Mapping CRM roles to CSP roles automatically from `GET /users`, instead of seeding.
