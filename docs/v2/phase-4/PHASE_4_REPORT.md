# V2 Phase 4 completion report: Dashboard Builder and metric catalog

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6.
Date: 2026-12-17.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-4-dashboards` | `main` at 1912dfc |

Committed on the branch only: not pushed, no pull request (the project owner opens it). Fake-CRM and the contract are
unchanged.

## 1. Phase name and status

V2 Phase 4, Dashboard Builder and metric catalog (V2 guide §5).

**Complete and accepted.** The project owner accepted decisions CSP-D-134 to CSP-D-138 on 2026-12-19. Every gate
criterion passes in the test suite (section 12). It ran on the mock database (and the local MongoDB for the
real-database tests) only; cross-region delivery was tested between tenant-region databases on one cluster, not between
AWS regions (guide §3 rule 9).

## 2. Requirements addressed

| Guide work item | Where |
|---|---|
| Canonical metric registry with V1 definitions of ARR, GRR, NRR, churn, contraction and expansion | `csp/services/metrics.py` (`CATALOG`, 20 metrics); `docs/v2/phase-4/METRIC_CATALOG.md` (CSP-D-134) |
| Widget and visualisation catalog | `dashboards.VISUALISATIONS` (number, bar, trend, table, health status mix); widget validation in `dashboards.validate_widget`; templates `_widgets.html` |
| Personal and shared dashboards | `csp/services/dashboards.py`, `csp/web/dashboard_routes.py`, pages `/dashboards`, `/dashboards/{id}`, `/dashboards/{id}/edit` (CSP-D-135, CSP-D-136) |
| Approved cross-region aggregates (D-11) | `csp/services/region_aggregates.py`, worker job `region_aggregates`, widget option `regions: all` (CSP-D-137) |
| Dashboards as a configurable module on the Phase 3 lifecycle | Multi-instance type `dashboard` and single type `dashboard_defaults` in `csp/config_studio/` (registry, lifecycle, fan-out) |

PRD §5.6 items covered: create, edit, duplicate, share, archive, restore, version history; personal and shared
dashboards; templates (three starters: executive, retention, portfolio); role and CS team defaults, and a personal
default; widgets for metrics, distributions, trends and tables; global filters; drill-down to the V1 report behind
each figure; per-widget CSV and Excel export; isolated widget failures. Not built: drag-and-drop layout (widgets are
ordered with Move up and Move down and sized small, medium or large), a scheduled refresh setting (every render reads
current data), and widgets for record lists, maps or text.

## 3. Files created

- `src/csp/services/metrics.py`: the metric catalog and `Run`, which computes a widget as one viewer.
- `src/csp/services/dashboards.py`: definitions, validation, access, saving, defaults and rendering.
- `src/csp/services/region_aggregates.py`: aggregate-only documents, their delivery and the combined figures.
- `src/csp/web/dashboard_routes.py`: the pages and actions.
- Templates: `dashboards.html`, `dashboard.html`, `dashboard_edit.html`, `_widgets.html`,
  `_config_dashboard_defaults.html`.
- `tests/test_dashboards.py`: 30 test functions (67 tests with parameters).
- `docs/v2/phase-4/METRIC_CATALOG.md`, this report.

## 4. Files modified

- `csp/config_studio/registry.py`: `ConfigType.multi` (instances `type:<id>`), `authorize` (an instance-level check)
  and `studio`; `get_type`, `instance_id`.
- `csp/config_studio/lifecycle.py`: multi-instance support (no starting version, `instances`, `config_ids`), the
  `authorize` hook on every write, and archive and restore as activations (`set_archived`); schema helper
  `ensure_instance_schema`.
- `csp/config_studio/fanout.py`: the region check covers every instance.
- `csp/web/config_routes.py`: the studio lists and opens single-instance types only, checks write on every action,
  and shows the dashboard defaults form; `config_studio.html` includes it.
- `csp/services/reports.py`: the executive dashboard's figures split into functions the catalog calls
  (`account_snapshots`, `renewals_summary`, `open_playbooks`, `open_plans`, `survey_headlines`). Output unchanged;
  every V1 report test passes.
- `csp/security.py` and `docs/phase-1/ROLE_MAPPING.md`: objects `dashboard` (write for every role) and
  `dashboard_library` (CS leader and CS Ops write; executive and CS manager read).
- `csp/db/migrations/__init__.py`: step 5. `csp/migration/reconcile.py`: `region_aggregates` is V2-only.
- `csp/integration/worker.py`: job `region_aggregates` (skipped on a database without the V2 schema) and delivery on
  every worker pass.
- `csp/services/modules.py`, `csp/web/app.py`: the Dashboards module and router. `csp/web/deps.py`: the
  Configuration link counts studio types only. `static/style.css`: dashboard grid, widget sizes, trend columns.
- Docs: `DECISIONS.md` (CSP-D-134 to CSP-D-138, open item), `DATA_MODEL.md`, `v2/IMPLEMENTATION_GUIDE.md`
  (status), `CLAUDE.md` (convention).

## 5. Database and schema changes

- **Dashboards are configuration.** Each is an instance `dashboard:<dsh_id>` in `config_versions` and
  `config_activations`; activations of dashboards carry `archived`, with the new kinds `archive` and `restore`.
  No draft is kept: each save validates, tests, publishes and activates one version. Defaults are the single type
  `dashboard_defaults`.
- **`region_aggregates`** (new, every region): aggregate-only figures per region (`docs/DATA_MODEL.md`).
- **`user_preferences.default_dashboard`** (new field).
- **Step 5 `dashboards`**: index `(type, config_id, seq desc)` on `config_activations`; indexes on
  `region_aggregates`. It creates no data.

## 6. API and integration changes

- New pages and form posts under `/dashboards` (list, create, view, edit details, add, change, move and remove
  widgets, archive, restore, restore a version, set or clear my default, widget export). Every POST carries the CSRF
  token; there is no JSON API.
- No CRM call is added. Widgets read the CRM cache and CSP collections through the V1 report code, with the viewer's
  grant. No contract change.

## 7. Tests executed

- `pytest` (whole suite), with `FAKE_CRM_SRC` and `CSP_TEST_MONGODB_URI` set so nothing skips for want of them
- `CSP_TEST_VIA_MIGRATION=1 pytest` (every fixture tenant migrated from V1), the same settings
- `tests/test_dashboards.py` on its own
- `ruff check src tests scripts`
- `pip_audit -r requirements.txt`
- A manual pass in the browser on the development server: signed in as the synthetic CS leader, created a dashboard
  from the executive template, opened it (numbers, status mix, trend) and its edit page.

## 8. Tests passed and failed

Run with `FAKE_CRM_SRC` and `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set, so no test skips.

