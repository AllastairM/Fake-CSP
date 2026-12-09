# Phase 1: security and data boundaries

| | |
|---|---|
| PRD | 8.4 (AI governance), 11.4 (durable work), 14.3 (integration security), 15.3 (regions), 15.4 (recovery), 15.5 (security and privacy) |
| Guide | Rules 3, 10, 11, 13, 14; Phase 1 work items 11, 12, 13 |
| Status | Draft for review. Describes controls to build; none of the production controls are verified |

## 1. Data classification

| Class | Examples | Owner | May be stored in the CSP? | May be sent to an AI provider? |
|---|---|---|---|---|
| **RESTRICTED: PHI** | `accounts.phi_notes`; tickets with `contains_phi` | CRM | **No** | **No** |
| **RESTRICTED: support content** | `support_tickets.content` | CRM (from Intercom) | **No.** Counts and severities only (support summary) | **No** |
| **RESTRICTED: engineering internal** | `support_tickets.engineering_notes` | CRM | **No** | **No** |
| **RESTRICTED: call and meeting content** | `activities.call_content`; recordings; transcripts | CRM | **No** | **No** |
| **RESTRICTED: quota and employee financial** | `users.quota_usd` | CRM | **No** | **No** |
| **CONFIDENTIAL: commercial** | ARR, billing status, contract values, ARR movements | CRM | Yes, in the cache; shown only to users whose grant includes COMMERCIAL | Only aggregated or banded (for example "ARR band 100k–250k"), never contract values, and only after approval (OI-06) |
| **CONFIDENTIAL: CS internal** | Renewal strategy, risk notes, escalation notes | CSP | Yes | Only after approval |
| **CONFIDENTIAL: customer contact** | Contact names, emails, phones | CRM | Yes, in the cache | Names and emails: **no**. Role labels only |
| **INTERNAL** | Account names, industries, products, health scores, tasks, playbook progress | CRM or CSP | Yes | Yes, once a provider is approved |
| **CUSTOMER-SUBMITTED** | Survey free-text answers | CSP | Yes | Only after approval, and never with respondent identity |

Restricted classes stay out of the CSP **by contract**: they are not in any API or event schema, and contract tests fail if they appear (P1-AD-08). If a later phase needs any of them, that needs a PRD-level decision, a classification review and a new contract.

## 2. Data minimization

- The CSP caches only the fields listed in [CSP_DATA_MODEL.md](CSP_DATA_MODEL.md) section 3. Anything else the CRM returns is dropped by the client's response model before storage.
- The support summary is computed in the CRM. Ticket text never leaves it.
- The CSP stores the CRM's `redacted_fields` list so that a later, more privileged reader cannot be served a value the cache never had.
- CSP-authored free text (notes, activities) is the CSP user's own writing. The UI warns against pasting PHI, and the audit log masks note bodies.
- Logs never contain request bodies, record content, tokens or assertions. They contain ids, actions, outcomes and timings.

## 3. Authentication and sessions

