# CRM integration: what is built

The design is [phase-1/CRM_API_CONTRACT.md](phase-1/CRM_API_CONTRACT.md), [phase-1/WEBHOOK_EVENT_CONTRACTS.md](phase-1/WEBHOOK_EVENT_CONTRACTS.md) and [phase-1/BATCH_SYNC_CONTRACT.md](phase-1/BATCH_SYNC_CONTRACT.md). The machine-readable contract is in [contracts/](../contracts/README.md), version 1.0.0. Fake-CRM implements it at `/api/service/v1` and publishes an exact copy in its own `contracts/csp-service-api/`. This file describes the code after guide Phase 3.

## Modes

- `CRM_MODE=fake` (the default) uses `FakeCrmClient`, which serves `src/csp/crm_client/fixtures/crm_fixture.json`: a synthetic export of the Fake-CRM seed in the contract shapes (33 accounts, 77 contacts, 25 renewals, 64 subscriptions, 22 usage summaries, 39 users, as of 2026-12-08). It also implements sync, the three writes (in memory) and the ownership flags, so the integration code can be tested without a CRM.
- `CRM_MODE=http` uses `HttpCrmClient` against Fake-CRM's service API. It needs `CRM_BASE_URL` (ending in `/api/service/v1`), `CRM_SERVICE_KEY`, `CRM_ASSERTION_PRIVATE_KEY` and `CRM_ASSERTION_KEY_ID`, plus `CRM_EVENT_SECRET` to receive events.

To connect to a local Fake-CRM, run `python scripts/make_csp_credentials.py` in the Fake-CRM checkout. It prints a matching `.env` block for each repository.

## Every request

`HttpCrmClient` sends, on every attempt:

- `Authorization: Bearer <CRM_SERVICE_KEY>`.
- `X-CSP-Assertion`: a compact JWS (`alg: EdDSA`, `kid`) signed with the CSP's Ed25519 key. Claims: `iss=fake-csp`, `aud=fake-crm-service-api`, `sub` and `email` (the acting CRM user), `ctx` (`user` or `integration`), optional `act` (the CSP user behind an integration call), `iat`, `exp` (55 seconds), a fresh `jti`, and `htm`/`htu` (method and path). A retry signs a new assertion.
- `X-Request-Id` from the CSP request, so both systems' logs line up.

Responses are validated against the OpenAPI schemas before anything else sees them (`crm_client/contract.py`). A response that breaks the contract raises `CrmContractError` and is logged with the schema and the failing paths, never the values. Write bodies are validated before they are sent, so an extra field never leaves the CSP.

Retries: 429 (honouring `Retry-After`, capped at 10 seconds), 502, 503, 504 and network errors, with backoff of 0.5, 1 and 2 seconds. Writes are safe to retry because each carries an `Idempotency-Key`.

## Acting identity

`Acting(crm_user_id, email, ctx, csp_user_id, act_crm_user_id)`:

- `ctx="user"`: the signed-in person, matched by verified email. Used for every page. The CRM applies that person's record scope and field redaction.
- `ctx="integration"`: the CSP integration user `usr_csp_integration`. Used for sync, events and write-backs. `integration(on_behalf_of=..., crm_user_id=...)` fills `act`, which the CRM records in its audit log.

## Client interface

| Method | Contract operation | Context |
|---|---|---|
| `status()`, `get_meta()` | `GET /meta` | integration |
| `get_access(acting)` | `GET /me/access` | user |
| `list_accounts`, `get_account` | `GET /accounts`, `GET /accounts/{id}` | user |
| `list_contacts`, `list_renewals`, `list_subscriptions`, `get_usage` | `GET /accounts/{id}/...` | user |
| `list_hierarchy`, `list_contracts`, `list_arr_movements`, `get_support_summary`, `list_onboarding` | `GET /accounts/{id}/...` | user |
| `list_products` | `GET /products` | any |
| `list_users` | `GET /users` | integration only |
| `sync_page(acting, object, updated_since, cursor, ids, limit)` | `GET /sync/{object}` | integration only |
| `sync_ids(acting, object, cursor, limit)` | `GET /sync/{object}/ids` | integration only |
| `put_csm_assignment`, `put_health_summary` | `PUT /accounts/{id}/csm-assignment`, `.../health-summary` | integration only |
| `create_expansion` | `POST /opportunities/expansion` | integration only |

