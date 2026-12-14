# Fake CSP V2 — Technical Architecture

| Field | Value |
|---|---|
| Version | 2.0 — working draft |
| Status | Draft for architecture review |
| Date | 2026-12-14 |
| Related product requirements | [V2 PRD](PRD.md) |

## 1. Purpose and approved direction

This document defines the proposed architecture for evolving Fake CSP V1 into a multi-tenant SaaS application with tenant-specific configuration.

**Approved direction: one separate MongoDB database per tenant, served by a shared application codebase and application deployment.** This is database-level logical isolation. It does not imply a dedicated MongoDB cluster or dedicated application infrastructure for every tenant.

The design preserves V1's CRM boundary, access-grant model, regional controls, audit behavior, durable background work and Customer Success capabilities.

## 2. Approved and proposed decisions

### Approved by product owner

| ID | Decision | Status |
|---|---|---|
| V2-AD-001 | Fake CSP V2 is multi-tenant SaaS | Approved |
| V2-AD-002 | Each tenant has a separate MongoDB database | Approved |
| V2-AD-003 | Shared application layer | Accepted interpretation of multi-tenant SaaS; deployment settled by CSP-D-111 (one shared deployment per region) |
| V2-AD-004 | A tenant may have one CSP database per region where residency requires it (tenant-region database topology) | Approved |
| V2-AD-005 | Each CSP tenant connects to its own separate CRM deployment through an adapter; Fake CRM remains single-company | Approved |

### Proposed technical decisions — require review

Renumbered from V2-AD-006 in V2 Phase 0 so they no longer reuse the ids of the approved V2-AD-004 and V2-AD-005 (§21).

| ID | Proposal | Rationale |
|---|---|---|
| V2-AD-006 | Separate control-plane database for tenant registry, membership and routing metadata | Central routing without mixing tenant business data |
| V2-AD-007 | Standard tenant databases may share a regional MongoDB cluster | Database isolation without multiplying cluster cost |
| V2-AD-008 | Server-side TenantContext and database provider perform tenant routing | Prevents arbitrary tenant/database selection |
| V2-AD-009 | Tenant receives a home region; region changes require controlled migration | Makes residency explicit and auditable |
| V2-AD-010 | Every request and job requires explicit tenant context | Missing context fails closed |
| V2-AD-011 | Tenant configuration is stored in that tenant's database | Prevents cross-tenant configuration bleed |
| V2-AD-012 | Platform support access is separate from tenant membership and uses time-bound grants | Prevents implicit support access |

## 3. System context

```text
                         ┌─────────────────────────────┐
                         │       Users / Browser       │
                         └──────────────┬──────────────┘
                                        │
                               Authentication
                                        │
                         ┌──────────────▼──────────────┐
                         │    Shared Fake CSP App      │
                         │  Web API + UI + Worker      │
                         └──────────────┬──────────────┘
                                        │
                         Resolve identity + membership
                                        │
                         ┌──────────────▼──────────────┐
                         │      Control Plane DB       │
                         │ Tenant registry / region /  │
                         │ database route / membership│
                         └──────────────┬──────────────┘
                                        │ trusted TenantContext
                    ┌───────────────────┼────────────────────┐
                    │                   │                    │
             ┌──────▼──────┐     ┌──────▼──────┐      ┌──────▼──────┐
             │ Tenant A DB │     │ Tenant B DB │      │ Tenant C DB │
             │ CSP records │     │ CSP records │      │ CSP records │
             │ config/audit│     │ config/audit│      │ config/audit│
             └──────┬──────┘     └──────┬──────┘      └──────┬──────┘
                    │                   │                    │
                    └───────────────────┼────────────────────┘
                                        │
                              Tenant-specific CRM
                                  integration
                                        │
                               ┌────────▼────────┐
                               │  Fake CRM API   │
                               │ or compatible   │
                               │ CRM deployment  │
                               └─────────────────┘
```

