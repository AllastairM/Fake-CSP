# Fake CSP V2 – Implementation Guide

| Field | Value |
|---|---|
| Version | 2.0 |
| Status | Development handoff, written at the end of V2 Phase 0 |
| Date | 2026-12-14 |
| Product requirements | [V2 PRD](PRD.md) |
| Architecture | [V2 technical architecture](TECHNICAL_ARCHITECTURE.md) |
| V1 guide | [../CLAUDE_CODE_IMPLEMENTATION_GUIDE.md](../CLAUDE_CODE_IMPLEMENTATION_GUIDE.md) (V1 phases 0 to 10, closed under CSP-D-110) |

## 1. Purpose

This guide sets the order, rules and acceptance gates for building Fake CSP V2. The V2 PRD says what V2 must do; the
architecture says how it is shaped; this guide says how the work proceeds. It replaces the V1 guide for V2 work. The
V1 guide stays as the record of how V1 was built and of the V1 rules that still apply (§3).

## 2. Inputs

Treat these as authoritative, in this order when they disagree:

1. Decisions accepted by the project owner in `docs/DECISIONS.md` (V2 ones start at CSP-D-111) and the approved
   decisions in architecture §21.
2. [V2 PRD](PRD.md) and [V2 architecture](TECHNICAL_ARCHITECTURE.md).
3. V2 Phase 0 outputs in [phase-0/](phase-0/): the [V1 baseline audit](phase-0/V1_BASELINE_AUDIT.md), the
   [collection inventory](phase-0/V1_COLLECTION_INVENTORY.md), the [migration plan](phase-0/V1_TO_V2_MIGRATION_PLAN.md)
   and the [design freeze review](phase-0/DESIGN_FREEZE_REVIEW.md).
4. V1 documents (`docs/PRD.md`, `docs/phase-1/`, `docs/phase-10/`) for the behaviour V2 must preserve (PRD §5.7).

## 3. Rules

V1 guide §2 (technical direction) and §3 (non-negotiable rules) still apply in full: same stack, CRM only through
approved APIs, synthetic data only, permissions enforced in backend services, configuration over hard-coding, durable
background work, audit history, feature branches and pull requests, no commit or push without the owner's
instruction. V2 adds:

1. **Tenant context is mandatory.** Every request, job, webhook, export and cache key carries a server-validated
   tenant (and, for account data, region). Missing or invalid context fails closed (architecture §6, §7).
2. **No new global database access.** New code never calls `get_db()` or reads a module-level database or CRM client.
   Services receive the tenant-region database and CRM connection they work on.
3. **A tenant is never taken from the client.** A URL, form, header, cookie or payload may hint at a tenant; the
   server re-validates it against the authenticated membership and the control plane.
4. **The control plane holds no business data**: identity, membership, routing, secret references, lifecycle and
   platform audit only (architecture §5.3).
5. **Account data stays in its region.** Writes to per-account collections go to the database of the account's
   `data_region` (CSP-D-112). Cross-region figures are aggregates only, and only those approved.
6. **Configuration has a lifecycle.** Draft, validate, test, publish, immutable version, rollback; no user-authored
   code, SQL or executable expressions (PRD §5.2).
7. **V1 behaviour is preserved** unless a change and its migration are approved. The V1 suite stays green at every
   phase gate.
8. **Fake-CRM stays single-company.** CRM changes are separate Fake-CRM pull requests, and the contract changes only
   by pull request with the CRM side stated (V2 PRD §7).
9. **Production readiness is never assumed.** V1's deferred items (CSP-D-110) stay unverified until shown working;
   regional evidence that the available AWS project cannot produce (it is us-east-2 only) is reported as unverified.

## 4. Execution protocol

As V1 guide §4: read the applicable requirements, inspect the code and contracts, write a short plan, implement only
the current phase, run focused and full tests, run ruff and pip-audit, update documentation, report, and **stop at
the phase gate for approval**. Do not begin the next phase automatically.

## 5. Phases

### Phase 0 – V1 baseline audit and V2 design freeze

**Status: complete** (report: [phase-0/PHASE_0_REPORT.md](phase-0/PHASE_0_REPORT.md)). D-01 to D-05 accepted as
CSP-D-111 to CSP-D-115. Do not repeat Phase 0; use its outputs as inputs.

### Phase 1 – Tenant control plane and database-per-tenant foundation

