# V2 Phase 9 completion report: Roles, automations and playbooks

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6, and each feature's status in the
seven terms of the PRD change addendum of 2026-12-21 (CSP-D-175).
Date: 2026-12-23.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-9-roles-automations-playbooks` | `main` at d3d3383 (addendum decisions merged, PR #43) |

Merged in PR #49; rehearsed in us-east-2 on 2026-12-24. Fake-CRM and the contract are unchanged.

## 1. Phase name and status

V2 Phase 9, Roles, automations and playbooks (V2 guide, added by CSP-D-179; builds CSP-D-169 to CSP-D-172 and
CSP-D-176, CSP-D-177).

**Built, tested, merged (PR #49) and rehearsed; the gate is passed.** Every in-process and end-to-end criterion
passes (section 12), and CI on PR #49 passed (lint, tests and audit; real MongoDB; Playwright). The project owner
accepted CSP-D-181 to CSP-D-186 as built, with no changes, on 2026-12-24, and chose to accept the gate once each
workflow was verified in the us-east-2 rehearsal (CSP-D-175). The rehearsal ran on 2026-12-24: all 14 Playwright
workflow tests passed against it ([evidence](evidence/rehearsal-us-east-2-2026-12-24.md)), and it was removed the
same day.

## 2. Requirements addressed

| Requirement | Where |
|---|---|
| CS Leader, CS Manager and CS Ops: full write on every CSP object on every account; admin-only objects unchanged (CSP-D-170) | `security.py` `_MATRIX` and `FULL_ACCESS_ROLES`; ROLE_MAPPING §6; role checks and messages in health, alerts, risk plays, success plans, saved views, work queue, intelligence settings, playbook pages |
| Sales removed, with a migration for existing memberships (CSP-D-171) | `ROLES` without `sales`; `ControlPlane.retire_unknown_roles`; `Platform.context_for_user` refuses unknown roles; tenant migration step 10; seed; ROLE_MAPPING §1, §3, §5 (CSP-D-181) |
| Every user gets every survey action; sends only to accounts they can see; respondent identity still restricted (CSP-D-169, CSP-D-172) | Survey cells W for every role; the existing grant checks in `survey_sends`; `SURVEY_IDENTITY` unchanged |
| A `paused` survey state | `surveys.set_paused`, `is_paused`; held messages and reminders in `survey_sends`; Pause and Resume on the survey page (CSP-D-185) |
| Automations: schedule triggers | `automations.schedule_from_form`, `latest_slot`, `run_schedules` (hourly worker job), the editor's schedule fields (CSP-D-182) |
| Automations: if/else branches | `else_actions` ("Otherwise") in the definition, the editor, frozen versions and runs (`branch`) |
| Automations: template library, duplicate, archive | `services/automation_library.py` (six templates), `from_template`, `duplicate`, `set_archived`; the library on the automation page |
| Automations: immutable versions, each run naming its version | Frozen `automation_versions` (now with `else_actions`); runs keep `version` (`version_label` for tests) |
| Automations: a test run that holds outbound actions | `automations.test_run` and `_do_test`; test runs on the automation page and the run page (CSP-D-183) |
| Playbooks checked end to end against addendum §4, gaps closed | Unpublish; test launch of the draft or the published version; blockers on the execution page; test executions left out of reports and running counts (CSP-D-183, CSP-D-184) |
| Authorization through the UI and the API | `/api/v1` automations and playbooks (CSP-D-186); tests through pages, API and browser |
| Persistence across sign-out and restart | `test_configuration_and_runs_survive_sign_out_and_restart` |
| Playwright end-to-end job (CSP-D-176) | `tests/e2e/`, the `e2e` CI job, `playwright==1.66.1` in `requirements-dev.txt` |
| Rehearsal verification (CSP-D-175) | `evidence/rehearsal-us-east-2-2026-12-24.md`; `CSP_E2E_BASE_URL` in `tests/e2e/conftest.py` |

## 3. Files created

- `src/csp/services/automation_library.py`: the six starter automations and their validation.
- `tests/test_phase9.py`: 25 test functions (39 test cases with the role parameters).
- `tests/e2e/conftest.py`, `tests/e2e/test_phase9_workflows.py`: the end-to-end harness (a real server with the
  synthetic seed and fake CRM, headless Chromium) and 5 workflow tests (14 cases).
- `docs/v2/phase-9/PHASE_9_REPORT.md` (this report).
- `docs/v2/phase-9/evidence/rehearsal-us-east-2-2026-12-24.md`: the rehearsal's deployment, checks, workflow results
  and removal.

## 4. Files modified

- `src/csp/security.py`: the matrix (CSP-D-170), `FULL_ACCESS_ROLES`, no `sales`.
- `src/csp/tenancy/control.py`, `src/csp/tenancy/platform.py`: membership retirement and the sign-in check.
- `src/csp/seed.py`: the two sales users removed.
- `src/csp/services/automations.py`: schedules, else branch, templates, duplicate, archive and restore, `problems`,
  test runs, schedule runs, `test_accounts`, archived filter.
- `src/csp/services/executions.py`: test executions (`test_launch`, held steps), `blockers`.
- `src/csp/services/playbooks.py`: `unpublish`; archive and restore states; test executions not counted.
- `src/csp/services/surveys.py`, `survey_sends.py`: the paused state.
- `src/csp/services/reports.py`: test executions left out.
- `src/csp/services/health.py`, `health_alerts.py`, `risk_plays.py`, `success_plans.py`, `saved_views.py`,
  `survey_inapp.py`, `survey_questions.py`, `workqueue.py`: role checks and messages for the three full roles.
- `src/csp/integration/worker.py`: scheduled automations in the hourly job.
- `src/csp/db/migrations/__init__.py`: step 10.
- `src/csp/web/api.py`, `src/csp/web/app.py`: the JSON API; JSON 403 for a missing CSRF header.
- `src/csp/web/automation_routes.py`, `playbook_routes.py`, `survey_routes.py`, `customer_routes.py`,
  `prompt_routes.py` and the templates `automation.html`, `automation_form.html`, `automation_run.html`,
  `playbook_builder.html`, `playbook_execution.html`, `survey_builder.html`, `surveys.html`, `_surveys.html`,
  `intelligence_settings.html`.
- `docs/phase-1/ROLE_MAPPING.md` (§1, §3, §5, §6), `docs/DECISIONS.md` (CSP-D-181 to CSP-D-186).
- `.github/workflows/ci.yml` (the `e2e` job), `requirements-dev.txt`.
- After the merge, for the rehearsal: `tests/e2e/conftest.py` runs the same tests against a deployed address when
  `CSP_E2E_BASE_URL` is set (dev sign-in there, its self-signed certificate accepted, longer timeouts);
  `tests/e2e/test_phase9_workflows.py` gives the scheduled automation a unique name, so a rerun on the same
  database does not hit the name rule.
- Tests updated for the new roles: `test_automations`, `test_dashboards`, `test_intelligence`,
  `test_phase10_security`, `test_phase8_pages`, `test_real_mongo`, `test_renewals_expansion`, `test_reports`,
  `test_security`, `test_seed_and_pages`, `test_survey_pages`.

## 5. Database and schema changes

- Step 10 `roles_automations_playbooks`: deactivates `sales` users (keeps `removed_role`); adds `else_actions: []` and
  `last_slot: None` to automations; marks earlier matched runs `branch: "then"` and every earlier run `test: false`;
  indexes on runs by automation and test flag, automations by status and trigger type, executions by test flag.
- New fields: `automations.else_actions`, `last_slot`, `template_key`, `copied_from`, `trigger.schedule`;
  `automation_runs.branch`, `test`, `run_by`, `version_label`, `definition` (test runs only);
  `playbook_executions.test`, `graph` (draft tests only); `playbook_templates.unpublished_at`, `unpublished_by`;
  `surveys.paused_at`, `paused_by` and the status `paused`.
- Control plane: `tenant_memberships.retired_role` on disabled memberships.
- Published automation versions, survey versions and playbook versions are not rewritten.

## 6. API and integration changes

- `/api/v1` automations and playbooks (CSP-D-186): session sign-in, `X-CSRF-Token` header for writes, JSON errors 401,
  403, 404, 422. `GET /api/v1/me` now returns the CSRF token.
- No change to the CRM contract or the CRM client. Test runs never call the CRM: CRM writes are held.

## 7. Tests executed

- `ruff check src tests scripts`
- `pytest` (full suite) and `CSP_TEST_VIA_MIGRATION=1 pytest`
- `CSP_TEST_MONGODB_URI=mongodb://localhost:27017 pytest -m "real_mongo or performance"`
- `CSP_E2E=1 pytest tests/e2e` (Playwright, headless Chromium, against a local server with the synthetic seed)
- `CSP_E2E=1 CSP_E2E_BASE_URL=https://<LoadBalancerDns> pytest tests/e2e` (the same tests against the us-east-2
  rehearsal)
