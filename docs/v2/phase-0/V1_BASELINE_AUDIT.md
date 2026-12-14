# V2 Phase 0: V1 baseline audit

| Field | Value |
|---|---|
| Phase | V2 Phase 0, V1 baseline audit and V2 design freeze ([V2 PRD §10](../PRD.md#10-proposed-delivery-sequence)) |
| Date | 2026-12-14 |
| Baseline | `main` at d560aad (V1 accepted under CSP-D-110, plus the V2 PRD and architecture drafts from PR #23) |
| Method | Read-only review of code, tests, CI, deployment templates and V1 documents. No code or data was changed |
| Related | [Collection inventory](V1_COLLECTION_INVENTORY.md), [migration plan](V1_TO_V2_MIGRATION_PLAN.md), [design freeze review](DESIGN_FREEZE_REVIEW.md), [Phase 0 report](PHASE_0_REPORT.md) |

## 1. What V1 is

Fake CSP V1 is a single-company Customer Success Platform beside Fake CRM. The project owner accepted it as
functionally complete on 2026-12-14 with the production criteria deferred (CSP-D-110). Every PRD §17 functional
criterion is met in development and covered by tests. It is **not** production-ready: see §6.

| Area | V1 state |
|---|---|
| Version | `pyproject.toml` 0.10.0 |
| Stack | Python 3.12, FastAPI/Starlette, Jinja2 server-rendered pages, MongoDB through PyMongo (mongomock when `MONGODB_URI` is unset), Authlib Google OIDC, pytest, ruff, pip-audit, cfn-lint |
| Size | About 25,000 lines in `src/` (of which 7,745 are the synthetic CRM fixture), 142 routes, 54 templates, 85 collections, 14 background jobs |
| Tests | 37 test files, 518 test functions, about 8,000 lines; CI runs lint, cfn-lint, the suite, pip-audit and a start-up check, plus a real-MongoDB job |
| Decisions | CSP-D-001 to CSP-D-110 in `docs/DECISIONS.md` |
| CRM contract | 1.3.0 (`contracts/crm-api/openapi.yaml`, `contracts/events/crm-change-event.schema.json`), implemented by Fake-CRM `main` (PR #13 merged) |
| Deployment | CloudFormation: a regional registry, one cell stack per region (`csp-cell.yaml`) and a us-east-1 uptime stack; Atlas described as Admin API bodies. Deployed only as a us-east-2 rehearsal (CSP-D-109) |

## 2. Architecture as built

```text
Browser ──► FastAPI app (one process per cell)
              ├─ SessionMiddleware (cookie "csp_session": uid, csrf, last_seen)
              ├─ web/*_routes.py  ── thin routes, call get_db() and request.app.state.crm
              ├─ services/*.py    ── business logic; every function takes `db: Database` as a parameter
              ├─ security.py      ── role × object matrix (8 roles + is_admin flag): can / require / in_scope
              ├─ access.py        ── CRM access grant (record scope, object scopes, field classes)
              ├─ crm_client/      ── CrmClient: `fake` (fixture) or `http` (service API, Ed25519 acting-user assertions)
              ├─ integration/     ── inbox, outbox, sync, cache, reconcile, monitoring, worker
              └─ residency.py     ── one cell region per process; drops other regions' CRM records
            Worker: same image, `python -m csp.integration.worker loop`, or a thread in the web process
            One MongoDB database per cell (85 collections)
```

Request path: session `uid` → `users` document → `CurrentUser` (role, `is_admin`, `crm_user_id`) → CRM access grant
(cached in `access_grants`) → `security.can/require/in_scope` → service call with the cell's database → audit.

CRM boundary: CRM data enters only through `csp.crm_client`, always with an acting identity (the signed-in user for
pages, the integration user for background work). The CSP writes back only through the three contract writes (CSM
assignment, health summary, expansion opportunity). Capability ownership moves from CRM to CSP by flags the CRM
publishes (`crm_ownership` in `meta`), following the six-step cutover in
`docs/phase-1/OWNERSHIP_AND_MIGRATION_PLAN.md` §4.

Residency: production is one cell per CRM data region (`us-east-1`, `eu-west-1`). A cell stores only its region's
CRM records, drops other regions' events after verifying them, refuses to start in the wrong AWS region, and checks
itself daily.

## 3. Behaviour that V2 must preserve

V2 PRD §5.7 retains every V1 capability. These are the behaviours most likely to break in a tenancy refactor, each
pinned by existing tests (readiness report §12 lists them):

1. **CRM decides visibility.** Record scope, object scopes and field classes come from the CRM grant for the acting
   user; a shared saved view runs with the viewer's access, not the author's.
2. **CRM-owned fields are read-only** for every role (P1-AD-21), and the CSP writes only the three contract writes.
3. **Idempotency.** Outbox `(kind, idempotency_key)`, automation-run and playbook `dedupe_key`, `source_key` on tasks
   and survey sends, unique `crm_opportunity_id` on CSQLs. A CSQL creates exactly one CRM opportunity.
4. **Immutable versions.** Health model, playbook, automation and survey versions are immutable; scores keep the model
   version, responses keep the survey version, history is appended and never rewritten.
5. **Revenue rules.** Closed periods never change; late corrections carry forward once; GRR/NRR follow
   `docs/phase-10/REPORTING_RULES.md`.
6. **Durable work.** Delays, steps and queues survive restarts (`work_items`, leases in `jobs` and the queues).
7. **Survey privacy.** Anonymous modes are explicit; fully anonymous responses carry no account (CSP-D-093).
8. **AI policy.** Only the built-in local provider exists (CSP-D-052); processing needs the switch, region and
   approval gates (CSP-D-054); contacts and raw commercial values never reach the AI.
9. **Audit.** Denials, exports, configuration changes and integration events are audited with restricted values
   redacted.
10. **Page security.** Every private page needs sign-in, every POST needs a CSRF token, the Content-Security-Policy
    forbids inline script and style, and status never relies on colour alone.

## 4. Tenancy readiness

### 4.1 What already helps

- **Services take the database as a parameter.** No module under `services/` calls `get_db()`. All 130 `get_db()`
  calls are in `web/` and `db.py`. The seam the V2 architecture §18 asks for (inject the database rather than read a
  global) already exists below the route layer.
- **IDs are opaque.** CSP ids are `prefix_` plus 12 random hex characters (`db.new_id`); nothing depends on names or
  emails as keys.
- **The CRM boundary is already an adapter.** `CrmClient` has two implementations behind one interface, validates
  every response and write body against the contract, and signs per-user assertions. A per-tenant connection is a
  change of construction, not of shape.
- **Configuration is already versioned** for health models, playbooks, automations and surveys (draft, publish,
  immutable version), which is the starting point for Configuration Studio (V2 Phase 3).
- **Background work is already durable and leased**, so binding a tenant to each job record is additive.

### 4.2 What is process-global and blocks tenancy

| # | Global state | Where | Effect in V2 |
|---|---|---|---|
| G1 | One database handle | `csp.db._client`, `_db`, `get_db()`; 130 call sites in `web/`; tests set `csp_db._db` directly in 6 files | Must become a request-scoped, tenant-validated handle (architecture §5.4, §6). Test fixtures need the same change |
| G2 | One CRM client | `app.state.crm`, built once in `create_app` (29 uses) | Must become a per-tenant connection from a registry of CRM connections |
| G3 | CRM secrets in process settings | `CRM_BASE_URL`, `CRM_SERVICE_KEY`, `CRM_ASSERTION_PRIVATE_KEY`, `CRM_ASSERTION_KEY_ID`, `CRM_EVENT_SECRET(_PREVIOUS)` in `config.Settings` | Per-tenant secret references in a secrets manager (architecture §10) |
| G4 | One residency cell | `residency._cell` set from `CSP_CELL_REGION` | Region becomes part of the tenant-region route, or stays per process if cells stay regional (D-01) |
| G5 | One survey mail sender and base URL | `survey_mail._STATE` | Sender identity and link host per tenant, or a platform sender with tenant branding (D-09) |
| G6 | One job table and worker | `worker.JOBS` over `db.jobs`; `start_background(db, crm)` binds one database and client | One schedule per tenant-region database; jobs carry the tenant (inventory §4) |
| G7 | Session holds only `uid` | `web/deps.current_user`, `app.py` sign-in | Session needs the active tenant, re-validated on every request; switching clears tenant state (architecture §4.3) |
| G8 | Schema set-up at connect | `ensure_schema` runs once for the one database; `_integration_indexes` mutates the module-level `INDEXES` | Run per tenant database at provisioning and through a versioned migration runner |
| G9 | Start-up seeding | `create_app` seeds and bootstraps the fake CRM cache into the one database | Development-only fixture tenant; never in production (architecture §5.4: no default tenant) |
| G10 | One role matrix | `security._MATRIX` (8 roles) | Fine as a platform-wide matrix; tenant roles must map onto it. Platform roles are new and separate |

### 4.3 Entry points that have no signed-in user

These must resolve a tenant without a session, from something trustworthy:

| Endpoint | V1 resolution | V2 need |
|---|---|---|
| `POST /integrations/crm/events` | One HMAC secret for the one CRM | A per-connection endpoint or key id, so the signature is checked with that tenant's secret **before** anything is stored (architecture §7) |
| `GET/POST /s/{token}`, `POST /s/{token}/dismiss` | SHA-256 of the token in `survey_tokens` | Route the token to a tenant-region database. Links already emailed by V1 must keep working (migration plan §6) |
| `POST /api/inapp/v1/survey` | `X-CSP-App` app id and Ed25519 signature against `survey_apps` | App id → tenant route, then the same signature check |
| `GET /healthz`, `GET /readyz` | Process and one database | Platform health; readiness must not leak tenant names |
| `GET /demo/customer-app` | Development sample app | Development fixture tenant only |

### 4.4 Identity and roles

- A V1 user is a `users` document: unique email, CSP role (one of 8, suggested from the CRM role but set in the CSP),
  `is_admin` flag, and `crm_user_id` matched by verified email at every sign-in.
- V2 splits this: global login identity (control plane), tenant membership with tenant role, and the tenant-specific
  CRM identity link (tenant database). The same email can map to different CRM users in different tenants' CRMs.
- V1 `is_admin` is a CSP system administrator inside the one company. For the first tenant it maps to **tenant
  administrator**, not to platform operations. Platform roles are new (V2 PRD §3).
- Only `AUTH_MODE=dev` has run; Google sign-in has not been verified against Google (deferred, CSP-D-110).

### 4.5 Schema and migration tooling

V1 has none beyond idempotent index creation. There is no schema version in any database, no migration runner and no
record of which shape a document has. V1 evolved shapes in place with read defaults. Two `$jsonSchema` validators
exist. V2 needs a versioned, resumable migration runner before it creates its first tenant (migration plan §3).

## 5. Quality baseline at the start of V2

| Check | Result on 2026-12-14 |
|---|---|
| `ruff check src tests scripts` | All checks passed |
| `pip_audit -r requirements.txt` | No known vulnerabilities |
| `pytest` (full suite, local) | 705 passed, 13 skipped (real MongoDB not set), 0 failed; 2 deprecation warnings (httpx → httpx2) |
| CI | Runs on Python 3.12 with a real-MongoDB job. Not checked for this audit: the GitHub CLI is not signed in on this machine |

Observations:

- **Local interpreter drift.** The local `.venv` runs Python 3.14.7; CI and the Docker image use 3.12. Local results
  are a good signal but not the target interpreter. V2 work should create a 3.12 venv or rely on CI as the gate.
- **The suite is slow.** CI allows 25 minutes for about 12 minutes of tests; locally the full suite took 16 minutes. Running the regression suite against
  more than one tenant database (a V2 release gate) will multiply that; Phase 1 should plan a tenant-parametrised
  subset rather than repeat everything.
- **Docker is not installed locally**; images were built on EC2 for the rehearsal (CSP-D-109).

## 6. Deferred V1 production items

CSP-D-110 closed V1 with these **unverified**. V2 PRD §9 and §13 forbid presenting them as done, and V2 must verify
the controls it relies on itself. Source: `docs/phase-10/RELEASE_READINESS_REPORT.md` §11 and §12B.

| Item | V1 state | Why it matters to V2 |
|---|---|---|
| Residency across two AWS regions | Cell enforcement tested locally; only the us-east-1 cell rehearsed, in us-east-2 | V2's tenant-region databases rest on the same two regions |
| Atlas: PrivateLink, customer-managed key, backups, point-in-time restore | Described in `deploy/atlas`, not provisioned | V2 needs per-tenant restore (architecture §14) on top of this |
| RPO 1 h / RTO 2 h | Not measured; dump restore projected to miss RTO above about 44 GB | V2 PRD §2 says not to invent SaaS objectives; they are open decision 7 |
| Google sign-in | Never run against Google | V2 adds a global identity provider (architecture §20.5) |
| Real CRM over https | Only the in-process fake and the local live-CRM test | V2 adds one CRM connection per tenant |
| Uptime stack, alarm drills and alarm emails | Linted, not fired | V2 adds per-tenant monitoring dimensions |
| Load test | No approved tool; single-user timings only | Database-per-tenant scale is a V2 risk (architecture §17) |
| Retention and deletion policy | Open (DECISIONS open items) | V2 tenant deletion depends on it (PRD §12.6) |
| Cross-region aggregates | Not designed | Tenant-wide dashboards across US and EU (D-11) |
| Region filter on CRM sync | Not in the contract | Becomes important when one CRM serves a tenant's two regions (D-10) |

**Environment constraint.** The AWS project available to this work can create regional resources only in
us-east-2, and CodeBuild has no concurrency quota. Nothing in V2 that needs eu-west-1 (the Ireland partition) can be
verified there; local multi-database tests can stand in for logic, not for the regional controls.

## 7. Other open items carried from V1

- OI-06: no external AI provider approved; V2 Prompt Studio keeps the local provider as fallback (PRD §5.5).
- No email provider approved; survey email stays in the outbox (CSP-D-092).
- No approved in-app survey application yet (CSP-D-094).
- CRM dependency C14: a `cs_manager` sees only their own CRM scope in the fake client and the CRM seed.
- Intelligence runs and insights, health history and the audit log have no retention rule.
