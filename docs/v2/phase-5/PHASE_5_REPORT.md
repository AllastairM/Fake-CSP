# V2 Phase 5 completion report: Customer Intelligence Prompt Studio

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6.
Date: 2026-12-18.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-5-prompt-studio` | `main` at 93b6153 (Phase 4 merged, PR #33) |

Pull request: AllastairM/Fake-CSP#34. Fake-CRM and the contract are unchanged.

## 1. Phase name and status

V2 Phase 5, Customer Intelligence Prompt Studio (V2 guide §5).

**Complete and accepted.** The project owner accepted decisions CSP-D-139 to CSP-D-143 on 2026-12-19. Every gate
criterion passes in the test suite (section 12). As before, it ran on the mock database (and the local
MongoDB for the real-database tests). The only AI provider is still the built-in rules engine (OI-06 open), so the
controls an external provider would need are built and tested with fake providers, not against a real model.

## 2. Requirements addressed

| Guide work item / PRD §5.5 | Where |
|---|---|
| Prompt versions within platform guardrails | Six configuration types `prompt_<capability>` on the Phase 3 lifecycle (`services/prompts.py`, CSP-D-139); platform rules first and fixed, tenant text validated and escaped (CSP-D-140) |
| Capabilities: account summary, sentiment and tone, topics and concerns, renewal risk, expansion signals, next actions | `prompts.CAPABILITIES`, mapped onto the V1 engine's output parts |
| Purpose, instructions, allowed variables | Payload `purpose`, `instructions` with `{{variable}}` from `prompts.VARIABLES` |
| Source allowlists | `prompts.SOURCES` (14 approved sources) and each prompt's `sources` subset (CSP-D-141) |
| Output schemas | `prompts.output_schema` (composed into the request) and `prompts.check_output` (enforced on the output); output options per prompt |
| Approved provider/model options | `prompts.PROVIDER_OPTIONS`: the configured provider or the built-in engine 1.0.0 |
| Test cases and preview | Test cases at the lifecycle's test step (`prompts.preview`, `evaluate`); preview page `/intelligence/prompts/<capability>/preview` (CSP-D-143) |
| Version history | The studio's versions, activations, compare, rollback and export for each prompt |
| V1 local provider stays the fallback (OI-06) | No external adapter; `default` prompts use `AI_PROVIDER`; the class ceiling for external providers is in `ai.provider_classes` |

Plan followed (guide §4): read PRD §5.5, architecture §11.4 and the V1 intelligence code (`ai.py`, `intelligence.py`,
`sensitive.py`); keep `intelligence_settings` as the tenant's AI policy; put each capability's prompt on the lifecycle
with a default equal to V1; run generation through one function that applies prompts, sources, classes and regional
checks; add test cases and a preview; prove V1 parity, access, sources, classes, regions, injection handling and
failure handling in tests.

## 3. Files created

- `src/csp/services/prompts.py`: catalogs (capabilities, sources, sections, actions, variables, providers), validation,
  composition, output checks, the per-capability run, test cases and preview, type registration.
- `src/csp/web/prompt_routes.py`: the prompts list and the preview page.
- Templates: `prompts.html`, `prompt_preview.html`, `_config_prompt.html` (the studio form).
- `tests/test_prompts.py`.
- This report.

## 4. Files modified

- `src/csp/services/ai.py`: `COMMERCIAL_BANDED`, class ceilings (`IN_PROCESS_CLASSES`, `EXTERNAL_CLASSES`,
  `provider_classes`); `prepare` can drop classes the provider is not approved for; `AIRequest` carries the
  capabilities and composed prompts (never stored); `process` takes an output check and metadata and records
  `timeout` and `invalid_output` with a warning log; `InvalidOutput`; the built-in provider declares its classes and
  that it serves every capability in one analysis. V1 behaviour is unchanged when the new arguments are not given.
- `src/csp/services/intelligence.py`: `generate` runs through `prompts.run`; runs record `prompts` and `flagged`;
  insights record `capability` and `prompt_version`; the account view passes flagged notes.
- `src/csp/config_studio/registry.py`: loads the prompt types.
- `src/csp/db/migrations/__init__.py`: step 6 `prompt_studio`.
- `src/csp/web/app.py`: the prompt routes. `src/csp/web/config_routes.py`: studio context for prompt types.
- Templates: `config_studio.html` (prompt form, preview link, list values that are objects),
  `account_detail.html` (per-capability prompt status, notes read as data only), `intelligence_settings.html` (link).
  `static/style.css`: `pre.prompt-block`.
- Tests: `tests/test_config_studio.py` (two version lookups now name the configuration, since prompts also have a
  version 1); `tests/test_dashboards.py` (the Phase 4 step test no longer assumes step 5 is the last).
- Docs: `docs/DECISIONS.md` (CSP-D-139 to CSP-D-143, OI-06 note), `docs/DATA_MODEL.md`, `docs/v2/IMPLEMENTATION_GUIDE.md`
  (Phase 5 status), `CLAUDE.md` (convention).

## 5. Database and schema changes

- No new collection. Prompts live in the configuration collections as six single-instance types, each starting from its
  default version on first use.
- New fields: `intelligence_runs.prompts`, `intelligence_runs.flagged`, `intelligence_insights.capability` and
  `prompt_version`, `ai_requests.capabilities`, `prompt_versions`, `documents_flagged`; new `ai_requests.status` values
  `timeout`, `invalid_output`; new purposes `prompt_test`, `prompt_preview`. Older documents without them still read.
- Schema step 6 `prompt_studio`: index `ai_requests (capabilities, processed_at desc)`. Index only.

## 6. API and integration changes

- Pages: `GET /intelligence/prompts`, `GET|POST /intelligence/prompts/{capability}/preview`; each prompt in the studio
  at `/config/prompt_<capability>`.
- No CRM call, contract or event change. No external AI service.

## 7. Tests executed

- `ruff check src tests scripts`
- `pytest` (full suite) and `CSP_TEST_VIA_MIGRATION=1 pytest`, with `FAKE_CRM_SRC` and
  `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set
