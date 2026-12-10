# Phase 5 completion report: configurable health scoring

Format: implementation guide section 5. Date: 2026-12-10.

| Repository | Branch | From |
|---|---|---|
| Fake-CRM | `feature/phase-5-health-summary` | `main` at cca7882 (the owner-follows-CSM merge) |
| Fake-CSP | `feature/phase-5-health` | `main` at fb0a048 (the owner-follows-CSM merge) |

Nothing is committed yet. Each repository gets its own commit and pull request, and the Fake-CRM pull request (0.2.3) merges first. The contract does not change; it stays at 1.1.0.

## 1. Phase and status

Guide Phase 5, configurable health scoring. **Complete and awaiting review.** Every acceptance criterion is met and verified (section 12). Phase 6 has not been started.

## 2. Requirements addressed

| Guide item | Where |
|---|---|
| Health model administration | `services/health_models.py`, `/health/models` pages. CS Ops can create a model (blank or copied), edit its draft, publish it, retire it or bring it back, and discard the draft. Leaders, managers and executives can read models. Every change is audited |
| Category and weight configuration | Add, edit, deactivate, reactivate or delete categories. Active weights must add up to 100. Each category's effective weight after reweighting is shown |
| Rule builder and condition evaluation | Criteria come from a 19-signal catalog (`services/health_signals.py`) with a weight and a critical flag. Each criterion has up to 8 rules, each a comparison and a score, plus an "otherwise" score. Comparisons depend on the signal type: numbers, yes/no and choices. The first matching rule wins (`services/health_engine.py`) |
| Segment/model assignment | Each model can be limited by lifecycle stage, industry, region or product, and models have a priority. There is exactly one default model, and it cannot be retired. The Models page shows how many accounts each model scores |
| Missing-data treatment | Set per model: exclude and reweight, score as zero, or use the last known value up to an age limit. Inputs older than the stale limit count as missing. Below the minimum coverage the account shows "Not enough data" and gets no score. Every missing or stale input is listed, along with what covered it (CSP-D-043) |
| Score previews and validation | Previewing a draft scores sample accounts, or chosen ones, with the draft, beside each account's current score and the CRM's. It stores nothing. Validation messages appear while editing, and publishing is refused until the draft is valid |
| Model versioning | `health_model_versions` holds the published versions and never changes them. Every score names its model and version, and each version has its own read-only page |
| Scheduled and event-driven recalculation | `health_queue` and the `health_events` job (every 30 seconds) recalculate after CRM change events for scoring inputs and after CSP activity or relationship changes. The `health_daily` job rescores anything older than 24 hours. Publishing rescores every account. People can also recalculate one account or all of them. The queue survives restarts and keeps changes that arrive while an account is being scored (CSP-D-046) |
| Historical score storage | `health_scores` is append-only. A row is written when something changed, at least daily, or on a manual recalculation or override. The CRM's own history is imported once, read-only, into `health_legacy_history` |
| Score explanations and health trends | The Customer 360 Health tab shows the score, model and version, coverage, what pulls the score down, missing data, and each category with its effective weight, points and criteria (value, source, date, matched rule). It also shows changes since the last score, a 7-day trend, a history chart and table, legacy history and alerts. Health changes also appear on the timeline |
| Alerts and health-triggered workflow events | `services/health_alerts.py` and the `/health/alerts` page. Rule kinds are: entered a status, below a score, decline, and critical input missing. Rules choose their recipients. Alerts fire on the transition, resolve themselves, and can be acknowledged or closed. Each alert creates notifications and a `workflow_events` entry (`health.alert_raised`) for Phase 8 |
| Controlled CRM health summary projection | Nothing is sent while the CRM owns health; the CSP runs in shadow and shows a comparison. After cutover the CSP sends the summary through the outbox when the score, status or trend changes, and at least daily (CSP-D-049). In Fake-CRM, the stored health becomes the summary only, and the account page shows it read-only with a link back. Recompute, override and the red-health alert are off (T-27) |

Also built: manual overrides with a reason and an expiry (CSP-D-047). CSP health status now drives the badges, filters and dashboard tile across the app.

## 3. Files created