The control plane stores only the minimum metadata needed to identify and route a tenant. It must not become a shared store for tenant customer records, health scores, surveys, prompts, dashboards or other business data.

## 4. Tenancy model

### 4.1 Tenant identity

A tenant is an organization/workspace boundary. It has:
- Stable opaque tenant ID.
- Display name and lifecycle status.
- Home region.
- Database route reference.
- Provisioning and schema version state.
- Created/updated timestamps.
- Approved platform settings where applicable.

Tenant ID is not a database name and is never accepted as proof of authorization.

### 4.2 User identity and membership

A person has a platform identity and may belong to one or more tenants.

Proposed control-plane records:

**platform_users**
- Stable user ID.
- Verified identity-provider subject and verified email.
- Active/disabled status.
- Authentication metadata.

**tenant_memberships**
- User ID and tenant ID.
- Tenant role and membership status.
- Invitation and activation metadata.
- Created/updated timestamps.

Membership is checked on every tenant request. Tenant role and permissions are loaded after the active tenant is resolved. One person may be a CS administrator in one tenant and a read-only analyst in another.

V1 user records, CRM identity links and tenant-specific role assignments must be migrated. Proposed identity split: global login identity, tenant-specific CRM identity mapping.

### 4.3 Active tenant selection

1. User signs in through the configured identity provider.
2. Application loads active tenant memberships.
3. User selects a tenant if more than one is available.
4. Server validates membership and tenant status.
5. Server creates request-scoped TenantContext.
6. Tenant context is not trusted from a URL, form, header or cookie without revalidation.
7. Tenant switching invalidates the previous context and tenant-specific cached state.
8. A request without valid active tenant context fails closed.

The UI may carry an active-tenant hint for navigation, but the server revalidates it against authenticated membership.

## 5. Database-per-tenant model

### 5.1 Physical layout

Approved baseline:
- One MongoDB database per tenant.
- Separate control-plane database for tenant registry and membership metadata.
- Regional MongoDB clusters/cells selected by tenant placement.
- Multiple tenant databases may share one regional cluster.
- No tenant business collections in the control-plane database.

Illustrative layout:

```text
csp_control
  tenants
  platform_users
  tenant_memberships
  platform_audit

Regional cluster: US
  csp_tenant_<opaque-id-A>
  csp_tenant_<opaque-id-B>

Regional cluster: Ireland
  csp_tenant_<opaque-id-C>
```

Database names are generated by the platform from opaque IDs, never supplied by users. Connection secrets are stored in a secrets manager; the registry stores only a secret reference and non-secret routing metadata.

**Isolation clarification:** separate databases on one cluster provide database-level separation but share cluster compute, infrastructure and some failure domains. Dedicated cluster per tenant is not part of the approved baseline. It may be considered later for contractual, regulatory or scale requirements.

### 5.2 Tenant database contents

The tenant database contains tenant CSP data:
- CRM user mappings and CRM access grants.
- CRM cache collections.
- CSM assignments and teams.
- Health models, scores and score history.
- Customer Intelligence configuration, prompts, results and feedback.
- Activities, tasks, success plans, playbooks and automation.
- Surveys, immutable survey versions, distributions and responses.
- Dashboards, report preferences and saved views.
- Integration inbox/outbox, sync checkpoints and jobs.
- Tenant audit log.
- Configuration drafts, published versions and history.

The collection-by-collection migration inventory will classify every V1 collection. Tenant ID may also be retained on documents for audit and correlation, but the database boundary is the primary isolation control.

### 5.3 Control-plane contents

The control plane contains only platform-operational metadata:
- Tenant registry and lifecycle state.
- Tenant-to-region and tenant-to-database route.
- Secret references, not secret values.
- Global user identity.
- Tenant memberships and invitations.
- Provisioning and migration job state.
- Platform-level audit events.
- Platform support grants and expiry.
- Global platform feature availability.

