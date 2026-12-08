# Fake CSP – Product Requirements Document

**Version:** 1.0  
**Status:** Approved product direction; technical implementation subject to Phase 1 contracts  
**Product:** Fake Customer Success Platform (Fake CSP)  
**Reference CRM:** Existing Fake CRM application (repository: AllastairM/Fake-CRM)  
**Date:** December 2026

---

## 1. Product vision

Fake CSP is a standalone Customer Success Platform that connects to Fake CRM and provides the post-sale operating system for Customer Success teams.

It brings account context, product adoption, customer health, customer intelligence, recurring revenue, renewals, expansion, playbooks, automation, and customer feedback into one place.

The product takes functional inspiration from Gainsight, ChurnZero, and Planhat. It is not intended to reproduce every feature of those products. The initial objective is a focused, configurable CSP that complements Fake CRM rather than duplicating it.

### 1.1 Product objectives

1. Provide a consolidated Customer 360 view for every customer.
2. Let Customer Success leaders and administrators configure health models, categories, weights, thresholds, and rules.
3. Identify customers who need attention and explain the drivers of their health status.
4. Consolidate structured customer information and provide AI-assisted summaries and sentiment analysis.
5. Track ARR, GRR, NRR, renewals, churn, contraction, and expansion.
6. Give CSMs a reusable playbook library and visual workflow builder.
7. Automate customer and internal workflows using events, conditions, and actions.
8. Collect customer feedback through NPS, CSAT, CES, and custom surveys.
9. Provide portfolio, operational, and executive reporting.
10. Integrate with Fake CRM using documented REST APIs, webhooks, and batch APIs.

### 1.2 Product principles

- **One owner per data element:** Every field has an authoritative system. Avoid competing writers.
- **CRM remains the commercial system of record:** Fake CRM owns customer and commercial source records.
- **CSP owns the Customer Success operating layer:** Fake CSP owns CSM assignments and CSP-managed workflows and insights.
- **Configurable over hardcoded:** Administrators configure business models and workflows in the application.
- **Explainable customer health:** Users can see what changed a score and why.
- **AI assists; users remain accountable:** AI insights are attributable to source data and do not silently overwrite verified records.
- **Security by default:** Retrieve and retain only the information needed for an authorized CSP purpose.
- **Separate but integrated:** CSP has its own application and operational database and communicates with CRM through approved contracts.

---

## 2. Users and roles

### 2.1 Personas

**Customer Success Manager (CSM)**
- Manage assigned customers.
- Review customer health and intelligence.
- Maintain customer activities and notes.
- Build and execute success plans and playbooks.
- Manage renewal strategy and risk assessment.
- Identify and qualify expansion opportunities.
- Create Customer Success Qualified Leads (CSQLs).

**CS Manager / Team Lead**
- View team portfolios.
- Assign and reassign CSM ownership.
- Monitor customer risk, renewals, and playbook execution.
- Review team workload and performance.

**Director / VP Customer Success / Chief Customer Officer**
- View the customer portfolio.
- Monitor GRR, NRR, ARR at risk, renewals, churn, and expansion.
- Review customer health trends and team performance.
- Set operating standards and customer engagement programs.

**Customer Success Operations Administrator**
- Configure health models.
- Configure segments, playbooks, workflows, and surveys.
- Manage reporting and operational settings.
- Review integrations and execution errors.

**Executive**
- Access authorized portfolio, retention, and growth reporting.

**System Administrator**
- Manage users, application configuration, security, integrations, and audit access.

### 2.2 Authorization

Implement role-based access control and record-level access. Permissions must be enforced in backend services and APIs, not only by hiding UI elements.

Use the CRM's established roles and permission conventions where appropriate, but do not assume that the CRM and CSP have identical role definitions. Phase 1 must define the exact role mapping and account visibility rules.

---

## 3. Application navigation

The proposed primary navigation is:

1. Dashboard
2. Customers
3. Products
4. Health Scores
5. Customer Intelligence
6. Revenue
7. Playbooks
8. Automation
9. Surveys
10. Reports
11. Administration

