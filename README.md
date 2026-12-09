# Fake-CSP

A Customer Success Platform that connects to [Fake-CRM](https://github.com/AllastairM/Fake-CRM). The CRM keeps the commercial record (accounts, contacts, contracts, renewals). The CSP will own customer health, success plans and playbooks, and write health back to the CRM.

**Status: phase 1 (skeleton).** You can sign in, browse the accounts the CRM lets you see, and open an account page. The CS features are placeholders until phase 4. CRM data comes from a synthetic fixture until the CRM service API exists (phase 2).

| Phase | What | State |
|---|---|---|
| 0 | Audit of Fake-CRM and repository strategy ([docs/phase-0](docs/phase-0/)) | Done |
| 1 | Skeleton: tooling, CI, config, sign-in, roles, seed, pages, draft contract | **This release** |
| 2 | CRM service API and change events, in Fake-CRM | Not started |
| 3 | Live CRM sync in the CSP | Not started |
| 4 | Health, success plans, playbooks, CSM cockpit, health write-back | Not started |
| 5 | Demo deploy of both apps with a persistent database | Not started |

## Product documentation

- [Product Requirements Document (PRD v1.0)](docs/PRD.md)
- [Claude Code Implementation Guide](docs/CLAUDE_CODE_IMPLEMENTATION_GUIDE.md)
- [Phase 0 Architecture Audit](docs/phase-0/)

The PRD defines product scope and requirements. The implementation guide defines the phased development sequence and acceptance gates.

> The phase table above follows the Phase 0 plan. The implementation guide numbers phases differently: this skeleton matches the guide's **Phase 2** (application foundation), and the guide's Phase 1 (architecture and data contracts, documents only) is not complete yet. See `docs/DECISIONS.md`.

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
| Sam Patel | CSM | Only Sam's accounts and their child sites |
| Elena Petrova | CS leader | Every account |
| Zoe Hart | Support | Every account, but ARR and billing hidden by the CRM |
| CSP Administrator | CS Ops, admin | Settings, users and audit log; no CRM data (not linked to a CRM user) |

## How it fits together

```
 Browser ──session──▶ Fake-CSP (FastAPI) ──▶ own MongoDB (users, audit; health etc. in phase 4)
                           │
                           │ csp.crm_client  (as the signed-in user's CRM identity)
                           ▼
       CRM_MODE=fake: synthetic fixture      CRM_MODE=http: Fake-CRM service API (phases 2-3)
```

- `src/csp/crm_client/` is the only code that touches CRM data. See [contracts/](contracts/).
- `src/csp/security.py` holds CSP roles and object permissions. The CRM decides which CRM records a user can see.
- `src/csp/web/` holds the routes, templates and static files.

## Checks

```powershell
.venv\Scripts\python -m ruff check src tests
.venv\Scripts\python -m pytest
.venv\Scripts\python -m pip_audit -r requirements.txt
```

CI runs the same checks on every pull request.

## Docs

- [docs/phase-0/](docs/phase-0/): the CRM audit and the approved strategy
- [docs/DECISIONS.md](docs/DECISIONS.md): technical decisions
- [docs/DATA_MODEL.md](docs/DATA_MODEL.md): CSP collections, now and planned
- [docs/SECURITY.md](docs/SECURITY.md): roles, the CRM boundary, audit, environments
- [docs/INTEGRATION.md](docs/INTEGRATION.md): how the CSP talks to the CRM
- [docs/TEST_PLAN.md](docs/TEST_PLAN.md): what the tests cover
- [contracts/](contracts/): the draft CRM API and event contracts
- [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), [RELEASE_NOTES.md](RELEASE_NOTES.md)

All data in this repository is synthetic.
