# CLAUDE.md

Guidance for Claude Code (and other contributors) working in this repository.

## Source of truth
- **V2 is in progress.** [docs/v2/IMPLEMENTATION_GUIDE.md](docs/v2/IMPLEMENTATION_GUIDE.md) sets the V2 phases and acceptance gates; [docs/v2/PRD.md](docs/v2/PRD.md) and [docs/v2/TECHNICAL_ARCHITECTURE.md](docs/v2/TECHNICAL_ARCHITECTURE.md) set scope and design; [docs/v2/phase-0/](docs/v2/phase-0/) holds the V1 baseline audit, collection inventory and migration plan. Work one phase at a time, only when asked, and stop at each gate with the guide's completion report.
- The [PRD change addendum of 2026-12-21](docs/changes/2026-12-21-approved-prd-change-addendum.md) is approved; its open questions are settled in CSP-D-169 to CSP-D-180 and it is built in V2 Phases 9 to 11. Where it conflicts with earlier role mappings or survey permissions, it wins.
- V1 (closed under CSP-D-110): [docs/CLAUDE_CODE_IMPLEMENTATION_GUIDE.md](docs/CLAUDE_CODE_IMPLEMENTATION_GUIDE.md) and [docs/PRD.md](docs/PRD.md) record how V1 was built and the behaviour V2 must preserve. Their rules still apply to V2 unless the V2 guide says otherwise.
- [docs/phase-1/](docs/phase-1/) holds the approved architecture, data model, contracts, security boundaries, ownership plan and role mapping. Follow it; record any deviation as a decision.
- Technical choices live in [docs/DECISIONS.md](docs/DECISIONS.md). Add an entry when you make a new one.
- The contract with Fake-CRM lives in [contracts/](contracts/). Change it only through a PR, and say in the PR whether the CRM side exists yet.

## Hard rules
- Never push to `main`. Work on a short-lived `feature/*` or `fix/*` branch and open a pull request. Commit or push only when asked.
- Synthetic data only. Never add PHI, real customer or employee data, exports, production logs or secrets to code, fixtures, tests, issues, PRs or commit messages. Seed data uses `example.com` / `.example` domains and `synthetic: true`.
- Never commit `.env` or credentials. Configuration goes through environment variables (see `.env.example`).
- **CRM data comes only through `csp.crm_client`**, always with an `Acting` identity: the signed-in user (matched by verified email in `csp.identity`) for pages, the integration user only for background work. Never connect to the CRM's database, never widen what the CRM returns, and never store restricted CRM fields (PHI, support content, engineering notes, call content, quota).
- The CRM owns accounts, contacts, opportunities, contracts, subscriptions and renewals; their CRM fields are read-only here for every role (P1-AD-21). The CSP owns CSM assignment, health, intelligence, success plans, playbooks, tasks and surveys, and writes back only through the four contract writes (CSM assignment, health summary, expansion opportunity, survey result projection).
- Every access-controlled action goes through `csp.security` (`can`, `require`, and `in_scope` for team or assigned writes). The matrix there is ROLE_MAPPING section 6; change both together. Admin is the `is_admin` flag, not a role.
- Do not change Fake-CRM from this repo. CRM changes are separate Fake-CRM PRs (guide Phase 3).

## Commands
```powershell
.venv\Scripts\python -m uvicorn --factory csp.web.app:get_app --app-dir src --port 8100   # run (mock DB, seed, fake CRM)
.venv\Scripts\python -m pytest                                                           # tests incl. contract tests
$env:CSP_TEST_VIA_MIGRATION="1"; .venv\Scripts\python -m pytest                          # the same, every tenant migrated from V1
.venv\Scripts\python -m csp.migration status                                            # V1-to-V2 migration (check|copy|reconcile|switch|rollback)
.venv\Scripts\python -m ruff check src tests scripts                                     # lint
.venv\Scripts\python -m pip_audit -r requirements.txt                                    # dependency audit
```

