# Playbook, success plan and automation rules (guide Phase 8)

How playbooks, success plans and automations behave, and how the CRM's success plans and risk plays move to the CSP. PRD sections 10 and 11; ownership and migration plan sections 2 and 4.1.

## 1. Templates and versions

- A **template** has a name, category, description, optional segment (a CRM account field and value) and a draft workflow. CS Ops and CS leaders edit templates; everyone else with playbook access reads them (`playbook_template`).
- The **library** installs ten templates once, published as version 1: Customer Onboarding, Adoption, Low Product Usage, At-Risk Customer, Critical Customer Escalation, Executive Engagement, Renewal Management, Expansion Opportunity, Customer Feedback and Customer Offboarding. Installing again adds nothing. "At-Risk Customer (imported)" is a hidden template used only for risk plays from the CRM.
- **Customer Onboarding** references the CRM-owned onboarding project and adds CS steps around it. It never creates or changes CRM onboarding records.
- **Publishing** freezes the draft into `playbook_versions` with a checksum. A published version is never changed: an edit goes into the draft, and publishing it makes the next version. Running executions stay on the version they started with. Archived templates cannot be launched; executions already running continue.
- Every edit carries the template's lock version. A stale edit is refused with "Someone else changed this template", never merged.

## 2. The workflow graph

Node types (PRD 10.2): start, trigger, condition, branch, task, wait, notification, email, assignment, survey, milestone (success plan), escalation and completion.

| Rule | Message when broken |
|---|---|
| Exactly one start, with nothing leading back to it | "Nothing may lead back to the start." |
| At most one trigger, straight after the start | "Use at most one trigger step." / "… must come straight after the start." |
| At least one completion; nothing after a completion | "Add a completion step." / "… ends the playbook, so nothing can follow it." |
| A condition has one `yes` and one `no` way out; a branch one way out per option plus `default`; every other step exactly one | "… needs a connection for: …" / "… has more than one way out for: …" |
| No loops (workflows only move forward) | "The workflow loops back on itself. Playbooks must always move forward." |
| Every step reachable from the start | "Not connected to the start: …" |
| Required settings (task title, wait duration, notification recipients, …) | "… needs a task title." and similar |
| At most 60 steps; waits up to 365 days | — |

Sequential and conditional only: there are no parallel paths (PRD 10.2). Publishing refuses a draft with any problem and lists them all.

**Conditions** (PRD 11.2) use the operators equals, not equals, greater than, less than, contains, does not contain, is empty and is not empty, combined with AND or OR groups nested at most 3 deep and at most 25 rules in total. Fields come from a fixed list (account, health, renewal, usage, success plan and the triggering event), never free paths. Text comparisons ignore case. A rule on a missing value does not hold (except "is empty"). Every evaluation is recorded with the value seen, so the execution page explains each decision. Commercial values show as "[commercial]" to people without the COMMERCIAL class.

## 3. Execution

