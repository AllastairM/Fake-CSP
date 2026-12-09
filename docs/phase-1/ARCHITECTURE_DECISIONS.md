# Phase 1: architecture decisions

| | |
|---|---|
| Phase | 1: Architecture and data contracts ([implementation guide](../CLAUDE_CODE_IMPLEMENTATION_GUIDE.md)) |
| Inputs | [PRD v1.0](../PRD.md), [Phase 0 audit](../phase-0/), Fake-CRM `main` at `10da709` |
| Status | **Reviewed 2026-12-09.** The five decisions that needed approval are approved. Nothing here is implemented by this phase. |
| Written | 2026-12-09 |

This is the decision record for Phase 1. Each decision names the PRD section or guide rule it serves. Decisions that changed or interpreted an earlier approval were approved on 2026-12-09.

## 1. System context

```
                    Google OIDC (separate client per app)
                     │                        │
   CS users ──▶  Fake CSP (web + worker)    Fake CRM (web)  ◀── CRM users
                 │  own MongoDB             │  own MongoDB
                 │                          │
                 ├── REST (service key + signed acting-user assertion) ──▶  CRM service API /api/service/v1
                 │       reads: delegated user or the CSP integration user
                 │       writes: CSM assignment projection, health summary, CSQL opportunity
                 │
                 ◀── Webhooks (HMAC-signed change events, reference only) ──┤
                 │
                 └── Batch sync (paged updated-since reads, checkpointed) ──▶ CRM /sync endpoints
```

Neither app reads the other's database (guide rule 3, PRD 15.2).

## 2. Decisions

