# Phase 2 completion report: CSP application foundation

Format: implementation guide section 5. Date: 2026-12-09. Branch: `feature/phase-2-foundation` (from main at the Phase 1 merge, 8ef032a). Not yet committed.

## 1. Phase and status

Guide Phase 2, CSP application foundation. **Complete and awaiting review.** Phase 3 has not been started.

Phase 2 reuses the 0.1.0 skeleton from Fake-CSP PR #3 and reworks it to match the approved Phase 1 documents (CSP-D-015). PR #3 is superseded by this work and should be closed when this branch's PR opens.

## 2. Requirements addressed

| Guide Phase 2 work item | Where |
|---|---|
| FastAPI application on Python 3.12 | `src/csp/web/app.py` (`create_app` factory); CI on 3.12, `requires-python >=3.12` |
| CRM's app-factory and service-layer conventions | App factory as in Fake-CRM; new `src/csp/services/` (module registry, portfolio reads) keeps routes thin |
| Jinja2 templates and static assets | `src/csp/web/templates/`, `src/csp/web/static/` (CSP forbids inline script and style) |
| MongoDB connectivity and environment validation | `src/csp/db.py` (real MongoDB or mongomock, indexes, validators); `src/csp/config.py` `validate()` |
| Google OIDC with a separate CSP configuration | `/auth/google`, `/auth/callback` with the CSP's own `GOOGLE_CLIENT_ID`/`SECRET`; verified email and optional Workspace domain required |
| Match CSP users to CRM users by verified email and a stored CRM user id | `src/csp/identity.py`: at every sign-in, one active CRM user with that email links as `crm_user_id`; lost match unlinks; CRM outage keeps the link (CSP-D-017) |
| Role and record authorization | `src/csp/security.py`: the ROLE_MAPPING section 6 matrix with `cs_manager`; `can()` per role, `in_scope()` for team and assigned writes; CRM records scoped by the CRM, hidden records 404 |
| Security headers, CSRF, secure sessions | CSP, frame, nosniff, referrer, HSTS in production, `no-store` on signed-in pages; CSRF token on every POST; signed cookie, idle timeout, `https_only` in production |
| Audit logging | `src/csp/audit.py`: logins, logouts, CRM linking, denials; secrets and restricted values redacted; request id on every entry |
| Configuration and synthetic seed | `.env.example`; `src/csp/seed.py`: 16 synthetic users covering all 8 roles, one admin, no pre-set CRM links |
| pytest, ruff, pip-audit, GitHub Actions CI | `.github/workflows/ci.yml`: ruff (now including `scripts/`), pytest, pip-audit, build check |
| Health check and structured logging | `/healthz` reports database and CRM state, 503 when the database is down; `src/csp/log.py` JSON lines with request id and allow-listed fields |
| Navigation shell and empty module pages | `src/csp/services/modules.py`: all 11 PRD navigation entries, shown by permission; empty modules name their guide phase. Customer 360 has the 10 PRD tabs |

Phase 1 decisions applied: P1-AD-01 (acting identity, no `X-Acting-User`), P1-AD-21 (CRM-owned fields read-only), the `cs_manager` role, OI-02 (health shown as the CRM colour until the CSP owns health), and the contract's 404-for-hidden rule.

## 3. Files created

- `src/csp/identity.py`: CRM user matching and directory cache
- `src/csp/log.py`: structured logging and request ids
- `src/csp/services/__init__.py`, `services/modules.py`, `services/portfolio.py`: service layer
- `src/csp/web/templates/module.html`: empty module page
- `tests/test_identity.py`, `tests/test_logging_and_google.py`
- `docs/phase-2/PHASE_2_COMPLETION_REPORT.md` (this file)

Relative to main, every file from the PR #3 skeleton is also new on this branch (`src/`, `tests/`, `scripts/`, `.github/`, `pyproject.toml`, requirements, `.env.example`, `.gitignore`, `CLAUDE.md`, `CONTRIBUTING.md`, `RELEASE_NOTES.md`, `SECURITY.md`, `docs/DATA_MODEL.md`, `DECISIONS.md`, `INTEGRATION.md`, `SECURITY.md`, `TEST_PLAN.md`, `.claude/launch.json`).

## 4. Files modified

Relative to the PR #3 skeleton:

