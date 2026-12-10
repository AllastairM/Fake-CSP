# Release notes

## 0.4.0: guide Phase 4, Customer 360 and data synchronization (unreleased)

**New**
- **Pages read the synced cache through each person's CRM access grant** (`GET /me/access`, contract 1.1.0 `object_scopes`): accounts, and each object on them (contacts, renewals, subscriptions, usage, support, onboarding), are shown only where the CRM allows; amounts only with the COMMERCIAL class. Grants are kept for at most 15 minutes, fail closed, and end at once on access-related CRM events.
- **Customers:** search by name or CRM id; filters for type, lifecycle, industry, region, data region, CRM health, CSM, CS team, hierarchy level and unassigned; sort by name, ARR or last update; paging.
- **Customer 360 from the cache:** overview, account hierarchy with parent and site navigation and a rollup over visible sites, contacts with CSP relationship context, products, revenue (renewals, contracts, ARR movements), support and usage summaries.
- **Data freshness:** every section says when its data was synced and flags data older than its target (15 minutes for accounts and contacts, 1 hour for commercial objects, 24 hours for usage and support). A stale account is read live from the CRM as the person; if the CRM is down the last synced copy is shown with a warning.
- **Activities and timeline:** log meetings, calls, emails and notes; one feed of CSP work and CRM milestones (assignments, lifecycle, renewals, subscriptions, contracts, ARR, onboarding, usage, support), filterable by kind, source and date.
- **CSM assignment management:** primary CSM, backup CSM and CS team per account, with history. While the CRM owns assignment, the CSP mirrors it every 15 minutes and reports differences; after cutover, CS leaders, CS Ops and team leads change it here (single, bulk, or apply to child sites) and the change is projected to the CRM. **CSM Assignments** page with ownership, workload, teams, differences and recent changes.
- **Products** page and product detail (subscriptions by visible account).
- CS teams (CSP-owned), seeded as Enterprise and Growth.

**Changed**
- Contract 1.1.0 (additive). The dashboard reads the cache and adds unassigned customers and renewals due in 90 days.
- The fake CRM counts a backup CSM as assigned, derives products and hierarchy edges from the fixture, and applies CSM projections to its accounts, as the CRM does.
- In fake mode with `SEED_ON_START`, startup fills the cache from the fixture and imports assignments. New setting `FAKE_CRM_CSP_OWNS`.

**Known limits**
- CRM emails, calls and meetings are not synced (open item OM-04); health, survey and playbook events join the timeline in their phases.
- In the CRM seed every CSM is also the account owner, and the CRM's CSM projection does not move `owner_id`, so a reassigned CSM keeps CRM access through ownership (Phase 4 report, section 11).

## 0.3.0: guide Phase 3, CRM integration enablement (unreleased)

**New**
- **Real CRM client** (`CRM_MODE=http`): service key and a fresh Ed25519-signed assertion on every request, request ids passed through, retries with backoff, and every response and write body checked against contract 1.0.0.
- **Change events:** `POST /integrations/crm/events` verifies the signature (with secret rotation), timestamp, size and schema, then stores the event in a durable inbox. A worker processes it once, with retries, a dead letter and an operator retry.
- **Batch sync and reconciliation:** checkpointed per object, resumable after failure, with run history and a drift alert above 1%.
- **CRM cache:** versioned copies of CRM records (integration scope, no restricted fields), not yet shown on pages.
- **Write-back outbox** for CSM assignment, health summary and CSQL expansion opportunities: versioned, idempotent, retried and audited.
- **Job scheduler:** in-process with `WORKER_ENABLED=true`, or `python -m csp.integration.worker`.
- **Integration health page** for CS leaders (read) and CS Ops (Run now, Retry).

**Changed**
- Contract 1.0.0 is final; Fake-CRM implements it and publishes the same files.
- New settings: `CRM_ASSERTION_KEY_ID`, `CRM_EVENT_SECRET_PREVIOUS`, `WORKER_ENABLED`. `CRM_ASSERTION_PRIVATE_KEY` accepts PEM or the base64url key printed by Fake-CRM's credentials script, and must be Ed25519.
- `cryptography`, `jsonschema` and `PyYAML` are runtime dependencies.