| Run | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|
| `pytest` | 897 | 897 | 0 | 0 | 0 |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | 897 | 897 | 0 | 0 | 0 |

- `tests/test_dashboards.py`: 67 tests, all passed in both modes.
- `ruff check src tests scripts`: all checks passed.
- `pip_audit -r requirements.txt`: no known vulnerabilities found.

One failure on the first full run, now fixed:
`tests/test_sync_regions.py::test_migration_step_records_that_old_checkpoints_cover_every_region` expected
`migrations.migrate(db)` to apply only step 4; with step 5 added it applied `[4, 5]`. The test now migrates with
`target=4`, which is what it checks. No other existing test changed, and no test was skipped or marked as an expected failure.

## 9. Security and data-residency implications

- **The viewer's access, always.** A widget is computed by `metrics.Run` with the viewer's `CurrentUser` and CRM grant,
  built for that request; the owner's identity is never used. Role permission is checked with `csp.security.can`
  for each metric's permission object, and revenue through V1's `revenue.check_read`; refusals are audited once per
  render. Field-level access is V1's: money figures need the COMMERCIAL field class, renewal ARR needs renewals in
  the grant.
- **Sharing.** A personal dashboard answers 404 to everyone else, including CS leaders and admins; so does a shared
  one outside its audience, and so do its edit and export routes. Sharing needs `dashboard_library` write; the
  owner cannot be changed by editing; the lifecycle's `authorize` hook stops a direct publish by someone who may not
  edit the instance.
- **No executable definitions.** A definition holds catalog choices only; unknown keys, metric ids, visualisations,
  sizes, groups, options and filters are refused (tests include `$where`, a `query` option, a `field` key and
  `<script>` in a title).
- **Bounds.** One count before any work caps a widget's scope at 10,000 customer accounts; groups 25, periods 12,
  widgets 12, definitions 64 KB, 50 dashboards a person, 500 a tenant (CSP-D-138).
- **Tenant boundary.** Dashboards live in the tenant's own databases; another tenant's id answers 404.
- **Cross-region data (D-11).** Only `region_aggregates` documents cross regions: sums and counts with period, region
  and timestamps. The receiving side (`AggregateReplica`) writes only that collection, only the source region's
  documents, and refuses any other shape (tested with a forged region, an account-id key and non-numeric values).
  Combined figures need a full-scope grant and no filters. **Risk:** a region with very few customers makes its
  aggregate close to one account's figures; no minimum cohort size is set (open item).
