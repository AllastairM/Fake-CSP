# Phase 9 completion report: surveys and customer feedback

Format: implementation guide section 5. Date: 2026-12-11.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/phase-9-surveys` | `main` at 5c11483 (the Phase 8 merge) |

Nothing is committed or pushed yet. **No Fake-CRM change** and no contract change: surveys are owned by the CSP, and the contract stays at 1.3.0.

## 1. Phase and status

Guide Phase 9, surveys and customer feedback. **Complete and awaiting review.** Every acceptance criterion is met and verified (section 12). Phase 10 has not been started.

Three decisions were taken with you before building:
- **Email:** an outbox, with SMTP built but switched off (CSP-D-092).
- **In-app:** a signed API plus an embed (CSP-D-094).
- **Anonymity:** two levels (CSP-D-093).

## 2. Requirements addressed

| Guide item | Where |
|---|---|
| Survey templates | `services/survey_library.py`: seven starter surveys (Relationship NPS, Product NPS, CSAT, CES, Onboarding feedback, Post-support survey, Renewal survey), each published as version 1 and installed once. Duplicate any survey to start a new one |
| Question builder | `/surveys/{id}`: rating, single-choice, multiple-choice and free-text questions; required answers; reordering; the introduction and thank-you text; expiry; reminders; the email subject and invitation with checked placeholders; preview of the draft or any version. Publishing makes an immutable version with a checksum, and edits use an edit lock (`services/surveys.py`) |
| NPS, CSAT, CES and custom surveys | One metric per survey, measured by its primary question, whose scale is fixed. The eight PRD types map to a metric; custom surveys have no score (SURVEY_RULES section 1) |
| Email distribution | `services/survey_sends.py` and `survey_mail.py`: invitations by account and contact rule, up to three reminders, delivery status, the quiet period and skip reasons. The outbox is the default; SMTP needs an approved provider |
| In-app survey integration | `services/survey_inapp.py` and `/api/inapp/v1/survey`: apps registered by CS Ops with an Ed25519 key, signed requests, placements by context with conditions, an embed that only the app's origin may frame, and "Not now". The development sample app is at `/demo/customer-app` |
| Playbook-driven distribution | The playbook survey step sends the survey and can wait up to 60 days. A response wakes the run; a timeout moves it on. The automation action "Send a survey" sends too. Both send only once per step or action. Four new condition fields allow conditional follow-up |
| Shareable secure links | Links for one contact, for anyone at an account (capped) or for anyone (fully anonymous surveys only). Each holds 256 random bits, only the hash is stored, and it is shown once. Links can be cancelled |
| Anonymous response mode | Named, hide the person, or fully anonymous, set per version (SURVEY_RULES section 3) |
| Expiration and reminders | Expiry of 1 to 90 days, checked on the page and by the hourly job. Reminders go only to people who have not answered, and never after expiry |
| Response attribution | Each response is pinned to its version and channel. Named responses keep the account, contact, invitation, send and playbook run. Identity is shown only to SURVEY_IDENTITY roles whose CRM grant shows contacts |
| Survey analytics | `services/survey_analytics.py` and `/surveys/results`: response rate, NPS, CSAT and CES, a 12-month trend, results by account, segment and product, answers by question, negative feedback themes and recent responses. The account has a Surveys tab |
| Health and intelligence integration | Four health inputs, survey facts in intelligence, survey comments as a gated AI source, the `survey.completed` and `survey.negative` triggers, an alert to the CSM on negative responses, health and intelligence refreshes, and timeline entries |

## 3. Files created

- **Services:** `surveys.py`, `survey_library.py`, `survey_mail.py`, `survey_sends.py`, `survey_responses.py`, `survey_analytics.py`, `survey_inapp.py`.
- **Web:** `survey_routes.py` (signed-in pages and the account tab); `survey_public.py` (public response pages, the in-app API and the sample app).
- **Templates:**
  - `surveys.html`, `_surveys.html`, `survey_builder.html`, `survey_send.html`, `survey_link.html`;
  - `survey_send_detail.html`, `survey_results.html`, `survey_response.html`;
  - `survey_public.html` (standalone, with no session), `demo_customer_app.html`, `_account_surveys.html`.
- **Tests:** `test_surveys.py`, `test_survey_flows.py`, `test_survey_pages.py`.
- **Docs:** `docs/phase-9/SURVEY_RULES.md` and this report.

## 4. Files modified

- **Configuration:** `config.py` adds `EMAIL_SENDER`, `EMAIL_PROVIDER_APPROVED`, `SMTP_*` and `EMAIL_FROM`, validated. `.env.example` documents them.
- **Database:** `db.py` adds the survey indexes (section 5).
- **Seed and worker:**
  - `seed.py` installs the starter surveys.
  - In `worker.py`, the hourly job installs missing starter surveys and expires invitations; the worker configures the mail sender.
- **Services:**
  - `events.py`: the survey triggers are available.
  - `workqueue.py`: loads the survey handlers.
  - `conditions.py`: adds the `survey.*` and `event.survey` fields; the context reads the run's response.
  - `executions.py`: the survey step, the `survey` wait and `on_survey_response`.
  - `playbooks.py`: survey step settings and description.
  - `automations.py`: "Send a survey".
  - `health_signals.py`: four inputs.
  - `intelligence.py`: facts and comment documents, the `sources.surveys` setting, and survey documents on the account page.
  - `ai.py`: `CUSTOMER_SUBMITTED`, gated by that setting.
  - `timeline.py`: a "Surveys" kind.
  - `modules.py`: the Surveys module is live.
- **Web:**
  - `app.py`: version 0.9.0, the survey routers, `frame-ancestors 'none'`, no `X-Frame-Options` only on an allowed embed, `no-referrer` and redaction of `/s/` paths in the log, and the sample app in development.
  - `routes.py`: the admin page shows the email sender.
  - Account, automation and playbook routes and templates: the Surveys tab, survey pickers, and survey comments in the intelligence settings.
  - `style.css`: styles for the public page, the rating scale and the sample app frame.
- **Tests:**
  - `test_automations.py`: survey triggers are available; the survey action sends.
  - `test_seed_and_pages.py`: the placeholder example is now Reports (Phase 10); the Surveys tab is live.
  - `test_workflow_events.py`: the condition context now includes `survey`.
- **Docs:** DECISIONS (CSP-D-092 to CSP-D-099 and two open items), DATA_MODEL, INTEGRATION, SECURITY, TEST_PLAN, RELEASE_NOTES 0.9.0, README, and the survey step in PLAYBOOK_RULES.

## 5. Database and schema changes

New collections, all with indexes created at start-up (DATA_MODEL, "Collections built in guide Phase 9"):
- `surveys`, `survey_versions`, `survey_sends`, `survey_distributions`;
- `survey_tokens` (hashes only), `survey_messages` (the outbox), `survey_responses`;
- `survey_apps`, `survey_placements`;
- `survey_api_nonces` (TTL).

Other changes:
- `survey_requests` gains the `sent` and `dismissed` statuses.
- `playbook_executions.waiting` gains the `survey` kind.
- `meta` gains `survey_settings` and, with the fake CRM only, `survey_inapp_demo`.
- `intelligence_settings.sources.surveys` is added, false by default.

No migration is needed: existing playbook survey steps keep their survey name and resolve it by name or alias.

## 6. API and integration changes

- **New:**
  - `POST /api/inapp/v1/survey`: Ed25519-signed, server to server. It returns 200 with a survey or null; 401 for any authentication failure; 413 over 4 KB; 422 for a malformed request.
  - Public `GET` and `POST /s/{token}`, and `POST /s/{token}/dismiss`.
  - `/demo/customer-app`: fake CRM, not production, signed-in users only.
- **CRM:** unchanged. No new CRM reads beyond cached contacts, and no CRM writes. The contract stays at 1.3.0.

## 7. Tests executed

- `ruff check src tests scripts`: clean.
- `pytest` (full suite, including the 33 live tests against the Fake-CRM checkout): **587 tests, all passing**. The first full run found one failure: `test_workflow_events.py::test_context_reads_the_csp_cache` listed the condition context keys exactly, and the context now has `survey`. The test was updated to expect `survey` (and "No" response for a seeded account) and passes. The survey and page tests were run again after the last two review fixes (81 passed).
- `pip_audit -r requirements.txt`: no known vulnerabilities.
- Build check (the CI command `create_app(load_settings())`): passes.
- **Browser review** in fake mode (`.claude/launch.json` fake-csp, port 8100):
  - Sam Patel (CSM) emailed Relationship NPS to Silverline Regional Health's primary contacts. The send page showed 3 invitations.
  - He created a one-contact link, which was shown once.
  - The link was answered on the public page as a detractor (4, "Support…").
  - The account's Surveys tab then showed NPS −100 and the response as a Detractor, with the contact's name.
  - The results page showed NPS −100 and a 100% response rate (1 of 1; the emailed invitations were still waiting for the worker).
  - The sample customer app signed a request, got Relationship NPS back, and showed it in an iframe. The browser console showed no errors and no CSP violations.
  - As Elena Petrova (CS leader): the builder and the in-app page.
  - Two layout fixes came from the review: the metric badge on the primary question, and wrapping long lines in the sample app.

## 8. Tests passed and failed

| Suite | Passed | Failed | Skipped |
|---|---|---|---|
| Fake-CSP (full) | 587 | 0 | 0 |
| of which new in Phase 9 | 63 | 0 | 0 |
| Fake-CRM | not run: unchanged | | |

New tests, by file:
- **`test_surveys.py` (34):**
  - the library and alias resolution;
  - each type's metric and scale;
  - the builder and settings validation;
  - edit permissions, with denials audited;
  - immutable versions and stale edits;
  - archive and duplicate;
  - every category boundary;
  - the worked NPS, CSAT and CES cases.
- **`test_survey_flows.py` (22):**
  - email (outbox, hashed tokens, delivery, reminders, expiry);
  - the quiet period and audience rules;
  - the CSM scope and CS Ops without contact scope;
  - SMTP with STARTTLS and a bounce;
  - production redaction and configuration validation;
  - the three anonymity levels;
  - one response per personal link;
  - contact, account and open links;
  - answer validation and screening;
  - a playbook that waits and follows up, one that times out, and the library playbook by name;
  - survey conditions, survey-triggered automations and old requests;
  - health and intelligence inputs and the AI source gate;
  - in-app signature, replay, stale and wrong-key checks, framing, no cookie, no probing, dismiss, inactive apps and registration rules, and the sample app.
- **`test_survey_pages.py` (7):**
  - every page for each role, with no `style` attribute;
  - a full build, publish, link, answer and results run through the pages;
  - email and the outbox;
  - tokens never in the log;
  - identity hidden from executives;
  - in-app registration;
  - API body limits.

## 9. Security and data-residency implications

- **Response links** are bearer secrets (CSP-D-095): the hash is stored, the link is shown once, it is never logged, and it is sent with no referrer, no cookie and `no-store`.
- **Anonymity** is enforced at storage: a hidden or anonymous response never stores what it hides. The invitation keeps only the day it was answered (CSP-D-093).
- **Identity** is shown only to SURVEY_IDENTITY roles with CRM contact scope. Sending by hand needs that scope too, so CS Ops cannot email contacts (CSP-D-098).
- **Free text** is screened and refused if it looks sensitive. Survey comments are a new class (`CUSTOMER_SUBMITTED`) that reaches the AI service only when CS Ops enable it, never with identity.
- **In-app requests** are signed, time-boxed and replay-proof. Unknown contacts get "no survey", never an error. The embed may be framed only by the app's origin; every other page now also sends `frame-ancestors 'none'`.
- **Email:** nothing leaves the CSP until a provider is approved. SMTP verifies TLS certificates, and `SMTP_PASSWORD` is a secret.
- **Data residency:** each distribution and response carries the account's `data_region`. Anonymous responses carry no account. Survey processing (themes and sentiment) runs inside the CSP.

## 10. Cross-repository changes required

None. Fake-CRM is unchanged and the contract stays at 1.3.0.

## 11. Outstanding issues and risks

1. **No email provider is approved.** Survey email stays in the CSP outbox. Turning on SMTP needs a provider decision and its credentials in the secret store (an open item in DECISIONS).
2. **No customer-facing app is approved for in-app surveys.** Only the development sample app exists, and only with the fake CRM. A real app must hold its own private key, and CS Ops register its origin and public key.
3. **The sample app shares the CSP's origin**, so a cross-origin frame was verified only through the `frame-ancestors` header, not in a real second site.
4. **Survey inputs are not in the starter health model.** CS Ops can add them as a new model version once there are enough responses.
5. **CS Ops cannot email contacts by hand** because the CRM gives them no contact scope (CSP-D-098). If CS Ops should run survey campaigns, the CRM grant must change first.
6. **Retention of survey responses** is not set. It belongs with the Phase 10 retention work, together with intelligence history.

## 12. Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| All four approved delivery methods work | **Met** | Email: `test_email_send_writes_the_outbox_delivers_and_reminds`, `test_smtp_sender_uses_tls_and_records_bounces`. Links: `test_links_for_a_contact_an_account_and_anyone`. In-app: `test_inapp_api_requires_a_valid_fresh_unreplayed_signature`, `test_demo_app_proves_the_embed_end_to_end`. Playbook: `test_playbook_survey_step_waits_and_follows_up_on_a_detractor`, `test_launch_playbook_follow_up_survey_and_record_update`. All four were also exercised in the browser |
| Attribution and anonymous response rules verified | **Met** | `test_named_response_is_attributed…`, `test_hide_person_keeps_the_account_but_never_the_contact`, `test_fully_anonymous_responses_have_no_account_and_feed_no_health`, `test_identity_is_hidden_from_roles_without_survey_identity` |
| Analytics are accurate | **Met** | The worked cases in SURVEY_RULES section 6, tested in `test_nps_formula_worked_cases` and `test_csat_and_ces_formula_worked_cases`; the account case in `test_health_and_intelligence_read_attributed_survey_scores`; the results page in `test_build_publish_send_and_answer_through_the_pages` |
| Survey events available to the health and intelligence modules | **Met** | Triggers `survey.completed` and `survey.negative` (`test_survey_events_launch_automations`); health inputs and intelligence facts, with comments gated (`test_health_and_intelligence_read_attributed_survey_scores`) |

**STOP for review.** Nothing is committed or pushed. Phase 10 will not start until you ask.