- **Launching.** A person who may write the account launches a published template from the account's Playbooks tab, or an event launches it (a trigger step or an automation). Only one execution of a template runs per account at a time. Launches from events carry a dedupe key, so an event consumed twice launches once.
- **Steps.** The engine moves from step to step with a compare-and-set on the execution (`current`, `epoch`), without a database transaction, so two workers never apply the same step. Each step's side effect has its own key (`pbx:<execution>:<node>`), so a step that runs twice creates one task, one notification, one email or one milestone.
- **Tasks** have an owner (the account's CSM, the playbook owner, the team manager or a named person), a due date in days, a priority and optional dependencies. A task step can wait until the task is done. Overdue tasks escalate once, after the task's own escalation days or the number in the automation settings (default 2), to the account's CS team manager (or CS leaders when the owner is that manager).
- **Waits** are rows in the work queue with a due time. Nothing waits in memory.
- **Assignment** changes the execution's owner and optionally its open tasks. **Escalation** notifies the CS team manager or CS leaders and records who it went to.
- **Email** goes to CSP users only in this release (internal outbox; no customer email). **Survey** emails a published survey and can wait for the response (from guide Phase 9; see [../phase-9/SURVEY_RULES.md](../phase-9/SURVEY_RULES.md) section 5).
- **Controls.** Pause (nothing moves, tasks stay open), resume, cancel (open tasks and queued work are cancelled), retry a failed step, reassign and add a note. All are audited. Notes and free text are screened for sensitive data.
- **Run-as.** An execution started by a person runs with that person's rights; library triggers run as the system. Each step checks the rights again when it runs: if the person has left or lost the right, the step fails with `permission_revoked`, the playbook owner and CS Ops are told, and the execution waits for a retry.
- **Progress** compares the steps done with the fewest steps left to a completion from the current step; completed executions are 100%. Completion emits `playbook.completed`.

## 4. Durable work and recovery

All delayed or retried work is a row in `work_items` (guide rule 13):

- A worker claims a due item with a 5-minute lease. If the worker dies, the lease runs out and another worker takes the item over (audited as `work_recovered`).
- A failure is retried after 30 seconds, doubling each time up to 1 hour, at most 5 attempts; then the item is **dead**, audited and visible on Automation → Queue, where CS Ops can retry or cancel it. Errors that cannot succeed on retry (permission revoked, unknown work, a deleted template) go straight to dead.
- `repair` finds running executions whose next step has no queued work (a crash between two writes) and queues it again. The `automation` job runs it every cycle.
- Events (`workflow_events`) are leased the same way and kept 90 days.

## 5. Success plans (PRD 10.5)

- One plan per account with status (draft, active, at risk, achieved, closed), summary, owner, objectives and milestones. An objective has an outcome, metric, baseline, target, current value, owner, target date, status, progress (0 to 100) and evidence. A milestone has a title, optional objective, target date, status and evidence.
- Progress is the average of objective progress and the share of milestones done.
- People who may write the account edit its plan. Every save checks the plan's version, keeps a full copy in `success_plan_history` and is audited. Free text is screened for sensitive data.
- A playbook's milestone step adds a milestone once (by key) and does nothing until the CSP owns success plans.

## 6. Automations (PRD 11)

- CS Ops create and change automations; leaders and managers read them. An automation has a trigger (one of the events below), conditions and up to 5 actions, done in order. Active automations cannot be edited: deactivate, edit, activate again. Activating freezes the definition as a numbered version and records whose rights it runs with.
- **Triggers:** account created, subscription change, usage decline (trend crosses −10%), health status change, health alert, renewal approaching (each threshold in the settings, default 90, 60 and 30 days, once per renewal and threshold), support escalation, playbook completed, CSQL created or updated. Survey triggers are listed but cannot be activated until guide Phase 9.
- **Actions:** create task, assign owner, send email, send notification, launch playbook, update record (the priority of the account's open tasks), CRM operation (a read-only health summary note), escalate account, schedule follow-up and request survey. No action writes to the CRM.
- **Runs.** One run per automation version and event (a unique key), queued as work. Conditions are evaluated when the run runs, against current data. Each action has its own key, so a retry repeats only the actions that failed. The permission for each action's object is checked at run time.
- **Test** evaluates the conditions against an account and describes each action without doing anything.
- Runs, the queue, recent events, settings and the migration live on the Automation page.

## 7. Migration of success plans and risk plays (plan 4.1)

| Step | What happens |
|---|---|
| Prepare | Fake-CRM 0.2.5 (contract 1.3.0) serves `success_plan` and `risk_play` with objective evidence and risk play updates. Link CRM users (sign in once). |
| Import | CS Ops runs Automation → Migration → Import. Plans: objectives, evidence (dropped if it fails screening) and owners. Risk plays: one execution each of "At-Risk Customer (imported)", updates as step log entries, the escalation and `escalated_to` kept, the action plan as a note, open plays left running with a task due on the next review date. Both imports are idempotent and audited. |
| Shadow | The CSP copies are read-only until the cutover; the CRM is still the place to change them. A plan can be imported again: copies unchanged in the CSP are refreshed, plans changed in the CSP are kept and counted. |
| Freeze | Agree a time with the CS team; no CRM edits after it. |
| Cutover | The CRM administrator hands `success_plans` and `risk_plays` to the CSP (Admin → CSP ownership), separately or together. The CSP sees it within 60 seconds. Import once more right after. |
| Verify | Counts on the Migration view match the CRM; spot-check evidence, updates and open plays. The CRM refuses changes and shows the open count and a link (`CSP_APP_URL`). |
| Rollback | Hand the capability back to the CRM. The CRM's forms return; its records were never changed. Work done in the CSP since the cutover stays in the CSP and must be re-entered in the CRM by hand. |
