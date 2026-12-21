# Phase 1: roles, identity matching and visibility rules

| | |
|---|---|
| PRD | 2.1 (personas), 2.2 ("Phase 1 must define the exact role mapping and account visibility rules"), 5.2, 18 |
| CRM source | `src/crm/security.py` (`ROLES`, `READ_SCOPE`, `WRITE_ROLES`, `FIELD_CLASSES`) at `10da709` |
| Status | Reviewed 2026-12-09; `cs_manager` role approved |

## 1. CSP roles

A CSP user has exactly one role, plus an optional `is_admin` flag. Admin is a flag, not a role, as in the CRM.

| CSP role | PRD persona | Purpose |
|---|---|---|
| `executive` | Executive | Portfolio, retention and growth reporting; read-only |
| `cs_leader` | Director / VP Customer Success / Chief Customer Officer | Whole CS portfolio, standards, overrides |
| `cs_manager` | CS Manager / Team Lead | Team portfolio, assignment, workload |
| `csm` | Customer Success Manager | Assigned customers |
| `cs_ops` | Customer Success Operations Administrator | Health models, segments, playbooks, automations, surveys, integration errors |
| `onboarding` | (CRM collaborator) | Reads CS context, works playbook tasks assigned to them |
| `support` | (CRM collaborator) | Reads health and CS context for accounts they support |
| `sales` | (CRM collaborator: AE, SDR, sales leadership) | Reads health, renewal assessments and CSQLs |
| `is_admin` flag | System Administrator | Users, configuration, security, integrations, audit |

**Change from the Phase 1 skeleton (PR #3):** adds `cs_manager` (approved 2026-12-09). The skeleton's seven roles are otherwise unchanged.

## 2. Identity matching (Google user → CSP user → CRM user)

1. **Sign-in:** Google OIDC with the CSP's own OAuth client (not the CRM's). The ID token must have `email_verified: true`. If `GOOGLE_ALLOWED_DOMAIN` is set, the `hd` claim must match.
2. **CSP user:** the email must belong to an active CSP user. There is no self-sign-up. Administrators create users, or import them from the CRM user list.
3. **CRM match:** the CSP looks up the email in the CRM user list (`GET /users` as the integration user), comparing case-insensitively. Exactly one active CRM user must match. The CSP stores `crm_user_id` and `crm_matched_at`.
4. **Re-check:** at every sign-in and on every `user.updated` event. If the CRM user is deactivated, or the email no longer matches, the CSP clears `crm_user_id` for that user. The user can still sign in, sees no CRM data and no account-scoped CSP data, and the event is audited as `crm_link_lost`.
5. **No match:** the user is "not linked". They can use only non-account pages their role allows (for example `cs_ops` editing a health model). The CSP administrator is normally in this state (decision CSP-D-008).
6. The CSP never lets an administrator type a `crm_user_id` by hand. The link exists only through the email match, so an admin cannot give a person another person's CRM scope.

## 3. Suggested CSP role from the CRM role

When importing users, the CSP suggests a role from the CRM role. An administrator confirms every user; nothing is granted automatically.

| CRM role | Suggested CSP role | Notes |
|---|---|---|
| `ceo`, `coo` | `executive` | |
| `vp_cx` | `cs_leader` | |
| `csm` | `csm` | Administrator promotes team leads to `cs_manager` |
| `onboarding` | `onboarding` | |
| `support` | `support` | |
| `vp_sales`, `ae`, `sdr` | `sales` | |
| `ops` | `cs_ops` | Only if the person works in CS operations; otherwise no access |
| `head_eng`, `vp_marketing`, `marketing`, `finance`, `hr` | none | No CSP access unless an administrator decides otherwise |
| — (integration user) | none | `usr_csp_integration` never signs in |

## 4. Record visibility

**One rule for everything account-scoped:** a user sees an account in the CSP, and any CSP record attached to it, only if the CRM says they can see that account. The CSP learns this from the user's **access grant** (`GET /me/access`), which lists visible account ids and readable field classes. A grant has a scope: `all` (every account the CSP holds), `assigned` (the listed ids) or `none`. Grants last 15 minutes and fail closed: with no valid grant, the user sees no account data.

This means the CRM's existing rules carry over unchanged:

| CRM role | CRM account scope | Therefore in the CSP |
|---|---|---|
| `ceo`, `coo`, `vp_cx`, `vp_sales`, `support`, `ops` | All accounts | All accounts |
| `csm`, `onboarding`, `ae`, `sdr` | Assigned accounts and their child sites | The same |

Because the CSP owns CSM assignment and projects it to `accounts.csm_id`, a reassignment in the CSP changes what the CSM can see in both systems once the projection lands.

**Within visible accounts, the CSP narrows write access** by its own assignment data:

- "Assigned" in the CSP means the user is the account's primary or backup CSM in `csm_assignments`, or the onboarding owner (from the CRM) for onboarding users.
- "Team" means the account's primary CSM reports to the `cs_manager` (CRM `manager_id`) or the account's CS team is one the manager leads.