## Conventions
- Same stack and habits as Fake-CRM: FastAPI, server-rendered Jinja, MongoDB/mongomock, pytest, ruff. Page logic goes in `csp/services/`; routes stay thin.
- V2 tenancy (`csp/tenancy/`): routes reach the database and CRM only through `tdb(request)` and `tcrm(request)` (the validated tenant context); background work and public paths go through `Platform.context_for_background`. There is no global database or CRM client. Any change to stored shapes gets a step in `csp/db/migrations/`.
- Configurable modules use the shared lifecycle in `csp/config_studio/` (draft, validate, test, publish, activate, roll back, packages): register a `ConfigType`, read settings through `lifecycle.active`, and change configuration only in the tenant's home region; published versions reach other regions through `fanout`, never by direct writes.
- Dashboards (V2 Phase 4) show metrics from `csp/services/metrics.py` only: add a figure there, calling V1's own report code, and list it in `docs/v2/phase-4/METRIC_CATALOG.md`. Every widget runs as the person viewing it (`metrics.Run` with their grant), never as the dashboard's owner. Data crosses regions only as the aggregate-only documents of `services/region_aggregates.py`.
- AI requests (V2 Phase 5) go through `services/prompts.run`, never straight to a provider: each capability's published prompt (`prompt_<capability>` on the lifecycle) chooses sources from the approved catalog, the platform's rules stay first and source text stays data. Don't store or log a composed prompt; a new source or class goes in the catalog and `ai.provider_classes`, with a decision.
- Surveys (V2 Phase 6) keep V1's immutable `survey_versions`: change surveys and the question library only in the home region (`surveys.require_home`); `fanout.deliver_surveys` copies versions to other regions, insert-only. A new send path checks `survey_logic.ineligible` and has a source key, and hidden-level responses keep no time beyond the day and appear only in groups of at least `survey_analytics.MIN_GROUP`.
- Health models (V2 Phase 7) keep V1's immutable `health_model_versions`: change them only in the home region (`health_models.require_home`); scope, priority and default are part of the draft; publishing goes through a simulation (`health_simulation`), rollback publishes an earlier version again, and `fanout.deliver_health` copies versions to other regions, insert-only. Rules are data checked by `health_engine.validate`; a new input goes in `health_signals.SIGNALS` with its source, with a decision. Never rewrite a published version or a stored score.
- Tenant integrations (V2 Phase 8) live in each region's `integrations` collection and are managed only through `services/integrations` (admin-only `tenant_integrations`). Credentials go to the secret store with `tenancy.secrets.put` and are read only with `resolve(ref, tenant_id)` for one connection; never store, show, log, audit or export a value. Survey email picks its sender with `survey_mail.sender_for` (a failure raises `DeliveryFailed` and the message waits; never fall back to another sender). A tenant engine is a provider reached only through `prompts.run`, external, at most `ai.EXTERNAL_CLASSES`. Every adapter takes an injectable transport, and tests never send a real request.
- Survey results reach the CRM (V2 Phase 10) only through `services/survey_projection`, which queues outbox kinds `survey` and `survey_result` with a per-record version and sends a record again only when its projection changes. A hidden respondent's result never carries a contact, an invitation or a time and goes only after its day; fully anonymous responses are never sent; headers go from the home region only. Never write survey data to the CRM any other way.
- Data management (V2 Phase 11) for tasks, activities, success plans and survey preferences goes through `services/data_management` (and `data_imports` for CSV), from pages, the API and imports alike: validation, permissions, `external_id`, duplicate checks, `version` and audited history with its `source`. Every change to one of these records increments `version`. Records are archived and restored, never deleted (CSP-D-193); working lists, reports and inputs leave archived ones out. API keys are issued only through `services/api_keys` (admin-only `api_keys`); a key's tenant comes from its control-plane record, its digest is in the secret store, its identity has only its scopes, and every call it makes is audited. Prospects and partners are never stored, and former customers are never scored, assigned or put in a portfolio (CSP-D-180, CSP-D-195).
- Log through `csp.log.get_logger` with allow-listed `extra` fields only; never log bodies, record content or secrets.
- Templates: the Content-Security-Policy forbids inline scripts and styles, so behaviour goes in `static/app.js` and styling in `static/style.css`. Every POST form includes `{{ csrf_input() }}`, and macros are imported `with context`.
- Status is never shown by colour alone: badges carry an icon and a word.
- IDs are prefixed strings from `csp.db.new_id`. Timestamps are UTC.
- Add or update tests with every behaviour change, including authorization tests for access control and contract tests for anything that crosses the CRM boundary.
