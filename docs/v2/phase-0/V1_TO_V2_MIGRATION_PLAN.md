# V2 Phase 0: V1 to V2 migration plan

| Field | Value |
|---|---|
| Phase | V2 Phase 0 (plan); carried out in V2 Phase 2 |
| Date | 2026-12-14 |
| Status | Plan. Rests on D-01 to D-05, accepted 2026-12-14 (CSP-D-111 to CSP-D-115); D-06 to D-12 are decided in the phases listed in the design freeze review §3 |
| Related | [Collection inventory](V1_COLLECTION_INVENTORY.md), [V1 baseline audit](V1_BASELINE_AUDIT.md), [design freeze review](DESIGN_FREEZE_REVIEW.md), [architecture §13](../TECHNICAL_ARCHITECTURE.md#13-v1-migration-and-data-transition) |

## 1. Scope and facts

- **Source:** one V1 database (85 collections) for one company, served by one regional cell.
- **Target:** the **first tenant**, with one tenant-region database per region its accounts are in, plus its
  control-plane records.
- **V1 has only ever held synthetic data** (the seed, the fake-CRM fixture and the us-east-2 rehearsal). Nothing real
  is being moved. The migration is still built and tested in full, because V2 PRD §11 requires it to be resumable
  and reconciled, and the same tooling becomes tenant restore and region moves later.
- The CRM side does not change in code. The first tenant keeps its existing CRM deployment and CRM ids.

## 2. Principles

1. Idempotent and resumable: each step records its progress in the control plane's migration job and can run again.
2. One writer at a time: V1 is stopped or read-only before V2 writes the same records. No dual writes
   (architecture §13).
3. Ids are kept: CSP ids, CRM ids and user ids are copied unchanged, so idempotency keys, version references and
   links still resolve.
4. The source is never changed. Rollback is "route back to V1", which stays read-only and intact for the rollback
   window.
5. Every number is checked: counts, hashes, references and business totals are compared before routing switches.

## 3. Prerequisites (built in V2 Phase 1)

| Prerequisite | Why |
|---|---|
| Control plane: `tenants`, `platform_users`, `tenant_memberships`, `platform_audit`, migration job state | Somewhere to create the first tenant and record migration progress |
| Tenant database provider and request-scoped tenant context (replaces `get_db()`, G1) | V2 must read the tenant database, not a global one |
| Per-tenant CRM connection with secret references (G2, G3) | The first tenant's CRM settings move out of environment variables |
| Schema version and migration runner (D-05): numbered idempotent steps, `schema_migrations` in each tenant database | V1 has neither; step 0 of every tenant database is "V1 baseline", recorded by checksum |
| Tenant-bound worker jobs (G6) | The worker must start against the tenant database after cutover, not before |
| Region routing helper (D-02) | Splitting the V1 database by account region |

## 4. Identity transformation

For every document in V1 `users`:

| V1 field | Goes to |
|---|---|
| `_id` | Tenant user record `_id`, unchanged (it is referenced throughout the data) |
| `email`, `name`, `active` | Control-plane `platform_users` (matched by verified email if the person already exists), linked from the tenant user record by `platform_user_id` |
| `role` | `tenant_memberships.tenant_role` |
| `is_admin` | `tenant_memberships` tenant-administrator flag. **Never** a platform role |
| `crm_user_id`, CRM link status | Tenant user record (tenant-region home database). Re-matched at next sign-in as in V1 |
| Preferences | `user_preferences`, copied |

Platform operations accounts are created new and are not members of the tenant.

## 5. Data handling

The action for each of the 85 collections is in the [inventory](V1_COLLECTION_INVENTORY.md#2-inventory):

- **Copy (72):** copy unchanged into the tenant-region database chosen by the account's region (R) or into the home
  database (H) under D-03. R* collections: split per D-06 and D-11.
- **Copy+drain (7):** at the freeze the immediate queues must show no pending work; delayed work is copied as is
  (D-08).
- **Copy+reset (`jobs`):** copy schedules, clear leases, bind each job to the tenant-region database.
- **Split (`users`, `meta`):** `users` as §4. From `meta`, copy `crm_ownership`, `residency_check`,
  `automation_settings`, `survey_settings` and the `*_import` markers; **drop** `seed` and the development survey
  app's private key, and drop the development sample app from `survey_apps`.
- **Rebuild (`crm_users`, `access_grants`):** not copied; refreshed from the tenant's CRM at first sign-in and sync.
- **Drop (`survey_api_nonces`):** replay nonces; any in-app request in flight at the freeze is retried by the app.

Indexes and the two validators are created by the migration runner before any data is copied. TTL date fields are
copied unchanged so expiry continues.

## 6. External references that must keep working

| Reference held outside the CSP | Handling |
|---|---|
| Survey links already emailed (`/s/{token}`, hash in `survey_tokens`) | Bare `/s/{token}` stays and resolves to the first tenant until the last V1 distribution expires (D-07). New links carry a tenant-region route |
| In-app survey applications (`X-CSP-App` app id, their public key) | App ids copied unchanged; the control plane maps app id → tenant-region. No change for the application owner |
| CRM webhook target (`/integrations/crm/events`) | V2 adds a per-connection endpoint (D-12). The old path stays for the first tenant until the CRM deployment's webhook URL is changed (configuration, not code) |
| CRM idempotency (`crm_outbox.idempotency_key`, `projection_versions`) | Copied, so a write-back retried after cutover is not repeated and an older projection stays superseded |
| CRM records linked by id (`csqls.crm_opportunity_id`, `renewal_assessments.crm_renewal_id`, `playbook_executions.crm_risk_play_id`) | Copied unchanged; the first tenant uses the same CRM |
| CRM ownership flags | Read from the CRM as before. The cutover state of each capability must be identical before and after |

## 7. Procedure

Follows architecture §13, with the checks for each step.

| # | Step | Exit check |
|---|---|---|
| 1 | Run the full V1 suite on the release being migrated; record the V1 baseline schema checksum | Suite passes; checksum recorded |
| 2 | Back up V1 (mongodump, as in the V1 backup drill) and restore the backup to a scratch database | Restore drill passes (`scripts/backup_drill.py`) |
| 3 | Create the first tenant (state `provisioning`), its tenant-region databases and the CRM connection record; run the migration runner to the V1 baseline step | Indexes and validators present in every tenant database |
| 4 | **Freeze:** stop V1 web writes and the V1 worker; let immediate queues drain (D-08) | `event_inbox`, `crm_outbox`, `health_queue`, `intelligence_queue`, `workflow_events`, `email_outbox` have no pending items; `work_items` only delayed items |
| 5 | Copy and transform by collection (§5), with identity (§4), writing progress to the migration job | Every collection reports done; a re-run copies nothing new |
| 6 | Reconcile (§8) | All checks pass, or each difference is explained and accepted by the owner |
| 7 | Run the V1 regression suite against the tenant databases (single fixture tenant) and a read-only smoke check through the V2 app | Suite passes; smoke check shows the same dashboard figures as V1 |
| 8 | Switch routing: first tenant `active`, V2 worker started for its databases | First CRM projection and first event confirmed |
| 9 | Keep V1 read-only for the rollback window | Owner-approved window |
| 10 | Decommission V1 only with the owner's approval | Approval recorded |

The freeze window target is V1's own: under 30 minutes (OWNERSHIP_AND_MIGRATION_PLAN §4).

## 8. Reconciliation

| Check | How |
|---|---|
| Counts | Per collection, and per account for every R collection, source vs target, after the region split |
| Hashes | SHA-256 of the canonical JSON of every immutable record: model, playbook, automation and survey versions; closed revenue periods and their snapshots; audit log; score history |
| References | Every score → model version, response → survey version, execution → playbook version, task → execution, automation run → automation version, notification → user resolves inside the same tenant-region database (or the home database for configuration) |
| Business totals | ARR, GRR and NRR for every closed period; current health distribution by status; open playbook executions and tasks; open CSQLs; survey response counts and NPS by survey |
| Residency | The residency check over all R collections (D-02) finds nothing out of region |
| Identity | Every V1 user has one tenant user record with the same `_id` and one membership; no V1 `is_admin` became a platform role |

## 9. Rollback

Until step 8, stop and discard the tenant databases; V1 resumes as it was. After step 8 and within the rollback
window: set the first tenant to `suspended`, route back to V1, and export what the V2 tenant changed since the switch
(the audit log gives the list) for re-entry, which is the same pattern as the V1 capability cutovers. Rehearse
rollback in Phase 2 before the switch.

## 10. Risks

| Risk | Mitigation |
|---|---|
| Region split leaves a derived record in the wrong region | Route by the account's region; reconciliation and the residency check over every R collection |
| A V1 queue item runs twice (once in V1, once in V2) | Freeze with the worker stopped; unique keys (`dedupe_key`, `idempotency_key`, `source_key`) are copied, so a repeat is refused |
| A survey link already emailed stops working | Legacy route for the first tenant (D-07); test with a token created before the migration |
| Test fixtures keep the global database (`csp_db._db`) and pass for the wrong reason | Phase 1 removes the global; a test fails if any route reaches a database without tenant context |
| The migration is only ever run on the small seed | Also run it on `scripts/synthetic_volume.py` output to time the copy and the reconciliation |
| Production regional evidence is unavailable (AWS project is us-east-2 only) | Run the logic locally with two databases standing in for two regions; report the regional controls as unverified, as V1 did |