**Fake-CSP**
- `src/csp/services/health_engine.py`, `health_signals.py`, `health_models.py`, `health.py`, `health_alerts.py`
- `src/csp/web/health_routes.py`
- `src/csp/web/templates/health.html`, `health_models.html`, `health_model.html`, `health_model_version.html`, `health_preview.html`, `health_alerts.html`
- `tests/test_health_engine.py`, `tests/test_health.py`
- `docs/phase-5/PHASE_5_COMPLETION_REPORT.md`

**Fake-CRM**: none.

## 4. Files modified

**Fake-CSP**
- App:
  - `config.py` and `.env.example`: `CSP_PUBLIC_URL`.
  - `db.py`: indexes.
  - `seed.py`: seed version 4, with the default model and alert rules.
  - `crm_client/fake.py`: usage dates are current, `health_history` sync, and the CRM's handling of health summaries.
  - `integration/inbox.py`, `outbox.py`, `worker.py`: recalculation hook, projection outcome, and two jobs.
  - `services/assignments.py`: ownership per capability.
  - `services/customers.py`: CSP health on lists, filters, dashboard and rollup.
  - `services/engagement.py`: activity and relationship changes queue a recalculation.
  - `services/modules.py`, `services/timeline.py`.
  - `web/app.py`: routes, startup scoring in fake mode, version 0.5.0.
  - `web/customer_routes.py`.
  - Templates: `_macros.html`, `account_detail.html`, `accounts_list.html`, `home.html`, `product_detail.html`.
  - `static/style.css`.
- Tests: `test_customer_360.py` (the health filter uses CSP statuses), `test_seed_and_pages.py` (placeholders now point to Phase 6), `test_live_crm.py` (Phase 5 end to end).
- Docs: `README.md`, `RELEASE_NOTES.md` (0.5.0), `pyproject.toml` (0.5.0), `docs/DATA_MODEL.md`, `docs/INTEGRATION.md`, `docs/SECURITY.md`, `docs/DECISIONS.md` (CSP-D-041 to 051, and the Phase 4 open item on support and sales access is closed), `docs/TEST_PLAN.md`.

**Fake-CRM**
- `src/crm/services/csp_writes.py`: a CSP summary replaces the whole health record.
- `src/crm/services/health.py`: `managed_in_csp`; the red-health alert stands down.
- `src/crm/services/csp_api.py`: the support summary sync snapshot is taken after the refresh.
- `src/crm/web/routes_cs.py`: recompute is refused.
- `src/crm/web/routes_records.py`: no override.
- Templates: `account_detail.html` (read-only summary), `cs_portfolio.html`, `_macros.html`.
- `src/crm/web/app.py`, `pyproject.toml` (0.2.3).
- `tests/test_csp_service_api.py`.
- `README.md`, `RELEASE_NOTES.md` (0.2.3), `docs/DECISIONS.md` (T-27, T-28), `docs/TEST_PLAN.md`.

## 5. Database and schema changes

New CSP collections (details in [DATA_MODEL.md](../DATA_MODEL.md)):

| Collection | Purpose |
|---|---|
| `health_models` | Models and their editable drafts |
| `health_model_versions` | Published versions, never changed |
| `health_scores` | Score history, append-only, with full explanations |
| `health_current` | Latest result per account, with override and CRM projection state |
| `health_queue` | Accounts waiting for recalculation (leases and a generation counter) |
| `health_legacy_history` | The CRM's own health history, imported read-only |
| `health_alert_rules`, `health_alerts` | Alert configuration and raised alerts |
| `notifications` | In-app notifications per person |
| `workflow_events` | Events for later phases' playbooks |

Other changes:
- `meta.health_legacy_import` records the import.
- Seed version 4 adds the "Standard health model" v1 and three alert rules.
- Health records carry the account's `data_region`.
- No migration is needed: startup seeds the model, and the first daily run (or the startup run in fake mode) scores every account.

Fake-CRM has no schema change. When the CSP owns health, the account's `health` field holds only the CSP summary.

## 6. API and integration changes

- **No contract change.** The CSP uses the existing `PUT /accounts/{id}/health-summary` and `GET /sync/health_history` from contract 1.1.0. Each summary body is checked against the contract before it is sent (and again by the live test).
- **Ownership by capability.** The CSP reads the CRM's `health` flag from `GET /meta`, cached for 60 seconds. While the flag is `crm`, nothing is sent.
- **Recalculation triggers.** The inbox queues the account after events on accounts, usage summaries, support summaries, renewals, subscriptions and contracts.
- **New worker jobs:**
  - `health_events`, every 30 seconds.
  - `health_daily`, every hour: rescores anything older than 24 hours and sends the daily heartbeat after cutover.