**Status: complete** (report: [phase-1/PHASE_1_REPORT.md](phase-1/PHASE_1_REPORT.md)). Accepted by the project owner
on 2026-12-15 with CSP-D-116 to CSP-D-121. Carried into later phases: routing every per-account write by region
(CSP-D-112), copying published configuration to regional databases (CSP-D-113), tenant administration and a
secrets-manager scheme.

Work:
- Control-plane store: `tenants`, `platform_users`, `tenant_memberships`, `platform_audit`, provisioning and migration
  job state (architecture §5.3).
- Tenant database provider and request-scoped tenant context; replace the 130 `get_db()` calls in `web/` (baseline
  G1). Test fixtures stop setting `csp_db._db`.
- Schema migration runner and `schema_migrations` per tenant database, step 0 the V1 baseline (CSP-D-115).
- Per-tenant CRM connections with secret references (G2, G3); per-connection CRM event endpoint (D-12).
- Session carries the active tenant; tenant switching (architecture §4.3) (G7).
- Tenant-bound worker jobs (G6); tenant resolution for survey links and the in-app survey API (baseline §4.3).
- Regional application cell serving the tenant-region databases of its region (CSP-D-111); account-region routing
  helper (CSP-D-112).
- Idempotent provisioning (architecture §12) and a development fixture tenant in place of start-up seeding (G9).
- A second synthetic CRM fixture with overlapping CRM ids, for isolation tests.

Acceptance gate: two tenants run concurrently on one deployment, each with its own database; a user in both tenants
has different roles in each; tenant switching cannot show the previous tenant's data; id, URL, header and payload
substitution cannot reach another tenant; jobs, webhooks and retries are tenant-bound; the V1 suite passes in a single
fixture tenant. **STOP and report.**

### Phase 2 – V1 tenant migration and regression

**Status: complete** (report: [phase-2/PHASE_2_REPORT.md](phase-2/PHASE_2_REPORT.md)). Accepted by the project owner
on 2026-12-15 with CSP-D-122 to CSP-D-128: D-06, D-07, D-08 and D-10 as CSP-D-122 to CSP-D-125, and CSP-D-126 to
CSP-D-128 for the migration tool, the placement rules and public-path lookup. Carried into later phases: the CRM sync
region filter (CSP-D-125, Fake-CRM PR first), combined cross-region figures (D-11) and one configuration version
published to every region (CSP-D-113).

Work: carry out [the migration plan](phase-0/V1_TO_V2_MIGRATION_PLAN.md) on the synthetic V1 baseline and on
`scripts/synthetic_volume.py` output; decide D-06, D-07, D-08 and D-10 (design freeze review §3); rehearse rollback.

Acceptance gate: migration is resumable and idempotent; reconciliation (plan §8) passes; V1 survey links, in-app
apps and CRM idempotency keep working; the V1 regression suite passes against the tenant databases. **STOP and
report.**

### Phase 3 – Configuration lifecycle foundation

**Status: complete and accepted** (report: [phase-3/PHASE_3_REPORT.md](phase-3/PHASE_3_REPORT.md)). Pilot: revenue
settings. Decisions CSP-D-129 to CSP-D-133 accepted on 2026-12-15. Carried forward: fan-out between real AWS regions
is unverified; configuration approval (PRD open decision 3) and archiving are not built.

Work: shared draft, validate, test, publish, version, audit and rollback services (architecture §11) for one pilot
configuration; publish fan-out of immutable versions to each regional database (CSP-D-113); versioned export and
import packages.

Acceptance gate: the pilot configuration cannot be published while invalid; publishing in one tenant changes no other
tenant; rollback creates a new activation, not a rewrite; every action is audited. **STOP and report.**

### Phase 4 – Dashboard Builder and metric catalog

**Status: complete and accepted** (report: [phase-4/PHASE_4_REPORT.md](phase-4/PHASE_4_REPORT.md); catalog:
[phase-4/METRIC_CATALOG.md](phase-4/METRIC_CATALOG.md)). Decisions CSP-D-134 to CSP-D-138 accepted on 2026-12-19.
Dashboards are multi-instance configurations on the Phase 3 lifecycle, which also gained archiving. Carried forward:
aggregate delivery and dashboard fan-out between real AWS regions are unverified; aggregates have no minimum cohort
size.

Work: canonical metric registry with V1 definitions of ARR, GRR, NRR, churn, contraction and expansion; widget and
visualisation catalog; personal and shared dashboards; approved cross-region aggregates (D-11).

