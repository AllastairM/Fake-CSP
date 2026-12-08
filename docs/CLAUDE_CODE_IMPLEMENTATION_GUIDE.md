# Fake CSP – Claude Code Implementation Guide

**Version:** 1.0  
**Status:** Development handoff  
**Repository:** AllastairM/Fake-CSP  
**Reference CRM:** AllastairM/Fake-CRM  
**Product requirements:** ../PRD.md

---

## 1. Purpose

This guide tells Claude Code how to implement Fake CSP incrementally and safely.

The PRD defines what the product must do. This guide defines the development sequence, execution rules, deliverables, and acceptance gates.

Fake CSP is a separate Customer Success application that integrates with Fake CRM. It must follow the actual CRM architecture confirmed in the Phase 0 audit.

## 2. Confirmed technical direction

Use the conventions found in the Phase 0 audit:

- Python 3.12.
- FastAPI / Starlette.
- Jinja2 server-rendered HTML.
- MongoDB using PyMongo.
- mongomock for isolated development tests where appropriate.
- Google OIDC using Authlib.
- pytest.
- ruff.
- pip-audit.
- AWS as the production hosting target.
- US and Ireland regional requirements.
- USD reporting currency.

Do not introduce a separate frontend framework, queue, cache, or database technology without documenting the need and obtaining approval.

The current CRM demo runs on Render and uses an in-memory mongomock database when MongoDB is not configured. It is not a production hosting or persistence pattern to copy. Production AWS infrastructure and regional architecture remain to be designed and verified.

## 3. Non-negotiable development rules

1. Treat the approved PRD and Phase 0 audit as authoritative inputs.
2. Keep Fake CSP separate from Fake CRM, with its own repository, app, deployment, and operational database.
3. Do not directly read or write Fake CRM MongoDB.
4. Integrate with CRM only through approved, documented REST APIs, webhooks, and batch APIs.
5. Respect the ownership matrix in the PRD.
6. Fake CSP owns CSM assignments; CRM maintains a read-only projection needed by its current access-control logic.
7. Fake CSP owns health scoring, success plans, risk plays, and playbooks after the agreed migration and cutover.
8. CRM owns accounts, hierarchy, contacts, products, contracts, subscriptions, commercial renewals, ARR movements, and opportunities.
9. CSQLs create standard expansion opportunities in CRM.
10. Use synthetic data only in development and tests. Never put production customer data, PHI, credentials, or secrets in GitHub.
11. Enforce permissions in backend services and APIs, not only in templates.
12. Use configuration rather than hardcoding administrator-controlled scoring and workflow rules.
13. Design background work to survive application restarts.
14. Preserve audit history and explainable errors.
15. Do not silently alter approved product behavior or integration ownership.
16. Follow the repository's feature-branch and pull-request workflow. Do not push directly to main.
17. Do not commit or push changes unless explicitly instructed by the project owner.

## 4. Development execution protocol

For each phase:

1. Read the applicable PRD sections and existing documentation.
2. Inspect relevant code and contracts before changing anything.
3. Identify dependencies and cross-repository changes.
4. Write a short implementation plan.
5. Implement only the current phase.
6. Run focused tests and the full relevant test suite.
7. Run ruff and pip-audit as applicable.
8. Update documentation.
9. Report files created, changed, tests, failures, and unresolved risks.
10. Stop at the phase acceptance gate and wait for approval.

Do not automatically begin the next phase.

When CRM changes are required, create a clearly scoped proposal or pull request in the Fake-CRM repository. Do not modify the CRM repository as an incidental part of Fake-CSP work.

---

# PHASE 0 – ARCHITECTURE AUDIT

**Status: COMPLETE**

The Phase 0 read-only audit is recorded in:

- docs/phase-0/CRM_ARCHITECTURE_AUDIT.md
- docs/phase-0/CRM_DATA_MODEL_AUDIT.md
- docs/phase-0/CRM_API_AND_INTEGRATION_AUDIT.md
- docs/phase-0/CSP_REPOSITORY_STRATEGY.md