Errors: `CrmNotLinked` (no CRM identity), `CrmForbidden` (403, or the CRM does not accept the acting user), `CrmNotFound` (404: missing **or hidden**), `CrmConflict` (409, with `code` and `current_version`), `CrmRejected` (400, 415 or 422, with `errors`), `CrmCursorExpired` (410) and `CrmUnavailable` (5xx, timeouts, bad service credentials, or `CrmContractError`). Pages turn them into 403, 403, 404 and 503.

## Change events (CRM to CSP)

`POST /integrations/crm/events` (`integration/receiver.py`). It is called by the CRM, so it has no session and no CSRF token; the signature authenticates it. In order:

1. Body at most 64 KB and valid JSON, else 400.
2. `X-CRM-Timestamp` within 5 minutes, else 401.
3. `X-CRM-Signature`: one of the comma-separated `v1=` values must equal HMAC-SHA256("{timestamp}.{body}") with `CRM_EVENT_SECRET` or `CRM_EVENT_SECRET_PREVIOUS` (constant-time compare), else 401.
4. `X-CRM-Event-Id` equals the body's `id`, else 400.
5. The body matches the event schema, else 422. The rejection is stored in `event_rejections` with the problems but not the body.
6. An id already in `event_inbox` returns 200 `{"duplicate": true}`.
7. Otherwise the event is stored in `event_inbox` and the CRM gets 202.

The inbox worker (`integration/inbox.py`) claims one event at a time with a 2-minute lease and reads the record through `sync_page(ids=[id])` as the integration user (events carry references only). It stores the record in the cache only if its version is newer. Outcomes:

- `processed`.
- `ignored_stale`: the cache already has that version or a newer one, so a duplicate or late event does no work.
- `ignored_out_of_scope`.
- A record the CRM no longer returns becomes a tombstone.

`account.hierarchy_changed` also refreshes the account's edges. CRM outages, and a CRM that still returns an older version than the event announced, are retried after 30 seconds, then with the delay doubling up to 1 hour, for 10 attempts. After that the event is `dead_letter`. A 4xx refusal dead-letters at once. Processed ids are kept 7 days (TTL), so late duplicates are still recognised. CS Ops can send a dead-lettered event round again from Integration health (audited).

## Batch sync and reconciliation

`integration/sync.py`, per object, in dependency order (users, accounts, hierarchy, contacts, products, contracts, subscriptions, renewals, ARR movements, opportunities, usage, support summaries, onboarding):

- `sync_checkpoints` holds a lease, the watermark of the last complete pass and, during a pass, its cursor. The cursor is saved after every page, so a failed or killed pass resumes from the last saved page (`resumed_from_cursor` on the run).
- A new pass reads from the watermark minus 60 seconds. The overlap is harmless because the cache only takes newer versions. The first pass reads everything.
- A 410 (cursor older than 24 hours) restarts the pass from the watermark.
- `sync_runs` records every pass (pages, items, inserted, updated, unchanged, deleted, errors). `sync_errors` records records that could not be stored, without their content, for 30 days.

Reconciliation compares the CRM's full id and version list (`sync_ids`) with the cache. It fetches whatever is missing or older (in batches of 100 ids), tombstones whatever the CRM no longer has, and opens an `integration_alerts` entry when more than 1% of an object's records drifted.

## The cache

