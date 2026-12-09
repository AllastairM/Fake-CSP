# Phase 1: CRM REST API contract

| | |
|---|---|
| Machine-readable contract | [contracts/crm-api/openapi.yaml](../../contracts/crm-api/openapi.yaml) (OpenAPI 3.1, version `1.0.0-draft`) |
| Implemented by | Fake-CRM, in guide Phase 3, through Fake-CRM pull requests |
| Called by | `src/csp/crm_client/` only |
| PRD | 14.1 (REST), 14.2 (ownership and direction), 14.3 (security), 9.7 (CSQL), 5.2 (CSM assignment) |
| Status | Draft for review |

The OpenAPI file is authoritative for shapes. This document explains the rules the shapes cannot express.

## 1. Base path and versioning

- Base path: `/api/service/v1` on the CRM. It is separate from the CRM's browser API (`/api/v1`), which keeps using session cookies.
- Additive changes (a new optional field, a new endpoint, a new enum value the CSP is told to tolerate) keep `v1` and bump the contract's minor version.
- Breaking changes need `/api/service/v2`, with both versions served until the CSP has moved.
- The CRM publishes the contract version it implements at `GET /api/service/v1/meta`. The CSP refuses to start sync if the major version differs.

## 2. Authentication and delegated user context

Every request carries two credentials.

### 2.1 Service key: who is calling

`Authorization: Bearer <key>`

- One key per integration (the CSP has its own; no key is shared with Intercom or Pendo).
- The CRM stores only a hash of the key, and allows two active keys per integration so keys can be rotated without downtime.
- The key alone grants nothing. A request with a valid key and no valid assertion gets 401.

### 2.2 Acting-user assertion: on whose behalf

`X-CSP-Assertion: <JWT>`

A compact JWS signed by the CSP with an Ed25519 private key (`alg: EdDSA`). The CRM holds only the public key, so a leak from the CRM cannot be used to mint assertions.

| Claim | Meaning | CRM check |
|---|---|---|
| `iss` | `fake-csp` | Must match the integration the service key belongs to |
| `aud` | `fake-crm-service-api` | Exact match |
| `sub` | CRM user id the call runs as (`usr_...`) | User exists and is active |
| `email` | That user's verified email | Must equal the CRM user's email (case-insensitive). Stops a CSP bug from pairing the wrong id with a signed-in person |
| `ctx` | `user` (a signed-in person) or `integration` (the CSP integration user) | `integration` is allowed only when `sub` is the integration's own CRM user |
| `act` | Optional. For `integration` calls made because of a person's action: `{ "csp_user_id": "...", "crm_user_id": "usr_..." }` | Recorded in the CRM audit log; does not change scope |
| `iat`, `exp` | Issued and expiry time; `exp - iat` ≤ 60 seconds | Clock skew allowed: 30 seconds |
| `jti` | Random id | Rejected if seen before within its lifetime (replay cache) |
| `htm`, `htu` | HTTP method and path the assertion was made for | Must match the request. An assertion for a GET cannot be reused for a PUT |

Why this meets PRD 14.3 ("do not trust arbitrary user IDs supplied in request headers"):

- The user id is inside a signed token that only the CSP can produce, bound to one request and valid for one minute.
- The CSP signs a `user` assertion only for the person signed in to the CSP through Google with a verified email that matched a CRM user (see [ROLE_MAPPING.md](ROLE_MAPPING.md) section 2).
- The CRM independently checks that the user is active and that the email matches.
- Whatever the assertion says, the CRM applies that user's own record scope and field redaction (`scope_filter`, `redact()`). The CSP cannot widen what a user sees.

The trust that remains, that the CSP signs only for its own signed-in user, is inherent in any delegated model. It is limited by per-integration keys, the CRM's audit of every call with `sub` and `act`, and rate limits.

### 2.3 The CSP integration user

The CRM gets one non-person user for the CSP (seeded as `usr_csp_integration`, role `integration_csp`, inactive for sign-in). It is used for:

- batch sync and reconciliation (reads every account the CSP serves),
- processing change events,
- the three approved writes.

Its read scope is `all` for the objects in section 4. Its field classes are **COMMERCIAL only**: PHI, support content, engineering notes, call content and quota are never readable by it. Its write permission covers exactly the three operations in section 5. The CRM needs a new role for this; no existing role fits.

## 3. Conventions