No CRM records, account data, survey responses, health scores, prompts containing tenant content or AI outputs belong in the control plane.

### 5.4 Database connection management

Implement a tenant-aware database provider:
- Resolve tenant route through the trusted control plane.
- Resolve referenced secret through a secrets manager.
- Reuse MongoClient instances by cluster/connection identity, not one new client per request.
- Select tenant database only after membership and tenant status validation.
- Bound and monitor connection pools.
- Refresh or evict cached routes/credentials on suspension, region migration or secret rotation.
- Never expose database names, URIs or credentials to the browser.
- Avoid unbounded MongoClient creation as tenant count grows.
- Provide explicit lifecycle management and health checks.

Production must not have an implicit default tenant database. Development may use a clearly isolated single-tenant fixture mode.

## 6. Request and authorization pipeline

Every authenticated tenant request follows this sequence:

1. Authenticate the user.
2. Resolve the active-tenant hint.
3. Load tenant registry record from the control plane.
4. Confirm tenant is active and not suspended/deprovisioning.
5. Confirm active membership.
6. Build immutable request-scoped TenantContext.
7. Resolve tenant database through the database provider.
8. Load tenant role and permissions.
9. Apply existing CRM access-grant and object/field authorization rules.
10. Execute service operation using only the TenantContext database handle.
11. Audit security-sensitive operations with tenant ID and request ID.
12. Discard request-scoped context.

No route or service may independently open a database using an unvalidated tenant ID.

Conceptual context:

```python
@dataclass(frozen=True)
class TenantContext:
    tenant_id: str
    region: str
    database: Database
    membership_id: str
    user_id: str
    tenant_role: str
    request_id: str
```

This is an architectural contract, not a mandate to use this exact class shape.

Authorization remains layered:
- Authentication: who is the user?
- Tenant membership: may this user enter this tenant?
- Tenant role: what CSP capabilities may the user use?
- Record scope: which CSP-owned records may they access?
- CRM access grant: which CRM records and objects may they see?
- Field class: which CRM fields may be displayed or processed?
- AI source policy: which permitted fields may enter an AI request?

Passing one layer does not imply passing the others.

## 7. Tenant context propagation

Tenant context must be explicit in HTTP requests and service calls, background jobs and schedules, webhook processing, CRM sync and reconciliation, outbox delivery and retries, survey distribution, AI processing, exports and reports, notifications, file/object storage, cache keys and monitoring/audit events.

Background work persists tenant ID and job type. The worker re-resolves the registry, verifies tenant state and region, and opens the correct database. A job must never infer tenant from ambient global state or a previous job.

Webhook endpoints resolve tenant integration credentials through an unambiguous endpoint/credential mapping and verify signatures before storing events. Tenant identity from an unsigned payload is not trusted.

## 8. Cache, files, search and analytics

**Cache**
- Every cache key includes tenant ID and region.
- Values are never reused across tenants.
- Tenant switching clears browser and server-side tenant context.
- Authorization-sensitive results include user/permission context or are reauthorized before use.
- Invalidate on membership, role, CRM access grant, tenant status and configuration changes.

**Files and exports**
- Object keys include opaque tenant namespace and region.
- Check access before upload, download, export or deletion.
- Signed URLs are short-lived and tenant-scoped.
- Temporary exports expire and are cleaned up.
- Export audit records live in tenant audit; platform logs contain identifiers and outcomes only.

**Search and reporting**
- Search indexes are tenant-specific or partitioned with mandatory tenant filters enforced below the application query layer.
- Dashboard widgets execute against the active tenant database.
- Shared dashboards share definitions only, never the creator's access grant.
- Cross-tenant reporting is out of V2 scope.

## 9. Regional placement and data residency

V1 defines regional cells for US and Ireland and includes checks that prevent account data from being stored in the wrong cell. V2 must reconcile this model with tenant-level database isolation.

