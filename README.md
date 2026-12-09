# Fake-CSP

A standalone Customer Success Platform integrated with [Fake-CRM](https://github.com/AllastairM/Fake-CRM). The CRM keeps the commercial record (accounts, contacts, contracts, subscriptions, renewals). The CSP will own customer health, intelligence, success plans, playbooks and surveys, and write a health summary back to the CRM.

**Status: guide Phase 2, application foundation (awaiting review).** You can sign in, see the navigation for every PRD module, browse the customers the CRM lets you see, and open Customer 360. The CS modules are empty pages until their phases. CRM data comes from a synthetic fixture until the CRM service API exists (Phase 3).

| Guide phase | What | State |
|---|---|---|
| 0 | Architecture audit of Fake-CRM ([docs/phase-0](docs/phase-0/)) | Done |
| 1 | Architecture and data contracts ([docs/phase-1](docs/phase-1/), [contracts](contracts/)) | Done |
| 2 | CSP application foundation | **Awaiting review** |
| 3 | CRM integration enablement (service API and events, in Fake-CRM) | Not started |
| 4 | Customer 360 and data synchronization | Not started |
| 5 | Configurable health scoring | Not started |
| 6 | Customer intelligence | Not started |
| 7 | Revenue, renewals and expansion | Not started |
| 8 | Playbooks, success plans and automation | Not started |
| 9 | Surveys and customer feedback | Not started |
| 10 | Reporting and production readiness | Not started |

## Product documentation

- [Product Requirements Document (PRD v1.0)](docs/PRD.md)
- [Claude Code Implementation Guide](docs/CLAUDE_CODE_IMPLEMENTATION_GUIDE.md)
- [Phase 0 Architecture Audit](docs/phase-0/)
- [Phase 1 Architecture and Data Contracts](docs/phase-1/) (start with [PHASE_1_ACCEPTANCE.md](docs/phase-1/PHASE_1_ACCEPTANCE.md))
- [Integration contracts](contracts/)
- [Phase 2 completion report](docs/phase-2/PHASE_2_COMPLETION_REPORT.md)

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

Good users to try:

| User | CSP role | What you see |
|---|---|---|
| Sam Patel | CSM | Only Sam's customers and their child sites |
| Erik Lund | CS manager | Erik's own customers (team scope arrives with CRM dependency C14) |
| Elena Petrova | CS leader | Every customer |
| Zoe Hart | Support | Every customer, but ARR and billing hidden by the CRM |
| CSP Administrator | CS Ops, admin | Settings, users and audit log; no CRM data (no CRM user has this email) |

## How it fits together

```
 Browser ──session──▶ Fake-CSP (FastAPI) ──▶ own MongoDB (users, audit, CRM user directory; more per phase)
                           │
                           │ csp.crm_client  (as the signed-in user: service key + signed assertion)
                           ▼
       CRM_MODE=fake: synthetic fixture      CRM_MODE=http: Fake-CRM service API (Phase 3)
```

- `src/csp/crm_client/` is the only code that touches CRM data. See [contracts/](contracts/).
- `src/csp/identity.py` links each CSP user to a CRM user by verified email at sign-in.
- `src/csp/security.py` holds CSP roles and the permission matrix from [ROLE_MAPPING.md](docs/phase-1/ROLE_MAPPING.md). The CRM decides which CRM records a user can see.
- `src/csp/services/` holds page logic and the module registry; `src/csp/web/` holds routes, templates and static files.
- `src/csp/log.py` writes JSON log lines carrying the request id, which also goes on every audit entry and the `X-Request-Id` response header.

## Checks

```powershell
.venv\Scripts\python -m ruff check src tests scripts
.venv\Scripts\python -m pytest
.venv\Scripts\python -m pip_audit -r requirements.txt
```

CI runs the same checks on every pull request.

## Docs

- [docs/phase-1/](docs/phase-1/): architecture decisions, data model, contracts, security, ownership and role mapping
- [docs/DECISIONS.md](docs/DECISIONS.md): implementation decisions
- [docs/DATA_MODEL.md](docs/DATA_MODEL.md): CSP collections built so far
- [docs/SECURITY.md](docs/SECURITY.md): roles, the CRM boundary, audit, environments
- [docs/INTEGRATION.md](docs/INTEGRATION.md): how the CSP talks to the CRM today
- [docs/TEST_PLAN.md](docs/TEST_PLAN.md): what the tests cover