Provide consistent search, filters, notifications, user profile access, loading states, and error handling.

Use the established CRM visual and interaction conventions where practical. Fake CSP remains a separate application.

---

## 4. Dashboard

### Purpose

Give each user an actionable view of the accounts and work relevant to their permissions.

### Portfolio metrics

- Total customer accounts.
- Accounts by health status.
- At-risk and critical accounts.
- Upcoming renewals.
- Renewal ARR.
- Expansion ARR.
- GRR and NRR for the selected reporting period.
- Churn ARR and contraction ARR.
- ARR at risk.
- Overdue customer activities and tasks.
- Open playbooks and success plans.
- NPS and CSAT results.

### Filters

- Reporting period.
- Account and parent account.
- CSM and CS team.
- Customer segment.
- Region and data region.
- Product.
- Health model and health status.
- Renewal period.

### Interactions

Dashboard metrics should link to the corresponding filtered records. Users should be able to save views and select a default dashboard where permissions allow.

---

## 5. Account management and Customer 360

### 5.1 Account source and ownership

Fake CRM is the system of record for account identity and CRM-owned account fields. Fake CSP consumes those fields through approved APIs and may maintain a minimal, synchronized display cache for its own UI and operational needs.

**CRM-owned account information includes:**
- CRM account ID.
- Account name and legal name.
- Account type and lifecycle status.
- Industry and related firmographic attributes.
- Parent/child hierarchy.
- Address, region, and data-region attributes.
- CRM account owner.
- Commercial account fields and source identifiers.

**CSP-owned account information includes:**
- Primary CSM assignment.
- Backup CSM assignment.
- CS team assignment.
- CSP customer segment, where the segment is specifically a CS operational classification.
- Health model assignment and health results.
- Customer Success activities and notes created in CSP.
- Customer intelligence and AI insights.
- CSP success plans, playbooks, and survey activity.
- Renewal risk assessment and CS next actions.

Where a field is mastered in CRM, CSP must not independently edit it.

### 5.2 CSM assignment management

Fake CSP is the authoritative owner of CSM assignments.

Support:
- Primary CSM.
- Secondary or backup CSM.
- CS team.
- Assignment effective date.
- Assigned by.
- Previous and current assignment.
- Assignment reason.
- Assignment history.
- Unassigned accounts.
- Bulk assignment and reassignment, subject to permissions.

**CRM permission compatibility:** Fake CRM currently uses the account's CSM identifier in record-level access checks. CSP assignment changes must therefore be synchronized through a dedicated CRM REST endpoint. CRM retains a read-only projection of the CSP-owned assignment for its existing authorization logic. CRM users must not independently override that assignment. The integration must be auditable and must not create a second assignment authority.

### 5.3 Account hierarchy

Support parent accounts, child accounts, enterprise organizations, sponsors, sites, and other hierarchy relationships provided by CRM. Users should be able to view consolidated parent-level context and drill into child accounts, subject to access permissions.

### 5.4 Contacts

Contact identity and CRM-owned contact information originate in CRM. CSP may associate relationship context with a contact, such as:
- Executive sponsor.
- Champion.
- Decision maker.
- Primary relationship contact.
- Relationship status.
- Last engagement date.

Do not overwrite CRM-owned contact fields.

### 5.5 Customer 360 tabs

Each account should provide:

1. Overview
2. Contacts
3. Products
4. Health
5. Revenue
6. Activities & Timeline
7. Customer Intelligence
8. Playbooks
9. Surveys
10. Success Plans

### 5.6 Customer timeline

Show a chronological, filterable history of authorized events:
- Meetings and customer interactions.
- CSP notes and activities.
- Tasks and milestones.
- Approved CRM activity references.
- Product usage summaries.
- Support ticket summaries.
- Health score changes.
- Survey invitations and responses.
- Renewal assessments.
- Expansion and CSQL activity.
- Playbook executions.

Sensitive content must not appear merely because an event exists. Apply field-level permissions and data minimization.

---

## 6. Products and subscriptions

### Purpose

