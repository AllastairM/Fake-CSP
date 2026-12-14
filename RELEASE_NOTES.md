# Release notes

## 0.10.0: guide Phase 10, reporting and production readiness (unreleased; MVP release candidate)

**New**
- **Executive dashboard** with every PRD 4 metric:
  - customer accounts, health mix, At Risk and Critical;
  - renewals and renewal ARR in a chosen window;
  - GRR, NRR, expansion, churn and contraction ARR for the period;
  - ARR at risk, overdue tasks, open playbooks and success plans, NPS and CSAT.
  Each tile links to the records behind it, and tiles appear only for people allowed to see them.
- **Filters** on the dashboard and every report: reporting period and dates, account, parent, CSM, CS team, segment, region, data region, product, health model and status, and the renewal window.
- **Reports page** with 15 reports:
  - customer portfolio and portfolio by CSM;
  - health distribution, health by group, health trend and biggest health changes;
  - ARR, GRR and NRR trend, renewal forecast and ARR at risk;
  - CS activity, tasks by owner, playbook execution, success plan progress and automation runs;
  - survey results.
  Every report covers only the accounts the person can open, and leaves out amounts without commercial access.
- **Saved views:** save the current filters, open them again, and make one your default for the dashboard or a report. CS leaders and CS Ops can share views. A shared view always shows each person only what their own access allows.
- **Export** of any report to CSV or Excel, exactly as shown, with formulas neutralised and every export audited.
- **Production configuration** (`deploy/`), not yet deployed:
  - a container image;
  - an AWS CloudFormation stack per regional cell (us-east-1 and eu-west-1): private ECS Fargate web and worker, a load balancer with WAF, one KMS key per cell, Secrets Manager, logs and alarms;
  - a registry stack and a global uptime stack;
  - MongoDB Atlas cluster and backup specs for each region.
- **Data residency:** `CSP_CELL_REGION` makes a deployment one regional cell, which stores and processes only its region's customer data. A daily check alerts on anything out of place.
- **Monitoring:** `/readyz`, a per-minute operational metrics log line, operational alerts, and CloudWatch alarms for availability, errors, latency, the worker and every queue.
- **Backup and restore drill** (`scripts/backup_drill.py`) against a real MongoDB, with evidence and the comparison against RPO 1 hour and RTO 2 hours. It passed on 2026-12-13 against a local MongoDB 8.0.23: every collection and index matched after the restore, and restore plus verification took 6.98 s (`docs/phase-10/evidence/`).
- **Operations runbook:** release, create a cell, rotate secrets, restore, incident responses and pre-launch drills.

**Changed**
- **Reports module:** now available to every role with CRM data. It was a placeholder before.
- **Production start-up:** now refuses to run without `CSP_CELL_REGION`, or when it differs from `AWS_REGION`.
- **The dashboard** (`/`) is no longer cached by the browser.
- **Integration health:** sync runs count records that belong to the other cell (`other_region`), and reconcile does not count them as drift.
- **New dependencies:** `openpyxl` 3.1.5 for Excel export. `cfn-lint` 1.63.0 is a development dependency.
- **CI** runs cfn-lint, plus a job with a real MongoDB 8.0 server for the `real_mongo` and `performance` tests.
- **No contract change.** The contract stays at 1.3.0.

**Not verified yet** (see `docs/phase-10/RELEASE_READINESS_REPORT.md`): no AWS deployment, Atlas restore, alarm drill or load test has been run. The local backup drill passed. The real-MongoDB tests have run in CI (16 passed, 1 skipped) and locally (16 passed).

## 0.9.0: guide Phase 9, surveys and customer feedback (unreleased)