| ID | Decision | Why | Status |
|---|---|---|---|
| P1-AD-01 | Fake CSP is a separate repository, app, deployment, database, configuration and audit log | PRD 15.2; guide rule 2; Phase 0 recommendation 1 | Accepted (Phase 0) |
| P1-AD-02 | Stack: Python 3.12, FastAPI/Starlette, Jinja2, MongoDB via PyMongo, mongomock for tests, Authlib OIDC, pytest, ruff, pip-audit | PRD 15.1; guide section 2 | Accepted |
| P1-AD-03 | Layout follows the CRM: `config`, `db`, `security`, `audit`, `seed`, `services/`, `crm_client/`, `web/`, plus `worker/` for background work | Guide Phase 2 layout; one maintainer for two apps | Accepted |
| P1-AD-04 | Two processes from one codebase: `web` (HTTP) and `worker` (jobs, schedules, outbox, event processing). In the demo the worker may run inside the web process; its state is in MongoDB either way | PRD 11.4 and guide rule 13: work must survive restarts | Proposed |
| P1-AD-05 | Durable background work uses MongoDB collections (`jobs`, `outbox`, `event_inbox`, `schedules`) with leases, retries and dead-lettering. **No new queue technology** | Guide section 2 forbids a new queue without approval; MongoDB is enough for the expected volumes. See [SECURITY_AND_DATA_BOUNDARIES.md](SECURITY_AND_DATA_BOUNDARIES.md) section 7 | Proposed |
| P1-AD-06 | The CSP calls the CRM with two credentials: a per-integration **service key**, and a short-lived **signed acting-user assertion** (JWT, EdDSA, 60-second life, single use). The `X-Acting-User` header in the earlier draft is withdrawn | PRD 14.3: "Do not trust arbitrary user IDs supplied in request headers". See [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 2 | Accepted (approved 2026-12-09); replaces the skeleton draft |
| P1-AD-07 | Two CRM user contexts: the **signed-in user** for interactive reads, and a dedicated **CSP integration user** in the CRM for sync, reconciliation and approved writes. The integration user cannot read restricted field classes | PRD 14.3 needs a named CRM user context; batch sync needs a context that is not a person | Proposed |
| P1-AD-08 | The CSP keeps a **minimal display cache** of CRM records (`crm_*` collections), refreshed by events and batch sync. Restricted classes are never cached | PRD 5.1 allows a minimal cache; PRD 15.5 and Phase 0 risk D7 | Proposed |
| P1-AD-09 | The CRM stays the authority on **who may see which CRM record and field**. The CSP enforces that on its cache with an **access grant** fetched from the CRM per user (visible account ids and readable field classes), valid for 15 minutes, failing closed when stale | Avoids re-implementing CRM rules (Phase 0 section 6 of the architecture audit) while letting the CSP search and report over cached data | Proposed |
| P1-AD-10 | CSP-owned records that belong to an account (health, plans, playbooks, assessments, notes) are visible only to users whose access grant includes that account, then filtered by CSP role | PRD 2.2 record-level access; one visibility rule for both systems' data | Proposed |
| P1-AD-11 | Change events carry a record **reference and version only**. The CSP re-reads the record through the API | Keeps restricted data out of transit; makes out-of-order delivery harmless. See [WEBHOOK_EVENT_CONTRACTS.md](WEBHOOK_EVENT_CONTRACTS.md) | Accepted (Phase 0), revised |
| P1-AD-12 | Every CSP → CRM write goes through a transactional **outbox** and carries an `Idempotency-Key`. Retries never create a second record | PRD 9.7 and 14.4; guide Phase 3 gate (CSQL creation is idempotent) | Proposed |
| P1-AD-13 | Only three CSP → CRM write operations: CSM assignment projection, health summary projection, CSQL expansion opportunity. Anything else needs a new approved contract | PRD 14.2 | Accepted (PRD) |
| P1-AD-14 | The CSP owns **CSM assignments** (primary, backup, CS team) and projects them to `accounts.csm_id` in the CRM, where the field becomes read-only | PRD 5.2. This is new since Phase 0, which left assignment with the CRM | Accepted (PRD) |
| P1-AD-15 | Ownership moves from CRM to CSP **one capability at a time**, behind a CRM ownership flag, with import, shadow run, cutover and rollback steps | PRD 1.2 "one owner per data element"; guide rule 15. See [OWNERSHIP_AND_MIGRATION_PLAN.md](OWNERSHIP_AND_MIGRATION_PLAN.md) | Proposed |
| P1-AD-16 | Health uses the PRD's four statuses (Healthy, Monitor, At Risk, Critical) on a 0–100 scale. The projection to the CRM also sends a CRM colour (Green, Yellow, Red) so the CRM's existing screens and reports keep working | PRD 7.4; CRM `HEALTH_STATUSES` is Green/Yellow/Red | Accepted (approved 2026-12-09) |
| P1-AD-17 | Every account-scoped record carries the account's `data_region` (`us-east-1` or `eu-west-1`, from the CRM). Production runs one regional cell per data region; the demo runs one instance and only tags the region | PRD 15.3; CRM `domain.REGIONS`. See [SECURITY_AND_DATA_BOUNDARIES.md](SECURITY_AND_DATA_BOUNDARIES.md) section 6 | Accepted (approved 2026-12-09) |
| P1-AD-18 | AI processing goes through one CSP service interface. Only approved field classes are sent; restricted classes never are; processing happens in the account's data region | PRD 8.4 and 15.5; guide Phase 6 | Proposed |
| P1-AD-19 | Demo: Render web service and MongoDB Atlas free cluster, synthetic data only. Production: AWS (design only in this phase) | Phase 0 Q6; guide section 2 says Render is not the production pattern. See section 4 | Proposed |
| P1-AD-20 | Contracts live in `contracts/` in this repo and are the source of truth. Fake-CRM copies and implements them through its own PRs; both repos run contract tests | Phase 0 recommendation 5; Phase 0 risk R7 | Accepted (Phase 0) |
| P1-AD-21 | **CSP-D-014 (account write) is narrowed to CSP-owned account fields**: CSM assignment, CS team, CS segment, health model assignment and contact relationship context. CRM-owned account fields are not editable in the CSP | PRD 5.1 ("CSP must not independently edit"), 14.2 and acceptance criterion 17 ("CRM-owned fields are not editable in CSP"); guide rule 8. The note on CSP-D-014 asked for a field limit; this is that limit | Accepted (approved 2026-12-09); supersedes CSP-D-014 in PR #3 |

## 3. Request paths

**Interactive read of a CRM record (Customer 360):**
1. The user is signed in to the CSP with Google. Their CSP user record holds the matched `crm_user_id` (see [ROLE_MAPPING.md](ROLE_MAPPING.md)).
2. The CSP checks its CSP role for the page, then the access grant for the account.
3. It serves cached CRM fields the grant allows. If the cache is older than the freshness limit for that object (see [BATCH_SYNC_CONTRACT.md](BATCH_SYNC_CONTRACT.md) section 6), it calls the CRM as the user to refresh, and the CRM applies its own scope and redaction.
4. If the CRM refuses (403), the CSP shows "Access denied by the CRM", drops the cached copy from that user's view, and audits `crm_denied`.

**CSP-owned write that the CRM must know about (CSM reassignment):**
1. The CSP checks the user's CSP permission and access grant, writes the new assignment and history, and inserts an outbox message in the same transaction.
2. The worker sends `PUT /accounts/{id}/csm-assignment` as the CSP integration user, with the acting CSP user named in the assertion's `act` claim for the CRM's audit.
3. On success the outbox message is marked done. On failure it retries with backoff, then dead-letters and shows on the integration health page. The CSP's assignment stays authoritative throughout.

**CRM change:**
1. The CRM sends a signed event. The CSP verifies it, stores it in `event_inbox` (unique on event id) and answers 202.
2. The worker re-reads the record as the integration user, updates the cache if the version is newer, and raises CSP triggers (for example "subscription changed").

## 4. Demo and production infrastructure

| Concern | Demo (now) | Production (target; designed here, **not built or verified**) |
|---|---|---|
| Hosting | Render web service per app | AWS: ECS Fargate services `web` and `worker` per region, behind an ALB with AWS WAF |
| Database | MongoDB Atlas free cluster per app (Phase 0 Q6); mongomock in tests | MongoDB Atlas on AWS, one cluster per region, encryption at rest with customer-managed KMS keys |
| Regions | One instance; `data_region` recorded but not enforced | `us-east-1` cell and `eu-west-1` (Ireland) cell; data stored and processed in the account's region |
| Secrets | Render environment secrets | AWS Secrets Manager; rotated; never in the repo |
| Background work | Worker loop in the web process; state in MongoDB | Separate `worker` service; at least two tasks per region |
| Backups | Atlas free tier has no backup; demo data is re-seeded | Atlas continuous backup with point-in-time restore; daily snapshots kept 35 days |
| Recovery | None (synthetic) | Targets from PRD 15.4 to validate: RTO 2 hours, RPO 1 hour (PITR), restore tested each quarter |
| Monitoring | Render logs, `/healthz` | CloudWatch logs and alarms, structured JSON logs, uptime checks, integration-health alerts |
| Infrastructure as code | `render.yaml` | Tool not chosen yet (open item OI-07) |
| Data | Synthetic only | Real data only after a security review, data processing agreements and the Phase 10 gate |

The demo is not a production pattern (guide section 2). Nothing in the production column may be described as implemented until Phase 10 verifies it.

## 5. Open items raised by this document

| ID | Question | Recommended default |
|---|---|---|
| OI-01 | Approve P1-AD-06 (service key plus signed EdDSA assertion) instead of OAuth client credentials? | **Approved 2026-12-09.** Authlib already handles JWTs, so no new dependency. OAuth client credentials can replace the static key later without changing the assertion |
| OI-02 | Approve P1-AD-16's colour mapping: Healthy → Green, Monitor → Yellow, At Risk → Red, Critical → Red? | **Approved 2026-12-09** |
| OI-03 | Approve P1-AD-17: one regional cell per data region in production, with a global directory holding only user, routing and configuration data? | **Approved 2026-12-09** |
| OI-04 | Approve P1-AD-21: CSP-D-014 covers CSP-owned account fields only? | **Approved 2026-12-09.** The alternative needs a new PRD-level write contract |
| OI-05 | Are CSP accounts limited to CRM `account_type` Customer (plus their child sites), or do Former Customers and Partners appear too? | Customers and Former Customers; Former Customers read-only |
| OI-06 | Which AI provider, and is regional processing available for both regions? | Decide in Phase 6; until then the AI service is a stub |
| OI-07 | Infrastructure-as-code tool for AWS (Terraform or AWS CDK) | Decide in Phase 10; it is a new technology and needs approval |