Give CSMs visibility into products purchased, contract entitlements, usage, and adoption.

Product catalogue, subscription, contract, and commercial facts originate in Fake CRM.

### Product information

Display, when provided by CRM:
- Product ID and name.
- Product description and category.
- Product status.
- Product owner.
- Product/account association.

### Account product association

Display:
- CRM account ID.
- Product ID.
- Subscription and contract identifiers.
- Subscription status.
- Quantity or licensed users.
- Active users, if supplied by an approved usage source.
- Contract start and end dates.
- Renewal date.
- ARR.
- Product adoption status.
- Product health contribution.

### Product analytics

Support product-level visibility into:
- Products purchased.
- Products not yet adopted.
- Licensed versus active users.
- Feature utilization, where a usage integration provides it.
- Adoption trends.
- Product-level health.
- Expansion indicators.
- Upcoming product renewals.

Do not invent usage data. Display data freshness and source where appropriate.

---

## 7. Customer health scoring

### Purpose

Provide a configurable scoring engine that helps teams understand customer health, detect deterioration, and prioritize action.

### 7.1 Configurable health models

Administrators must be able to:
- Create multiple health models.
- Create, rename, and deactivate categories.
- Configure category weights.
- Create scoring rules and conditions.
- Define scoring contributions.
- Set health status thresholds.
- Define how missing data is treated.
- Assign models to customer segments, products, lifecycle stages, or other approved account attributes.
- Preview models against sample accounts.
- Publish new model versions.
- Retain historical model versions and results.

Changes to model configuration must not silently rewrite historical scores.

### 7.2 Suggested initial model

These are starting defaults, not fixed weights:

| Category | Default Weight |
|---|---:|
| Product Adoption | 30% |
| Customer Engagement | 20% |
| Customer Sentiment | 20% |
| Support Experience | 15% |
| Commercial Health | 15% |
| **Total** | **100%** |

Administrators can change the categories and weights. Active models must have valid weight totals.

### 7.3 Possible scoring inputs

**Product Adoption**
- Login frequency.
- Active users.
- Licensed versus active users.
- Feature adoption.
- Usage trend.

**Customer Engagement**
- Meeting frequency.
- Executive sponsor engagement.
- Customer interactions.
- Success plan progress.
- CSM engagement cadence.

**Customer Sentiment**
- NPS.
- CSAT.
- CES.
- Survey responses.
- Approved AI sentiment insights.

**Support Experience**
- Open ticket volume.
- Ticket severity.
- Escalations.
- Resolution time.
- SLA performance.
- Approved support summary metrics.

**Commercial Health**
- Renewal proximity.
- Renewal status.
- Contract or billing risk indicators, where authorized.
- Expansion activity.
- Renewal assessment.

### 7.4 Default health statuses

Initial suggested thresholds:

| Score | Status |
|---|---|
| 80–100 | Healthy |
| 60–79 | Monitor |
| 40–59 | At Risk |
| 0–39 | Critical |

Thresholds must be configurable. The score scale and status boundaries must be validated during model configuration.

### 7.5 Calculation requirements

- Normalize category scores to a documented scale.
- Calculate a weighted overall score.
- Validate category weight totals.
- Define missing-data and stale-data treatment.
- Support scheduled and event-triggered recalculation.
- Support authorized manual recalculation.
- Explain score contributions and changes.
- Prevent unauthorized manual score overrides.
- Keep calculation logic in a backend health service, not in UI code.

### 7.6 Score history

Store:
- Account ID.
- Health model ID and version.
- Overall score and status.
- Category scores.
- Calculation timestamp.
- Previous score and score change.
- Contributing factors.
- Input freshness or source references.

### 7.7 Health alerts

Allow alerts for:
- Crossing a status threshold.
- A score decline by a configured amount.
- Transition to At Risk or Critical.
- A missing or stale critical scoring input.

Alerts can notify the CSM, manager, or other configured recipient and may trigger a playbook.

---

## 8. Customer intelligence

### Purpose

Combine structured customer information with AI-assisted summaries and sentiment analysis.

