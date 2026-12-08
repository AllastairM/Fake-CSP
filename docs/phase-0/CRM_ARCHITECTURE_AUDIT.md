# Fake CRM: architecture audit (Phase 0)

| | |
|---|---|
| Subject | `AllastairM/Fake-CRM`, branch `main` at `10da709` |
| Audited | 2026-12-08 |
| Scope | Read-only inspection. Nothing in Fake-CRM was changed. |
| Companion documents | [CRM_DATA_MODEL_AUDIT.md](CRM_DATA_MODEL_AUDIT.md), [CRM_API_AND_INTEGRATION_AUDIT.md](CRM_API_AND_INTEGRATION_AUDIT.md), [CSP_REPOSITORY_STRATEGY.md](CSP_REPOSITORY_STRATEGY.md) |

> The "Fake CSP – Claude Code Implementation Guide" was not available when this audit was written. The four document names and their split are provisional and should be renamed to match the guide once it is shared.

## 1. Summary

Fake CRM is a single Python process: a FastAPI app that renders HTML on the server with Jinja2 and stores everything in MongoDB. There is no separate frontend, queue, cache or worker. All business logic lives in `src/crm/services/`, the web layer in `src/crm/web/` calls into it, and access control is enforced in one module, `src/crm/security.py`.

It was built for people, not for other systems. Users sign in through a browser, every request is authorised from a session cookie, and the small JSON API uses that same cookie. A Customer Success Platform that needs to read and write CRM data machine-to-machine has no supported way in today. That is the main architectural finding of this audit.

## 2. Technology stack

| Layer | Choice | Notes |
|---|---|---|
| Language | Python 3.12 (`PYTHON_VERSION 3.12.8` on Render) | |
| Web framework | FastAPI on Starlette 1.x, served by uvicorn | App factory: `crm.web.app:get_app` |
| Views | Jinja2, 30 templates, one shared `_macros.html` | Server-rendered; no JS framework or chart library |
| Database | MongoDB via `pymongo`; `mongomock` in-memory when `MONGODB_URI` is unset | Production config refuses the mock DB |
| Auth | Google OIDC via `authlib`, plus a dev sign-in | See section 5 |
| Sessions | Starlette `SessionMiddleware` (signed cookie) | |
| Tests | pytest, 54 tests across 7 files | Run against mongomock |
| Lint and supply chain | ruff, pip-audit | In CI |

## 3. Code layout

About 6,100 lines of Python.

```
src/crm/
  config.py        environment settings + validation (refuses unsafe prod combos)
  db.py            Mongo connection, ids, indexes, JSON-schema validators
  domain.py        enums and defaults (stages, health weights, risk reasons...)
  security.py      roles, write roles, data classes, field redaction, record scope
  audit.py         audit_log writer with value masking
  seed.py          deterministic synthetic data generator (982 lines, SEED_VERSION 4)
  services/        business logic, one module per area
    accounts, contacts, leads, opportunities, commercial (contracts/renewals/ARR),
    onboarding, handoff, health, activities, automation, integrations,
    config_store, reporting, search
  web/
    app.py         app factory, middleware, auth routes, /healthz
    deps.py        current_user, idle timeout, CSRF helpers
    routes_records.py   accounts, contacts, leads, opportunities
    routes_cs.py        CS views: renewals, health, onboarding, support, tasks...
    routes_admin.py     integrations, webhooks, admin, audit, automation
    api.py              /api/v1 JSON endpoints
    templates/, static/
```

The layering is clean. Routes do not touch collections directly for writes; they call a service, and services call `security.require()` / `require_record()` before reading or changing anything. Any CSP-facing API added later should go through the same services so the permission model stays in one place.

## 4. Request lifecycle

1. `SessionMiddleware` decodes the `crm_session` cookie.
2. A middleware adds security headers to every response: a Content-Security-Policy of `default-src 'self'`, HSTS in production, and `X-Robots-Tag: noindex, nofollow` outside production.
3. The route calls `deps.current_user()`. It loads the user by id, rejects inactive users, and ends the session after `SESSION_IDLE_MINUTES` (default 30) of inactivity.
4. Form POSTs go through `deps.form_data()`, which checks the CSRF token held in the session.
5. The service enforces object, record and field permissions and writes to `audit_log`.

## 5. Authentication

| Mode | How it works | Where allowed |
|---|---|---|
| `google` | OIDC through `authlib`: `/auth/google` then `/auth/callback`. The ID token must have `email_verified`. If `GOOGLE_ALLOWED_DOMAIN` is set, the `hd` claim must match. The email must already exist in `users` (no self-sign-up). | All environments; required in production |
| `dev` | `/auth/dev`: pick any active synthetic user from a list | Refused by `config.validate()` when `CRM_ENV=production` |

Session cookie: `crm_session`, 12-hour max age, `SameSite=lax`, `https_only` in production. Login and logout are audited.

There is no API key, service account, OAuth client-credentials grant or signed-token mechanism. Every authenticated call needs a human browser session.

## 6. Authorisation

The model is in `security.py` and is well factored. It has four layers:

1. **Role → object read scope** (`READ_SCOPE`): `all`, `assigned` or `none` per role and object.
2. **Role → object write** (`WRITE_ROLES`). Examples: renewals are written by `ceo`, `vp_cx` and `csm`; success plans by the same three; contracts by `ceo`, `vp_sales` and `finance`; integrations by `head_eng`.
3. **Record scope** (`scope_filter`, `assigned_account_ids`). "Assigned" means the user is `owner_id`, `sdr_id`, `ae_id`, `csm_id` or `onboarding_owner_id` on the account, and it includes child sites in the hierarchy. Managers see their team's records.
4. **Field classes** (`DATA_CLASSES`, `FIELD_CLASSES`, `redact()`): PHI, support content, engineering-internal notes, call content, quota, commercial values. Fields the user may not read are removed before rendering or JSON output.

