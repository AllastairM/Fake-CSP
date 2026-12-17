# V2 Phase 4: metric catalog

The canonical metrics a dashboard widget may show (V2 PRD §5.6; architecture §11.4; CSP-D-134). The code is `src/csp/services/metrics.py` (`CATALOG`); this page lists the same entries, and a test checks that every metric id appears here.

**Every calculation is V1's.** Each metric calls the function the V1 report or executive dashboard uses; nothing below is a new formula. `tests/test_dashboards.py` compares each metric with the V1 report for every role, under several filters.

**Every metric runs as the person viewing it** (CSP-D-136): the role decides whether they may see it at all (the *Permission* column, checked with `csp.security`), and their CRM access grant decides which accounts, objects and field classes it covers. The dashboard's owner and its sharing never change that.

**Bounds** (CSP-D-138): at most 10,000 customer accounts in a widget's scope (one count before any work), 25 groups and 12 periods shown, response windows of at most a year, 12 widgets on a dashboard.

## Summary

| Id | Metric | Family | Unit | Shapes | Group by | Options | Permission | All regions (D-11) |
|---|---|---|---|---|---|---|---|---|
| `arr` | ARR | Revenue | money | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `starting_arr` | Starting ARR | Revenue | money | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `new_arr` | New ARR | Revenue | money | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `expansion_arr` | Expansion ARR | Revenue | money | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `contraction_arr` | Contraction ARR | Revenue | money | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `churn_arr` | Churn ARR | Revenue | money | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `grr` | Gross revenue retention (GRR) | Revenue | ratio | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `nrr` | Net revenue retention (NRR) | Revenue | ratio | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `churned_logos` | Churned customers | Revenue | count | value, groups, series | segment, csm, team, region, data_region | kind, period, regions | `revenue` | Approved |
| `customer_accounts` | Customer accounts | Portfolio | count | value, groups | segment, product, csm, team, region, data_region | regions | `crm_data` | Approved |
| `health_distribution` | Health distribution | Health | distribution | distribution, groups | segment, product, csm, team, region, data_region | regions | `health` | Approved |
| `at_risk_accounts` | At Risk or Critical accounts | Health | count | value, groups | segment, product, csm, team, region, data_region | regions | `health` | Approved |
| `renewals_due` | Renewals due | Renewals | count | value | — | renewal_days | `crm_data` | — |
| `renewal_arr_due` | Renewal ARR due | Renewals | money | value | — | renewal_days | `crm_data` | — |
| `arr_at_risk` | ARR at risk | Renewals | money | value | — | — | `revenue` | — |
| `overdue_tasks` | Overdue tasks | Work | count | value | — | — | `task` | — |
| `open_playbooks` | Open playbooks | Work | count | value | — | — | `playbook_execution` | — |
| `open_success_plans` | Open success plans | Work | count | value | — | — | `success_plan` | — |
| `nps` | NPS | Surveys | survey | value | — | date_range | `survey_response` | — |
| `csat` | CSAT | Surveys | survey | value | — | date_range | `survey_response` | — |

Shapes: *value* is one figure; *groups* is one figure per group (`group_by`); *series* is one figure per reporting period, oldest first (a trend); *distribution* is the count in each health status.

## Visualisations

| Visualisation | Shows | Sizes |
|---|---|---|
| Number (`number`) | One figure, large, with its period. Shapes: value. | small, medium |
| Bar chart (`bar`) | A horizontal bar for each group, status or period, with its value written beside it. Shapes: groups, series, distribution. | medium, large |
| Trend (`trend`) | A column for each reporting period, oldest first, with the values in a table. Shapes: series. | medium, large |
| Table (`table`) | The figures as a table. Shapes: value, groups, series, distribution. | small, medium, large |
| Health status mix (`status_mix`) | Each health status with its icon, its word and its count. Shapes: distribution, groups. | small, medium, large |

Every visualisation writes its numbers as text beside or below the graphic; health statuses are badges with an icon and a word, never colour alone.

## Options

| Option | Values | Default |
|---|---|---|
| `kind`: Reporting period | month, quarter, year | quarter |
| `period`: Which period | current, previous | current |
| `renewal_days`: Renewals due within (days) | 30, 60, 90, 180, 365 | 90 |
| `date_range`: Responses in the last (days) | 30, 90, 180, 365 | 90 |
| `regions`: Regions | here, all | here |

## Metrics

### `arr`: ARR

- **Definition:** Annual recurring revenue at the end of the period (today, for the period in progress).
- **Calculation:** Starting ARR + new + expansion − contraction − churn + late adjustments (CSP-D-062, CSP-D-066).
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `ending_arr`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `starting_arr`: Starting ARR

- **Definition:** ARR at 00:00 UTC on the first day of the period.
- **Calculation:** Today's active subscription ARR minus every ARR movement dated on or after that day; each period then starts where the previous one ended (CSP-D-062).
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `starting_arr`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `new_arr`: New ARR