- `pip_audit -r requirements.txt` and `pip_audit -r requirements-dev.txt`

## 8. Tests passed and failed

| Run | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|
| `pytest` | 1080 | 1053 | 0 | 0 | 27 |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | 1080 | 1053 | 0 | 0 | 27 |
| `CSP_TEST_MONGODB_URI=mongodb://localhost:27017 pytest -m "real_mongo or performance"` | 16 | 16 | 0 | 0 | 0 |
| `CSP_E2E=1 pytest tests/e2e` (Playwright, headless Chromium) | 14 | 14 | 0 | 0 | 0 |
| The same against the us-east-2 rehearsal (2026-12-24) | 14 | 14 | 0 | 0 | 0 |

- The 27 skips in the first two runs are the 14 browser tests (they run with `CSP_E2E=1`, fourth row) and the 13
  real-MongoDB and performance tests (no `CSP_TEST_MONGODB_URI` in those runs; they ran against the local MongoDB
  8.0 server in the third row).
- `tests/test_phase9.py`: 39 test cases. The rest of the growth since Phase 8 (1032) is the browser tests; the
  parametrized cases for the removed sales users are gone.
- The first full run after the role change failed 57 tests. All but the two below asserted the V1 permissions that
  CSP-D-170 to CSP-D-172 replace (for example "CS managers read playbook templates only", "only CS Ops edit health
  models", "a CSM cannot create a survey", sales users); each was updated to the new rule with a comment naming
  the decision. Two were real findings: the survey outbox and the pending survey requests listed every account's
  data once every role could open them (fixed; section 9).
- `ruff check src tests scripts`: all checks passed.
- `pip_audit -r requirements.txt` and `pip_audit -r requirements-dev.txt` (Playwright included): no known
  vulnerabilities found.

## 9. Security and data-residency implications

- **Wider write access, by decision.** CS Leaders, CS Managers and CS Ops can now change every CSP object on every
  account their CRM grant shows (CSP-D-170). The CRM still decides which accounts each person sees; nothing widens
  what the CRM returns. Admin-only objects (configuration, users, audit, email and AI connections) still need the
  administrator flag.
- **Sales.** No path signs a `sales` membership in: the control plane disables them, the sign-in refuses unknown roles,
  and tenant users are deactivated. Records are kept for the audit trail (CSP-D-181).
- **Test runs.** Nothing leaves the CSP during a test: no email, survey, CRM write, escalation or owner change. Tasks
  and notifications go to the tester only and are marked as tests (CSP-D-183).
- **Scheduled automations** run with the permissions of the person who activated them, checked at each run, on
  customer accounts only, at most 5,000 per slot.
- **API.** The same `csp.security` checks and access grant as the pages; writes need the CSRF header; nothing new is
  logged (no bodies).
- **Survey pause** stops contact with customers at once; answers already given are kept. Respondent identity rules
  are unchanged (CSP-D-169).
- **Survey pages opened to every role.** Updating the old tests showed that two survey views listed data across all
  accounts and had relied on being open only to CS Ops and leaders: the outbox (recipients of every message) and the
  requests waiting for a decision. Both now show and act on visible accounts only
  (`test_outbox_and_requests_show_only_visible_accounts`). Tenant-wide survey settings and branding are now editable
  by every role, as CSP-D-172 says ("every survey action").
- **Residency.** Automations, runs and executions stay in the region's database; survey pause and resume reach other
  regions with the survey header through `fanout`, as archive does. No new cross-region data.

## 10. Cross-repository changes required

None. Fake-CRM and the contract are unchanged. CRM users with `vp_sales`, `ae` or `sdr` simply have no CSP role.

## 11. Outstanding issues and risks

- **Rehearsal (gate item): done** on 2026-12-24 and removed the same day. 14 of 14 workflow tests passed against
  it. The first full run passed 11: the schedule test reused a fixed automation name already present from the run
  before, and the name rule refused it; the test now uses a unique name.
- **First start of a new cell (found in the rehearsal, not Phase 9 workflows).** Two web tasks seeding an empty
  database at once: one hit the unique health-model name and exited, and ECS replaced it. The worker's first
  `revenue` run failed with `Invalid` and succeeded on its retry 15 minutes later, so `/readyz` was 503 until then.
  Both cleared on their own; a guard in `health_models.ensure_default` and the cause of the revenue failure are
  follow-ups.
- **Rehearsal credentials.** CloudFormation no longer accepts the `aws login` session for the resources it creates,
  so the rehearsal used a CloudFormation service role created for it and deleted afterwards (evidence file).
- **Decisions:** CSP-D-181 to CSP-D-186 accepted by the project owner as built, 2026-12-24.
- **Deviation from CSP-D-171's wording:** "removes `sales` memberships" is built as disable and deactivate, keeping
  the records (CSP-D-181, accepted).
- **CS Manager scope in the fake CRM.** The fixture still gives a `cs_manager` only the CRM's csm scope (open item
  C14), so Erik Lund writes everywhere only on the accounts he can see. That is the CRM's rule working as intended.