**New**
- **Surveys page:** NPS, CSAT, CES, relationship, onboarding, post-support, renewal and custom surveys. Seven starter surveys are installed and published.
- **Builder** for CS Ops and CS leaders: rating, single-choice, multiple-choice and free-text questions; required answers and ordering; the introduction and thank-you text; expiry and reminders; the email subject and invitation with placeholders. Preview any version. Publishing makes a version that never changes; invitations and responses stay on theirs.
- **Four ways to send:**
  - **Email:** by account and contact rule (primary, all or a stakeholder role), with reminders.
  - **Shareable links:** for one contact, for anyone at an account (capped), or for anyone with a fully anonymous survey. Each link is shown once.
  - **In-app surveys** through approved customer apps: a signed API and an embed. A sample customer app is included with the fake CRM.
  - **Playbook steps and automation actions:** a step can wait for the response, and a following condition can act on the score.
- **Anonymity:** named, person hidden (the account is kept) or fully anonymous (nothing is kept).
- **Results:** response rate, NPS, CSAT and CES, a 12-month trend, results by account, segment and product, answers by question, negative feedback themes and recent responses. The account has a Surveys tab, and the timeline shows survey activity.
- **Survey settings:** a quiet period (30 days by default) and the default response limit for account links.
- **Earlier requests:** survey requests that playbooks and automations recorded before this release wait for CS Ops to send or dismiss them.

**Changed**
- **Triggers:** `survey.completed` and `survey.negative` are available. Conditions can read `survey.responded`, `survey.score`, `survey.category` and `survey.negative`.
- **Playbook survey steps and the automation "Send a survey" action** now send a published survey.
- **Health models** can use survey NPS, CSAT and CES (180 days) and NPS detractors (90 days). The starter model does not.
- **Customer intelligence:** survey scores are facts. Survey comments go to the AI service only when CS Ops enable that source, which is off by default.
- **Survey email** stays in the CSP outbox until an email provider is approved. The new settings are `EMAIL_SENDER`, `EMAIL_PROVIDER_APPROVED`, `SMTP_*` and `EMAIL_FROM`.
- **Pages** cannot be framed (`frame-ancestors 'none'`), except an in-app survey embed by its own app.
- **No contract change.** The contract stays at 1.3.0.

## 0.8.0: guide Phase 8, playbooks, success plans and automation (unreleased)

**New**
- **Playbooks page:** my work (open tasks and running playbooks), running playbooks with filters, the template library and success plans across the portfolio.
- **Template library:** the ten PRD templates (Customer Onboarding, Adoption, Low Product Usage, At-Risk Customer, Critical Customer Escalation, Executive Engagement, Renewal Management, Expansion Opportunity, Customer Feedback, Customer Offboarding), published and ready. Customer Onboarding works beside the CRM's onboarding project and never changes it.
- **Visual builder** for CS Ops and CS leaders: a diagram of the workflow and a form for each step (start, trigger, condition, branch, task, wait, notification, email, assignment, survey, success plan milestone, escalation, completion). Problems are listed before publishing. Publishing makes a version that never changes; running playbooks stay on theirs. Duplicate, archive and restore templates, and view any published version.
- **Triggers and conditions:** launch a playbook when an event happens (account created, subscription change, usage decline, health status change, health alert, renewal approaching, support escalation, playbook completed, CSQL created or updated) and its conditions hold. Eight operators with AND/OR groups. Every decision is shown with the values it saw.
- **Executions:** launch from the account's Playbooks tab; tasks with owners, due dates, priorities and dependencies; waits that survive restarts; escalation; pause, resume, cancel, retry, reassign and notes. Overdue tasks escalate once.
- **Success plans** on the account: status, objectives (outcome, metric, baseline, target, current value, owner, date, progress, evidence) and milestones, with progress and full history.
- **Automation page** for CS Ops: rules with a trigger, conditions and up to five actions (create task, assign owner, internal email, notification, launch playbook, update open task priority, read-only CRM health note, escalate, follow-up, survey request), a test run that changes nothing, run history with each action's result, the work queue (retry and cancel), recent events, settings (renewal thresholds, overdue escalation days) and the migration. Managers and leaders can read it.
- **Migration** of the CRM's success plans and risk plays: import, read-only shadow, cutover by CRM flag, rollback. Open risk plays stay open and keep their escalations and history.

