# Fake CSP — Approved PRD Change Addendum

**Document type:** Product Requirements Document addendum  
**Applies to:** Fake CSP V1 baseline and V2 working draft  
**Status:** Stakeholder-approved requirements  
**Date:** 21 December 2026  
**Purpose:** Record approved changes and clarifications without changing application code or repository files.

> This addendum supplements the existing Fake CSP PRD and the V2 PRD/technical architecture draft. Where this addendum conflicts with earlier role mappings or survey permissions, this addendum takes precedence. Existing requirements not changed here remain in force.

## 1. Summary of approved changes

1. CS Leader, CS Manager and CS Operations roles receive full access to all platform capabilities.
2. Automations and playbooks must be functional, configurable, and usable end-to-end; screens or partial backend services alone do not satisfy the requirement.
3. Dashboard requirements remain unchanged and are accepted as currently specified.
4. All survey functionality is available to every authenticated user who has access to the CSP.
5. CSP is the authoritative system for survey design, distribution, invitations, responses, response data, scoring and survey analytics.
6. Survey results are synchronized to Fake CRM for read-only viewing. CRM users cannot create or modify survey artifacts.
7. CSP must support ongoing record creation, updates, archiving, audit history, bulk updates, API updates and reliable synchronization—not merely initial data seeding.

## 2. Roles and platform permissions

### 2.1 Full-access roles

The following CSP roles must be able to view, create, edit, configure, publish, activate, deactivate, archive and manage all platform capabilities:

- CS Leader
- CS Manager
- CS Operations

This includes, at minimum:

- Health score models, categories, weights, rules, thresholds and assignments.
- Customer Intelligence configuration and approved prompts.
- Dashboards, widgets, filters, saved views and sharing.
- Reports, report filters, saved views and exports supported by the product.
- Playbook templates, workflow steps, conditions, publication and execution.
- Automation rules, triggers, conditions, actions, activation and execution monitoring.
- Survey templates, questions, distribution, invitations, responses and analytics.
- Customer Success configuration and operational workflows.

These three roles must not be blocked from a capability by legacy role mappings, UI-only restrictions, missing navigation, or a permission check that contradicts this requirement. Authorization must be enforced consistently in the UI, API and backend service layer.

This change supersedes earlier narrower mappings that limited health-model or automation configuration to CS Operations or playbook configuration to selected roles.

### 2.2 Other CSP users

Existing access boundaries for other roles remain unless specifically changed by this addendum. However, survey permissions are a deliberate exception: **every authenticated user who has access to the CSP may perform all survey-related actions**, regardless of their CSP role.

“Full survey access” includes creating, editing, duplicating, publishing, distributing, pausing, retiring and archiving surveys; managing questions and versions; viewing, managing and analyzing responses; and using survey analytics. All actions remain subject to tenant boundaries, applicable privacy/retention rules and audit logging.

## 3. Automations — end-to-end functional requirement

The Automation capability must be usable in the running application from configuration through execution.

Authorized users must be able to:

1. Create an automation from scratch or from a template.
2. Name and describe it, and select its lifecycle status.
3. Configure supported event or scheduled triggers.
4. Configure conditions, branching and supported filters.
5. Configure one or more supported actions.
6. Validate the configuration and receive actionable errors.
7. Test or simulate the automation safely before activation.
8. Save drafts and edit existing automations.
9. Activate, deactivate, duplicate and archive automations.
10. View execution history, outcomes, failures and retry status.
11. Retry eligible failures without creating duplicate side effects.
12. Identify the automation version responsible for an execution.

The application must persist configurations and execution records. The UI must be connected to the actual backend services and APIs. A static screen, hard-coded example, non-persistent form, or service that cannot be reached through the supported user workflow does not meet this requirement.

### 3.1 Automation acceptance criteria

- A CS Leader, CS Manager and CS Operations user can each create, save, edit, test, activate and deactivate an automation.
- A valid automation executes against a controlled test event and records its result.
- Invalid triggers, conditions or actions are rejected with clear validation messages.
- Failed executions are visible with actionable error information.
- Retrying an execution is safe and idempotent where the action supports idempotency.
- Authorization is tested through both UI and API paths.
- Tests verify persistence after logout/login and application restart.

