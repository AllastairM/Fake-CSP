# Release readiness report: guide Phase 10, reporting and production readiness

Format: implementation guide section 5, followed by the readiness verdict that the Phase 10 gate asks for.
Date: 2026-12-12; the backup drill and the local real-MongoDB run were added on 2026-12-13.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/phase-10-reporting-readiness` | `main` at a82072b (the Phase 9 merge) |

Nothing is committed or pushed yet. There is **no Fake-CRM change** and **no contract change**; the contract stays at 1.3.0.

## Verdict

> **2026-12-14: accepted by the project owner.** The owner accepted the build as finished with the production
> criteria below deferred (CSP-D-110). Phase 10 is closed on that basis. The deferred criteria are still
> **unverified**, section 11 still lists them as open, and the verdict on production readiness below is unchanged.

**The MVP is functionally complete in development. It is not ready for production.**

* Every PRD section 17 functional criterion is met and covered by automated tests (section 12, part A).
* The production criteria are **built but not verified**: AWS deployment, regional isolation on AWS, Atlas backups and point-in-time restore, the recovery objectives and live alarms. PRD 15.3 forbids presenting them as done, and the guide says not to mark a phase complete while a required criterion is unverified. So **Phase 10 is not complete**. It stops here for your review.
* The local checks that stand in for them are listed with their results in section 8.
* Section 11 lists what has to happen before go-live: an AWS staging account, an Atlas project, a staging restore drill and a load test.

Decisions taken with you before building:
- **Infrastructure as code:** CloudFormation, checked with cfn-lint. This decides OI-07 (CSP-D-103).
- **AWS:** build the configuration offline and report it as unverified.
- **Export:** CSV and Excel (.xlsx), using openpyxl (CSP-D-102).
- **Local MongoDB:** install it for the backup drill and the real-server tests. *Installed on 2026-12-13 (MongoDB 8.0.23, the version CI uses) once space was freed on drive C:. The first attempt had failed for lack of disk space.*

## 1. Phase and status

Guide Phase 10, reporting and production readiness. **Closed by the project owner on 2026-12-14 with the production criteria deferred (CSP-D-110).** Those criteria remain unverified (section 12, part B).

## 2. Requirements addressed

| Guide item | Where |
|---|---|
| Executive dashboards | `/`, built by `services/reports.dashboard`. It shows all thirteen PRD 4 metrics: accounts; accounts by health; At Risk and Critical; renewals in the window; renewal, expansion, churn and contraction ARR; GRR and NRR for the period; ARR at risk; overdue tasks; open playbooks and success plans; NPS and CSAT. Each tile links to the filtered records. Filters cover account, parent, CSM, CS team, segment, region, data region, product, health model, health status, date range and the renewal window. Revenue tiles appear only with the revenue permission and the CRM commercial class |
| Customer portfolio, health, revenue, playbook and automation, and survey reports | `/reports`: 15 reports in five groups. **Portfolio:** portfolio, portfolio by CSM. **Health:** distribution, by group, trend, movers. **Revenue:** ARR/GRR/NRR, renewal forecast, ARR at risk. **Engagement:** activities, tasks, playbook execution, success plans, automation runs. **Surveys:** participation and results. Each report checks its own permission; scope follows the CRM grant (REPORTING_RULES section 1) |
| Saved views and export | `services/saved_views.py`: up to 50 views each, a default dashboard, and sharing by leaders and CS Ops. A shared view always runs with the viewer's own access. `services/exporting.py`: CSV and Excel exports of exactly what is on screen, with formula injection neutralised, commercial columns removed without the class, and every export audited |
| End-to-end integration, security and performance tests | `test_end_to_end.py` (4 flows); `test_phase10_security.py` (a sweep over all 145 routes for nine roles); `test_performance.py` (about 1,000 synthetic accounts); `test_real_mongo.py` (10 tests against a real server; CI job `real-mongo`) |
| AWS deployment configuration | `deploy/cloudformation/`: the registry, a cell per region and the uptime stack, with parameter files for us-east-1 and eu-west-1. `deploy/atlas/`: the cluster and backup policy per region. `Dockerfile`. cfn-lint runs in CI |
| US and Ireland data-residency validation | `src/csp/residency.py`. A cell stores only its own region's CRM records and drops other regions' events before storage. A daily check scans every account-scoped collection, and a failure fails readiness and raises an alert. Production refuses to start without a cell (DATA_RESIDENCY.md) |
| Backup and restore tests | `scripts/backup_drill.py`: dump, drop and restore, then compare counts, content hashes and indexes, then run the app on the restored data. **The drill passed on 2026-12-13** against a local MongoDB 8.0.23: 82 of 82 collections and every index matched, and the app served five pages from the restored data (section 8; BACKUP_AND_RECOVERY.md) |
| Recovery objective validation | RPO 1 hour and RTO 2 hours are defined (CSP-D-105), along with how Atlas meets them and the runbook restore procedure. The local drill met the RTO (6.98 s to restore and verify about 2,000 synthetic accounts). Production validation is still pending: an Atlas restore needs staging (section 12, part B) |
| Monitoring and alerting | `/readyz` checks the database, worker jobs, queue limits and residency. The worker logs an `ops_metrics` line every minute, and alerts are raised once per kind. CloudWatch has 7 metric filters and 11 alarms per cell, plus Route 53 uptime checks (MONITORING.md) |
| Release documentation | `RELEASE_NOTES.md` 0.10.0 and README. `docs/phase-10/`: REPORTING_RULES, DATA_RESIDENCY, MONITORING, BACKUP_AND_RECOVERY, PERFORMANCE, RUNBOOK and this report. Also DECISIONS CSP-D-100 to 107, and updates to DATA_MODEL, SECURITY, INTEGRATION and TEST_PLAN |

## 3. Files created

- **Services:** `services/reports.py`, `services/saved_views.py`, `services/exporting.py`, `residency.py`, `integration/monitoring.py`.
- **Web:** `web/report_routes.py`. Templates: `_reports.html`, `reports.html`, `report.html`.
- **Deployment:**
  - `Dockerfile`, `.dockerignore`;
  - `deploy/cloudformation/csp-registry.yaml`, `csp-cell.yaml`, `csp-uptime.yaml`;
  - `parameters/us-east-1.json`, `parameters/eu-west-1.json`;
  - `deploy/atlas/cluster-*.json`, `backup-policy-*.json`, `README.md`.
- **Scripts:** `scripts/synthetic_volume.py` (test volume; it refuses any database not named as a test one) and `scripts/backup_drill.py`.
- **Tests:** `test_reports.py`, `test_saved_views_export.py`, `test_residency.py`, `test_monitoring.py`, `test_deploy_templates.py`, `test_performance.py`, `test_real_mongo.py`, `test_phase10_security.py`, `test_end_to_end.py`.
- **Docs:** `docs/phase-10/`: six documents and this report.

## 4. Files modified

- **App:**
  - `web/app.py`: version 0.10.0; the reports router; `/readyz`; no-store caching on the dashboard and on the views, tasks and success-plan paths.
  - `web/customer_routes.py`: the dashboard data.
  - `templates/home.html`: rebuilt as the executive dashboard.
  - `static/style.css`: chart and saved-view styles. There are no inline styles.
- **Configuration:**
  - `config.py`: `CSP_CELL_REGION`, `AWS_REGION` and `CSP_WORKER_EXPECTED`. Production requires a cell, and the cell must match the AWS region.
  - `.env.example` documents them.
- **Integration:**
  - `cache.py` and `receiver.py` enforce the cell.
  - `sync.py` counts the `other_region` records and keeps them out of drift.
  - `worker.py` adds the `ops_metrics` (every minute) and `residency` (daily) jobs.
- **Other:**
  - `db.py`: saved-view indexes.
  - `log.py`: the metric fields.
  - `services/modules.py`: Reports is live.
- **Build:**
  - `pyproject.toml`: 0.10.0, plus the `real_mongo` and `performance` markers.
  - `requirements.txt`: openpyxl and et-xmlfile. `requirements-dev.txt`: cfn-lint.
  - `.github/workflows/ci.yml`: cfn-lint and the `real-mongo` job.
- **Tests:**
  - `conftest.py`: resets the cell between tests.
  - `test_config.py`: the cell rules.
  - `test_seed_and_pages.py`: every module is built.
- **Docs:** `README.md`, `RELEASE_NOTES.md`, `DECISIONS.md`, `DATA_MODEL.md`, `SECURITY.md`, `INTEGRATION.md`, `TEST_PLAN.md`.

## 5. Database and schema changes

- **New collection `saved_views`:** unique index on (owner, target, name), plus an index on (target, shared).
- **New meta document `residency_check`:** the latest check result.
- **New worker job states** for `ops_metrics` and `residency`.

Nothing existing changes shape. Every change is additive, so no migration is needed. DATA_MODEL.md has the Phase 10 section.

## 6. API and integration changes

- **`GET /readyz`:** no session needed. Returns status, version, cell and the named checks, with no counts or data. Answers 200 when ready, 503 otherwise.
- **`/reports`, `/reports/{key}`, `/reports/{key}/export`:** sign-in required. **`POST /views`, `/views/{id}/delete`, `/views/default`:** sign-in and CSRF required.
- **CRM event receiver:** in a cell, an event for another region's account now gets `200 {"ignored": "other_region"}` after the signature check, and nothing is stored.
- **Sync:** reports `other_region` separately. Those records are not counted as drift.

There is no CRM API, contract or webhook change.

## 7. Tests executed

| Check | Command |
|---|---|
| Full suite (in-memory MongoDB) | `pytest` |
| Lint | `ruff check .` |
| Dependency audit | `pip-audit -r requirements.txt` |
| Package build | `python -m build` check |
| CloudFormation | `cfn-lint deploy/cloudformation/*.yaml` (also run inside `test_deploy_templates.py`) |
| Performance on the mock | `pytest -m performance` (25× the synthetic data, about 1,000 accounts) |
| Real MongoDB | `CSP_TEST_MONGODB_URI=… pytest -m "real_mongo or performance"`: run in CI job `real-mongo` on PR #19 against a MongoDB 8.0 service, and locally against MongoDB 8.0.23 on 2026-12-13 |
| Backup drill | `python scripts/backup_drill.py --uri mongodb://localhost:27017 --factor 50` against a local MongoDB 8.0.23 |
| Residency demonstration | Both cells were built from the fake CRM and checked, and the unsplit development database was checked against eu-west-1 |
| Browser review | Fake mode, as the CS leader and then as a CSM: the dashboard, the Revenue page against the dashboard, a grouped report, saving a shared default view, and that view seen with the CSM's own access |

## 8. Tests passed and failed

| Check | Result |
|---|---|
| Full suite | **694 passed, 13 skipped, 0 failed** (707 tests). The main run used `-p no:logging` and passed 691. Its three logging tests need pytest's log capture, so they were run on their own without that flag, and all three passed. The 13 skips are the 10 real-MongoDB tests and the 3 real-server performance cases; there is no local MongoDB |
| Phase 10 tests | `test_reports` 15, `test_saved_views_export` 15, `test_residency` 11, `test_monitoring` 7, `test_deploy_templates` 12, `test_phase10_security` 8 (each runs for many routes and roles), `test_end_to_end` 4, `test_performance` 3 on the mock: all pass |
| Fake-CRM live tests (`test_live_crm.py`) | Pass against the sibling Fake-CRM checkout |
| `ruff check .` | All checks passed |
| `pip-audit -r requirements.txt` | No known vulnerabilities |
| Package build check | OK |
| `cfn-lint` on the three templates | No errors or warnings |
| Browser console on the pages reviewed | No errors (including CSP violations) |
| Real MongoDB tests (CI job `real-mongo`, MongoDB 8.0, commit 70a8713) | **16 passed, 1 skipped, 0 failed.** That covers the server version and indexes, TTL indexes, validators, unique saved-view names, every report for six roles, saved views and defaults, cache upserts, the residency check queries, worker jobs and readiness, the web app served from the server, and the performance budgets on a real server. The CI log gives only the summary and does not name the skipped test (locally the selection is 16 tests) |
| PR #19 CI, lint, test and audit job | 661 passed, 14 skipped (the Fake-CRM live tests need the sibling checkout, which CI does not have); ruff, cfn-lint, pip-audit and the build check passed |
| Real MongoDB tests, locally (MongoDB 8.0.23, 2026-12-13) | **16 passed, 0 skipped, 0 failed** |
| Backup drill (2026-12-13) | **Passed.** 82 collections and 57,827 documents (19.0 MB): backup 0.34 s, restore 2.9 s, verification 4.08 s, recovery total 6.98 s against the 2-hour RTO. All collections and indexes matched, the five pages answered 200 and the default view applied. Evidence: `docs/phase-10/evidence/backup-drill-2026-12-13.md` |
| `docker build` | **Not run.** Docker is not installed (section 11, item 7) |

**Defects found and fixed during Phase 10 testing:**
1. **Dashboard caching.** The dashboard was served without `Cache-Control: no-store`, so a shared browser could keep a copy. Found by the security sweep. Fixed with `NO_STORE_PATHS`.
2. **Saved views did not save.** The save form had no CSRF token, because `_reports.html` imported the token macro without its context. Every save was refused with "Your form expired". The tests had missed it: they took the token from the sign-out form. Found in the browser review. Fixed, and two checks now catch it:
   - the saved-view tests read the token from the form itself;
   - the release sweep fails any page that renders a POST form without a token, or uses an inline style.
3. **ALB health check.** It pointed at `/readyz`, which would have taken healthy web tasks out of service whenever the worker was late. It now uses `/healthz`, and the separate uptime stack watches `/readyz`.
4. **Residency check gaps.** The check missed leaks tied to accounts unknown to the cell, and missed the two collections keyed by account `_id`. Both are fixed, and both are covered by `test_the_check_finds_a_planted_leak_and_the_worker_alerts`.

**Measured results:**

| What | Result | Budget |
|---|---|---|
| CEO dashboard, about 1,000 accounts (mock) | 0.64 s | 6 s on mock / 1.5 s on a real server |
| Each report for the CEO (mock) | 0.25 to 1.77 s (slowest: `health_movers`) | 6 s / 1.5 s |
| A CSM's pages (mock) | ≤ 0.11 s | |
| eu-west-1 cell built from the fake CRM | 7 accounts, 19 contacts; check passed | Only EU records |
| us-east-1 cell | 32 accounts, 74 contacts; check passed | Only US records; together the cells cover all 39 accounts and 93 contacts with no overlap |
| Development database checked against eu-west-1 | Fails with findings, as it should | A mixed database must fail |
| Dashboard against the Revenue page, 2026 Q4 | Same figures: new $361,500, expansion, churn and contraction $0, GRR and NRR 100.0% | Must match |

## 9. Security and data-residency implications

- **Reports:** every report enforces record-level and field-level authorization (PRD 13).
  - Scope is the CRM grant. A CSM sees their own book; support sees no commercial columns, and the page says why.
  - Revenue and automation reports need their permissions.
  - The browser review confirmed that a shared view runs with the viewer's own access: the CS leader sees 37 accounts and the CSM sees 8.
- **Exports:** they carry only what the screen shows. Spreadsheet formulas are neutralised. Each export is audited with its format, row count and filters as flat fields.
- **Inputs and pages:** filters are checked against allowed values before they reach a query. Report pages send no-store, a strict CSP and no-referrer.
- **Residency:**
  - a cell refuses other regions' records at the cache, the receiver and the sync;
  - contacts are trimmed to their in-cell account links;
  - the daily check fails readiness and alerts on any finding;
  - production requires `CSP_CELL_REGION`, and the cell must match `AWS_REGION`.
- **Deployment templates:**
  - the KMS key is single-region;
  - the Atlas backup policy has no cross-region copy;
  - nothing replicates between regions;
  - tasks are private with read-only filesystems;
  - secrets come from Secrets Manager;
  - access is HTTPS only (TLS 1.3 policy) behind WAF;
  - logs are kept 400 days and encrypted.
- **Not covered:** cross-region aggregate reporting. Each cell reports only on its own region. A company-wide view across the US and EU needs an approved design (section 11).

## 10. Cross-repository changes required

**None for this phase.** One recommended follow-up for the CRM: a region filter on the batch sync. Today each cell pulls every record and drops other regions' records itself. The EU data never reaches the US cell's storage, but it does cross the wire. Changing that is a contract change (Fake-CSP first) and a CRM change. Both need your approval.

## 11. Outstanding issues and risks

| # | Item | Needed before go-live | Owner |
|---|---|---|---|
| 1 | ~~MongoDB Server is not installed locally~~ **Closed:** MongoDB 8.0.23 installed on 2026-12-13; the backup drill passed and the real-MongoDB tests pass locally (16 passed) | None | Done |
| 2 | **AWS is deployed only as a rehearsal.** On 2026-12-14 the registry and the us-east-1 cell were deployed in us-east-2 with synthetic data and came up healthy (`evidence/rehearsal-us-east-2-2026-12-14.md`, CSP-D-109). No cell runs in its own region yet, because the AWS project allows only us-east-2 | An AWS account with us-east-1 and eu-west-1; deploy the registry and both cells; run runbook section 6 | You / platform |
| 3 | **Atlas is not provisioned**: no PrivateLink, customer-managed key or backups yet | An Atlas project per region, built from `deploy/atlas` | You / platform |
| 4 | **Production RPO and RTO are not measured** | The first staging point-in-time restore, timed and recorded (runbook 4.3) | Ops |
| 5 | **Alarms have not been seen firing** | Force each alarm in staging (runbook section 6) | Ops |
| 6 | **No load test.** Timings are one user in sequence, and no load tool is approved | Approve a tool; test a staging cell | You |
| 7 | **Docker image not built locally** (Docker is not installed) | CI or a build host builds and scans it on push (ECR scan on push) | Platform |
| 8 | **Retention and deletion policy** is still open (DECISIONS) | Decide periods per collection | You / legal |
| 9 | **Cross-region aggregates** are not designed | Decide whether leaders need a combined US and EU view | You |
| 10 | **CRM sync region filter** (section 10) | Optional; contract and CRM change | You |
| 11 | ~~Real MongoDB in CI has never run~~ **Closed:** the `real-mongo` job passed on PR #19 (16 passed, 1 skipped) | None | Done |
| 12 | **mongorestore time grows with data size.** At the drill's rate, restore is projected at 27 minutes for 10 GB and 136 minutes for 50 GB, so a dump-based restore of a cell over about 44 GB would miss the RTO | Production restores from Atlas snapshots; time the staging restore (item 4) at realistic volume | Ops |

## 12. Acceptance criteria status

### A. PRD section 17: functional acceptance (development environment)

| Criterion | Status | Evidence |
|---|---|---|
| Accounts and hierarchies synchronize from CRM | Met | `test_full_sync_fills_the_cache`, `test_event_refreshes_the_cache_and_duplicates_do_no_work`, `test_hierarchy_navigation`; end-to-end `test_a_crm_change_reaches_the_dashboard_reports_and_export` |
| CRM-owned fields are not editable in CSP | Met | `test_write_while_crm_owns_the_capability_fails_and_is_audited`, `test_changes_are_refused_while_the_crm_owns`, `test_an_assessment_links_to_the_crm_renewal_and_copies_no_commercial_fields` |
| CSM assignments managed in CSP and mirrored to CRM | Met | `test_csm_assignment_is_queued_audited_and_delivered`, `test_leader_changes_an_assignment_end_to_end`, `test_an_older_write_is_superseded` |
| Contacts and products display; Customer 360 | Met | `test_tabs_respect_object_scopes`, `test_products_catalog_and_detail`, `test_relationship_context_is_saved_beside_the_crm_contact`, `test_timeline_merges_sources_and_filters` |
| Health models are configurable | Met | `test_criteria_and_categories_are_configuration`, `test_thresholds_are_configuration`, `test_model_admin_through_the_pages` |
| Scores are correct and explained | Met | `test_weighted_score_by_hand`, `test_factors_and_changes`, `test_rounding_is_half_up_at_each_level` |
| History and model versions are kept | Met | `test_history_is_appended_never_rewritten`, `test_publishing_adds_a_version_and_keeps_old_scores` |
| Health changes trigger alerts and playbooks | Met | `test_alerts_fire_on_the_transition_and_resolve`, `test_health_event_launches_at_risk_once` |
| Structured data is consolidated | Met | `test_facts_are_verified_and_source_linked`, `test_start_up_builds_intelligence_for_every_eligible_account` |
| AI summaries and sentiment for approved sources | Met | `test_processing_needs_a_provider_the_switch_the_region_and_approval`, `test_cs_internal_notes_need_approval_and_the_source_switch` |
| AI insights are cited and distinct from facts | Met | `test_insights_are_labelled_cited_and_carry_processing_metadata`, `test_the_account_tab_separates_facts_from_interpretation` |
| ARR and historical snapshots | Met | `test_start_up_builds_snapshots_and_closes_ended_periods`, `test_a_closed_period_never_changes_and_a_late_correction_is_carried_forward_once` |
| GRR and NRR follow the documented rules | Met | `test_revenue_formula_cases_from_the_rules`, `test_the_rules_table_and_the_test_cases_list_the_same_cases`; the dashboard matched the Revenue page in the browser |
| Renewal assessments link to CRM renewals | Met | `test_an_assessment_links_to_the_crm_renewal_and_copies_no_commercial_fields`, `test_one_assessment_per_crm_renewal_with_optimistic_locking` |
| CSQLs create one CRM opportunity | Met | `test_a_csql_creates_exactly_one_crm_opportunity`, `test_a_failed_delivery_is_sent_again_with_the_same_key` |
| Templates and visual workflows | Met | `test_library_has_the_ten_prd_templates_published`, `test_builder_operations_and_validation`, `test_build_publish_and_launch_over_http` |
| Playbooks run and tasks are tracked | Met | `test_execution_runs_tasks_branch_wait_and_completes`, `test_task_dependencies_block_completion`; end-to-end `test_a_launched_playbook_counts_as_open_until_it_completes`, `test_an_overdue_task_shows_on_the_dashboard_and_in_the_tasks_report` |
| Automation triggers, conditions, actions, logs and retries | Met | `test_a_matching_event_runs_every_action_once`, `test_a_failing_action_is_retried_without_repeating_the_others`, `test_failed_runs_can_be_retried_and_queued_runs_cancelled`, `test_step_logs_record_the_values_seen_with_commercial_values_masked` |
| Long-running workflows survive restarts | Met | `test_a_delay_survives_a_restart`, `test_a_step_interrupted_by_a_restart_is_recovered_once`, `test_the_queue_survives_a_crash` |
| Surveys are created and published | Met | `test_builder_questions_order_required_and_validation`, `test_published_versions_are_immutable_and_stale_edits_refused` |
| Email, in-app, playbook and link distribution | Met | `test_email_send_writes_the_outbox_delivers_and_reminds`, `test_demo_app_proves_the_embed_end_to_end`, `test_playbook_survey_step_waits_and_follows_up_on_a_detractor`, `test_links_for_a_contact_an_account_and_anyone` |
| Attribution or anonymity as configured | Met | `test_named_response_is_attributed_and_sets_off_events_health_and_alerts`, `test_hide_person_keeps_the_account_but_never_the_contact`, `test_fully_anonymous_responses_have_no_account_and_feed_no_health` |
| Survey results reach intelligence and scoring | Met | `test_health_and_intelligence_read_attributed_survey_scores`; end-to-end `test_a_survey_answer_moves_nps_on_the_dashboard` |
| Portfolio, health, revenue and execution dashboards | Met | `test_dashboard_has_every_prd_metric_for_an_executive`, `test_every_report_the_role_may_run_works_and_stays_in_scope`, `test_grouped_rows_link_to_the_filtered_records`; browser review |
| API and UI permissions enforced | Met | `test_permission_matrix`, `test_every_private_page_needs_sign_in`, `test_every_form_post_needs_a_csrf_token`, `test_a_csm_sees_only_their_book_and_an_executive_sees_all`, `test_a_shared_view_runs_with_the_viewers_access_not_the_authors` |
| Restricted fields protected | Met | `test_support_gets_no_commercial_columns_and_is_told_why`, `test_export_leaves_out_commercial_columns_without_the_grant`, `test_audit_redacts_restricted_values`, `test_contacts_and_raw_commercial_values_never_reach_the_ai` |
| Integration events and important actions auditable | Met | `test_denials_are_audited`, `test_csv_export_matches_the_screen_and_is_audited`, `test_saving_a_view_keeps_only_valid_filters_and_audits`, `test_valid_event_is_stored_once` |
| **Backups, recovery and regional controls tested before production** | **Partly met.** Regional controls are tested in the application, and backup and restore pass the local drill. **Production backup and recovery are not tested** | `test_residency.py` (11 tests); backup drill passed 2026-12-13 (`docs/phase-10/evidence/`); no Atlas restore yet |

### B. Phase 10 production gate: "verified rather than assumed"

| Requirement | Status | What would verify it |
|---|---|---|
| Production security | **Partly verified.** Application controls pass the release sweep, pip-audit and the templates' security tests. The deployed WAF, TLS, KMS and IAM have not been seen working | Staging deploy; runbook section 6 |
| Regional architecture | **Partly verified.** Cell enforcement and the check are tested locally, and the templates are single-region. No AWS cells exist | Deploy both cells; run the residency check in each |
| Backup | **Partly verified.** The local drill passed: a mongodump backup restores every collection and index, and the app runs on it. The Atlas policy is written, but no Atlas backup exists | First Atlas snapshot and staging restore |
| Recovery (RPO 1 h, RTO 2 h) | **Not verified** | Timed staging point-in-time restore (runbook 4.3) |
| Monitoring | **Partly verified.** `/readyz`, the metrics line and alerts are tested. Alarms are linted, not fired | Force alarms in staging |
| Deployment | **Partly verified.** The image builds from the Dockerfile, and the registry and cell templates deployed cleanly in a us-east-2 rehearsal: services, load balancer, WAF, KMS, logs, metric filters and alarms all came up (CSP-D-109). Not yet deployed in a cell's own region, and not from CI | Deploy both cells in their regions from CI |

**Phase 10 status: closed by the project owner on 2026-12-14 with the production criteria deferred (CSP-D-110). Not ready for production.** Section 11 is the deferred work. Item 11 is closed by the PR's CI run, and item 1 by the local drill. Items 2 to 6 and 12 need AWS and Atlas staging access, which this project does not have yet.