### 8.1 Structured intelligence

Aggregate authorized data from:
- CRM account and contact references.
- Products and subscriptions.
- Usage summaries.
- Customer meetings and activities.
- Support summaries.
- Health score history.
- Renewal assessments.
- Expansion activity.
- Survey responses.
- Playbook and success plan history.

### 8.2 AI account summaries

Generate an account summary covering:
- Current customer status.
- Customer objectives and priorities.
- Recent accomplishments.
- Outstanding issues.
- Product adoption concerns.
- Customer sentiment.
- Renewal outlook.
- Expansion signals.
- Recommended next actions.

The summary must identify its source records and the time period covered.

### 8.3 Sentiment analysis

Where approved source content is available, classify sentiment as positive, neutral, or negative and identify recurring topics such as:
- Product concerns.
- Support frustration.
- Unresolved issues.
- Renewal objections.
- Satisfaction signals.
- Expansion interest.

Make it possible to inspect the underlying authorized evidence for a sentiment insight.

### 8.4 AI governance

- Clearly distinguish verified source facts from AI interpretation.
- Retain source references, processing time, and model/version metadata where available.
- Allow users to provide feedback or correct classifications.
- Do not automatically overwrite CRM records.
- Do not send PHI, restricted support content, engineering notes, call content, or other sensitive fields to an AI provider without explicit data classification, authorization, and approved processing arrangements.
- Respect regional storage and processing requirements.
- AI recommendations must not independently perform high-impact commercial changes.

---

## 9. Revenue management

### Purpose

Provide Customer Success visibility into recurring revenue, retention, renewal risk, churn, contraction, and expansion.

### 9.1 Revenue ownership

Fake CRM remains authoritative for:
- Contracts.
- Subscriptions.
- Commercial ARR movements.
- Opportunity records.
- Contract renewal dates and commercial outcomes.

Fake CSP owns:
- CS renewal assessments.
- Renewal strategy and next actions.
- Customer health and retention risk.
- CSQL initiation and its integration status.
- CSP portfolio analytics based on approved CRM commercial data.

### 9.2 ARR and reporting snapshots

Report ARR at account, product, subscription, segment, CSM, and period levels where data supports it.

Retain historical reporting-period snapshots. Do not reconstruct historical GRR or NRR from current account ARR alone.

### 9.3 GRR

Gross Revenue Retention excludes expansion:

GRR = (Starting ARR - Churn ARR - Contraction ARR) / Starting ARR × 100

### 9.4 NRR

Net Revenue Retention includes expansion:

NRR = (Starting ARR - Churn ARR - Contraction ARR + Expansion ARR) / Starting ARR × 100

Document consistent cohort, period, currency, and movement rules before implementation. Define behavior when starting ARR is zero or source movements are incomplete.

### 9.5 Revenue reporting

- Starting ARR.
- Ending ARR.
- GRR.
- NRR.
- New ARR.
- Expansion ARR.
- Contraction ARR.
- Churn ARR.
- Renewal ARR.
- Renewal forecast.
- ARR at risk.
- Revenue by CSM.
- Revenue by segment.
- Revenue by product.

Use USD for reporting. Preserve source currency and conversion provenance if CRM supplies non-USD values.

### 9.6 Renewal management

CRM owns the commercial renewal record. CSP stores a linked renewal assessment with:
- CRM renewal and contract identifiers.
- Account ID.
- Renewal date and current ARR reference.
- CS renewal risk.
- Renewal confidence.
- Customer sentiment.
- Renewal strategy.
- CSM next action.
- Owner.
- Notes.
- Review date.

Do not create a competing commercial renewal object in CSP.

### 9.7 Expansion management and CSQL

Track expansion signals and qualification details:
- Upsell or cross-sell type.
- Product.
- Additional users, licenses, or sites.
- Estimated ARR.
- Expected close date.
- Business need.
- Qualification notes.
- Assigned owner.

A CSQL means Customer Success Qualified Lead. A CSM can qualify an expansion opportunity in CSP and submit it to CRM as a standard expansion opportunity.

