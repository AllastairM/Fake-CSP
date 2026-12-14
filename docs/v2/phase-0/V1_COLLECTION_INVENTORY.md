# V2 Phase 0: V1 collection inventory

| Field | Value |
|---|---|
| Phase | V2 Phase 0, V1 baseline audit and V2 design freeze |
| Date | 2026-12-14 |
| Source | `src/csp/db.py` (`INDEXES`, `VALIDATORS`), `src/csp/integration/cache.py`, `src/csp/residency.py` and every `db.<collection>` reference under `src/csp/`, read at `main` d560aad |
| Related | [V1 baseline audit](V1_BASELINE_AUDIT.md), [migration plan](V1_TO_V2_MIGRATION_PLAN.md), [design freeze review](DESIGN_FREEZE_REVIEW.md), [V2 architecture §13](../TECHNICAL_ARCHITECTURE.md#13-v1-migration-and-data-transition) |

V2 architecture §13 asks for every V1 collection, index, validator, TTL rule and background job, each classified as
tenant business data, tenant operational data, global identity or platform control-plane data. This is that inventory.

## 1. Summary

V1 has **85 collections** in one database. The index counts, unique keys, TTLs and validators below come from the
code. No collection is missing from the V1 data-model documents (`docs/DATA_MODEL.md`,
`docs/phase-1/CSP_DATA_MODEL.md`). Nine collections (`jobs`, `meta`, `sync_checkpoints`, `projection_versions`,
`user_preferences`, `intelligence_settings`, `revenue_settings`, `revenue_state`, `residency_foreign_accounts`)
have no secondary index; they are keyed by `_id` only.

| Class | Meaning | Collections |
|---|---|---|
| TB | Tenant business data | 36 |
| TC | Tenant configuration (what V2 Configuration Studio will version) | 14 |
| TO | Tenant operational data: queues, checkpoints, schedules, diagnostics | 18 |
| CC | CRM cache, a tenant operational copy of one tenant's CRM | 16 |
| ID | Identity that V2 splits between the control plane and the tenant | 1 (`users`) |

**No V1 collection belongs in the control plane as it stands.** The control plane's records (tenants, platform users,
memberships, platform audit, support grants, provisioning and migration state) are all new in V2. Only part of
`users` moves there.

| Placement | Meaning | Collections |
|---|---|---|
| R | Regional: the record belongs to one account, so in V2 it lives in the tenant-region database of that account's region | 60 |
| R* | Regional, but V1 has records that span or lack a region (aggregates, multi-region sends, anonymous responses) | 3 |
| H | Tenant-wide: configuration, people and tenant settings. Where it lives when a tenant has two regions is decision D-03 | 22 |

| Migration action | Meaning | Collections |
|---|---|---|
| Copy | Copy documents unchanged, keeping `_id` | 72 |
| Copy+drain | A queue. It must have no pending work at the freeze (or be paused), then is copied for history | 7 |
| Copy+reset | Copy, then clear leases and locks | 1 (`jobs`) |
| Split | Documents go to more than one place | 2 (`users`, `meta`) |
| Rebuild | Not copied; re-fetched from the tenant's CRM | 2 (`crm_users`, `access_grants`) |
| Drop | Not copied | 1 (`survey_api_nonces`) |

## 2. Inventory

Columns: **Idx** is the number of secondary indexes in `db.INDEXES`. **Unique** and **TTL** list those index keys.
**Val.** marks a `$jsonSchema` validator (real MongoDB only, `validationLevel: moderate`). **V1 res.** marks the 14
collections the V1 residency check (`residency.ACCOUNT_SCOPED`) inspects.

