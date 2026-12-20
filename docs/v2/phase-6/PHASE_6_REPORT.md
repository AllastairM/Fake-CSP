# V2 Phase 6 completion report: Survey Studio

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6.
Date: 2026-12-18.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-6-survey-studio` | `main` at 48ebdde (Phases 4 and 5 accepted, PR #35; PRs #36 and #37) |

Pull request: AllastairM/Fake-CSP#38 (merged). Fake-CRM and the contract are unchanged.

## 1. Phase name and status

V2 Phase 6, Survey Studio (V2 guide §6).

**Complete and accepted.** The project owner accepted decisions CSP-D-144, CSP-D-145, CSP-D-146, CSP-D-148 and
CSP-D-149, and CSP-D-147 for branding, on 2026-12-20 (merged as PR #38). The sender model of CSP-D-147 is replaced by
CSP-D-150: a tenant uses its own email provider, or Gmail as the platform's internal provider; that is not built.
Every gate criterion passes in the test suite (section 12). It ran on the mock database (and the local MongoDB for the
real-database tests). No email provider is approved, so survey email still goes to the CSP outbox; the sender model
(D-09) is built and tested with a fake SMTP server.

## 2. Requirements addressed

| Requirement (PRD §5.4, architecture §384, D-09) | Where |
|---|---|
| Templates or from scratch | "New survey from a template" copies a published survey into a new draft (`surveys.create_from_template`); from scratch as in V1 |
| Reusable question library, tenant-owned | `services/survey_questions.py`, the Question library tab; copies into drafts (CSP-D-146) |
| Question types, required fields, options, validation | V1's types and checks, kept; library questions use the same checks |
| Branching and skip logic, graph validation | `services/survey_logic.py`: up to three forward rules per question; invalid references, loops, unreachable questions and a skippable measuring question refused on save and publish (CSP-D-145) |
| NPS, CSAT, CES scoring | V1's scoring, unchanged; the measuring question can never be skipped |
| Tenant branding, introduction and completion messages | `survey_branding` configuration type on the Phase 3 lifecycle; per-survey introduction and thanks as in V1, branding defaults when empty (CSP-D-147) |
| Distribution triggers and eligible audiences from approved data and scopes | Eligible audience on the version (CRM segment fields), applied to every channel; schedules (every 30 to 365 days) through the playbook path; V1 playbook and automation triggers unchanged (CSP-D-145) |
| Desktop and mobile previews | Preview links for desktop and phone width, with the branding and live branching |
| Immutable versions, retiring old ones | V1's checksummed versions kept; retiring a non-current version closes its open invitations (CSP-D-144) |
| Each response references its version | V1's `version` and `version_id`, plus `branding_version` |
| Anonymous behaviour explicit; no re-identification | Builder explains each level; hidden levels keep only the day, no response id in the audit, masked per-person status, small groups suppressed (CSP-D-148) |
| Distribution idempotent and auditable | Request key on the send form; schedule key per account and period; V1 source keys for playbooks and automations (CSP-D-149) |
| Survey email sender model (D-09) | Built as one platform sender with the tenant's display name and reply-to (CSP-D-147); replaced at the gate by CSP-D-150 (tenant's own provider, or Gmail), not built |

## 3. Files created

- `src/csp/services/survey_logic.py`: branching rules, path and graph checks; eligible audience; schedule periods.
- `src/csp/services/survey_questions.py`: the question library and its starters.
- `src/csp/services/survey_branding.py`: the `survey_branding` configuration type and the sender identity.
- `src/csp/web/static/survey.js`: shows and hides questions along the route on the public page (no inline script).
- `src/csp/web/templates/_config_survey_branding.html`: the branding draft form in the Configuration Studio.
- `tests/test_survey_studio.py`: 21 tests (section 8).
- `docs/v2/phase-6/PHASE_6_REPORT.md`: this report.

## 4. Files modified

- `services/surveys.py`: home-region guard; eligibility and schedule in the draft and version; branching on questions;
  `update_distribution`; publication records for fan-out; `retire_version` and `close_retired`; templates.
- `config_studio/fanout.py`: `deliver_surveys` (insert-only version copy with checksum check, newer header only);
  `deliver_all` includes it. Kept apart from `deliver`, so configuration counts are unchanged.
- `config_studio/registry.py`, `web/config_routes.py`, `templates/config_studio.html`: register and show the branding type.
- `services/survey_sends.py`: request keys, eligibility on every send path, `run_schedules`, sender identity on each
  message, masked status and small-send suppression on the send page.
- `services/survey_responses.py`: answers kept only on the route, required only on the route, retired versions closed,
  no answered time for hidden levels, audit entry without the response id, branding version.
- `services/survey_analytics.py`: groups of one or two unattributed answers suppressed (`MIN_GROUP` 3).
- `services/survey_mail.py`: `From` display name and `Reply-To`.
- `services/survey_inapp.py`: placements skip ineligible accounts.
- `services/survey_library.py`, `tenancy/provisioning.py`: starters and library in the home region only; marker
  `home_region`.
- `integration/worker.py`: hourly `close_retired` and `run_schedules`.
- `db/migrations/__init__.py`, `__main__.py`: step 7 and `mark_home_region`.
- `migration/plan.py`: `survey_questions` (home) and `survey_publications` (dropped) in the V1 migration plan.
- `web/survey_routes.py`, `web/survey_public.py` and the survey templates, `static/style.css`: library and branding tabs,
  rule editor, eligibility and schedule, retire buttons, read-only notice outside the home region, previews, themes.
- Docs: `DECISIONS.md` (CSP-D-144 to CSP-D-149, the email provider open item), `DATA_MODEL.md`, the V2 guide's Phase 6
  status, `CLAUDE.md`.
- Tests changed: `test_survey_flows.py` (a hidden-level invitation no longer records the day it was answered, by
  CSP-D-148) and `test_config_studio.py` (CSMs now read one configuration type, survey branding, so the "no
  Configuration link" check uses a support user).

Two existing defects fixed on the way: the public survey form posted to the legacy `/s/` path rather than the tenant
path it was opened on, and the account link page built its link without the tenant prefix.

## 5. Database and schema changes

Step 7 `survey_studio` (indexes only): `survey_questions` `(status, text)` and `starter_key`; `survey_publications`
`(done, created_at)` and `(survey_id, done)`. New fields are listed in `DATA_MODEL.md` ("Changed in V2 Phase 6").
Versions published before this phase keep their stored content and read as: every customer account, no schedule, no
branching. The tenant marker gains `home_region`.

## 6. API and integration changes

- New pages and form posts (all CSRF-protected, server-rendered): `/surveys?view=library|branding`,
  `POST /surveys/library`, `/surveys/library/{id}`, `/surveys/library/{id}/archive`, `/surveys/{id}/library-question`,
  `/surveys/{id}/distribution`, `/surveys/{id}/versions/{n}/retire`; `/config/survey_branding`. Preview takes
  `device=mobile`.
- The in-app API is unchanged; it now answers "no survey" for an ineligible account.
- No CRM call or contract change.

## 7. Tests executed

- `ruff check src tests scripts`
- `pytest` (full suite) and `CSP_TEST_VIA_MIGRATION=1 pytest`, with `FAKE_CRM_SRC` and
  `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set
