# Fake CRM: API and integration audit (Phase 0)

| | |
|---|---|
| Subject | `AllastairM/Fake-CRM`, `main` at `10da709` |
| Audited | 2026-12-08 |
| Sources | `src/crm/web/api.py`, `routes_*.py`, `app.py`, `services/integrations.py`, `docs/INTEGRATIONS.md` |
| Scope | Read-only. No endpoint was added or changed. |

## 1. Surfaces the CRM exposes

The CRM has three kinds of entry point:

1. **HTML routes** for people: about 65 GET and POST routes (74 route decorators in total, including the API and webhook) that render Jinja templates or redirect. Form POSTs need a session and a CSRF token.
2. **A small JSON API** under `/api/v1`, authenticated by the same browser session cookie.
3. **An inbound webhook**, `POST /api/v1/webhooks/{connector}`, authenticated by a shared secret.

Nothing in the CRM sends data out. There are no outbound webhooks, event streams, exports or scheduled pushes.

## 2. JSON API (`/api/v1`)

| Method and path | Returns | Notes |
|---|---|---|
| `GET /me` | Current user | |
| `GET /accounts?q=&page=&page_size=` | Paged account list, redacted | `page_size` capped at 200; record scope applied |
| `GET /accounts/{id}` | One account, redacted | Includes embedded `health` and `usage` |
| `GET /contacts/{id}` | One contact | |
| `GET /leads?classification=&page=` | Paged leads | |
| `GET /opportunities?stage=&page=` | Paged opportunities, redacted | |
| `GET /opportunities/{id}` | One opportunity | |
| `POST /opportunities/{id}/stage` | New stage, probability, forecast | Body `{stage, override_reason?, loss_reason?}`. JSON content type required, otherwise 415, so a cross-site form cannot call it. |

Every endpoint calls `current_user()`, so record scope and field redaction are applied exactly as in the UI. That is the right behaviour and should be kept for any CSP-facing endpoint.

### Gaps for a CSP

| Need | Status |
|---|---|
| Machine-to-machine authentication (API key, OAuth client credentials, signed JWT) | **Missing.** Session cookie only. |
| Acting on behalf of a specific CRM user, so scope and redaction still apply | **Missing** |
| List contacts per account, account hierarchy | Missing |
| Contracts, subscriptions, renewals, ARR movements | Missing |
| Health (read), health history, health write-back | Missing |
| Success plans, risk plays, tasks, activities | Missing |
| Support tickets, usage, document events | Missing |
| Onboarding projects and milestones | Missing |
| Users directory | Missing (only `/me`) |
| Incremental sync (`updated_since`, cursor, change feed) | **Missing.** Several collections have no `updated_at`. |
| Outbound events (account changed, renewal at risk, opportunity closed-won) | **Missing** |
| API versioning policy, OpenAPI contract published for clients | FastAPI generates `/openapi.json` automatically, but no contract is published or versioned for a client |
| Rate limiting | None |

## 3. Inbound webhook

`POST /api/v1/webhooks/{connector}` in `routes_admin.py`:

- Checks header `X-Webhook-Secret` against `WEBHOOK_SECRET` with `secrets.compare_digest`. If the secret is not configured, every call gets 401.
- Supports `intercom` (tickets) and `pendo` (document events). Anything else gets 404.
- Ingestion is idempotent. The key is `intercom:{id}:{updated_at}` or `pendo:{event_id}`, stored with a unique index in `sync_events`, and duplicate deliveries return the earlier event.
- Records that cannot be matched to an account, or carry an unknown severity, are stored as `failed` with the raw payload in `replay_payload`. An admin or `head_eng` can replay them from the Integrations page; replays are audited.
- A disabled connector rejects ingestion.

Weaknesses that matter if the CSP sends data in this way:

| # | Issue | Effect |
|---|---|---|
| W1 | One secret is shared by every connector | A leaked secret lets the holder post as any source |
| W2 | No HMAC body signature and no timestamp | A captured request can be replayed later; the body is not tied to the secret |
| W3 | `json.loads` has no error handling, and required keys (`id`, `event_id`) are read directly | Malformed input returns a 500 instead of a 400, and the failure is not logged in `sync_events` |
| W4 | No size limit or rate limit | |
| W5 | Only two connectors are wired | A CSP connector needs new CRM code |