| Collection | Class | Place | Action | Idx | Unique | TTL | Val. | V1 res. | Notes |
|---|---|---|---|---|---|---|---|---|---|
| `access_grants` | CC | H | Rebuild | 2 |  | purge_at+0s |  |  | CRM access-grant cache with purge TTL; re-fetched at next sign-in. Never copy across tenants |
| `activities` | TB | R | Copy | 2 |  |  |  | yes |  |
| `ai_requests` | TO | R | Copy | 2 |  | processed_at+2592000s |  |  | Metadata-only AI log; 30-day TTL |
| `audit_log` | TB | H | Copy | 4 |  |  | yes |  | Immutable tenant audit; preserve `_id`, `at`, `request_id`. Validator applied. Platform actions go to a new control-plane platform_audit |
| `automation_runs` | TB | R | Copy | 3 | dedupe_key |  |  |  | Unique dedupe_key prevents a re-run after cutover |
| `automation_versions` | TC | H | Copy | 1 | automation_id,version |  |  |  |  |
| `automations` | TC | H | Copy | 2 | name |  |  |  |  |
| `contact_relationships` | TB | R | Copy | 1 | account_id,contact_id |  |  | yes |  |
| `crm_accounts` | CC | R | Copy | 4 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_arr_movements` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_contacts` | CC | R | Copy | 3 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_contracts` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_hierarchy_edges` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_onboarding_projects` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_opportunities` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_outbox` | TO | R | Copy+drain | 3 | kind,idempotency_key |  |  |  | Write-backs; unique (kind, idempotency_key) must survive so a retried write is not repeated |
| `crm_products` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_renewals` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_subscriptions` | CC | R | Copy | 3 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_support_summaries` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_usage` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_user_records` | CC | R | Copy | 2 |  |  |  |  | CRM cache; copied with sync_checkpoints so incremental sync resumes; reconcile job verifies. Rebuild by full sync is the fallback |
| `crm_users` | CC | H | Rebuild | 1 | email |  |  |  | CRM user directory cache, refreshed at sign-in and sync; per tenant CRM |
| `cs_teams` | TC | H | Copy | 1 | name |  |  |  | Unique name |
| `csm_assignment_history` | TB | R | Copy | 2 |  |  |  |  |  |
| `csm_assignments` | TB | R | Copy | 4 |  |  |  | yes | `_id` is the CRM account id |
| `csqls` | TB | R | Copy | 3 | crm_opportunity_id |  |  | yes | Unique crm_opportunity_id links to the CRM opportunity |
| `email_outbox` | TO | R | Copy+drain | 2 | key |  |  |  | Holds recipient addresses (personal data) |
| `escalations` | TB | R | Copy | 1 |  |  |  |  |  |
| `event_inbox` | TO | R | Copy+drain | 3 |  | expires_at+0s |  |  | Inbound CRM events; TTL. Pending must be 0 at freeze |
| `event_rejections` | TO | R | Copy | 2 |  | expires_at+0s |  |  | TTL; diagnostic |
| `expansion_signal_states` | TB | R | Copy | 1 |  |  |  |  |  |
| `health_alert_rules` | TC | H | Copy | 1 |  |  |  |  |  |
| `health_alerts` | TB | R | Copy | 3 |  |  |  |  |  |
| `health_current` | TB | R | Copy | 2 |  |  |  | yes | `_id` is the account id |
| `health_legacy_history` | TB | R | Copy | 1 |  |  |  |  | Imported CRM score history (migration source) |
| `health_model_versions` | TC | H | Copy | 1 | model_id,version |  |  |  | Immutable; score history references (model_id, version) |
| `health_models` | TC | H | Copy | 2 | name |  |  |  | Becomes a Health Score Studio configuration (V2 Phase 7) |
| `health_queue` | TO | R | Copy+drain | 2 |  |  |  |  | Leased queue |
| `health_scores` | TB | R | Copy | 2 |  |  |  | yes | Append-only history; keeps model version |
| `integration_alerts` | TO | R | Copy | 1 |  |  |  |  |  |
| `intelligence_action_state` | TB | R | Copy | 1 | account_id,key |  |  |  |  |
| `intelligence_corrections` | TB | R | Copy | 1 | account_id,kind,key |  |  |  | User feedback on facts |
| `intelligence_current` | TB | R | Copy | 2 |  |  |  | yes | `_id` is the account id |
| `intelligence_insights` | TB | R | Copy | 2 |  |  |  |  |  |
| `intelligence_queue` | TO | R | Copy+drain | 2 |  |  |  |  | Leased queue |
| `intelligence_runs` | TB | R | Copy | 1 |  |  |  |  | Kept indefinitely (retention open) |
| `intelligence_settings` | TC | H | Copy | 0 |  |  |  |  | Singleton `default`; becomes Prompt Studio policy input |
| `jobs` | TO | R | Copy+reset | 0 |  |  |  |  | Worker schedule; clear `lease_owner`/`lease_until`. In V2 every job row needs a tenant (and region) binding |
| `meta` | TO | H | Split | 0 |  |  |  |  | Singleton documents by `_id`: crm_ownership, residency_check, automation_settings, survey_settings, *_import markers -> copy; `seed` and the survey demo key -> drop (see notes) |
| `notifications` | TB | R | Copy | 2 | dedupe_key |  |  |  | Per user, references account alerts; `dedupe_key` unique |
| `playbook_executions` | TB | R | Copy | 6 | dedupe_key; crm_risk_play_id |  |  | yes | Running executions resume after cutover; unique dedupe_key, crm_risk_play_id |
| `playbook_templates` | TC | H | Copy | 3 | name |  |  |  |  |
| `playbook_versions` | TC | H | Copy | 1 | template_id,version |  |  |  | Immutable; executions reference them |
| `projection_versions` | TO | R | Copy | 0 |  |  |  |  | Projection ordering; needed so older writes stay superseded |
| `renewal_assessment_history` | TB | R | Copy | 1 |  |  |  |  |  |
| `renewal_assessments` | TB | R | Copy | 4 | crm_renewal_id |  |  | yes | Unique crm_renewal_id; optimistic version |
| `residency_foreign_accounts` | CC | R | Copy | 0 |  |  |  |  | Tombstones for accounts that left the cell's region |
| `revenue_adjustments` | TB | R | Copy | 2 |  |  |  |  | Late corrections carried forward once |
| `revenue_periods` | TB | H | Copy | 2 |  |  |  |  | Closed periods never change; must keep status and close time |
| `revenue_settings` | TC | H | Copy | 0 |  |  |  |  | Singleton `default` |
| `revenue_snapshots` | TB | R* | Copy | 2 | kind,period,scope,scope_id |  |  |  | Scopes above account level (portfolio, team) are aggregates; a tenant with two regions needs per-region snapshots plus an approved aggregate (D-11) |
| `revenue_state` | TO | R | Copy | 0 |  |  |  |  | Singleton `default` |
| `saved_views` | TB | H | Copy | 2 | owner_id,target,name |  |  |  | Owned by a user; shared views run with the viewer's access |
| `success_plan_history` | TB | R | Copy | 1 |  |  |  |  |  |
| `success_plans` | TB | R | Copy | 1 | account_id |  |  | yes | One per account |
| `survey_api_nonces` | TO | R | Drop | 1 |  | expires_at+0s |  |  | Replay-protection nonces; TTL; safe to drop at freeze |
| `survey_apps` | TC | H | Copy | 1 | name |  |  |  | In-app survey applications (public keys only). Demo app: drop |
| `survey_distributions` | TB | R | Copy | 6 |  |  |  | yes | Open distributions keep working after cutover (old links, D-07) |
| `survey_messages` | TB | R | Copy | 4 |  |  |  | yes |  |
| `survey_placements` | TC | H | Copy | 1 |  |  |  |  |  |
| `survey_requests` | TB | R | Copy | 2 |  |  |  |  |  |
| `survey_responses` | TB | R* | Copy | 4 |  |  |  | yes | Fully anonymous responses carry no account and no region (CSP-D-093); placement needs D-06 |
| `survey_sends` | TB | R* | Copy | 3 | source_key |  |  |  | A send can target accounts in several regions; V2 splits by region |
| `survey_tokens` | TB | R | Copy | 1 |  |  |  |  | `_id` is SHA-256 of the link token; needed to honour links already emailed |
| `survey_versions` | TC | H | Copy | 1 | survey_id,version |  |  |  | Immutable; responses reference the version shown |
| `surveys` | TC | H | Copy | 3 | name |  |  |  | Becomes a Survey Studio configuration (V2 Phase 6) |
| `sync_checkpoints` | TO | R | Copy | 0 |  |  |  |  | Must move together with the crm_* cache, or both rebuilt |
| `sync_errors` | TO | R | Copy | 2 |  | expires_at+0s |  |  | TTL; diagnostic |
| `sync_runs` | TO | R | Copy | 2 |  |  |  |  | History only |
| `tasks` | TB | R | Copy | 4 | source_key |  |  | yes |  |
| `user_preferences` | TB | H | Copy | 0 |  |  |  |  | Per user |
| `users` | ID | H | Split | 2 | email; crm_user_id |  | yes |  | Global login identity -> control-plane platform_users; tenant role and is_admin -> tenant_memberships; tenant user record keeps V1 `_id` and `crm_user_id`. V1 `_id` is referenced as owner, CSM, creator and recipient throughout, so it is kept as the tenant user id |
| `work_items` | TO | R | Copy+drain | 5 | dedupe_key |  |  |  | Durable step queue incl. delays; delayed items are copied, not drained (D-08) |
| `workflow_events` | TO | R | Copy+drain | 5 | dedupe_key | expires_at+0s |  |  | Event bus; TTL; unprocessed must be 0 at freeze |