- **Definition:** ARR from new customers in the period.
- **Calculation:** Sum of the CRM's `new` ARR movements dated in the period.
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `new_arr`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `expansion_arr`: Expansion ARR

- **Definition:** ARR added by existing customers in the period.
- **Calculation:** Sum of the CRM's `expansion` ARR movements dated in the period.
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `expansion_arr`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `contraction_arr`: Contraction ARR

- **Definition:** ARR lost to downgrades in the period, as a positive amount.
- **Calculation:** Minus the sum of the CRM's `contraction` ARR movements (recorded negative) dated in the period.
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `contraction_arr`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `churn_arr`: Churn ARR

- **Definition:** ARR lost to customers leaving in the period, as a positive amount.
- **Calculation:** Minus the sum of the CRM's `churn` ARR movements (recorded negative) dated in the period.
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `churn_arr`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `grr`: Gross revenue retention (GRR)

- **Definition:** Share of the starting cohort's ARR kept, ignoring expansion.
- **Calculation:** (cohort starting ARR − cohort losses) ÷ cohort starting ARR; the cohort is accounts with starting ARR > 0 and each account's loss is capped at its starting ARR. No cohort: Not applicable (CSP-D-065).
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `grr`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `nrr`: Net revenue retention (NRR)

- **Definition:** Share of the starting cohort's ARR kept, including expansion.
- **Calculation:** (cohort start − contraction − churn + expansion) ÷ cohort start, over the same cohort as GRR. No cohort: Not applicable (CSP-D-065).
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `nrr`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `churned_logos`: Churned customers

- **Definition:** Customers in the starting cohort that churned to zero ARR in the period.
- **Calculation:** Count of cohort accounts whose ending ARR is zero or less and that have a churn movement in the period.
- **V1 source of the same figure:** revenue.account_figures / revenue.ratios; reports.revenue_figures → `churned_logos`
- **Data:** `revenue_snapshots`, `revenue_periods`, `crm_arr_movements`, `crm_subscriptions`
- **Aggregation:** Sum of the account snapshots in scope (`revenue.combine`); the stored company snapshot when the grant shows every account and no filter narrows the scope
- **Permission:** `revenue` read; **CRM access:** COMMERCIAL field class and ARR movements in the CRM grant; figures cover the accounts whose ARR movements the grant shows
- **Freshness:** Snapshots rewritten by the revenue job (every 15 minutes) when their inputs change; a period is provisional until the ARR movement sync has passed its end, and frozen once closed
- **Drill-down:** the V1 report `revenue_trend`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `customer_accounts`: Customer accounts

- **Definition:** Customer accounts in scope.
- **Calculation:** Count of CRM accounts of type Customer the grant shows, after the dashboard filters.
- **V1 source of the same figure:** reports.dashboard → `accounts`; reports.health_by_group → `accounts`
- **Data:** `crm_accounts`, `health_current`, `csm_assignments`, `cs_teams`
- **Aggregation:** Count
- **Permission:** `crm_data` read; **CRM access:** Customer accounts the CRM grant shows
- **Freshness:** Current health from `health_current`, recalculated on change and at least daily
- **Drill-down:** the V1 report `portfolio`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `health_distribution`: Health distribution

- **Definition:** Customer accounts in each health status (Healthy, Monitor, At Risk, Critical, Not scored).
- **Calculation:** Count of customer accounts in scope by effective health status; unscored accounts are Not scored.
- **V1 source of the same figure:** reports.health_distribution and reports.health_by_group (status columns)
- **Data:** `crm_accounts`, `health_current`, `csm_assignments`, `cs_teams`
- **Aggregation:** Count per status
- **Permission:** `health` read; **CRM access:** Customer accounts the CRM grant shows
- **Freshness:** Current health from `health_current`, recalculated on change and at least daily
- **Drill-down:** the V1 report `health_distribution`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `at_risk_accounts`: At Risk or Critical accounts

- **Definition:** Customer accounts whose effective health status is At Risk or Critical.
- **Calculation:** Count of customer accounts in scope with status At Risk or Critical.
- **V1 source of the same figure:** reports.dashboard → `risky`
- **Data:** `crm_accounts`, `health_current`, `csm_assignments`, `cs_teams`
- **Aggregation:** Count
- **Permission:** `health` read; **CRM access:** Customer accounts the CRM grant shows
- **Freshness:** Current health from `health_current`, recalculated on change and at least daily
- **Drill-down:** the V1 report `health_distribution`, with the dashboard's filters, when the person may run it
- **Combined across regions:** approved (aggregate-only documents, CSP-D-137)

### `renewals_due`: Renewals due

