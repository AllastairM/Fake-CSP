# V2 Phase 7 completion report: Health Score Studio

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6.
Date: 2026-12-20.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-7-health-studio` | `main` at 8b92707 (Phase 6 accepted, PR #39) |

Committed on the branch; not pushed, no pull request. Fake-CRM and the contract are unchanged.

## 1. Phase name and status

V2 Phase 7, Health Score Studio (V2 guide §7).

**Built; stopped at the gate for acceptance.** Every gate criterion passes in the test suite (section 12). Decisions
CSP-D-159 to CSP-D-163 are proposed and need the project owner's acceptance. It ran on the mock database (and the local
MongoDB for the real-database tests).

## 2. Requirements addressed

| Requirement (PRD §5.3, architecture §11.4) | Where |
|---|---|
| Create and maintain multiple health models | V1's models, kept (`services/health_models.py`) |
| Categories, subcategories (criteria), weights, criteria, thresholds, missing-data behaviour | V1's editor, kept; the engine's validation now also checks the shape of everything stored (CSP-D-159) |
| Approved signals from a controlled catalogue | `health_signals.SIGNALS` with each input's source, data class and refresh interval; the Signal catalogue page shows availability per source and which live versions use each input |
| Scoping to segments, products, lifecycle stages | Scope (lifecycle stage, industry, region, product and, new, company size), priority and default are part of the draft and go live on publication (CSP-D-160) |
| Preview scores; compare with the active model; accounts whose score or status would change | `services/health_simulation.py`: the proposal and the live models side by side for every account the change can touch, with counts and the changed accounts (CSP-D-162). V1's sample preview is kept |
| Publish, version, roll back | Publishing from a simulation; rollback publishes an earlier version's content as a new version (`health_models.rollback`) |
| Start from templates without changing the live model | `services/health_templates.py`: five templates; a new model from a template, or a template loaded into an existing draft, changes nothing live |
| Validate weights, thresholds and rule references | V1's checks plus the shape check and scope rules; warnings for dead rules, inputs refreshed less often than the stale limit, unavailable inputs and an empty scope |
| Missing, stale or unavailable signals handled explicitly | V1's missing and stale handling, plus `unavailable` for CRM sources the tenant does not have (CSP-D-161) |
| Same inputs and model version give the same score | The engine was already pure; simulations are fingerprinted, and `health.replay` recomputes any stored score from the record alone |
| Score history keeps the model version | V1's `model_id` and `model_version` on every score, plus `model_version_id` from now on |
| No arbitrary code or direct database query in rules | `health_engine.shape_errors`, run before anything reads a spec, on publish, simulate and in each receiving region (CSP-D-159) |
| Model changes never silently rewrite history | Versions are insert-only and rollback adds a version; tests compare every stored score before and after |

## 3. Files created

- `src/csp/services/health_simulation.py`: simulation against the live models, its storage, and the check that a
  publication rests on a simulation of exactly what goes live.
- `src/csp/services/health_templates.py`: the five templates.
- `src/csp/web/templates/health_simulation.html`: the simulation page with the publish form.
- `src/csp/web/templates/health_signals.html`: the signal catalogue page.
- `tests/test_health_studio.py`: 32 tests (section 8).
- `docs/v2/phase-7/PHASE_7_REPORT.md`: this report.

## 4. Files modified

- `services/health_engine.py`: shape check (`shape_errors`), scope rules (`scope_errors`), `warnings`, `spec_hash`;
  `evaluate` takes the unavailable inputs; `Signal` gains `source` and `freshness_days`.
- `services/health_signals.py`: catalogue sources and data classes, `unavailable`, `availability`.
- `services/health_models.py`: home-region guard, scope in the draft (`placement`, `filled`), templates and copies,
  publication through a simulation, `rollback`, one default model moved on publication, `health_publications` queue;
  the starter model is made in the home region only.
- `services/health.py`: scoring passes the unavailable inputs, records `model_version_id`, leaves unavailable inputs out
  of critical-input alerts; `replay`.
- `config_studio/fanout.py`: `deliver_health` (insert-only version copy, refused unless valid; newer header only;
  regional models retired; region rescoring), in `deliver_all`.
- `db/migrations/__init__.py`: step 8 `health_studio`.
- `migration/plan.py`: `health_publications` and `health_simulations` (not copied from V1).
- `web/health_routes.py` and `health_model.html`, `health_model_version.html`, `health_models.html`: simulate, publish
  from a simulation, rollback, templates, scope in the draft with company size, warnings, read-only outside the home
  region, pending fan-out.
- Docs: `DECISIONS.md` (CSP-D-159 to CSP-D-163), `DATA_MODEL.md`, the V2 guide's Phase 7 status, `CLAUDE.md`.
- Tests changed in `test_health.py`: the seeded version's spec now carries its scope (default, priority 999); Novagen's
  coverage is 53% rather than 45% because the fixture's CRM has no support summaries, which are now unavailable rather
  than missing (CSP-D-161; score and status unchanged); the scope message says "scope"; the page test publishes after
  saving a scope (CSP-D-160).

## 5. Database and schema changes

Step 8 `health_studio`: for each model, the draft gains `scope`, `priority` and `is_default` from the model's live
assignment (so nothing shows as unpublished), `assignment` gains `employee_bands`, and the model gains `rev` and
`current_version_id`. Indexes on `health_publications` and `health_simulations`. Published versions and stored scores
are not touched. Fields are listed in `DATA_MODEL.md` ("Changed in V2 Phase 7").

## 6. API and integration changes

- New pages and form posts (all CSRF-protected, server-rendered): `/health/signals`,
  `POST /health/models/{id}/simulate` (draft, or `version` for a rollback), `/health/models/{id}/simulations/{sim}`,
  `POST /health/models/{id}/rollback`, `POST /health/models/{id}/template`. `POST /health/models` takes
  `start=template:<key>` or `copy:<id>`; `POST /health/models/{id}/publish` takes `simulation_id`;
  `POST /health/models/{id}/assignment` now saves into the draft.
- No CRM call or contract change. The CRM health summary (contract writes) still carries the model id and version.

## 7. Tests executed

- `ruff check src tests scripts`
- `pytest` (full suite) and `CSP_TEST_VIA_MIGRATION=1 pytest`, with `FAKE_CRM_SRC` and
  `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set
