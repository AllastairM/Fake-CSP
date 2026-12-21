# V2 Phase 8 completion report: Tenant integrations (email providers and AI engines)

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6.
Date: 2026-12-21.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-8-tenant-integrations` | `main` at 7f97678 (Phase 7 merged and accepted, PR #40) |

Committed on the branch; not pushed, no pull request. Fake-CRM and the contract are unchanged.

## 1. Phase name and status

V2 Phase 8, Tenant integrations: email providers and AI engines (V2 guide §8, added by CSP-D-155).

**Built; stopped at the gate for acceptance.** Every gate criterion passes in the test suite (section 12). Decisions
CSP-D-164 to CSP-D-168 are proposed and need the project owner's acceptance. Before the phase the project owner
decided the items the guide left open (2026-12-21): email providers SMTP, Amazon SES, Microsoft 365 (Graph) and
SendGrid; the platform sender a dedicated Gmail account over SMTP with an app password; AI engines Amazon Bedrock, the
Anthropic API, Azure OpenAI and OpenAI-compatible endpoints; credentials in AWS Secrets Manager.

No real provider, engine or Secrets Manager was called: every adapter ran against a mock transport (section 11).

## 2. Requirements addressed

| Requirement (guide §8; CSP-D-150, CSP-D-151) | Where |
|---|---|
| A secret store for each tenant's credentials | `tenancy/secrets.py`: AWS Secrets Manager (`aws-sm:`), tenant-bound references, a memory store for development and tests (refused in production) (CSP-D-164) |
| Survey email through the tenant's own provider | `services/survey_mail.py` (SMTP, SES, Graph, SendGrid senders; `sender_for` per tenant at send time) and `services/integrations.py` (CSP-D-165) |
| Or Gmail as the platform's internal provider | `EMAIL_SENDER=gmail`: smtp.gmail.com with the app password from the secret store, behind `EMAIL_PROVIDER_APPROVED` (CSP-D-165) |
| With the tenant's branding | Every sender carries the branding's sender name (From display name) and reply-to; a tenant provider sends from its own From address |
| Tenants' own AI engines alongside the built-in engine | `services/ai_engines.py` (Bedrock, Anthropic, Azure OpenAI, OpenAI-compatible); the built-in engine stays the default (CSP-D-167) |
| Each behind an adapter, reached only through `services/prompts.run` | An engine is a `Provider`; `prompts.run` chooses it per capability from the prompt (`engine:<id>`) after the platform's and the engine's checks |
| Administration pages to connect, test, switch and disconnect, with audit | `web/tenant_integration_routes.py`, `tenant_integrations.html`, `tenant_integration_form.html`; admin-only `tenant_integrations`; every change audited without values (CSP-D-166) |
| Processing approval per engine (OI-06) | The administrator records it (who, when, region); an engine is switched on only after a test and the approval (CSP-D-167) |

## 3. Files created

- `src/csp/services/integrations.py`: the integration types and their fields, checks (public hosts only), connect,
  test, switch on and off, approve, replace credentials, disconnect, health, outcome recording.
- `src/csp/services/ai_engines.py`: the engine provider and its four adapters, JSON parsing of answers, the tenant's
  engines and prompt options.
- `src/csp/web/tenant_integration_routes.py`, `templates/tenant_integrations.html`, `templates/tenant_integration_form.html`.
- `tests/test_tenant_integrations.py`: 46 tests.
- `docs/v2/phase-8/PHASE_8_REPORT.md` (this report).

## 4. Files modified

- `src/csp/tenancy/secrets.py`: the store (`MemoryStore`, `AwsSecretsManagerStore`), `put`, `delete`, tenant-bound
  `resolve(ref, tenant_id)`, platform secrets, `configure`.
- `src/csp/tenancy/crm.py`: CRM connection secrets stay `env:` only (`valid_env_ref`; CSP-D-119 unchanged).
- `src/csp/config.py`: `EMAIL_SENDER=gmail` with `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD_REF`; `SECRET_STORE` and
  `SECRET_STORE_REGION` (settings `credential_store`, `credential_store_region`); production requires `aws-sm`.
- `src/csp/services/survey_mail.py`: `DeliveryFailed`, SES, Graph, SendGrid and Gmail senders, `check()` on each, SMTP
  errors as `DeliveryFailed`, `sender_for`, `describe`.
- `src/csp/services/survey_sends.py`: a message is sent through `sender_for`; a provider failure keeps it queued with
  its reason and attempts and is retried by the work queue; the sender and integration used are recorded.
- `src/csp/services/prompts.py`: `run` chooses the provider per capability (`engines`), groups requests per provider,
  records each capability's provider and model, and the engine's health; `is_engine`, `provider_options`.
- `src/csp/services/ai.py`: an external provider passes with its own processing approval (`approved`) as well as
  `external_approved`.
- `src/csp/services/survey_branding.py`: the sender model's description.
- `src/csp/security.py`: `tenant_integrations` joins the admin-only objects.
- `src/csp/web/app.py`, `src/csp/integration/worker.py`: configure the secret store and integrations at start-up;
  register the routes.
- `src/csp/web/routes.py`, `templates/admin.html`, `templates/base.html`: the platform sender and secret store on
  Settings; links to Email & AI connections.
- `src/csp/web/prompt_routes.py`, `src/csp/web/config_routes.py`: prompts may choose the tenant's switched-on engines.
- `src/csp/web/survey_routes.py`, `templates/surveys.html`, `templates/_config_survey_branding.html`: which sender the
  tenant's email goes through.
- `src/csp/db/migrations/__init__.py` (step 9), `src/csp/migration/plan.py` (`integrations` not copied from V1).
- `requirements.txt`: boto3 1.45.5 and its dependencies (CSP-D-168).
- `tests/test_config.py`: the valid production settings now name the secret store.
- Docs: `DECISIONS.md` (CSP-D-164 to CSP-D-168; the email provider and OI-06 open items), `DATA_MODEL.md`,
  `phase-1/ROLE_MAPPING.md`, the V2 guide's Phase 8 status, `CLAUDE.md`, `.env.example`.

## 5. Database and schema changes

- New collection `integrations` in each tenant-region database (fields in `DATA_MODEL.md`, "Changed in V2 Phase 8").
  It holds settings and secret *references* only.
- `survey_messages` adds `integration_id`, and while a provider fails `attempts`, `last_attempt_at` and `error`.
- `ai_requests` and `intelligence_runs` record a tenant engine as `engine:<id>` with its model.
- Schema step 9 `tenant_integrations` indexes `integrations`. No stored record is rewritten.

## 6. API and integration changes

- New pages (administrators only): `GET /admin/integrations`, `GET|POST /admin/integrations/new/{type}`,
  `POST /admin/integrations/{id}/test|activate|deactivate|approve|credentials|disconnect`.
- Outbound connections, only when a tenant administrator connects and switches on a provider or engine: the
  tenant's SMTP server, `email.<region>.amazonaws.com`, `login.microsoftonline.com` and `graph.microsoft.com`,
  `api.sendgrid.com`, `bedrock-runtime.<region>.amazonaws.com`, `api.anthropic.com`, the tenant's Azure OpenAI or
  OpenAI-compatible endpoint; and `secretsmanager.<region>.amazonaws.com` for the store. The platform Gmail sender
  connects to smtp.gmail.com.
- The CRM contract is unchanged.

## 7. Tests executed

- `ruff check src tests scripts`
- `pytest` (full suite) and `CSP_TEST_VIA_MIGRATION=1 pytest`, with `FAKE_CRM_SRC` and
  `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set
