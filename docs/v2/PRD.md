# Fake CSP V2 — Product Requirements Document

| Field | Value |
|---|---|
| Version | 2.1 — working draft |
| Status | Draft for product-owner review; the [PRD change addendum of 2026-12-21](../changes/2026-12-21-approved-prd-change-addendum.md) is reconciled in §5.8 |
| Date | 2026-12-21 (2.0: 2026-12-14) |
| Related architecture | [V2 Technical Architecture](TECHNICAL_ARCHITECTURE.md) |

## 1. Executive summary

Fake CSP V2 evolves the accepted V1 application into a configurable, multi-tenant Customer Success Platform delivered as SaaS.

V1 established the core post-sale operating system: Customer 360, customer health, Customer Intelligence, revenue and renewals, expansion signals and CSQLs, success plans, playbooks, automation, surveys, reporting, saved views, exports, CRM synchronization, audit history and regional deployment configuration.

V2 has two connected objectives:

1. **SaaS foundation:** multiple independent organizations use one shared Fake CSP application while each tenant's CSP data resides in its own MongoDB database.
2. **Customer-configurable product:** authorized tenant administrators adapt the CSP to their Customer Success operating model without custom code or engineering intervention.

V2 is an evolution of V1, not a rewrite. Existing capabilities remain supported unless a documented migration or replacement is approved.

## 2. Product vision and goals

Provide a configurable post-sale operating system that helps Customer Success organizations improve adoption, customer outcomes, retention and expansion—and gives CS leaders the controls to make those practices repeatable.

Goals:
- Support multiple organizations in one SaaS application with strict tenant data isolation.
- Provision an independent CSP workspace for every tenant.
- Let tenant administrators configure core CSP modules through guided interfaces.
- Standardize configuration validation, testing, publishing, version history and rollback.
- Preserve V1 workflows, metric definitions and data semantics.
- Make AI-assisted capabilities transparent, permission-aware, auditable and controllable.
- Avoid arbitrary code execution and unsafe data access.

Success measures:
- A new tenant can be provisioned without manually creating collections or editing application configuration.
- A tenant administrator can configure, test and publish a health model, survey, Customer Intelligence prompt and dashboard without code changes.
- Changes for one tenant never alter another tenant's configuration or experience.
- A tenant can be restored without restoring or exposing another tenant's data.
- V1 regression tests pass after migration.
- Tenant switching cannot expose stale data or permissions from the previous tenant.
- Every published configuration has a version, publisher, timestamp and rollback path.
- AI uses only approved sources and respects user permissions and tenant policy.

Quantitative targets for provisioning time, performance, availability, adoption, RPO and RTO must be agreed before the production release gate. Do not invent production SLAs during implementation.

## 3. Users and personas

**Tenant Owner:** owns the CSP workspace, manages tenant administrators and high-level settings.

**Tenant Administrator / CS Operations:** manages users, teams, roles, integrations and configuration; builds and publishes health models, surveys, prompts and dashboards.

**CS Leader / Manager:** defines team practices and reviews portfolio health, retention, renewal and expansion performance. CS Leaders, CS Managers and CS Operations have full access to every CSP capability on every account; only tenant administration (users, integration credentials, audit) needs the administrator flag (CSP-D-170).

**Customer Success Manager:** manages assigned accounts, activities, success plans, playbooks and customer outcomes.

**Analyst / Read-only User:** views authorized customer and performance information without configuration privileges, except surveys: every CSP user may perform every survey action (CSP-D-172).

**Sales:** has no access to the CSP (CSP-D-171). Sales follows expansion through the CRM's Expansion opportunities and reviews survey results read-only in the CRM for their assigned accounts (CSP-D-173).

**Platform Operations Administrator:** provisions, suspends and deprovisions tenants; manages regional placement and platform health. This role does not automatically grant access to tenant business data.

**Platform Support Operator:** performs approved, time-bound, audited support actions.

Platform roles are separate from tenant roles. A platform administrator is not implicitly a tenant administrator.

## 4. Product principles

1. Tenant identity and authorization are resolved server-side; client-supplied tenant identifiers are never trusted as authorization.
2. One owner per data element. Fake CRM remains the commercial source of truth; Fake CSP owns the post-sale operating layer.
3. Business administrators use validated configuration, not arbitrary scripts or queries.
4. Configuration is tested and reviewed before it affects live workflows.
5. Health scores and AI insights show their drivers, sources and limitations.
6. AI assists; it does not silently overwrite verified customer or commercial records.
7. Tenant membership, role permissions, CRM access grants and field-level controls all apply.
8. Tenant placement and AI processing respect approved data-residency requirements.
9. V2 preserves V1 behavior unless an explicit change and migration are approved.
10. Missing tenant context, invalid configuration or unresolved authorization fails closed.