- `pip_audit -r requirements.txt`
- A manual pass in the browser on the development server as the synthetic CS Ops user: the prompts list, a prompt's
  studio page, and a preview on a synthetic account with an injection-style sample note (flagged, read as data,
  sentiment unaffected; facts outside the user's CRM grant hidden).

## 8. Tests passed and failed

Run with `FAKE_CRM_SRC` and `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set, so no test skips.

| Run | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|
| `pytest` | 933 | 933 | 0 | 0 | 0 |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | 933 | 933 | 0 | 0 | 0 |

- `tests/test_prompts.py`: 36 tests, all passed in both modes (897 tests at the end of Phase 4, plus these 36).
- `ruff check src tests scripts`: all checks passed.
- `pip_audit -r requirements.txt`: no known vulnerabilities found.

Two existing tests changed (section 4), both because they assumed this phase's additions did not exist: a version
lookup in `test_config_studio.py` that did not name its configuration, and the Phase 4 step test that took step 5 as the
last. No test was skipped or marked as an expected failure.

## 9. Security and data-residency implications

- **Permissions on every request.** Generation runs at integration scope as in V1, and what each person sees is
  filtered by their CRM grant at view time (CSP-D-056). Prompt changes need `ai_settings` write (CS Ops); viewing needs
  `ai_settings` read; a preview also needs `intelligence` read, runs only on accounts the person's grant shows, and
  shows only facts and items that grant shows. Record text is never shown in a preview. Test cases run with the
  editor's grant. CS Ops' own CRM grant in the fixture has no COMMERCIAL class, so CS Ops' previews hide commercial
  facts and the items that rest on them; this is the intended behaviour, but it means CS Ops cannot write a test case
  that checks a commercial signal on a real account (sample notes still work).
- **Approved sources and data classes.** A request holds only the prompt's sources, and only classes the AI settings
  allow and the provider is approved for; PHI and other screened text never leave (V1 screening). An external
  provider could never receive CS notes, customer comments or contact identity (CSP-D-141), whatever it declares.
- **Regional policy.** Region and provider checks of V1 plus the cell check and the prompt's provider choice
  (CSP-D-142). The cell check only applies where the cell has a real AWS region name; the development and test
  tenants use `local`, where it does not apply.
- **Prompt injection.** The platform rules are first and fixed; tenant text that tries to override them is refused;
  source text is JSON-escaped data and flagged when it looks like instructions. With the built-in provider no free
  text is ever interpreted, so the strongest evidence here is structural (tests on the composed request), not
  behavioural against a model. Pattern-based flagging is a signal, not a defence; the defence is the structure.
- **Nothing sensitive stored.** Composed prompts, templates, instructions and source text are never written to runs,
  insights, `ai_requests`, logs or audit entries (tested). The audit keeps configuration changes as V1 does (text
  shortened to 120 characters).

## 10. Cross-repository changes required

None.

## 11. Outstanding issues and risks

- **OI-06 still open.** Only the built-in provider exists. The instruction field is composed but not interpreted by it,
  which the studio says as a warning. Approving an external provider still needs a data processing agreement,
  in-region processing per data region and an adapter; the class ceiling proposed in CSP-D-141 is input to that.
- **Topics are still in the AI settings**, not in a prompt; the topics prompt can only narrow sources and count.
- **Output options trim, they do not steer.** With the built-in engine, sections, actions and item limits are applied
  after the analysis.
- **Timeouts** are recorded when a provider raises `TimeoutError`; the built-in provider runs in-process and cannot time
  out. An external adapter must enforce its own timeout.
- **Retention**: runs and insights are still kept indefinitely (existing open item).

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| Permissions apply to every AI request | Pass | `test_only_cs_ops_change_prompts_and_ai_settings_readers_see_them`, `test_a_preview_runs_only_on_accounts_the_person_can_see`, `test_a_preview_shows_only_what_the_viewers_grant_shows`, `test_a_draft_is_previewed_only_by_cs_ops_and_audited`; V1 `test_intelligence.py` |
| Approved sources apply to every AI request | Pass | `test_each_capability_reads_only_its_approved_sources`, `test_output_citing_a_source_outside_the_request_is_dropped`, `test_ai_settings_still_decide_whether_survey_comments_are_read` |
| Data classes apply to every AI request | Pass | `test_an_external_provider_never_receives_notes_comments_or_contacts`, `test_a_provider_cannot_declare_more_classes_than_the_platform_allows`, `test_phi_and_restricted_text_never_reach_a_request_or_a_preview` |
| Regional policy applies to every AI request | Pass | `test_an_account_is_processed_only_in_its_own_regions_cell`, `test_a_provider_without_processing_in_the_region_is_refused`, `test_a_prompt_asking_for_another_provider_does_not_run`; V1 region tests |
| Prompt injection in source content is treated as data | Pass | `test_instructions_in_source_text_are_data`, `test_tenant_instructions_cannot_override_the_platform_rules`, `test_a_tenant_cannot_close_its_block_or_open_another` |
| Failures are safe and observable | Pass | `test_a_timeout_is_recorded_logged_and_leaves_the_facts`, `test_invalid_output_is_refused_and_only_that_capability_is_lost`, `test_the_output_schema_check`; V1 failure tests |
| V1 behaviour preserved | Pass | `test_default_prompts_produce_exactly_the_v1_insights_in_one_request` (three accounts); the V1 suite in both modes |

## 13. Isolation tests (V2 extra)

- `test_a_prompt_published_in_one_tenant_does_not_change_another`: a prompt published in one tenant leaves another
  tenant's prompt at its default.
- Prompts use the shared lifecycle, so the Phase 3 cross-tenant and fan-out tests cover their storage and delivery.
- The whole suite also ran with every tenant migrated from V1 (section 8).

## 14. Migration steps added (V2 extra)

- Step 6 `prompt_studio` (index only). It runs in every tenant database through the normal runner; in this suite it
  runs for every fixture tenant, including those migrated from V1 (`test_schema_step_6_is_registered` and the migration
  mode run).

## 15. Residency per region (V2 extra)

- Prompts are tenant-wide configuration: changed in the home region, copied to each region by the Phase 3 fan-out.
- Every AI request runs in the account's own region cell, with the built-in provider in-process: no account data
  leaves its region. Runs, insights and `ai_requests` stay in the account's region database, as in V1.
- The preview and test cases run where the editor is; test cases on an account run only where that account's data is
  (the account must be in this cell's database and visible to the editor).

**Phase 5 is accepted.** Decisions CSP-D-139 to CSP-D-143 were accepted on 2026-12-19.