- **Schedules** do not back-fill missed slots, and the audience is capped at 5,000 accounts per slot.
- **Playwright** runs locally on Windows and in the new CI job on Linux; the CI job passed on PR #49.
- **Manual pass:** short. On the development server as the synthetic CS Manager (Erik Lund): the automation page
  and its template library; a draft from the health-drop template; a test run on a visible account, which took the
  "otherwise" branch (a test event carries no health status), notified Erik only and showed the Test badge. The pass
  found that the test-account picker showed account ids instead of names; fixed (`test_accounts` reads
  `display_name`). Everything else was driven by Playwright.
- **A test event carries no event values**, so conditions on `event.*` fields do not hold in a test run; the
  "Check conditions" dry run shows why. Letting the tester set event values is a possible follow-up.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| Addendum §3.1 for a CS Leader, a CS Manager and a CS Ops user: create, save, edit, test, activate, deactivate | Pass | `test_automation_lifecycle_for_each_full_role` (×3), `test_automation_pages_for_each_full_role` (×3), `test_api_automations_for_each_full_role` (×3), e2e `test_automation_from_template_test_activate_archive` and `test_automation_with_schedule_and_otherwise_branch_from_the_editor` (×3 each) |
| §3.1: a valid automation runs against a controlled test event and records its result | Pass | `test_a_test_run_holds_outbound_actions`, the test runs above |
| §3.1: invalid triggers, conditions or actions refused with clear messages | Pass | `test_else_actions_need_a_condition`, `test_every_library_template_makes_a_valid_draft`, Phase 8's `test_definition_is_validated` |
| §3.1: failed runs visible with actionable errors; retry safe and idempotent | Pass | Phase 8's automation run and retry tests (unchanged, passing); test runs refuse retry |
| §4.1 for each of the three roles: create, edit, validate, publish; launch on a test account | Pass | `test_playbook_lifecycle_for_each_full_role` (×3), `test_api_playbooks_for_each_full_role` (×3), e2e `test_playbook_duplicate_test_publish_launch_unpublish` (×3) |
| §4.1: steps persist, branches take the expected path, blocked steps visible, version kept | Pass | Phase 8 playbook suite (unchanged, passing); `blockers` in the lifecycle tests; executions keep `version_id` |
| Authorization through the UI and the API | Pass | `test_full_access_roles_write_every_csp_object`, `test_other_roles_keep_their_scope`, `test_automation_pages_refuse_other_roles`, `test_api_refuses_other_roles_and_missing_csrf`, e2e `test_a_csm_cannot_open_automation_editing`, `test_security` |
| Configurations and runs persist across sign-out and restart | Pass | `test_configuration_and_runs_survive_sign_out_and_restart` |
| Each workflow has a Playwright test | Pass | `tests/e2e/test_phase9_workflows.py` |
| Each workflow verified in a us-east-2 rehearsal | Pass | `evidence/rehearsal-us-east-2-2026-12-24.md`: 14 of 14 Playwright tests against the rehearsal |

