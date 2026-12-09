# Phase 3 completion report: CRM integration enablement

Format: implementation guide section 5. Date: 2026-12-09.

| Repository | Branch | From |
|---|---|---|
| Fake-CRM | `feature/csp-service-api` | `main` at 10da709 |
| Fake-CSP | `feature/phase-3-integration` | `main` at e0c4759 (the Phase 2 merge) |

The two repositories have separate commits and pull requests, as the guide requires: [Fake-CRM #7](https://github.com/AllastairM/Fake-CRM/pull/7) (merge first) and [Fake-CSP #10](https://github.com/AllastairM/Fake-CSP/pull/10).

## 1. Phase and status

Guide Phase 3, CRM integration enablement. **Complete and awaiting review.** Every acceptance criterion is met and verified (section 12). Phase 4 has not been started.

## 2. Requirements addressed

**CRM side (Fake-CRM)**

| Guide item | Where |
|---|---|
| 1. Service-to-service authentication | `service_auth.py`: per-integration service key, stored as SHA-256, two active for rotation, constant-time match (C1) |
| 2. Delegated user context | Ed25519 assertion per request (`X-CSP-Assertion`): issuer, audience, 60 s lifetime, single-use `jti`, method and path binding; `user` and `integration` contexts; `act` for the CSP user behind an integration call (C2). Integration user `usr_csp_integration`, role `integration_csp`, cannot sign in to the UI (C3) |
| 3. Existing record scope and redaction | `services/csp_api.py` runs `scope_filter` and `redact()` as the acting user; hidden records answer 404; restricted classes never appear (C6) |
| 4. Read endpoints | `web/service_api.py`: meta, `me/access` (C7), accounts, hierarchy, contacts, products, subscriptions, contracts, renewals, ARR movements, support summary (counts only, C11), usage, onboarding, users |
| 5. Incremental sync fields and queries | `versioning.py` stamps `updated_at` and `version` on every write to 17 collections; deletes leave tombstones (C4, C5, E5). `sync/{object}` pages over `(updated_at, _id)` with signed 24 h cursors and a high watermark; `sync/{object}/ids` for reconciliation |
| 6. Versioned OpenAPI contract | Contract 1.0.0 published in `contracts/csp-service-api/` (exact copy of Fake-CSP's); `meta` reports the version; tests on both sides catch drift |
| 7. Outbound signed change events | `services/csp_events.py`: reference-only events from a committed-change scanner, HMAC `v1=` signatures with two-secret rotation (E1–E3) |
| 8. Credentials, timestamps, replay protection, idempotency, retries, failure logging | Assertion `jti` cache; event idempotency keys; retries at 1 min, 5 min, 15 min, 1 h and 6 h, then every 6 h; dead letter after 72 h; replay from the Integrations page (E4); `service_api_log`; rate limit 20 rps, burst 50 (C12) |
| 9. CSP connector and field ownership | `CONNECTORS["csp"]` with its ownership table (C10); ownership flags `csp_ownership` with an admin form; the CRM UI refuses CSM and health edits once the CSP owns them (C9) |
| 10. CSM assignment projection | `PUT /accounts/{id}/csm-assignment` (C8); backup CSM counts as assigned (C13) |
| 11. Health summary write-back | `PUT /accounts/{id}/health-summary`; colour mapping enforced; health recompute and overrides leave the CSP's value |
| 12. Expansion opportunity for CSQLs | `POST /opportunities/expansion`: creates the CSQL lead and Expansion opportunity once per `csql_id` |
| 13. Inbound webhook hardening | `/api/v1/webhooks/{connector}`: timestamped HMAC signature, 5-minute window, 256 KB limit, JSON and required-field checks |
| (C14) | Non-executive CS team leads see their reports' accounts |

**CSP side (Fake-CSP)**

| Guide item | Where |
|---|---|
| Typed CRM API client | `crm_client/__init__.py` (protocol, errors), `crm_client/http.py` (`HttpCrmClient`) |
| Service authentication and delegated user context | Service key plus a fresh Ed25519 assertion per attempt; `Acting` maps to `sub`, `email`, `ctx`, `act` |
| Validate CRM API responses | `crm_client/contract.py`: every response and every write body checked against `contracts/crm-api/openapi.yaml` |
| Webhook receiver | `integration/receiver.py`, `POST /integrations/crm/events` |
| Durable event inbox | `event_inbox` with leases and a worker (`integration/inbox.py`) |
| Retry and dead-letter handling | Inbox: 30 s doubling to 1 h, 10 attempts, then dead letter. Outbox: same backoff, 8 attempts. Operator retry for both (audited) |
| Batch job orchestration | `integration/worker.py`: inbox, outbox, sync and reconcile jobs with state and leases in MongoDB; in-process or standalone CLI |
| Reconciliation and sync checkpoints | `integration/sync.py`: per-object checkpoints saved after every page, resume, 410 restart, run history, id/version reconciliation, drift alerts |
| Integration health and error visibility | `/integration-health` |

Also built, because the gate needs them: the versioned CRM cache (`integration/cache.py`) and the write-back outbox (`integration/outbox.py`).

## 3. Files created

**Fake-CRM**
- `src/crm/versioning.py`, `src/crm/service_auth.py`
- `src/crm/services/csp_api.py`, `csp_writes.py`, `csp_events.py`
- `src/crm/web/service_api.py`
- `scripts/make_csp_credentials.py`
- `contracts/csp-service-api/openapi.yaml`, `crm-change-event.schema.json`, `README.md`
- `tests/test_csp_service_api.py`, `tests/test_csp_events.py`

**Fake-CSP**
- `src/csp/crm_client/contract.py`
- `src/csp/integration/__init__.py`, `cache.py`, `receiver.py`, `inbox.py`, `sync.py`, `outbox.py`, `worker.py`, `status.py`
- `src/csp/web/integration_routes.py`, `src/csp/web/templates/integration_health.html`
- `tests/test_integration.py`, `tests/test_live_crm.py`
- `docs/phase-3/PHASE_3_COMPLETION_REPORT.md` (this file)

## 4. Files modified

**Fake-CRM**
- **Core:** `config.py` (CSP settings and checks), `db.py` (versioned connection, indexes), `security.py` (integration role, COMMERCIAL classes, C13, C14), `seed.py` (integration user).
- **Services:** `accounts.py`, `health.py`, `config_store.py` (ownership flags), `integrations.py` (CSP connector, integration user, replay of outbound events).
- **Web:** `app.py` (service router, event dispatcher), `deps.py` and `routes_admin.py` (service users cannot sign in; signed webhooks; ownership form), `templates/admin.html`.
- **Tests:** `tests/conftest.py`, `tests/test_integrations.py`.
- **Docs and config:** `README.md`, `docs/DECISIONS.md` (T-17 to T-24), `docs/SECURITY.md`, `docs/INTEGRATIONS.md`, `docs/TEST_PLAN.md`, `RELEASE_NOTES.md` (0.2.0), `.env.example`, `requirements.txt` (`cryptography` pinned), `pyproject.toml` (0.2.0).

**Fake-CSP**
- **CRM boundary:** `crm_client/__init__.py` (new errors and methods, `act_crm_user_id`), `crm_client/http.py` (the real client), `crm_client/fake.py` (sync, writes, ownership), `fixtures/crm_fixture.json` and `scripts/export_crm_fixture.py` (contract 1.0.0).
- **Core:** `config.py` (`CRM_ASSERTION_KEY_ID`, `CRM_EVENT_SECRET_PREVIOUS`, `WORKER_ENABLED`; checks the signing key), `db.py` (integration indexes), `log.py` (more allow-listed fields).
- **Web:** `app.py` (router, worker start, version 0.3.0), `templates/base.html` (Integration health nav), `static/style.css`.
- **Tests:** `tests/conftest.py` (generated test signing key), `tests/test_config.py`, `tests/test_crm_client.py`.
- **Contract:** `contracts/crm-api/openapi.yaml` (version `1.0.0-draft` to `1.0.0`, no other change), `contracts/README.md`.
- **Docs and config:** `README.md`, `docs/INTEGRATION.md`, `docs/DATA_MODEL.md`, `docs/SECURITY.md`, `docs/DECISIONS.md` (CSP-D-022 to 029), `docs/TEST_PLAN.md`, `RELEASE_NOTES.md` (0.3.0), `.env.example`, `requirements.txt` and `requirements-dev.txt`, `pyproject.toml` (0.3.0).

## 5. Database and schema changes

**Fake-CRM** (additive; existing documents gain fields on their next write):
- `version` and `updated_at` (millisecond precision) on accounts, hierarchy edges, Sponsor–Site links, contacts, account–contact links, products, contracts, subscriptions, renewals, ARR movements, opportunities, onboarding projects, users, success plans, risk plays, health history and support summaries. A link change also bumps the contact's version.
- New collections:
  - `tombstones`;
  - `support_summaries`;
  - `assertion_jtis` (TTL);
  - `service_idempotency` (TTL, 7 days);
  - `service_api_log` (TTL, 90 days);
  - `csp_event_state`.
- New fields:
  - `opportunities.csql_id` (unique, sparse) and `csp_request_hash`;
  - `accounts.cs_assignment` and `external_ids.csp`;
  - `health.source`.
- `sync_events` holds outbound rows (connector `csp`, direction `outbound`).
- New indexes:
  - `(updated_at, _id)` on every synced collection;
  - `sync_events (connector, status, next_attempt_at)`.
- Config key `csp_ownership`. The integration user `usr_csp_integration` is created at start and by the seed.

**Fake-CSP:**
- New collections (indexes and TTLs are in `docs/DATA_MODEL.md`):
  - thirteen `crm_*` cache collections;
  - `event_inbox`;
  - `event_rejections`;
  - `sync_checkpoints`;
  - `sync_runs`;
  - `sync_errors`;
  - `integration_alerts`;
  - `crm_outbox`;
  - `projection_versions`;
  - `jobs`.
- No change to existing collections.

## 6. API and integration changes

- **New CRM API.** `/api/service/v1`:
  - 17 reads (including the two sync operations) and 3 writes, per contract 1.0.0.
  - Contract error shape `{code, detail, errors, request_id, current_version}`.
  - `X-Request-Id` is echoed.
- **CRM webhooks (breaking for senders).** `/api/v1/webhooks/{connector}` now needs `X-Webhook-Timestamp` and `X-Webhook-Signature` in place of `X-Webhook-Secret`. No real sender exists yet.
- **CRM to CSP events.** Signed and sent to `CSP_EVENTS_URL`; the CSP receives them at `POST /integrations/crm/events`.
- **New CSP pages.**
  - `GET /integration-health`.
  - `POST /integration-health/jobs/{name}`.
  - `POST /integration-health/events/{id}/retry`.
  - `POST /integration-health/outbox/{id}/retry`.
- **New settings.**
  - CRM: `CSP_SERVICE_KEY_SHA256`, `CSP_ASSERTION_PUBLIC_KEYS`, `CSP_EVENTS_URL`, `CSP_EVENT_SECRET`, `CSP_EVENT_SECRET_PREVIOUS`, `CSP_EVENTS_DISPATCHER`.
  - CSP: `CRM_ASSERTION_KEY_ID`, `CRM_EVENT_SECRET_PREVIOUS`, `WORKER_ENABLED`.
- **Contract 1.0.0 is final.** Only the version string changed from `1.0.0-draft`.

## 7. Tests executed

- **Fake-CRM**
  - `ruff check src tests scripts`
  - `pytest`: 108 tests. 53 are in the two new files (`test_csp_service_api.py`, `test_csp_events.py`); the webhook tests in `test_integrations.py` were rewritten for signatures
  - `pip_audit -r requirements.txt`
- **Fake-CSP**
  - `ruff check src tests scripts`
  - `pytest`: 196 tests, 67 of them new. That includes 25 live tests that run the real `HttpCrmClient` and event receiver against Fake-CRM's real app in the same process.
  - `pip_audit -r requirements.txt`
  - The CI build check.
  - The live tests also run with no Fake-CRM checkout (as in CI): they skip cleanly.
- **End to end with two servers.**
  - Setup:
    - Fake-CRM on port 8000 and Fake-CSP on 8100 (`CRM_MODE=http`, `WORKER_ENABLED=true`);
    - credentials from `make_csp_credentials.py`, kept only in the session's temporary folder.
  - The CSP's first sync cached all 13 objects (205 accounts, 736 contacts, 271 subscriptions, and so on). Reconciliation found 0% drift.
  - Changing an account's CSM in the CRM UI produced exactly three events:
    - `account.owners_changed`;
    - `access.changed` for the old CSM;
    - `access.changed` for the new CSM.
  - Integration health then showed `processed 3`.
  - The page renders for CS Ops with Run now, read-only for a CS leader, and 403 for a CSM.

## 8. Tests passed and failed

All passed:
- Fake-CRM: ruff clean, 108 of 108, no known vulnerabilities.
- Fake-CSP: ruff clean, 196 of 196, no known vulnerabilities, build ok.

Two CRM defects were found by the two-server run and fixed, each with a regression test:
1. **Events for the whole seed on a fresh start.** On a fresh start the event dispatcher's first scan placed its cursor 2 seconds back (the settle window). A seed that had just finished fell inside it, so existing records went out as events: more than 1,000 before the servers were restarted. The CSP handled them correctly: every one was ignored as stale, with no duplicate work. The first scan now starts after the newest existing record.
2. **The first CSM change looked like a plain update.** The first owner change after a start arrived as `account.updated`, without `access.changed`, because the CRM held no "before" state for owners. The first scan now records a baseline of owners and access.

## 9. Security and data-residency implications

- **Two credentials per call.**
  - The CRM holds only a hash of the service key and the CSP's public key.
  - A stolen service key cannot act as anyone without the CSP's private key.
  - A captured assertion cannot be replayed, moved to another endpoint, or used after 60 seconds.
- **The CRM still decides access.** Every user-context read runs the CRM's own scope and redaction.
  - The integration user reads all records, with COMMERCIAL fields only.
  - PHI, support content, call content, engineering notes and quota never cross: the CRM serializers omit them, the CSP validates against a contract that excludes them, and `scrub` drops them again.
- **The CSP now stores CRM data:** a cache of integration-scope records, including commercial amounts.
  - No page shows it yet (CSP-D-028).
  - Phase 4 must apply each person's access grant before it does.
  - It sits in the CSP database alongside users and audit, so it needs the same backup and residency controls as the CRM's commercial data.
- **Writes are narrow.**
  - Only three operations exist; strict schemas refuse unknown fields.
  - Idempotency and versions prevent double or stale writes.
  - The ownership flags guarantee a single writer per field.
  - Both systems audit each write, and the CRM names the CSP user.
- **Events carry no field values,** only object, id, owning account and version. Receivers verify signature, timestamp, size and schema before storing anything.
- **Inbound CRM webhooks** are now signed and time-limited rather than protected by a static header.
- **Secrets.** The CSP refuses a non-Ed25519 signing key at start-up. No secret is logged, rendered or audited. Test keys are generated per test run. The local end-to-end credentials were never written to either repository.
- **Data residency:** no change. Events and records carry `data_region`; the per-region deployment remains Phase 10.

## 10. Cross-repository changes

All the CRM-side items above, on Fake-CRM branch `feature/csp-service-api`. They need their own pull request and should merge **before or together with** the Fake-CSP pull request. Fake-CSP works without them (`CRM_MODE=fake`, and its live tests skip), but `CRM_MODE=http` needs them.

Contract changes now need a matching change in both repositories. The live test fails if `contracts/crm-api/` and Fake-CRM's `contracts/csp-service-api/` differ.

## 11. Outstanding issues and risks

- **Live tests do not run in CI.** CI checks out only Fake-CSP, so `test_live_crm.py` skips there. They ran locally against the Fake-CRM branch. A CI job that checks out both repositories would close this (CSP-D-029).
- **Per-process state in the CRM.** The service API's rate limiter is in memory, per process. The assertion replay cache is shared (MongoDB, with a TTL). Several CRM instances would each allow the full rate.
- **The cache is not used by pages yet,** and no UI queues write-backs yet. Both arrive in Phases 4, 5 and 7. They are tested at the service level today.
- **Opportunity sync covers CSQL expansions only,** which is the CSP's contract scope. The first sync therefore caches no opportunities until a CSQL exists.
- **Still unverified from earlier phases:**
  - a real MongoDB (all runs use mongomock);
  - a live Google sign-in.
- **Breaking webhook change in Fake-CRM.** A future Intercom or Pendo sender must sign its requests.
- **The CRM's change scanner waits 2 seconds.** It uses a 2-second settle window and runs every 5 seconds, so events reach the CSP 2 to 7 seconds after a change, plus any delivery backlog (50 events per pass).

## 12. Acceptance criteria status

| Gate item | Status | Evidence |
|---|---|---|
| Contract tests pass against CRM | Met | `test_live_crm.py`:<br>• `test_every_read_matches_the_contract`<br>• `test_every_sync_object_matches_the_contract` (13 objects)<br>• `test_fake_crm_publishes_this_exact_contract`<br>Every response passes through the client's schema check. CRM: `test_published_contract_matches_the_version_served` |
| Unauthorized records and restricted fields are not exposed | Met | Live tests:<br>• `test_a_csm_sees_only_their_accounts`<br>• `test_sync_is_for_the_integration_context_only`<br>• `test_unknown_user_and_bad_credentials_are_refused`<br>• no restricted field in any live response<br>CRM tests:<br>• `test_hidden_accounts_read_as_404_and_lists_are_scoped`<br>• `test_restricted_fields_are_absent_and_commercial_redacted` |
| CRM rejects invalid or unauthorized writes | Met | `test_crm_refuses_invalid_or_unauthorized_writes`:<br>• user context<br>• `not_owner`<br>• inactive CSM<br>• extra field sent past the client's check<br>• wrong health colour<br>CRM tests:<br>• `test_invalid_csm_assignments_are_rejected`<br>• `test_invalid_csql_writes_are_rejected` |
| Webhook signatures and timestamps are validated | Met | CSP receiver tests (bad secret, stale and future timestamp, tampered body, previous secret) and `test_tampered_or_stale_crm_event_is_refused` against real CRM signatures. CRM's inbound webhook: signed-webhook tests in `test_integrations.py` |
| Duplicate events do not create duplicate work | Met | `test_event_refreshes_the_cache_and_duplicates_do_no_work`, `test_endpoint_needs_no_session_or_csrf`, and live `test_crm_events_reach_the_cache_once` (a redelivered event is answered 200 duplicate and processed once). Two-server run: more than 1,000 redundant events were all ignored as stale |
| Batch jobs can resume after failure | Met | `test_failed_sync_resumes_from_its_last_page`, `test_expired_cursor_restarts_the_pass`, `test_a_held_lease_blocks_a_second_worker`, and live `test_batch_sync_resumes_after_failure_and_reconciles_clean`. Jobs: `test_jobs_run_when_due_and_only_once`, `test_failed_job_is_recorded` |
| CSM assignment and health write-backs are audited | Met | Live:<br>• `test_csm_assignment_write_back_is_audited_in_both_systems` (CRM audit names the CSP user)<br>• `test_health_write_back_is_versioned_and_audited`<br>Fake-client tests cover the queued, sent, failed and superseded audit entries |
| CSQL creation is idempotent | Met | Live `test_csql_creation_is_idempotent`:<br>• queued twice, one entry<br>• resent after a lost response, replayed with the same opportunity<br>• one opportunity and one `csql_create` in the CRM<br>• the same id with another body is a 409<br>CRM `test_csql_expansion_is_idempotent` |

**STOP for review.** Phase 4 (Customer 360 and data synchronization) will not start until you approve. Approved 2026-12-09; the two pull requests above are open for merge, Fake-CRM first.
