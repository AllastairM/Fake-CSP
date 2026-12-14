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
- **The cache** is read as the integration user, so it holds COMMERCIAL fields for all accounts. Pages show it only through each person's CRM access grant (next section). Restricted classes never reach it.
- **Write-backs** are audited when queued and when they land, fail or are superseded, and the CRM audits them too, naming the CSP user. A CSM assignment can only be queued by a user linked to a CRM identity.
- **Integration health** shows ids, counts and error types, never record content. Run now and Retry need `integration_health` write (CS Ops) and CSRF, and are audited.

## Customer data visibility (guide Phase 4)

- **The CRM decides.** Every page that shows cached CRM data, or CSP data attached to an account (assignments, relationship context, activities, timeline), checks the person's access grant from `GET /me/access`: the accounts they may see (`all` or the listed `assigned` ids), the objects they may see on them (`object_scopes`, contract 1.1.0), and whether COMMERCIAL fields may be shown. Hidden fields are blanked and marked "Hidden by CRM"; ARR sorting is offered only with the class.
- **Fail closed.** A person with no CRM link, or whom the CRM refuses, sees no customer data. If the CRM cannot be reached and no valid grant is stored, pages answer 503. Grants are stored for at most 15 minutes and purged a day after they expire.
- **Prompt revocation.** CRM events that can change access (`user.updated`, `access.changed`, `account.owners_changed`, `account.hierarchy_changed`, `account.created`, `account.archived`) and every confirmed CSM projection mark the affected grants stale, so the next request asks the CRM again. A stale account is re-read live as the person; a CRM 404 then shows "not found", expires the grant and is audited (`crm_denied`).
- **Hidden means not found.** An account outside the grant answers 404 on every page and form, including bulk actions, so its existence is not disclosed. Rollups and counts cover only visible accounts and say so.
- **Writes** check, in the service and not the template: the CSP role (ROLE_MAPPING matrix), the grant, and the record-level rule (`W` all, `WT` team, `WA` assigned). Refusals are audited (`permission_denied`). CSM assignment also needs the CSP to own the capability and a CRM-linked user, and a team lead may only choose people on their team. Every change is audited with before and after values; activity text is never written to the audit log.
- **No sensitive content.** Support appears as counts only, usage as summaries; activity forms remind people not to record patient or other sensitive personal information. `/accounts`, `/assignments` and `/products` responses are `no-store`.

## Health scoring (guide Phase 5)

- **Who may do what** (ROLE_MAPPING): everyone with CSP access reads health for the accounts their grant shows. Models are edited and published by CS Ops (`health_model` write); leaders, managers and executives read them. Alert rules: CS leaders and CS Ops. Recalculation: leaders and CS Ops for any account or all accounts, managers for their team, CSMs for their assigned accounts. Overrides: leaders, and managers for their team. Every check is in the service, refusals are audited.
- **Explanations follow the grant.** Criterion values from COMMERCIAL signals (renewal, billing) or from objects the grant hides show as "Hidden by CRM"; the score, status and category scores stay visible.
- **Audit:** model creation, every draft edit, publish, status and assignment changes, alert rule changes, overrides (without the reason text), recalculations, alerts raised and acknowledged, and the legacy import.
- **What the CRM receives** is only the contract's health summary: no inputs, criteria, reasons or override text.
- **No sensitive content:** inputs are counts, percentages and dates; free text appears only in model descriptions, override reasons and rule names, all length-limited.

## Customer intelligence and AI (guide Phase 6)