## 4. Playbooks — end-to-end functional requirement

The Playbooks capability must support template design and actual execution.

Authorized users must be able to:

1. Create a playbook template from scratch or from a starter template.
2. Edit, duplicate, save as draft, publish, unpublish/retire and archive templates.
3. Configure supported steps, tasks, owners, due dates and dependencies.
4. Configure supported conditions, branches, waits, notifications, assignments, surveys, milestones and escalation steps.
5. Validate the workflow before publication.
6. Preview or simulate the workflow where supported.
7. Launch a playbook manually or through an approved automation/trigger.
8. Assign or reassign execution ownership.
9. Track step status, completion, due dates, blockers and execution history.
10. Pause, resume or cancel an execution where the workflow state permits.
11. Review completed and failed executions and the version of the template used.

A library page or template editor without a working execution lifecycle does not satisfy the requirement.

### 4.1 Playbook acceptance criteria

- A CS Leader, CS Manager and CS Operations user can each create, edit, validate and publish a playbook template.
- A published playbook can be launched against a test account.
- Tasks and steps persist, can be updated, and show their execution status.
- Conditions and branches produce the expected path in test scenarios.
- Failed or blocked steps are visible and recoverable where appropriate.
- The execution retains the template version used at launch.
- Tests verify persistence, authorization, error handling and audit history.

## 5. Dashboards and reporting

Dashboard functionality is accepted as currently specified. This addendum does not change the approved dashboard requirements or introduce a new dashboard scope.

Existing reporting scope also remains unchanged. In particular, this addendum does not create a general-purpose arbitrary report designer where the existing PRD specifies predefined reports, filters, saved views and exports. Any later expansion of reporting scope requires a separate product decision.

## 6. Survey ownership and capabilities

### 6.1 System of record

Fake CSP is the sole system of record for survey configuration and survey operations, including:

- Survey templates and definitions.
- Questions, question libraries, answer types and answer options.
- Branching, skip logic, validation and scoring configuration.
- Survey versions and publication history.
- Distribution rules, invitations and delivery status.
- Respondent interaction and response records.
- Individual answers and response metadata.
- Survey scores, calculated metrics, analytics and historical trends.
- Survey-related audit records.

Every survey-capable CSP user may perform all survey operations. No separate CS Operations-only or CS Leader-only survey permission is required.

### 6.2 Survey data available in CSP

CSP retains the complete survey dataset. At minimum, it must support:

- Survey and published-version identity.
- Question and answer definitions.
- Account, contact and site associations where applicable.
- Invitation, delivery, opened, started and completed statuses where available.
- Response timestamps and completion status.
- Individual answers and calculated scores.
- NPS, CSAT, CES and configured custom metrics.
- Response rates, trends, distributions and historical comparisons.
- Free-text responses where collected and permitted.
- Source, synchronization and audit metadata.

Published survey versions are immutable. Every response must reference the exact version presented to the respondent. Editing a survey creates a new version; it must not silently rewrite historical responses.

### 6.3 CRM read-only projection

Fake CRM users may view survey results associated with CRM accounts, contacts and sites. CRM is a read-only consumer of CSP-owned survey data.

CRM users must not be able to:

- Create or edit survey templates or questions.
- Publish, distribute, pause or retire surveys.
- Create, edit, delete or otherwise manage invitations.
- Change responses or individual answers.
- Change survey scoring or analytics configuration.
- Write survey changes back to CSP.

The CRM view should present the survey results and relevant history synchronized from CSP, subject to the CRM user's existing record- and field-level access controls. The CRM must clearly identify survey data as CSP-managed and display its last successful synchronization time and any stale/failed synchronization status.

### 6.4 Survey synchronization direction

The overall CRM–CSP integration remains bidirectional for the data objects and fields already approved for two-way exchange. **Survey objects are an explicit directional exception: survey configuration and survey results flow from CSP to CRM; CRM has no write path for survey data.**