## 3. Findings from the inventory

1. **Validators cover two collections.** Only `users` and `audit_log` have a `$jsonSchema` validator, and only on a
   real MongoDB (mongomock ignores them). The other 83 rely on service code for shape. V2 architecture §11.3 and §12
   step 4 ask for validators in every tenant database; Phase 1 decides whether to widen them or keep V1's set.
2. **There is no schema version.** `ensure_schema` creates indexes idempotently at every start-up and applies the two
   validators. No document records which schema a database is at, and V1 changed document shapes in place with
   defaults (`$setOnInsert`, `or {}` reads). V2 needs a per-database schema version and a versioned migration runner
   before the first tenant is created (migration plan §3).
3. **The residency check covers 14 of the 63 regional collections.** That is enough in V1, because a V1 cell only
   ever receives its own region's CRM records, so everything derived from them is in-region by construction. In V2 a
   tenant can have two regional databases behind one application, so every one of the 63 R and R* collections has to
   be routed by account region on write, and the check has to cover them all (design freeze D-02).
4. **`meta` mixes kinds of data.** It holds tenant settings (`automation_settings`, `survey_settings`), a cache of the
   CRM's ownership flags (`crm_ownership`), import markers, the residency result, the seed marker and, in development
   only, the sample in-app survey application's **private key** (`survey_inapp.ensure_demo_app`). The demo key and the
   seed marker must never be migrated into a tenant database. Phase 1 should give tenant settings their own
   documents so `meta` stops being a catch-all.