Acceptance gate: every widget enforces the viewer's access, independent of the dashboard's owner; metrics match the V1
reports; queries are bounded. **STOP and report.**

### Phase 5 – Customer Intelligence Prompt Studio

**Status: complete and accepted** (report: [phase-5/PHASE_5_REPORT.md](phase-5/PHASE_5_REPORT.md)).
Decisions CSP-D-139 to CSP-D-143 accepted on 2026-12-19. Each capability's prompt is a configuration type on the
Phase 3 lifecycle; the built-in provider remains the only one (OI-06). Carried forward: the controls for an external
provider are tested only with fake providers; choosing one still needs its own approval (OI-06).

Work: prompt versions within platform guardrails, source allowlists, output schemas, test cases and preview; the V1
local provider stays the fallback until an external provider is approved (OI-06).

Acceptance gate: permissions, approved sources, data classes and regional policy apply to every AI request; prompt
injection in source content is treated as data; failures are safe and observable. **STOP and report.**

### Phase 6 – Survey Studio

**Status: complete and accepted** (report: [phase-6/PHASE_6_REPORT.md](phase-6/PHASE_6_REPORT.md)). Decisions
CSP-D-144 to CSP-D-149 accepted on 2026-12-20, CSP-D-147 for branding only. Surveys keep V1's own immutable versions,
authored in the home region and copied to the others; branding is a configuration type. Carried forward: the project
owner replaced the sender model (CSP-D-150: the tenant's own email provider, or Gmail as the platform's), which is not
built and is now Phase 8 (CSP-D-155); the survey fan-out between real AWS regions is unverified (CSP-D-154).

Work: question library, branching and skip logic, branding, distribution triggers, previews, on top of V1's immutable
survey versions; survey email sender model (D-09).

Acceptance gate: published versions are immutable and every response keeps the version shown; branching graphs are
validated; anonymous responses cannot be re-identified; distribution is idempotent. **STOP and report.**

### Phase 7 – Health Score Studio

**Status: complete and accepted** (report: [phase-7/PHASE_7_REPORT.md](phase-7/PHASE_7_REPORT.md)). Decisions
CSP-D-159 to CSP-D-163 accepted on 2026-12-21. V1's models and immutable versions are kept; scope is published with the rules;
every publication rests on a simulation; rollback publishes an earlier version again; models are authored in the home
region and copied to the others.

Work: builder over V1 health models, controlled signal catalog, simulation against the active model, segment and
lifecycle scoping, publish and rollback.

Acceptance gate: simulations are deterministic; historical scores keep their model version; no arbitrary code or
queries in rules. **STOP and report.**

### Phase 8 – Tenant integrations: email providers and AI engines

Added by the project owner on 2026-12-20 (CSP-D-155), before hardening, so that the hardening phase's (now Phase 12, CSP-D-179) security sweep, load test
and release readiness report cover it.

**Status: complete and accepted** (report: [phase-8/PHASE_8_REPORT.md](phase-8/PHASE_8_REPORT.md)). Decided by
the project owner on 2026-12-21 before the phase: email providers SMTP, Amazon SES, Microsoft 365 (Graph) and SendGrid;
the platform sender a dedicated Gmail account over SMTP; AI engines Amazon Bedrock, the Anthropic API, Azure OpenAI and
OpenAI-compatible endpoints; credentials in AWS Secrets Manager. Decisions CSP-D-164 to CSP-D-168 accepted on 2026-12-21.

Work: a secret store for each tenant's credentials (CSP-D-119 accepts only `env:` references today); survey email
through the tenant's own provider, or Gmail as the platform's internal provider, with the tenant's branding
(CSP-D-150); tenants' own AI engines alongside the built-in engine, each behind an adapter and reached only through
`services/prompts.run` (CSP-D-151); tenant administration pages to connect, test, switch and disconnect a provider or
engine, with audit.

To decide before this phase starts: the provider types a tenant can connect, the Gmail account for the platform
sender, and the AI engine types a tenant can connect (each needs its own processing approval, OI-06).

Acceptance gate: credentials stay in the secret store and never appear in pages, logs, audit entries, exports or
configuration packages; one tenant's provider or engine is never used for another tenant (cross-tenant tests); every
request to a tenant's engine passes the approved sources, data classes and regional checks (CSP-D-140 to CSP-D-142); a
failing provider or engine fails safe and visibly (mail stays queued and is retried; an AI request fails as in
CSP-D-142); the built-in engine and the outbox keep working for tenants that connect nothing. **STOP and report.**

