# V2 Phase 11 completion report: Data management and APIs

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6, and each feature's status in the
seven terms of the PRD change addendum of 2026-12-21 (CSP-D-175).
Date: 2026-12-27.

| Repository | Branch | From |
|---|---|---|
| Fake-CRM | `feature/sync-account-type-filter` | `main` (Phase 10 decisions, PR #26, merged) |
| Fake-CSP | `feature/v2-phase-11-data-management` | `main` at 2e40312 (PR #55 merged) |

Nothing is committed yet. The CRM side (contract 1.6.0) was built first, as the contract rule asks.

## 1. Phase name and status

V2 Phase 11, Data management and APIs (V2 guide; addendum §7; CSP-D-178, CSP-D-180).

**Built and tested; gate accepted by the project owner on 2026-12-27, with CSP-D-190 to CSP-D-195 and Fake-CRM
T-33. Not committed or deployed at acceptance.** Every gate
criterion passes in-process and in Playwright against a local server (section 12). No AWS rehearsal was run: the
CloudFormation service role used for the Phase 10 rehearsal was approved for that rehearsal only.

The project owner chose three readings on 2026-12-27 (survey contacts are survey preferences; per-key scopes;
archive only); they are recorded as CSP-D-191, CSP-D-192 and CSP-D-193. CSP-D-190, CSP-D-194 and CSP-D-195, the
details of CSP-D-191 and CSP-D-192, and Fake-CRM T-33 were accepted with the gate on 2026-12-27.

## 2. Requirements addressed

| Requirement | Where |
|---|---|
| Per-tenant API keys issued by tenant administrators, stored in the secret store, bound to an integration identity (CSP-D-178) | `services/api_keys.py`, Administration → API keys (`/admin/api-keys`, admin only); control-plane `api_keys`; the key's SHA-256 digest via `tenancy.secrets.put`; `api_keys.identity` (scopes only) and `api_keys.grant` (every account of the tenant in the region, no commercial fields) |
| Every API call carries tenant context and is audited | `web/api_auth.py`: a key's tenant comes from its control-plane record (`context_for_background`), never the request; middleware `api_call_audit` writes `api_call` (method, route, status) for every call in a tenant, by key or person; refused keys go to `platform_audit` as `api_key_refused` |
| Documented create, update and archive APIs | `web/data_api.py`, `/api/v1/{tasks,activities,success-plans,survey-contacts}` with `/{id}`, `/archive`, `/restore`, `/history`; [DATA_API.md](DATA_API.md); `/api/docs` |
| Bulk CSV import and update with preview and per-row results | `services/data_imports.py`; Data management page (`/data`, `/data/imports/{id}`); `/api/v1/imports`; templates and exports |
| Validation of fields, relationships, enumerations and rules | `data_management.clean` and the per-object rules (kept account in region, active owner, contact on the account, no future activity, closed tasks stay closed, success plan cutover, sensitive-text check) |
| Duplicate detection and stable ids | Prefixed CSP ids; `external_id` with sparse unique indexes; `duplicate` and `possible_duplicate` (409) |
| Change history with actor, source, time, object, record, action and changed fields | `audit_log` with new `source` (ui, api, import:&lt;id&gt;, system); `data_management.history`; the record page's History table; long text recorded as changed without its words |
| Archive and restore; no deletion before retention (CSP-D-193) | `set_archived`; archived records are left out of working lists, timeline, reports, health and intelligence inputs and escalation, and are read-only |
| Versions and safe retries | `version` on every record, incremented by every write (pages, automations, playbooks, API); `version_conflict` (409) |
| Survey contacts = survey preferences (CSP-D-191) | `survey_contacts`; `survey_sends.opted_out` in `_skip_reason`; Survey preferences page (`/data/survey_contacts`, linked from Surveys) |
| The CSP stops storing prospects; former customers unscored (CSP-D-180, CSP-D-195) | Contract 1.6.0 `account_types` on `/sync/{object}` and `/sync/{object}/ids` (Fake-CRM); CSP sync, reconcile, inbox, health, risk plays and success plans ask for Customer and Former Customer; `cache.kept` guard; `cache.drop_not_kept`; former customers not scored, imported, assignable, in portfolios, the unassigned list or assignment differences |
| UI for the same operations | Data management in the navigation; record pages with edit, archive, restore and history; links from task rows, timeline activities and the success plan |

## 3. Files created

Fake-CSP:
- `src/csp/services/api_keys.py`, `data_management.py`, `data_imports.py`
- `src/csp/web/api_auth.py`, `data_api.py`, `data_routes.py`
- Templates `api_keys.html`, `data.html`, `data_import.html`, `data_records.html`, `data_record.html`
- Tests `tests/test_phase11_account_types.py` (6), `test_phase11_data_api.py` (31), `test_phase11_pages.py` (6),
  `tests/e2e/test_phase11_workflows.py` (3)
- Docs `docs/v2/phase-11/DATA_API.md`, this report

## 4. Files modified

Fake-CRM: `src/crm/services/csp_api.py` (`sync_types`, `typed_accounts`, `scope_accounts`, type-aware
`region_filter`, cursors bound to the filter, contract 1.6.0), `src/crm/web/service_api.py`,
`contracts/csp-service-api/openapi.yaml` (1.6.0, parameter `SyncAccountTypes`), `docs/DECISIONS.md` (T-33),
`tests/test_csp_service_api.py` (7 new tests).

Fake-CSP:
- Contract copy `contracts/crm-api/openapi.yaml` (1.6.0, identical to the CRM's)
- CRM client (`__init__.py`, `http.py`, `fake.py`): `account_types`
- Integration: `cache.py` (kept types, guard, `drop_not_kept`), `sync.py`, `inbox.py`
- Security and audit: `security.py` (`survey_contact`, `api_keys`, `API_SCOPE_OBJECTS`, `CurrentUser.scopes`),
  `audit.py` (`SOURCE`, `source` field)
- Control plane: `tenancy/control.py` (`api_keys` and its index)
- Services:
  - `assignments.py`: former customers are not imported, assigned or counted as differences
  - `customers.py`: portfolios leave out former customers
  - `tasks.py`, `engagement.py`, `success_plans.py`: versions, archive
  - `health.py`, `health_signals.py`, `intelligence.py`, `reports.py`, `timeline.py`, `risk_plays.py`: kept types
    and archived records
  - `automations.py`, `executions.py`: versions on task changes; archived tasks are not touched
  - `survey_sends.py`: opt-out
  - `modules.py`: Data management module
- Web: `app.py` (routers, `KeyInvalid` 401, `Conflict` 409, call audit middleware, `/data` no-store),
  `base.html`, `_playbooks.html`, `_account_success_plan.html`, `surveys.html`
- Migrations: step 12
- Docs: `docs/DECISIONS.md` (CSP-D-190 to CSP-D-195), `docs/phase-1/ROLE_MAPPING.md` section 6, `CLAUDE.md`
- Tests updated for the new behaviour: `test_integration.py`, `test_sync_regions.py` (filter in cursors),
  `test_assignments.py` (two former customers no longer imported), `test_live_crm.py` (contract 1.6.0, kept
  accounts only), `test_renewals_expansion.py` (a CS Leader tries the former-customer CSQL),
  `test_tenancy.py` and `test_migration.py` (`api_keys` allowed in the control plane), `test_real_mongo.py` (one new test)

## 5. Database and schema changes

- Tenant migration step 12 `data_management` (section 14).
- New tenant collections:
  - `survey_contacts`: `_id` scp_, contact_id (unique), do_not_survey, reason, note, version, archived_at, external_id
  - `data_imports`: `_id` imp_, object, status, rows with plans, results, counts, creator
- New fields: `version` on tasks and activities; `archived_at` and `archived_by` on tasks, activities, success plans
  and survey preferences; `external_id` on all four; `source` on `audit_log` entries.
- New control-plane collection `api_keys`. It holds no business data: name, scopes, status, issuer, revoker, last
  use, a four-character hint and the secret reference.

## 6. API and integration changes

- **Contract 1.6.0** (additive): `account_types` on both sync endpoints; Fake-CRM T-33. The CSP always sends it.
- **New:** `/api/v1` data management endpoints and imports ([DATA_API.md](DATA_API.md)).
- **Bearer API keys** for those endpoints only. The Phase 9 automation and playbook endpoints stay session-only;
  a key gets 401 there.
- The four contract writes are unchanged; nothing in this phase writes to the CRM.

## 7. Tests executed

- In-process suites in both repositories.
- The CSP suite again with every tenant migrated from V1.
- The live tests against the real Fake-CRM app.
- The real-MongoDB tests against MongoDB 8.0.
- Playwright against a local server.
- ruff and pip-audit.

## 8. Tests passed and failed

| Run | Result |
|---|---|
| Fake-CRM `pytest` | 183 passed |
| Fake-CRM `ruff check src tests` | clean |
| Fake-CSP `pytest` (Fake-CRM branch next to it) | 1111 passed, 13 skipped |
| Fake-CSP the same with `CSP_TEST_VIA_MIGRATION=1` | 1111 passed, 13 skipped |
| Fake-CSP Phase 11 and assignment files after the last fixes | 66 passed |
| Fake-CSP the 14 test files that call the API, after adding per-call audit for sessions | 317 passed |
| Fake-CSP `tests/test_real_mongo.py` against MongoDB 8.0 | 11 passed (one new) |
| Fake-CSP Playwright `test_phase11_workflows.py`, local | 3 passed |
| Fake-CSP `ruff check src tests scripts` | clean |
| `pip_audit -r requirements.txt` | no known vulnerabilities |

**Skips.** The 13 are the real-MongoDB and performance tests, which need `CSP_TEST_MONGODB_URI`; the real-MongoDB
file was run separately. The Playwright suite was left out of the full runs and its Phase 11 file run on its own.
The Phase 9 and 10 browser tests were not rerun in this phase.

**Failures found and fixed.** The first full run found these:
- Tests that expected former customers to be assigned or prospects to be synced; they now expect the new behaviour.
- Two control-plane allow-lists without `api_keys`.
- A clock-edge date in a new test.
- Former customers listed as assignment differences: a product fix.

A review for real MongoDB also found a bug: an edit with an empty external id would have stored a null that
collides in the sparse unique index. It is fixed, and a real-server test now covers it.

## 9. Security and data-residency implications

- **What a key can reach.** A key reaches one tenant, the one in its control-plane record, in the cell's region
  only, and only the objects and levels it was given. It reaches no pages, no session endpoints and no
  administration. Its identity is never an administrator and carries no commercial fields.
- **How a key is stored.** The key itself is never stored or logged. Only its digest is kept, in the secret store
  under the tenant, and it is resolved only for that tenant. The key is shown on one response, marked no-store,
  and is never put in the session cookie or a redirect.
- **Revocation and refusals.** Revoking a key works on the next call. A suspended tenant's keys stop. A refused key
  is recorded without the key.
- **Audit.** Every API call in a tenant is audited, and every change records its source.
- **CRM data.**
  - No CRM field is written.
  - Survey preferences are CSP data beside the CRM contact.
  - Prospects and partners are no longer cached, and those cached before are tombstoned by step 12.
- **Residency.**
  - A survey preference lives in the region that saved it. A contact with accounts in two regions needs one in
    each (CSP-D-191).
  - Imports and exports cover only the cell's region and what the person can see.
- **Privacy in history.** Long text (descriptions, notes, bodies) is never copied into history.

## 10. Cross-repository changes required

The Fake-CRM branch (contract 1.6.0) must merge before or with the Fake-CSP branch: the CSP's contract copy,
cursors and live tests expect 1.6.0. Two pull requests, one per repository, each saying the other side exists.

## 11. Outstanding issues and risks

1. **Accepted with the gate (2026-12-27):** CSP-D-190, CSP-D-194 and CSP-D-195; the details of CSP-D-191 and
   CSP-D-192; Fake-CRM T-33.
2. **Only the first object group is done.** Addendum §7 lists more objects: surveys, responses, health models,
   Customer Intelligence configuration, dashboards, saved views, playbooks and automations. Many already have their
   own lifecycles (draft, publish, archive) from earlier phases, but not this API, CSV import or per-field history.
3. **No permanent deletion.** It waits for Phase 12 retention (CSP-D-152, CSP-D-193).
4. **No key rate limiting or expiry.** Keys have neither yet; Phase 12's security sweep is the place for them.
5. **History of activities logged before this phase.** Their creation was audited against the account. It still
   shows in the activity's history, but its fields do not.
6. **No rehearsal.** Nothing ran in AWS for this phase, and the key path over https in a cell is unverified. A
   rehearsal needs the owner's approval of the CloudFormation service role again.
7. **No manual testing.** Nothing was tested by hand; the browser tests drove the pages.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| §7: create, view, edit and archive records (UI and API) | Pass | `test_task_lifecycle_with_versions_archive_and_history`, `test_activities_through_the_api`, `test_success_plans_one_per_account`, `test_survey_preferences_stop_sends`, `test_record_page_edits_archives_restores_and_shows_history`, `test_survey_preferences_page` |
| §7: controlled deletion only where retention allows | Pass by design (archive only, CSP-D-193) | Archived records kept (`db.tasks.find_one` after archive) |
| §7: bulk import and bulk update | Pass | `test_csv_import_preview_then_apply_with_per_row_results`, `test_import_preview_and_apply_through_the_page`, `test_cs_ops_imports_tasks_with_a_preview` (Playwright) |
| §7: API create and update | Pass | `test_phase11_data_api.py`; `test_an_integration_key_works_once_issued_and_stops_when_revoked` (Playwright) |
| §7: validation of fields, relationships, enumerations, rules | Pass | `test_invalid_records_are_refused_with_the_reason` (8 cases), activity contact and date checks, CSV row errors |
| §7: duplicate detection and stable ids | Pass | `test_duplicates_are_detected`, `test_external_ids_are_unique_only_where_given_on_the_server` |
| §7: audit history with actor or source, time, object, record, action, changed fields | Pass | History assertions in the lifecycle, import and page tests; `test_long_text_is_recorded_as_changed_without_its_content` |
| §7: safe failure and retry | Pass | Per-row results and an import applied once; `external_id` makes a retried create safe; `version_conflict` |
| §7: export subject to permissions | Pass | `/data/export/{object}.csv` uses the same visibility (`test_import_preview_and_apply_through_the_page`) |
| §7: draft, active, archived states; history preserved | Pass | Archived and active badges; archived read-only; nothing deleted |
| §7: no competing write path for CRM-owned fields | Pass | Survey preference test checks the CRM contact is untouched; no CRM write added |
| Every API call carries tenant context and is audited | Pass | `test_every_key_call_is_audited_in_its_tenant`, `test_a_persons_api_calls_are_audited_too`, `test_bad_and_revoked_keys_are_refused_and_recorded_without_the_key` |
| A key never reaches another tenant | Pass | `test_a_key_never_reaches_another_tenant` (read, list, update, a session of the other tenant beside the key, the secret resolved for another tenant, another tenant's admin revoking it), `test_a_suspended_tenants_keys_stop_working` |
| CSP-D-180: no prospects stored, former customers unscored | Pass | `test_phase11_account_types.py`, live `test_a_regional_cell_syncs_only_its_region_from_the_real_crm`, CRM `test_type_filter_*` |

## 13. Isolation tests (V2 extra)

- Cross-tenant key tests (section 12).
- The whole CSP suite with every tenant migrated from V1 (section 8).
- The control-plane tests check that `api_keys` is the only new control-plane collection and holds no business data.

## 14. Migration steps added (V2 extra)

- **Step 12 `data_management`**, idempotent (tested):
  - removes accounts that are not kept, with their records and contact links (`drop_not_kept`);
  - creates the history, survey preference, import, external id and archive indexes;
  - gives tasks and activities without a version version 1.
- The migration-mode run applies step 12 to every migrated tenant.

## 15. Residency per region (V2 extra)

- Keys resolve one tenant and act in the cell's region only.
- Data management reads and writes the region's database only.
- The account-type filter combines with the region filter (`test_type_and_region_filters_apply_together`).

## 16. Feature status in the addendum's seven terms (CSP-D-175)

S = specified, I = implemented, A = automated-tested, M = manually tested in development, G = merged,
D = deployed (rehearsal), V = verified in the running application.

| Feature | S | I | A | M | G | D | V | Playwright test |
|---|---|---|---|---|---|---|---|---|
| API keys with scopes, per-call audit | Yes | Yes | Yes | No | No | No | Locally only | `test_an_integration_key_works_once_issued_and_stops_when_revoked` |
| Data management API (4 objects) | Yes | Yes | Yes | No | No | No | Locally only (tasks) | same |
| CSV import with preview | Yes | Yes | Yes | No | No | No | Locally only | `test_cs_ops_imports_tasks_with_a_preview` |
| Record pages: edit, archive, restore, history | Yes | Yes | Yes | No | No | No | Locally only (history) | `test_cs_ops_imports_tasks_with_a_preview` |
| Survey preferences and send skip | Yes | Yes | Yes | No | No | No | Locally only (page) | `test_a_csm_marks_a_contact_do_not_survey` |
| Account-type filter (contract 1.6.0) | Yes | Yes | Yes | No | No | No | No (fake CRM in the browser; real CRM in-process) | — |