**Approved regional model: a tenant may have multiple region-specific databases.** Where a tenant has customers or records subject to different residency requirements, CSP stores the corresponding regional customer data in the appropriate regional database. This preserves V1's US/Ireland account-level residency intent while retaining database-per-tenant isolation.

Implementation requirements:
- The database routing key is the authenticated tenant plus the authoritative account/customer region, not a user-supplied region parameter.
- A tenant may therefore map to one or more tenant databases, each hosted in its approved region. Database names remain opaque and are generated by the platform.
- Account/customer region is sourced from the CRM contract or a controlled, audited mapping. If region is missing, ambiguous or invalid, the operation fails closed or enters an approved remediation queue; it must not silently default to another region.
- Regional data partitions, indexes, backups, files, exports, search indexes, caches, jobs and AI processing must preserve the same boundary.
- Cross-region aggregation is permitted only for explicitly approved, residency-safe metrics and metadata. It must not move underlying restricted customer records across regions.
- Global identity and minimal routing metadata may reside in the control plane only after a data-classification and residency review. The control plane must not hold customer business content.
- Region changes require a controlled, audited migration with reconciliation and approval. No automatic cross-region replication of tenant business data is assumed.

This is a tenant-plus-region database topology, not a single database for the whole tenant. Each database is still dedicated to exactly one tenant and one region.

## 10. CRM integration architecture

CRM remains the source of truth for accounts, contacts, hierarchy, products, contracts, subscriptions, renewals, ARR movements and opportunities. CSP owns CSM assignments (with approved projection), teams, health models and scores, activities, success plans, playbooks, automation, surveys, Customer Intelligence and dashboards.

Each tenant owns its CRM base URL/connection identifier, service credential reference, CSP signing key reference, event signing secret reference and rotation metadata, CRM integration-user identity, contract version, sync checkpoints, reconciliation state, event inbox/outbox, mappings and integration health.

Secrets are tenant-specific and stored outside MongoDB in a secrets manager. The tenant database stores references and non-secret metadata only.

**Approved connectivity direction:** each CSP tenant has its own CRM connection configuration and connects through a CRM adapter to a separate CRM deployment implementing the existing service API contract (or a compatible CRM service). Fake CRM V1 remains single-company; Fake CSP V2 does not make Fake CRM multi-tenant. The adapter owns endpoint configuration, credentials, contract compatibility, retries, rate limits, event verification and region-aware routing. Where the CSP tenant has multiple regional data partitions, the adapter must preserve CRM account-region boundaries and ensure synchronization, events and write-backs are routed to the matching tenant-region database. CSP never connects directly to a CRM database. A future shared tenant-aware CRM service is explicitly out of scope and requires a separate architecture decision.

## 11. Configuration architecture

### 11.1 Configuration domains

Configuration is tenant-owned and stored in that tenant's database:
- Health models and signal mappings.
- Survey definitions, question libraries and distribution rules.
- Customer Intelligence prompts, source allowlists and output schemas.
- Dashboard definitions, widget layouts and metric selections.
- Tenant preferences and approved module settings.
- Later: playbook templates and automation definitions.

### 11.2 Common lifecycle

```text
Draft
  |
  v
Validate ---- invalid ----> Return field-level errors
  |
 valid
  v
Test / Preview
  |
  v
Publish (permission + optional approval)
  |
  v
Immutable Published Version
  |
  +--> Activate
  +--> Compare versions
  +--> Roll back to prior valid version
```

All configurable modules use shared lifecycle metadata and services.

Conceptual configuration metadata:
- Stable configuration ID.
- Tenant ID for audit/correlation; database boundary remains primary isolation.
- Configuration type and name.
- Draft payload and schema version.
- Published version reference.
- Status.
- Creator/updater and timestamps.
- Validation/test results.
- Approval metadata where required.

