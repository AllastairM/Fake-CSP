# CSP data model: what is built

The full planned model, with the phase that builds each collection, is [phase-1/CSP_DATA_MODEL.md](phase-1/CSP_DATA_MODEL.md). This file lists only what exists in the code. Indexes and validators are defined in `src/csp/db.py`.

The CSP has its own MongoDB database (`MONGODB_DB`, default `fake_csp`). It never stores restricted CRM fields.

## Collections built in guide Phase 2

| Collection | Purpose | Key fields | Indexes |
|---|---|---|---|
| `users` | CSP users and their CRM link | `_id` (`csu_*`), `email`, `name`, `role`, `is_admin`, `active`, `crm_user_id`, `crm_matched_at`, `last_login_at`, `department`, `timezone`, `synthetic` | unique `email`; sparse unique `crm_user_id` |
| `crm_users` | Cached CRM user directory, used for matching and for showing owner names | `_id` (`usr_*`), `email`, `name`, `role`, `manager_id`, `active`, `refreshed_at` | unique `email` |
| `audit_log` | Who did what | `_id` (`aud_*`), `at`, `actor_id`, `actor_name`, `action`, `object`, `record_id`, `changes`, `detail`, `request_id` | `at`, `record_id`, `actor_id`, `request_id` |
| `meta` | Seed version | `_id: "seed"`, `version`, `seeded_at` | — |

`crm_users` is listed for Phase 3 in the Phase 1 data model. It was built early because email matching (a Phase 2 work item) needs the directory, and Customer 360 needs owner names without calling the integration-only `GET /users` while a person waits.

## Collections built in guide Phase 3 (CRM integration)

| Collection | Purpose | Key fields | Indexes |
|---|---|---|---|
| `crm_accounts`, `crm_contacts`, `crm_hierarchy_edges`, `crm_products`, `crm_contracts`, `crm_subscriptions`, `crm_renewals`, `crm_arr_movements`, `crm_opportunities`, `crm_usage`, `crm_support_summaries`, `crm_onboarding_projects`, `crm_user_records` | Versioned cache of CRM records read as the integration user (COMMERCIAL fields, never restricted classes). Not shown on pages yet | `_id` (CRM id), `version`, `updated_at`, `deleted`, `record`, `account_id`, `synced_at`, `source` (`sync`, `event`, `reconcile`) | `account_id`, `synced_at` |
| `event_inbox` | CRM change events, stored before processing | `_id` (event id), `type`, `record` (object, id, account, version), `status`, `attempts`, `next_attempt_at`, `lease_owner`, `lease_expires_at`, `last_error`, `received_at`, `expires_at` | `(status, next_attempt_at)`, `received_at`; TTL on `expires_at` (processed events kept 7 days) |
| `event_rejections` | Events refused by the schema check: id and problems only, no body | `event_id`, `problems`, `received_at`, `expires_at` | `received_at`; TTL 30 days |
| `sync_checkpoints` | One per CRM object: lease, watermark, cursor of a pass in progress | `_id` (object), `watermark`, `cursor`, `pass_since`, `lease_owner`, `lease_expires_at`, `last_success_at`, `last_error`, `last_run_id`, `region` (the data region the cursor and watermark were made for, None for every region; contract 1.4.0, CSP-D-125, schema step 4) | — |
| `sync_runs` | Every sync and reconciliation pass | `_id` (`run_*`), `kind`, `object`, `status`, counts, `resumed_from_cursor`, `reconcile` | `started_at`, `(object, started_at)` |
| `sync_errors` | Records a pass could not store (id and error type only) | `run_id`, `object`, `record_id`, `error`, `at` | `run_id`; TTL 30 days |
| `integration_alerts` | Reconciliation drift above 1% | `kind`, `object`, `run_id`, `drift_pct`, `detail`, `resolved` | `(resolved, at)` |
| `crm_outbox` | CSP-to-CRM write-backs waiting, sent or failed | `_id` (`obx_*`), `kind` (`csm_assignment`, `health_summary`, `csql`), `account_id`, `body`, `idempotency_key`, `status`, `attempts`, `next_attempt_at`, `result`, `last_error`, `created_by` | unique `(kind, idempotency_key)`; `(status, next_attempt_at)`; `account_id` |
| `projection_versions` | Per-account version counters for the two projections | `_id` (`{kind}:{account}`), `seq` | — |
| `jobs` | Scheduler state per job | `_id` (job name), `next_run_at`, `lease_owner`, `lease_expires_at`, `last_status`, `last_result`, `last_error` | — |

Validators (`moderate` mode, real MongoDB only): `users` requires `_id, email, name, role, active`; `audit_log` requires `_id, at, actor_id, action, object`.