## 5. V2 scope

### 5.1 Multi-tenant SaaS foundation — required

- Shared application deployment serving multiple tenants.
- Tenant registry and lifecycle management.
- Separate MongoDB database per tenant-region pair where a tenant has data residency requirements in multiple regions; a tenant with data in one region has one tenant database.
- Tenant membership, tenant-specific roles and active-tenant selection.
- Secure tenant switching.
- Tenant-scoped configuration, integrations, audit history and operational settings.
- Provisioning, suspension, restoration and deprovisioning workflows.
- Regional placement and database routing.
- Platform operations separated from tenant administration.

### 5.2 Configuration Studio — required

A common administration experience for configurable CSP modules. Standard lifecycle:

**Create draft → Validate → Test / Preview → Approve where required → Publish → Monitor → Roll back**

Common capabilities:
- Draft and published versions.
- Validation with actionable errors and warnings.
- Preview or simulation using synthetic, sampled or explicitly authorized data.
- Immutable published versions.
- Version comparison and change history.
- Rollback to a previous valid version.
- Audit events for create, edit, validate, test, publish, archive and rollback.
- Permissions for create, approve and publish.
- Safe defaults and starter templates.
- Versioned export/import packages with validation.
- No arbitrary Python, JavaScript, SQL or executable expressions.

Configuration is tenant-wide by default. Team-level overrides and user-level personalization are not assumed; they require explicit precedence rules and cannot bypass tenant policy.

### 5.3 Health Score Studio — required

Extend V1's versioned health-model capability with an administrator-friendly builder.

Administrators can:
- Create and maintain multiple health models.
- Define categories, subcategories, weights, criteria, thresholds and missing-data behavior.
- Select approved signals from a controlled signal catalog.
- Apply models to supported segments, products or lifecycle stages.
- Preview scores and compare proposed models with the active model.
- Identify accounts whose score or status would change.
- Publish, version and roll back models.
- Start from templates without changing the live model until publication.

Requirements:
- Validate weights, thresholds and rule references.
- Explicitly handle missing, stale or unavailable signals.
- Same inputs and model version produce deterministic scores.
- Score history retains the model version used.
- No arbitrary code or direct database query in scoring rules.
- Model changes do not silently rewrite historical score records.

### 5.4 Survey Studio — required

Extend V1 surveys and immutable published survey versions.

Every CSP user can (CSP-D-172; sends go only to accounts the user can see):
- Create surveys from templates or from scratch.
- Maintain a reusable question library.
- Configure supported question types, required fields, answer options and validation.
- Configure supported branching and skip logic.
- Configure NPS, CSAT, CES and custom scoring where supported.
- Configure tenant branding, introduction and completion messages.
- Configure distribution triggers and eligible audiences using approved data and permission scopes.
- Preview desktop and mobile respondent experiences.
- Publish immutable versions, pause a survey, and retire old versions.
- Review response rates and survey analytics.

Requirements:
- Published versions are immutable.
- Each response references the version shown to the respondent.
- Anonymous behavior is explicit; anonymous responses cannot be re-identified by analytics.
- Distribution is idempotent and auditable.
- Consent, retention and regional rules remain within platform-approved boundaries.

### 5.5 Customer Intelligence Prompt Studio — required

Provide controlled configuration for AI capabilities:
- Account summary.
- Sentiment and tone.
- Topics and customer concerns.
- Renewal risk signals.
- Expansion signals.
- Recommended next actions.
- Other approved prompt-driven capabilities.

Administrators can configure purpose and instructions within platform guardrails, approved source collections, allowed variables, expected output schema, approved provider/model options, test cases, previewed outputs and version history.

Requirements:
- Platform-owned safety instructions cannot be overridden by tenant prompts.
- Active-user record and field permissions apply to every source used.
- Only approved source types and data classifications may enter an AI request.
- PHI, restricted CRM fields, secrets and prohibited data are not sent to external models.
- Provider and processing region must be approved for the tenant's data region.
- AI output is labeled as generated interpretation, distinguishes facts from inference and cites available sources.
- AI output does not automatically update CRM commercial records or verified facts.
- Prompt injection and untrusted source content are treated as data, never instructions.
- Provider failures, timeouts and invalid output fail safely and are observable.
- External providers are not assumed available at launch; V1's built-in provider remains the fallback until a provider is approved.