Published versions are immutable. Rollback creates a new activation event referencing a prior version; it does not rewrite history.

### 11.3 Validation

- JSON Schema or typed validators validate structure.
- Domain validators enforce business invariants.
- Signal, metric, variable and action references resolve against approved registries.
- Resource limits bound rule complexity, query size, widget count and execution time.
- No arbitrary executable expressions.
- Configuration schema versions support migration and backward compatibility.
- Unmigratable or invalid configuration is quarantined and cannot be activated.

### 11.4 Module-specific architecture

**Health scoring:** reuse V1 model/version concepts; add controlled signal registry with type, source, data classification, freshness and availability metadata; use deterministic bounded rule DSL; simulate before publishing; tie score history to exact model version.

**Surveys:** reuse immutable published versions; keep question libraries tenant-owned; responses point to exact published version; validate branching graphs for unreachable nodes, cycles and invalid references; preserve anonymous-response separation.

**Customer Intelligence:** platform-owned safety instructions remain separate from tenant-authored instructions; compose prompts from approved template, tenant configuration and authorized source context; enforce output schema and source-reference validation; store provider/model, prompt version, source identifiers, processing region, result status and timestamps; do not persist prohibited source content in prompt logs or telemetry; external providers remain disabled until approved.

**Dashboards:** canonical metric registry defines metric ID, calculation, source, aggregation, dimensions, filters, permission requirements and freshness; widgets reference metric IDs, not raw fields or arbitrary query text; use controlled visualization catalog; enforce viewer permissions at query time; bound queries and cache by tenant and authorization context.

## 12. Tenant provisioning and lifecycle

Provisioning is idempotent and durable:

1. Validate tenant request and region.
2. Create tenant registry record in provisioning state.
3. Resolve approved regional cluster.
4. Create tenant database and apply indexes/validators.
5. Apply tenant schema migrations.
6. Seed roles, baseline configuration and starter templates.
7. Create initial tenant owner membership/invitation.
8. Create secret references and integration placeholders.
9. Run database, index, authorization and residency checks.
10. Mark tenant active only after required steps pass.

Failures leave a recoverable provisioning record; retries resume safely. Partially provisioned tenants are inaccessible.

Suspension blocks login/tenant requests and tenant jobs while preserving data. Deprovisioning requires retention, export, approval and deletion policy. Deletion is idempotent and audited.

## 13. V1 migration and data transition

V2 must not assume V1's current database can simply be reused as a tenant database without review.

Required work:
- Inventory every V1 collection, index, validator, TTL rule and background job.
- Classify collections as tenant business data, tenant operational data, global identity or platform control-plane data.
- Define how the existing single-company dataset becomes the first tenant.
- Migrate users and CRM identity links without conflating global login identity with tenant-specific CRM identity.
- Preserve record IDs where safe and required by CRM contracts.
- Preserve audit history, timestamps, survey response/version references, health model versions and score history, revenue closed-period rules, idempotency keys, inbox/outbox state and job leases.
- Rebuild indexes and validators in every tenant database.
- Reconcile counts, hashes, references and key business totals.
- Provide rollback and read-only cutover plan.

Migration is resumable and idempotent. Old and new application versions must not write concurrently to the same logical records without an explicit dual-write protocol.

Proposed strategy:
1. Freeze V1 baseline and create verified backup.
2. Provision first tenant database.
3. Copy V1 data using a versioned migration tool.
4. Transform identity and tenant-specific settings.
5. Rebuild indexes and validators.
6. Run integrity checks and application regression tests.
7. Run a read-only verification period.
8. Switch routing to tenant database.
9. Retain original database read-only for an approved rollback window.
10. Decommission legacy database only after owner approval.

## 14. Availability, backup and recovery

