# CLAUDE.md

Guidance for Claude Code (and other contributors) working in this repository.

## Source of truth
- [docs/phase-0/CSP_REPOSITORY_STRATEGY.md](docs/phase-0/CSP_REPOSITORY_STRATEGY.md) is the approved plan: phases, data ownership and the integration contract. Work one phase at a time, and only when asked.
- Technical choices live in [docs/DECISIONS.md](docs/DECISIONS.md). Add an entry when you make a new one.
- The contract with Fake-CRM lives in [contracts/](contracts/). Change it only through a PR, and say in the PR whether the CRM side exists yet.

## Hard rules
- Never push to `main`. Work on a short-lived `feature/*` or `fix/*` branch and open a pull request. Commit or push only when asked.
- Synthetic data only. Never add PHI, real customer or employee data, exports, production logs or secrets to code, fixtures, tests, issues, PRs or commit messages. Seed data uses `example.com` / `.example` domains and `synthetic: true`.
- Never commit `.env` or credentials. Configuration goes through environment variables (see `.env.example`).
- **CRM data comes only through `csp.crm_client`**, always as the signed-in user's `crm_user_id`. Never connect to the CRM's database, never widen what the CRM returns, and never store restricted CRM fields (PHI, support content, engineering notes, call content, quota).
- The CRM owns accounts, contacts, opportunities, contracts, subscriptions and renewals. Contacts, opportunities, contracts, subscriptions and renewals are read-only here. Account edits are allowed for some CSP roles (CSP-D-014), but only once a field allow-list and a CRM write endpoint exist; until then no account write is built. The CSP owns health, success plans, playbooks and CS tasks (phase 4).
- Every access-controlled action goes through `csp.security` (`can`, `require`). Admin is the `is_admin` flag, not a role.
- Do not change Fake-CRM from this repo. CRM changes are separate Fake-CRM PRs (phase 2).

## Commands
```powershell
.venv\Scripts\python -m uvicorn --factory csp.web.app:get_app --app-dir src --port 8100   # run (mock DB, seed, fake CRM)
.venv\Scripts\python -m pytest                                                           # tests incl. contract tests
.venv\Scripts\python -m ruff check src tests                                             # lint
.venv\Scripts\python -m pip_audit -r requirements.txt                                    # dependency audit
```

## Conventions
- Same stack and habits as Fake-CRM: FastAPI, server-rendered Jinja, MongoDB/mongomock, pytest, ruff.
- Templates: the Content-Security-Policy forbids inline scripts and styles, so behaviour goes in `static/app.js` and styling in `static/style.css`. Every POST form includes `{{ csrf_input() }}`, and macros are imported `with context`.
- Status is never shown by colour alone: badges carry an icon and a word.
- IDs are prefixed strings from `csp.db.new_id`. Timestamps are UTC.
- Add or update tests with every behaviour change, including authorization tests for access control and contract tests for anything that crosses the CRM boundary.