**Changed**
- Durable work queue (`work_items`): retries with backoff, dead items, recovery after a crash, audited. New worker jobs `automation` (every 10 seconds) and `automation_hourly`.
- Permissions: `playbook_template`, `playbook_execution`, `task`, `success_plan` and `automation` follow ROLE_MAPPING.
- **Contract 1.3.0:** documents the migration-only success plan and risk play records and adds objective evidence and risk play updates. Needs Fake-CRM 0.2.5, which also locks those records after each cutover.

## 0.7.0: guide Phase 7, revenue, renewals and expansion (unreleased)

**New**
- **Revenue page:** starting ARR, new, expansion, contraction, churn, late corrections and ending ARR, with gross and net revenue retention, by month, quarter or year. An ARR bridge, a trend over the periods kept, and figures by segment, by CSM, by product and by account. The account page shows its own ARR by product too. Each period shows whether it is closed, in progress, provisional or waiting for the CRM sync. Rules and eleven worked test cases are in `docs/phase-7/REVENUE_RULES.md`.
- **Stable history:** periods close automatically a few days after they end, once the CRM's ARR movements have synced past them, and never change after that. A later CRM correction appears as a flagged adjustment in the next open period. Anything the ledger cannot explain is shown, not hidden.
- **Renewals:** a CS assessment for each CRM renewal (risk, confidence, customer sentiment, strategy, next action, owner, review date, notes), versioned, with a rule-based suggested risk that names its reasons. The renewal dashboard has windows (overdue, next 30 days, 31 to 90 days, later), risk and owner filters, ARR at risk and unassessed renewals. ARR, dates and outcomes are always the CRM's own, read live.
- **Expansion:** signals from seat utilisation, renewals expecting more ARR and labelled AI expansion signals, each dismissable or turned into a CSQL.
- **CSQLs:** MEDDPIC with evidence, a qualification checklist, and one click to send the CRM a standard Expansion opportunity, exactly once. Its stage and outcome come back from the CRM.
- **Revenue settings** for CS Ops: segment field, history kept, grace days and automatic closing, renewal horizon, utilisation threshold and the CSQL qualification rules. CS Ops can also close an ended period early.
- Customer Intelligence uses the CS renewal risk and CSQLs in progress as verified facts.

**Changed**
- New permission `revenue_settings` (read: executives, leaders, managers; write: CS Ops).
- New `revenue` job every 15 minutes.
- The fake CRM fixture has contracts, ARR movements and opportunities, and six more accounts showing expansion, contraction and churn.
- Negative money shows as "−$X"; ratios that do not apply show "Not applicable".
- **Contract 1.2.0:** each CRM ARR movement carries its product split. Needs Fake-CRM 0.2.4, which also fixes its seed ledger, so revenue from the CRM now has nothing unexplained. ARR the CRM did not split shows as "No product recorded" and is flagged.


## 0.6.0: guide Phase 6, customer intelligence (unreleased)

**New**
- **Customer Intelligence tab** on every active customer: verified facts (lifecycle, products, health, usage, support, renewal, ARR movement, onboarding, CS activity, relationship roles), each with its source and as-of time and a link to where it lives, beside AI interpretation marked with its own colour, icon and label.
- **AI interpretation, every item cited:** an account summary (status, objectives and priorities, recent accomplishments, outstanding issues, adoption concerns, sentiment, renewal outlook, expansion), sentiment for each CS note with the words that drove it, topics and customer concerns with quotes, renewal-risk and expansion signals, and recommended next actions with the reason. Citations jump to the fact or note they rest on.
- **Processing details on the page:** provider and version, time, region, period, the data classes used, facts withheld and each note left out with the reason.
- **Feedback and correction:** rate any insight, correct a note's sentiment, dismiss a topic, mark a recommendation done or not relevant. Corrections carry over to later runs, and the AI's original reading stays visible. Nothing is done automatically.
- **Customer Intelligence page:** accounts by renewal risk, negative sentiment and open recommendations, with filters and processing and feedback figures.
- **AI processing settings** for CS Ops: on/off, enabled data regions, sources, the CS-internal and banded-commercial switches, the period, and the topics and their keywords. Versioned and audited.
- **Governed AI service:** one interface for any provider. Commercial values go only as bands, contact identity never, and notes that look like they hold patient, government-ID, contact or payment details are left out entirely. Processing only in enabled regions. A metadata-only request log, kept 30 days. The built-in provider (`AI_PROVIDER=local`) runs inside the CSP; no external AI service is connected.
- **Refresh** within a minute of a logged activity, relationship change, health change or settings change, at least daily, or on request.

