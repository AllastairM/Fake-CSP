# Survey rules (guide Phase 9)

How surveys are built, sent, answered, attributed and counted. Code: `services/surveys.py`, `survey_sends.py`,
`survey_responses.py`, `survey_analytics.py`, `survey_inapp.py`, `survey_mail.py`. Tests: `tests/test_surveys.py`,
`tests/test_survey_flows.py`, `tests/test_survey_pages.py`.

## 1. Surveys and versions

- **Types:** NPS, CSAT, CES, relationship, onboarding, post-support, renewal and custom. The type sets the starting
  question. Relationship and renewal surveys start with NPS; onboarding and post-support start with CSAT. A custom
  survey starts with no score.
- **One metric per survey.** The metric is measured by the survey's *primary* rating question. That question is always
  required, cannot be removed, and its scale is fixed by the metric; only its wording and end labels change:

  | Metric | Scale | Categories |
  |---|---|---|
  | NPS | 0 to 10 | 9 to 10 Promoter, 7 to 8 Passive, 0 to 6 Detractor |
  | CSAT | 1 to 5 | 4 to 5 Satisfied, 3 Neutral, 1 to 2 Dissatisfied |
  | CES | 1 to 7 (7 = very easy) | 5 to 7 Easy, 4 Neutral, 1 to 3 Difficult |
  | None (custom) | — | none |

- **Questions:** rating, single choice, multiple choice (2 to 10 options) and free text (up to 2,000 characters).
  Each can be required, and questions can be reordered. A survey has at most 25 questions.
- **Settings in each version:**
  - attribution (section 3);
  - expiry, 1 to 90 days;
  - up to three reminder days, each before the expiry;
  - the introduction and thank-you text;
  - the email subject and invitation. The invitation must contain `{link}`. Only `{first_name}`, `{account_name}`,
    `{survey_name}`, `{link}` and `{expires}` are allowed.
- **Publishing** copies the draft into `survey_versions`, which is never changed afterwards and carries a checksum.
  Every invitation and response is pinned to the version it was sent with, so editing a survey never changes what an
  earlier respondent saw or how their answer is scored. Drafts use an edit lock: a stale edit is refused. The type of
  a published survey cannot change. An archived survey cannot be sent.
- **Who edits:** CS Ops and CS leaders (`survey_template` write). Everyone else with survey access can read surveys
  and preview them.
- **Starter library:** seven published surveys are installed once at start-up:
  - Relationship NPS;
  - Product NPS;
  - Customer satisfaction (CSAT);
  - Customer effort (CES);
  - Onboarding feedback;
  - Post-support survey;
  - Renewal survey.

  Playbook steps saved before Phase 9 named "Relationship NPS" and "Onboarding". Those names resolve through aliases.

## 2. Delivery

All four approved delivery methods create **distributions** (`survey_distributions`). A distribution is one invitation
for one contact, or one shareable link. Each response token is 256 random bits. The CSP stores only its SHA-256, so a
link cannot be rebuilt from the database.