- `pip_audit -r requirements.txt`
- A manual pass in the browser on the development server as the synthetic CS Ops user: the signal catalogue
  (support inputs shown as unavailable), a draft with stricter thresholds (warnings shown), its simulation (7 of 26
  accounts worse, each with its badge and word), publishing version 2 from it, and rolling back to version 1 as
  version 3. No console errors.

## 8. Tests passed and failed

Run with `FAKE_CRM_SRC` and `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set, so no test skips.

| Run | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|
| `pytest` | 986 | 986 | 0 | 0 | 0 |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | 986 | 986 | 0 | 0 | 0 |

- `tests/test_health_studio.py`: 32 tests (954 at the end of Phase 6, plus these 32).
- `ruff check src tests scripts`: all checks passed.
- `pip_audit -r requirements.txt`: no known vulnerabilities found.

## 9. Security and data-residency implications

- **Permissions.** No new security object: simulating, publishing, rolling back and templates need `health_model` write
  (CS Ops); reading models, versions, simulations and the catalogue needs `health_model` read (executives, CS leaders,
  managers), as in V1. ROLE_MAPPING is unchanged. A simulation page lists only the accounts the viewer's CRM grant
  shows.
- **No code in rules.** The shape check refuses every key, operator and value outside the documented form, including
  `$` operators and nested documents, wherever a spec is read; a receiving region refuses an invalid copy.
- **Stored data.** Simulations keep account ids and CSP scores only (no CRM field), at most 500 rows, in the home
  region. Commercial input values stay hidden from people without the class, as in V1.
- **History.** Published versions and stored scores are never updated; rollback adds a version.

## 10. Cross-repository changes required

None.

## 11. Outstanding issues and risks

- **Decisions to accept:** CSP-D-159 to CSP-D-163. CSP-D-160 changes V1 behaviour: saving a scope no longer rescores at
  once, it waits for publication.
- **Simulation size.** A simulation scores the affected accounts synchronously in the request (26 in the fixture).
  At the 50,000-customer target (CSP-D-153) it needs to become a background job; Phase 9's load test should cover it.
- **Region coverage.** A simulation covers the home region's accounts only; other regions' accounts change when the
  version arrives there, without a simulation of their own (CSP-D-112 keeps their data in their region).
- **Fan-out infrastructure.** As for configuration and surveys, the cross-region access the copy uses is not in the AWS
  templates yet (CSP-D-154).
- **Unavailable sources** are detected per region from the CRM cache (no record of the object at all); a CRM that stops
  sending an object keeps its old records, so those inputs turn stale rather than unavailable.
- **Catalogue changes** stay code changes (CSP-D-159); tenants cannot add inputs.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| Simulations are deterministic | Pass | `test_simulation_is_deterministic_stores_no_scores_and_predicts_the_publication` (same moment, same rows and fingerprint; scoring for real afterwards gives what it predicted), `test_unavailable_inputs_are_left_out_not_scored_zero`; V1 `test_health_engine.py` |
| Historical scores keep their model version | Pass | `test_rollback_adds_a_version_and_history_keeps_its_model_version` (every earlier score and version unchanged after publish and rollback), `test_a_stored_score_replays_to_the_same_result`, `test_step_8_moves_the_scope_into_the_draft_and_leaves_history_alone` |
| No arbitrary code or queries in rules | Pass | `test_anything_but_plain_rules_is_refused` (14 cases), `test_a_published_spec_that_is_not_plain_rules_never_goes_live`, `test_a_region_refuses_a_version_that_is_not_plain_rules` |
| Controlled signal catalogue | Pass | `test_every_signal_names_its_source_class_and_freshness`, `test_studio_pages` |
| Segment and lifecycle scoping | Pass | `test_scope_is_published_with_the_rules`, `test_a_version_from_before_phase_7_keeps_the_models_scope` |
| Simulation against the active model; publish; rollback | Pass | `test_publishing_rests_on_a_simulation_of_exactly_what_goes_live`, `test_rollback_adds_a_version_and_history_keeps_its_model_version`, `test_studio_pages` |
| Templates without changing the live model | Pass | `test_templates_are_valid_and_change_nothing_live` |
| Validation of weights, thresholds, references | Pass | `test_weights_thresholds_and_references_are_checked`, `test_warnings_flag_dead_rules_late_data_and_an_empty_scope` |
| V1 behaviour preserved | Pass | The V1 health suites in both modes (assertions changed as in section 4) |

## 13. Isolation tests (V2 extra)

- `test_a_simulation_from_another_tenant_is_not_found`: another tenant's simulation id is not found under either
  tenant's model, and nothing is stored in this tenant.
- V1's `test_a_record_id_from_another_tenant_is_not_found` still covers models.
- `test_only_cs_ops_simulate_publish_and_roll_back`: leaders and CSMs cannot simulate, roll back or load templates;
  leaders read a simulation without a publish button; CSMs cannot open the studio pages.
- The whole suite also ran with every tenant migrated from V1 (section 8).

## 14. Migration steps added (V2 extra)

- Step 8 `health_studio`, run in every tenant database by the normal runner
  (`test_step_8_moves_the_scope_into_the_draft_and_leaves_history_alone` and the migration mode run).
- The V1-to-V2 migration plan lists `health_publications` and `health_simulations` as not copied (V1 has neither).

## 15. Residency per region (V2 extra)

- Models, versions, templates and simulations are authored in the home region; versions and model headers are copied
  to each other region, which validates them and rescores its own accounts
  (`test_models_change_in_the_home_region_and_reach_every_region`). Models and versions hold no customer data.
- Simulations stay in the home region and cover its accounts only.
- Scores, current health, alerts and the queue stay in the account's region database, as in V1.