- **Logging.** Widget failures and slow widgets are logged with the metric id, error class and duration only.

## 10. Cross-repository changes required

None.

## 11. Outstanding issues and risks

- **Mock database only.** Aggregate delivery and the dashboard fan-out between real AWS regions are unverified; the
  cross-region cluster access they use is not in the infrastructure templates (as for Phase 3).
- **Closed V1 periods after migration.** The home region keeps V1's company snapshots, which cover every region's
  accounts. Region aggregates are built from account snapshots, so combined figures are right, but a home-region
  dashboard showing "this region only" for a full-scope viewer reads that company snapshot (V1 behaviour) and so
  includes other regions' accounts for closed V1 periods until they are recomputed. Grouping by data region shows the
  split correctly.
- **Small cohorts** in aggregates (section 9).
- **Not built** (section 2): drag-and-drop layout, refresh scheduling, list, map and text widgets.
- **Defaults in other regions.** A person's own default is kept in the region where they set it, like saved-view
  defaults; role and team defaults are configuration and reach every region.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| Every widget enforces the viewer's access, independent of the dashboard's owner | Pass | `test_a_shared_dashboard_shows_each_viewer_their_own_figures` (8 roles: each widget equals the figure computed with the viewer's own grant, or is refused exactly when the viewer may not see it), `test_the_owners_access_never_reaches_a_viewer`, `test_a_personal_dashboard_is_not_found_by_anyone_else`, `test_the_audience_decides_who_may_open_a_shared_dashboard`, `test_sharing_and_editing_shared_dashboards_need_the_library_permission`, `test_combined_figures_need_access_to_every_account`, `test_widget_export_follows_the_report_permission_and_is_audited` |
| Metrics match the V1 reports | Pass | `test_every_value_metric_matches_the_v1_executive_dashboard` (8 roles × 5 filter sets, every single-value metric), `test_revenue_trends_match_the_v1_revenue_report` (6 roles × 3 period kinds × 3 filter sets, ARR, GRR, NRR and the components), `test_previous_period_figures_match_v1_for_that_period`, `test_health_figures_match_the_v1_health_reports` (5 roles × 5 filter sets × 6 groupings), `test_grouped_revenue_matches_v1_figures_filtered_to_each_group`, `test_combined_revenue_equals_the_v1_company_figures` |
| Queries are bounded | Pass | `test_a_scope_over_the_bound_is_refused_and_the_other_widgets_still_load`, `test_groups_and_series_are_capped`, `test_a_dashboard_holds_at_most_twelve_widgets_and_people_a_bounded_number`, `test_definitions_hold_catalog_choices_only`, `test_one_failing_widget_never_stops_the_others` |

## 13. Isolation tests (V2 extra)

- `test_dashboards_never_cross_tenants`: another tenant cannot open a dashboard id and holds no dashboard versions.
- `test_only_aggregates_cross_regions`: what reaches another region is aggregate-only, and forged documents are refused.
- `test_dashboards_reach_every_region_and_change_only_at_home`: the fan-out copies the same version ids; in the EU cell
  the page shows the dashboard and every change is refused.
- `test_the_studio_never_edits_dashboards_directly`.

Phase 1's isolation tests, Phase 2's migration tests and Phase 3's lifecycle tests pass in both suite runs.

## 14. Migration steps added (V2 extra)

Step 5, `dashboards`: the instance index on `config_activations` and the `region_aggregates` indexes. It runs in
every tenant-region database at provisioning and through `python -m csp.db.migrations`
(`test_schema_step_5_is_registered_and_dashboards_are_v2_only`). The V1 migration copies no dashboards (V1 had
none) and reconciliation ignores `region_aggregates`. The aggregate job does nothing in a database without step 5,
so a V1 database is never written to.

## 15. Residency per region (V2 extra)

| Data | Home region | Other regions |
|---|---|---|
| Dashboard definitions (versions, activations) and dashboard defaults | Yes, changed only here | Copied on save (same ids), read-only |
| Widget figures | Computed on request from the region's own data, never stored | The same |
| A person's own default dashboard | Where they set it | Not copied |
| `region_aggregates` | Its own figures, plus the other regions' copies | The same |
| Account, person or record data | Stays in its region | Never copied by this phase |

**Phase 4 is accepted.** Decisions CSP-D-134 to CSP-D-138 were accepted on 2026-12-19.
