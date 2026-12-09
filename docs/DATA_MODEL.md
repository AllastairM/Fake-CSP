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
| `sync_checkpoints` | One per CRM object: lease, watermark, cursor of a pass in progress | `_id` (object), `watermark`, `cursor`, `pass_since`, `lease_owner`, `lease_expires_at`, `last_success_at`, `last_error`, `last_run_id` | — |
| `sync_runs` | Every sync and reconciliation pass | `_id` (`run_*`), `kind`, `object`, `status`, counts, `resumed_from_cursor`, `reconcile` | `started_at`, `(object, started_at)` |
| `sync_errors` | Records a pass could not store (id and error type only) | `run_id`, `object`, `record_id`, `error`, `at` | `run_id`; TTL 30 days |
| `integration_alerts` | Reconciliation drift above 1% | `kind`, `object`, `run_id`, `drift_pct`, `detail`, `resolved` | `(resolved, at)` |
| `crm_outbox` | CSP-to-CRM write-backs waiting, sent or failed | `_id` (`obx_*`), `kind` (`csm_assignment`, `health_summary`, `csql`), `account_id`, `body`, `idempotency_key`, `status`, `attempts`, `next_attempt_at`, `result`, `last_error`, `created_by` | unique `(kind, idempotency_key)`; `(status, next_attempt_at)`; `account_id` |
| `projection_versions` | Per-account version counters for the two projections | `_id` (`{kind}:{account}`), `seq` | — |
| `jobs` | Scheduler state per job | `_id` (job name), `next_run_at`, `lease_owner`, `lease_expires_at`, `last_status`, `last_result`, `last_error` | — |

Validators (`moderate` mode, real MongoDB only): `users` requires `_id, email, name, role, active`; `audit_log` requires `_id, at, actor_id, action, object`.

## Identity

- CSP user ids are `csu_*`. CRM user ids are `usr_*`. `crm_user_id` is set only by `csp.identity` at sign-in, from the verified email; it is never typed in.
- CRM record ids (`acc_*`, `con_*`, `ren_*`, `sub_*` and the others) are used as-is, also as cache `_id`s. The CSP does not mint ids for CRM records; it mints `csq_*` CSQL ids, which become the CRM's idempotency key.
