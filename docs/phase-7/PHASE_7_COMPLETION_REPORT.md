# Phase 7 completion report: revenue, renewals and expansion

Format: implementation guide section 5. Date: 2026-12-11.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/phase-7-revenue` | `main` at 71d3004 (the Phase 6 merge) |
| Fake-CRM | none | No change this phase |

Nothing is committed yet. Only Fake-CSP changes, so there is one commit and one pull request. The contract does not change; it stays at 1.1.0.

## 1. Phase and status

Guide Phase 7, revenue, renewals and expansion. **Complete and awaiting review.** Every acceptance criterion is met and verified (section 12). Phase 8 has not been started.

Two points need your attention:

1. **The Fake-CRM seed ledger disagrees with its own subscriptions** on two accounts (section 11, item 1). The CSP reports this as unexplained ARR and a data issue rather than hiding it. Fixing the seed is a Fake-CRM change that I have not made.
2. **No revenue by product** (section 11, item 2). The PRD asks for it, but a CRM ARR movement carries no product, so the CSP cannot split movements by product without inventing data.

## 2. Requirements addressed

| Guide item | Where |
|---|---|
| Import CRM commercial references | Contracts, ARR movements and opportunities were already synced (contract 1.1.0); the fake fixture now has them too, with accounts that show expansion, contraction and churn (CSP-D-077). Assessments and CSQLs keep only references to CRM records (`crm_renewal_id`, `current_arr_ref`, `crm_opportunity_id`) |
| Define revenue movement and reporting period rules | [REVENUE_RULES.md](REVENUE_RULES.md): sources, calendar UTC periods, point-in-time ARR, chaining, formulas, cohort, completeness, closing, late corrections, currency and access. Decisions CSP-D-062 to CSP-D-069 |
| Create historical snapshots | `services/revenue.py`: `revenue_periods` and `revenue_snapshots` for months, quarters and years at company, segment, CSM and account scope. Periods close automatically (or early, by CS Ops) and are frozen; late CRM corrections become flagged adjustments in the next open period, counted once |
| Calculate ARR, GRR and NRR | `account_figures`, `ratios` and `combine`: pure functions, tested against ten defined cases read from the rules document |
| Build renewal assessments linked to CRM renewals | `services/renewals.py`: one assessment per CRM renewal (unique), storing the CS view only, versioned with history, audited and screened. ARR, date, outcome and forecast are read live from the CRM cache |
| Build renewal dashboards and risk views | `/revenue/renewals`: renewals in a configurable horizon with windows (overdue, 30 days, 31 to 90 days, later), CS risk, rule-based suggested risk with labelled reasons, owner, next action, review date and filters; ARR by risk and unassessed. Each account's Revenue tab shows its renewals with the assessment form |
| Track expansion signals | `services/expansion.py` `signals`: seat utilisation (threshold in settings), renewals expecting more ARR, and AI expansion signals (labelled). Dismiss with a reason or start a CSQL from one |
| Build CSQL qualification | MEDDPIC (seven components with evidence) and configurable rules: minimum ARR, latest close, components needed, components always required. A checklist on the CSQL page; submit is refused until every rule passes |
| Integrate CSQLs with standard CRM expansion opportunities | Submit queues one `POST /expansion-opportunities` through the outbox with the CSQL id as idempotency key. The CSQL follows its opportunity's stage, Closed Won and Closed Lost, from events, sync and the revenue job's catch-up |
| Implement idempotency and failure recovery | Atomic draft-to-submitted; one outbox entry per CSQL; replays return the same opportunity; a CRM rejection returns the CSQL to draft and a corrected resubmission reuses the same key; a failed delivery can be sent again with the same key; outcomes older than the current submission are ignored; closing periods is leased; snapshots are rewritten only when their inputs change; the revenue job reconciles CSQLs with the outbox and the opportunity cache |

Also built: revenue settings and the reporting periods page (CS Ops), and two more verified facts in Customer Intelligence (the CS renewal risk and CSQLs in progress).

## 3. Files created

- `src/csp/services/revenue.py`: rules, settings, inputs, formulas, snapshots, adjustments, closing, the revenue job and access-controlled reading.
- `src/csp/services/renewals.py`: renewal assessments, suggested risk, history and the dashboard.
- `src/csp/services/expansion.py`: expansion signals, CSQLs, qualification, submission, outbox and opportunity hooks, reconciliation.
- `src/csp/web/revenue_routes.py`:
  - GET `/revenue`, `/revenue/renewals`, `/revenue/expansion`, `/revenue/settings`; POST `/revenue/settings`.
  - POST `/revenue/periods/{kind}/{period}/close`.
  - POST `/accounts/{id}/renewals/{renewal_id}/assessment`; POST `/accounts/{id}/signals/dismiss`.
  - GET `/accounts/{id}/csqls/new`; POST `/accounts/{id}/csqls`; GET and POST `/accounts/{id}/csqls/{csql_id}`; POST `/accounts/{id}/csqls/{csql_id}/submit`, `/withdraw` and `/resend`.
- Templates: `_revenue.html` (shared macros), `revenue.html`, `revenue_renewals.html`, `revenue_expansion.html`, `revenue_settings.html`, `csql_form.html`.
- Tests: `tests/test_revenue.py`, `tests/test_renewals_expansion.py`.
- Docs: `docs/phase-7/REVENUE_RULES.md`, this report.

## 4. Files modified

- `scripts/export_crm_fixture.py` and `src/csp/crm_client/fixtures/crm_fixture.json`: contracts, ARR movements, opportunities and six example accounts; the CRM's integration user is left out. Every existing record is unchanged.
- `src/csp/crm_client/fake.py`: serves contracts, ARR movements and opportunities, with commercial redaction; `create_expansion` adds a real opportunity; `set_opportunity_stage` for tests and the demo.
- `src/csp/integration/outbox.py`: records why a write-back failed (`error_kind`) and tells the CSQL; `inbox.py` calls `revenue.on_crm_change`; `worker.py` adds the `revenue` job.
- `src/csp/db.py` (indexes), `security.py` (`revenue_settings`), `services/modules.py` (Revenue is no longer a placeholder), `services/intelligence.py` (two facts), `web/app.py` (routes, start-up snapshots, version 0.7.0), `web/customer_routes.py` (the Revenue tab), `web/deps.py` (`money` and `pct`), `web/static/style.css`, `templates/account_detail.html` (the Revenue tab content).
- Tests: count constants for the larger fixture (`test_assignments.py`, `test_customer_360.py`, `test_health.py`); the placeholder page test moved to Playbooks (`test_seed_and_pages.py`); two live tests (`test_live_crm.py`).
- Docs: `DECISIONS.md` (CSP-D-062 to CSP-D-079 and open items), `DATA_MODEL.md`, `SECURITY.md`, `INTEGRATION.md`, `TEST_PLAN.md`, `README.md`, `RELEASE_NOTES.md`; `pyproject.toml` 0.7.0.

## 5. Database and schema changes

New collections (all CSP-owned; details in DATA_MODEL):

| Collection | Holds |
|---|---|
| `revenue_settings` | Reporting and qualification settings, versioned |
| `revenue_periods` | Each period, its state, and what it froze and absorbed when it closed |
| `revenue_snapshots` | Figures per period, scope and scope id (unique), with an input hash |
| `revenue_adjustments` | Late corrections to closed periods, kept the first time seen |
| `revenue_state` | The revenue job's last run |
| `renewal_assessments` | One per CRM renewal (unique `crm_renewal_id`); no commercial fields |
| `renewal_assessment_history` | Every saved version |
| `csqls` | CSQLs with MEDDPIC, status, history and the CRM opportunity reference (unique, sparse) |
| `expansion_signal_states` | Dismissed and converted signals |

No migration is needed: the collections fill on first run, and the revenue job builds snapshots for the history window on start-up.

## 6. API and integration changes

- **No contract change** (1.1.0). The CSP reads contracts, ARR movements, subscriptions, renewals and opportunities from its cache, and writes only the CSQL expansion opportunity, once, through the outbox.
- **Events:** an `opportunity` event updates its CSQL; `arr_movement`, `subscription` and `account` events bring the revenue job forward.
- **Job:** `revenue` every 15 minutes: recompute open periods, close what is due, recompute again if anything closed, and reconcile CSQLs. It is on Integration health with **Run now**.
- **Permission:** `revenue_settings` (read: executives, leaders, managers; write: CS Ops).

## 7. Tests executed

- `ruff check src tests scripts`.
- `pytest`: 444 tests, 60 new:
  - 36 in `test_revenue.py`: the ten formula cases from the rules document, that its table and cases agree, not averaging ratios, sign issues, period bounds, money and ratio display; on the fixture, start-up snapshots and closing, chaining and reconciliation with the ledger and subscriptions, every movement type, scopes adding up, idempotent recomputation, late corrections (changed, added, removed) carried once and never counted again, close rules and order, early close by CS Ops only, the close lease and recovery, settings, and access by role, CRM class and assignment.
  - 22 in `test_renewals_expansion.py`: assessments linked to CRM renewals without commercial fields, uniqueness and locking, live CRM values, the dashboard listing each renewal once, closed renewals read-only, permissions, screening, suggestions; signals; CSQL qualification, exactly one opportunity through double submit and replay, won and lost through events and the catch-up, rejection and corrected resubmission, failed delivery sent again, screening, eligibility, withdrawal, sales visibility and redaction, intelligence facts.
  - 2 live, against the real Fake-CRM app in the same process: `test_a_csql_creates_exactly_one_crm_opportunity_and_follows_it` and `test_revenue_from_the_real_crm_ledger_matches_its_report_and_writes_nothing`.
- `pip_audit -r requirements.txt`.
- The CI build check (`create_app(load_settings())` with `CSP_ENV=test AUTH_MODE=dev CRM_MODE=fake SEED_ON_START=false`, version 0.7.0).
- **In the browser** (the CSP alone in fake mode):
  - **Sam Patel, CSM, on Silverline Regional Health.** The Revenue tab showed the CRM renewals and contracts, ARR and retention for the quarter and year to date, a read-only closed renewal, and the January renewal with a suggested risk of High (health At Risk, CRM confidence Low, and a labelled AI signal). He saved an assessment (High, 70%, next action "Book QBR with the COO"). He created a CSQL (Additional sites, $18,000); the checklist showed it qualified, and he submitted it.
  - **Tessa Wright, CS Ops.** Ran the outbox job from Integration health ("sent 1"; the revenue job is listed). The settings page showed version 1 and the periods: months to November, quarters to Q3 and 2025 closed automatically, the current ones open with the reason. Her CRM grant has no commercial class, so the revenue page explains why it shows no figures (checked by `test_revenue_needs_the_role_and_the_crm_commercial_class`).
  - **Elena Petrova, CS leader.** The 2026 revenue page: starting ARR $553,900, ending $1,259,500, GRR 86.2%, NRR 88.9%, the bridge (new $760,300; expansion $21,800, of which $14,900 counts in NRR; contraction $5,900; churn $70,600 and 2 customers lost), the −$0.01 rounding note, segments, CSMs and the accounts that moved. The renewal dashboard showed Sam's assessment; the expansion page showed the CSQL in the CRM pipeline ($18,000) and the signals.
  - **Rachel Kim, Sales.** Revenue figures and the account's renewals, read-only: no assessment form and no CSQL button.

## 8. Tests passed and failed

All passed: ruff clean, 444 of 444 tests (none skipped, the two new live tests included), no known vulnerabilities, build ok (0.7.0). Fake-CRM is unchanged. In the final log, pytest's per-test summary lists all 444 as passed, but its closing totals line didn't print, so I checked the count against `--collect-only`.

Found during verification and fixed. Each fix that changes behaviour has a test.
1. **A rejected CSQL could not be sent again.** After the CRM refused it and the user corrected it, the outbox's unique key returned the old failed entry, so nothing was sent and the CSQL waited forever. A corrected resubmission now reuses that entry with the new body, and an outcome older than the current submission is ignored.
2. **A won or lost CSQL stopped following the CRM.** The catch-up skipped them, so a seller correcting Won to Lost never reached the CSP. It now includes them.
3. **GRR could go below what an account had.** An account that expanded and then churned everything counted a loss larger than its starting ARR. Each account's loss is now capped at its starting ARR (case RC-06).
4. **Zero losses showed as "$-0".** The money filter now treats negative zero as zero.
5. **"Figures to 2026-12-12"** meant midnight at the start of the 12th; it now says "up to and including 2026-12-11".
6. **Revenue macros could not see the page context**, so the pages failed to render; they are now imported with context.
7. **The revenue job took 10 seconds for 39 accounts.** Closing each period ran a full recomputation, and every snapshot cost a database update and a lookup. It now recomputes once before closing and compares stored hashes from one read: 0.66 seconds on a first run, 0.04 seconds when nothing changed. The slow job had made `test_jobs_run_when_due_and_only_once` fail, because the 10-second jobs came due again during one pass.
8. Smaller fixes: "attempt 0" before the first delivery; the GRR rule text now mentions the cap.
9. **Tests that depended on the old fixture:** three health counts (22 to 26 accounts), and the live batch-sync test, which now starts a full pass (the new fixture's later timestamps meant a sync from its watermark found too few accounts to fail on page 3).

My own `sed` edit rewrote the line endings of twenty-two unrelated templates; I restored them from git, so the diff has only real changes.

## 9. Security and data-residency implications

- **The CRM stays the owner** of contracts, renewals, ARR movements and opportunities. The CSP stores references and its own CS records, and writes one thing to the CRM: the CSQL opportunity, once.
- **Access** (checked in the services; refusals audited):
  - Revenue figures need `revenue` and the CRM's COMMERCIAL class and ARR movement scope. Company, segment and CSM figures need a grant covering every account; everyone else sees their own accounts combined.
  - Assessments and CSQLs follow the record-level rule (leaders any account, managers their team, CSMs their accounts); sales, executives and CS Ops read. Amounts are "Hidden by CRM" without the commercial class.
  - Settings and closing periods are CS Ops only.
- **No PHI or restricted content.** Text bound for the CRM (CSQL fields and MEDDPIC evidence) and CS text kept in the CSP is screened and refused when it looks like patient, government-id, contact or payment details.
- **Audit:** assessments (without free text), every CSQL step, signal dismissals, settings changes, period closes (who, or automatic) and late corrections.
- **Data residency:** no new processing location. Revenue is computed in the CSP from the cache; nothing is sent anywhere except the CSQL to the CRM.

## 10. Cross-repository changes required

None for Phase 7: the contract stays at 1.1.0 and Fake-CRM is unchanged.

Suggested for later (not done):
- **Fake-CRM seed:** make acc_00076's and acc_00088's subscriptions include their 2026 expansions, and remove the one-cent differences (section 11, item 1).
- **Contract:** a product on each ARR movement, if revenue by product is wanted (section 11, item 2).

## 11. Outstanding issues and risks

1. **The Fake-CRM seed ledger disagrees with its subscriptions.** acc_00076 and acc_00088 have 2026 expansion movements ($1,500 and $3,500) that their subscriptions don't include, and three accounts are a cent apart. Rolling back gives them negative ARR on 1 January. The CRM's own retention report counts that negative amount in its starting ARR; the CSP starts those accounts at zero, shows the −$5,000.04 as unexplained and lists the accounts as data issues. The live test checks that this is the only difference.
2. **No product scope** (CSP-D-063): needs a product on each CRM ARR movement.
3. **Restated history.** If the CRM changes its ledger for a period that is still open, the open snapshots change; once closed, they never do. Adjustments are counted in ending ARR, not in the ratios, by design.
4. **Assigned users see "Your accounts" only.** A CS manager's CRM grant is still the CSM scope in the fixture and seed (open item C14 in DECISIONS), so managers see their own accounts, not their team's.
5. **Suggested risk is rules**, not a model: health status, CRM forecast confidence and AI renewal signals. It never sets the risk.
6. **CI does not run the live tests** (CSP-D-029), including the two new Phase 7 live tests.
7. **Test run time.** The suite takes longer than in Phase 6, mostly from tests that start the app and build a year of snapshots. Parallel tests would help (Phase 10).

## 12. Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| Revenue formulas pass defined test cases | Met | Ten cases (RC-01 to RC-10) defined in [REVENUE_RULES.md](REVENUE_RULES.md) and read from it by `test_revenue_formula_cases_from_the_rules`; `test_the_rules_table_and_the_test_cases_list_the_same_cases`. On data: `test_each_period_starts_where_the_last_ended_and_reconciles_with_the_ledger`, `test_movements_drive_every_type_and_retention`, `test_scopes_add_up_to_the_company`, and the live comparison with the CRM's own retention report |
| Historical snapshots are stable | Met | `test_recomputing_is_idempotent` (nothing written, nothing changed), `test_a_closed_period_never_changes_and_a_late_correction_is_carried_forward_once`, `test_a_removed_movement_in_a_closed_period_is_a_negative_adjustment`, `test_an_interrupted_close_is_finished_by_the_next_run_and_a_live_lease_blocks_a_second`; the live revenue test runs the job twice and writes nothing the second time |
| Renewal assessments do not duplicate CRM commercial renewals | Met | Unique `crm_renewal_id`; no ARR, date, outcome or forecast stored (`test_an_assessment_links_to_the_crm_renewal_and_copies_no_commercial_fields`); values read live (`test_the_crm_commercial_record_is_shown_live_not_stored`); one per renewal with locking (`test_one_assessment_per_crm_renewal_with_optimistic_locking`); the dashboard lists each CRM renewal once (`test_the_dashboard_lists_each_crm_renewal_once`) |
| CSQL creates exactly one CRM opportunity | Met | `test_a_csql_creates_exactly_one_crm_opportunity` (double submit and replay), `test_a_crm_rejection_returns_the_csql_to_draft_and_a_corrected_one_goes_once`, `test_a_failed_delivery_is_sent_again_with_the_same_key`, and live against the real Fake-CRM: `test_a_csql_creates_exactly_one_crm_opportunity_and_follows_it` |

**STOP for review.** Nothing is committed or pushed. Phase 8 will not start until you ask.
