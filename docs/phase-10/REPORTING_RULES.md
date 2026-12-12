# Reporting rules (guide Phase 10)

This page covers the executive dashboard, the reports, saved views and export (PRD sections 4 and 13). The
code is in `src/csp/services/reports.py`, `saved_views.py` and `exporting.py`, and in
`src/csp/web/report_routes.py`.

## 1. Scope: what a figure may include

Every report and every dashboard tile starts from the same scope:

1. **Record level.** The customer accounts the person's CRM grant shows
   (`grant.account_filter("account")`). A CSM sees their own book, a leader sees every customer, and so on
   (ROLE_MAPPING section 4). Totals, charts, group rows and exports are all computed over that scope. A number
   never includes an account the person cannot open.
2. **Filters** (PRD 4): reporting period (dates and revenue period), account, parent, CSM, CS team, segment,
   region, data region, product, health model, health status and renewal window. Every value is checked
   before it reaches a query. Ids must match `^[A-Za-z0-9_-]{1,64}$`, lists must use known values, and
   dates are capped at three years. A value that fails the check is dropped, not passed on.
3. **Field level.** Money columns (ARR, renewal ARR, ARR at risk) appear only when the grant holds the CRM
   COMMERCIAL class. When they are left out, the report says so in a note. Renewals appear only where the grant
   shows renewals.
4. **Report permission.** Each report names its permission object, and `security.can()` decides who may run
   it:

| Category | Reports | Permission |
|---|---|---|
| Portfolio | Customer portfolio; Portfolio by CSM | `crm_data` |
| Health | Health distribution; Health by group; Health trend; Biggest health changes | `health` |
| Revenue | ARR, GRR and NRR trend; Renewal forecast; ARR at risk | `revenue` and the revenue grant check (`revenue.check_read`) |
| Engagement | CS activity; Tasks by owner; Playbook execution; Success plan progress; Automation runs | `cs_activity`, `task`, `playbook_execution`, `success_plan`, `automation` |
| Surveys | Survey results (NPS, CSAT, CES) | `survey_response` |

A refused report returns 403, and the refusal is audited as `permission_denied` on object `report`.

## 2. Dashboard (PRD 4)

| PRD 4 metric | Tile | Links to |
|---|---|---|
| Total customer accounts | Customer accounts | Customer portfolio report |
| Accounts by health status | Health mix | Health distribution |
| At-risk and critical accounts | At Risk or Critical; the table below | Customers filtered by health |
| Upcoming renewals; renewal ARR | Renewals in N days (30 to 365) | Renewal forecast |
| GRR and NRR for the selected period | GRR · NRR | ARR, GRR and NRR trend |
| Expansion ARR | Expansion ARR | same |
| Churn and contraction ARR | Churn and contraction ARR | same |
| ARR at risk | ARR at risk | ARR at risk report |
| Overdue tasks | Overdue tasks | Tasks by owner |
| Open playbooks and success plans | Open playbooks; Open success plans | Playbook execution; Success plan progress |
| NPS and CSAT | NPS · CSAT | Survey results |

Each tile shows only when the person may see it. Every link carries the dashboard's filters.

**Revenue figures.** With no account filter and a company-wide ARR movement scope, the dashboard uses the
company snapshot. Otherwise it combines the snapshots of the accounts in scope (`revenue.combine`). The figures
always match the revenue pages for the same scope.

**ARR at risk** is the ARR of customers in scope whose health is At Risk or Critical, or whose open renewal is
assessed as high risk.

## 3. Saved views and the default dashboard

* A view stores a name, a target (the dashboard or one report) and the filters, checked again on save. Dates
  are kept only if the person chose them, so "last 90 days" stays relative.
* Everyone with `saved_view` write (every role) can save up to 50 views. **Only CS leaders, CS Ops and admins
  may share a view.** A refused share is audited.
* **A shared view runs with the viewer's grant, never the author's.** Opening a leader's view as a CSM shows
  the CSM's own accounts. A view of a report the viewer may not run stays hidden, and opening it returns 403.
* A person can make one view per page their default. With no filters in the address, the dashboard and
  reports use the default. `?clear=1` ignores it.
* Saving, deleting and setting a default are audited (`saved_view_created`, `saved_view_deleted`,
  `default_view_set`).

## 4. Export

* CSV (UTF-8 with BOM, so Excel opens it correctly) and Excel `.xlsx` (openpyxl). An export holds exactly the
  rows, columns and totals on the screen for the same filters, up to 10,000 rows. The Excel file adds an
  "About" sheet listing the filters and notes.
* **Formula injection:** text starting with `=`, `+`, `-`, `@`, tab or carriage return gets a leading `'`.
  In Excel files every text cell is stored as text, never as a formula. Numbers stay numeric.
* Responses are `Content-Disposition: attachment` and `Cache-Control: no-store`. Every export is audited as
  `report_exported`, with the format, row count, filters and whether commercial fields were included.

## 5. What is not included

* **Scheduled or emailed reports.** The PRD does not ask for them, and no email provider is approved
  (CSP-D-092).
* **Cross-region reports in production.** Each regional cell reports on its own accounts. A combined
  executive view across the US and Ireland would use aggregates only (SECURITY_AND_DATA_BOUNDARIES). That
  aggregate service is not built yet. See the release readiness report.
* **Saved segments on the customer list.** A saved view of the Customer portfolio report fills the same need.