- **No external AI service is connected** (OI-06 open). `AI_PROVIDER` accepts only `local` (the built-in provider, in-process) or `off`; anything else stops start-up. An external adapter would also need `external_approved`, which the settings page cannot set.
- **What the AI may read** (`services/ai.py` policy step): INTERNAL facts; CS-internal notes and relationship context when allowed; commercial values only as bands when allowed; never contact names or emails; restricted classes never exist in the CSP. Notes that look like they hold health information, government ids, contact details or payment details are left out entirely and listed on the page with the reason.
- **Regional control:** an account is processed only when its data region is enabled and served by the provider; otherwise only verified facts are shown.
- **Who may do what** (ROLE_MAPPING): every role except support and sales reads intelligence for the accounts their grant shows; feedback, corrections and action status need `ai_feedback` with the record-level rule; processing settings are read by executives, leaders and managers and changed by CS Ops (`ai_settings`, CSP-D-058). All checks are in the services; refusals are audited.
- **Interpretation follows the grant:** each insight carries the classes and CRM objects of its sources and is hidden from anyone who cannot see them; the page says how many are hidden.
- **Audit:** each run (`intelligence_generated`, with status, classes sent, notes left out, provider, version and region), manual refreshes, feedback (without the comment), corrections (before and after), action status and settings changes. `ai_requests` keeps metadata only, for 30 days.
- **Insights never write** to the CRM or to verified CSP data, and recommended actions are never carried out automatically.

## Revenue, renewals and expansion (guide Phase 7)

- **Revenue figures** need `revenue` and the CRM grant's COMMERCIAL class and ARR movement scope. Company, segment and CSM figures are shown only to people whose grant covers every account; everyone else sees their own accounts combined (CSP-D-069). Refusals are audited.
- **Renewal assessments** never copy CRM commercial data: ARR, dates, outcome and forecast are read live through the person's grant (CSP-D-070). Writers follow the record-level rule; a closed CRM renewal is read-only.
- **CSQLs** need `csql` write (leaders any account, managers their team, CSMs their accounts) and a linked CRM user, who is the originator. Without the COMMERCIAL class, amounts show as "Hidden by CRM".
- **Screening:** text bound for the CRM (CSQL name, business need, notes, MEDDPIC evidence) and CS text kept in the CSP (assessment strategy, next action, notes; reasons) is refused when it looks like it holds patient, government-id, contact or payment details (CSP-D-076).
- **Settings and closing periods** need `revenue_settings` write (CS Ops). Each settings save is versioned and audited; each close is audited with who closed it (or "automatic").
- **Audit:** `renewal_assessed` (changes, without strategy and notes text), `csql_created`, `csql_submitted`, `csql_resent`, `csql_withdrawn`, `csql_opportunity_created`, `csql_returned_to_draft`, `csql_delivery_failed`, `csql_won`, `csql_lost`, `csql_stage_changed`, `expansion_signal_dismissed`, `revenue_settings_changed`, `revenue_period_closed`, `revenue_adjustment_detected`.
- **The CRM stays the owner** of contracts, renewals, ARR movements and opportunities. The CSP writes only the CSQL expansion opportunity, once, through the outbox.

## Surveys (guide Phase 9)

- **Response links** are bearer tokens: 256 random bits, only the SHA-256 is stored, shown once, never written to the request log (`/s/[token]`), sent with no referrer. The public page never reads or writes the session (no cookie) and has no session CSRF token: the token is the secret (CSP-D-095).
- **Attribution:** named, person hidden (account kept, day only) or fully anonymous (nothing kept that identifies the respondent; never in health or events) (CSP-D-093). The person who answered is shown only to SURVEY_IDENTITY roles whose CRM grant shows contacts.
- **Free text** is screened; text that looks like it holds health, government-id, contact or payment details is refused and never stored. Survey comments are a new class, `CUSTOMER_SUBMITTED`, sent to the AI service only when CS Ops enable that source, never with identity.
- **In-app:** Ed25519-signed requests from registered apps (5-minute window, replay-proof, 4 KB limit); unknown contacts get "no survey", never an error; the embed is framed only by the app's origin (CSP-D-094). Registering apps needs `integration_health` write (CS Ops). The development sample app exists only with the fake CRM outside production.
- **Email:** nothing leaves the CSP until a provider is approved (CSP-D-092). SMTP uses STARTTLS with certificate verification. `SMTP_PASSWORD` comes from the secret store.
- **Permissions:** `survey_template` (CS Ops and leaders write), `survey_distribution` (leaders any account, managers their team, CSMs their accounts, CS Ops), `survey_response` (all but sales). Refusals are audited.
- **Audit:** `survey_created`, `survey_details_updated`, `survey_draft_saved`, `survey_published`, `survey_archived`, `survey_restored`, `survey_sent`, `survey_link_created`, `survey_send_cancelled`, `survey_distribution_cancelled`, `survey_response_received` (no answers), `survey_settings_changed`, `survey_request_sent`, `survey_request_dismissed`, `survey_app_registered`, `survey_app_activated`, `survey_app_deactivated`, `survey_placement_created`, `survey_inapp_offered`.

