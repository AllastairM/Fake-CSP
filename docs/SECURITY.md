# Security model: what is built

The design is [phase-1/SECURITY_AND_DATA_BOUNDARIES.md](phase-1/SECURITY_AND_DATA_BOUNDARIES.md) and [phase-1/ROLE_MAPPING.md](phase-1/ROLE_MAPPING.md). This file describes the code after guide Phase 2.

## Authentication

| Mode | How | Where allowed |
|---|---|---|
| `google` | Google OIDC (`authlib`), with the CSP's own client id and secret. Requires `email_verified`, an optional `hd` domain check, and an active CSP user with that email (no self-sign-up) | All environments; required in production |
| `dev` | Pick a seeded synthetic user | Refused when `CSP_ENV=production` |

At every sign-in, `csp.identity` looks the email up in the CRM user directory (integration context) and stores the single active match as `crm_user_id`. A lost match clears the link. If the CRM is down the stored link is kept and the skip is audited.

Sessions use a signed cookie (`csp_session`): 12-hour maximum, 30-minute idle timeout (`SESSION_IDLE_MINUTES`), `SameSite=lax`, and `https_only` in production. Every POST form carries a CSRF token. Login, logout, CRM linking and refusals are audited.

## Authorization

1. **CRM records.** The CRM decides, as the signed-in user. The CSP shows exactly what the CRM returns. A record the user may not see is a 404, the same as a missing one. A CSP user with no CRM link sees no CRM data. CRM-owned fields are read-only for every role.
2. **CSP objects.** The matrix in `csp.security` is ROLE_MAPPING section 6, cell for cell. Cells are `R`, `W` (all visible accounts), `WT` (the cs_manager's team) or `WA` (accounts the user is assigned to). `can()` is the role check; `in_scope()` is the record check against a CSP assignment, used once CSP-owned account data exists (Phase 4 onwards).
3. **Admin** is the `is_admin` flag. `config`, `audit` and `user_admin` need it whatever the role.

Navigation shows a module only when the role may read its object, and the module page enforces the same check. Denials are audited as `permission_denied`.

## Data handling

- Restricted CRM classes never enter the CSP: PHI, support content, engineering notes, call content, quota. The contract excludes them, the clients strip them defensively, and a contract test fails if one appears in a schema.
- Commercial fields arrive as `null` with their names in `redacted_fields` when the CRM hides them, and the UI marks them "Hidden by CRM".
- The audit log never stores restricted values or secrets (`csp.audit.REDACTED_FIELDS`).
- Logs are JSON lines with an allow-list of fields (ids, path, status, timing). No bodies, record content, cookies, keys or assertions.
- The admin page shows secrets only as "set" or "not set".

## Headers

Every response carries `Content-Security-Policy: default-src 'self'` (no inline script or style), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin` and `X-Request-Id`. Signed-in pages also send `Cache-Control: no-store`. HSTS is added in production, and `X-Robots-Tag: noindex, nofollow` everywhere else.

## Environments

`config.validate()` stops the app from starting in production with dev sign-in, the mock database, a generated secret key, unapproved seed data, the fake CRM, a non-https CRM URL or a missing CRM event secret. HTTP CRM mode in any environment needs `CRM_BASE_URL`, `CRM_SERVICE_KEY` and `CRM_ASSERTION_PRIVATE_KEY`.

## Secrets

`SECRET_KEY`, `GOOGLE_CLIENT_SECRET`, `CRM_SERVICE_KEY`, `CRM_ASSERTION_PRIVATE_KEY` and `CRM_EVENT_SECRET` come from the host's secret store. None is committed, logged, rendered or audited.