`is_admin` is a separate flag from role. Admin-only objects are user admin, config, audit and automation. Denials are written to the audit log as `permission_denied`.

There are 15 roles: `ceo`, `coo`, `head_eng`, `vp_sales`, `vp_marketing`, `vp_cx`, `sdr`, `ae`, `marketing`, `onboarding`, `csm`, `support`, `finance`, `hr` and `ops`. The five executive roles (`ceo`, `coo`, `vp_sales`, `vp_marketing`, `vp_cx`) also act as managers.

Read scope for the objects a CSP cares most about:

| Object | `all` | `assigned` | No access |
|---|---|---|---|
| account | ceo, coo, head_eng, VPs, marketing, support, finance, ops | sdr, ae, onboarding, csm | hr |
| renewal | ceo, coo, vp_sales, vp_cx, finance | ae, csm | everyone else |
| success (plans, risk plays) | ceo, coo, vp_cx | csm, ae, onboarding | everyone else, including support |
| support | ceo, coo, head_eng, vp_cx, vp_sales, support | ae, csm, onboarding | everyone else |
| onboarding | ceo, coo, vp_sales, vp_cx | ae, csm, onboarding | everyone else |

**What this means for the CSP:** a CSP that shows CRM data must apply the same rules, or it becomes a way around them. That is easy if the CSP reads through a CRM API that runs `scope_filter` and `redact()` as the calling user, and hard if it gets a copy of the data and re-implements the rules.

## 7. Background work

There is no scheduler. `services/automation.py` defines four rules: `health_recompute`, `renewal_alerts`, `overdue_milestones` and `red_health_alerts`. They run only:

- once at seed time, and
- when an admin presses "Run automation now" on `/admin`.

Each run is logged to `automation_runs`. In a deployed CRM, health scores and renewal alerts therefore go stale until someone runs them by hand. A CSP that relies on CRM health or alerts would inherit that staleness.

## 8. Configuration

All settings come from environment variables, optionally loaded from a git-ignored `.env`:

| Variable | Default | Purpose |
|---|---|---|
| `CRM_ENV` | `development` | `production` turns on the strict checks below |
| `MONGODB_URI`, `MONGODB_DB` | unset, `fake_crm` | Unset means in-memory mongomock |
| `SECRET_KEY` | random per process | Session signing; required in production |
| `AUTH_MODE` | `google` if a client id is set, else `dev` | |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_ALLOWED_DOMAIN` | unset | OIDC |
| `SESSION_IDLE_MINUTES` | 30 | Idle timeout |
| `SEED_ON_START` | `true` outside production | Loads synthetic data at startup |
| `CRM_ALLOW_SYNTHETIC` | `false` | Required to seed in production |
| `WEBHOOK_SECRET` | unset | Shared secret for inbound webhooks |
| `DEFAULT_TIMEZONE` | `America/New_York` | |

`config.validate()` stops the app from starting in production with dev sign-in, the mock database, a generated secret key, or unapproved seed data. Admin-tunable business settings (stage settings, health weights and thresholds, renewal alert days, FX table, lead assignment, health methodology version) live in the `config` collection, with defaults in `config_store.DEFAULTS`.

## 9. Infrastructure and delivery

| Item | Current state |
|---|---|
| Hosting | Render free web service `fake-crm-demo`, region Virginia, from `render.yaml`. Live at `https://fake-crm-demo.onrender.com`. |
| Demo settings | `CRM_ENV=demo`, `AUTH_MODE=dev`, `SEED_ON_START=true`, in-memory database, generated `SECRET_KEY` and `WEBHOOK_SECRET` |
| Process model | One uvicorn worker. The in-memory database lives inside the process, so a second worker would see different data. |
| Deploys | Auto-deploy on push to `main` |
| Health check | `GET /healthz` |
| Production target | AWS with MongoDB and Google sign-in, per PRD section 12. The `infrastructure/` folder holds a README only; no infrastructure-as-code exists. |
| CI | GitHub Actions `ci.yml`: ruff, pytest, pip-audit, build check. Actions pinned by SHA, `permissions: contents: read`. |
| Dependencies | Dependabot is configured. Four Dependabot PRs are open (checkout, setup-python, pip-audit, ruff). |
| Repository | Private. Work goes through feature branches and PRs; nothing is pushed straight to `main`. |

Demo behaviours the CSP must plan around:

- **Data resets.** Every restart or redeploy reseeds the in-memory database. Anything written in the CRM demo, including by a CSP, is lost.
- **Cold starts.** The free plan sleeps after inactivity, and the first request can take 30 to 60 seconds.
- **Dates move.** Seed dates are relative to the day the process starts. Record ids such as `acc_00001` are deterministic across restarts, but dates, renewal windows and health trends shift.

## 10. Architecture risks

| # | Risk | Impact on the CSP | Severity |
|---|---|---|---|
| A1 | No machine-to-machine authentication | The CSP cannot call the CRM without impersonating a browser session | High |
| A2 | The demo database is in memory and resets | CSP data that points at CRM records or was written back is lost on every CRM restart | High for demos |
| A3 | No scheduler | CRM health and alerts are stale unless an admin runs automation | Medium |
| A4 | Single process, single worker | Cannot scale the demo horizontally; acceptable for a demo | Low |
| A5 | No infrastructure-as-code for the AWS target | The CSP's production hosting cannot yet be designed alongside the CRM's | Medium |
| A6 | Permission rules exist only inside the CRM process | A CSP holding copied CRM data must not re-implement them by hand | High |