| Topic | Rule |
|---|---|
| Format | JSON, UTF-8. Writes need `Content-Type: application/json`, otherwise 415 |
| Times | RFC 3339 in UTC (`2026-12-09T14:05:00Z`). Dates are `YYYY-MM-DD` |
| Money | `*_usd` numbers in US dollars. Where the CRM holds another currency it also returns `currency` and `amount` with `fx_rate` and `fx_date` (PRD 9.5) |
| Ids | CRM ids as today (`acc_`, `con_`, `sub_`, `ctr_`, `ren_`, `opp_`, `led_`, `usr_`, `prd_`, `arm_`, `onb_`, `hie_`). The CSP never invents CRM ids |
| Versions | Every record has `updated_at` and an integer `version` that increases on each change. Several CRM collections lack these today (Phase 0 risk D2): adding them is a CRM dependency |
| Redaction | Fields the caller may not read are returned as `null` and listed in `redacted_fields`. Restricted classes are not part of any schema at all |
| Paging | `limit` (1–200, default 50) and an opaque `cursor`; the response has `next_cursor` (null on the last page). Sorting is stable |
| Errors | `Error` schema: `code`, `detail`, optional `errors[]`, `request_id`. 400 malformed, 401 bad key or assertion, 403 the acting user may not do this, 404 no such record or not visible, 409 version conflict or idempotency mismatch, 415 wrong content type, 422 validation, 429 rate limited (with `Retry-After`), 503 CRM unavailable |
| Hidden vs missing | A record the acting user may not see returns **404**, not 403, on single-record reads, so ids cannot be probed. Writes on a visible record the user may not change return 403 |
| Rate limits | 20 requests per second per integration, burst 50. The CSP's client backs off on 429 |
| Request ids | The CSP sends `X-Request-Id`; the CRM echoes it and logs it |
| Idempotency | Writes need `Idempotency-Key` (8–128 chars). Same key and same body within 7 days returns the first result; same key with a different body returns 409 |

## 4. Read endpoints

| Endpoint | Returns | Context | Used for |
|---|---|---|---|
| `GET /meta` | Contract version, server time, enabled features (ownership flags) | any | Start-up checks, clock skew |
| `GET /me/access` | The acting user's **access grant**: visible account ids, readable field classes, role, grant `etag` and `expires_at` | user | Record and field filtering on cached data (P1-AD-09) |
| `GET /accounts` | Accounts page; filters `q`, `account_type`, `updated_since` | user, integration | Search fallback, sync |
| `GET /accounts/{id}` | One account, including hierarchy links and current CSM projection | user, integration | Customer 360 |
| `GET /accounts/{id}/hierarchy` | Parent, children and sponsor/site links with effective dates | user, integration | Hierarchy navigation (PRD 5.3) |
| `GET /accounts/{id}/contacts` | Contacts with their role on this account | user, integration | PRD 5.4 |
| `GET /accounts/{id}/subscriptions` | Subscriptions with product, quantity, dates, ARR | user, integration | PRD 6 |
| `GET /accounts/{id}/contracts` | Contracts (no document content) | user, integration | PRD 6, 9 |
| `GET /accounts/{id}/renewals` | CRM commercial renewals | user, integration | PRD 9.6 |
| `GET /accounts/{id}/arr-movements` | ARR movement ledger | user, integration | PRD 9.2–9.5 |
| `GET /accounts/{id}/usage` | Usage summary with `source` and `as_of` | user, integration | PRD 6, 7.3 |
| `GET /accounts/{id}/support-summary` | Ticket counts by severity and status, escalations, SLA breaches, median resolution time. **No ticket content** | user, integration | PRD 7.3 support inputs |
| `GET /accounts/{id}/onboarding` | Onboarding projects and milestones (status and dates only) | user, integration | PRD 10.1 references CRM onboarding |
| `GET /products` | Product catalogue | user, integration | PRD 6 |
| `GET /users` | CRM users: id, email, name, role, manager, active | integration | User matching and role suggestions |
| `GET /sync/{object}` | Batch pages ordered by `(updated_at, id)`, including tombstones | integration | [BATCH_SYNC_CONTRACT.md](BATCH_SYNC_CONTRACT.md) |
| `GET /sync/{object}/ids` | `id` and `version` for every record of that object | integration | Reconciliation |

## 5. Write endpoints (the only three)

### 5.1 `PUT /accounts/{id}/csm-assignment`

Projects the CSP-owned assignment (PRD 5.2). Context: integration, with `act` naming the CSP user who made the change.