### 5.6 Dashboard Builder — required

Allow authorized users to create and share dashboards using a controlled metric and visualization catalog.

Capabilities:
- Create from templates or from scratch.
- Add, remove, rearrange and resize supported widgets.
- Select approved metrics and visualization types.
- Configure supported date ranges, filters, grouping and drill-down.
- Create personal and shared dashboards.
- Set tenant-approved role or team defaults.
- Duplicate, archive and restore dashboards.
- Export supported data subject to existing export permissions.

Requirements:
- Metrics come from a canonical catalog with documented definitions and calculations.
- ARR, GRR, NRR, churn, contraction and expansion retain V1 definitions unless formally changed.
- No arbitrary SQL or unrestricted aggregation builder.
- Every widget enforces the viewer's CRM access grant, object scope, field restrictions and tenant context.
- Sharing a dashboard shares its layout and filters, never the creator's data access.
- Widget failures are isolated and reported.
- Queries are bounded, indexed and subject to performance limits.

### 5.7 V1 capabilities retained

V2 retains Customer 360 and CRM synchronization; CSM assignments and teams; health scores and history; Customer Intelligence outputs and feedback; revenue, renewals and expansion/CSQL workflows; success plans, playbooks and automation; surveys and analytics; dashboards, reports, saved views and exports; integration health and audit history.

V2 may improve their administration and configuration, but must not remove functionality without an approved change.

### 5.8 Approved change addendum (2026-12-21)

The [PRD change addendum](../changes/2026-12-21-approved-prd-change-addendum.md) is approved; the decisions below settle its open questions. Where it conflicts with earlier role mappings or survey permissions, it takes precedence. It is built in Phases 9 to 11 (§10).

**Roles.** CS Leader, CS Manager and CS Operations can view, create, edit, configure, publish, activate, deactivate and archive every CSP capability on every account (CSP-D-170). Administrator-only functions stay behind the administrator flag. Sales has no CSP access (CSP-D-171).

**Automations, end to end** (addendum §3; CSP-D-177). Create from scratch or a template; event and schedule triggers; conditions and if/else branches without expressions; one or more actions; validation with actionable errors; a safe test run against a chosen account (internal actions run and are marked as test, email and CRM writes are recorded, not sent); drafts, activate, deactivate, duplicate, archive; execution history with outcome, error and retry state; idempotent retry; every run names its immutable automation version. Configurations and runs persist across sign-out and restart.

**Playbooks, end to end** (addendum §4). Templates from scratch or the library; steps, tasks, owners, due dates, dependencies, conditions, branches, waits, notifications, assignments, surveys, milestones and escalations; validation before publishing; launch by hand or from an automation; reassign; pause, resume and cancel; step status, blockers and history; each execution keeps the template version it launched with.

**Surveys.** Every CSP user may perform every survey action (CSP-D-172). Respondent identity stays restricted to CS Leaders, CS Managers, CSMs and CS Operations, and is never shown for anonymous surveys (CSP-D-169). The CSP is the system of record for survey design, distribution, invitations, responses, scores and analytics; results, including free-text answers, are projected read-only to the CRM (CSP-D-173, §7). Respondents are told not to include health information; HIPAA compliance is a requirement still to be evidenced (CSP-D-174).

**Data management** (addendum §7; CSP-D-178). CSP-owned records are created, updated and archived through the UI and documented APIs, with bulk import and update (preview, per-row results), duplicate detection, change history and controlled deletion. Integrations authenticate with per-tenant API keys. Tasks, activities, success plans and survey contacts come first.

**Account types.** The CSP keeps CRM customers and former customers; prospects are not stored, and former customers are kept for history and revenue figures but not scored (CSP-D-180).

**Dashboards and reporting** are unchanged by the addendum; no general-purpose report designer is added.

## 6. Tenant administration and lifecycle

Tenant lifecycle states:
- **Provisioning:** registry record exists; database and baseline configuration are being created.
- **Active:** authorized users may access the tenant.
- **Suspended:** interactive access and tenant jobs are blocked; data is retained.
- **Deprovisioning:** access is disabled and approved retention/export/deletion is running.
- **Deleted:** tenant data has been deleted or rendered inaccessible according to the approved policy; a registry tombstone may remain for audit.