## Collections built in guide Phase 4 (Customer 360)

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `access_grants` | Each person's CRM access grant, at most 15 minutes old | `_id` (CSP user), `crm_user_id`, `account_scope`, `account_ids`, `object_scopes`, `field_classes`, `crm_role`, `etag`, `fetched_at`, `expires_at`, `purge_at`, `stale` | `crm_user_id`; TTL on `purge_at` |
| `csm_assignments` | Current CSM assignment per account (CSP-owned after cutover) | `_id` (account), `primary_csm_id`, `backup_csm_id`, `cs_team_id` (CSP ids), `crm_primary_csm_id`, `effective_at`, `assigned_by`, `reason`, `version`, `projection_status` (`not_projected`, `pending`, `synced`, `failed`, `superseded`), `projected_version`, `outbox_id`, `source` (`migration`, `csp`), `data_region` | `primary_csm_id`, `backup_csm_id`, `cs_team_id`, `projection_status` |
| `csm_assignment_history` | Every assignment change, imported or made in the CSP | `_id` (`cah_*`), `account_id`, `from`, `to`, `effective_at`, `assigned_by`, `reason`, `source`, `data_region` | `(account_id, effective_at)`, `(source, effective_at)` |
| `cs_teams` | CS teams (CSP-owned) | `_id` (`cst_*`), `name`, `manager_id`, `member_ids`, `active` | unique `name` |
| `contact_relationships` | CSP relationship context for a CRM contact on an account | `_id` (`crl_*`), `account_id`, `contact_id`, `roles` (executive sponsor, champion, decision maker, primary relationship), `relationship_status`, `last_engagement_on`, `updated_by`, `data_region` | unique `(account_id, contact_id)` |
| `activities` | Meetings, calls, emails and notes logged in the CSP | `_id` (`act_*`), `account_id`, `type`, `subject` (200), `body` (5,000), `occurred_at`, `user_id`, `data_region` | `(account_id, occurred_at)`, `user_id` |