- Every tenant database is included in region-appropriate backup policy.
- Restore can target one tenant without restoring other tenants.
- Backup metadata maps tenant ID to database, cluster, region and backup point.
- Restore targets an isolated database before routing is switched.
- Validation checks indexes, validators, schema version, counts, hashes and application smoke tests.
- Control-plane backup and recovery is independent and coordinated with tenant database recovery.
- Restore must not overwrite another tenant's database.
- RPO/RTO targets are product decisions and must be validated at realistic volume.
- Shared-cluster failure remains a shared failure domain; database-per-tenant is not cluster-level availability isolation.

## 15. Security and threat model

Explicitly test:
- Tenant ID substitution in URL, form, header, cookie, API or job payload.
- User with tenant A membership attempts to access tenant B.
- Different roles for the same user across tenants.
- Stale session or cache after tenant switch.
- Database routing cache returns the wrong database.
- Webhook replay, spoofing or tenant misrouting.
- Background job retries under wrong tenant context.
- Search, export, file, analytics or AI cache leaks.
- Platform support access without an active grant.
- Provisioning race creates duplicate or incorrectly routed databases.
- Restore targets the wrong database.
- Prompt injection attempts to bypass system policy.
- Secrets leak through logs, exceptions or audit details.

Required controls:
- Fail closed on absent or invalid tenant context.
- Central tenant database provider; no direct route-level database selection.
- Membership and tenant status checked on every request.
- Separate platform and tenant authorization.
- Secrets manager references and rotation.
- TLS and encryption at rest.
- Tenant and platform audit events.
- Tenant-aware rate limits and resource controls.
- Redacted structured logs.
- Security tests at service, API, worker, integration and restore layers.

## 16. Observability

Include non-sensitive correlation fields: opaque tenant ID, region, request/job/event ID, operation/outcome, duration/retry count and schema/config version where relevant.

Do not log customer content, credentials, signed assertions, prompt source text or restricted CRM fields.

Monitor provisioning failures and duration, tenant database connectivity and pool pressure, job queue depth and retries by tenant, CRM sync freshness and reconciliation failures, configuration validation/publish failures, AI latency/refusal/schema-validation, survey distribution failures, dashboard query latency, backup freshness and restore-test status.

## 17. Performance and scale

Database-per-tenant adds routing, connection management, migration, backup and monitoring complexity as tenant count grows.

Implementation must:
- Reuse cluster clients; do not create a MongoClient per request.
- Bound per-tenant and per-cluster connection pools.
- Avoid loading all tenant databases into memory.
- Support lazy client/database resolution.
- Monitor active tenant count, pool utilization and latency.
- Apply indexes in every tenant database.
- Test many small tenants and a few large tenants.
- Define noisy-neighbor controls at tenant and cluster level.
- Document when a tenant may require a dedicated cluster; do not silently provision one.

## 18. Proposed repository structure

Illustrative; final layout should follow existing conventions:

```text
src/csp/
  tenancy/
    context.py
    registry.py
    membership.py
    routing.py
    provisioning.py
    lifecycle.py
  db/
    provider.py
    migrations/
  config_studio/
    lifecycle.py
    schemas.py
    validation.py
    versions.py
  services/
    ...
```

Refactor the existing database module behind a tenant-aware provider rather than replacing it wholesale. Existing services should receive database handles through explicit dependency injection or a service context. Avoid module-global tenant database state.

## 19. Test strategy and release gates

**Unit tests**
- Registry lookup and validation.
- Membership resolution and role differences.
- Database routing and cache eviction.
- Provisioning idempotency and failure recovery.
- Configuration schema/domain validation.
- Version publish and rollback.
- Tenant-scoped cache-key generation.

**Integration tests**
- Two tenant databases on one regional cluster.
- Same user in multiple tenants with different roles.
- Concurrent requests for different tenants.
- Tenant switching during active session.
- Tenant-specific CRM credentials and event signatures.
- Tenant-bound worker jobs and retries.
- Tenant-specific export, file and AI context.
- Per-tenant backup and restore.
- V1 migration into first tenant.