Use MEDDPIC as the qualification framework where applicable. The CRM opportunity is authoritative after creation.

The integration must retain the returned CRM opportunity ID, submission status, errors, and retry state. Retrying must not create duplicate opportunities.

---

## 10. Playbooks and success plans

### Purpose

Standardize customer engagement and make repeatable Customer Success motions configurable.

### 10.1 Template library

Provide initial templates for:
- Customer Onboarding (CSP may reference CRM-owned onboarding; it does not own onboarding projects initially).
- Adoption.
- Low Product Usage.
- At-Risk Customer.
- Critical Customer Escalation.
- Executive Engagement.
- Renewal Management.
- Expansion Opportunity.
- Customer Feedback.
- Customer Offboarding.

Administrators can create, edit, duplicate, archive, and publish templates.

### 10.2 Visual workflow builder

Provide a visual builder supporting:
- Start.
- Trigger.
- Condition.
- Branch.
- Task.
- Wait or delay.
- Notification.
- Email.
- Assignment.
- Survey.
- Success plan milestone.
- Escalation.
- Completion.

Support sequential and conditional workflows. Parallel execution may be added where the workflow engine can guarantee reliable execution and recovery.

### 10.3 Playbook configuration

Each playbook supports:
- Name and description.
- Category.
- Target segment.
- Trigger conditions.
- Assigned owner.
- Tasks and dependencies.
- Due dates.
- Notifications.
- Escalation rules.
- Completion criteria.
- Version and publication status.

### 10.4 Execution

Users can:
- Launch manually or automatically.
- Assign and reassign tasks.
- Complete tasks.
- Add notes.
- Pause or cancel execution where permitted.
- View progress and history.

Published versions must be immutable. Existing executions remain attached to the version with which they started unless an explicitly designed migration is performed.

### 10.5 Success plans

CSP owns account-specific success plans containing:
- Customer objectives.
- Desired business outcomes.
- Success metrics.
- Milestones.
- Tasks.
- Owners.
- Target dates.
- Progress.
- Status.
- Evidence.

---

## 11. Automation and workflow engine

### Purpose

Execute configurable actions when account, health, renewal, survey, product, or playbook events occur.

### 11.1 Triggers

- Account synchronized or created.
- Product or subscription change.
- Product usage decline.
- Health score or status change.
- Renewal approaching.
- Survey completed.
- Negative survey response.
- Support escalation event or approved support summary change.
- Playbook completed.
- CSQL created or updated.

### 11.2 Conditions

Support comparison operators:
- Equals / does not equal.
- Greater than / less than.
- Contains / does not contain.
- Is empty / is not empty.
- AND / OR groups.

### 11.3 Actions

- Create a task.
- Assign an owner.
- Send an email.
- Send an internal notification.
- Launch a playbook.
- Update a CSP-owned record.
- Submit an approved CRM operation.
- Escalate an account.
- Schedule a follow-up.
- Request or distribute a survey.

### 11.4 Operational controls

- Create, edit, test, activate, and deactivate automations.
- View execution history.
- Review errors.
- Retry failed work safely.
- Prevent duplicate actions.
- Validate user permissions at execution time.
- Maintain audit records.
- Support cancellation of eligible queued work.

Automations must use durable background processing. In-process tasks that disappear on restart are not sufficient for critical workflows.

---

## 12. Surveys and customer feedback

### Purpose

Create and distribute surveys through email, in-app experiences, playbook automation, and shareable links.

### 12.1 Survey types

- NPS.
- CSAT.
- CES.
- Relationship survey.
- Onboarding feedback.
- Post-support survey.
- Renewal survey.
- Custom survey.

### 12.2 Survey builder

Support:
- Survey name and description.
- Rating questions.
- Single-choice questions.
- Multiple-choice questions.
- Free-text questions.
- Required questions.
- Question ordering.
- Preview and publication.
- Expiration dates.
- Survey versioning.

### 12.3 Distribution channels

**Email**
- Invitations and templates.
- Delivery status.
- Reminders.
- Response tracking.