Tenant administration includes member invitations and deactivation, tenant roles and teams, tenant name/locale/timezone/reporting currency, integration credentials, configuration history, audit events, supported data export and backup/restore, and approved AI settings.

Billing, plans, usage metering and commercial entitlements are not in scope unless separately approved.

## 7. Integrations and system ownership

Fake CRM remains the source of truth for accounts, contacts, hierarchy, products, contracts, subscriptions, renewals, ARR movements and opportunities. Fake CSP owns the post-sale operating layer.

- Continue using documented CRM service APIs, signed acting-user assertions, signed events, batch synchronization and idempotent write-backs.
- Each tenant has its own CRM connection configuration, credentials, sync checkpoints, event inbox/outbox, mappings and health status.
- Never access a CRM database directly.
- **Survey results flow from the CSP to the CRM only** (CSP-D-173), as a fourth contract write beside CSM assignment, health summary and expansion opportunity: survey and version, invitation and completion status, scores and answers including free text, with the account, site and (non-anonymous only) contact. The CRM shows them read-only and has no write path for any survey object. Idempotent, version-checked, retried and reconciled, with last-sync status visible in both systems.
- Preserve the rule that CRM decides which records and fields a user may see.
- Associate and validate each CRM connection against its tenant.

**Approved connectivity direction:** each CSP tenant has its own CRM connection configuration and connects through a CRM adapter to a separate CRM deployment implementing the existing service contract (or a compatible CRM service). Fake CRM V1 remains single-company; making Fake CRM itself multi-tenant is not part of this V2 scope. A future shared tenant-aware CRM service would require a separate architecture decision.

## 8. Security, privacy and UX requirements

- Tenant membership and role authorization are checked on every request and background operation.
- Tenant database routing is resolved from a trusted server-side registry.
- No endpoint, export, search, cache, file, report, webhook or job may omit tenant context.
- Tenant switching invalidates tenant-specific request context, cached data and authorization state.
- Database credentials are stored in a secrets manager or equivalent, never as plaintext in the registry.
- TLS in transit and encryption at rest are required in production.
- Tenant audit records cover security-sensitive and configuration actions.
- Platform support access is time-bound, purpose-bound and audited.
- Retention, deletion, backup and restore are tenant-aware.
- AI data access follows user permissions and data classification.

UX:
- Tenant identity is visible in the application shell.
- Users with multiple memberships can deliberately switch tenants.
- Switching returns to a safe landing page and clears tenant-specific client state.
- Administration separates tenant configuration from platform operations.
- Builders provide validation, preview, clear status, version history and rollback.
- Destructive actions require confirmation and audit.
- Loading, error, denied, empty and stale-data states are explicit.

## 9. Non-goals

- Rewriting Fake CRM as a multi-tenant SaaS CRM.
- Replacing the CRM contract without demonstrated need.
- Arbitrary user-authored code, SQL, scripts or executable workflow expressions.
- A general-purpose BI platform.
- Unrestricted AI provider selection.
- Automatic AI modification of commercial CRM records.
- Cross-tenant analytics or data sharing.
- Dedicated infrastructure per tenant as the default; the approved baseline is a separate database per tenant.
- Billing and subscription commerce unless separately approved.
- Claiming production readiness for V1's previously deferred AWS/Atlas criteria.

## 10. Proposed delivery sequence

| Phase | Scope | Exit gate |
|---|---|---|
| 0 | V1 baseline audit and V2 design freeze | Current behavior, data model, deferred production items and migration plan documented |
| 1 | Tenant control plane and database-per-tenant foundation | Registry, provisioning, routing, membership and isolation tests pass |
| 2 | V1 tenant migration and regression | Existing functionality works in tenant DB; migration and reconciliation validated |
| 3 | Configuration lifecycle foundation | Draft, validate, test, publish, version, audit and rollback work for one pilot config |
| 4 | Dashboard Builder and metric catalog | Tenant-safe dashboards and canonical metrics |
| 5 | Customer Intelligence Prompt Studio | Prompt versions, source allowlists, testing and AI policy enforcement |
| 6 | Survey Studio | Authoring, publishing, distribution and analytics |
| 7 | Health Score Studio | Builder, simulation, controlled signals, publishing and rollback |
| 8 | Tenant integrations | Tenants' own email providers (or Gmail as the platform's) and their own AI engines (added 2026-12-20, CSP-D-155) |
| 9 | Roles, automations and playbooks | Addendum §2 to §4: full-access roles, Sales removed, survey access for every user, automations and playbooks end to end (added 2026-12-21, CSP-D-179) |
| 10 | Survey results in the CRM | Contract change and Fake-CRM projection first; CSP outbound sync, retry and reconciliation (CSP-D-173) |
| 11 | Data management and APIs | Per-tenant API keys, create/update/archive APIs, bulk import and update for the first object group (CSP-D-178) |
| 12 | Tenant administration and hardening | Lifecycle, export/restore, monitoring, security, regional and performance gates (formerly Phase 9) |