- **CRM boundary:** `crm_client/__init__.py` (`Acting` identity, integration context, new methods), `crm_client/fake.py` (contract 1.0 shapes, 404 for hidden, access grant, usage, identity and context checks), `crm_client/http.py` (service key and assertion key; no user-id header), `fixtures/crm_fixture.json` (re-exported), `scripts/export_crm_fixture.py`.
- **Core:** `security.py` (full matrix, `cs_manager`, scopes), `seed.py` (version 2, `cs_manager`, no pre-set links), `config.py` (`CRM_SERVICE_KEY`, `CRM_ASSERTION_PRIVATE_KEY`, `LOG_LEVEL`), `audit.py` (request id, more redacted names), `db.py` (`crm_users`, unique sparse `crm_user_id`, request-id index).
- **Web:** `app.py` (request-id middleware and access log, matching at sign-in, health check), `routes.py` (service layer, module pages), `deps.py`, templates `base`, `home`, `account_detail`, `accounts_list`, `_macros`, `admin`, `login`, `style.css`.
- **Tests:** `conftest.py`, `test_config.py`, `test_contracts.py`, `test_crm_client.py`, `test_security.py`, `test_seed_and_pages.py`.
- **Docs and config:** `README.md` (merged with main's product-doc links), `CLAUDE.md`, `RELEASE_NOTES.md` (0.2.0), `docs/DECISIONS.md` (CSP-D-015..021; CSP-D-014 superseded), `docs/DATA_MODEL.md`, `docs/INTEGRATION.md`, `docs/SECURITY.md`, `docs/TEST_PLAN.md`, `contracts/README.md` (status line only), `CONTRIBUTING.md`, PR template, `.env.example`, `pyproject.toml` (0.2.0), `ci.yml`.

The contract files (`contracts/crm-api/openapi.yaml`, `contracts/events/crm-change-event.schema.json`) and the Phase 1 documents are unchanged.

## 5. Database and schema changes

CSP database only:

- `users`: adds `crm_matched_at`, `last_login_at`; `crm_user_id` is now a unique sparse index and is written only by matching.
- `crm_users` (new): cached CRM user directory (`email`, `name`, `role`, `manager_id`, `active`), unique `email`. Planned for Phase 3 in the Phase 1 data model; built early (CSP-D-018).
- `audit_log`: adds `request_id` with an index.
- Seed version 2. A database seeded at version 1 is re-seeded on start; stored `crm_user_id` values are kept until the next sign-in re-checks them.

No CRM database or schema changes.

## 6. API and integration changes

- No CRM API calls are made yet: `CRM_MODE=http` is still a stub (guide Phase 3).
- The CRM client interface now matches the contract for the reads Phase 2 uses: meta, access grant, accounts, account, contacts, renewals, subscriptions, usage, users. Users is integration-only, as the contract says.
- Settings renamed: `CRM_SERVICE_TOKEN` → `CRM_SERVICE_KEY`; new `CRM_ASSERTION_PRIVATE_KEY` and `LOG_LEVEL`.
- CSP endpoints: `/healthz` now returns `{status, version, env, database{ok,kind}, crm{ok,mode}}` with 503 on database failure; new module pages `/products`, `/health`, `/intelligence`, `/revenue`, `/playbooks`, `/automation`, `/surveys`, `/reports`; every response carries `X-Request-Id`.

## 7. Tests executed

- `python -m ruff check src tests scripts`
- `python -m pytest` (128 tests)
- `python -m pip_audit -r requirements.txt`
- Build check (`create_app(load_settings())`), as in CI
- Production configuration check from the command line: dev sign-in, mock database and fake CRM are each refused
- Browser check on the local preview (port 8100):
  - Sam Patel (CSM): linked to `usr_csm1` at sign-in; dashboard shows his 6 customers; Customer 360 Overview, Contacts and Revenue tabs render CRM data.
  - Zoe Hart (Support): five modules in the navigation; ARR and billing show "Hidden by CRM"; `/playbooks` is refused with 403.
  - `/healthz` returns 200 with a request id.
  - Server log lines are JSON with request ids.
  - No browser console errors other than the expected 403.

## 8. Tests passed and failed

All passed: ruff clean, 128 of 128 tests, no known vulnerabilities, build check ok. Fake-CRM `git status` is clean.

## 9. Security and data-residency implications

- **Identity is tighter.** `crm_user_id` can only come from the verified email matching one active CRM user. The fake CRM also checks that the email matches the acting user, as the signed assertion will.
- **Hidden CRM records now return 404,** so the CSP no longer confirms that a record exists to someone who may not see it.
- **CRM-owned fields are read-only for every role.** The broad account write from CSP-D-014 is gone.
- **The CRM user directory is now stored in the CSP:** names, emails, roles and managers of synthetic CRM users. It holds no customer data and is refreshed at sign-in.
- **Logs keep to an allow-list of fields.** They carry no bodies, record content or secrets; the audit log also redacts key and assertion names.
- **Data residency:** no change. One synthetic development database; the per-region cells of OI-03 are a deployment concern for Phase 10. `data_region` is now carried on every account the CSP reads.

## 10. Cross-repository changes

None. Fake-CRM was not modified. The fixture export script imports Fake-CRM's seed code and runs it against an in-memory database; it only reads.

## 11. Outstanding issues and risks

- **Google sign-in has not been tried with real credentials.**
  - The callback is tested with a stubbed token exchange.
  - A live check needs a Google OAuth client for the CSP and a configured environment.
  - This is the one gate item that cannot be fully closed locally (see section 12).
- **No real MongoDB run.**
  - Tests and the preview use mongomock.
  - Validators and indexes have not been applied to a real server.
- **CS manager team scope** depends on CRM dependency C14. Until then, Erik Lund (`cs_manager`) sees only his CRM csm scope.
- **The CRM seed marks several contacts per account as primary.**
  - This is Fake-CRM seed behaviour, not a CSP bug.
  - It is worth a note for the Phase 3 CRM work.
- **PR #3 is still open.** Close it as superseded when this branch's PR opens. The merged branch `docs/phase-1-architecture-contracts` can be deleted.
- **A deprecation warning** comes from Starlette's test client and Authlib about `httpx`. It is harmless today; it should be revisited with Dependabot updates.

## 12. Acceptance criteria status

| Gate item | Status | Evidence |
|---|---|---|
| App starts in development | Met | Local preview; build check |
| Production configuration rejects unsafe defaults | Met | `test_config.py`; command-line check |
| Google sign-in works in a configured environment | **Partly met** | The callback runs end to end in tests, with only Google's token exchange stubbed (`test_logging_and_google.py`). It has not been tried against Google with real credentials. |
| Permissions are enforced | Met | `test_security.py`, navigation and module-page tests, browser check |
| Database connectivity works | Met (mock); real MongoDB not exercised | `/healthz` ping, 503 test |
| Seed data is synthetic | Met | `test_seed_and_pages.py` |
| CI runs tests, lint and dependency audit | Met locally | Same commands as `ci.yml`. CI itself runs when the PR opens. |
| No CRM application changes have occurred | Met | Fake-CRM working tree clean |

**STOP for review.** Phase 3 (CRM integration enablement) will not start until you approve.