The audit established:
- CRM is Python 3.12, FastAPI / Starlette, Jinja2, MongoDB / PyMongo, and Authlib Google OIDC.
- CRM has 29 MongoDB collections and an established service and permission layer.
- CRM APIs currently depend on browser sessions and lack machine-to-machine authentication.
- CRM has inbound webhooks but no outbound change events.
- CRM lacks broad incremental sync support.
- CRM currently owns some customer success data that must transition to CSP ownership through a controlled cutover.
- Fake CSP is a separate application and repository.

Do not repeat Phase 0. Use its findings as inputs to Phase 1.

---

# PHASE 1 – ARCHITECTURE AND DATA CONTRACTS

**Goal:** Complete design specifications before application implementation.

### Work

1. Define the separate CSP application architecture.
2. Define the data ownership and field-level synchronization matrix.
3. Design MongoDB collections and indexes.
4. Define Google user identity matching and CRM delegated authorization.
5. Define CRM REST API contracts.
6. Define webhook event schemas, signing, replay protection, and retry behavior.
7. Define batch synchronization, checkpointing, and reconciliation.
8. Define secure CSM assignment synchronization.
9. Define health summary write-back.
10. Define CSQL opportunity creation.
11. Define field classification, data minimization, and regional boundaries.
12. Define durable background processing and job recovery.
13. Define demo versus production infrastructure architecture.

### Required documentation

- docs/phase-1/ARCHITECTURE_DECISIONS.md
- docs/phase-1/CSP_DATA_MODEL.md
- docs/phase-1/CRM_API_CONTRACT.md
- docs/phase-1/WEBHOOK_EVENT_CONTRACTS.md
- docs/phase-1/BATCH_SYNC_CONTRACT.md
- docs/phase-1/SECURITY_AND_DATA_BOUNDARIES.md
- docs/phase-1/OWNERSHIP_AND_MIGRATION_PLAN.md
- docs/phase-1/ROLE_MAPPING.md
- docs/phase-1/PHASE_1_ACCEPTANCE.md
- contracts/crm-api/openapi.yaml
- contracts/events/ with JSON schemas for proposed event types

### Acceptance gate

All schemas, API contracts, event contracts, ownership rules, security boundaries, and unresolved CRM dependencies are documented and internally consistent.

No application feature code or CRM changes are made in this phase.

**STOP for review and approval.**

---

# PHASE 2 – CSP APPLICATION FOUNDATION

**Goal:** Establish the separate application and development standards.

### Work

- Create the FastAPI application using Python 3.12.
- Follow the CRM's app-factory and service-layer conventions where appropriate.
- Set up Jinja2 templates and static assets.
- Set up MongoDB connectivity and environment validation.
- Implement Google OIDC using a separate CSP application configuration.
- Match CSP users to CRM users using verified email and a stored CRM user ID.
- Implement role and record authorization.
- Implement security headers, CSRF protection for browser forms, and secure sessions.
- Set up audit logging.
- Establish configuration and synthetic seed data.
- Set up pytest, ruff, pip-audit, and GitHub Actions CI.
- Add health check and structured logging.
- Build the navigation shell and empty module pages.

### Repository structure

Use the CRM's conventions where practical. A proposed initial layout is:

- src/csp/config.py
- src/csp/db.py
- src/csp/security.py
- src/csp/audit.py
- src/csp/seed.py
- src/csp/services/
- src/csp/crm_client/
- src/csp/web/
- tests/
- docs/
- contracts/

Do not force a new structure if the CRM audit indicates a simpler compatible pattern.

### Acceptance gate

- App starts in development.
- Production configuration rejects unsafe defaults.
- Google sign-in works in a configured environment.
- Permissions are enforced.
- Database connectivity works.
- Seed data is synthetic.
- CI runs tests, lint, and dependency audit.
- No CRM application changes have occurred.

**STOP for review.**

---

# PHASE 3 – CRM INTEGRATION ENABLEMENT

