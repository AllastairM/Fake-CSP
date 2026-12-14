# Fake-CSP

A standalone Customer Success Platform integrated with [Fake-CRM](https://github.com/AllastairM/Fake-CRM). The CRM keeps the commercial record (accounts, contacts, contracts, subscriptions, renewals). The CSP will own customer health, intelligence, success plans, playbooks and surveys, and write a health summary back to the CRM.

**Status: all guide phases (0 to 10) are built. The project owner accepted the build as finished on 2026-12-14, with Phase 10's production criteria deferred and still unverified (CSP-D-110): it is not ready for production.** Pages read the CSP's synced copy of CRM data through each person's CRM access grant, so everyone sees exactly what the CRM lets them see. You can search and filter customers, open Customer 360 (overview, hierarchy and sites, contacts with CSP relationship context, products, revenue, and a filterable timeline with CS activities), see how fresh each piece of data is, and manage CSM assignments: mirrored from the CRM until cutover, then owned and edited in the CSP and projected back to the CRM. **Health Scores** calculates each customer's health from configurable, versioned models (categories, weights, rules, missing-data handling, segment assignment), keeps the history, explains every score, raises alerts, and, once the CRM hands health over, sends the CRM a read-only summary. **Customer Intelligence** puts verified facts (with source and time) beside clearly labelled, source-cited AI interpretation: an account summary, sentiment per note, topics and concerns, renewal and expansion signals and recommended next actions, which people can rate and correct. The AI service is an interface with one built-in provider that runs inside the CSP; no external AI service is connected. With `CRM_MODE=http` the CSP talks to Fake-CRM's service API (sync, signed change events, write-backs); CS Ops and CS leaders see it on **Integration health**. **Revenue** reports ARR, GRR and NRR by month, quarter and year from the CRM's ARR movements, with closed periods that never change, late corrections flagged in the next open period, and figures by segment, CSM and account. **Renewals** adds a CS assessment to each CRM renewal and a dashboard of renewal risk; **Expansion** shows expansion signals and CSQLs, which create exactly one CRM Expansion opportunity each. Later phases added playbooks, success plans and automation (Phase 8), surveys and customer feedback (Phase 9), and reports, saved views, exports, monitoring and the AWS deployment configuration (Phase 10).

| Guide phase | What | State |
|---|---|---|
| 0 | Architecture audit of Fake-CRM ([docs/phase-0](docs/phase-0/)) | Done |
| 1 | Architecture and data contracts ([docs/phase-1](docs/phase-1/), [contracts](contracts/)) | Done |
| 2 | CSP application foundation | Done |
| 3 | CRM integration enablement (service API and events, in Fake-CRM) | Done |
| 4 | Customer 360 and data synchronization | Done |
| 5 | Configurable health scoring | Done |
| 6 | Customer intelligence | Done |
| 7 | Revenue, renewals and expansion | Done |
| 8 | Playbooks, success plans and automation | Done |
| 9 | Surveys and customer feedback ([docs/phase-9](docs/phase-9/)) | Done |
| 10 | Reporting and production readiness ([docs/phase-10](docs/phase-10/), [deploy](deploy/)) | Done, production criteria deferred (CSP-D-110): see the [release readiness report](docs/phase-10/RELEASE_READINESS_REPORT.md) |

## Product documentation

- [Product Requirements Document (PRD v1.0)](docs/PRD.md)
- [Claude Code Implementation Guide](docs/CLAUDE_CODE_IMPLEMENTATION_GUIDE.md)
- [Phase 0 Architecture Audit](docs/phase-0/)
- [Phase 1 Architecture and Data Contracts](docs/phase-1/) (start with [PHASE_1_ACCEPTANCE.md](docs/phase-1/PHASE_1_ACCEPTANCE.md))
- [Integration contracts](contracts/)
- [Phase 2 completion report](docs/phase-2/PHASE_2_COMPLETION_REPORT.md)
- [Phase 3 completion report](docs/phase-3/PHASE_3_COMPLETION_REPORT.md)
- [Phase 4 completion report](docs/phase-4/PHASE_4_COMPLETION_REPORT.md)
- [Phase 10 release readiness report](docs/phase-10/RELEASE_READINESS_REPORT.md)

The PRD defines product scope and requirements. The implementation guide defines the phased development sequence and acceptance gates.

## Run it locally

Requires Python 3.12 or later.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m uvicorn --factory csp.web.app:get_app --app-dir src --port 8100
```

Open http://localhost:8100. Port 8100 lets it run next to Fake-CRM on 8000. With no `.env` the app uses:

- an in-memory database, which resets on restart
- development sign-in, where you pick any seeded synthetic user
- the fake CRM client

### Against a local Fake-CRM

Generate a matching credential set from the Fake-CRM checkout and put each block in that repository's git-ignored `.env`:

```powershell
cd ..\Fake-CRM
.venv\Scripts\python scripts\make_csp_credentials.py --csp-url http://127.0.0.1:8100
```

Start Fake-CRM on port 8000. Then start this app with `WORKER_ENABLED=true` added to its `.env`, so it syncs, processes events and delivers write-backs in the same process. Sign in as Tessa Wright (CS Ops) and open **Integration health**.

Good users to try:

| User | CSP role | What you see |
|---|---|---|
| Sam Patel | CSM | Only Sam's customers and their child sites |
| Erik Lund | CS manager | His team's customers (CRM dependency C14, live with `CRM_MODE=http`; the fixture still shows his own) |
| Elena Petrova | CS leader | Every customer |
| Zoe Hart | Support | Every customer, but ARR and billing hidden by the CRM |
| Tessa Wright | CS Ops | Integration health, with Run now and Retry; edits and publishes health models and alert rules |
| CSP Administrator | CS Ops, admin | Settings, users and audit log; no CRM data (no CRM user has this email) |

## How it fits together

```
 Browser ──session──▶ Fake-CSP (FastAPI) ──▶ own MongoDB (users, audit, CRM cache, inbox, outbox, jobs)
                         │      ▲
   service key + signed  │      │ signed change events (POST /integrations/crm/events)
   assertion per request │      │
                         ▼      │
       CRM_MODE=http: Fake-CRM /api/service/v1      CRM_MODE=fake: synthetic fixture
```

- `src/csp/crm_client/` is the only code that talks to the CRM: the HTTP client signs every request and validates every response against [contracts/](contracts/).
- `src/csp/integration/` holds the event receiver, inbox, sync, reconciliation, write-back outbox, cache and job worker. See [docs/INTEGRATION.md](docs/INTEGRATION.md).
- `src/csp/identity.py` links each CSP user to a CRM user by verified email at sign-in (and for everyone before an assignment import).
- `src/csp/access.py` holds each person's CRM access grant (`GET /me/access`): which accounts, which objects on them, and whether amounts may be shown. Every page that shows cached CRM data, or CSP data attached to an account, goes through it.
- `src/csp/services/customers.py`, `assignments.py`, `engagement.py` and `timeline.py` are the Phase 4 services: search, Customer 360, hierarchy, freshness, CSM assignment, relationship context, activities and the timeline.
- `src/csp/security.py` holds CSP roles and the permission matrix from [ROLE_MAPPING.md](docs/phase-1/ROLE_MAPPING.md). The CRM decides which CRM records a user can see.
- `src/csp/services/` holds page logic and the module registry; `src/csp/web/` holds routes, templates and static files.
- `src/csp/log.py` writes JSON log lines carrying the request id, which also goes on every audit entry and the `X-Request-Id` response header.
- `src/csp/services/reports.py`, `saved_views.py` and `exporting.py` are the Phase 10 dashboard, reports, saved views and export ([REPORTING_RULES.md](docs/phase-10/REPORTING_RULES.md)). `src/csp/residency.py` keeps a regional cell to its own data, and `src/csp/integration/monitoring.py` feeds `/readyz` and the alarms.
- `deploy/` holds the production configuration: a `Dockerfile`, AWS CloudFormation for each regional cell (us-east-1 and eu-west-1), and the MongoDB Atlas cluster specs. It has not been deployed yet ([RUNBOOK.md](docs/phase-10/RUNBOOK.md)).

## Checks

```powershell
.venv\Scripts\python -m ruff check src tests scripts
.venv\Scripts\python -m pytest
.venv\Scripts\python -m pip_audit -r requirements.txt
.venv\Scripts\cfn-lint deploy\cloudformation\*.yaml
```

CI runs the same checks on every pull request, plus the real-MongoDB and performance tests against a MongoDB service. To run those locally, start a MongoDB server and set `CSP_TEST_MONGODB_URI=mongodb://localhost:27017`. The backup and restore drill is `scripts/backup_drill.py` ([BACKUP_AND_RECOVERY.md](docs/phase-10/BACKUP_AND_RECOVERY.md)).

## Docs

- [docs/phase-1/](docs/phase-1/): architecture decisions, data model, contracts, security, ownership and role mapping
- [docs/DECISIONS.md](docs/DECISIONS.md): implementation decisions
- [docs/DATA_MODEL.md](docs/DATA_MODEL.md): CSP collections built so far
- [docs/SECURITY.md](docs/SECURITY.md): roles, the CRM boundary, audit, environments
- [docs/INTEGRATION.md](docs/INTEGRATION.md): CRM client, events, sync, write-backs, jobs and the Integration health page
- [docs/TEST_PLAN.md](docs/TEST_PLAN.md): what the tests cover
- [docs/phase-10/](docs/phase-10/): reporting rules, data residency, monitoring, backup and recovery, performance, the operations runbook and the release readiness report