`integration/cache.py`: one collection per object (`crm_accounts`, `crm_contacts`, `crm_hierarchy_edges`, `crm_products`, `crm_contracts`, `crm_subscriptions`, `crm_renewals`, `crm_arr_movements`, `crm_opportunities`, `crm_usage`, `crm_support_summaries`, `crm_onboarding_projects`, `crm_user_records`). Each document is `{_id: CRM id, version, updated_at, deleted, record, account_id, synced_at, source}`. A write lands only when its version is newer, so events and sync pages can arrive in any order, any number of times.

Records come from the integration user, so the cache holds COMMERCIAL fields but never restricted classes: the contract excludes them and `scrub` drops them again. Since guide Phase 4, pages read the cache through each person's access grant (next section).

## Access grants and freshness (guide Phase 4)

`access.py` keeps each person's grant from `GET /me/access` in `access_grants` for at most 15 minutes (`account_scope`, `account_ids`, `object_scopes`, `field_classes`). `Grant.sees(account, object)` and `Grant.account_filter(object)` turn it into checks and Mongo filters; `Grant.redact` blanks COMMERCIAL fields. The inbox expires grants on access-related events; a confirmed CSM projection expires every assigned-scope grant.

Freshness (`services/customers.freshness`) is the later of the object's last successful sync and the record's own sync time, against the BATCH_SYNC_CONTRACT section 6 targets: 15 minutes for accounts, contacts and hierarchy; 1 hour for subscriptions, contracts, renewals and ARR movements; 24 hours for usage and support. Customer 360 re-reads a stale account live as the person.

## CSM assignment (guide Phase 4)

`services/assignments.py`. Who owns the capability comes from the CRM's `GET /meta` ownership flags, cached for 60 seconds in `meta`.

- **CRM owns (import and shadow).** `import_from_crm` re-matches users to the CRM directory, then copies each synced account's `cs_assignment` (or `csm_id`) into `csm_assignments`, with history entries (source `migration`), and raises the projection version floor to the CRM's `assignment_version`. The `assignments` job repeats it every 15 minutes. Edits are refused; the CSM Assignments page lists differences.
- **CSP owns (after cutover).** People with `csm_assignment` write change the assignment on Customer 360, in bulk from Customers, or for all child sites. Each change writes the assignment (`projection_status: pending`), a history entry and an audit entry, and queues the outbox write. When the outbox closes the entry, `on_projection` sets `synced`, `failed` or `superseded`; `synced` also expires grants, so access follows. Imports then add only accounts the CSP has never assigned.

## Health scoring (guide Phase 5)