- `pip_audit -r requirements.txt`
- A manual pass in the browser on the development server as the synthetic CS Ops user: the question library, a
  survey's builder (saved a branching rule, shown in words), the phone preview (answering 7 hid question 2, answering 2
  showed it; no console errors), and the branding studio page with its draft form.

## 8. Tests passed and failed

Run with `FAKE_CRM_SRC` and `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set, so no test skips.

| Run | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|
| `pytest` | 954 | 954 | 0 | 0 | 0 |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | 954 | 954 | 0 | 0 | 0 |

- `tests/test_survey_studio.py`: 21 tests (933 at the end of Phase 5, plus these 21).
- `ruff check src tests scripts`: all checks passed.
- `pip_audit -r requirements.txt`: no known vulnerabilities found.

## 9. Security and data-residency implications

- **Permissions.** No new security object: survey, library, retire and branding changes need `survey_template` write
  (CS Ops, CS leaders); sends need `survey_distribution` write and the account in the sender's CRM grant, as in V1.
  Denials are audited. ROLE_MAPPING is unchanged. CSMs, managers and executives can now read the branding studio page
  (they already read survey templates).
- **Anonymity.** For both hidden levels, no stored time is finer than a day, the audit entry names the survey rather
  than the response, per-person progress is masked, and small groups and small sends show no figures. Residual by
  design: "hide the person" keeps the account (CSP-D-093), so an account with one contact is attributable; the builder
  says so. Fully anonymous responses keep no account and appear only in survey-wide results, as in V1.
- **Branding cannot inject.** Themes are fixed classes; there is no tenant CSS, image or HTML; the privacy link must be
  https; sender name and reply-to are checked for header-unsafe characters; free text is screened for personal
  details. The public page still runs under the existing Content-Security-Policy (no inline script).
- **Email.** Only the platform's sender address is ever used (D-09); nothing leaves the CSP until a provider is
  approved (CSP-D-092).
- **Idempotency.** Request keys are random, at most 64 characters of a fixed alphabet, and bound to the user in the
  source key, so one person's key cannot replay another's send.

## 10. Cross-repository changes required

None.

## 11. Outstanding issues and risks

- **Email providers** (CSP-D-150, decided at the gate): a tenant's own provider, or Gmail as the platform's internal
  provider. Not built; survey email stays in the outbox until it is.
- **Fan-out infrastructure.** As for the Phase 3 configuration fan-out, the cross-region access the survey copy uses is
  not provisioned in the AWS templates; in a multi-region deployment a survey published in the home region reaches the
  others only once that access exists. Until then the builder shows the change as pending.
- **Markers of existing tenants.** Databases provisioned before this phase learn their home region only when the schema
  runner runs (`python -m csp.db.migrations run --all`); until then a non-home region of a multi-region tenant would
  accept survey changes. Run it as part of the release.
- **Schedules** reach at most 500 accounts a pass per survey (the rest on the next hourly pass) and use the
  account-level quiet period; there is no per-tenant send cap beyond V1's.
- **Eligibility** uses the CRM segment fields already approved for playbooks; finer audiences (product, health band)
  would need a decision.
- **Branching** jumps forward only and has no compound conditions (one answer per rule); enough for skip logic, not for
  scoring routes.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| Published versions are immutable | Pass | `test_published_versions_never_change_and_responses_keep_the_version_shown`, `test_no_code_path_rewrites_a_published_version`, `test_survey_fan_out_ends_on_the_latest_change_and_reports_conflicts` (a changed copy is refused); V1 `test_surveys.py` |
| Every response keeps the version shown | Pass | `test_published_versions_never_change_and_responses_keep_the_version_shown`, `test_retiring_a_version_closes_its_open_invitations_and_keeps_answers` |
| Branching graphs are validated | Pass | `test_branching_graphs_are_validated`, `test_an_invalid_graph_cannot_be_saved_or_published`, `test_branching_skips_questions_and_drops_their_answers` |
| Anonymous responses cannot be re-identified | Pass | `test_fully_anonymous_responses_keep_nothing_that_links_them`, `test_small_groups_of_hidden_people_show_no_figures`; V1 `test_survey_flows.py` anonymity tests |
| Distribution is idempotent | Pass | `test_a_send_form_submitted_twice_makes_one_send`, `test_the_send_form_is_idempotent_and_links_post_back_to_their_own_path`, `test_playbook_and_scheduled_sends_are_idempotent` |
| Eligible audiences on every channel | Pass | `test_eligibility_applies_to_every_channel` |
| Library, templates, branding, sender model | Pass | `test_the_question_library_copies_questions_into_drafts`, `test_a_survey_can_start_from_a_template`, `test_branding_is_published_through_the_lifecycle_and_signs_survey_email`, `test_the_studio_pages` |
| V1 behaviour preserved | Pass | The V1 survey suites in both modes (two assertions changed, section 4) |

## 13. Isolation tests (V2 extra)

- `test_another_tenant_sees_none_of_this_tenants_studio`: library questions, branding, surveys and pending changes of
  one tenant are absent from another.
- Branding uses the shared lifecycle, so the Phase 3 cross-tenant tests cover its storage and delivery.
- The whole suite also ran with every tenant migrated from V1 (section 8).

## 14. Migration steps added (V2 extra)

- Step 7 `survey_studio` (indexes only), run in every tenant database by the normal runner
  (`test_schema_step_7_is_registered_and_marks_the_home_region` and the migration mode run).
- The runner also writes `home_region` into older tenant markers
  (`test_a_region_provisioned_before_phase_6_learns_its_home_from_the_schema_runner`).
- The V1-to-V2 migration plan covers the two new collections: `survey_questions` goes to the home region,
  `survey_publications` is not copied (a V1 database has nothing to deliver).

## 15. Residency per region (V2 extra)

- Surveys, versions and the question library are authored in the home region; versions and survey headers are copied
  to each other region (`test_surveys_change_only_in_the_home_region_and_reach_every_region`). They hold no customer
  data.
- Branding is tenant-wide configuration, copied by the Phase 3 fan-out.
- Invitations, tokens, messages and responses stay in the account's region database, as in V1; fully anonymous
  responses stay in the home region (D-06). Retiring a version closes invitations in each region once the change
  arrives there.