**Changed**
- New permission `ai_settings` (read: executives, leaders, managers; write: CS Ops).
- New settings `AI_PROVIDER` and `CSP_DEMO_ACTIVITIES` (development only: eight synthetic CS notes).
- **Fixed:** the health score bars were empty in browsers, because the page's own Content-Security-Policy blocks inline styles. They are now SVG.

**Known limits**
- The built-in provider is rule-based: it reads keywords, negation and record values, not meaning. An external model needs OI-06 approval.
- Sources from later phases (renewal assessments, CSQLs, playbooks and success plans, surveys) are listed as not yet available.


## 0.5.0: guide Phase 5, configurable health scoring (unreleased)

**New**
- **Health models without code.** CS Ops create models, edit a draft (categories and weights, criteria from a catalog of 19 signals, rules per criterion, an "otherwise" score, status thresholds, missing-data handling, minimum coverage), preview the draft against sample accounts, and publish it as a new, unchangeable version. Leaders, managers and executives can read every version. Seeded with the "Standard health model" (Product Adoption 30%, Customer Engagement 20%, Customer Sentiment 20%, Support Experience 15%, Commercial Health 15%).
- **Segments:** each model can be limited to lifecycle stages, industries, regions or products, by priority, with one default model for everything else.
- **Missing data handled as designed:** exclude and reweight, score as zero, or use the last known value up to a set age; stale inputs count as missing; accounts below the minimum coverage are "Not enough data" rather than a misleading score.
- **Scores with explanations:** every score shows its model and version, each category's weight and points, each criterion's value, source, date and matched rule, what pulls the score down, missing or stale data, and what changed since the last score. Commercial inputs show as "Hidden by CRM" to people without the COMMERCIAL class.
- **History and trends:** history is kept per account and charted; trend over 7 days; the CRM's own past health is imported once for reference; the timeline shows health changes.
- **Recalculation** after CRM changes and CSP activity (within a minute, through a queue that survives restarts), daily, after a model is published, and on request (one account, or all of them for leaders and CS Ops).
- **Overrides** with a reason and an expiry (up to 90 days), by CS leaders and team leads; the calculation stays visible underneath.
- **Alerts:** configurable rules (entered a status, below a score, dropped n points in n days, critical input missing) and recipients; in-app notifications and a workflow event for the playbooks to come. Seeded with three rules.
- **Health Scores page:** status counts, the portfolio by score, status, model and biggest drop, and, before cutover, a side-by-side comparison with the CRM's score.
- **CRM summary:** once the CRM's administrator hands health to the CSP, each account's summary (score, status, colour, trend, change, model and version, link back) is sent when it changes and at least daily.

**Changed**
- Health badges across Customers, Customer 360, products and the dashboard now show the CSP's status; the health filter uses it.
- New setting `CSP_PUBLIC_URL` for the link the CRM shows. Seed version 4. The fake CRM keeps usage dates current and accepts health summaries as the CRM does.

**Known limits**
- Needs Fake-CRM 0.2.3 for the read-only summary page and for support summaries on the first sync (Fake-CRM T-27, T-28).
- Engagement and sentiment inputs need CSP activities and relationship roles; until they are logged those categories are left out and reweighted. NPS and surveys join in Phase 9, AI signals in Phase 6.

## 0.4.0: guide Phase 4, Customer 360 and data synchronization (unreleased)