5. **`users._id` is the most referenced id.** `owner_id`, `primary_csm_id`, `backup_csm_id`, `created_by`, `updated_by`, `recipients`, `user_id`, `published_by` and others
   hold it. Keeping it as the tenant-scoped user id, and adding a separate `platform_user_id` link, avoids rewriting
   those references (migration plan §4).
6. **CRM ids are not globally unique in V2.** With one CRM deployment per tenant (V2-AD-005), two tenants can each have
   an `acc_00076`. Several V1 collections use the CRM id as `_id` (`csm_assignments`, `health_current`,
   `intelligence_current`, the `crm_*` cache). That is safe inside a tenant database. Anything outside it (platform
   logs, metrics, the control plane, object storage keys, cache keys) must pair the id with the tenant id.
7. **Seven queues need a quiet point.** `event_inbox`, `crm_outbox`, `health_queue`, `intelligence_queue`,
   `work_items`, `workflow_events` and `email_outbox` hold work in flight. The freeze must stop the worker, let the
   immediate work finish and copy what remains (delayed playbook steps legitimately wait for days).
8. **Collections with TTLs** (`access_grants`, `event_inbox`, `event_rejections`, `sync_errors`, `ai_requests`,
   `workflow_events`, `survey_api_nonces`) expire on a real MongoDB only. A copy must keep the date fields that drive
   the TTL so expiry carries on in the tenant database.

## 4. Background jobs

All 14 jobs live in `csp.integration.worker.JOBS`. Their state is one document per job in `jobs` (next run, lease,
last result). Each runs against the single process-wide database and CRM client. In V2 each job runs once per
tenant-region database, with the tenant bound in the job record, and the worker re-resolves the tenant before running
(architecture §7).

| Job | Interval | Work | Tenant-binding note |
|---|---|---|---|
| `inbox` | 10 s | Process CRM change events | Per CRM connection |
| `outbox` | 10 s | Deliver write-backs to the CRM | Per CRM connection; idempotency keys per tenant |
| `sync` | 15 min | Incremental sync from the CRM | Per CRM connection and region |
| `reconcile` | 24 h | Reconcile the cache with the CRM | Per CRM connection and region |
| `assignments` | 15 min | Mirror CRM CSM assignments until cutover | Retires per tenant once CSP owns assignment |
| `health_events` | 30 s | Recalculate health after changes | Per tenant-region DB |
| `health_daily` | 1 h | Daily recalculation and CRM heartbeat | Per tenant-region DB |
| `intelligence_events` | 1 min | Refresh intelligence after changes | Per tenant-region DB; AI policy per tenant |
| `intelligence_daily` | 1 h | Daily intelligence refresh | Per tenant-region DB |
| `revenue` | 15 min | Snapshots, period close, CSQL status | Per tenant-region DB; aggregate is D-11 |
| `automation` | 10 s | Playbooks and automations: events, steps, retries | Per tenant-region DB |
| `automation_hourly` | 1 h | Renewal-approaching events, overdue escalation, survey expiry | Per tenant-region DB |
| `ops_metrics` | 1 min | Operational metrics for monitoring | Platform job, emits per-tenant dimensions |
| `residency` | 24 h | Residency check of the cell | Per tenant-region DB, over all R collections |

With many tenants, 14 jobs × tenant-region databases polled every few seconds is the main scale question for the
worker (architecture §17). Phase 1 should measure it with synthetic tenants rather than assume it.