### Phase 9 – Roles, automations and playbooks

Added by the project owner on 2026-12-21 (CSP-D-179) to build the [PRD change addendum](../changes/2026-12-21-approved-prd-change-addendum.md)
§2 to §4, before hardening.

Work: CS Leader, CS Manager and CS Operations get full write on every CSP object on every account, admin-only objects
unchanged (CSP-D-170); the `sales` role is removed, with a migration step for existing memberships (CSP-D-171); every
user gets every survey action, sends limited to accounts they can see, a `paused` survey state, respondent identity
still restricted (CSP-D-169, CSP-D-172); automations gain schedule triggers, if/else branches, a template library,
duplicate, archive, immutable versions and a test run that holds outbound actions (CSP-D-177); playbooks are checked
end to end against addendum §4 and any gap closed. ROLE_MAPPING §6 and the `csp.security` matrix change together.
Set up the Playwright end-to-end job (CSP-D-176) and the rehearsal verification (CSP-D-175) used from here on.

Acceptance gate: addendum §3.1 and §4.1 pass for a CS Leader, a CS Manager and a CS Ops user each; authorization is
tested through the UI and the API; configurations and runs persist across sign-out and restart; each workflow has a
Playwright test and is verified in a us-east-2 rehearsal. **STOP and report.**

### Phase 10 – Survey results in the CRM

Work: the contract gains the survey projection write by pull request, with the Fake-CRM side built first (Fake-CRM PRD
D-19, D-20); the CSP sends survey and version, invitation and completion status, scores and answers including free
text, with the account, site and (non-anonymous only) contact; stable ids, idempotent upserts, version checks, retry,
reconciliation and last-sync status (CSP-D-173). CLAUDE.md's three-writes rule is updated with the contract. Respondents
are told not to include health information (CSP-D-174).

Acceptance gate: addendum §6.6 passes; a CRM user can view results and cannot change any survey object through the UI
or API; reprocessing creates no duplicates; a failed sync is visible, retryable and audited; anonymous responses never
carry a contact. **STOP and report.**

### Phase 11 – Data management and APIs

Work: per-tenant API keys issued by tenant administrators, stored in the secret store and bound to an integration
identity (CSP-D-178); documented create, update and archive APIs, bulk CSV import and update with preview and per-row
results, duplicate detection and change history for tasks, activities, success plans and survey contacts; the CSP
stops storing prospects and keeps former customers unscored (CSP-D-180).

Acceptance gate: addendum §7 passes for the first object group; every API call carries tenant context and is audited;
cross-tenant tests show a key never reaches another tenant. **STOP and report.**

### Phase 12 – Tenant administration and hardening

Formerly Phase 9 (CSP-D-179), now last so that its security sweep and load test cover Phases 9 to 11.

Work: tenant lifecycle (suspend, restore, export, deprovision), platform support grants, per-tenant backup and
restore, monitoring dimensions, security sweep (architecture §15, §19), performance with many small and a few large
tenants.

Project owner requirements for this phase (2026-12-20): retention configurable per tenant by industry (CSP-D-152); a
load test with up to 50,000 customers, written with Locust (CSP-D-153, CSP-D-156); a minimum of 10 customer accounts
behind any cross-region figure (CSP-D-157); the cross-region access that copying uses in the AWS templates
(CSP-D-154).

Acceptance gate: PRD §11 passes in full, with production security, regional, backup, recovery, monitoring and
performance evidence verified rather than assumed. Items that need eu-west-1 or an Atlas project are reported as
unverified unless such an environment is provided. **STOP and produce a release readiness report.**

## 6. Phase completion report

As V1 guide §5 (twelve sections, from phase name and status to acceptance criteria status), plus:

- tenant-isolation tests run and their result;
- schema migration steps added, and whether they ran in every tenant database;
- residency implications per region.
- from Phase 9, each feature's status in the addendum's terms (CSP-D-175): specified, implemented, automated-tested,
  manually tested in development, merged, deployed (us-east-2 rehearsal), verified in the running application; and its
  Playwright test (CSP-D-176).

Do not mark a phase complete while a required criterion has failed or is unverified.

## 7. Definition of done

As V1 guide §6, plus: tenant context enforced at every entry point the feature adds, cross-tenant tests for it, and a
schema migration step for any change to stored shapes.
