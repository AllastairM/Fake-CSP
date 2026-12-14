# V2 Phase 0 completion report: V1 baseline audit and V2 design freeze

Format: V1 implementation guide §5, which the V2 implementation guide (§6) adopts.
Date: 2026-12-14.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `docs/v2-phase-0-baseline-audit` | `main` at d560aad (PR #23, the V2 PRD and architecture drafts) |

Committed on this branch and proposed to `main` by pull request. There is no code change, no Fake-CRM change and no contract change.

## 1. Phase name and status

V2 Phase 0, V1 baseline audit and V2 design freeze (V2 PRD §10).

**Audit: complete. Design decisions: made. Draft corrections: made. Awaiting your review.** The exit gate asks for current behaviour, data
model, deferred production items and migration plan to be documented; all four are. The project owner accepted
D-01 to D-05 on 2026-12-14 (CSP-D-111 to CSP-D-115), and the corrections to the V2 drafts (design freeze review §4)
were made the same day.

## 2. Requirements addressed

| V2 requirement | Where |
|---|---|
| PRD §10 Phase 0: current behaviour documented | [V1_BASELINE_AUDIT.md](V1_BASELINE_AUDIT.md) §1 to §3 |
| PRD §10 Phase 0: data model documented | [V1_COLLECTION_INVENTORY.md](V1_COLLECTION_INVENTORY.md) |
| PRD §10 Phase 0: deferred production items documented | [V1_BASELINE_AUDIT.md](V1_BASELINE_AUDIT.md) §6 |
| PRD §10 Phase 0: migration plan documented | [V1_TO_V2_MIGRATION_PLAN.md](V1_TO_V2_MIGRATION_PLAN.md) |
| Architecture §13: inventory every collection, index, validator, TTL and job, and classify each | Inventory §2 (85 collections) and §4 (14 jobs) |
| Architecture §13: first tenant, identity split, ids, preserved state, reconciliation, rollback | Migration plan §4 to §9 |
| PRD §13: keep V1 acceptance distinct from production readiness | Baseline §6 |

## 3. Files created

- `docs/v2/phase-0/V1_BASELINE_AUDIT.md`
- `docs/v2/phase-0/V1_COLLECTION_INVENTORY.md`
- `docs/v2/phase-0/V1_TO_V2_MIGRATION_PLAN.md`
- `docs/v2/phase-0/DESIGN_FREEZE_REVIEW.md`
- `docs/v2/phase-0/PHASE_0_REPORT.md`
- `docs/v2/IMPLEMENTATION_GUIDE.md`

## 4. Files modified

- `docs/DECISIONS.md`: CSP-D-111 to CSP-D-115 (D-01 to D-05, accepted by the project owner).
- `docs/v2/TECHNICAL_ARCHITECTURE.md`: §2 approved V2-AD-004/005 added and proposals renumbered V2-AD-006 to 012; §20 renumbered and settled items marked; §21 records CSP-D-111 to 115.
- `docs/v2/PRD.md`: §12.1 marked decided, §12.2 partly decided.
- `CLAUDE.md`: source of truth points to the V2 guide; V1 guide kept as the V1 record.

## 5. Database and schema changes

None. The audit found that V1 has no schema version or migration runner (baseline §4.5); Phase 1 adds them under D-05.

## 6. API and integration changes

None. The contract stays at 1.3.0. Two future contract or configuration items are noted for later phases: a region
filter on CRM sync (D-10, a Fake-CRM PR first) and per-connection CRM event endpoints (D-12, CRM configuration only).

## 7. Tests executed

Read-only baseline on the V1 code at d560aad (the docs-only branch adds no code):

| Command | Result |
|---|---|
| `ruff check src tests scripts` | All checks passed |
| `pip_audit -r requirements.txt` | No known vulnerabilities found |
| `pytest` (full suite, mongomock, local Python 3.14.7) | 705 passed, 13 skipped, 0 failed in 16 min 14 s |

Not run: the real-MongoDB job and the performance markers in CI (the GitHub CLI is not signed in on this machine,
so CI on `main` was not checked).

## 8. Tests passed and failed

- **705 passed, 0 failed.** 518 test functions expand to 718 cases with parametrisation.
- **13 skipped:** cases in `test_real_mongo.py` and `test_performance.py` that need a real MongoDB server
  (`CSP_TEST_MONGODB_URI` not set on this run). CI's `real-mongo` job runs them.
- **2 warnings, both deprecations:** Starlette's test client asks for `httpx2` in place of `httpx`, and Authlib's
  httpx integration says the same. Neither fails today. Before V2 adds more HTTP client code (one CRM connection per
  tenant) the move to `httpx2` should be planned as a Dependabot-style dependency PR.
- The suite took 16 minutes locally (Python 3.14.7). Running it once per tenant database, as a V2 release gate asks,
  needs the tenant-parametrised subset proposed in the baseline §5.

## 9. Security and data-residency implications

- No change to behaviour. The audit names the tenancy blockers (baseline §4.2, G1 to G10) and the three
  unauthenticated entry points that must resolve a tenant from a signed or hashed credential (baseline §4.3).
- 63 of 85 collections are per-account and must be routed by account region in V2; the V1 residency check covers 14
  (inventory finding 3, D-02).
- Development-only secrets in `meta` (the sample in-app survey app's private key) must never be migrated
  (inventory finding 4).
- Regional evidence for V2 cannot be produced in the current AWS project (us-east-2 only).

## 10. Cross-repository changes required

None for Phase 0. Later: a Fake-CRM PR for a region filter on the sync API if D-10 is accepted, and a change to each
CRM deployment's webhook URL configuration under D-12.

## 11. Outstanding issues and risks

| # | Item | Owner |
|---|---|---|
| 1 | ~~D-01: regional application cells or one global deployment~~ **Closed:** accepted 2026-12-14 (CSP-D-111) | Done |
| 2 | ~~D-02: account region as the routing key, and region changes~~ **Closed:** accepted 2026-12-14 (CSP-D-112) | Done |
| 3 | ~~D-03: where tenant-wide data lives for a two-region tenant~~ **Closed:** accepted 2026-12-14 (CSP-D-113) | Done |
| 4 | ~~D-04: identity split and first-tenant mapping~~ **Closed:** accepted 2026-12-14 (CSP-D-114) | Done |
| 5 | ~~D-05: schema version and in-repo migration runner~~ **Closed:** accepted 2026-12-14 (CSP-D-115) | Done |
| 6 | ~~Decision-id collision and numbering in the V2 architecture draft; PRD §12 open items already settled by §21~~ **Closed:** corrected 2026-12-14 | Done |
| 7 | ~~No V2 implementation guide; `CLAUDE.md` still points to the V1 guide~~ **Closed:** `docs/v2/IMPLEMENTATION_GUIDE.md` added, `CLAUDE.md` updated | Done |
| 8 | V1 production items deferred under CSP-D-110 remain unverified; V2 depends on several of them | Carried |
| 9 | Local `.venv` is Python 3.14.7, not the 3.12 target | Developer |
| 10 | The local Fake-CRM checkout is on a merged feature branch (`feature/csp-success-plans-risk-plays`); `main` has contract 1.3.0 | Developer |

## 12. Acceptance criteria status

| Phase 0 exit criterion (PRD §10) | Status |
|---|---|
| Current behaviour documented | Met |
| Data model documented | Met: 85 collections, every index, unique key, TTL and validator, classified |
| Deferred production items documented | Met |
| Migration plan documented | Met; rests on D-01 to D-05, now accepted |
| V2 design freeze | **Met, pending your review of the draft edits.** D-01 to D-05 accepted (CSP-D-111 to CSP-D-115); draft corrections made |

**Phase 0 stops here for review.** Phase 1 starts only when you approve it.
