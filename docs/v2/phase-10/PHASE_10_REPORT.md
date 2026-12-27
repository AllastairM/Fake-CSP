# V2 Phase 10 completion report: Survey results in the CRM

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6, and each feature's status in the
seven terms of the PRD change addendum of 2026-12-21 (CSP-D-175).
Date: 2026-12-24; browser tests and the us-east-2 rehearsal added 2026-12-26.

| Repository | Branch | From |
|---|---|---|
| Fake-CRM | `feature/survey-results-from-csp` | `main` at 1688efd |
| Fake-CSP | `feature/v2-phase-10-survey-projection` | `main` at c9e4049 (Phase 9 rehearsal and first-start fix merged) |

Both branches merged on 2026-12-25 (Fake-CRM PR #25 first, then Fake-CSP PR #53). The CRM side was built first, as
the contract rule asks (contracts README, CSP-D-125 precedent). The Playwright tests and the rehearsal evidence of
2026-12-26 are on `feature/v2-phase-10-e2e-rehearsal`, from `main` at 93842e2.

## 1. Phase name and status

V2 Phase 10, Survey results in the CRM (V2 guide; builds CSP-D-173 and CSP-D-174, Fake-CRM D-19, D-20 and D-26,
addendum §6, CRM PRD §8.10 FR-087 to FR-091).

**Built, merged, tested in the browser and rehearsed in us-east-2; gate accepted by the project owner on 2026-12-27,
with CSP-D-187, CSP-D-188 and Fake-CRM T-32.** Every gate criterion passes in-process
(section 12); the CSP workflows also pass in Playwright against a us-east-2 rehearsal, and the path into the CRM's
pages passes in a cross-app Playwright test against the real Fake-CRM run locally (section 8,
[evidence](evidence/rehearsal-us-east-2-2026-12-26.md)). The project owner accepted the two readings of the decisions (section 11, items 1
and 2) and chose to keep the survey answer screening (item 3, CSP-D-189) on 2026-12-24.

## 2. Requirements addressed

| Requirement | Where |
|---|---|
| A fourth contract write: survey header and survey result, idempotent, versioned (CSP-D-173; FR-087) | Contract 1.5.0 (`PUT /surveys/{id}`, `PUT /survey-results/{id}`, `GET /survey-sync/versions`); CRM `services/csp_surveys.py`; CSP `services/survey_projection.py`, outbox kinds `survey`, `survey_result` |
| Stable ids, no duplicates, an older event never overwrites a newer one (FR-087) | Results keyed by the CSP invitation (`sdi_`) or response (`srr_`) id; per-record version (`projection_versions`); CRM conditional upsert with 409 `version_conflict`; CSP fingerprint so an unchanged record is never queued again |
| Results on account, site and contact pages, marked as managed by Fake CSP, with last sync and stale or failed status (FR-088) | CRM account page Surveys tab (account and site), contact page section; `_survey_results.html`; `csp_surveys.sync_status` |
| Anyone who can see the account sees results and free text (D-19; FR-089) | `account_results` after `get_account`'s scope check; UI tab and `GET /api/v1/accounts/{id}/survey-results` |
| Respondent contact only for CEO, COO, VP Sales, VP Marketing, VP CX and Operations; anonymous never (D-20) | `csp_surveys.IDENTITY_ROLES`, `can_see_respondent`; contact page and `GET /api/v1/contacts/{id}/survey-results` refuse other roles; hidden results carry no contact (rejected with 422 by the CRM; never built by the CSP) |
| Every CRM write to survey data refused, UI and API, no write back (FR-090) | No UI form or route writes survey data; `/api/v1` write methods on survey paths answer 403 for every role (admins included) and are audited (`survey_write_refused`); service writes are integration-only (`SERVICE_WRITES["survey_projection"]`) |
| Each sync recorded with source, destination, time, status and error; retry and reconciliation; failures visible to admins and retryable (FR-091) | CRM: `sync_events` under a new connector `csp_surveys` (Integrations page, error queue, Retry becomes a re-send request); CSP: outbox outcomes audited, survey page "Results in the CRM", Integration health Retry, `survey_reconcile` job |
| Respondents told not to include health information (CSP-D-174) | Fixed notice appended to every invitation and reminder (`survey_sends.RESPONDENT_NOTICE`); the survey form already says so |
| CLAUDE.md "three writes" becomes four | Fake-CSP `CLAUDE.md`, `contracts/README.md`, contract description; Fake-CRM connector comment |

## 3. Files created

- Fake-CRM: `src/crm/services/csp_surveys.py`, `src/crm/web/templates/_survey_results.html`,
  `tests/test_csp_surveys.py`.
- Fake-CSP: `src/csp/services/survey_projection.py`, `tests/test_survey_projection.py`, this report.

## 4. Files modified

- Fake-CRM: `contracts/csp-service-api/openapi.yaml` (1.5.0), `docs/DECISIONS.md` (T-32), `src/crm/db.py`
  (indexes), `security.py` (`SERVICE_WRITES`), `services/csp_api.py` (contract version), `services/integrations.py`
  (connector, re-send on Retry, staleness from last contact), `web/api.py` (reads, write refusal),
  `web/routes_records.py`, `web/service_api.py` (routes), templates `account_detail.html`, `contact_detail.html`,
  `integrations.html`, `tests/test_csp_service_api.py` (version).
- Fake-CSP: `CLAUDE.md`, `contracts/README.md`, `contracts/crm-api/openapi.yaml` (exact copy of the CRM's),
  `docs/DECISIONS.md` (CSP-D-188, CSP-D-189), `crm_client/__init__.py`, `http.py`, `fake.py`, `db/migrations/__init__.py`
  (step 11), `integration/outbox.py`, `status.py`, `worker.py` (two jobs), `residency.py`,
  `services/survey_responses.py` (hook), `survey_sends.py` (notice), `web/survey_routes.py`, templates
  `survey_builder.html`, `integration_health.html`, `migration/plan.py` and `migration/v1.py` (V1-to-V2 routing of
  the new records), `tests/test_live_crm.py`, `tests/test_contracts.py` (four writes), `tests/test_migration.py`
  (survey counters are keyed by invitation or response, not account).

## 5. Database and schema changes

- CRM: collections `survey_projections` and `survey_results` (indexes on account, site, contact, survey, status);
  `sync_events` entries for connector `csp_surveys`, with `retry_requested_at` and status `resolved`;
  `integrations.csp_surveys.last_contact_at`.
- CSP: `crm_outbox.record_id`; collection `survey_projection_state` (record id, kind, fingerprint, version,
  account, survey, outbox id, status, error, day queued). Tenant migration step 11 `survey_projection` sets
  `record_id` on older entries and creates the indexes.
- V1-to-V2 migration plan: `survey_projection_state` goes by account (survey headers to the home region); a survey
  result's projection counter goes with its invitation's or response's account; survey header counters and outbox
  entries go to the home region (`plan.home_only`).

## 6. API and integration changes

Contract 1.5.0, additive (minor bump); 1.4.0 clients are unaffected. The CRM side exists (this phase's Fake-CRM
branch). Fake-CRM publishes the contract and the CSP keeps an exact copy (`test_fake_crm_publishes_this_exact_contract`
passes). CRM user API: two read endpoints and the write refusal.

## 7. Tests executed

- Fake-CRM: `pytest` (whole suite), `ruff check src tests`.
- Fake-CSP: `pytest` with Fake-CRM's branch on `FAKE_CRM_SRC` (whole suite, including `test_live_crm.py`), the same
  with `CSP_TEST_VIA_MIGRATION=1`, `ruff check src tests scripts`, `pip_audit -r requirements.txt` in both
  repositories.
- Fake-CSP Playwright (`tests/e2e`, CSP-D-176): locally, with the cross-app fixture `crm_pair` (the real Fake-CRM and a
  CSP in `CRM_MODE=http`, both as servers); and against the us-east-2 rehearsal (CSP-D-175).

## 8. Tests passed and failed

| Run | Result |
|---|---|
| Fake-CRM `pytest` | 167 passed (21 new in `test_csp_surveys.py`) |
| Fake-CRM `ruff check src tests` | clean |
| Fake-CSP `pytest`, Fake-CRM branch on `FAKE_CRM_SRC` | 1069 passed, 27 skipped (was 1056 and 27 at Phase 9's close; 12 new in `test_survey_projection.py`, 1 new live test) |
| Fake-CSP the same with `CSP_TEST_VIA_MIGRATION=1` | 1069 passed, 27 skipped |
| Fake-CSP `tests/test_live_crm.py` against the real Fake-CRM app | 37 passed, including the exact contract copy check |
| Fake-CSP `tests/test_real_mongo.py` against MongoDB 8.0 | 10 passed (migration step 11 included) |
| Fake-CSP `ruff check src tests scripts` | clean |
| `pip_audit -r requirements.txt`, both repositories | no known vulnerabilities |
| Fake-CSP Playwright, local, with the real Fake-CRM (`FAKE_CRM_SRC`) | 17 passed (3 new in `test_phase10_workflows.py`, 14 from Phase 9) |
| Fake-CSP Playwright against the us-east-2 rehearsal | 16 passed, 1 skipped (the cross-app test runs only against local servers) |

The 27 skips are the same as at Phase 9's close: the Playwright suite (needs `CSP_E2E=1`) and the real-MongoDB and performance tests (need `CSP_TEST_MONGODB_URI`; the real-MongoDB file was run separately above). No test failed in
the final runs. The first full run found the V1-to-V2 migration plan did not yet cover `survey_projection_state`
and survey projection counters, and the contract test still counted three writes; both are fixed (section 4).

## 9. Security and data-residency implications

- The CRM receives only the approved projection. The CSP keeps every survey, version, invitation and response.
- Hidden respondents: no contact, invitation or time of day leaves the CSP; their results are sent only after
  their day, so the CSP outbox, both audit trails and the CRM ledger hold nothing finer than the day about them.
  The CSP audits survey projections on the survey, never on a response id (as CSP-D-148).
- Fully anonymous responses keep no account and are never sent.
- Free text reaches the CRM as given. It appears only to people who can see the account (D-19). No log line holds
  answers; the CRM audit holds record ids and versions only.
- Residency: results are sent by the region that holds the response; headers only by the home region.
  `survey_projection_state` is in the residency check's account-scoped collections.
- Nothing describes the product as HIPAA compliant (CSP-D-174).

## 10. Cross-repository changes required

The Fake-CRM branch must merge before (or with) the Fake-CSP branch: the CSP's contract copy and live tests expect
contract 1.5.0. Two pull requests, one per repository, each saying the other side exists.

## 11. Outstanding issues and risks

1. **Accepted by the owner (2026-12-24): what "anonymous" means for the CRM.** D-19 asks for free text "also from anonymous surveys,
   without a contact", and CSP-D-173 says anonymous results "carry account". In the CSP only the hide-the-person
   level keeps an account; fully anonymous responses keep none (D-06), so there is nothing to place on an account
   page. Built: hide-the-person results are sent (account and site, no contact); fully anonymous ones are not.
   Recorded in CSP-D-188 and Fake-CRM T-32.
2. **Accepted by the owner (2026-12-24): sites.** A result answered for a Site account is sent with the site and its parent account,
   and shows on both pages. Recorded in CSP-D-188.
3. **Settled by the owner (2026-12-24): the screening stays.** The CSP still refuses survey answers that look like
   health, payment or identity details, although CSP-D-174 said it "does not screen" free text. Recorded as
   CSP-D-189, which amends CSP-D-174; the rest of CSP-D-174 stands.
4. Hidden results reach the CRM the day after they are given, by design (section 9).
5. The CRM Surveys tab has a Playwright test only against local servers: Fake-CRM is a private repository, so CI
   (which checks out only Fake-CSP) skips the cross-app test, as it skips `test_live_crm.py`, and a rehearsal runs
   with the fake CRM. Nothing was tested by hand.
6. The rehearsal proves the CSP side in us-east-2 only; the real CRM over https, residency and the production cells
   stay unverified (CSP-D-110, guide rule 9). A failed delivery and its Retry were not forced against the
   rehearsal.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| §6.6: any CSP user can create, configure, publish, distribute and analyse a survey | Pass (Phase 9, unchanged) | Phase 9 survey suites pass unchanged |
| §6.6: a response is stored with the exact version | Pass | Phase 6 and 9 suites; the projection carries `survey_version_id` and `survey_version` |
| §6.6: a result appears in the CRM account, contact and site view after sync | Pass | CSP `test_named_invitations_and_responses_reach_the_crm_once`; live `test_survey_results_reach_the_real_crm_once_and_read_only`; CRM `test_everyone_who_sees_the_account_sees_results_…`, `test_contact_page_lists_named_results_…`, `test_site_results_show_on_the_site_and_its_parent` |
| A CRM user can view but not change, through the UI or the API | Pass | CRM `test_user_api_reads_results_and_refuses_every_write`, `test_only_the_integration_user_can_write`, no form on the tab (asserted) |
| Survey updates and new responses update the projection; reprocessing creates no duplicates | Pass | CSP `test_invitation_status_changes_are_sent_with_a_newer_version`, `test_older_or_repeated_versions_never_overwrite`; CRM `test_survey_and_result_are_stored_once_and_versioned` |
| A failed sync is visible, retryable and audited | Pass | CSP `test_a_failed_sync_is_visible_audited_and_retryable`, `test_survey_page_shows_crm_sync_and_retry`, `test_reconcile_resends_…`; CRM `test_invalid_results_are_refused_and_recorded`, `test_a_stored_sync_settles_earlier_failures_and_admin_retry_asks_for_a_resend`, `test_stale_and_failed_status_is_shown` |
| Anonymous responses never carry a contact | Pass | CSP `test_hide_person_results_carry_no_contact_…`, `test_fully_anonymous_responses_are_never_sent`; CRM `test_hidden_person_results_never_identify_anyone` |
| The CSP keeps the complete dataset; the CRM receives only the approved projection | Pass | Contract schemas with `additionalProperties: false`; CRM rejects extra fields (`extra_field` case) |

## 13. Isolation tests (V2 extra)

- The whole CSP suite ran with every tenant migrated from V1 (section 8).
- Each tenant's projection uses its own database, outbox and CRM connection; no new cross-tenant path.

## 14. Migration steps added (V2 extra)

- Step 11 `survey_projection` (section 5), idempotent; the migration-mode run applies it to every migrated tenant.

## 15. Residency per region (V2 extra)

- Results leave only the region that holds them; headers only the home region (`surveys.is_home`). No region reads
  another's data.

## 16. Feature status in the addendum's seven terms (CSP-D-175)

S = specified, I = implemented, A = automated-tested, M = manually tested in development, G = merged,
D = deployed (rehearsal), V = verified in the running application.

| Feature | S | I | A | M | G | D | V | Playwright test |
|---|---|---|---|---|---|---|---|---|
| Survey result projection (contract 1.5.0) | Yes | Yes | Yes | No | Yes | Yes | Yes (rehearsal, fake CRM; real CRM locally) | `test_a_contact_answers_and_the_result_reaches_the_crm`, `test_survey_results_are_read_only_in_the_real_crm` |
| CRM survey results on account, site and contact pages | Yes | Yes | Yes | No | Yes | No | Locally only (account tab) | `test_survey_results_are_read_only_in_the_real_crm` |
| CRM refuses every survey write (UI and API) | Yes | Yes | Yes | No | Yes | No | Locally only | `test_survey_results_are_read_only_in_the_real_crm` |
| Sync ledger, retry and reconciliation (both sides) | Yes | Yes | Yes | No | Yes | Yes (CSP) | Partly: status and role limits in the rehearsal; failure and Retry in-process only | `test_a_csm_sees_the_crm_status_but_cannot_run_or_retry_deliveries` |
| Respondent notice (invitations and the survey form) | Yes | Yes | Yes | No | Yes | Yes | Yes on the form (rehearsal); email text in-process only | `test_a_contact_answers_and_the_result_reaches_the_crm` |

"Locally only" means verified in the running applications on this machine, not in a deployed environment; the CRM
is not deployed by any rehearsal.