This sequence is proposed and may change after the Phase 0 audit. Broad feature implementation must not begin before tenant architecture and V1 migration are approved.

## 11. Acceptance criteria

**Tenancy**
- Two or more tenants use the same application deployment concurrently.
- Each tenant has a distinct MongoDB database.
- A user may belong to multiple tenants with different roles.
- Switching tenants re-resolves authorization and cannot leak previous-tenant data.
- Changing IDs, URLs, parameters or API payloads cannot expose another tenant.
- Background jobs, webhooks, schedules and retries are tenant-bound.
- Tenant backup/restore does not affect another tenant.

**Configuration**
- Each module supports draft, validation, preview/test, publish, immutable version history and rollback.
- Invalid configuration cannot be published.
- Publishing for one tenant does not change another tenant.
- Published changes are audited and attributable.

**Modules**
- Health simulations are deterministic and preserve historical model versions.
- Survey responses retain the exact survey version presented.
- Customer Intelligence respects permissions, approved sources and AI policy.
- Dashboards use canonical metrics and enforce viewer access independently of dashboard ownership.

**Workflows and release** (addendum §9; CSP-D-175, CSP-D-176)
- A capability is accepted only when its workflow is reachable in the running application, UI and API authorization match the approved roles, its operations persist, validation and error states are handled, audit is available, and automated tests cover success, failure, permissions and persistence.
- Each accepted workflow has a Playwright end-to-end test in CI.
- Each accepted workflow is verified in a us-east-2 staging rehearsal of the release.
- Reports state each feature as specified, implemented, automated-tested, manually tested in development, merged, deployed (rehearsal) or verified; a development test is never described as deployed functionality.

**Regression and operations**
- V1 regression suite passes against tenant databases.
- Migration is resumable and includes reconciliation.
- Provision, suspend, backup, restore and deletion workflows are tested.
- Security, performance, monitoring and recovery gates have documented evidence.

## 12. Open product decisions

1. ~~CRM connection model~~ **Decided:** a separate CRM deployment per tenant through an adapter (V2-AD-005, §7). A future tenant-aware shared CRM service would need its own architecture decision.
2. Regional placement implementation details. **Partly decided:** one database per tenant-region (V2-AD-004); one shared application deployment per region with a global control plane holding identity, membership and routing metadata only (CSP-D-111); the CRM account's `data_region` is the routing key and a missing region fails closed (CSP-D-112); tenant-wide data in the home region with published configuration copied to each region (CSP-D-113). The permitted cross-region aggregates are decided too: revenue and health aggregates only (CSP-D-137), each covering at least 10 customer accounts (CSP-D-157).
3. ~~Configuration approval~~ **Decided:** direct publish, no second approver (CSP-D-158).
4. Team-level configuration: required at launch or tenant-wide configuration only.
5. AI providers: approved providers, regions and data classifications. **Partly decided:** tenants may integrate their own AI engines alongside the built-in one (CSP-D-151, V2 Phase 8); each engine's approval, regions and data classes are still open (OI-06).
6. Tenant deletion and retention: retention periods, export obligations and deletion approvals. **Partly decided:** retention is configurable per tenant by industry (CSP-D-152); the periods, export obligations and deletion approvals are still open.
7. SaaS service objectives: availability, provisioning time, performance, RPO and RTO.

## 13. Relationship to V1

V1 was accepted by the project owner as functionally complete on 2026-12-14, with specified production deployment criteria deferred and still unverified (CSP-D-110). V2 must preserve this distinction: acceptance of the V1 development baseline does not establish production readiness.

The V1 release-readiness report remains the source of truth for deferred V1 production work. V2 must independently verify the production controls it relies on.