- Body: `primary_csm_id` (CRM user id or null), `backup_csm_id`, `cs_team` (name), `effective_at`, `reason`, `assigned_by` (CRM user id), `assignment_version` (CSP's increasing number).
- The CRM sets `accounts.csm_id` to `primary_csm_id` and stores the rest in a read-only `cs_assignment` block. It records the change in its audit log and notifies as it does today when `csm_id` changes.
- The CRM rejects (422) a primary or backup CSM who is inactive or whose CRM role is not `csm` or `vp_cx`.
- If `assignment_version` is not greater than the stored one, the CRM returns 409 with the stored version, and the CSP drops its stale message.
- Once the `csm_assignment` ownership flag is `csp`, the CRM's own screens show `csm_id` read-only and its API refuses other writers.

### 5.2 `PUT /accounts/{id}/health-summary`

Projects the CSP's current health (PRD 14.2 "read-only health summary projection"). Context: integration.

- Body: `score` (0–100), `status` (Healthy, Monitor, At Risk, Critical), `crm_status` (Green, Yellow, Red, mapped per P1-AD-16), `trend`, `score_change`, `model_id`, `model_version`, `computed_at`, `csp_url`, `summary_version`.
- No category scores, factors or inputs are sent. The CRM links to the CSP for the explanation.
- The CRM stores it as the account's displayed health, marks `source: csp`, stops computing its own, and keeps it read-only. Older `summary_version` values get 409.

### 5.3 `POST /opportunities/expansion`

Creates a standard CRM Expansion opportunity from a CSP CSQL (PRD 9.7). Context: integration, with `act` naming the CSM.

- Body: `account_id`, `csql_id` (CSP id), `name`, `expansion_type` (Upsell, Cross-sell, Additional users, Additional sites), `product_ids`, `estimated_arr_usd`, `expected_close_date`, `business_need`, `qualification_notes`, `meddpic` (component → `unknown`/`identified`/`validated` with evidence text), `originator_id` (CSM's CRM user id), `primary_contact_id` (optional).
- The CRM creates an `Expansion` opportunity at stage `Qualification` and a lead with classification `CSQL` and status `Opportunity created`, linked to it, as its seed already does. The account must be a Customer (the CRM already enforces this). Assignment follows the CRM's `lead_assignment` rule for CSQL (`account_ae`).
- `Idempotency-Key` is the CSP's `csql_id`. A repeat returns 200 with the same `opportunity_id`, never a second opportunity.
- Response: `opportunity_id`, `lead_id`, `owner_id`, `stage`, `created_at`.
- After creation the CRM opportunity is authoritative. The CSP reads its progress through events and `GET /sync/opportunity`; it never edits it.

## 6. What the CSP must never do through this API

- Read PHI, support ticket content, engineering notes, call content or quota. These fields are not in the contract, and a contract test fails if a schema gains one.
- Edit any CRM-owned field (PRD 5.1, 14.2).
- Act as a user other than the one signed in, or call in `integration` context for a page a person is viewing.
- Store a CRM response field that the access grant says the user's role may not read, outside the cache rules in [SECURITY_AND_DATA_BOUNDARIES.md](SECURITY_AND_DATA_BOUNDARIES.md).

## 7. CRM-side dependencies (for guide Phase 3)

| # | Change in Fake-CRM | Why |
|---|---|---|
| C1 | Service keys per integration (hashed, two active) | Section 2.1 |
| C2 | Assertion verification: EdDSA public key per integration, claim checks, `jti` replay cache | Section 2.2 |
| C3 | `integration_csp` role and `usr_csp_integration` user; COMMERCIAL-only field classes; write rights for the three operations | Section 2.3 |
| C4 | `updated_at` and `version` on contracts, subscriptions, renewals, success plans, risk plays, ARR movements; indexes on `(updated_at, _id)` | Section 3; Phase 0 risk D2 |
| C5 | Tombstones for deleted or archived records | Batch sync |
| C6 | The read endpoints in section 4, all running `scope_filter` and `redact()` as the acting user | Section 4 |
| C7 | `GET /me/access` | P1-AD-09 |
| C8 | The three write endpoints, idempotency store, version checks | Section 5 |
| C9 | Ownership flags (`csm_assignment`, `health`, `success_plans`, `risk_plays`) that make the CRM side read-only | [OWNERSHIP_AND_MIGRATION_PLAN.md](OWNERSHIP_AND_MIGRATION_PLAN.md) |
| C10 | `csp` connector in the integrations registry with its field-ownership table; `accounts.external_ids.csp` | Phase 0 risk D5 |
| C11 | Support summary computed server-side from tickets, without content | Section 4 |
| C12 | Rate limiting on `/api/service/v1` | Section 3 |
| C13 | Count the projected backup CSM as "assigned" in `scope_filter` | [ROLE_MAPPING.md](ROLE_MAPPING.md) section 8, R2 |
| C14 | Manager scope for CS team leads who are not executives | [ROLE_MAPPING.md](ROLE_MAPPING.md) section 8, R3 |