## 4. Connector framework

`services/integrations.py` holds a registry of eight connectors. Each entry declares its direction, frequency, purpose and a field-ownership table, and `can_write_outbound()` blocks writes from the CRM into any field the CRM does not own.

| Connector | Direction | Status in code |
|---|---|---|
| Google Workspace | Inbound | Registry entry only (sign-in is a separate OIDC flow) |
| GitHub | Inbound | Registry entry only |
| Pendo | Inbound | **Webhook ingestion works** (document events); usage is seeded |
| Intercom | Two-way | **Webhook ingestion works** (tickets); outbound not built |
| Zoom | Two-way | Registry entry only |
| NetSuite | Two-way | Registry entry only |
| BambooHR | Two-way | Registry entry only |
| Qualtrics | Inbound | Registry entry only |

No vendor API is called. Connector state (`enabled`, `status`, `error_count`, `last_success_at`) lives in the `integrations` collection, and a connector is flagged stale after two days without a success.

The framework is a good fit for a CSP connector. Its ownership table, idempotency ledger, error queue, replay and enable/disable switch are all things a CRM ↔ CSP link needs. What is missing is a `csp` entry and the code behind it.

## 5. Identity and matching keys

| Key | Where | Use for the CSP |
|---|---|---|
| `accounts._id` (`acc_00001`) | CRM | Primary join key. Stable and deterministic in the seed. |
| `accounts.external_ids.{system}` | CRM | Where the CRM would keep the CSP's account id |
| `accounts.domain` | CRM | Fallback match; used by the Intercom ingest |
| `contacts._id`, `contacts.email` | CRM | Contact matching |
| `users.email` | CRM | Matching CSP users to CRM users; both can use Google sign-in |
| `users._id` | CRM | Owner fields (`csm_id`, `owner_id`) |

## 6. Integration options for the CSP

| Option | How it works | For | Against |
|---|---|---|---|
| **A. API pull + webhook push (recommended)** | The CSP reads the CRM through a new, versioned service API. The CRM sends change events to the CSP. The CSP writes back only health and a few CS fields through the same API. | Keeps CRM permissions in one place. Clear ownership. Each system keeps its own database. | Needs CRM work: service auth, more endpoints, outbound events |
| B. Shared MongoDB | The CSP reads and writes CRM collections directly | No CRM API work | Skips every permission and audit rule; couples the two schemas; impossible to change either system safely. Not recommended. |
| C. Nightly bulk export | The CRM dumps JSON or CSV and the CSP loads it | Simple | Stale data, bulk copies of PHI, no write-back |
| D. CSP as a module inside the CRM repo | Build CSP screens inside Fake-CRM | Reuses auth, permissions and data at once | Not a separate product. Conflicts with the separate `Fake-CSP` repo the user created. |

## 7. Minimum CRM changes a later phase will need

These are listed only so they can be scheduled. None were made in Phase 0.

1. Service-to-service authentication for the CSP, scoped to named API permissions and always tied to a CRM user or a declared service role, so `scope_filter` and `redact()` still apply.
2. Read endpoints for contracts, subscriptions, renewals, health and history, support tickets (without restricted content by default), usage, onboarding, users and account contacts.
3. `updated_at` on the collections that lack it, an index on it, and `updated_since` with a cursor on list endpoints.
4. Outbound change events, signed with HMAC and carrying a timestamp and event id, delivered with retry and recorded in a ledger like `sync_events`.
5. A `csp` connector in the registry, with a field-ownership table that names the CSP as owner of health and success data.
6. A health write-back endpoint, and turning the CRM's own health editing and recompute into read-only once the CSP owns health.
7. Hardened webhooks: a secret per connector, HMAC signatures, timestamp checks, 400 on bad JSON.
8. A persistent database for the demo, such as a free MongoDB Atlas cluster, so the two demos can stay in step.
