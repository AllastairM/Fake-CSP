# Security model

## Authentication

| Mode | How | Where allowed |
|---|---|---|
| `google` | Google OIDC (`authlib`). Requires `email_verified`, an optional `hd` domain check, and an active CSP user with that email (no self-sign-up) | All environments; required in production |
| `dev` | Pick a seeded synthetic user | Refused when `CSP_ENV=production` |

Sessions use a signed cookie (`csp_session`): 12-hour maximum, 30-minute idle timeout (`SESSION_IDLE_MINUTES`), `SameSite=lax`, and `https_only` in production. Every POST form carries a CSRF token. Login and logout are audited.

## Authorization

There are two layers.

1. **CRM records.** The CRM decides, as the signed-in user's CRM identity (`crm_user_id`). The CSP shows exactly what the CRM returns, never more. A CSP user with no CRM link sees no CRM data. With `CRM_MODE=fake`, the fake client imitates the CRM's rules for development.
2. **CSP-owned objects** (`csp.security`):

| Object | Read | Write |
|---|---|---|
| account (CRM view) | all CSP roles, within the CRM's scope | cs_leader, csm, onboarding, cs_ops (CSP-side permission only; which fields, and the CRM's own write check, are still to be decided: CSP-D-014) |
| health | all roles | cs_leader, csm (manual override, phase 4) |
| success_plan | executive, cs_leader, csm, onboarding, cs_ops | cs_leader, csm |
| playbook | executive, cs_leader, csm, cs_ops | cs_leader, cs_ops |
| cs_task | cs_leader, csm, onboarding, cs_ops | cs_leader, csm, onboarding |
| config, audit, user_admin | admins only | admins only |

Denied actions are written to the audit log as `permission_denied`. Records the CRM refuses are logged as `crm_denied`, with the path only.

## Data handling

- Restricted CRM classes never enter the CSP: PHI, support content, engineering notes, call content, quota. The contract excludes them, the clients strip them defensively, and a contract test fails if one appears in a schema.
- Commercial fields (`arr_usd`, `billing_status`) arrive as `null` when the CRM hides them, and the UI marks them "Hidden by CRM".
- The audit log never stores restricted values or secrets (`csp.audit.REDACTED_FIELDS`).
- The admin page shows secrets only as "set" or "not set".

## Headers

Every response carries:

- `Content-Security-Policy: default-src 'self'` (no inline script or style)
- `X-Frame-Options: DENY`
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: same-origin`

Pages under `/accounts`, `/admin`, `/audit` and `/api` also send `Cache-Control: no-store`. HSTS is added in production, and `X-Robots-Tag: noindex, nofollow` everywhere else.

## Environments

`config.validate()` stops the app from starting in production with any of these:

- dev sign-in
- the mock database
- a generated secret key
- unapproved seed data
- the fake CRM
- a non-https CRM URL
- a missing CRM event secret

## Secrets

`SECRET_KEY`, `GOOGLE_CLIENT_SECRET`, `CRM_SERVICE_TOKEN` and `CRM_EVENT_SECRET` come from the host's secret store. None is committed, logged, rendered or audited.
