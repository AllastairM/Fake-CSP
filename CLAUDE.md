# CLAUDE.md

Guidance for Claude Code (and other contributors) working in this repository.

## Source of truth
- [docs/CLAUDE_CODE_IMPLEMENTATION_GUIDE.md](docs/CLAUDE_CODE_IMPLEMENTATION_GUIDE.md) sets the phases and acceptance gates; [docs/PRD.md](docs/PRD.md) sets product scope. Work one phase at a time, only when asked, and stop at each gate with the guide's completion report.
- [docs/phase-1/](docs/phase-1/) holds the approved architecture, data model, contracts, security boundaries, ownership plan and role mapping. Follow it; record any deviation as a decision.
- Technical choices live in [docs/DECISIONS.md](docs/DECISIONS.md). Add an entry when you make a new one.
- The contract with Fake-CRM lives in [contracts/](contracts/). Change it only through a PR, and say in the PR whether the CRM side exists yet.

## Hard rules
- Never push to `main`. Work on a short-lived `feature/*` or `fix/*` branch and open a pull request. Commit or push only when asked.
- Synthetic data only. Never add PHI, real customer or employee data, exports, production logs or secrets to code, fixtures, tests, issues, PRs or commit messages. Seed data uses `example.com` / `.example` domains and `synthetic: true`.
- Never commit `.env` or credentials. Configuration goes through environment variables (see `.env.example`).
- **CRM data comes only through `csp.crm_client`**, always with an `Acting` identity: the signed-in user (matched by verified email in `csp.identity`) for pages, the integration user only for background work. Never connect to the CRM's database, never widen what the CRM returns, and never store restricted CRM fields (PHI, support content, engineering notes, call content, quota).
- The CRM owns accounts, contacts, opportunities, contracts, subscriptions and renewals; their CRM fields are read-only here for every role (P1-AD-21). The CSP owns CSM assignment, health, intelligence, success plans, playbooks, tasks and surveys, and writes back only through the three contract writes (CSM assignment, health summary, expansion opportunity).
- Every access-controlled action goes through `csp.security` (`can`, `require`, and `in_scope` for team or assigned writes). The matrix there is ROLE_MAPPING section 6; change both together. Admin is the `is_admin` flag, not a role.
- Do not change Fake-CRM from this repo. CRM changes are separate Fake-CRM PRs (guide Phase 3).

## Commands
```powershell
.venv\Scripts\python -m uvicorn --factory csp.web.app:get_app --app-dir src --port 8100   # run (mock DB, seed, fake CRM)
.venv\Scripts\python -m pytest                                                           # tests incl. contract tests
.venv\Scripts\python -m ruff check src tests scripts                                     # lint
.venv\Scripts\python -m pip_audit -r requirements.txt                                    # dependency audit
```

## Conventions
- Same stack and habits as Fake-CRM: FastAPI, server-rendered Jinja, MongoDB/mongomock, pytest, ruff. Page logic goes in `csp/services/`; routes stay thin.
- Log through `csp.log.get_logger` with allow-listed `extra` fields only; never log bodies, record content or secrets.
- Templates: the Content-Security-Policy forbids inline scripts and styles, so behaviour goes in `static/app.js` and styling in `static/style.css`. Every POST form includes `{{ csrf_input() }}`, and macros are imported `with context`.
- Status is never shown by colour alone: badges carry an icon and a word.
- IDs are prefixed strings from `csp.db.new_id`. Timestamps are UTC.
- Add or update tests with every behaviour change, including authorization tests for access control and contract tests for anything that crosses the CRM boundary.