| Method | Who | What happens |
|---|---|---|
| **Email** | CS leaders (any account), CS managers (their team's), CSMs (their accounts), CS Ops (any account whose contacts the CRM lets them see) | Each chosen account's contacts, by rule (primary contacts, all contacts or a stakeholder role), get an invitation and up to three reminders. The CRM grant must show contacts: the CRM gives CS Ops no contact scope, so CS Ops cannot email contacts by hand |
| **Shareable link** | the same people | A link for one contact (one response), for anyone at an account (several responses, capped; the default cap is 50) or, for a fully anonymous survey and only by CS Ops or CS leaders, for anyone. Shown once |
| **In-app** | an approved customer app | Section 4 |
| **Playbook or automation** | a survey step or a "Send a survey" action | Emails the account's contacts by rule, once per run and step (`source_key`). A playbook step can wait up to 60 days for a response (section 5) |

**Skipped automatically**, with the reason recorded on the send:
- contacts with no email address;
- contacts with an open invitation to the same survey;
- contacts invited to *any* survey in the **quiet period**. The quiet period is 30 days by default; CS Ops set it from
  0 to 365 days. A dismissed in-app survey counts as an invitation.

**Email sender (CSP-D-092).** The default sender is the **outbox**: messages are written to `survey_messages` and
nothing leaves the CSP. The SMTP sender (standard library, STARTTLS, login) is built but switched off. Turning it on
needs all of these:
- `EMAIL_SENDER=smtp`;
- `EMAIL_PROVIDER_APPROVED=true`;
- `SMTP_HOST`, `SMTP_USERNAME`, `SMTP_PASSWORD` and `EMAIL_FROM`;
- in production, an https `CSP_PUBLIC_URL`.

Configuration refuses anything less. A refused recipient is recorded as *bounced* and its invitation as *failed*.
Delivery runs on the durable work queue (`survey.message`, `survey.reminder`). In production, the body stored in the
outbox keeps "[survey link]" in place of the link once the message is sent.

**Status of an invitation:**
- pending, then sent or delivered (outbox), then opened, then responded;
- or expired, cancelled, failed or dismissed.

The person who sent it, CS Ops or CS leaders can cancel an open invitation or link. Reminders stop when the contact has
responded, the invitation is closed, or the expiry has passed. The hourly automation job marks invitations past their
expiry as expired; the response page also checks expiry itself.

## 3. Attribution and anonymity (CSP-D-093)

Set per version:

| Level | Response keeps | Time kept | Feeds account health, intelligence, events, playbooks | Shown on the account |
|---|---|---|---|---|
| **Named** (`none`) | account, contact, invitation, send, playbook run | exact | yes | yes; the person is shown to CS leaders, CS managers, CSMs and CS Ops whose CRM grant shows contacts (SURVEY_IDENTITY) |
| **Hide the person** (`hide_person`) | account, playbook run | the day only | yes | yes, as "Person hidden" |
| **Fully anonymous** (`anonymous`) | nothing that identifies the account or person | the day only | **no** | no; counted only in survey-wide results |

- For hidden and anonymous levels, the invitation records only the **day** it was answered, never the time. Its
  response is not linked to it. The invitation still says it was answered, because reminders and the response rate
  need that.
- An account link never knows the person, even for a named survey.
- **One response per personal link.** Two submissions race on a compare-and-set, so one is stored and the other sees
  "Already answered". Account and open links stop at their response limit ("full").
- **Free text is screened** like CSP notes. Text that looks like it holds health, government-id, contact or payment
  details is refused with a request to remove it, and is never stored.

## 4. In-app surveys (CSP-D-094)

1. **Register the app.** CS Ops register each approved customer-facing app: a name, its https origin and its Ed25519
   public key (`integration_health` write). The private key never reaches the CSP.
2. **Add placements.** Each placement names the app, a context string the app reports (for example `ticket_closed`),
   the survey, and optional account conditions.
3. **The app asks, server to server.** It calls `POST /api/inapp/v1/survey` with:
   - the JSON body `{account_id, contact_id or email, context}`;
   - the headers `X-CSP-App`, `X-CSP-Timestamp` (Unix seconds) and `X-CSP-Signature`, which is the base64url Ed25519
     signature of `timestamp + "." + body`.
4. **The CSP checks the request.** It refuses, with a plain 401 that gives no reason:
   - an unknown or inactive app;
   - a timestamp more than 5 minutes off;
   - a bad signature;
   - a replayed signature.

   Replays are stopped by `survey_api_nonces`, which keeps each signature for 10 minutes. Bodies are capped at 4 KB.
5. **The CSP answers.** The answer is `{"survey": null}`, or a survey with a one-time embed URL. It is also null for an
   unknown contact, an account that is not a current customer, a context with no placement, or a contact in the quiet
   period. The app therefore cannot use the CSP to probe the CRM. An open in-app invitation is reused, each time with a
   new token.
6. **The embedded page** sends `Content-Security-Policy: frame-ancestors <the app's origin>`, so no other site can frame
   it. Every other CSP page keeps `frame-ancestors 'none'` and `X-Frame-Options: DENY`. The page sets no cookie (it
   never touches the session), so it works where browsers block third-party cookies. It offers "Not now", which closes
   the invitation.
7. **Development only.** With the fake CRM and not in production, a "Sample customer portal (development)" app is
   registered with a key made at start-up, with placements `dashboard_view` (Relationship NPS) and `ticket_closed`
   (Post-support survey). Its private key is kept in `meta`, which no real app's key ever is. `/demo/customer-app` (for
   signed-in users) signs requests exactly as a real app would and embeds the result. **No app is registered in
   production.**