**Known limits**
- Pages still read the CRM live; the cache is filled but not shown until Phase 4.
- Nothing in the UI queues a write-back yet; the outbox is used by Phases 4 (assignment), 5 (health) and 7 (CSQL).
- The live tests against Fake-CRM run locally only; CI skips them.

## 0.2.0: guide Phase 2, application foundation

Reworks the 0.1.0 skeleton to match the approved Phase 1 architecture and contracts.

**New**
- **Navigation shell:** every PRD module (Dashboard, Customers, Products, Health Scores, Customer Intelligence, Revenue, Playbooks, Automation, Surveys, Reports, Administration). Each shows only to roles that may read it; modules not built yet are empty pages that name their guide phase.
- **Customer 360:** the ten PRD tabs. Overview, Contacts, Products and Revenue show CRM data; the rest are empty until their phase.
- **CRM user matching:** at every sign-in the verified email is matched to one active CRM user and stored as `crm_user_id`. Lost matches clear the link. The CRM user directory is cached for owner names.
- **Roles:** new `cs_manager` role and the full ROLE_MAPPING permission matrix, with record-level scopes (all, team, assigned).
- **Structured logging:** JSON log lines with a request id, also on every audit entry and the `X-Request-Id` header.
- **Health check:** `/healthz` reports database and CRM state and returns 503 when the database is down.
- **Service layer:** `csp/services/` holds page logic and the module registry.

**Changed**
- CRM calls take an `Acting` identity (user or integration context) in place of a bare user id. `CRM_SERVICE_TOKEN` is now `CRM_SERVICE_KEY`, plus `CRM_ASSERTION_PRIVATE_KEY`; the `X-Acting-User` header is gone (P1-AD-01).
- Records the CRM hides are now 404, not 403, as the contract requires.
- The fixture and fake client follow contract 1.0.0-draft: `version`, `data_region` and `redacted_fields` on records, contacts linked to accounts through `accounts[]`, CRM health as `crm_status` with `status` null until the cutover, usage as its own resource.
- CRM-owned account fields are read-only for every role (P1-AD-21 replaces CSP-D-014's account write).
- Seed users are no longer pre-linked to CRM users; the link comes from matching.
- Phases are numbered as in the implementation guide.

**Known limits**
- No live CRM connection; data is a synthetic fixture as of 2026-12-08. The CRM service API is guide Phase 3.
- In-memory database by default; it resets on restart.
- CS manager team scope needs CRM dependency C14; until then a cs_manager sees the CRM's csm scope.

## 0.1.0: skeleton (superseded by 0.2.0, never released)

**New**
- **App:** FastAPI app with server-rendered pages: Home, Accounts, the Account page, Settings & users, and Audit log.
- **Sign-in:**
  - Google OIDC, or development sign-in with seeded synthetic users.
  - Sessions have an idle timeout, and every form is CSRF-protected.
  - Login and logout are audited.
- **Roles:**
  - CSP roles and object permissions for CSP-owned data.
  - Admin is a separate flag.
  - Denials are audited.
- **CRM boundary** (`csp.crm_client`):
  - Every call is made as the signed-in user's CRM identity.
  - A fake client serves a synthetic fixture exported from the Fake-CRM seed, applying the CRM's read rules.
  - An HTTP client stub.
- **Account page:**
  - CRM summary, usage, renewals, contacts and subscriptions.
  - Placeholders for Health, Success plan, Playbooks and Timeline.
- **Draft contracts:**
  - The CRM service API (OpenAPI 3.1).
  - The CRM change-event schema.
  - The health write-back schema.
- **Repository tooling:**
  - Tooling: CI (ruff, pytest, pip-audit, build check), Dependabot, CODEOWNERS, PR and issue templates.
  - Docs: CONTRIBUTING, SECURITY, CLAUDE.md, and the docs in `docs/`.

**Known limits**
- No live CRM connection; data is a synthetic fixture as of 2026-12-08.
- In-memory database by default; it resets on restart.
- Health shown is the CRM's own score.