- `pip_audit -r requirements.txt`
- A manual pass in the browser on the development server as the synthetic CSP Administrator: the Email & AI
  connections page; a SendGrid connection with an invalid From address (the error shown, the key not echoed), then a
  valid one (shown as "Not tested" and "Off", the key only as "Set"); switching it on refused before a test;
  disconnecting it; the audit log showing both changes with kind and type only. The synthetic key appeared in no page,
  no audit entry and no server log line. The Test button was not pressed, so no request went to SendGrid. No console
  errors other than the expected 400 of the invalid form.

## 8. Tests passed and failed

Run with `FAKE_CRM_SRC` and `CSP_TEST_MONGODB_URI=mongodb://localhost:27017` set, so no test skips.

| Run | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|
| `pytest` | 1032 | 1032 | 0 | 0 | 0 |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | 1032 | 1032 | 0 | 0 | 0 |

- `tests/test_tenant_integrations.py`: 46 tests (986 at the end of Phase 7, plus these 46).
- An earlier full run found one V1 test failing on wording: a prompt naming a provider that is not running gave the
  new engine reason instead of V1's "not the provider running here". V1's wording is kept for built-in providers;
  both runs above are after that fix.
- `ruff check src tests scripts`: all checks passed.
- `pip_audit -r requirements.txt`: no known vulnerabilities found (boto3 included).