## 5. Playbooks, automations and events

- **Survey step:**
  - configuration: survey, audience rule, `wait_days` (0 to 60) and a note;
  - the survey is sent once per run and step;
  - with `wait_days`, the run waits. A response wakes it at once (`on_survey_response`); otherwise the timeout, a queued
    item that survives restarts, moves it on with "No response within N days".
- **Conditions** can read four new fields:
  - `survey.responded` (Yes or No);
  - `survey.score`;
  - `survey.category`;
  - `survey.negative` (Yes or No).

  In a run that sent a survey, these read that run's latest response. Otherwise they read the account's latest
  attributed response in the last 90 days. For example, a condition `survey.category = Detractor` after a survey step
  creates a call task only for detractors.
- **Automations:**
  - The triggers `survey.completed` and `survey.negative` are now available. A response counts as negative when its
    category is Detractor, Dissatisfied or Difficult, or, for a custom survey, when its comments read negative.
  - The "Send a survey" action emails a published survey by rule. It needs `survey_distribution` write for the
    automation's run-as person.
  - Fully anonymous responses raise no events.
- **Negative responses** also notify the account's primary CSM.
- **Requests recorded before Phase 9** (`survey_requests` with status `awaiting_phase_9`) are never sent on their own.
  CS Ops send a chosen survey or dismiss each one, from Surveys → Earlier requests.

## 6. Analytics

The results page shows responses the person can see. Responses attributed to an account follow the CRM grant; fully
anonymous responses carry no account and count for everyone who may read survey results.

- **NPS** = % promoters − % detractors, rounded to a whole number (Python rounds a half to the even number), from −100
  to +100.
- **CSAT** = % of ratings of 4 or 5, to one decimal place. The average is also shown, to two decimal places.
- **CES** = the average rating, to two decimal places. The % Easy (5 to 7) is also shown.
- **Response rate** = personal invitations (email, in-app and one-contact links) that were sent and answered, divided by
  those sent. Pending, failed and cancelled invitations are left out. Account and open links are left out because they
  have no fixed audience.
- **Trend:** 12 months, by the month the response was received.
- **By account, segment and product:** attributed responses only. A response counts under every product its account
  had an active subscription to.
- **Negative feedback themes:** the free text of negative responses, matched against the customer intelligence topics.
  This runs inside the CSP and is off when AI processing is off. It never uses who answered.

**Worked cases** (`tests/test_surveys.py`):

| Scores | Result |
|---|---|
| NPS 10, 9, 9, 10, 9, 8, 7, 7, 6, 3 | 5 promoters, 3 passives, 2 detractors: 50 − 20 = **+30** |
| NPS 0, 1, 2 | **−100** |
| NPS 7, 8 | **0** |
| NPS 9, 5, 6 | 33.3 − 66.7 = −33.3, so **−33** |
| CSAT 5, 4, 4, 3, 1, 2, 5, 5 | 5 of 8 satisfied: **62.5%**, average **3.62** |
| CES 7, 6, 5, 4, 2, 1 | average **4.17**, 50% Easy, 2 Difficult |
| Account with NPS 10, 9, 5 in 180 days | account NPS **33**, 1 detractor in 90 days |

## 7. Health and intelligence

- **Health inputs:** `survey_nps_180d`, `survey_csat_180d`, `survey_ces_180d` and `survey_detractors_90d`, in the
  sentiment category, from attributed responses in the last 180 days (90 days for detractors). Accounts without
  responses have no data. The starter health model does not use them: adding them is a new model version that CS Ops
  publish.
- **A response** queues a health recalculation and an intelligence refresh for its account.
- **Intelligence:**
  - Survey scores are verified facts.
  - Free-text answers are documents of class `CUSTOMER_SUBMITTED`. They reach the AI service only when CS Ops tick
    "Survey comments" in the intelligence settings. That is off by default, and the respondent's identity is never sent.
  - Survey responses are no longer listed as a future source.
- **The account timeline** shows survey sends and responses, without who answered.