**Goal:** Make Fake CRM safely accessible to Fake CSP through supported contracts.

This phase requires coordinated changes in the Fake-CRM repository. Keep these changes separate from Fake-CSP commits and use normal pull requests in each repository.

### CRM-side work

1. Implement service-to-service authentication for CSP.
2. Implement delegated CRM user context or another approved permission-preserving authorization model.
3. Ensure CRM applies its existing record-scope and field-redaction rules.
4. Add read endpoints needed by CSP for accounts, hierarchy, contacts, products, subscriptions, contracts, renewals, ARR movements, approved support summaries, usage, onboarding, and users.
5. Add incremental synchronization fields and indexed updated-since queries where required.
6. Publish a versioned OpenAPI contract.
7. Implement outbound signed change events.
8. Add per-integration credentials, timestamp validation, replay protection, event idempotency, retries, and failure logging.
9. Add a CSP connector registration and explicit field ownership.
10. Add the CSM assignment projection endpoint.
11. Add the health summary write-back endpoint.
12. Add standard expansion opportunity creation for CSQLs.
13. Harden the CRM's inbound webhook handling as needed.

### CSP-side work

- Implement a typed CRM API client.
- Implement service authentication and delegated user context.
- Validate CRM API responses.
- Implement the webhook receiver.
- Implement a durable event inbox.
- Implement retry and dead-letter handling.
- Implement batch job orchestration.
- Implement reconciliation and sync checkpoints.
- Implement integration health and error visibility.

### Acceptance gate

- Contract tests pass against CRM.
- Unauthorized records and restricted fields are not exposed.
- CRM rejects invalid or unauthorized write operations.
- Webhook signatures and timestamps are validated.
- Duplicate events do not create duplicate work.
- Batch jobs can resume after failure.
- CSM assignment and health write-backs are audited.
- CSQL creation is idempotent.

**STOP for review.**

---

# PHASE 4 – CUSTOMER 360 AND DATA SYNCHRONIZATION

**Goal:** Deliver the core customer experience.

### Work

- Synchronize account records and hierarchy.
- Synchronize contact references.
- Synchronize product and subscription references.
- Implement CSM assignment management and history.
- Implement account search and filtering.
- Build Customer 360.
- Build account timeline.
- Add data freshness and synchronization status.
- Add parent account and site navigation.
- Enforce role and account visibility throughout.

### Acceptance gate

CRM data displays accurately; CSP assignment ownership works; hierarchy and access rules are correct; Customer 360 and timeline are usable and tested.

**STOP for review.**

---

# PHASE 5 – CONFIGURABLE HEALTH SCORING

**Goal:** Build the configurable health model and scoring engine.

### Work

- Health model administration.
- Category and weight configuration.
- Rule builder and condition evaluation.
- Segment/model assignment.
- Missing-data treatment.
- Score previews and validation.
- Model versioning.
- Scheduled and event-driven recalculation.
- Historical score storage.
- Score explanations and health trends.
- Alerts and health-triggered workflow events.
- Controlled CRM health summary projection.

### Acceptance gate

Administrators can configure models without code changes; calculations pass deterministic tests; missing data is treated as designed; history is preserved; and CRM shows only the read-only summary.

**STOP for review.**

---

# PHASE 6 – CUSTOMER INTELLIGENCE

**Goal:** Consolidate customer context and introduce governed AI assistance.

### Work

- Structured intelligence aggregation.
- Account summary generation.
- Sentiment classification.
- Topic identification.
- Customer concern identification.
- Renewal and expansion signals.
- Recommended next actions.
- Source references and processing metadata.
- User feedback and correction.
- Data classification and regional controls.

Use an abstracted AI service so the provider can change without redesigning the CSP.

Do not connect unapproved AI services or send PHI/restricted content.

### Acceptance gate

AI insights are explainable, source-linked, visibly distinguished from verified facts, access-controlled, and auditable.

**STOP for review.**

---

# PHASE 7 – REVENUE, RENEWALS, AND EXPANSION