**In-app**
- Embedded survey capability in an approved customer-facing application.
- Contextual triggers.
- Completion tracking.

**Playbook-driven**
- Survey as a workflow action.
- Scheduled reminders.
- Conditional follow-up based on responses.

**Shareable links**
- Unique secure URLs.
- Configurable expiry.
- Account/contact attribution where appropriate.
- Anonymous mode where configured.

### 12.4 Survey analytics

- Response rate.
- NPS.
- CSAT.
- CES.
- Trends over time.
- Responses by account.
- Responses by segment.
- Responses by product.
- Negative feedback themes.

Survey responses should become available as approved customer intelligence and health scoring inputs.

---

## 13. Reporting and analytics

### Customer portfolio
- Account counts.
- Accounts by CSM and segment.
- Accounts by health.
- Customer growth and attrition.

### Customer health
- Average health score.
- Score distribution.
- Accounts entering risk.
- Accounts improving.
- Health trends by segment and product.

### Revenue
- ARR.
- GRR.
- NRR.
- Churn and contraction.
- Expansion.
- Renewal forecast.
- ARR at risk.

### Customer engagement
- Customer activities.
- Open tasks.
- Playbook execution and completion.
- Success plan progress.
- Survey participation and results.

Reports should support appropriate date ranges, filtering, saved views, and export. Every report must respect record-level and field-level authorization.

---

## 14. CRM integration requirements

### 14.1 Integration methods

Use all three approved methods:

**REST APIs**
- Synchronous record reads.
- Controlled write operations.
- On-demand synchronization.
- Opportunity creation.
- CSM assignment projection.
- Health summary write-back.

**Webhooks**
- CRM-to-CSP change notifications.
- Signed events.
- Event IDs and timestamps.
- Retry and idempotent processing.
- Durable event inbox.

**Batch APIs**
- Initial synchronization.
- Large-volume data loads.
- Historical imports where authorized.
- Incremental reconciliation.
- Checkpointed and resumable jobs.

### 14.2 Ownership and direction

CRM is authoritative for accounts, hierarchies, contacts, products, subscriptions, contracts, commercial ARR movements, and opportunities.

CSP is authoritative for CSM assignments, health models and scores, CS activities, customer intelligence, success plans, playbooks, automations, surveys, and renewal assessments.

Approved CSP-to-CRM operations:
- CSM assignment projection to support CRM authorization.
- Read-only health summary projection.
- Standard expansion opportunity creation for CSQLs.

No other writeback is permitted without an explicit approved contract.

### 14.3 Integration security

- Use service-to-service authentication.
- Use a validated, named CRM user context where user-level scope applies.
- CRM must enforce existing record-scope and field-redaction rules.
- Do not trust arbitrary user IDs supplied in request headers.
- Use signed webhook payloads with timestamps and replay protection.
- Use per-integration secrets or credentials.
- Log synchronization and write operations.
- Exclude restricted fields by default.

### 14.4 Synchronization quality

- Preserve external CRM identifiers.
- Prevent duplicate records.
- Track source and last-sync timestamps.
- Support incremental sync and periodic reconciliation.
- Handle out-of-order and duplicate webhook events.
- Store failure status and retry metadata.
- Do not silently drop failed records.

---

## 15. Technical architecture and constraints

### 15.1 Approved application technology

The Phase 0 audit confirmed the reference CRM uses:

- Python 3.12.
- FastAPI / Starlette.
- Jinja2 server-rendered HTML.
- MongoDB via PyMongo.
- Authlib for Google OIDC.
- pytest.
- ruff.
- pip-audit.

Fake CSP should follow these conventions. The precise application structure and dependencies are finalized in Phase 1 based on the audited CRM implementation.

### 15.2 Application separation

Fake CSP must have:
- Separate GitHub repository.
- Separate application codebase.
- Separate application deployment.
- Separate operational database.
- Separate application configuration and secrets.
- Separate application audit records.

Do not access CRM MongoDB directly. Integrate through the defined HTTP contracts.

### 15.3 Hosting and regions