`meta` gains `crm_ownership` (the CRM's ownership flags and when they were read). New cache indexes: `crm_accounts` on `record.display_name` and `record.parent_id`, `crm_contacts` on `record.accounts.account_id`, `crm_subscriptions` on `record.product_id`. The timeline is computed on read and not stored (CSP-D-037).

## Collections built in guide Phase 5 (health scoring)

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `health_models` | Each model and its editable draft | `_id` (`hmd_*`), `name`, `description`, `status` (`draft`, `active`, `retired`), `priority`, `is_default`, `assignment` (`lifecycle_stages`, `industries`, `regions`, `product_ids`), `draft` (the spec), `current_version` | unique `name`; `(status, priority)` |
| `health_model_versions` | Published versions, never changed | `_id` (`hmv_*`), `model_id`, `version`, `spec`, `note`, `published_at`, `published_by` | unique `(model_id, version)` |
| `health_scores` | Score history (append-only) | `_id` (`hsc_*`), `account_id`, `model_id`, `model_name`, `model_version`, `scored`, `score`, `status`, `coverage_pct`, `category_scores` (each criterion's value, source, matched rule, score), `missing`, `factors`, `changes`, `score_change`, `calculated_at`, `trigger`, `reasons`, `inputs_as_of`, `data_region` | `(account_id, calculated_at)`, `(model_id, model_version)` |
| `health_current` | The latest result per account | `_id` (account), `score_id`, `score`, `status`, `effective_score`, `effective_status`, `trend`, `model_id`, `model_version`, `coverage_pct`, `calculated_at`, `trigger`, `critical_missing`, `override` (status, score, reason, by, expires), `projection` (what was sent to the CRM and its status), `data_region` | `effective_status`, `model_id` |
| `health_queue` | Accounts waiting for recalculation | `_id` (account), `queued_at`, `reasons`, `gen`, `lease_until` | `queued_at`, `lease_until` |
| `health_legacy_history` | The CRM's own health history, imported read-only | `_id`, `account_id`, `at`, `score`, `status` | `(account_id, at)` |
| `health_alert_rules` | Alert rules | `_id` (`har_*`), `name`, `kind`, `params`, `severity`, `recipients`, `active` | `active` |
| `health_alerts` | Raised alerts | `_id` (`hal_*`), `rule_id`, `account_id`, `title`, `detail`, `score`, `recipients`, `status` (`open`, `acknowledged`, `closed`, `resolved`), `raised_at`, `data_region` | `(account_id, raised_at)`, `(recipients, status)`, `(rule_id, account_id, status)` |
| `notifications` | In-app notifications | `_id` (`ntf_*`), `user_id`, `kind`, `alert_id`, `account_id`, `title`, `at`, `read_at` | `(user_id, read_at, at)` |
| `workflow_events` | Events for later phases' playbooks | `_id` (`wfe_*`), `type` (`health.alert_raised`), `account_id`, `alert_id`, `status`, `score`, `at`, `consumed_by` | `(type, at)`, `account_id` |

`meta` gains `health_legacy_import` (when the CRM history was imported and how many rows). Seed version 4 adds the default model ("Standard health model", version 1: Product Adoption 30%, Customer Engagement 20%, Customer Sentiment 20%, Support Experience 15%, Commercial Health 15%) and three alert rules.

## Collections built in guide Phase 6 (customer intelligence)

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `intelligence_settings` | AI processing settings (one document, `_id` `default`) | `enabled`, `regions_enabled`, `sources.activities`, `send_cs_internal`, `send_commercial_banded`, `period_days`, `topics` (key: `label`, `keywords`, `active`), `external_approved`, `version`, `updated_at`, `updated_by` | — |
| `intelligence_runs` | Each processing run, append-only, with the verified facts it used | `_id` (`irun_*`), `account_id`, `trigger`, `by`, `processed_at`, `period_from`, `period_to`, `region`, `status` (`ok`, `ai_off`, `failed`), `reason`, `provider`, `model_version`, `external`, `classes_sent`, `withheld_facts`, `excluded` (note ref, reason), `facts` (key, label, value, display, ref with collection, id and as-of, class, CRM object), `documents` (note refs used), `settings_version`, `data_region` | `(account_id, processed_at)` |
| `intelligence_insights` | AI interpretation, append-only | `_id` (`ins_*`), `run_id`, `account_id`, `kind` (`summary`, `sentiment`, `topic`, `signal`, `next_action`), `key`, `content`, `refs`, `classes`, `objects`, `label` (always `ai_interpretation`), `provider`, `model_version`, `processed_at`, `processing_region`, `period_from`, `period_to`, `feedback` (by, at, helpful, comment); per kind: summary `items` (text, refs, classes, objects); sentiment `confidence`, `matched`; topic `evidence` (ref, snippet); signal `signal_kind`, `direction`; action `why` | `run_id`, `(account_id, kind)` |
| `intelligence_current` | The latest run per account, for lists | `_id` (account), `run_id`, `processed_at`, `status`, `reason`, `provider`, `model_version`, `overall_sentiment` (after corrections), `signals`, `actions` (with status), `topics` (not dismissed), `data_region` | `status`, `overall_sentiment` |
| `intelligence_corrections` | People's corrections, carried to later runs | `_id` (`icr_*`), `account_id`, `kind` (`sentiment`, `topic`), `key` (note ref or topic), `value`, `original`, `reason`, `by`, `at`, `insight_id`, `data_region` | unique `(account_id, kind, key)` |
| `intelligence_action_state` | What happened to each recommended action | `_id` (`ias_*`), `account_id`, `key`, `status` (`open`, `done`, `not_relevant`), `note`, `by`, `at` | unique `(account_id, key)` |
| `intelligence_queue` | Accounts waiting for a refresh | `_id` (account), `queued_at`, `reasons`, `gen`, `lease_until` | `queued_at`, `lease_until` |
| `ai_requests` | One entry per AI call, metadata only | `_id` (`air_*`), `run_id`, `account_id`, `purpose`, `provider`, `model_version`, `region`, `external`, `field_classes_sent`, `documents_sent`, `facts_sent`, `documents_excluded`, `processed_at`, `status`, `error` (type only), `latency_ms` | `account_id`; TTL 30 days on `processed_at` |

No prompt or response text is stored anywhere. Topic evidence keeps short quotes (up to 220 characters) from CS notes that passed screening; those notes are already in `activities`. In fake mode with `CSP_DEMO_ACTIVITIES`, `activities` gains eight synthetic notes marked `source: demo_seed`.

## Collections built in guide Phase 7 (revenue, renewals and expansion)

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `revenue_settings` | Revenue settings (one document, `_id` `default`) | `segment_field`, `history_months` (3 to 36), `close_grace_days`, `auto_close`, `renewal_horizon_days`, `utilisation_signal_pct`, `qualification` (`min_estimated_arr`, `max_close_days`, `min_components`, `required_components`), `version`, `updated_at`, `updated_by` | — |
| `revenue_periods` | Each reporting period and whether it is closed | `_id` (`kind:period`, e.g. `quarter:2026-Q3`), `kind` (`month`, `quarter`, `year`), `period`, `start`, `end`, `status` (`open`, `closing`, `closed`), `lease_until`, `closed_at`, `closed_by` (empty when automatic), `movements` (id: account, type, amount and product split, as frozen), `absorbed` (`original period|movement` and `original period|movement|product`: amount carried) | `(kind, start)`, `status` |
| `revenue_snapshots` | Figures per period, scope and scope id | `_id` (`kind:period:scope:scope_id`), `kind`, `period`, `scope` (`company`, `segment`, `csm`, `product`, `account`), `scope_id`, `scope_name`, `starting_arr`, `new_arr`, `expansion_arr`, `contraction_arr`, `churn_arr`, `adjustments_arr`, `ending_arr`, `unexplained_arr`, `cohort_starting_arr`, `cohort_expansion_arr`, `cohort_contraction_arr`, `cohort_churn_arr`, `cohort_lost_arr`, `accounts`, `cohort_accounts`, `new_logos`, `churned_logos`, `grr`, `nrr`, `adjustments` (account rows), `products` (account rows: the same figures per product id; `unassigned` for ARR the CRM did not split), `complete`, `in_progress`, `frozen`, `as_of_day`, `watermark`, `inputs_hash`, `computed_at` | unique `(kind, period, scope, scope_id)`; `(scope, scope_id)` |
| `revenue_adjustments` | Late CRM corrections to closed periods, kept the first time seen | `_id`, `kind`, `original_period`, `applied_period`, `movement_id`, `account_id`, `type`, `arr_usd`, `products` (product id: amount), `change` (`added`, `changed`, `removed`), `detected_at` | `(account_id, detected_at)`, `applied_period` |
| `revenue_state` | The revenue job's last run | `_id` `default`, `last_run_at`, `last_result` | — |
| `renewal_assessments` | The CS view of each CRM renewal (one each) | `_id` (`ras_*`), `crm_renewal_id`, `account_id`, `crm_contract_id`, `current_arr_ref` (`crm_renewals:<id>`), `risk` (`low`, `medium`, `high`), `confidence` (0 to 100), `sentiment` (`positive`, `neutral`, `negative`), `strategy`, `next_action`, `owner_id`, `review_date`, `notes`, `version`, `created_*`, `updated_*`. No ARR, date, outcome or forecast is stored | unique `crm_renewal_id`; `review_date`; `owner_id`; `account_id` |
| `renewal_assessment_history` | Every saved version | `_id` (`rah_*`), `assessment_id`, `crm_renewal_id`, `account_id`, `version`, the assessed fields, `at`, `by` | `(crm_renewal_id, version)` |
| `csqls` | Customer Success Qualified Leads | `_id` (`csq_*`, also the CRM idempotency key), `account_id`, `name`, `type` (`upsell`, `cross-sell`, `additional users`, `additional sites`), `estimated_arr_usd`, `expected_close_date`, `additional_units`, `product_ids`, `business_need`, `qualification_notes`, `meddpic` (seven components: `status`, `evidence`), `owner_id`, `status` (`draft`, `submitted`, `created`, `failed`, `won`, `lost`, `withdrawn`), `signal_key`, `submission` (`submitted_at`, `submitted_by`, `idempotency_key`, `outbox_id`), `crm_opportunity_id` (only once created), `crm` (stage, amount, close date, owner, loss reason, lead id, version, as the CRM reports), `last_error`, `history`, `version` | `account_id`; `status`; unique sparse `crm_opportunity_id` |
| `expansion_signal_states` | Dismissed or converted expansion signals | `_id` (`account|key`), `account_id`, `key`, `status` (`dismissed`, `converted`), `reason`, `csql_id`, `by`, `at` | `account_id` |

Cache: `crm_contracts`, `crm_arr_movements` and `crm_opportunities` are filled by sync and events (contract 1.1.0, unchanged). The fake fixture now carries contracts, ARR movements and opportunities (CSP-D-077).

## Collections built in guide Phase 8 (playbooks, success plans and automation)

Rules: [phase-8/PLAYBOOK_RULES.md](phase-8/PLAYBOOK_RULES.md).

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `playbook_templates` | Templates with their editable draft | `_id` (`pbt_*`), `name`, `category`, `description`, `target_segment` (`field`, `value`), `status` (`draft`, `published`, `archived`), `draft` (`graph`: `nodes` with `id`, `type`, `label`, `config`; `edges` with `from`, `to`, `label`), `draft_changed`, `trigger` (event and conditions, from the trigger step), `current_version`, `current_version_id`, `library_key`, `hidden` (the imported risk play template), `version` (the edit lock), created, updated and published by and at | `name` unique; `library_key`; `(status, trigger.event)` |
| `playbook_versions` | Published versions, never changed | `_id` (`pbv_*`), `template_id`, `version`, `name`, `category`, `description`, `target_segment`, `trigger`, `graph`, `checksum` (SHA-256 of the graph), `published_at`, `published_by` | `(template_id, version)` unique |
| `playbook_executions` | Running and finished playbooks | `_id` (`pbx_*`), `template_id`, `template_name`, `version`, `version_id`, `account_id`, `data_region`, `owner_id`, `run_as` (empty: the system), `status` (`running`, `paused`, `completed`, `cancelled`, `failed`), `current` (step id), `epoch` (compare-and-set counter), `waiting` (`kind` `task`, `delay` or `survey`, with the task id, or the due time and, for a survey, the send id), `step_log` (each step, decision with its explanation, control, note, update and error, with time and actor), `escalated`, `escalated_to`, `outcome`, `error`, `trigger` and `event`, `source` (`manual`, `trigger`, `automation`, `migration`), `dedupe_key`, `crm_risk_play_id` (imported plays), `notes` | `(account_id, status)`; `(status, updated_at)`; `(template_id, status)`; `(owner_id, status)`; `dedupe_key` and `crm_risk_play_id` unique, sparse |
| `tasks` | CS tasks from playbooks, automations and people | `_id` (`tsk_*`), `account_id`, `data_region`, `title`, `description`, `owner_id`, `due_date`, `priority` (`low`, `normal`, `high`), `status` (`open`, `done`, `cancelled`), `depends_on`, `escalate_after_days`, `escalated_at`, `source` (`playbook`, `automation`, `manual`), `source_ref` (execution and step, or automation run), `source_key` (makes a step's task unique), `notes`, created, updated and completed by and at | `(owner_id, status, due_date)`; `(account_id, status)`; `source_key` unique, sparse; `source_ref.execution_id` |
| `success_plans` | One success plan per account | `_id` (`spl_*`), `account_id`, `data_region`, `status` (`draft`, `active`, `at_risk`, `achieved`, `closed`), `summary`, `owner_id`, `objectives` (`id`, `objective`, `outcome`, `metric`, `baseline`, `target`, `current`, `owner_id`, `target_date`, `status`, `progress_pct`, `evidence`), `milestones` (`id`, `title`, `objective_id`, `target_date`, `status`, `completed_at`, `evidence`, `key`, `source`), `version`, `source` (`csp`, `migration`), `crm_id`, `crm_version`, `imported_at`, `imported_version` | `account_id` unique |
| `success_plan_history` | Every saved version of a plan | the plan's fields plus `plan_id` and `action` (`created`, `updated`, `objective_saved`, `objective_removed`, `milestone_saved`, `imported`) | `(plan_id, version)` |
| `automations` | Automation definitions | `_id` (`aut_*`), `name`, `description`, `trigger` (`type`), `conditions`, `actions` (`type` and its settings), `status` (`draft`, `active`, `inactive`), `version` (frozen versions so far), `lock` (the edit lock), `run_as`, `activated_at`, `activated_by`, `last_run_at` | `name` unique; `(status, trigger.type)` |
| `automation_versions` | Each activated definition, never changed | `_id`, `automation_id`, `version`, `definition`, `frozen_at`, `frozen_by` | `(automation_id, version)` unique |
| `automation_runs` | One run per automation version and event | `_id` (`aur_*`), `automation_id`, `automation_name`, `version`, `event_id`, `event_type`, `event`, `account_id`, `run_as`, `status` (`queued`, `running`, `succeeded`, `skipped`, `failed`, `cancelled`), `matched`, `explain`, `actions` (per action `status`, `result`, `error`), `error`, `dedupe_key` (`automation:version:event`) | `dedupe_key` unique; `(automation_id, created_at)`; `status` |
| `work_items` | The durable work queue (CSP-D-081) | `_id` (`wrk_*`), `kind`, `args`, `ref` (`execution_id` or `automation_run_id`), `account_id`, `run_as`, `status` (`queued`, `running`, `succeeded`, `dead`, `cancelled`), `run_after`, `attempts`, `max_attempts`, `lease_owner`, `lease_expires_at`, `recovered`, `last_error`, `dedupe_key`, `started_at`, `finished_at` | `(status, run_after)`; `dedupe_key` unique, sparse; `ref.execution_id`; `ref.automation_run_id`; `kind` |
| `email_outbox` | Internal email from playbooks and automations (CSP-D-088) | `_id`, `key` (idempotency), `to_user_ids`, `to`, `subject`, `body`, `account_id`, `source`, `mode` (`internal`), `status`, `created_at`, `sent_at` | `key` unique; `status` |
| `survey_requests` | Surveys asked for before guide Phase 9; CS Ops send or dismiss each (CSP-D-097) | `_id` (the request key), `account_id`, `survey`, `note`, `source`, `status` (`awaiting_phase_9`, `sent`, `dismissed`), `requested_at`, `handled_by`, `handled_at`, `send_id` | `account_id`; `status` |
| `escalations` | Account escalations from playbooks and automations | `_id`, `account_id`, `data_region`, `reason`, `recipients`, `source`, `status`, `raised_at` | `(account_id, status)` |

`workflow_events` (built in Phase 5 for health alerts) now carries every trigger: `type`, `account_id`, the event's fields (`status`, `previous_status`, `score`, `kind`, ids), `dedupe_key`, `processed_at`, `result`, leases and `expires_at` (90 days, TTL index). `notifications` gained a unique sparse `dedupe_key`. `meta` holds `automation_settings` (renewal thresholds, overdue escalation days), `success_plan_import` and `risk_play_import`. Cache: no new CRM objects; the migration reads `success_plan` and `risk_play` once (contract 1.3.0) and does not cache them.

## Collections built in guide Phase 9 (surveys and customer feedback)

Rules: [phase-9/SURVEY_RULES.md](phase-9/SURVEY_RULES.md).

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `surveys` | Survey definitions with their editable draft | `_id` (`srv_*`), `name`, `type`, `description`, `status` (`draft`, `published`, `archived`), `draft` (`metric`, `anonymity`, `questions` with `key`, `kind`, `text`, `required`, `options`, `scale`, `primary`; `intro`, `thanks`, `email_subject`, `email_body`, `expires_after_days`, `reminder_days`), `draft_changed`, `current_version`, `current_version_id`, `library_key`, `aliases`, `version` (the edit lock), created, updated and published by and at | `name` unique; `library_key`; `status` |
| `survey_versions` | Published versions, never changed | `_id` (`srvv_*`), `survey_id`, `version`, `name`, `type`, `description`, the draft's fields, `checksum`, `published_at`, `published_by` | `(survey_id, version)` unique |
| `survey_sends` | One email send (by a person, playbook step, automation action or request) | `_id` (`ssn_*`), `survey_id`, `survey_name`, `version`, `channel` (`email`, `playbook`), `account_ids`, `rule`, `created_by`, `source`, `source_key` (once per step or action), `invited`, `skipped` (account, contact, reason) | `(survey_id, created_at)`; `created_at`; `source_key` unique, sparse |
| `survey_distributions` | One invitation or link | `_id` (`sdi_*`), `survey_id`, `survey_name`, `version`, `version_id`, `anonymity`, `send_id`, `channel` (`email`, `link`, `in_app`, `playbook`), `audience` (`contact`, `account`, `open`), `account_id`, `contact_id`, `to`, `status`, `expires_at`, `sent_at`, `opened_at`, `responded`, `responded_on` (day), `responded_at` (named only), `response_count`, `max_responses`, `reminders_sent`, `source` (incl. `execution_id`), `app_id`, `data_region` | `(survey_id, contact_id, status)`; `(contact_id, created_at)`; `(account_id, created_at)`; `send_id`; `(status, expires_at)`; `source.execution_id` |
| `survey_tokens` | SHA-256 of each response token (never the token) | `_id` (the hash), `distribution_id`, `created_at` | `distribution_id` |
| `survey_messages` | The email outbox: invitations and reminders | `_id` (`smsg_*`), `distribution_id`, `send_id`, `survey_id`, `account_id`, `kind` (`invite`, `reminder`), `number`, `to`, `subject`, `body`, `link` (development only once sent), `status` (`queued`, `delivered`, `sent`, `bounced`, `failed`, `skipped`), `sender`, `error`, `sent_at` | `distribution_id`; `send_id`; `created_at`; `status` |
| `survey_responses` | Responses | `_id` (`srr_*`), `survey_id`, `survey_name`, `survey_type`, `version`, `version_id`, `metric`, `anonymity`, `channel`, `account_id` (not when fully anonymous), `contact_id`, `distribution_id`, `send_id` (named only), `execution_id`, `answers`, `score`, `category`, `negative`, `text_sentiment`, `submitted_at` (day only unless named), `data_region` | `(survey_id, submitted_at)`; `(account_id, submitted_at)`; `execution_id`; `submitted_at` |
| `survey_apps` | Approved in-app applications | `_id` (`sapp_*`), `name`, `origin`, `public_key` (Ed25519, base64url), `active`, `demo` | `name` unique |
| `survey_placements` | Where an app may show which survey | `_id` (`spl_*`), `app_id`, `survey_id`, `context`, `conditions`, `active` | `(app_id, context)` |
| `survey_api_nonces` | Signatures already used (replay protection) | `_id` (SHA-256 of the signature), `app_id`, `expires_at` | `expires_at` TTL |

`meta` holds `survey_settings` (quiet period, account link cap) and, with the fake CRM only, `survey_inapp_demo` (the sample app's development key). `intelligence_settings.sources` gained `surveys` (default false).

## Collections built in guide Phase 10 (reporting and production readiness)

Rules: [phase-10/REPORTING_RULES.md](phase-10/REPORTING_RULES.md).

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `saved_views` | Saved report and dashboard filters | `_id` (`svw_*`), `owner_id`, `owner_name`, `target` (`dashboard` or a report key), `name`, `filters` (validated filter strings only), `shared`, `created_at`, `updated_at` | `(owner_id, target, name)` unique; `(target, shared)` |
| `user_preferences` | One document per CSP user | `_id` (the `csu_*` id), `default_views.{target}` (a saved view id) | `_id` |
| `residency_foreign_accounts` | In a regional cell only: the CRM account ids that belong to another region (CSP-D-108) | `_id` (the CRM account id), `region`. No record content | `_id` |

`meta` holds `residency_check`: the last daily residency check (`region`, `ok`, `counts` by collection, up to 50 finding ids, `at`). `jobs` gained `ops_metrics` (every minute) and `residency` (daily), and every job now records `last_succeeded_at`, which `/readyz` uses. Sync runs count records of another cell as `other_region`, and reconcile results include `other_region`.

**Data region.** Every account-scoped CSP collection carries the account's `data_region`, except `csm_assignments` and `intelligence_current`, which are keyed by account id (the residency check reads the key). In a regional cell (`CSP_CELL_REGION`), the CRM cache holds only that region's accounts and their records, and contacts keep only their links to those accounts (docs/phase-10/DATA_RESIDENCY.md).

## Collections built in V2 Phase 3 (configuration lifecycle)

Rules: `src/csp/config_studio/` and CSP-D-129 to CSP-D-133. Schema step 3 creates the indexes.

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `config_items` | Home region only: one per configuration, with its working draft | `_id` (the type key, e.g. `revenue_settings`), `type`, `draft` (`payload`, `schema_version`, `hash`, `base_version_id`, `base_number`, `source`, `source_version`, `updated_at`, `updated_by`, `validation` {`hash`, `ok`, `errors`, `warnings`}, `test` {`hash`, `preview`}) | — |
| `config_versions` | Every region: immutable published payloads | `_id` (`cfv_*`), `config_id`, `type`, `number`, `schema_version`, `payload`, `hash`, `created_at`, `created_by`, `source` (`default`, `v1`, `edit`, `settings_page`, `import`, `version`), `note` | `config_id` + `number` |
| `config_activations` | Every region, append-only: the highest `seq` is in force | `_id` (`cfa_*`), `config_id`, `seq`, `version_id`, `number`, `hash`, `kind` (`bootstrap`, `publish`, `rollback`), `at`, `by`, `reason` | unique `config_id` + `seq` |
| `config_publications` | Home region: delivery of each activation to the other regions | `_id` (the activation id), `config_id`, `version_id`, `delivered` {region: time}, `failed` {region: {`error`, `at`}}, `attempts`, `done` | `done` + `created_at` |

`revenue_settings` (Phase 7) is now read only to start a tenant's first revenue settings version.

## Collections built in V2 Phase 4 (dashboards and metric catalog)

Rules: `src/csp/services/metrics.py`, `src/csp/services/dashboards.py`, `docs/v2/phase-4/METRIC_CATALOG.md` and CSP-D-134 to CSP-D-138. Schema step 5 creates the indexes.

| Collection | Holds | Key fields | Indexes |
|---|---|---|---|
| `region_aggregates` | Every region: aggregate-only figures of each region of the tenant (D-11), its own and those copied from the others | `_id` (`{region}:revenue:{kind}:{period}` or `{region}:health`), `region`, `family` (`revenue`, `health`), `kind`, `period`, `values` (revenue: the engine's components and counts; health: `accounts` and the count per status), `complete`, `frozen`, `in_progress`, `as_of_day`, `computed_at`, `hash`; the source region's own copy also has `delivered` {region: time}. No account, person or record id | `(family, kind, period)`; `region` |

Dashboards are configuration, not a collection of their own: each is an instance of the multi-instance type `dashboard` in `config_versions` and `config_activations` (`config_id` `dashboard:<dsh_id>`, `type` `dashboard`). Their activations add `archived` (bool) and the kinds `archive` and `restore`; schema step 5 adds the index `(type, config_id, seq desc)` to list instances. The payload is `name`, `description`, `owner_id`, `visibility` (`personal`, `shared`), `audience` {`everyone`, `roles`, `teams`}, `filters` (account filters only) and `widgets` [{`id` (`w_*`), `metric`, `viz`, `size`, `title`, `group_by`, `options`}]. Dashboards have no draft in `config_items`. The role and CS team defaults are the single-instance type `dashboard_defaults` ({`roles`: {role: dashboard id}, `teams`: {team id: dashboard id}}). `user_preferences` gained `default_dashboard` (a dashboard id; kept in the region where it was set, like saved-view defaults). `jobs` gained `region_aggregates` (every 15 minutes).

## Changed in V2 Phase 5 (Customer Intelligence prompts)

Rules: `src/csp/services/prompts.py` and CSP-D-139 to CSP-D-143. Schema step 6 adds the index.

Prompts are configuration, not a collection of their own: six single-instance types `prompt_account_summary`, `prompt_sentiment`, `prompt_topics`, `prompt_renewal_risk`, `prompt_expansion_signals` and `prompt_next_actions` in `config_items`, `config_versions` and `config_activations`, each starting from its default version on first use. The payload is `enabled`, `purpose`, `instructions`, `provider`, `model`, `sources` (catalog keys), `max_items`, `sections` (account summary) or `actions` (next actions), and `tests` [{`name`, `account_id`, `sample_notes`, `expect` {`status`, `min_items`, `max_items`, `includes`, `excludes`, `cites`, `not_cites`}}]. Test results in `config_items.draft.test` hold short texts only.

| Collection | Change |
|---|---|
| `intelligence_runs` | Adds `prompts` [{`capability`, `config_id`, `version_id`, `number`, `template_hash`, `status` (`ok`, `off`, `ai_off`, `failed`, `timeout`, `invalid_output`), `reason`, `error`}] and `flagged` [{`ref`, `reason`}]. A run with some capabilities not produced is `ok` with a `reason` |
| `intelligence_insights` | Adds `capability` and `prompt_version` |
| `ai_requests` | Adds `capabilities`, `prompt_versions` [{`capability`, `number`, `template_hash`}] and `documents_flagged`; `status` may also be `timeout` or `invalid_output`; `purpose` may be `prompt_test` or `prompt_preview`. Still metadata only. Index `(capabilities, processed_at desc)` (step 6) |

## Changed in V2 Phase 6 (Survey Studio)

Rules: `src/csp/services/survey_logic.py`, `survey_questions.py`, `survey_branding.py`, `surveys.py` and CSP-D-144 to CSP-D-149. Schema step 7 adds the indexes. The tenant marker (`meta` `{_id: "tenant"}`) gains `home_region`, written at provisioning and, for older databases, by the schema runner (`migrations.mark_home_region`).

| Collection | Change |
|---|---|
| `survey_questions` (new, home region) | The question library: `_id` (`sq_*`), `kind`, `metric`, `text`, `options`, `scale`, `tags`, `status` (`active`, `archived`), `version` (edit lock), `starter_key`, `used`, created and updated by and at. Indexes `(status, text)`, `starter_key` (sparse) |
| `survey_publications` (new, home region) | Survey changes waiting to reach the other regions: `_id` (`spub_*`), `survey_id`, `seq`, `version_id` (none for a status-only change), `header` (the survey without its draft), `delivered` {region: time}, `failed` {region: {error, at}}, `done`, `attempts`, `created_at`, `finished_at`. Indexes `(done, created_at)`, `(survey_id, done)` |
| `surveys` | `draft` adds `eligibility` {`filters` {segment field: [values]}} and `schedule` {`every_days`, `audience`}; questions add `branches` [{`op`, `value`, `goto`}], `library_id`, `library_version`. Adds `retired_versions` [numbers]. In a non-home region the copy has no editable draft and adds `replica` and `fanout_seq` |
| `survey_versions` | New versions carry `eligibility`, `schedule` and each question's `branches`. Earlier versions are unchanged and read as every customer account, no schedule and no branching |
| `survey_sends` | `source_key` may be `manual:<user>:<request key>` or `schedule:<survey>:<account>:<period>`; `source.kind` may be `schedule` |
| `survey_distributions` | `status` `cancelled` may carry `cancelled_reason` ("version retired"). For the hidden levels `opened_at` keeps only the day and `responded_on` is no longer set |
| `survey_messages` | Adds `from_name`, `reply_to` and `branding_version` |
| `survey_responses` | Adds `branding_version`; `answers` keeps only answers on the respondent's route |

`survey_branding` is a single-instance configuration type in `config_items`, `config_versions` and `config_activations`: `display_name`, `theme`, `footer`, `privacy_url`, `intro`, `thanks`, `sender_name`, `reply_to`.

## Changed in V2 Phase 7 (Health Score Studio)

Rules: `src/csp/services/health_engine.py`, `health_models.py`, `health_simulation.py`, `health_templates.py`, `health_signals.py` and CSP-D-159 to CSP-D-163. Schema step 8 `health_studio` moves each model's scope into its draft and adds the indexes. Published versions and stored scores are not changed.

| Collection | Change |
|---|---|
| `health_models` | `draft` adds `scope` {`lifecycle_stages`, `industries`, `regions`, `product_ids`, `employee_bands`}, `priority` and `is_default` (live on publication). `assignment` adds `employee_bands`. Adds `rev` (change counter, the fan-out order) and `current_version_id`. In a non-home region the copy adds `replica` and `fanout_seq`, and its `draft` is the live version's spec; a model the region made itself before this phase adds `regional_retired` |
| `health_model_versions` | New versions add `hash` (spec fingerprint), `simulation_id`, `rolled_back_from`, and their `spec` carries `scope`, `priority` and `is_default`. Earlier versions are unchanged and keep the model's scope |
| `health_publications` (new, home region) | Model changes waiting to reach the other regions: `_id` (`hpub_*`), `model_id`, `seq` (the model's `rev`), `version_id` (none for a status or default-flag change), `header` (the model without its draft), `delivered`, `failed`, `done`, `attempts`, `created_at`, `finished_at`. Indexes `(done, created_at)`, `(model_id, done)` |
| `health_simulations` (new, home region) | `_id` (`hsim_*`), `model_id`, `label` (`draft`, `version N`, `publication`), `spec_hash`, `live` {model id: live version}, `as_of`, `counts`, `rows` [{`account_id`, `before`, `after` ({`model_id`, `model_name`, `version`, `scored`, `score`, `status`}), `kinds`, `change`}] (at most 500), `rows_total`, `unavailable`, `digest`, `ran_at`, `ran_by`, `published_version`. Index `(model_id, ran_at)` |
| `health_scores`, `health_current` | New records add `model_version_id`. A criterion row's `problem` may be `unavailable` (CSP-D-161). Earlier records are unchanged |

## Changed in V2 Phase 8 (tenant integrations)

Rules: `src/csp/services/integrations.py`, `ai_engines.py`, `survey_mail.py`, `src/csp/tenancy/secrets.py` and CSP-D-164 to CSP-D-168. Schema step 9 `tenant_integrations` adds the index. Credentials are never stored in a database: only references to the secret store.

| Collection | Change |
|---|---|
| `integrations` (new, each tenant-region database) | A tenant's own email provider or AI engine: `_id` (`intg_*`), `kind` (`email`, `ai`), `type` (`smtp`, `ses`, `m365`, `sendgrid`, `bedrock`, `anthropic`, `azure_openai`, `openai_compatible`), `name`, `settings` (the type's non-secret fields: host, port, user name, From address, AWS region, access key ID, directory and client IDs, endpoint, deployment, API version, model, processing region), `secret_refs` {field: secret reference}, `status` (`connected`, `disconnected`), `active`, `approved` (AI only: `by`, `by_name`, `at`, `region`, `classes`), `created_at`, `created_by`, `updated_at`, `last_test` {`at`, `ok`, `reason`, `by`}, `last_failure` {`at`, `reason`}, `last_success_at`, `failures`. Index `(kind, status, active)` |
| `survey_messages` | `sender` is set again when the message is sent (`outbox`, `smtp`, `gmail` or the tenant provider's type); adds `integration_id` (the tenant provider used, or none), and while a provider fails `attempts`, `last_attempt_at` and `error` (a short reason) |
| `ai_requests` | `provider` may be `engine:<integration id>` with the engine's model as `model_version`, and `external` true |
| `intelligence_runs` | Each `prompts` record adds `provider` and `model_version` (the engine or built-in provider that ran the capability) |

## Identity

- CSP user ids are `csu_*`. CRM user ids are `usr_*`. `crm_user_id` is set only by `csp.identity` at sign-in, from the verified email; it is never typed in.
- CRM record ids (`acc_*`, `con_*`, `ren_*`, `sub_*` and the others) are used as-is, also as cache `_id`s. The CSP does not mint ids for CRM records; it mints `csq_*` CSQL ids, which become the CRM's idempotency key.
