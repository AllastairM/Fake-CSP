# Phase 8 completion report: playbooks, success plans and automation

Format: implementation guide section 5. Date: 2026-12-11.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/phase-8-playbooks` | `main` at da57139 (the Phase 7 merge) |
| Fake-CRM | `feature/csp-success-plans-risk-plays` | `main` at c7a9db2 |

Nothing is committed or pushed yet. The contract moves to 1.3.0. **Merge the Fake-CRM pull request first, then the CSP's.** The CSP checks every CRM response against its own copy of the contract, which forbids unknown fields. A CSP still on 1.2.0 would therefore refuse the migration records, which now carry `evidence` and `updates`.

## 1. Phase and status

Guide Phase 8, playbooks, success plans and automation. **Complete and awaiting review.** Every acceptance criterion is met and verified (section 12). Phase 9 has not been started.

## 2. Requirements addressed

| Guide item | Where |
|---|---|
| Template library | `services/playbook_library.py`: the ten PRD 10.1 templates, published as version 1 at start-up and installed once. Customer Onboarding only references the CRM-owned onboarding project. A hidden "At-Risk Customer (imported)" template is used for the migration |
| Visual builder | `/playbooks/templates/{id}`: a server-rendered SVG diagram (edges that skip rows use lanes on the right) and a form for each step. You can add a step after any path, set it up, remove it, reconnect a path, change details, duplicate, archive and restore, and view any published version. The problems are listed before publishing |
| Trigger and condition builder | `services/conditions.py`: the eight PRD 11.2 operators and AND/OR groups (at most 3 deep, 25 rules), with fields from a fixed list. The builder has rows plus a JSON editor for nested groups. Each evaluation records the value it saw, with commercial values masked |
| Branching | Condition steps (yes/no) and branch steps (options in order, plus a default). The workflow is sequential and conditional only, with no loops (PRD 10.2) |
| Task and milestone creation | `services/tasks.py`: tasks have an owner, due date, priority, dependencies and notes, and can be completed, reassigned or escalated. A milestone step adds a success plan milestone once, and only after the success plan cutover |
| Delays and notifications | Wait steps are queued work with a due time. Notification steps send in-app messages; email steps go to an internal outbox for CSP users only (CSP-D-088) |
| Assignment and escalation | Assignment steps change the playbook owner and, optionally, its open tasks. Escalation steps notify the CS team manager or CS leaders and record who was told. Overdue tasks escalate once |
| Versioning of published workflows | `playbook_versions` is immutable and has a checksum. Edits go to the draft under an optimistic lock, publishing makes the next version, and executions stay on their own version (CSP-D-084) |
| Execution tracking | `services/executions.py` and `/playbooks/executions/{id}`: current step, progress, the flow with the steps done, tasks, a full history (each decision with the values it saw), notes and background work. You can pause, resume, cancel, retry, reassign and add notes, and each action is audited. The Playbooks page lists my work, running playbooks, the library and success plans |
| Success plans | `services/success_plans.py` and the account's Success Plans tab. A plan has a status, summary and owner. Its objectives have an outcome, metric, baseline, target, current value, owner, date, status, progress and evidence, and it has milestones. Progress is shown, every save is kept in history, edits use optimistic locking, and text is screened |
| Durable automation engine | `services/workqueue.py` (CSP-D-081), `services/events.py` (CSP-D-082) and `services/automations.py`: triggers, conditions, ten action types, frozen versions, run-time permission checks and per-action idempotency. The Automation page has rules, runs, the queue, events, settings and the migration |
| Execution logs and retries | Each run records each action's status, result and error. Work items record attempts, the last error, recovery and dead items, and CS Ops can retry or cancel them. Retries repeat only the actions that failed |

The CRM migration (plan 4.1) is also built: success plans and risk plays are imported, kept read-only until each cutover, and can be rolled back. See [PLAYBOOK_RULES.md](PLAYBOOK_RULES.md), section 7.

## 3. Files created

- **Services:**
  - `conditions.py`, `events.py`, `workqueue.py`, `workflow.py` (shared helpers: people, recipients, notify, text screening, actor);
  - `playbooks.py`, `playbook_library.py`, `executions.py`, `tasks.py`;
  - `success_plans.py`, `risk_plays.py`, `automations.py`.
- **Web:** `playbook_routes.py` and `automation_routes.py`.
- **Templates:**
  - `_playbooks.html` (macros: diagram, meter, condition editor, explanations);
  - `playbooks.html`, `playbook_builder.html`, `playbook_template_new.html`, `playbook_version.html`, `playbook_execution.html`;
  - `_account_playbooks.html`, `_account_success_plan.html`;
  - `automation.html`, `automation_form.html`, `automation_run.html`.
- **Tests:** `test_playbooks.py` (20), `test_success_plans.py` (10), `test_automations.py` (16), `test_workflow_events.py` (20) and `test_phase8_pages.py` (7).
- **Docs:** [PLAYBOOK_RULES.md](PLAYBOOK_RULES.md) and this report.

## 4. Files modified

- `db.py`: indexes for the new collections, plus a TTL index and dedupe keys on `workflow_events`.
- `integration/cache.py`: emits workflow events after a newer record lands.
- `integration/worker.py`: the `automation` job (every 10 seconds: refresh the CRM owner flags, consume events, run due work, repair) and the `automation_hourly` job (library, renewal scan, overdue escalation).
- `seed.py`: installs the library.
- `services/health.py`, `services/health_alerts.py`, `services/expansion.py`: emit status, alert and CSQL events.
- `services/modules.py`: Playbooks and Automation are live.
- `web/app.py`: the new routers; version 0.8.0.
- `web/customer_routes.py` and `account_detail.html`: the Playbooks and Success Plans tabs.
- `static/style.css`: styles for the flow, meter, conditions and builder.
- **Contract 1.3.0 (Fake-CSP side):** `contracts/crm-api/openapi.yaml` and `contracts/README.md`. The HTTP client's record schemas and the fake client serve `success_plan` and `risk_play`.
- `scripts/export_crm_fixture.py` and the fixture now include the CRM's 13 success plans and 5 risk plays. Only those keys, the comment and the version changed.
- **Tests:**
  - `test_live_crm.py`: version 1.3.0, plus a new Phase 8 live test;
  - `test_integration.py`: version 1.3.0;
  - `test_health.py`: the event's `processed_at` field;
  - `test_seed_and_pages.py`: the Phase 9 placeholders are now the examples, and the playbooks tab no longer has a placeholder.
- **Docs:** DECISIONS (CSP-D-081 to 091), DATA_MODEL, TEST_PLAN, INTEGRATION and RELEASE_NOTES (0.8.0).

## 5. Database and schema changes

New collections, with fields and indexes listed in [DATA_MODEL.md](../DATA_MODEL.md):

- `playbook_templates`, `playbook_versions`, `playbook_executions`;
- `tasks`;
- `success_plans`, `success_plan_history`;
- `automations`, `automation_versions`, `automation_runs`;
- `work_items`;
- `email_outbox`, `survey_requests`, `escalations`.

Unique keys make every effect happen once:

- **Executions:** `dedupe_key` and `crm_risk_play_id`.
- **Tasks:** `source_key`.
- **Automation runs and work items:** `dedupe_key`.
- **Email:** `key`.
- **Success plans:** `account_id`.

`workflow_events` gained a dedupe key, leases and a 90-day TTL. `notifications` gained a dedupe key. `meta` holds the automation settings and the two import results. There is no migration of existing CSP data: the library installs itself, and every new collection starts empty.

## 6. API and integration changes

- **Contract 1.3.0** (additive). It documents the migration-only `success_plan` and `risk_play` sync records (`MigrationSuccessPlan`, `MigrationRiskPlay`) and adds each objective's `evidence` and each risk play's `updates`. The CSP reads them once, through the HTTP client's contract check, and does not cache them.
- **No new CRM writes.** Phase 8 writes nothing to the CRM (CSP-D-089). The CRM's ownership flags (`GET /meta`, cached 60 seconds) decide when the CSP copies become editable.
- **New CSP pages:** `/playbooks/...`, `/tasks/...`, `/accounts/{id}/playbooks`, `/accounts/{id}/tasks`, the success plan forms under `/accounts/{id}/...`, and `/automation/...`. All of them are server-rendered, with CSRF, and the services check permissions.

## 7. Tests executed

- `ruff check src tests scripts`.
- **`pytest`: 524 tests, 74 of them new in Phase 8:**
  - **20 in `test_playbooks.py`:**
    - Library and versions: the library, immutable versions, publish and lock refusals, and every graph rule.
    - Rights and execution: template rights, archived templates, and the At-Risk template run end to end (tasks, condition, a 14-day wait, review, completion), with the yes path escalating and a branch taking its first matching option.
    - Running playbooks: launch rights and uniqueness, task dependencies, the controls (all audited), screening, launch by event with dedupe, and overdue escalation.
    - **Recovery:** an expired lease is taken over and the step is done once; `repair` finds a step lost between two writes; a delay survives a restart; a run-as person who loses their rights makes the step fail, and a retry resumes it; backoff then dead.
  - **10 in `test_success_plans.py`:** read-only before the cutover; the full plan flow with history and conflicts; account rights; milestones from playbooks; plan import and re-import that keeps CSP changes. Risk play import: open plays stay open, escalations are kept, closed plays are completed, updates go in the log with sensitive text withheld, and the plays are read-only until their cutover.
  - **16 in `test_automations.py`:**
    - Definitions: only CS Ops edit, validation, and survey triggers wait for Phase 9.
    - Running: each action runs once and redelivery does nothing; conditions that do not hold skip the run; active rules cannot be edited, and deactivating cancels queued runs; versions; rights are checked at run time.
    - Failures: retrying only failed actions; retrying and cancelling runs; the launch, follow-up, survey and update actions.
    - Other: a test run changes nothing; settings; the worker job.
  - **20 in `test_workflow_events.py`:** each operator, nesting, the limits, masked explanations, and the step log line with the values seen. Events from cache changes (not during the initial load, once per change); the renewal scan; the CSQL event launches Expansion Opportunity; event leases.
  - **7 in `test_phase8_pages.py`:** every page for CS Ops with no `style=`; the builder paths; roles; build, publish and launch over HTTP, including stale and invalid edits; CSRF; `next` links stay on the site; automation create, test and activate; the migration pages and read-only views.
  - **1 live:** `test_success_plans_and_risk_plays_move_from_the_real_crm`, against the real Fake-CRM app on the new branch, through contract 1.3.0.
- **Fake-CRM** (`feature/csp-success-plans-risk-plays`): ruff clean and 131 tests, 7 of them new in `test_csp_plans_cutover.py`.
- `pip_audit -r requirements.txt`.
- The CI build check (`create_app(load_settings())`, version 0.8.0).
- **In the browser** (the CSP alone, fake mode):
  - **Sam Patel, CSM:** launched At-Risk Customer on Silverline Regional Health and completed the first task. The condition took the no path, the history showed the decision, and the next task was waiting with progress at 57%.
  - **Tessa Wright, CS Ops:**
    - Launched At-Risk again. The history now reads "✕ Health: status equals Critical (saw At Risk)".
    - Added a notification step after the review task of Customer Feedback and published version 2 ("Executions already running stay on their version").
    - Created an automation (health status change, event status equals Critical, internal notification), tested it on an account (it explained why it would not run), and activated it as version 1.
    - Imported the CRM's success plans (13) and risk plays (5, all open).
    - Zephyra Pharma's success plan showed read-only with its banner, three objectives and progress.

## 8. Tests passed and failed

All passed:

- **Fake-CSP:** ruff clean, 524 of 524 tests (none skipped; the live tests ran against the Fake-CRM branch), no known vulnerabilities, build ok (0.8.0). The builder's path display was fixed after that full run, and its page tests (7 of 7) were run again.
- **Fake-CRM:** ruff clean, 131 of 131 tests.

A first full run had 5 failures. Two were live tests that ran while the CRM checkout was being edited; both pass. The other three were older tests that expected the Phase 8 placeholders; they were updated (item 5 below).

Found during verification and fixed. Each fix that changes behaviour has a test.
1. **The step history did not show the values a decision saw.** It showed only the rule text. Condition and branch steps now record each rule with the value seen, with commercial values masked (`conditions.saw`).
2. **The builder's "Change path" control showed the first step in the list, not where the path goes now.** It now shows each path's current target and preselects it.
3. **The steps could read stale ownership flags.** They read the cached CRM owner flags, which nothing refreshed between page views. The `automation` job now refreshes them on every cycle.
4. **Earlier, while building:**
   - audit entries received a bare user id;
   - a template context key collided with `render`'s own argument;
   - `csrf_input` was missing in macros;
   - field names collided between action types on the automation form;
   - account names were blank;
   - the start step was logged twice and not counted as done;
   - a disabled Publish button looked active;
   - edges were drawn through other steps;
   - a work kind could be unknown after a restart (handlers now load before work runs).
5. **Tests that expected Phase 8 placeholders, or the Phase 5 event field `consumed_by`,** were updated.

## 9. Security and data-residency implications

- **Permissions** follow ROLE_MAPPING for `playbook_template`, `playbook_execution`, `task`, `success_plan` and `automation`. Refusals are audited.
  - Record-level writes use the account rule: leaders any account, managers their team, CSMs their own accounts.
  - Executions and automations check their run-as person's rights again whenever a step or action runs (CSP-D-086, CSP-D-087).
- **No customer email and no CRM writes.** Email goes to CSP users only. Survey requests wait for Phase 9. "CRM operation" is a read-only note.
- **Screening:** all free text (notes, task text, objectives, evidence, reasons and messages) is screened for patient, government-id, contact and payment details and refused if it matches. Imported CRM evidence and updates that fail screening are withheld, never stored.
- **Commercial values** are masked in condition explanations and step logs for anyone without COMMERCIAL.
- **Audit:**
  - Templates: every change and every publish.
  - Executions: start, every control, notes and failures.
  - Tasks, plans and automations: task changes, plan saves (with full copies in history), automation changes, activations, test runs, run retries and cancellations.
  - Work queue and migration: work recovery, dead items, retries and cancellations, and both imports.
- **Data residency:** no new processing location. Executions, tasks, plans and escalations carry the account's `data_region`.

## 10. Cross-repository changes required

**Fake-CRM `feature/csp-success-plans-risk-plays`** (version 0.2.5, T-30), to be merged first:
- **Contract 1.3.0** (an exact copy of the CSP's). `CONTRACT_VERSION` is now 1.3.0. The `success_plan` serializer adds objective `evidence`, and the `risk_play` serializer adds `updates`.
- **After each cutover the CRM refuses changes:** open, update and escalate a risk play; add and update an objective. It keeps its records as read-only history, says how many playbooks were open when they moved, and links to the CSP's tabs. The CS portfolio shows "In the CSP". Rollback restores the forms.
- **New setting `CSP_APP_URL`** (http(s); https in production) for those links.
- Docs: DECISIONS T-30, RELEASE_NOTES, README and `.env.example`.

## 11. Outstanding issues and risks

1. **Release order.** Merge the Fake-CRM PR first (see the top of this report).
2. **Email and surveys are internal or deferred.** No customer email provider is approved. Survey triggers and sending arrive in Phase 9.
3. **Executions started before a CRM cutover.** Playbook milestone steps that ran before the success plan cutover added nothing (they say "Skipped"). They are not replayed afterwards.
4. **Imported objectives start at 0% progress** unless achieved, because the CRM had no progress value. CSMs update them after the cutover.
5. **Rollback is one way.** Work done in the CSP after a cutover stays in the CSP. The CRM's records are never changed, so a rollback restores the CRM as it was at the freeze.
6. **CI does not run the live tests** (CSP-D-029), including the new Phase 8 live test.
7. **The automation test asks for an account id** rather than offering a picker. This is a usability point for the Phase 10 polish.
8. **Run time.** Background work is polled every 10 seconds, so a step after a completed task runs at once (inline), but a step queued by an event can take up to 10 seconds. The suite now takes about 12 minutes.

## 12. Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| Templates | Met | `test_library_has_the_ten_prd_templates_published`, `test_published_versions_are_immutable_and_executions_stay_on_theirs`, `test_publish_refuses_a_broken_draft_and_stale_edits`, `test_template_permissions`, `test_archived_templates_cannot_launch_but_running_ones_continue` |
| Visual workflows | Met | `test_builder_operations_and_validation`, `test_build_publish_and_launch_over_http`, `test_modules_are_live_and_pages_render_for_cs_ops` (every builder step); checked in the browser (step added and version 2 published) |
| Branches | Met | `test_condition_takes_the_yes_path_and_escalates`, `test_execution_runs_tasks_branch_wait_and_completes` (no path), `test_branch_picks_the_first_matching_option`, `test_each_operator`, `test_and_or_groups_nest` |
| Execution | Met | `test_execution_runs_tasks_branch_wait_and_completes`, `test_reassign_note_pause_resume_cancel`, `test_health_event_launches_at_risk_once`, `test_a_matching_event_runs_every_action_once`, `test_csql_created_launches_the_expansion_playbook` |
| Task tracking | Met | `test_task_dependencies_block_completion`, `test_overdue_tasks_escalate_once`, `test_next_links_cannot_leave_the_site`; the account Playbooks tab and My work |
| Success plans | Met | `test_plan_objectives_milestones_progress_and_history`, `test_only_people_who_may_write_the_account_change_its_plan`, `test_playbook_milestones_land_on_the_plan_once`, the import and cutover tests, and the live migration test |
| Automation recovery | Met | `test_a_step_interrupted_by_a_restart_is_recovered_once`, `test_repair_requeues_a_step_lost_between_two_writes`, `test_a_delay_survives_a_restart`, `test_permission_is_checked_when_the_step_runs`, `test_transient_failures_retry_with_backoff_then_die`, `test_a_failing_action_is_retried_without_repeating_the_others`, `test_failed_runs_can_be_retried_and_queued_runs_cancelled`, `test_events_are_leased_so_two_workers_do_not_take_the_same_one`, `test_unknown_or_permanently_failing_work_is_not_retried` |

**STOP for review.** Nothing is committed or pushed. Phase 9 will not start until you ask.