The production target is AWS with US and Ireland regional requirements. The Phase 0 audit found that the existing CRM demo currently runs on Render and that AWS infrastructure-as-code is not yet established.

Do not represent AWS deployment, regional isolation, backups, or recovery as already implemented. Phase 1 must design these requirements and production deployment must verify them.

Data region must determine where customer data is stored and processed. Cross-region replication and AI processing require explicit approval.

### 15.4 Availability and recovery

Product targets to validate during infrastructure design:
- 24/7 availability objective.
- Daily backups.
- Two-hour recovery objective.

These are targets, not claims about current infrastructure. Define measurable RPO/RTO, monitoring, and recovery tests before production acceptance.

### 15.5 Security and privacy

Protect:
- PHI.
- Customer support content.
- Engineering-internal notes.
- Call and meeting content.
- Employee quota and financial information.
- Customer contact and commercial information.

Requirements:
- Encryption in transit and at rest.
- Least-privilege access.
- Role, record, and field-level authorization.
- Secure secret management.
- Audit logging.
- Data minimization.
- Retention and deletion controls.
- Regional processing controls.
- Security review of AI and external services.

Do not copy restricted content to CSP or AI services by default. Apply applicable contractual and regulatory requirements before production use.

---

## 16. MVP scope and development order

The MVP will be built in controlled phases:

1. Architecture, data contracts, and security boundaries.
2. Separate application foundation, authentication, permissions, and CI.
3. CRM service API and integration enablement.
4. CRM synchronization and Customer 360.
5. Configurable health scoring.
6. Structured customer intelligence and AI summaries/sentiment.
7. Revenue, renewals, and CSQLs.
8. Playbooks, success plans, and automation.
9. Surveys and feedback.
10. Reporting, security validation, and production readiness.

Advanced predictive churn models, advanced AI next-best-action, and sophisticated in-app customer engagement can follow after the core MVP.

---

## 17. Acceptance criteria

The MVP is functionally accepted when:

### Customer records
- Accounts and hierarchies synchronize from CRM.
- CRM-owned fields are not editable in CSP.
- CSM assignments are managed in CSP and mirrored safely to CRM.
- Contacts and products display correctly.
- Customer 360 is available.

### Health
- Administrators can configure models, categories, weights, rules, and thresholds.
- Scores calculate correctly and explain their contributing factors.
- Historical scores and model versions are retained.
- Health changes can trigger alerts and playbooks.

### Intelligence
- Structured customer data is consolidated.
- AI summaries and sentiment are available for approved sources.
- AI insights include source references and are distinguishable from verified facts.

### Revenue
- ARR and historical snapshots are available.
- GRR and NRR use documented period and movement rules.
- Renewal assessments link to CRM commercial renewals.
- CSQLs create standard CRM expansion opportunities without duplicates.

### Playbooks and automation
- Administrators can create templates and visual workflows.
- Users can execute playbooks and track tasks.
- Automation triggers, conditions, actions, logs, and retry controls work.
- Long-running workflows survive application restarts.

### Surveys
- Surveys can be created and published.
- Email, in-app, playbook-driven, and shareable-link distribution are supported.
- Responses are attributed correctly or kept anonymous as configured.
- Survey results are available in customer intelligence and scoring.

### Reporting and security
- Portfolio, health, revenue, and execution dashboards work.
- API and UI permissions are enforced.
- Restricted fields are protected.
- Integration events and important user actions are auditable.
- Backups, recovery, and regional controls are tested before production.

---

## 18. Product governance

The following must be configurable through Fake CSP without code changes:
- CSM assignments and CS team assignments.
- Customer Success segments.
- Health models, categories, weights, rules, and thresholds.
- Playbook templates and workflow definitions.
- Automation triggers, conditions, and actions.
- Survey templates and questions.
- Dashboard filters and saved views.
- User roles and permissions, within approved security boundaries.

A feature is not complete until its functional requirements, data model, API behavior, permissions, validation, error handling, tests, and documentation are complete.

**End of Fake CSP PRD v1.0**