**New**
- **Pages read the synced cache through each person's CRM access grant** (`GET /me/access`, contract 1.1.0 `object_scopes`): accounts, and each object on them (contacts, renewals, subscriptions, usage, support, onboarding), are shown only where the CRM allows; amounts only with the COMMERCIAL class. Grants are kept for at most 15 minutes, fail closed, and end at once on access-related CRM events.
- **Customers:** search by name or CRM id; filters for type, lifecycle, industry, region, data region, CRM health, CSM, CS team, hierarchy level and unassigned; sort by name, ARR or last update; paging.
- **Customer 360 from the cache:** overview, account hierarchy with parent and site navigation and a rollup over visible sites, contacts with CSP relationship context, products, revenue (renewals, contracts, ARR movements), support and usage summaries.
- **Data freshness:** every section says when its data was synced and flags data older than its target (15 minutes for accounts and contacts, 1 hour for commercial objects, 24 hours for usage and support). A stale account is read live from the CRM as the person; if the CRM is down the last synced copy is shown with a warning.
- **Activities and timeline:** log meetings, calls, emails and notes; one feed of CSP work and CRM milestones (assignments, lifecycle, renewals, subscriptions, contracts, ARR, onboarding, usage, support), filterable by kind, source and date.
- **CSM assignment management:** primary CSM, backup CSM and CS team per account, with history. While the CRM owns assignment, the CSP mirrors it every 15 minutes and reports differences; after cutover, CS leaders, CS Ops and team leads change it here (single, bulk, or apply to child sites) and the change is projected to the CRM. **CSM Assignments** page with ownership, workload, teams, differences and recent changes.
- **Products** page and product detail (subscriptions by visible account).
- CS teams (CSP-owned), seeded as Enterprise and Growth.

**Changed**
- Contract 1.1.0 (additive). The dashboard reads the cache and adds unassigned customers and renewals due in 90 days.
- The fake CRM counts a backup CSM as assigned, derives products and hierarchy edges from the fixture, and applies CSM projections to its accounts, as the CRM does.
- In fake mode with `SEED_ON_START`, startup fills the cache from the fixture and imports assignments. New setting `FAKE_CRM_CSP_OWNS`.

**Known limits**
- CRM emails, calls and meetings are not synced (open item OM-04); health, survey and playbook events join the timeline in their phases.
- Needs Fake-CRM 0.2.2 so that a reassigned CSM also loses access: the CRM moves the account owner with the CSM (CSP-D-040, Fake-CRM T-26).

## 0.3.0: guide Phase 3, CRM integration enablement (unreleased)

**New**
- **Real CRM client** (`CRM_MODE=http`): service key and a fresh Ed25519-signed assertion on every request, request ids passed through, retries with backoff, and every response and write body checked against contract 1.0.0.
- **Change events:** `POST /integrations/crm/events` verifies the signature (with secret rotation), timestamp, size and schema, then stores the event in a durable inbox. A worker processes it once, with retries, a dead letter and an operator retry.
- **Batch sync and reconciliation:** checkpointed per object, resumable after failure, with run history and a drift alert above 1%.
- **CRM cache:** versioned copies of CRM records (integration scope, no restricted fields), not yet shown on pages.
- **Write-back outbox** for CSM assignment, health summary and CSQL expansion opportunities: versioned, idempotent, retried and audited.
- **Job scheduler:** in-process with `WORKER_ENABLED=true`, or `python -m csp.integration.worker`.
- **Integration health page** for CS leaders (read) and CS Ops (Run now, Retry).

**Changed**
- Contract 1.0.0 is final; Fake-CRM implements it and publishes the same files.
- New settings: `CRM_ASSERTION_KEY_ID`, `CRM_EVENT_SECRET_PREVIOUS`, `WORKER_ENABLED`. `CRM_ASSERTION_PRIVATE_KEY` accepts PEM or the base64url key printed by Fake-CRM's credentials script, and must be Ed25519.
- `cryptography`, `jsonschema` and `PyYAML` are runtime dependencies.