## 13. Isolation tests (V2 extra)

- The whole suite ran with every tenant migrated from V1 (section 8), including the Phase 9 tests.
- The API and pages resolve the tenant through `tdb(request)` as before; the existing cross-tenant tests
  (`test_tenancy`) pass with the new endpoints in place.
- `test_sales_role_is_gone`: a retired membership cannot enter its tenant.

## 14. Migration steps added (V2 extra)

- Step 10 `roles_automations_playbooks` (section 5), idempotent (`test_migration_step_10` runs it twice).
- Control plane: `retire_unknown_roles` runs with `ensure_schema` on every start.

## 15. Residency per region (V2 extra)

- No new cross-region path. Automations, their versions and runs, and playbook executions live in each region's
  database. A survey's paused state travels with its header through `fanout`.

## 16. Feature status in the addendum's seven terms (CSP-D-175)

S = specified, I = implemented, A = automated-tested, M = manually tested in development, G = merged,
D = deployed (rehearsal), V = verified in the running application.

| Feature | S | I | A | M | G | D | V | Playwright test |
|---|---|---|---|---|---|---|---|---|
| Full write for CS Leader, CS Manager, CS Ops | Yes | Yes | Yes | Yes (CS Manager, short pass) | Yes | Yes | Locally, in CI and in the rehearsal (Playwright) | all tests in `test_phase9_workflows.py`, run as the three roles |
| Sales removed | Yes | Yes | Yes | No | Yes | Yes | No | — (no page to show; covered in-process) |
| Survey actions for every user; paused state | Yes | Yes | Yes | Playwright only | Yes | Yes | Locally, in CI and in the rehearsal (Playwright) | `test_survey_pause_and_resume` |
| Automation schedules and if/else | Yes | Yes | Yes | Playwright only | Yes | Yes | Locally, in CI and in the rehearsal (Playwright) | `test_automation_with_schedule_and_otherwise_branch_from_the_editor` |
| Automation templates, duplicate, archive, versions | Yes | Yes | Yes | Templates only (short pass) | Yes | Yes | Locally, in CI and in the rehearsal (Playwright) | `test_automation_from_template_test_activate_archive` |
| Automation test run (outbound held) | Yes | Yes | Yes | Yes (short pass) | Yes | Yes | Locally, in CI and in the rehearsal (Playwright) | `test_automation_from_template_test_activate_archive` |
| Playbook unpublish, test launch, blockers | Yes | Yes | Yes | Playwright only | Yes | Yes | Locally, in CI and in the rehearsal (Playwright) | `test_playbook_duplicate_test_publish_launch_unpublish` |
| Automation and playbook JSON API | Yes | Yes | Yes | No | Yes | Yes | No | — (API tests in `test_phase9.py`) |

D for every row: deployed in the us-east-2 rehearsal of 2026-12-24 (`main` at ce0eeb1). V "No" for the sales role and
the API: the rehearsal did not exercise them; their in-process tests do.

Merged in PR #49. CSP-D-181 to CSP-D-186 accepted by the project owner on 2026-12-24. Rehearsed in us-east-2 on
2026-12-24 with every workflow verified, which completes the gate on the terms the owner set.

**STOP.** V2 Phase 9 is complete. Phase 10 starts only when the project owner asks.