## Reports, saved views and export (guide Phase 10)

- **One scope** for every report, tile and export: the accounts the CRM grant shows, then validated filters. Money columns need the COMMERCIAL class, and each report names its permission object. A refused report is audited (CSP-D-100, docs/phase-10/REPORTING_RULES.md).
- **Filters** never reach a query unchecked. Ids must match a strict pattern, choices must be known values, dates are capped, and free text is compared for equality only.
- **Saved views** store filters only and always run with the viewer's grant. Only CS leaders, CS Ops and admins may share one. Shares, deletes and refusals are audited (CSP-D-101).
- **Export** (CSV and Excel) neutralises spreadsheet formulas. It is sent as an attachment with `no-store` and audited as `report_exported` with the format, rows, filters and whether commercial fields were included (CSP-D-102).
- **Audit:** `saved_view_created`, `saved_view_deleted`, `default_view_set`, `report_exported`, and `permission_denied` on `report` and `saved_view`.

## Production (guide Phase 10)

- **Regional cells** (CSP-D-104, docs/phase-10/DATA_RESIDENCY.md). Production needs `CSP_CELL_REGION` equal to `AWS_REGION`. A cell stores only its region's customer data, drops other regions' events after verifying them, and alerts on any stray document daily.
- **AWS** (`deploy/cloudformation`, not yet deployed): private ECS tasks with read-only file systems as an unprivileged user; HTTPS only (TLS 1.2+, HTTP redirected) behind AWS WAF (common, known bad inputs, IP reputation, rate limit); one KMS key per cell for secrets, logs, alarms and Atlas encryption at rest; secrets in Secrets Manager only; Atlas over PrivateLink with an empty IP access list; VPC flow logs of rejected traffic; immutable, scanned images.
- **Release sweep** (`tests/test_phase10_security.py`): every page for nine users with no server error, every private page needing sign-in, every form POST needing a CSRF token with nothing changed without one, security headers on reports and exports, redirects that stay on the site, odd report keys and injected filters.

## Headers

Every response carries `Content-Security-Policy: default-src 'self'` (no inline script or style; `frame-ancestors 'none'`, except an in-app survey embed, which names only its app's origin), `X-Frame-Options: DENY` (left out only on that embed), `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin` (`no-referrer` on survey links) and `X-Request-Id`. Signed-in pages, the dashboard, exports and `/readyz` also send `Cache-Control: no-store`. HSTS is added in production, and `X-Robots-Tag: noindex, nofollow` everywhere else.

## Environments

`config.validate()` stops the app from starting in production with dev sign-in, the mock database, a generated secret key, unapproved seed data, the fake CRM, a non-https CRM URL, a missing CRM event secret, or a missing or mismatched cell region (`CSP_CELL_REGION`, `AWS_REGION`). HTTP CRM mode in any environment needs `CRM_BASE_URL`, `CRM_SERVICE_KEY` and a usable Ed25519 `CRM_ASSERTION_PRIVATE_KEY`.

## Secrets

`SECRET_KEY`, `GOOGLE_CLIENT_SECRET`, `SMTP_PASSWORD`, `CRM_SERVICE_KEY`, `CRM_ASSERTION_PRIVATE_KEY`, `CRM_EVENT_SECRET` and `CRM_EVENT_SECRET_PREVIOUS` come from the host's secret store (AWS Secrets Manager, one secret per cell, in production). None is committed, logged, rendered or audited.