**Known limits**
- Pages still read the CRM live; the cache is filled but not shown until Phase 4.
- Nothing in the UI queues a write-back yet; the outbox is used by Phases 4 (assignment), 5 (health) and 7 (CSQL).
- The live tests against Fake-CRM run locally only; CI skips them.

## 0.2.0: guide Phase 2, application foundation

Reworks the 0.1.0 skeleton to match the approved Phase 1 architecture and contracts.

**New**
- **Navigation shell:** every PRD module (Dashboard, Customers, Products, Health Scores, Customer Intelligence, Revenue, Playbooks, Automation, Surveys, Reports, Administration). Each shows only to roles that may read it; modules not built yet are empty pages that name their guide phase.
- **Customer 360:** the ten PRD tabs. Overview, Contacts, Products and Revenue show CRM data; the rest are empty until their phase.
- **CRM user matching:** at every sign-in the verified email is matched to one active CRM user and stored as `crm_user_id`. Lost matches clear the link. The CRM user directory is cached for owner names.
- **Roles:** new `cs_manager` role and the full ROLE_MAPPING permission matrix, with record-level scopes (all, team, assigned).
- **Structured logging:** JSON log lines with a request id, also on every audit entry and the `X-Request-Id` header.
- **Health check:** `/healthz` reports database and CRM state and returns 503 when the database is down.
- **Service layer:** `csp/services/` holds page logic and the module registry.

**Changed**
- CRM calls take an `Acting` identity (user or integration context) in place of a bare user id. `CRM_SERVICE_TOKEN` is now `CRM_SERVICE_KEY`, plus `CRM_ASSERTION_PRIVATE_KEY`; the `X-Acting-User` header is gone (P1-AD-01).
- Records the CRM hides are now 404, not 403, as the contract requires.
- The fixture and fake client follow contract 1.0.0-draft: `version`, `data_region` and `redacted_fields` on records, contacts linked to accounts through `accounts[]`, CRM health as `crm_status` with `status` null until the cutover, usage as its own resource.
- CRM-owned account fields are read-only for every role (P1-AD-21 replaces CSP-D-014's account write).
- Seed users are no longer pre-linked to CRM users; the link comes from matching.
- Phases are numbered as in the implementation guide.

**Known limits**
- No live CRM connection; data is a synthetic fixture as of 2026-12-08. The CRM service API is guide Phase 3.
- In-memory database by default; it resets on restart.
- CS manager team scope needs CRM dependency C14; until then a cs_manager sees the CRM's csm scope.

## 0.1.0: skeleton (superseded by 0.2.0, never released)

**New**
- **App:** FastAPI app with server-rendered pages: Home, Accounts, the Account page, Settings & users, and Audit log.
- **Sign-in:**
  - Google OIDC, or development sign-in with seeded synthetic users.
  - Sessions have an idle timeout, and every form is CSRF-protected.
  - Login and logout are audited.
- **Roles:**
  - CSP roles and object permissions for CSP-owned data.
  - Admin is a separate flag.
  - Denials are audited.
- **CRM boundary** (`csp.crm_client`):
  - Every call is made as the signed-in user's CRM identity.
  - A fake client serves a synthetic fixture exported from the Fake-CRM seed, applying the CRM's read rules.
  - An HTTP client stub.
- **Account page:**
  - CRM summary, usage, renewals, contacts and subscriptions.
  - Placeholders for Health, Success plan, Playbooks and Timeline.
- **Draft contracts:**
  - The CRM service API (OpenAPI 3.1).
  - The CRM change-event schema.
  - The health write-back schema.
- **Repository tooling:**
  - Tooling: CI (ruff, pytest, pip-audit, build check), Dependabot, CODEOWNERS, PR and issue templates.
  - Docs: CONTRIBUTING, SECURITY, CLAUDE.md, and the docs in `docs/`.

**Known limits**
- No live CRM connection; data is a synthetic fixture as of 2026-12-08.
- In-memory database by default; it resets on restart.
- Health shown is the CRM's own score.