- **New pages and forms:**
  - `/health`, with POST `/health/recalculate` and `/health/legacy-import`.
  - `/health/models` and the model editor (settings, categories, criteria, publish, discard, status, assignment), version pages and `/health/models/{id}/preview`.
  - `/health/alerts`, with rules and acknowledge/close.
  - POST `/accounts/{id}/health/recalculate` and `/accounts/{id}/health/override`.
  - All forms need CSRF.
- **New setting:** `CSP_PUBLIC_URL`, used for the CRM's link to the CSP.
- **Fake-CRM fix (T-28).** The first `GET /sync/support_summary` returned no rows: the refresh stamped `updated_at` after the snapshot time. It now refreshes first. This was found by the live Phase 5 test, because scores on real CRM data had no Support Experience input.

## 7. Tests executed

- **Fake-CRM**
  - `ruff check src tests`.
  - `pytest`: 114 tests, 2 new:
    - `test_crm_shows_only_the_read_only_summary`
    - `test_first_support_summary_sync_includes_fresh_summaries`
  - Also changed: `test_health_summary_projection`, which now asserts that no CRM components remain.
  - Both new tests were run against the old source and failed there.
  - `pip_audit -r requirements.txt`.
  - The contract file is identical to the CSP's.
- **Fake-CSP**
  - `ruff check src tests scripts`.
  - `pytest`: 331 tests, 76 new:
    - 44 in `test_health_engine.py`: hand-computed scores, rounding, boundaries, every operator, every missing-data mode, stale data, coverage, validation.
    - 31 in `test_health.py`.
    - 1 live: `test_health_scoring_shadow_cutover_and_read_only_summary`, run against the real Fake-CRM app in the same process.
  - `pip_audit -r requirements.txt`.
  - The CI build check (`create_app(load_settings())`, version 0.5.0).
- **End to end with two servers.** Fake-CRM ran on 8000, and Fake-CSP ran on 8100 with `CRM_MODE=http`, the worker on and `CSP_PUBLIC_URL` set. The credentials were synthetic and kept in the session's temporary folder.
  - **Shadow.** The CSP scored all 100 active top-level customers in the CRM seed: 64 Healthy, 20 Monitor, 15 At Risk and 1 Critical. Health Scores showed "Shadow stage" and the comparison with the CRM's own scores, largest differences first.
  - **Explanation.** Customer 360 for Novagen Biosciences showed 49 At Risk, model and version, 45% coverage, the drivers, missing engagement inputs, each category's effective weight and points, the history and an open alert.
  - **Cutover.** The CRM administrator set Health to CSP, and the change was saved and audited. Within the 60-second cache the CSP showed "CSP owns health". "Recalculate every account" queued 100 accounts, and within a minute the worker had scored them and delivered the summaries. The account then showed "Summary up to date".
  - **CRM view.** The CRM account page showed "Managed in the Customer Success Platform" with At Risk (shown in the CRM as Red), 49, the trend, model and version, the calculated and received times, and an "Open health in the CSP" link to the CSP's health tab. Recompute, override and contributing signals were gone.

## 8. Tests passed and failed

All passed:
- Fake-CRM: ruff clean, 114 of 114, no known vulnerabilities.
- Fake-CSP: ruff clean, 331 of 331, no known vulnerabilities, build ok.

Found during verification and fixed. Each fix that changes behaviour has a regression test.
1. **The first support-summary sync returned nothing** (Fake-CRM T-28, section 6). The live test showed no Support Experience scores on real data.
2. **A logged-nothing engagement input counted as zero.** An account with no CSP activities scored "0 meetings" and lost points for data that was never recorded. Engagement inputs are now missing data, and the minimum coverage went from 50% to 40% (CSP-D-043).
3. **A missing input covered by its last known value was not listed** under missing data. It is now listed, with what covered it.
4. **The "Calculated" line named the wrong trigger.** It showed the time of the latest calculation but the trigger of the last stored history row, which is older when nothing changed. It now shows the latest calculation's trigger.
5. Smaller fixes:
   - An operator-precedence error in rule matching.
   - Choice values for billing now use the CRM's (Collections, not Disputed).
   - Rule text reads "≥ 5%" instead of "≥ 5 %".