## 9. Security and data-residency implications

- **Credentials.** Typed into password fields, written once to the secret store, never read back for a page. The
  database holds references only; pages show "Set" or "Not set". A form with an error is shown again without the
  credential. Audit entries carry the integration's id, kind and type; logs carry its id and the error type. Adapter
  errors are short reasons of our own, raised without the underlying exception (no headers, bodies or keys).
  Configuration packages carry a prompt's `engine:<id>` only.
- **Tenant binding.** A tenant secret's reference names its tenant and resolves only for that tenant; a reference or
  a whole integration record copied into another tenant's database reads nothing and the send or request fails safe.
- **Who.** Only tenant administrators (`is_admin`) see or change integrations; denials are audited as before.
- **Server-side requests.** Hosts and URLs must be public names or addresses (no localhost, private, link-local,
  metadata, `.internal`-style names); engine URLs must be https with no user, query or fragment. In production each
  connection re-resolves the host and refuses private addresses.
- **AI data.** A tenant engine is external: at most `INTERNAL` and `COMMERCIAL_BANDED` facts from the prompt's
  approved sources; CS notes, survey comments and contact identity never reach it; it serves exactly one data region;
  it needs the tenant's recorded processing approval. Prompts and answers are not stored or logged.
- **Email data.** A tenant provider receives the recipient, subject and body of its own tenant's survey messages, in
  the region the tenant chose (SES) or the provider's own (others); that choice is the tenant's.
- **Residency.** Integrations live in each region's database and are never copied between regions; an engine
  processes only accounts of its own region; the platform's secret store is in the cell's own AWS region.

## 10. Cross-repository changes required

None. Fake-CRM and the contract are unchanged.

## 11. Outstanding issues and risks

- **Decisions to accept:** CSP-D-164 to CSP-D-168.
- **Nothing real was called.** No email was sent and no engine or Secrets Manager was reached; every adapter's request
  shape is tested against what each service documents, with mock transports. A first real send per provider and a
  first real request per engine (synthetic data, staging) are still to do; the AWS project is us-east-2 only, so
  Bedrock and SES in us-east-1 or eu-west-1 cannot be tried there (guide §3 rule 9).
- **The platform's Gmail account** does not exist yet: the project owner creates the dedicated account, stores its app
  password in Secrets Manager, and sets `EMAIL_PROVIDER_APPROVED` only then. Gmail's sending limits apply to every
  tenant that connects nothing; at the 50,000-customer target (CSP-D-153) the platform sender will need a higher-volume
  provider or per-tenant providers.
- **AWS templates.** The application role needs `secretsmanager:CreateSecret`, `PutSecretValue`, `GetSecretValue` and
  `DeleteSecret` on `fake-csp/*` in the cell's region; the CloudFormation templates do not grant it yet. Phase 9
  (with CSP-D-154).
- **Processing approval** is the tenant administrator's attestation; the platform does not see the tenant's
  agreement with its provider.