- **Definition:** Open and delayed CRM renewals due within the window, and any overdue.
- **Calculation:** Count of CRM renewals with outcome Open or Delayed and a renewal date on or before today + the window.
- **V1 source of the same figure:** reports.dashboard → `renewals.count`
- **Data:** `crm_renewals`
- **Aggregation:** Count
- **Permission:** `crm_data` read; **CRM access:** Renewals in the CRM grant
- **Freshness:** Synced from the CRM (incremental sync every 15 minutes, plus change events)
- **Drill-down:** the V1 report `renewal_forecast`, with the dashboard's filters, when the person may run it
- **Combined across regions:** not approved

### `renewal_arr_due`: Renewal ARR due

- **Definition:** Current ARR of the open and delayed renewals due within the window.
- **Calculation:** Sum of `current_arr_usd` over the renewals counted by Renewals due.
- **V1 source of the same figure:** reports.dashboard → `renewals.arr`
- **Data:** `crm_renewals`
- **Aggregation:** Sum
- **Permission:** `crm_data` read; **CRM access:** Renewals and the COMMERCIAL field class in the CRM grant
- **Freshness:** Synced from the CRM (incremental sync every 15 minutes, plus change events)
- **Drill-down:** the V1 report `renewal_forecast`, with the dashboard's filters, when the person may run it
- **Combined across regions:** not approved

### `arr_at_risk`: ARR at risk

- **Definition:** ARR of customers that are At Risk or Critical, or whose next renewal is assessed high risk.
- **Calculation:** Sum of account ARR over the accounts in the ARR at risk report.
- **V1 source of the same figure:** reports.dashboard → `arr_at_risk` (reports.at_risk_rows)
- **Data:** `crm_accounts`, `health_current`, `crm_renewals`, `renewal_assessments`
- **Aggregation:** Sum
- **Permission:** `revenue` read; **CRM access:** The COMMERCIAL field class in the CRM grant
- **Freshness:** Current health from `health_current`, recalculated on change and at least daily
- **Drill-down:** the V1 report `arr_at_risk`, with the dashboard's filters, when the person may run it
- **Combined across regions:** not approved

### `overdue_tasks`: Overdue tasks

- **Definition:** Open tasks past their due date on accounts in scope.
- **Calculation:** Count of open tasks with a due date before today.
- **V1 source of the same figure:** reports.dashboard → `overdue_tasks`
- **Data:** `tasks`
- **Aggregation:** Count
- **Permission:** `task` read; **CRM access:** Customer accounts the CRM grant shows
- **Freshness:** Live
- **Drill-down:** the V1 report `tasks`, with the dashboard's filters, when the person may run it
- **Combined across regions:** not approved

### `open_playbooks`: Open playbooks

- **Definition:** Playbooks running, waiting or paused on accounts in scope.
- **Calculation:** Count of playbook executions with status running, waiting or paused.
- **V1 source of the same figure:** reports.dashboard → `open_playbooks`
- **Data:** `playbook_executions`
- **Aggregation:** Count
- **Permission:** `playbook_execution` read; **CRM access:** Customer accounts the CRM grant shows
- **Freshness:** Live
- **Drill-down:** the V1 report `playbooks`, with the dashboard's filters, when the person may run it
- **Combined across regions:** not approved

### `open_success_plans`: Open success plans

- **Definition:** Success plans in draft, active or at risk on accounts in scope.
- **Calculation:** Count of success plans with status draft, active or at_risk.
- **V1 source of the same figure:** reports.dashboard → `open_plans`
- **Data:** `success_plans`
- **Aggregation:** Count
- **Permission:** `success_plan` read; **CRM access:** Customer accounts the CRM grant shows
- **Freshness:** Live
- **Drill-down:** the V1 report `success_plans`, with the dashboard's filters, when the person may run it
- **Combined across regions:** not approved

### `nps`: NPS

- **Definition:** Net promoter score of the responses in the date range.
- **Calculation:** Promoters minus detractors, as a share of responses (−100 to +100) (docs/phase-9/SURVEY_RULES.md).
- **V1 source of the same figure:** reports.dashboard → `surveys.nps`
- **Data:** `survey_responses`
- **Aggregation:** Over attributed responses in scope, plus fully anonymous ones when no filter is set
- **Permission:** `survey_response` read; **CRM access:** Attributed responses follow the CRM grant
- **Freshness:** Live
- **Drill-down:** the V1 report `surveys`, with the dashboard's filters, when the person may run it
- **Combined across regions:** not approved

### `csat`: CSAT

- **Definition:** Customer satisfaction of the responses in the date range.
- **Calculation:** Share of 4 and 5 ratings (docs/phase-9/SURVEY_RULES.md).
- **V1 source of the same figure:** reports.dashboard → `surveys.csat`
- **Data:** `survey_responses`
- **Aggregation:** Over attributed responses in scope, plus fully anonymous ones when no filter is set
- **Permission:** `survey_response` read; **CRM access:** Attributed responses follow the CRM grant
- **Freshness:** Live
- **Drill-down:** the V1 report `surveys`, with the dashboard's filters, when the person may run it
- **Combined across regions:** not approved
