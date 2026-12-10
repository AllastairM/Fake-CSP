# Phase 6 completion report: customer intelligence

Format: implementation guide section 5. Date: 2026-12-10.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/phase-6-intelligence` | `main` at 2a79914 (the Phase 5 merge) |
| Fake-CRM | none | No change this phase |

Nothing is committed yet. Only Fake-CSP changes, so there is one commit and one pull request. The contract does not change; it stays at 1.1.0.

## 1. Phase and status

Guide Phase 6, customer intelligence. **Complete and awaiting review.** Every acceptance criterion is met and verified (section 12). Phase 7 has not been started.

One design choice needs your attention (section 11, item 1). No external AI service is approved (OI-06 is still open), so the AI service has one provider: a deterministic, rule-based engine built into the CSP. Nothing leaves the CSP. The interface lets an approved model replace it without redesigning the CSP, but until then the "AI interpretation" is rules and keywords, not a language model.

## 2. Requirements addressed

| Guide item | Where |
|---|---|
| Structured intelligence aggregation | `services/intelligence.py` `gather`: about 25 verified facts per account from the cache and CSP records (lifecycle, industry, products, ARR, billing, health score, status and trend, open alerts, usage, support, renewal timing, confidence and change, latest ARR movement, onboarding, CS activity counts and recency, relationship roles), plus the CS notes in the period. Each fact keeps its value, source collection, record id, as-of time, data class and CRM object |
| Account summary generation | The provider's summary has eight sections: current status, objectives and priorities, recent accomplishments, outstanding issues, adoption concerns, sentiment, renewal outlook and expansion. Every line cites the facts or notes it rests on |
| Sentiment classification | Per note: positive, neutral or negative, with a confidence and the words that drove it. A lexicon with negation ("not happy" counts against; "no issues" counts for nothing). The account's overall sentiment is the majority after corrections |
| Topic identification | Six configurable topics (product concerns, support frustration, unresolved issues, renewal objections, satisfaction, expansion interest), each with keywords CS Ops can edit or switch off. Each topic found shows a quote from each note it was found in |
| Customer concern identification | Outstanding issues and concern topics in the summary, open alerts, urgent tickets and escalations, and the "Follow up on the concerns" action citing the negative notes |
| Renewal and expansion signals | Renewal risk: a renewal within 90 days (or overdue) while health is At Risk or Critical, low CRM confidence, a forecast decrease, billing overdue or in collections, renewal objections in notes. Expansion: 90% or more of licensed users active, usage up 10% or more, a recent expansion movement, expansion interest in notes |
| Recommended next actions | Up to ten rules, such as a risk review, support review, renewal planning, an adoption session, finding a sponsor or mapping stakeholders, a check-in, following up concerns, qualifying expansion, and addressing objections. Each comes with its reason and sources. People mark them done or not relevant. Nothing is done automatically |
| Source references and processing metadata | Every insight cites `fact:<key>` or a note, and the tab links each citation to the fact row or note. Each run records the provider, model version, time, trigger, region, period, data classes sent, facts withheld and notes left out with the reason. The page shows all of it |
| User feedback and correction | Rate any insight helpful or not, with a comment. Correct a note's sentiment. Dismiss or restore a topic. Set an action's status. Corrections and action states carry over to later runs, and the original AI reading stays visible beside them (CSP-D-057) |
| Data classification and regional controls | The policy step in `services/ai.py`: commercial values only as bands, contact identity never, CS-internal data only when allowed. Screening leaves out notes with possible health information, government ids, contact or payment details. Processing runs only for accounts whose data region is enabled and served by the provider. External providers need approval (CSP-D-053, 054) |
| Abstracted AI service; no unapproved services; no PHI | `Provider` interface and `provider_for`. `AI_PROVIDER` accepts only `local` or `off` and refuses anything else at start-up (CSP-D-052). No network call exists in the AI path |

Also built: the Customer Intelligence page (portfolio by renewal risk, sentiment and open recommendations, with processing and feedback figures) and the AI processing settings page (CS Ops).

## 3. Files created

- `src/csp/services/ai.py`: the AI service (policy, availability, validation, request log, the built-in provider).
- `src/csp/services/sensitive.py`: screening patterns.
- `src/csp/services/intelligence.py`: facts, runs, insights, corrections, feedback, action state, reading and filtering, queue and jobs.
- `src/csp/services/demo.py`: synthetic CS notes for development.
- `src/csp/web/intelligence_routes.py`.
- Templates: `intelligence.html`, `intelligence_settings.html`, `_intel.html` (shared labels, citations, feedback form).
- `tests/test_ai.py`, `tests/test_intelligence.py`.
- `docs/phase-6/PHASE_6_COMPLETION_REPORT.md`.

## 4. Files modified

- App:
  - `config.py` and `.env.example`: `AI_PROVIDER` and `CSP_DEMO_ACTIVITIES`, with validation.
  - `db.py`: indexes, and the 30-day TTL on `ai_requests`.
  - `security.py`: the `ai_settings` permission row.
  - `integration/worker.py`: two jobs; the worker configures the provider.
  - `services/engagement.py`: activities and relationship changes queue an intelligence refresh.
  - `services/health.py`: a score or status change queues one.
  - `services/modules.py`: the module is live.
  - `web/app.py`: routes, provider configuration, demo notes and startup intelligence in fake mode, version 0.6.0.
  - `web/customer_routes.py`: the tab's context and its permission check.
  - Templates: `account_detail.html` (the tab, and the tab link hidden without permission; health bars as SVG), `health.html` (health bars as SVG).
  - `static/style.css`.
- Tests:
  - `test_config.py`: AI provider and demo-note checks.
  - `test_seed_and_pages.py`: the placeholder checks now use Revenue (Phase 7) and Playbooks (Phase 8); a new check that templates use no inline styles.
  - `test_live_crm.py`: Phase 6 against the real Fake-CRM.
- Docs: `README.md`, `RELEASE_NOTES.md` (0.6.0), `pyproject.toml` (0.6.0), `docs/DATA_MODEL.md`, `docs/INTEGRATION.md`, `docs/SECURITY.md`, `docs/DECISIONS.md` (CSP-D-052 to 061, and two open items), `docs/TEST_PLAN.md`.

## 5. Database and schema changes

New CSP collections (details in [DATA_MODEL.md](../DATA_MODEL.md)):

| Collection | Purpose |
|---|---|
| `intelligence_settings` | AI processing settings, versioned |
| `intelligence_runs` | Each run, append-only, with the verified facts it used and its processing metadata |
| `intelligence_insights` | AI interpretation, append-only, each item labelled and cited, with feedback |
| `intelligence_current` | The latest run per account, for lists |
| `intelligence_corrections` | Sentiment corrections and topic dismissals |
| `intelligence_action_state` | Recommended-action status |
| `intelligence_queue` | Accounts waiting for a refresh (leases and a generation counter) |
| `ai_requests` | Metadata-only request log, expires after 30 days |

Other changes:
- The Phase 1 model stored verified facts as insight rows. Here the facts live in the run, and every insight is labelled `ai_interpretation` (CSP-D-055).
- `ai_requests` links to the run rather than to one insight, because one call produces a whole run.
- The seed version stays 4: settings are created with their defaults on first use.
- No migration is needed. In fake mode, startup builds intelligence for every eligible account; otherwise the first daily run does.

Fake-CRM: no change.

## 6. API and integration changes

- **No contract change and no CRM call.** Intelligence reads the cache and CSP records only, and writes nothing to the CRM. The live test checks that the CRM's accounts, renewals, contacts and audit log are unchanged.
- **Refresh triggers:** CSP activities, relationship changes, health score or status changes, settings changes, a manual refresh, and the daily job.
- **New worker jobs:**
  - `intelligence_events`, every minute.
  - `intelligence_daily`, every hour: refreshes anything older than 24 hours.
- **New pages and forms** (all need CSRF):
  - `/intelligence`, and `/intelligence/settings` (GET and POST).
  - POST `/accounts/{id}/intelligence/refresh`.
  - POST `/accounts/{id}/intelligence/insights/{insight_id}/feedback` and `.../correct`.
  - POST `/accounts/{id}/intelligence/actions/{key}`.
- **New settings:** `AI_PROVIDER` (`local` or `off`) and `CSP_DEMO_ACTIVITIES` (development only).

## 7. Tests executed

- `ruff check src tests scripts`.
- `pytest`: 384 tests, 53 new:
  - 23 in `test_ai.py`: policy, banding, screening for six kinds of sensitive text, region and approval checks, validation, sentiment with negation, determinism, and the text-free request log (also when a provider fails).
  - 25 in `test_intelligence.py`: generation, labels, citations and metadata; screening end to end; a spy provider showing that raw ARR and contact identity never reach it; settings, regions and `AI_PROVIDER=off`; feedback, corrections and action state; record-level rules; commercial hiding; pages and permissions; queue, jobs, leases and TTL.
  - 3 in `test_config.py` and 1 in `test_seed_and_pages.py` (no inline styles).
  - 1 live: `test_intelligence_reads_real_crm_data_and_writes_nothing_back`, run against the real Fake-CRM app in the same process.
- `pip_audit -r requirements.txt`.
- The CI build check (`create_app(load_settings())`, version 0.6.0), and a development start-up with the demo notes (8 notes, 22 accounts processed, all with status ok).
- **In the browser** (the CSP alone in fake mode, at desktop width):
  - **Sam Patel, CSM, on Novagen Biosciences.** Key facts with sources and times stood beside the labelled AI summary, with working citation links. Signals, actions, sentiment per note, topics with quotes, and processing details all showed. A sentiment correction saved; the AI reading stayed visible with "Neutral by Sam Patel", and the overall sentiment was recomputed.
  - **Elena Petrova, CS leader.** The portfolio page showed 11 accounts with renewal risk, 2 negative and 2 expanding, and the filters worked.
  - **Tessa Wright, CS Ops, without the CRM commercial class.** On Sunrise Point Care Partners, 6 facts and 9 AI items were hidden with counts. The note with a synthetic patient reference showed as "Left out: possible health information", and its content appeared nowhere.
  - **Settings.** Tessa changed the period to 60 days and switched off a topic; the settings were saved as version 2.
- I did not repeat a two-server run this phase: no CRM or contract change was involved. The in-process live test covers intelligence on real CRM data.

## 8. Tests passed and failed

All passed: ruff clean, 384 of 384, no known vulnerabilities, build ok. Fake-CRM is unchanged.

Found during verification and fixed. Each fix that changes behaviour has a test.
1. **Citations pointed at records, not facts.** A summary line about the lifecycle stage cited the account record, which also holds ARR, so it was wrongly treated as commercial and hidden. Citations now name the fact (`fact:<key>`), and each fact keeps its own class.
2. **Support and sales could open the tab.** It was guarded only in the template. The route now refuses them, audits the attempt and hides the link.
3. **Start-up processed every account twice.** The first health scores queued every account, and the start-up run didn't clear the queue, so the worker would redo all of them. A run now clears queue entries made before it started; later changes stay queued.
4. **An unknown `AI_PROVIDER` silently meant "off".** It is now refused at start-up.
5. **"No issues raised" read as positive.** A negated complaint now counts for nothing.
6. **Inline styles were blocked by the app's own Content-Security-Policy.** This hit the new keyword boxes and, from Phase 5, the health score bars, which had been rendering empty in browsers. The test client doesn't enforce the policy, so tests missed it. The bars are now SVG, and a test forbids style attributes (CSP-D-061).
7. **Manual refreshes were audited as the system.** They are now audited under the person.
8. Smaller fixes:
   - An expansion rule read a fact that is never gathered.
   - Plurals ("1 health alert is open").
   - Renewal wording ("more than 180 days away").
   - Card titles before their labels, and dates kept on one line.

## 9. Security and data-residency implications

- **No external AI service, and no PHI anywhere in the AI path.**
  - `AI_PROVIDER` accepts only the built-in provider or `off`.
  - Restricted classes don't exist in the CSP.
  - Contact names and emails are never AI input.
  - Commercial values go only as bands.
  - Notes that look like they hold health information, government ids, contact or payment details are left out entirely and listed with the reason.
  - The request log holds no prompt or response text.
- **Permissions.** These follow ROLE_MAPPING and are checked in the services and routes. Refusals are audited.
  - Every role except support and sales reads intelligence for the accounts its grant shows.
  - Feedback, corrections and action status need `ai_feedback` with the record-level rule: CSMs their accounts, managers their team, leaders and CS Ops all.
  - Settings use the new `ai_settings` object: read by executives, leaders and managers, written by CS Ops (CSP-D-058).
- **Grant-aware interpretation.** Each insight carries the classes and CRM objects of its sources and is hidden from anyone who can't see them, with a count. Hidden accounts return 404 on every page and form.
- **Audit.** Every run, manual refresh, feedback (without the comment), correction (before and after), action status and settings change is audited.
- **Insights never write.** They don't change CRM records or verified CSP data, and recommendations are never carried out automatically.
- **Data residency.**
  - Processing is gated by the account's data region, and every run and insight records its processing region.
  - The built-in provider runs wherever the CSP runs, so the gate is a policy control. Real in-region processing for an external model is part of OI-06.
- **Development data.** The demo notes are synthetic, marked `demo_seed`, and refused in production. Their patient reference is an invented `SYN-` id.

## 10. Cross-repository changes required

None. Fake-CRM needs no change for Phase 6, and the contract stays at 1.1.0.

## 11. Outstanding issues and risks

1. **The built-in provider is rules, not a language model.** It reads keywords, negation and record values, so its summaries are templated sentences, and it can misread mixed notes. For example, a renewal call that was both pleased and worried about budget reads as negative. Corrections and feedback exist for this. A language model needs OI-06 approval: choosing a provider, a data processing agreement, in-region processing for each region, and a new adapter.
2. **Screening is pattern-based.** It catches identifiers and common clinical terms, not every way someone could describe a patient in prose. That's acceptable while nothing leaves the CSP. Before any external provider, it needs a stronger check, such as a DLP service.
3. **Feedback is collected, not learned from.** Ratings and corrections are stored, shown and counted, but they don't tune the rules. Corrections do override the provider's reading on later runs.
4. **An action marked done stays done** even if its trigger comes back later; someone has to reopen it.
5. **No retention rule for runs and insights.** They grow with every refresh. `ai_requests` expires after 30 days. Retention belongs with Phase 10.
6. **Sources from later phases are missing**: renewal assessments and CSQLs (Phase 7), playbooks and success plans (Phase 8), surveys (Phase 9). The tab lists them as not yet available.
7. **CI does not run the live tests** (CSP-D-029), including the new Phase 6 live test.
8. **Scale.** Runs are one account at a time, which is fine for the seed. Large portfolios may need batching (Phase 10).

## 12. Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| AI insights are explainable | Met | Every signal and action states its reason. Every sentiment shows its confidence and the words that drove it, and every topic shows quotes. The processing details name the provider, version, period, classes and exclusions. Tests: `test_the_local_provider_is_deterministic_and_cites_everything`, `test_sentiment_reads_negation`, `test_insights_are_labelled_cited_and_carry_processing_metadata`; checked in the browser |
| Source-linked | Met | Validation drops anything that cites nothing from the input (`test_validation_drops_uncited_items_and_unknown_labels`). Every stored insight cites only that run's facts and notes. Citations link to the fact row or note (`test_the_account_tab_separates_facts_from_interpretation`; clicked in the browser). The live test shows facts sourced from synced CRM objects |
| Visibly distinguished from verified facts | Met | Facts live in the run, and every insight is labelled `ai_interpretation` (CSP-D-055). On the page, facts carry a "Verified fact" label and their source and time; AI items carry their own label, colour, icon and left rule, under an explanatory legend. Checked in tests and in screenshots |
| Access-controlled | Met | Support and sales are refused, and the tab link is hidden. Hidden accounts return 404. Commercial and hidden-object items are filtered with counts. Feedback, corrections and action status follow the record-level rule, and settings are CS Ops only. Tests: `test_pages_and_permissions`, `test_web_actions_check_scope`, `test_feedback_follows_the_record_level_rule`, `test_commercial_items_are_hidden_without_the_class`, the portfolio test, and the live grant check; CS Ops checked in the browser |
| Auditable | Met | Audit entries for runs, refreshes, feedback, corrections, action status and settings, each asserted in tests. Every run is kept with its facts, classes sent and exclusions. `ai_requests` keeps metadata only for 30 days (`test_the_request_log_holds_metadata_only`, `test_ai_request_logs_expire_after_30_days`) |
| Abstracted AI service; no unapproved services; no PHI or restricted content sent | Met | The `Provider` interface, `AI_PROVIDER` refused at start-up for any other value, `check_available` refusing unapproved external providers, banding and screening tests, and the spy provider and live tests |

**STOP for review.** Nothing is committed or pushed. Phase 7 will not start until you ask.