**Goal:** Build accurate CS revenue visibility.

### Work

- Import CRM commercial references.
- Define revenue movement and reporting period rules.
- Create historical snapshots.
- Calculate ARR, GRR, and NRR.
- Build renewal assessments linked to CRM renewals.
- Build renewal dashboards and risk views.
- Track expansion signals.
- Build CSQL qualification.
- Integrate CSQLs with standard CRM expansion opportunities.
- Implement idempotency and failure recovery.

### Acceptance gate

Revenue formulas pass defined test cases; historical snapshots are stable; renewal assessments do not duplicate CRM commercial renewals; CSQL creates exactly one CRM opportunity.

**STOP for review.**

---

# PHASE 8 – PLAYBOOKS, SUCCESS PLANS, AND AUTOMATION

**Goal:** Build the Customer Success execution layer.

### Work

- Playbook template library.
- Visual workflow builder.
- Trigger and condition builder.
- Branching.
- Task and milestone creation.
- Delays and notifications.
- Assignment and escalation.
- Published workflow versioning.
- Playbook execution tracking.
- Success plans.
- Durable automation engine.
- Execution logs and retries.

Published playbook versions must be immutable. Long-running workflows must be recoverable after restart.

### Acceptance gate

Templates, visual workflows, branches, execution, task tracking, success plans, and automation recovery all pass functional and failure-recovery tests.

**STOP for review.**

---

# PHASE 9 – SURVEYS AND CUSTOMER FEEDBACK

**Goal:** Deliver the survey builder and approved distribution channels.

### Work

- Survey templates.
- Question builder.
- NPS, CSAT, CES, and custom surveys.
- Email distribution.
- In-app survey integration.
- Playbook-driven distribution.
- Shareable secure links.
- Anonymous response mode.
- Expiration and reminders.
- Response attribution.
- Survey analytics.
- Health and intelligence integration.

### Acceptance gate

All four approved delivery methods work; attribution and anonymous response rules are verified; analytics are accurate; and survey events are available to the health and intelligence modules.

**STOP for review.**

---

# PHASE 10 – REPORTING AND PRODUCTION READINESS

**Goal:** Complete the MVP and validate operational readiness.

### Work

- Executive dashboards.
- Customer portfolio reports.
- Health reports.
- Revenue reports.
- Playbook and automation reports.
- Survey reports.
- Saved views and export.
- End-to-end integration tests.
- Security tests.
- Performance tests.
- AWS deployment configuration.
- US and Ireland data-residency validation.
- Backup and restore tests.
- Recovery objective validation.
- Monitoring and alerting.
- Release documentation.

### Acceptance gate

All PRD MVP requirements pass acceptance testing. Production security, regional architecture, backup, recovery, monitoring, and deployment requirements are verified rather than assumed.

**STOP and produce a release readiness report.**

---

## 5. Required phase completion report

At the end of every phase, Claude Code must report:

1. Phase name and status.
2. Requirements addressed.
3. Files created.
4. Files modified.
5. Database and schema changes.
6. API and integration changes.
7. Tests executed.
8. Tests passed and failed.
9. Security and data-residency implications.
10. Cross-repository changes required.
11. Outstanding issues and risks.
12. Acceptance criteria status.

Do not mark a phase complete when a required criterion has failed or remains unverified.

## 6. Definition of done

A feature is complete only when it has:
- Approved requirements.
- Documented data model.
- Implemented backend services.
- Implemented UI where applicable.
- API validation and authorization.
- Error handling and audit behavior.
- Unit and integration tests.
- Updated documentation.
- Acceptance test evidence.

## 7. Final instruction

Build Fake CSP as a modular, maintainable Customer Success Platform that complements Fake CRM.

The CRM remains the commercial system of record. CSP owns the Customer Success operating layer and communicates through secure, versioned contracts.

Work sequentially, preserve repository discipline, test every phase, and stop for approval at each acceptance gate.

**End of Claude Code Implementation Guide**