## 9. Security and data-residency implications

- **Permissions.** These follow ROLE_MAPPING and are checked in the services, never only in templates. Refusals are audited.
  - Health is readable by every CSP role, for the accounts the CRM grant shows.
  - Models are written by CS Ops only.
  - Alert rules are written by CS leaders and CS Ops.
  - Recalculation: leaders and CS Ops for any account or all accounts, managers for their team, CSMs for their assigned accounts.
  - Overrides: leaders, and managers for their team.
- **Grant-aware explanations.** Renewal and billing values (COMMERCIAL), and values from objects the grant hides, show as "Hidden by CRM". The score and status stay visible to support and sales (CSP-D-050). Hidden accounts return 404 on every health page and form.
- **What the CRM receives** is only the contract's summary: no inputs, criteria, override reasons or alert content. The CRM shows its link to the CSP only for http(s) URLs.
- **Audit.** Every model change, publish, rule change, override (without its reason text), recalculation, alert and import is audited.
- **No sensitive content.** Inputs are counts, percentages and dates. Free text is limited to model descriptions, rule names and override reasons, and all of it is length-limited.
- **Data residency.** Health records carry the account's `data_region` for Phase 10 placement. Nothing new leaves the two systems.
- **Credentials** for the two-server run were synthetic and never committed.

## 10. Cross-repository changes required

- **Fake-CRM 0.2.3** (this phase, branch `feature/phase-5-health-summary`) should merge first:
  - The read-only summary page and the end of CRM-side health scoring after cutover (T-27).
  - The support-summary sync fix (T-28).
- Without it, the CSP still works, and the CRM accepts the summary as before, but two things go wrong. The CRM page would keep showing its own components and controls beside the CSP's summary. And support data would reach the CSP only from the second sync onward.

## 11. Outstanding issues and risks

1. **Engagement and sentiment have little data.** The CSP has logged no activities or relationship roles yet, and the CRM has no support CSAT in the fixture. So those categories are often reweighted away: Novagen's coverage is 45% in both the fixture and the CRM seed. Scores lean on adoption and commercial inputs until CSMs log activity. NPS and surveys (Phase 9) and AI signals (Phase 6) will add inputs.
2. **The shadow comparison shows large differences** against the CRM's own scores (up to 38 points). The two use different inputs and scales. Before a real cutover, someone should review the default weights and rules against the CRM's history.
3. **Ownership flag lag.** For up to 60 seconds after cutover, the CSP may not yet send summaries.
4. **The CRM shows the model id**, not its name, because the contract summary has `model_id` and `model_version` only. Adding a name would need contract 1.2.0.
5. **Notifications are in-app only.** Email or Slack delivery is not built. The workflow events have no consumer until Phase 8.
6. **CI does not run the live tests** (CSP-D-029), including the new Phase 5 live test.
7. **Scale.** "Recalculate every account" and the daily job score accounts one at a time. That is fine for the seed's 100 customers; larger portfolios may need batching (Phase 10).

## 12. Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| Administrators can configure models without code changes | Met | Model administration through the pages in `test_health.py`: create, categories, criteria and rules, settings, assignment, publish, discard, retire, and Ops-only edits. Publishing and threshold changes rescore. The model editor was not exercised in the two-server run; the page tests drive it through real form posts |
| Calculations pass deterministic tests | Met | `test_health_engine.py` (44 tests with hand-computed expected scores, rounding and boundaries). Repeat scoring with unchanged inputs adds no history row (`test_health.py`) |
| Missing data is treated as designed | Met | Engine tests for each mode, stale data, coverage below the minimum, and last-known within and beyond its age. Page tests list missing and stale inputs. Engagement without CSP records is missing, not zero |
| History is preserved | Met | History tests: append-only, written only on change, daily or manual. Published versions never change. Trends, legacy import (22 rows in fake mode, more against the live CRM), and the chart and table on the Health tab |
| CRM shows only the read-only summary | Met | Fake-CRM `test_crm_shows_only_the_read_only_summary` and `test_health_summary_projection`. CSP `test_health.py` projection tests (nothing before cutover, summary and heartbeat after). Live `test_health_scoring_shadow_cutover_and_read_only_summary`. Two-server cutover with the CRM page checked |

**STOP for review.** Nothing is committed or pushed. Phase 6 will not start until you ask.