- **Inputs** (`services/health_signals.py`) come from the cache (usage summary, support summary, renewals, account billing status) and CSP records (activities, relationship roles). Each input keeps its source, record id and as-of time.
- **Recalculation.** The inbox calls `health.on_crm_change` after each event; events for accounts, usage summaries, support summaries, renewals, subscriptions and contracts queue the account (`health_queue`). Logging an activity or changing relationship context does the same. The `health_events` job scores the queue; `health_daily` rescores anything not scored for 24 hours.
- **Shadow, then cutover.** While the CRM's `health` flag is `crm`, the CSP scores but sends nothing; the Health Scores page compares the two. CS Ops can import the CRM's history once from `/sync/health_history`. After the CRM administrator hands health to the CSP (the CSP sees it within 60 seconds), every scored account's summary is queued when its score, status or trend changes, and at least daily.
- **The summary** (`PUT /accounts/{id}/health-summary`) carries score, status, CRM colour, trend, change, calculated time, model id and version, and `csp_url` (`CSP_PUBLIC_URL` plus the account's health tab; omitted when not set). The outbox result is recorded on the account (`projection.status_sent`).

## Customer intelligence (guide Phase 6)

No contract change and no CRM call. Intelligence reads only the cache and CSP records, through the same grant rules as Customer 360, and sends nothing to the CRM. A health score or status change queues the account's intelligence refresh (`intelligence_queue`), as do CSP activities and relationship changes.

## Revenue, renewals and expansion (guide Phase 7)

Contract 1.2.0 (added at the Phase 7 review) gives each ARR movement its product split (`products`), which revenue by product needs (CSP-D-080). Additive: a CRM on 1.1.0 sends no split and that ARR shows as "No product recorded". Note that the CSP validates every response against its own contract copy, which forbids unknown fields, so the CSP must be on 1.2.0 before, or at the same time as, a CRM that sends `products`. Revenue reads `crm_arr_movements`, `crm_subscriptions`, `crm_products` and `crm_accounts` from the cache; a sync or event for any of them sets the `revenue` job to run at its next tick. An `opportunity` event updates the CSQL it belongs to (`revenue.on_crm_change`). The CSQL is the only Phase 7 write: one `POST /expansion-opportunities` through the outbox.

A period is complete only when the `arr_movement` sync watermark is past its end; the revenue page shows that watermark.

## Playbooks, success plans and automation (guide Phase 8)

Contract 1.3.0 documents the migration-only sync objects `success_plan` and `risk_play` (`MigrationSuccessPlan`, `MigrationRiskPlay`) and adds each objective's `evidence` and each risk play's `updates`. The HTTP client checks both against the contract. They are read once, by CS Ops, from Automation → Migration, and are not cached. Fake-CRM 0.2.5 serves them and, once an administrator hands `success_plans` or `risk_plays` to the CSP, refuses its own changes, keeps its records read-only and shows the open count and a link (`CSP_APP_URL` in the CRM). The CSP reads the flags from `GET /meta` (cached 60 seconds; the `automation` job refreshes them). Steps: [phase-8/PLAYBOOK_RULES.md](phase-8/PLAYBOOK_RULES.md) section 7.

Nothing in Phase 8 writes to the CRM: playbooks, tasks, success plans and automation actions change CSP records only (CSP-D-089). Workflow triggers come from CRM cache changes after the first completed sync of each object (CSP-D-082).

## Surveys (guide Phase 9)

Surveys are CSP-owned: no contract change and nothing written to the CRM. Contacts come from the CRM cache (`contact` objects with their account links and stakeholder roles); sending by hand needs the person's CRM grant to show contacts (CSP-D-098).

- **Email:** through `survey_mail` (CSP-D-092). The outbox is the default; SMTP needs an approved provider (`EMAIL_SENDER`, `EMAIL_PROVIDER_APPROVED`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_FROM`). Links use `CSP_PUBLIC_URL`.
- **In-app API** (CSP-D-094): `POST /api/inapp/v1/survey`, signed with the app's Ed25519 key over `timestamp + "." + body` in `X-CSP-App`, `X-CSP-Timestamp`, `X-CSP-Signature`. Answers `{"survey": null}` or `{"survey": {"id", "name", "url", "expires_at"}}`; 401 for any authentication failure, 413 over 4 KB, 422 for a malformed body. The `url` is a one-time embed link that only the app's origin may frame.
- **Public pages:** `GET` and `POST /s/{token}`, `POST /s/{token}/dismiss` (in-app only). No sign-in, no cookie, no referrer, `no-store`.

## Regional cells (guide Phase 10)

With `CSP_CELL_REGION` set, a cell keeps only its region's CRM data (docs/phase-10/DATA_RESIDENCY.md):

- `cache.upsert` returns `other_region` for a record whose account is not in the cell. Sync runs count these, and reconcile reports them without calling them drift.
- Contacts are stored where they have an account, with links to this cell's accounts only.
- The receiver verifies an event's signature, then answers `200 {"ignored": "other_region"}` for another region's event without storing it. The CRM should send each event only to its region's cell. Until it does, both cells receive every event and each drops the other's.
- Since contract 1.4.0 (CSP-D-125) a regional cell asks the sync API for its own region only (`region`); the cache still discards another region's records as a safety net. Sync checkpoints record the region they were made for.

## Write-backs (CSP to CRM)

`integration/outbox.py`. A CSP action never calls the CRM inline. It records the intended write in `crm_outbox` with an audit entry (`*_writeback_queued`), and the worker delivers it:

- **CSM assignment** and **health summary** carry a per-account version from `projection_versions` and the key `csm-{account}-v{n}` or `hs-{account}-v{n}`. A lost response is resent with the same key and comes back `replayed`, so the CRM applies it once. An older write can never overwrite a newer one: the CRM answers 409 `version_conflict` and the entry becomes `superseded`. The health colour follows P1-AD-16 (Healthy Green, Monitor Yellow, At Risk and Critical Red).
- **CSQL** expansion opportunities use the `csql_id` as the key. Queuing the same CSQL twice returns the first entry, and the CRM creates at most one opportunity for it. A rejection (400 or 422) returns the CSQL to draft; a corrected resubmission reuses the same entry and key. A delivery that gives up marks the CSQL failed, and **Send again** on the CSQL resets the same entry (CSP-D-074).
- Outcomes: `sent`; `superseded`; `failed` for other 409s (`not_owner`, `idempotency_mismatch`), 400, 422, 403 and 404, or after 8 attempts. CRM outages are retried after 30 seconds, then with the delay doubling up to 1 hour. Every outcome is audited (`*_writeback_sent`, `_superseded`, `_failed`). CS Ops can resend a failed entry.

The CRM also audits each projection (`csm_assignment_projection`, `health_summary_projection`, `csql_create`), naming the CSP user in `detail.act`. CSM assignment is queued from the Phase 4 pages, health from Phase 5 scoring and CSQLs from the Phase 7 CSQL page.

## Jobs and the worker

`integration/worker.py`. Job state lives in `jobs` (next run, lease, last status and result), so several workers can run and a restart resumes:

| Job | Every |
|---|---|
| `inbox` | 10 seconds |
| `outbox` | 10 seconds |
| `sync` | 15 minutes |
| `reconcile` | 24 hours |
| `assignments` | 15 minutes |
| `health_events` | 30 seconds |
| `health_daily` | 1 hour (rescoring anything older than 24 hours) |
| `intelligence_events` | 1 minute (customer intelligence after CSP activity, relationship, health or settings changes) |
| `intelligence_daily` | 1 hour (refreshing intelligence older than 24 hours) |
| `revenue` | 15 minutes (snapshots, closing periods, CSQL catch-up; sooner after an ARR movement, subscription or account change) |
| `automation` | 10 seconds (playbook and automation events, steps and retries) |
| `automation_hourly` | 1 hour (renewal-approaching events, overdue task escalation, survey expiry) |
| `ops_metrics` | 1 minute (the `ops_metrics` log line for monitoring, guide Phase 10) |
| `residency` | 24 hours (the regional cell's residency check, guide Phase 10) |

Run it inside the web process with `WORKER_ENABLED=true`, or on its own with `python -m csp.integration.worker loop`. Use `once` to run what is due, or `job <name>` to run one job now.

## Integration health page

`/integration-health`, permission `integration_health`: CS leaders read it, and CS Ops may also act on it. It shows the CRM connection, contract version and ownership flags, inbox and outbox counts, rejected events in the last 24 hours, jobs, sync checkpoints with cache counts, recent runs, open alerts, dead-lettered events and failed write-backs. CS Ops get **Run now** for each job and **Retry** for dead letters and failed write-backs. All three actions need CSRF and are audited. The page shows ids and counts only, never record content.

## Refreshing the fixture

From a Fake-CRM checkout (reads the CRM seed only; changes nothing in Fake-CRM):

```powershell
cd ..\Fake-CRM
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe ..\Fake-CSP\scripts\export_crm_fixture.py ..\Fake-CSP\src\csp\crm_client\fixtures\crm_fixture.json
```

Then run the contract tests. If the CRM seed changed shape, they tell you which field no longer matches.
