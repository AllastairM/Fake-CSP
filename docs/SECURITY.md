# Security model: what is built

The design is [phase-1/SECURITY_AND_DATA_BOUNDARIES.md](phase-1/SECURITY_AND_DATA_BOUNDARIES.md) and [phase-1/ROLE_MAPPING.md](phase-1/ROLE_MAPPING.md). This file describes the code after guide Phase 3.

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

## CRM integration (guide Phase 3)

- **Outbound calls** carry the service key and a fresh Ed25519-signed assertion per attempt (55 seconds, single-use `jti`, bound to method and path). The private key never leaves the CSP; the CRM holds only the public key and a hash of the service key. Settings validation refuses an `CRM_ASSERTION_PRIVATE_KEY` that is not an Ed25519 key.
- **Responses are checked** against the contract before use. A CRM that starts returning an unexpected shape, or a restricted field, is refused rather than stored.
- **Inbound events** need a valid HMAC signature (current or previous secret, constant-time compare) over a timestamp within 5 minutes. Bodies are limited to 64 KB and checked against the schema. Events carry references only; the CSP re-reads records through the API. The receiver is exempt from session auth and CSRF because the CRM, not a browser, calls it; the signature is its authentication.
- **The cache** is read as the integration user, so it holds COMMERCIAL fields for all accounts. No page shows it yet. When Phase 4 does, each person's CRM access grant must be applied. Restricted classes never reach it.
- **Write-backs** are audited when queued and when they land, fail or are superseded, and the CRM audits them too, naming the CSP user. A CSM assignment can only be queued by a user linked to a CRM identity.
- **Integration health** shows ids, counts and error types, never record content. Run now and Retry need `integration_health` write (CS Ops) and CSRF, and are audited.

## Headers

Every response carries `Content-Security-Policy: default-src 'self'` (no inline script or style), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin` and `X-Request-Id`. Signed-in pages also send `Cache-Control: no-store`. HSTS is added in production, and `X-Robots-Tag: noindex, nofollow` everywhere else.

## Environments

`config.validate()` stops the app from starting in production with dev sign-in, the mock database, a generated secret key, unapproved seed data, the fake CRM, a non-https CRM URL or a missing CRM event secret. HTTP CRM mode in any environment needs `CRM_BASE_URL`, `CRM_SERVICE_KEY` and a usable Ed25519 `CRM_ASSERTION_PRIVATE_KEY`.

## Secrets

`SECRET_KEY`, `GOOGLE_CLIENT_SECRET`, `CRM_SERVICE_KEY`, `CRM_ASSERTION_PRIVATE_KEY`, `CRM_EVENT_SECRET` and `CRM_EVENT_SECRET_PREVIOUS` come from the host's secret store. None is committed, logged, rendered or audited.