**Aggregates and reports** are computed only over the accounts in the user's grant. A count, total or average never includes an account the user cannot open.

## 5. Field visibility

- CRM field classes come from the grant. Today only COMMERCIAL (`arr_usd`, `billing_status` and the ARR fields on subscriptions, contracts, renewals and ARR movements) can reach the CSP. Where the grant lacks COMMERCIAL, those fields show "Hidden by CRM", and revenue reports exclude them with a note rather than showing a misleading total.
- Restricted classes (PHI, support content, engineering notes, call content, quota) never reach the CSP for anyone.
- CSP-owned field classes:

| CSP class | Fields | Readable by |
|---|---|---|
| `CS_INTERNAL` | Renewal strategy and notes, risk notes, escalation notes | `executive`, `cs_leader`, `cs_manager`, `csm`, `cs_ops`, `sales` |
| `AI_INSIGHT` | AI summaries, sentiment, topics | `executive`, `cs_leader`, `cs_manager`, `csm`, `cs_ops`, `onboarding` |
| `SURVEY_IDENTITY` | Respondent identity on non-anonymous responses | `cs_leader`, `cs_manager`, `csm`, `cs_ops`. Never shown for anonymous surveys |

## 6. Permission matrix

R = read, W = create and change, A = only for assigned accounts, T = only for the team's accounts, — = no access. Every account-scoped cell also requires the account to be in the user's access grant. Admin-only objects need `is_admin` regardless of role.

| Object | executive | cs_leader | cs_manager | csm | cs_ops | onboarding | support | sales |
|---|---|---|---|---|---|---|---|---|
| CRM data in Customer 360 (read-only) | R | R | R | R | R | R | R | R |
| CRM-owned account fields | R | R | R | R | R | R | R | R |
| CSM assignment, CS team | R | W | W(T) | R | W | R | R | R |
| CS segment, health model assignment | R | W | R | R | W | R | — | — |
| Contact relationship context | R | W | W(T) | W(A) | R | W(A) | R | R |
| Health scores, history, explanations | R | R | R | R | R | R | R | R |
| Manual recalculation | — | W | W(T) | W(A) | W | — | — | — |
| Health override (with reason) | — | W | W(T) | — | — | — | — | — |
| Health models, categories, rules, thresholds | R | R | R | — | W | — | — | — |
| Health alerts (configure) | — | W | R | — | W | — | — | — |
| CS activities and notes | R | W | W(T) | W(A) | R | W(A) | R | R |
| Tasks | R | W | W(T) | W(A) | W | W(A) | — | — |
| Customer intelligence, AI summaries | R | R | R | R | R | R | — | — |
| AI feedback and corrections | — | W | W(T) | W(A) | W | — | — | — |
| Renewal assessments | R | W | W(T) | W(A) | R | — | — | R |
| CSQLs (create, submit to CRM) | R | W | W(T) | W(A) | R | — | — | R |
| Revenue reporting (ARR, GRR, NRR) | R | R | R | R | R | — | — | R |
| Playbook templates and workflows | R | W | R | R | W | R | — | — |
| Playbook executions | R | W | W(T) | W(A) | W | W(A) | — | — |
| Success plans | R | W | W(T) | W(A) | R | W(A) | — | — |
| Automations | — | R | R | — | W | — | — | — |
| Survey templates | R | W | R | R | W | — | — | — |
| Survey distribution | — | W | W(T) | W(A) | W | — | — | — |
| Survey responses and analytics | R | R | R | R | R | R | R | — |
| Dashboards and saved views (own) | W | W | W | W | W | W | W | W |
| Dashboard library: share dashboards, role and team defaults (V2 Phase 4, CSP-D-136) | R | W | R | — | W | — | — | — |
| Integration health (view, retry errors) | — | R | — | — | W | — | — | — |
| Configuration, users, audit log | admin | admin | admin | admin | admin | admin | admin | admin |
| Email & AI connections (`tenant_integrations`, V2 Phase 8) | admin | admin | admin | admin | admin | admin | admin | admin |

## 7. Enforcement points

- Every route and API endpoint calls `csp.security.require(user, object, action, account=...)`. Templates only hide what the backend already refuses (PRD 2.2).
- Denials are audited as `permission_denied` with object and action, never with record content.
- Background jobs re-check the permission of the user who started them at execution time (PRD 11.4). A playbook step created by a CSM who has since lost the account fails with `permission_revoked` instead of acting.

## 8. CRM-side dependencies

| # | Change in Fake-CRM | Why |
|---|---|---|
| R1 | `GET /me/access` access grant | Section 4 |
| R2 | Include the projected **backup CSM** in the CRM's "assigned" check | Otherwise a backup CSM cannot see the account in either system |
| R3 | Manager scope for CS team leads (users with direct reports who are not executives) | CRM managers today are the five executive roles only, so a `cs_manager` with CRM role `csm` would see only their own accounts |
| R4 | `integration_csp` role | [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 2.3 |