| Control | Design |
|---|---|
| User sign-in | Google OIDC with a CSP-specific OAuth client; `email_verified` required; optional hosted domain; no self-sign-up (see [ROLE_MAPPING.md](ROLE_MAPPING.md) section 2) |
| Development sign-in | Allowed only when `CSP_ENV` is not production. Production start-up refuses it (already built in PR #3) |
| Session | Signed cookie `csp_session`, `HttpOnly`, `Secure` in production, `SameSite=Lax`, 12-hour maximum, 30-minute idle timeout |
| CSRF | Token in the session, required on every form POST; JSON writes require `Content-Type: application/json` |
| Headers | Content-Security-Policy `default-src 'self'`, HSTS in production, `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options: DENY`, `Cache-Control: no-store` on account and admin pages |
| Service-to-service | Per-integration service key plus EdDSA acting-user assertion ([CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 2) |
| Webhooks | HMAC-SHA256 over `timestamp.body`, 5-minute window, event-id dedupe ([WEBHOOK_EVENT_CONTRACTS.md](WEBHOOK_EVENT_CONTRACTS.md) section 3) |
| Survey links | 32-byte random token; only its SHA-256 hash is stored; expiry required; one response per token unless the survey allows edits |

## 4. Secrets

| Secret | Held by | Rotation |
|---|---|---|
| `SECRET_KEY` (session signing) | CSP | Yearly or on suspicion; rotation signs everyone out |
| `GOOGLE_CLIENT_SECRET` | CSP | Per Google policy |
| `CRM_SERVICE_KEY` | CSP (plaintext), CRM (hash) | 90 days; two active keys allow overlap |
| `CRM_ASSERTION_PRIVATE_KEY` (Ed25519) | CSP only; CRM holds the public key | 180 days; CRM accepts two public keys during rotation, selected by `kid` |
| `CRM_EVENT_SECRET` | Both | 90 days; CRM signs with both during overlap |
| `MONGODB_URI` | CSP | Per database provider |
| AI provider key | CSP | Per provider; only after approval |

Demo: Render environment secrets. Production: AWS Secrets Manager, read at start-up, never written to disk or logs. No secret ever goes into GitHub, test fixtures, issue text or PR descriptions.

## 5. Transport and storage

- TLS 1.2 or later for every hop: browser to CSP, CSP to CRM, CRM to CSP, CSP to MongoDB, CSP to any AI provider. Production refuses a non-https `CRM_BASE_URL` (already built in PR #3).
- Encryption at rest: Atlas encryption at rest (demo); customer-managed KMS keys per region (production).
- Backups are encrypted and stay in the same region as the data.

## 6. Regional boundaries

The CRM assigns every account a `data_region` from its region (`US` and `CA` → `us-east-1`; `UK` and `EU` → `eu-west-1`, which is Ireland).

**Production design (P1-AD-17, approved 2026-12-09):**

| Layer | US cell (`us-east-1`) | EU cell (`eu-west-1`, Ireland) | Global |
|---|---|---|---|
| Application | `web` and `worker` services | `web` and `worker` services | — |
| Database | Accounts with `data_region = us-east-1` and all CSP records attached to them | Accounts with `data_region = eu-west-1` and their records | Directory only: users, roles, `home_region`, account → region routing, configuration (models, playbooks, surveys) |
| AI processing | US region endpoint | EU region endpoint | — |
| Backups | US | EU | Directory backed up in both |

- The CRM includes `data_region` in every event and record, so each cell syncs only its own accounts.
- A user whose home region differs from an account's region is served by the account's cell. Their browser is routed there; data is not copied to the user's home cell.
- Cross-region reports (company-wide GRR, NRR) are built from **aggregates** computed in each cell. Account-level rows do not cross regions.
- Cross-region replication and cross-region AI processing need explicit approval (PRD 15.3).

**Demo:** one instance and one database in one region. `data_region` is stored and shown, but not enforced. Demo data is synthetic, so nothing real crosses a boundary. The demo must not be described as region-compliant.

## 7. Durable background processing

Built on MongoDB collections, with no new queue technology (P1-AD-05).

| Mechanism | How it survives a restart |
|---|---|
| **Jobs** (`jobs`) | A job is a document. A worker claims it with an atomic `find_one_and_update` that sets `status: running` and a lease (`lease_expires_at` = now + 2 minutes), renewed while running. If the worker dies, the lease expires and another worker reclaims the job |
| **Retries** | Exponential backoff with jitter: 30 seconds × 2^attempt, capped at 1 hour; `max_attempts` per job kind (default 8). Then `dead` |
| **Dead letters** | `dead` jobs, outbox messages and inbox events show on the integration health page, with the error, and can be retried or cancelled by `cs_ops` or an admin. Every retry or cancel is audited |
| **Idempotency** | Every job kind is written to be safe to run twice. External effects carry an idempotency key (outbox) or a dedupe key (`automation_runs`, `notifications`) |
| **Outbox** | A CSP change that must reach the CRM writes the domain change and the outbox message in one MongoDB transaction (production). On mongomock (tests, no transactions) the outbox write follows the domain write, and a sweeper job re-creates missing messages from `projection_status: pending` records |
| **Schedules** (`schedules`) | One worker at a time holds the scheduler lease and enqueues due jobs with a `dedupe_key` of `name + scheduled time`, so a restart or two schedulers cannot double-enqueue |
| **Long workflows** | Playbook waits are stored as jobs with `run_after`, not sleeping threads. A restart loses nothing; the execution resumes when the job comes due |
| **Cancellation** | Queued jobs and waiting playbook steps can be cancelled; running jobs check a cancel flag between steps |
| **Permission at execution** | A job stores `run_as` and re-checks that user's permission and access grant when it runs (PRD 11.4) |

## 8. AI boundaries (Phase 6, recorded now)

- One `csp.services.ai` interface. Providers are adapters behind it, so a provider can change without redesign (guide Phase 6).
- Before any call, a policy step builds the input only from classes allowed in section 1 and records the classes sent (`ai_requests.field_classes_sent`).
- Processing runs in the account's data region. If the provider has no endpoint in that region, the feature is off for those accounts.
- Outputs are stored as `intelligence_insights` labelled "AI interpretation", with source references, model and version, and processing time. They never overwrite CRM records or verified CSP data, and they cannot trigger commercial changes (PRD 8.4).
- No provider is connected until one is approved (OI-06).

## 9. Audit

Audited: sign-in and sign-out, permission denials, CRM denials, every CSP-owned record change (with masked diffs), every outbox send and its result, CRM link changes, integration retries and cancellations, configuration changes, model and playbook publications, data exports, and administrator actions. Audit entries are append-only; no role can edit or delete them.

## 10. Threats considered

| Threat | Control |
|---|---|
| CSP used to see CRM data a user could not see in the CRM | All CRM reads are scoped by the CRM as the user or filtered by a CRM-issued grant; grants fail closed |
| Forged acting user | Signed, one-minute, single-use assertion bound to method and path; CRM checks user state and email |
| Stolen service key | Useless without the private assertion key; keys are per integration and rotated |
| Replayed webhook | Timestamp window plus event-id dedupe kept longer than the retry period |
| Restricted data copied into the CSP | Not in any contract; contract tests; the client drops unknown fields |
| Duplicate CRM opportunity from a retried CSQL | Idempotency key equals the CSQL id; CRM stores keys for 7 days; the CSP stores the returned opportunity id |
| Two systems editing one field | One owner per field ([OWNERSHIP_AND_MIGRATION_PLAN.md](OWNERSHIP_AND_MIGRATION_PLAN.md)); the CRM ownership flag makes the CRM side read-only |
| Lost work on restart | Durable jobs, leases, outbox (section 7) |
| Data leaving its region | Regional cells; aggregates only across regions; regional AI |
| Survey link guessing | 256-bit tokens, hashed, with expiry |