**Security tests**
- Cross-tenant IDOR sweep across every route.
- Missing tenant context.
- Forged tenant header or query parameter.
- Cache contamination.
- Webhook misrouting and replay.
- Background-job tenant substitution.
- Support access without grant.
- Restore target mismatch.

**Release gates**
- No cross-tenant access test failures.
- V1 regression suite passes in tenant database architecture.
- Migration reconciliation passes.
- Provision/suspend/restore/deprovision workflows tested.
- Regional residency model approved and verified.
- Production secrets, TLS, backups, monitoring and recovery verified.
- AI provider and processing policy approved before external providers are enabled.

## 20. Open architecture decisions

1. Regional routing contract: authoritative source for account region, handling of missing/changed region, and the narrowly permitted cross-region aggregate data. **Partly settled:** the CRM account's `data_region` is the routing key and a missing region fails closed (CSP-D-112). The permitted cross-region aggregates remain open (V2 Phase 0 D-11).
2. Control-plane deployment: one global control plane or regional control-plane instances with minimal global directory. **Settled:** one global control plane with minimal identity, membership and routing metadata, and one shared application deployment per region (CSP-D-111).
3. MongoDB topology: shared regional Atlas clusters with separate tenant databases (proposed default) or dedicated clusters for selected tenants.
4. Global identity provider and user directory; tenant-specific CRM identity mappings are required.
5. Direct publish by tenant administrators or two-person approval for selected configuration types.
6. Tenant backup/restore objectives: RPO, RTO, retention and restore cadence.
7. Support access: approval workflow, grant duration, permitted operations and tenant notification.
8. V1 migration and cutover: first-tenant identity and legacy database retention window. **Partly settled:** V1 user ids are kept as tenant user ids and V1 `is_admin` becomes tenant administrator (CSP-D-114). The legacy database retention window remains open.
9. External AI processing: approved providers, data classifications, regional processing and retention.

## 21. Decision log

| ID | Decision | Status |
|---|---|---|
| V2-AD-001 | Multi-tenant SaaS | Approved by product owner |
| V2-AD-002 | Separate MongoDB database per tenant | Approved by product owner |
| V2-AD-003 | Shared application layer | Accepted interpretation; deployment details to be reviewed |
| V2-AD-004 | Tenant may have one CSP database per region where residency requires it (tenant-region database topology) | Approved by product owner |
| V2-AD-005 | Each CSP tenant connects to its own separate CRM deployment through an adapter; Fake CRM remains single-company | Approved by product owner |
| V2-AD-006 onward | Technical implementation proposals in §2 | Proposed; review required before implementation |
| CSP-D-111 | One shared application deployment per region; global control plane with routing metadata only (V2 Phase 0 D-01) | Approved by product owner 2026-12-14 |
| CSP-D-112 | CRM account `data_region` is the routing key; missing region fails closed (D-02) | Approved by product owner 2026-12-14 |
| CSP-D-113 | Home region holds tenant-wide data; published configuration copied to each regional database (D-03) | Approved by product owner 2026-12-14 |
| CSP-D-114 | V1 users become tenant members with their ids kept; `is_admin` becomes tenant administrator (D-04) | Approved by product owner 2026-12-14 |
| CSP-D-115 | In-repo schema migration runner with a `schema_migrations` record per tenant database (D-05) | Approved by product owner 2026-12-14 |

## 22. References

- [V1 PRD](../PRD.md)
- [V1 architecture decisions](../phase-1/ARCHITECTURE_DECISIONS.md)
- [V1 data model](../DATA_MODEL.md)
- [V1 security model](../SECURITY.md)
- [V1 data residency](../phase-10/DATA_RESIDENCY.md)
- [V1 backup and recovery](../phase-10/BACKUP_AND_RECOVERY.md)
- [V1 release readiness](../phase-10/RELEASE_READINESS_REPORT.md)
