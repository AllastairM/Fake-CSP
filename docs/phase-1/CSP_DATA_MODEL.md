# Phase 1: CSP data model

| | |
|---|---|
| Database | MongoDB, one database per deployment cell (`MONGODB_DB`, default `fake_csp`); mongomock in tests |
| PRD | 5, 6, 7.6, 9, 10, 11, 12, 14.4, 15.5, 18 |
| Status | Draft for review. Collections are built in the phase shown; none exist yet beyond `users`, `audit_log` and `meta` in the skeleton (PR #3) |

## 1. Conventions

| Rule | Detail |
|---|---|
| Ids | String with a type prefix and a ULID, such as `hsc_01JF3Q...`. CRM ids are stored as they are (`acc_00007`) and never reused as CSP ids |
| Account key | Every account-scoped document has `account_id` (the CRM account id) and `data_region` |
| Timestamps | UTC datetimes: `created_at`, `updated_at`; `created_by` and `updated_by` hold CSP user ids |
| Versions | Mutable CSP-owned records have an integer `version`, incremented on each write. Writes use `version` as an optimistic lock (409 on conflict) |
| Immutability | Published health model versions, published playbook and survey versions, score history, revenue snapshots for closed periods and audit entries are never updated, only superseded |
| Synthetic flag | Seeded and fixture documents carry `synthetic: true` |
| Validators | `$jsonSchema` validators on every collection, applied on real MongoDB (mongomock skips them, as in the CRM; tests check shapes in Python instead) |
| Restricted data | No collection has a field for PHI, support content, engineering notes, call content or quota. A test fails if one appears (same check as the contract test) |
| Deletion | Soft delete (`deleted_at`) for user-facing records; hard delete only by retention jobs (section 8) |

## 2. Identity, access and audit

| Collection | Key fields | Indexes | Phase |
|---|---|---|---|
| `users` | `_id`, `email`, `name`, `role`, `is_admin`, `active`, `crm_user_id`, `crm_matched_at`, `home_region`, `timezone`, `last_login_at` | unique `email`; sparse unique `crm_user_id` | 2 (exists) |
| `access_grants` | `user_id`, `crm_user_id`, `account_scope` (all, assigned, none), `account_ids[]` (when assigned), `field_classes[]`, `crm_role`, `etag`, `fetched_at`, `expires_at` | unique `user_id`; TTL on `expires_at` + 1 day | 3 |
| `audit_log` | `_id`, `at`, `actor_id`, `actor_type` (user, worker, crm), `action`, `object`, `record_id`, `account_id`, `changes` (masked), `request_id`, `outcome` | `at`; `(record_id, at)`; `(actor_id, at)`; `(account_id, at)` | 2 (exists) |
| `meta` | seed version, schema version, contract version | — | 2 (exists) |
| `saved_views` | `user_id`, `page`, `name`, `filters{}`, `is_default`, `shared_with_role` | `(user_id, page)` | 10 |

## 3. CRM cache (read-only copies; CRM is the owner)

Every `crm_*` document has: `_id` (CRM id), `crm_version`, `crm_updated_at`, `synced_at`, `deleted` (tombstone), `data_region`, `redacted_fields[]` and the fields listed. Nothing outside the CRM sync code writes these collections.

| Collection | Fields kept | Indexes | Phase |
|---|---|---|---|
| `crm_accounts` | `display_name`, `legal_name`, `account_type`, `lifecycle_stage`, `status`, `industry`, `sub_industry`, `employee_band`, `region`, `hq_country`, `org_role`, `parent_id`, `owner_id`, `ae_id`, `sdr_id`, `csm_id` (projection echo), `onboarding_owner_id`, `customer_since`, `go_live_date`, `churned_at`, `arr_usd`, `billing_status`, `external_ids{}` | `display_name` (text); `parent_id`; `csm_id`; `account_type`; `(crm_updated_at, _id)` | 4 |
| `crm_hierarchy` | `parent_id`, `child_id`, `type`, `effective_from`, `effective_to` | `parent_id`; `child_id` | 4 |
| `crm_contacts` | `first_name`, `last_name`, `title`, `email`, `phone`, `accounts[]` (`account_id`, `stakeholder_role`, `is_primary`) | `accounts.account_id`; `email` | 4 |
| `crm_products` | `name`, `category`, `description`, `status`, `owner_id` | — | 4 |
| `crm_contracts` | `account_id`, `name`, `status`, `start_date`, `end_date`, `term_months`, `arr_usd`, `currency`, `auto_renew` | `account_id`; `end_date` | 4 |
| `crm_subscriptions` | `account_id`, `contract_id`, `product_id`, `site_id`, `quantity`, `arr_usd`, `start_date`, `end_date`, `status` | `account_id`; `product_id`; `end_date` | 4 |
| `crm_renewals` | `account_id`, `contract_id`, `owner_id`, `renewal_date`, `current_arr_usd`, `expected_arr_usd`, `forecast_confidence`, `outcome`, `outcome_reason` | unique `contract_id`; `(renewal_date, outcome)` | 7 |
| `crm_arr_movements` | `account_id`, `type` (new, expansion, contraction, churn), `arr_usd`, `currency`, `amount`, `fx_rate`, `fx_date`, `date`, `ref_id` | `(date, type)`; `account_id` | 7 |
| `crm_opportunities` | `account_id`, `csql_id`, `name`, `stage`, `amount_usd`, `close_date`, `owner_id`, `is_closed`, `is_won` | unique sparse `csql_id`; `account_id` | 7 |
| `crm_usage` | `account_id`, `licensed_users`, `active_users`, `feature_adoption_pct`, `trend_pct`, `docs_processed_30d`, `source`, `as_of` | unique `account_id` | 4 |
| `crm_support_summary` | `account_id`, `open_by_severity{}`, `escalations_open`, `sla_breaches_90d`, `median_resolution_hours_90d`, `csat_90d`, `as_of` | unique `account_id` | 5 |
| `crm_onboarding` | `account_id`, `name`, `status`, `kickoff_date`, `target_go_live`, `actual_go_live`, `milestones[]` (`name`, `status`, `due_date`, `completed_at`) | `account_id` | 4 |
| `crm_users` | `email`, `name`, `role`, `manager_id`, `active` | unique `email` | 3 |

## 4. CSP-owned account data

| Collection | Key fields | Indexes | Phase |
|---|---|---|---|
| `csm_assignments` | `account_id` (unique), `primary_csm_id`, `backup_csm_id` (CSP user ids), `cs_team_id`, `effective_at`, `assigned_by`, `reason`, `version`, `projection_status` (pending, synced, failed), `projected_version` | unique `account_id`; `primary_csm_id`; `cs_team_id`; `projection_status` | 4 |
| `csm_assignment_history` | `account_id`, `from{}`, `to{}`, `effective_at`, `assigned_by`, `reason`, `source` (csp, migration) | `(account_id, effective_at)` | 4 |
| `cs_teams` | `name`, `manager_id`, `member_ids[]`, `active` | unique `name` | 4 |
| `cs_segments` | `name`, `description`, `rules[]` (optional automatic rules), `active` | unique `name` | 4 |
| `account_cs_profile` | `account_id`, `segment_id`, `health_model_id`, `lifecycle_note`, `version` | unique `account_id` | 4 |
| `contact_relationships` | `account_id`, `contact_id` (CRM), `roles[]` (executive sponsor, champion, decision maker, primary relationship contact), `relationship_status`, `last_engagement_at` | unique `(account_id, contact_id)` | 4 |
| `activities` | `account_id`, `type` (meeting, call, email, note, milestone), `subject`, `body` (CSP-authored text only), `occurred_at`, `user_id`, `related{}` | `(account_id, occurred_at)`; `user_id` | 4 |
| `tasks` | `account_id`, `title`, `owner_id`, `due_date`, `priority`, `status`, `source` (manual, playbook, automation), `source_ref`, `completed_at` | `(owner_id, status, due_date)`; `account_id` | 4 |
| `timeline_events` | `account_id`, `at`, `kind`, `ref_collection`, `ref_id`, `summary` (no restricted text), `visibility_class` | `(account_id, at)` | 4 |

## 5. Health scoring

| Collection | Key fields | Indexes | Phase |
|---|---|---|---|
| `health_models` | `name`, `description`, `status` (draft, active, retired), `current_version_id`, `assignment_rules[]` (segment, product, lifecycle stage) | unique `name` | 5 |
| `health_model_versions` | `model_id`, `version` (integer), `categories[]` (`key`, `name`, `weight`, `rules[]`), `thresholds[]` (`status`, `min`, `max`), `missing_data` (`exclude_and_reweight`, `score_as_zero`, `use_last_known` with max age), `stale_after_days`, `published_at`, `published_by` | unique `(model_id, version)` | 5 |
| `health_scores` | `account_id`, `model_id`, `model_version`, `score`, `status`, `category_scores[]` (`key`, `score`, `weight`, `inputs[]` with `source`, `as_of`, `value`), `factors[]` (explanation), `previous_score`, `score_change`, `calculated_at`, `trigger` (scheduled, event, manual), `triggered_by`, `override` (`score`, `status`, `reason`, `by`, `expires_at`) | `(account_id, calculated_at)`; `(status, calculated_at)` | 5 |
| `health_current` | `account_id` (unique), latest `health_scores` id, `score`, `status`, `trend`, `calculated_at`, `projection_status`, `projected_version` | unique `account_id`; `status` | 5 |
| `health_alert_rules` | `name`, `condition` (threshold cross, decline by N, enters At Risk or Critical, critical input stale), `recipients` (csm, manager, roles, users), `playbook_template_id`, `active` | — | 5 |
| `health_legacy_history` | `account_id`, `at`, `score`, `status`, `source: crm` (imported at cutover, read-only) | `(account_id, at)` | 5 |

Changing a model never rewrites `health_scores`. New scores reference the new version (PRD 7.1).

## 6. Intelligence, revenue and CSQL

| Collection | Key fields | Indexes | Phase |
|---|---|---|---|
| `intelligence_insights` | `account_id`, `kind` (summary, sentiment, topic, signal, next_action), `content`, `label` (verified fact or AI interpretation), `period_from`, `period_to`, `sources[]` (`collection`, `id`, `as_of`), `model_provider`, `model_version`, `processed_at`, `processing_region`, `feedback[]` | `(account_id, kind, processed_at)` | 6 |
| `ai_requests` | `insight_id`, `purpose`, `field_classes_sent[]`, `region`, `status`, `latency_ms`, `error` (no prompt or response text kept beyond retention) | `processed_at` (TTL 30 days) | 6 |
| `renewal_assessments` | `account_id`, `crm_renewal_id`, `crm_contract_id`, `renewal_date`, `current_arr_ref`, `risk` (low, medium, high), `confidence` (0–100), `sentiment`, `strategy`, `next_action`, `owner_id`, `notes`, `review_date`, `version` | unique `crm_renewal_id`; `(review_date)`; `owner_id` | 7 |
| `revenue_periods` | `period` (`2026-Q4`, `2026-12`), `kind` (month, quarter, year), `start`, `end`, `status` (open, closed), `closed_at` | unique `period` | 7 |
| `revenue_snapshots` | `period`, `scope` (company, segment, csm, product, account), `scope_id`, `starting_arr`, `new_arr`, `expansion_arr`, `contraction_arr`, `churn_arr`, `ending_arr`, `grr`, `nrr`, `currency: USD`, `complete` (bool), `computed_at`, `source_watermark` | unique `(period, scope, scope_id)` | 7 |
| `csqls` | `account_id`, `type` (upsell, cross-sell, additional users, additional sites), `product_ids[]`, `additional_units`, `estimated_arr_usd`, `expected_close_date`, `business_need`, `qualification_notes`, `meddpic{}`, `owner_id`, `status` (draft, submitted, created, failed, won, lost), `crm_opportunity_id`, `submission` (`attempts`, `last_error`, `next_retry_at`, `idempotency_key`) | `account_id`; unique sparse `crm_opportunity_id`; `status` | 7 |

Revenue rules (PRD 9.4: "document consistent cohort, period, currency and movement rules"):

- Periods are calendar months and quarters in UTC. Starting ARR is the sum of active subscription ARR at 00:00 UTC on the first day; ending ARR at 00:00 UTC on the day after the last.
- Movements come only from `crm_arr_movements`, dated within the period. Expansion, contraction and churn are never inferred from current account ARR (PRD 9.2).
- The cohort for GRR and NRR is accounts with starting ARR > 0. New ARR from accounts that started the period at zero is reported separately and excluded from both ratios.
- If starting ARR is 0, GRR and NRR are `null` and shown as "Not applicable", never 0% or 100%.
- If the sync watermark for ARR movements is earlier than the period end, the snapshot is `complete: false` and shown as provisional.
- Closed periods are frozen. A late CRM correction to a closed period is recorded as an adjustment in the next open period and flagged, not written back into the frozen snapshot.
- Reporting currency is USD; source currency, amount, rate and rate date are kept from the CRM (PRD 9.5).

## 7. Playbooks, automation and surveys

| Collection | Key fields | Indexes | Phase |
|---|---|---|---|
| `playbook_templates` | `name`, `category`, `description`, `target_segment_ids[]`, `status` (draft, published, archived), `current_version_id` | unique `name` | 8 |
| `playbook_versions` | `template_id`, `version`, `graph` (`nodes[]`: start, trigger, condition, branch, task, wait, notification, email, assignment, survey, milestone, escalation, completion; `edges[]`), `completion_criteria`, `published_at` | unique `(template_id, version)` | 8 |
| `playbook_executions` | `account_id`, `template_id`, `version`, `status` (running, paused, completed, cancelled, failed), `started_by`, `trigger_ref`, `current_nodes[]`, `step_log[]`, `started_at`, `completed_at` | `(account_id, status)`; `(status, updated_at)` | 8 |
| `success_plans` | `account_id`, `objectives[]` (`objective`, `outcome`, `metric`, `target`, `owner_id`, `target_date`, `status`, `progress_pct`, `evidence`), `milestones[]`, `status`, `version` | `account_id` | 8 |
| `automations` | `name`, `trigger` (type and filter), `conditions` (AND/OR groups), `actions[]`, `status` (draft, active, inactive), `version`, `run_as` (user id whose permissions apply) | `(status, trigger.type)` | 8 |
| `automation_runs` | `automation_id`, `version`, `trigger_ref`, `dedupe_key`, `status`, `actions[]` (each with status and error), `started_at`, `finished_at` | unique `dedupe_key`; `(automation_id, started_at)` | 8 |
| `surveys` | `name`, `type` (NPS, CSAT, CES, relationship, onboarding, post-support, renewal, custom), `status`, `current_version_id`, `anonymous` | unique `name` | 9 |
| `survey_versions` | `survey_id`, `version`, `questions[]` (`key`, `kind`, `text`, `required`, `options[]`), `expires_after_days`, `published_at` | unique `(survey_id, version)` | 9 |
| `survey_distributions` | `survey_id`, `version`, `channel` (email, in_app, playbook, link), `account_id`, `contact_id`, `token_hash`, `expires_at`, `delivery_status`, `reminders_sent` | unique `token_hash`; `(account_id, survey_id)` | 9 |
| `survey_responses` | `survey_id`, `version`, `distribution_id`, `account_id`, `contact_id` (null when anonymous), `answers{}`, `score`, `submitted_at` | `(survey_id, submitted_at)`; `account_id` | 9 |
| `notifications` | `user_id`, `kind`, `title`, `link`, `dedupe_key`, `read_at` | `(user_id, read_at)`; unique `dedupe_key` | 4 |

## 8. Integration and background work

| Collection | Key fields | Indexes | Phase |
|---|---|---|---|
| `event_inbox` | `event_id`, `type`, `record{}`, `occurred_at`, `received_at`, `status`, `attempts`, `next_attempt_at`, `last_error`, `lease_owner`, `lease_expires_at` | unique `event_id`; `(status, next_attempt_at)`; TTL 7 days after `processed_at` | 3 |
| `outbox` | `kind` (csm_assignment, health_summary, csql), `account_id`, `payload`, `idempotency_key`, `status`, `attempts`, `next_attempt_at`, `last_error`, `lease_owner`, `lease_expires_at`, `created_by` | unique `idempotency_key`; `(status, next_attempt_at)` | 3 |
| `jobs` | `kind`, `args{}`, `dedupe_key`, `run_after`, `status` (queued, running, succeeded, failed, dead, cancelled), `attempts`, `max_attempts`, `lease_owner`, `lease_expires_at`, `last_error`, `run_as` | `(status, run_after)`; unique sparse `dedupe_key` | 3 |
| `schedules` | `name`, `cron`, `job_kind`, `args{}`, `next_run_at`, `last_run_at`, `enabled` | unique `name` | 3 |
| `sync_checkpoints` | see [BATCH_SYNC_CONTRACT.md](BATCH_SYNC_CONTRACT.md) section 4 | unique `object` | 3 |
| `sync_runs` | `object`, `kind`, `started_at`, `finished_at`, `counts{}`, `outcome` | `(object, started_at)` | 3 |
| `sync_errors` | `object`, `record_id`, `version`, `error`, `attempts`, `status` | `(status, object)` | 3 |

## 9. Retention

| Data | Kept for |
|---|---|
| Audit log | 7 years (production); demo: until reset |
| Health score history, revenue snapshots | Life of the account plus 2 years |
| Event inbox (processed) | 7 days; dead letters until resolved |
| Outbox and jobs (succeeded) | 30 days |
| AI request metadata | 30 days; no prompt or response bodies stored |
| CRM cache entries marked deleted | 30 days, then purged |
| CSP records for an account the CRM archives | Read-only for 2 years, then purged unless a legal hold applies |

These are proposed defaults for production; they need confirming against contractual and regulatory requirements before production use (PRD 15.5).
