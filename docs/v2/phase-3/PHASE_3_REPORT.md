# V2 Phase 3 completion report: configuration lifecycle foundation

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6.
Date: 2026-12-15.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-3-config-lifecycle` | `feature/v2-phase-2-migration` at 9de53e1, which PR #26 merged into `main` |

Proposed to `main` by pull request. Fake-CRM and the contract are unchanged.

## 1. Phase name and status

V2 Phase 3, configuration lifecycle foundation (V2 guide §5).

**Complete and accepted.** The project owner accepted decisions CSP-D-129 to CSP-D-133 on 2026-12-15. Every
acceptance criterion passes in the test suite (section 12). Revenue settings are the pilot configuration. It ran on
the mock database only; regional fan-out was tested between two tenant-region databases on one mock cluster, not
between two AWS regions (guide §3 rule 9).

## 2. Requirements addressed

| Guide work item | Where |
|---|---|
| Shared draft, validate, test, publish, version, audit and rollback services | `csp/config_studio/lifecycle.py` (CSP-D-130) |
| One pilot configuration | Revenue settings (CSP-D-129): `csp/services/revenue.py` registers the type; `settings(db)` reads the active version |
| Publish fan-out of immutable versions to each regional database (CSP-D-113) | `csp/config_studio/fanout.py` (CSP-D-131), on publish and on every worker pass |
| Versioned export and import packages | `csp/config_studio/packages.py` (CSP-D-133) |
| PRD §5.2 capabilities | Draft and published versions; validation with field-level errors and warnings; test preview on the tenant's own data within the person's CRM grant; immutable versions; comparison and history; rollback to a prior valid version; audit of every action; permissions (CSP-D-132); safe defaults; packages; no executable content |
| Architecture §11.3 | Typed and domain validation; unknown keys refused; size limit; schema versions with migration hooks; a version that cannot be migrated or no longer validates is quarantined: skipped when reading, refused as a rollback target |

Not built, by decision: a second approver (PRD open decision 3 stays open, CSP-D-132), and archiving (a tenant-wide
singleton such as revenue settings cannot be archived; multi-instance types in later phases will need it).

## 3. Files created

- `src/csp/config_studio/__init__.py`, `registry.py` (configuration types), `lifecycle.py`, `fanout.py`,
  `packages.py`.
- `src/csp/web/config_routes.py`: the Configuration Studio pages.
- Templates `config_list.html`, `config_studio.html`, `_config_revenue_settings.html`.
- `tests/test_config_studio.py` (42 tests).
- This report.

## 4. Files modified

- `src/csp/services/revenue.py`: the revenue settings type:
  - form parsing, validators with field paths, a preview, and a starting version from the V1 document
  - `settings(db)` reads the active version
  - `save_settings` publishes through the lifecycle and still writes `revenue_settings_changed`
  - the default always-required components are listed in MEDDPIC order, so identical settings hash identically
- `src/csp/services/expansion.py`: `qualification` takes optional `rules`, so the preview can test other settings.
- `src/csp/tenancy/provider.py`: `replica_database`, another region's database of an active tenant, for the fan-out
  only.
- `src/csp/tenancy/context.py`, `platform.py`: the context carries `home_region` and `is_home`.
- `src/csp/db/migrations/__init__.py`: step 3, `config_lifecycle`.
- `src/csp/migration/reconcile.py`: the four configuration collections are V2-only. The V1 migration's
  reconciliation ignores them.
- `src/csp/integration/worker.py`: each worker pass also delivers pending publications.
- `src/csp/web/app.py`, `deps.py`, `base.html`: the router, and a "Configuration" link for anyone who may read a
  configuration type.
- `src/csp/web/revenue_routes.py`, `revenue_settings.html`:
  - saves only in the home region
  - delivers the new version to the other regions
  - links to the version history
- `src/csp/web/static/style.css`: `.field-error`.
- `docs/DECISIONS.md` (CSP-D-129 to CSP-D-133, one open item), `docs/DATA_MODEL.md`, `docs/v2/IMPLEMENTATION_GUIDE.md`,
  `CLAUDE.md` (the lifecycle convention).

## 5. Database and schema changes

Four collections in each tenant-region database (`docs/DATA_MODEL.md`):

| Collection | Where | What |
|---|---|---|
| `config_items` | Home region only | The working draft, with validation and test results tied to the hash of the payload they checked |
| `config_versions` | Every region | Immutable published payloads |
| `config_activations` | Every region | Append-only; the highest `seq` is in force (unique index on `config_id` + `seq`) |
| `config_publications` | Home region | Which regions each activation has reached |

- **Schema step 3** creates the indexes. It does not create versions.
- **First version:** each configuration's first version is made on first use. It comes from the database's V1
  `revenue_settings` document if there is one, and its version number carries on; otherwise it comes from the
  defaults. That way a tenant migrated from V1 after step 3 still starts from its V1 settings.
- **Ids of first versions** derive from their content, so regions that start from the same settings share one id.
- **`revenue_settings` (V1)** is no longer written; it is read only for that first version.
- **A database without step 3** (a V1 database the migration tool reads) is read from its V1 settings and never
  written to. Lifecycle writes there are refused. Without this, reading settings in a V1 source added collections the
  migration plan does not cover, and the first full run caught it (section 8).

## 6. API and integration changes

- New pages under `/config`:
  - list
  - studio per type: active version, draft, validate, test, publish, versions, compare, activations, regions
  - export (`GET /config/{key}/export`, JSON download)
  - import (multipart upload)
- Every POST carries the CSRF token.
- The CRM contract and Fake-CRM are unchanged.
- No new public or service API.

## 7. Tests executed

- `pytest` (whole suite)
- `CSP_TEST_VIA_MIGRATION=1 pytest` (every fixture tenant migrated from V1 by the Phase 2 tool)
- `tests/test_config_studio.py` on its own
- `ruff check src tests scripts`
- `pip_audit -r requirements.txt`
- A manual pass in the browser on the development server:
  - signed in as the synthetic CS Ops user
  - saved a draft, validated it and ran the test
  - checked the diff and preview tables

## 8. Tests passed and failed

| Run | Result |
|---|---|
| `pytest` | 792 passed, 13 skipped, 2 failed (both live-CRM contract checks, below) |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | 792 passed, 13 skipped, 2 failed (the same two) |
| `tests/test_config_studio.py` | 42 passed |
| `ruff check src tests scripts` | All checks passed |
| `pip_audit -r requirements.txt` | No known vulnerabilities found |

The 13 skips need a real MongoDB server or the live CRM, as in Phase 2.

**The two failures** are `test_live_crm.py::test_fake_crm_publishes_this_exact_contract` and
`test_every_read_matches_the_contract`. They compare this repository's copy of the contract (1.3.0) with the Fake-CRM
checkout next to it, which is on the branch of AllastairM/Fake-CRM#17 (1.4.0). Phase 3 does not touch the contract.
They pass again once this repository takes contract 1.4.0 (the Fake-CSP side of CSP-D-125) or the checkout is back on
Fake-CRM `main`.

**The first full run** had 21 more failures, and two causes:

- 19 Phase 2 migration tests failed. Reading revenue settings in a V1 source database created the lifecycle
  collections, which the migration plan refuses. Fixed by reading such databases without writing (section 5), with a
  test added.
- Four studio tests failed because templates were edited while that run was in progress. They passed when run again
  unchanged.

The second run is the one above.

## 9. Security and data-residency implications

- **No executable configuration.** Payloads are data checked by the type's validators. Unknown keys, wrong types
  and out-of-range values are refused, and a validator that fails refuses rather than letting a payload through.
  The tests include an `expression` key and a `script` key.
- **Tenant boundary.** Configuration lives in the tenant's own databases. Publishing in one tenant leaves another
  tenant's configuration collections and audit log byte-for-byte unchanged. Another tenant's version id answers 404
  on rollback and export. A package carries no tenant, user or record ids.
- **Control plane.** No configuration content reaches it; the test checks there is no `config*` collection there.
- **Cross-region writes.** Fan-out opens another region's database only through `replica_database`, used only
  through `fanout.Replica`. That gives access to `config_versions` and `config_activations` and nothing else, for an
  active tenant whose database marker matches. Copies are insert-only. A different document already at an id is
  reported as a conflict, never overwritten. This is the cross-region write CSP-D-113 calls for, like the
  membership writes of CSP-D-116.
- **Region.** Drafts and history stay in the home region. Another region's cell shows the version it was sent and
  refuses changes (studio and revenue settings page).
- **Preview data.** The test preview shows counts only, over the records the person's CRM grant shows, in the
  database of the region they are working in. When no grant can be had, the test checks the rules only.
- **Audit.** Every action writes an entry where it happened, including refusals: publish refused, rollback refused,
  import refused. Changes are stored per field with V1's value sanitising.

## 10. Cross-repository changes required

None. The Fake-CRM PR for the sync region filter (AllastairM/Fake-CRM#17, CSP-D-125) is unrelated to this phase and
still open.

## 11. Outstanding issues and risks

- **Mock database only.** Fan-out between real clusters in different AWS regions is unverified. A cell needs network
  access and credentials for the other regions' clusters for its fan-out, which the infrastructure templates do not
  yet provide.
- **A region that has never read a configuration** shows "Not used yet" in the region check. When first used, it
  starts from its own V1 settings (or the defaults). Where V1 cells had different settings, the regions differ until
  the first publish aligns them (the Phase 2 risk "Configuration from V1 cells differs by region").
- **The renewal figure in the preview** appears only for people whose CRM grant includes renewals; the synthetic CS
  Ops user's does not.
- **Approval and archiving** are not built (section 2).
- **Only one type.** Health models, surveys, prompts and dashboards adopt the lifecycle in Phases 4 to 7. Each will
  need its own form, validators and preview.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| The pilot configuration cannot be published while invalid | Pass | `test_an_invalid_draft_cannot_be_published` (also with a forged test result: validation runs again at publish), `test_payloads_outside_the_schema_are_refused` (7 cases), `test_a_draft_must_be_tested_as_it_is_now`, the page flow test |
| Publishing in one tenant changes no other tenant | Pass | `test_publishing_in_one_tenant_changes_no_other_tenant`: the other tenant's four configuration collections and audit log are unchanged, its settings stay at version 1, and a foreign version id answers 404 |
| Rollback creates a new activation, not a rewrite | Pass | `test_rollback_appends_an_activation_and_rewrites_nothing`: every version document is identical before and after, activations go 1, 2, 3, 4, and the settings follow the active one. Rollback also reaches the other regions (`test_a_publish_reaches_every_region_with_the_same_ids`) |
| Every action is audited | Pass | `test_every_lifecycle_action_is_audited_with_its_actor`: draft saved, validated, tested, published, rolled back, draft discarded, exported, imported, import refused and publish refused, each with its actor and per-field changes |

## 13. Isolation tests (V2 extra)

`tests/test_config_studio.py`, isolation-relevant tests:

- Publishing in one tenant changes no other tenant; foreign version ids answer 404.
- A package moves between tenants only as a draft and carries no ids.
- Fan-out reaches only the same tenant's regions, through the configuration collections only. A suspended tenant
  gets no delivery.
- The control plane holds no configuration.
- In another region's cell, nothing is changed or delivered.

Phase 1's 29 isolation tests and Phase 2's 18 migration tests pass in both suite runs.

## 14. Migration steps added (V2 extra)

Step 3, `config_lifecycle`: indexes on `config_versions`, `config_activations` (unique `config_id` + `seq`) and
`config_publications`. It runs in every tenant-region database at provisioning and through
`python -m csp.db.migrations`. Every test tenant runs it (`test_step_3_is_registered_and_creates_the_indexes`). It
creates no data, so it is safe before a V1 migration copies settings in.

## 15. Residency per region (V2 extra)

| Data | Home region | Other regions |
|---|---|---|
| Drafts, validation and test results (`config_items`) | Yes | Never |
| Published versions and activations | Yes | Copied on publish (same ids) |
| Delivery records (`config_publications`) | Yes | Never |
| Audit of configuration actions | Where the action happened (home) | — |
| Test preview figures | Counts from the region the person works in, not stored outside the draft | — |

**Phase 3 is accepted.** Decisions CSP-D-129 to CSP-D-133 were accepted on 2026-12-15. Phase 4 starts only when
you ask for it.