- **Engine answers.** An engine must answer with the capability's JSON; models that do not follow the schema end
  `invalid_output`. No engine-specific output mode (tool use, response formats) is used yet.
- **Host checks** resolve names in production only; a provider whose name points inside the network between the check
  and the connection is a residual risk the Phase 9 security sweep should review (egress controls at the network).
- **Survey reminders and invitations** already queued keep the sender in force when they are sent, which may be a
  provider connected after they were written.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| Credentials stay in the secret store; never in pages, logs, audit entries, exports or packages | Pass | `test_credentials_never_appear_in_pages_logs_audit_exports_or_packages` (pages, form errors, every stored document, logs, a configuration package), `test_tenant_secrets_are_bound_to_their_tenant`, `test_disconnect_deletes_the_credentials_and_keeps_the_record`, `test_aws_secrets_manager_store_tags_the_tenant_and_keeps_deletions_recoverable` |
| One tenant's provider or engine is never used for another tenant | Pass | `test_one_tenants_provider_is_never_used_for_another_tenant`, `test_engines_that_are_off_unapproved_or_of_another_tenant_are_never_used` (including copied records) |
| Every request to a tenant's engine passes the approved sources, data classes and regional checks | Pass | `test_engine_requests_carry_only_approved_sources_and_external_classes`, `test_an_engine_does_not_process_accounts_of_another_region`, `test_an_engine_needs_a_test_and_a_processing_approval` |
| A failing provider or engine fails safe and visibly | Pass | `test_a_failing_provider_keeps_the_message_queued_and_retries_it`, `test_a_message_that_never_gets_through_is_marked_failed_visibly`, `test_missing_credentials_fail_safe_and_never_fall_back_to_another_sender`, `test_a_failing_engine_fails_safe_and_visibly` (failure, timeout, two invalid answers) |
| The built-in engine and the outbox keep working for tenants that connect nothing | Pass | `test_outbox_keeps_working_when_nothing_is_connected`, the built-in capabilities in the engine tests, and the V1 survey and intelligence suites in both modes |
| Connect, test, switch, disconnect, with audit | Pass | `test_a_provider_is_switched_on_only_after_a_successful_test`, `test_switching_off_returns_survey_email_to_the_platform_sender`, `test_only_one_provider_is_active`, `test_the_integrations_page_shows_health_with_icon_and_word`, `test_only_administrators_manage_integrations` |

## 13. Isolation tests (V2 extra)

- `test_one_tenants_provider_is_never_used_for_another_tenant`: tenant A's active provider is never used for tenant B's
  mail; A's integration record copied into B's database cannot read A's credentials, and B's message stays queued.
- `test_engines_that_are_off_unapproved_or_of_another_tenant_are_never_used`: B's prompt naming A's engine ends
  `ai_off`; a copied record fails without a request.
- `test_tenant_secrets_are_bound_to_their_tenant`, `test_secret_references_refuse_unknown_schemes_and_platform_secrets_in_a_tenant`.
- `test_only_administrators_manage_integrations`: CS Ops without the administrator flag and CSMs are refused on the
  page and the form, and nothing is stored.
- The whole suite also ran with every tenant migrated from V1 (section 8).

## 14. Migration steps added (V2 extra)

- Step 9 `tenant_integrations`, run in every tenant database by the normal runner
  (`test_migration_step_9_indexes_integrations` and the migration mode run).
- The V1-to-V2 migration plan lists `integrations` as not copied (V1 had none; V1's SMTP settings stay the platform's).

## 15. Residency per region (V2 extra)

- Each region's database holds its own integrations; an administrator connects them in the region they serve, and
  nothing copies them to another region or tenant.
- A tenant engine processes only accounts whose data region is the engine's processing region (Bedrock: its AWS
  region), on top of the cell-region check.
- Secrets live in AWS Secrets Manager in the cell's region (`SECRET_STORE_REGION`, default `AWS_REGION`).