CRM-originated edits to unrelated CRM-owned fields must not be blocked by this survey-specific restriction. The integration must not allow a CRM update to overwrite CSP survey records.

### 6.5 Survey synchronization reliability

- Use stable CSP survey, version, invitation and response identifiers.
- Synchronize create and update events for the approved CRM read model.
- Make processing idempotent to prevent duplicate survey results.
- Preserve the association to the correct CRM account, contact and site.
- Handle out-of-order and repeated events safely.
- Provide retry and reconciliation for failed synchronization.
- Record source, destination, timestamps, status and error details.
- Prevent synchronization loops.
- Apply tenant/region, privacy, retention and record-access rules.
- Preserve response history when templates are revised or retired.

### 6.6 Survey acceptance criteria

- Any authenticated CSP user can create, configure, publish, distribute and analyze a survey.
- A response is stored in CSP with the exact published survey version and respondent/account association where applicable.
- A survey result appears in the corresponding CRM account/contact/site view after successful synchronization.
- CRM users can view results but cannot change any survey object or response through the UI or API.
- Updating a survey or receiving a new response updates the CRM read-only projection without duplicates.
- A failed sync is visible, retryable and auditable.
- CSP retains the complete dataset; CRM receives only the approved read-only projection.

## 7. Data management and updates

CSP must support ongoing maintenance of its operational data. Functionality must not be limited to preloaded or seeded examples.

For each applicable CSP-owned object, authorized users and approved integrations must be able to create and update records through the UI and documented APIs. Support bulk operations where appropriate, with validation, preview, error reporting and audit history.

Requirements include:

- Create, view, edit and archive records.
- Controlled deletion only where permitted by retention, privacy and dependency rules.
- Bulk import and bulk update for approved objects.
- API-based create and update operations.
- Validation of required fields, relationships, enumerations and business rules.
- Duplicate detection and stable identifiers.
- Audit history containing actor/source, timestamp, object, record, action and changed fields.
- Safe failure handling and retry.
- Data export subject to permissions and policy.
- Clear distinction between draft, active, archived and deleted states where relevant.
- Preservation of historical records and references.

The requirements apply to surveys, survey responses, health models, health results, Customer Intelligence configuration, dashboards, saved views, playbook templates, playbook executions, automation rules and executions, activities and other CSP-owned objects.

CRM-owned account, contact and commercial fields remain mastered by CRM. CSP must not create a competing write path for CRM-owned fields.

## 8. Cross-system data synchronization and update rules

- Maintain field- and object-level ownership.
- Apply the approved integration contract for each object; do not infer write permission from the fact that a record is visible in both systems.
- Use stable identifiers, idempotency keys, version checks and conflict handling.
- Make sync direction explicit for every object.
- Expose sync status, last successful sync, errors and retry state.
- Provide reconciliation for missing, duplicate or divergent records.
- Audit inbound and outbound changes.
- Never let a read-only CRM projection write back into CSP.
- Survey data follows the CSP-to-CRM-only rule in Section 6.4.

## 9. Release and acceptance gates

A capability is not complete merely because a route, page, model, service or partial API exists.

A feature is accepted only when:
1. Its documented user workflow is reachable in the running application.
2. UI and API authorization match the approved role requirements.
3. Create/update/publish/execute operations persist correctly.
4. Validation, empty states, loading states and errors are handled.
5. Audit and history are available where required.
6. Automated tests cover success, failure, permissions and persistence.
7. End-to-end tests exercise the complete workflow.
8. The feature is included in the intended release and verified in the deployed environment.

For release reporting, distinguish explicitly between: specified in PRD, implemented in code, automated-tested, manually-tested in development, merged to main, deployed, and verified in the running application. A development test or code implementation must not be described as deployed functionality.

## 10. Change precedence and implementation notes

This addendum records product requirements only. It does not authorize or perform code changes, database migrations, seed execution, deployment, repository commits or pull requests.

The existing V1 PRD remains the baseline for unchanged functionality. The V2 PRD and technical architecture remain working drafts unless separately approved. Implementation teams should reconcile these requirements into the appropriate future PRD revision and technical contracts before development.