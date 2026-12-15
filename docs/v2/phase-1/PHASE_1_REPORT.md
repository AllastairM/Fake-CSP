# V2 Phase 1 completion report: tenant control plane and database-per-tenant foundation

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6.
Date: 2026-12-14.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-1-tenancy` | `main` at 5c4bc07 (PR #24, V2 Phase 0) |

Not committed. Nothing is pushed, Fake-CRM is unchanged and the contract is unchanged.

## 1. Phase name and status

V2 Phase 1, tenant control plane and database-per-tenant foundation (V2 guide §5).

**Complete: accepted by the project owner on 2026-12-15.** Every acceptance criterion passes in the test suite
(section 12). The six new decisions, CSP-D-116 to CSP-D-121, were accepted the same day. Multi-region behaviour is
tested on the mock database only; it is not shown on AWS (guide §3 rule 9).

## 2. Requirements addressed

| Guide Phase 1 work item | Where |
|---|---|
| Control-plane store: `tenants`, `platform_users`, `tenant_memberships`, `platform_audit`; provisioning state | `csp/tenancy/control.py`; provisioning progress on the tenant (`provisioning.steps`) |
| Tenant database provider and request-scoped tenant context; the 130 `get_db()` calls replaced (G1) | `csp/tenancy/provider.py`, `context.py`, `platform.py`; `web/deps.py` `tenant`, `tdb`, `tcrm`. `get_db` and the global `_db` are removed from `csp.db` |
| Fixtures stop setting `csp_db._db` | `tests/conftest.py` provisions a "Test Tenant" for every test |
| Migration runner, `schema_migrations` per tenant database, V1 baseline step (CSP-D-115) | `csp/db/migrations/` (steps 1 and 2) and `python -m csp.db.migrations status\|run` |
| Per-tenant CRM connections with secret references (G2, G3) | `csp/tenancy/crm.py`, `secrets.py`; `app.state.crm` is gone from application code |
| Per-connection CRM event endpoint (D-12) | `POST /integrations/crm/t/<tenant id>/events`, checked with that tenant's secret |
| Session carries the active tenant; tenant switching (G7) | session `uid` (platform user) and `tid`; `/tenants`, `POST /tenants/switch`; workspace name and Switch link in the top bar |
| Tenant-bound worker jobs (G6) | `worker.run_due_all(platform)`: per served tenant, each tenant re-resolved every pass; `--tenant` on the CLI |
| Survey links and in-app API resolve the tenant (baseline §4.3) | `/t/<tenant id>/s/<token>`, `/api/inapp/v1/t/<tenant id>/survey`; `link_for` writes the tenant into new links |
| Regional cell serving its region's tenant databases (CSP-D-111); account-region routing helper (CSP-D-112) | `DatabaseProvider(cell=...)` serves only `CSP_CELL_REGION`; `platform.account_region`, `Platform.context_for_account` |
| Idempotent provisioning; development fixture tenant in place of start-up seeding (G9) | `csp/tenancy/provisioning.py`; `csp/tenancy/dev.py` (Example Health, Example Labs) |
| Second synthetic CRM fixture with overlapping ids | `crm_client.fake.fixture("labs")`, derived in code |

## 3. Files created

- `src/csp/tenancy/`: `__init__.py`, `control.py`, `provider.py`, `context.py`, `crm.py`, `secrets.py`,
  `platform.py`, `provisioning.py`, `dev.py`
- `src/csp/db/migrations/__init__.py`, `__main__.py`
- `src/csp/web/templates/tenants.html`
- `tests/test_tenancy.py` (29 tests)
- `docs/v2/phase-1/PHASE_1_REPORT.md` (this report)

## 4. Files modified

- `src/csp/db.py` moved to `src/csp/db/__init__.py`: no global client or database; `mongo_client(uri)` and `is_real(db)` added.
- `src/csp/web/app.py`: the platform on `app.state`; sign-in enters a tenant; tenant chooser and switch; `/healthz` pings the
  control plane; `/readyz` checks every served tenant; development tenants in place of seeding.
- `src/csp/web/deps.py`: request pipeline re-validates person, membership and tenant on every request.
- Route modules: `automation_routes`, `customer_routes`, `health_routes`, `integration_routes`, `intelligence_routes`,
  `playbook_routes`, `report_routes`, `revenue_routes`, `routes`, `survey_routes`, `survey_public`.
- `scripts/synthetic_volume.py` (accepts a tenant database marked synthetic), `CLAUDE.md` (tenancy convention).
- `src/csp/integration/worker.py`, `src/csp/services/survey_sends.py`, `survey_inapp.py`, `src/csp/crm_client/fake.py`,
  `src/csp/config.py`, `src/csp/log.py` (`tenant_id` allowed on log lines), `.env.example`.
- Templates and CSS: `base.html`, `login.html`, `integration_health.html`, `static/style.css`.
- Tests: `conftest.py`, `test_performance.py`, `test_real_mongo.py`, `test_residency.py`, `test_config.py`,
  `test_logging_and_google.py` (section 8).
- `docs/DECISIONS.md` (CSP-D-116 to CSP-D-121).

## 5. Database and schema changes

- **Control plane** (database `CSP_CONTROL_DB`, default `csp_control`): `tenants`, `platform_users`,
  `tenant_memberships`, `platform_audit`, with indexes (unique tenant name, unique email, unique membership per tenant
  and person, unique tenant user id per tenant).
- **Tenant-region databases**, named `csp_t_<tenant hex>_<region code>` (CSP-D-120), each with:
  `meta` `tenant` (marker), `meta` `crm_connection` (CRM settings and secret references), `schema_migrations`.
- Tenant `users` gain `platform_user_id`; role and `is_admin` are copied from the membership (CSP-D-117).
- **Migration steps added:** 1 `v1_baseline` (V1 `ensure_schema`: indexes and validators) and 2
  `schema_migrations_index`. Both run in every tenant database at provisioning, and in every test tenant. No real
  V1 database has been migrated; that is Phase 2.

## 6. API and integration changes

New routes: `GET /tenants`, `POST /tenants/switch`, `GET|POST /t/<tenant>/s/<token>`, `POST /t/<tenant>/s/<token>/dismiss`,
`POST /api/inapp/v1/t/<tenant>/survey`, `POST /integrations/crm/t/<tenant>/events`. The pre-tenancy paths stay and
serve only `CSP_LEGACY_TENANT` (CSP-D-118). `POST /auth/dev` takes an optional `tenant_id`. New settings:
`CONTROL_MONGODB_URI`, `CSP_CONTROL_DB`, `CSP_LEGACY_TENANT`. `CRM_*` settings now feed only the development
tenants' connection references; a deployment's tenants carry their own. The CRM contract is unchanged.

## 7. Tests executed

- `pytest` (full suite): 747 tests in 990 s (16 min 30 s).
- `pytest tests/test_tenancy.py`: 29 tests (section 13).
- `ruff check src tests scripts`: all checks passed.
- `pip_audit -r requirements.txt`: no known vulnerabilities.
- A start-up check with `SEED_ON_START`: both development tenants provisioned; dev sign-in lists the 16 synthetic
  users; Sam Patel enters Example Health as a CSM and switches to Example Labs as a CS leader, seeing "Labs" account
  names; `/healthz` reports 2 tenants.

## 8. Tests passed and failed

**734 passed, 13 skipped, 0 failed** (747 tests: the V1 baseline's 718 plus 29 new isolation tests). The 13 skips
are the same as the V1 baseline: real-MongoDB and performance tests that need `CSP_TEST_MONGODB_URI`.

The first full run had 4 failures and 6 errors, all fixed before the run above:

- `/healthz` had lost V1's `crm` field; it now reports the CRM status across served tenants (no tenant names).
- Google sign-in audited the login method as `auto`; it is `google` again.
- The performance fixture's volume script refused generated database names; it now also accepts a database whose
  tenant marker says `synthetic: true`.
- Two V1 tests were changed because the behaviour they check moved, not because it broke:
  `test_fake_ownership_setting_reaches_the_fake_crm` now reads the development tenant's CRM (there is no app-wide
  client), and `test_google_unprovisioned_user_is_refused_and_audited` finds the denial in `platform_audit`, because a
  stranger belongs to no tenant. The fixtures in `conftest.py`, `test_performance.py`, `test_real_mongo.py` and
  `test_residency.py` changed as the guide requires (no `csp_db._db`). No other V1 test changed.

## 9. Security and data-residency implications

- **Tenant context fails closed.** A request opens a database only after the person, the membership and the tenant
  (active, served by this cell, database marker matches) are re-checked; the session's tenant id is a hint
  (guide §3 rules 1 and 3). Removing a membership or suspending a tenant takes effect on the next request.
- **Switching replaces the session**, so no CSRF token, flash message or cached identity crosses tenants.
- **Public paths are not an oracle.** An unknown tenant id gets the same 404 or 401 as a wrong token, key or signature.
- **CRM event secrets are per tenant** and are references; the signature is checked with that tenant's secret before
  anything is stored. A secret is never written to the control plane or to the tenant database.
- **Control plane holds no business data** (tested: its collections and audit fields).
- **Residency, per region:** a cell serves only the tenant databases of `CSP_CELL_REGION`; an account of another region
  is refused, never written locally (`context_for_account`). The V1 cell checks (CSP-D-104, CSP-D-108) are unchanged.
  `us-east-1` and `eu-west-1` are tested on the mock only. Development uses one `local` database per tenant.
- **Bug found and fixed:** building the `labs` fixture changed the cached default fixture in place; the isolation
  test caught it as Labs names appearing in the other tenant.

## 10. Cross-repository changes required

None. Fake-CRM stays single-company (guide §3 rule 8): each tenant has its own CRM connection, and in development the
second company is a derived fixture, not a CRM change.

## 11. Outstanding issues and risks

- **Decisions:** CSP-D-116 to CSP-D-121 accepted on 2026-12-15. CSP-D-116 changes CSP-D-113 (tenant user records in every region).
- **Account-region routing is a helper, not yet wired into every write.** Services still write to the request's
  database; routing each per-account write (63 collections) and widening the residency check is Phase 2 and later work
  under CSP-D-112.
- **Published configuration is not yet copied to regional databases** (CSP-D-113); single-region tenants only today.
- **No tenant administration UI or operator provisioning command**; tenants come from `provision()` (development and
  tests). Platform administration is a later phase.
- **Secret references support `env:` only.** A secrets-manager scheme is needed before any real tenant.
- **Google sign-in with several tenants** goes to the chooser; it is untested against real Google (as in V1).
- **The real-MongoDB and performance tests** were updated but skipped here (no `CSP_TEST_MONGODB_URI`).
- **V1 data migration** (the existing V1 database into its tenant) has not run: Phase 2.

## 12. Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| Two tenants run concurrently on one deployment, each with its own database | Pass | `test_two_tenants_serve_requests_concurrently_without_mixing`, `test_provisioning_generates_names_marks_the_database_and_is_idempotent` |
| A user in both tenants has different roles in each | Pass | `test_one_person_has_a_different_role_in_each_tenant`, `test_the_administrator_flag_is_per_tenant` |
| Switching cannot show the previous tenant's data | Pass | `test_switching_shows_no_data_from_the_previous_tenant`, `test_switching_replaces_the_session_and_its_csrf_token` |
| Id, URL, header and payload substitution cannot reach another tenant | Pass | `test_a_record_id_from_another_tenant_is_not_found`, `test_survey_links_name_their_tenant_and_open_only_there`, `test_a_person_cannot_enter_a_tenant_they_are_not_a_member_of`, `test_dev_sign_in_cannot_name_a_tenant_user_of_another_tenant`, `test_the_provider_fails_closed`, `test_crm_events_are_checked_with_the_tenants_own_secret` |
| Jobs, webhooks and retries are tenant-bound | Pass | `test_the_worker_runs_each_tenants_jobs_in_that_tenant`, `test_a_suspended_tenant_gets_no_background_work`, `test_crm_events_are_checked_with_the_tenants_own_secret`; retries act on the request's tenant database |
| The V1 suite passes in a single fixture tenant | Pass | Full suite, section 8: 734 passed, 13 skipped (real MongoDB), 0 failed |

## 13. Tenant-isolation tests (V2 extra)

`tests/test_tenancy.py`, 29 tests, all passing: provisioning (generated names, marker, idempotent, resumable,
activation only at the end, bad input refused), migrations (no-op rerun, edited step refused), provider (fails closed
on missing, malformed, suspended or mis-routed tenants), cells (serve only their region), account-region routing,
control plane content, a static check that application code has no `get_db(`, `app.state.crm` or module `_db`,
roles and administrator per tenant, switching, non-members, membership removal and suspension, record ids, survey
links, legacy paths, the in-app API, CRM events, event secret references, the worker, concurrency, every Example Labs
member's pages, and development tenant provisioning.

**Phase 1 is accepted.** Phase 2 starts only when you ask for it.
