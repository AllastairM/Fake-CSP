# Fake CSP: repository strategy and Phase 0 recommendations

| | |
|---|---|
| Repositories | `AllastairM/Fake-CRM` (private, working app); `AllastairM/Fake-CSP` (one commit `39111d9`, README only) |
| Written | 2026-12-08 |
| Status | **Approved as written, 2026-12-08.** Open questions Q1–Q7 take their defaults (section 7). Q8 stays open. No implementation has started. |
| Inputs | [CRM_ARCHITECTURE_AUDIT.md](CRM_ARCHITECTURE_AUDIT.md), [CRM_DATA_MODEL_AUDIT.md](CRM_DATA_MODEL_AUDIT.md), [CRM_API_AND_INTEGRATION_AUDIT.md](CRM_API_AND_INTEGRATION_AUDIT.md) |

> The implementation guide named in the request was not found on this machine or in either repository. This document uses general judgment where the guide would normally decide. Anything here that conflicts with the guide should give way to the guide.

## 1. Recommendation in brief

1. **Build the CSP as a separate app in the existing `Fake-CSP` repository**, with its own database. Do not build it inside Fake-CRM and do not share the CRM's database.
2. **Use the same stack as the CRM**: Python 3.12, FastAPI, Jinja2, MongoDB with mongomock for development, pytest, ruff, pip-audit, Render for the demo. One person maintains both, so one stack halves what has to be learned and kept patched.
3. **Connect the two only through a versioned HTTP contract**: the CSP calls a CRM service API, and the CRM sends signed change events to the CSP. Neither app reads the other's database.
4. **Give the CSP ownership of health, success plans and risk plays**, and leave every commercial record with the CRM. The CSP writes the health score and status back to the CRM so CRM users still see it.
5. **Keep the contract in the CSP repo for now** (`contracts/crm-api/` and `contracts/events/`), and copy the parts the CRM implements into Fake-CRM through normal PRs. Move it to a shared package only if a third system needs it.

## 2. Repository options considered

| Option | Description | Verdict |
|---|---|---|
| **1. Separate repo, separate app (recommended)** | `Fake-CSP` holds its own FastAPI app, database, tests, CI and Render service. Talks to the CRM over HTTP. | Matches the repo the user already created. Each app deploys and fails on its own. Forces a clean contract, which is how real CSPs (Gainsight, ChurnZero, Vitally) connect to CRMs. |
| 2. Monorepo | Move both apps into one repo with `crm/`, `csp/` and `shared/` folders | Easier to change both sides in one PR, but means rewriting Fake-CRM's history, CI, Render blueprint and docs. Not worth it for two apps. |
| 3. CSP as a CRM module | Add CS screens to Fake-CRM | The CRM already does part of this. It would not produce a separate CSP, and it leaves `Fake-CSP` unused. |
| 4. Shared database | Separate apps, one MongoDB | Bypasses CRM permissions, audit and validators. Rejected. |

## 3. Proposed layout for `Fake-CSP`

Mirror the CRM's layout so the same habits, scripts and review checklists apply.

```
Fake-CSP/
  README.md, CLAUDE.md, CONTRIBUTING.md, SECURITY.md, RELEASE_NOTES.md
  pyproject.toml, requirements.txt, requirements-dev.txt, .env.example, .gitignore
  render.yaml                        demo service, added in the deploy phase
  .github/  CODEOWNERS, PR template, ci.yml (ruff, pytest, pip-audit, build), dependabot.yml
  docs/
    phase-0/                         these four documents
    PRD.md                           CSP requirements (to be written or supplied)
    DECISIONS.md                     decision log, same format as the CRM's
    DATA_MODEL.md, SECURITY.md, INTEGRATION.md, TEST_PLAN.md
  contracts/
    crm-api/openapi.yaml             what the CSP needs from the CRM
    events/*.schema.json             CRM → CSP change events, CSP → CRM health write-back
  src/csp/
    config.py, db.py, security.py, audit.py, seed.py
    crm_client/                      the only code allowed to talk to the CRM
    services/                        health, success_plans, playbooks, timeline, tasks
    web/                             routes, templates, static, api.py, webhooks
  tests/
    contract/                        checks the client against contracts/ and a fake CRM
```

Rules carried over from Fake-CRM:

- Feature branches and PRs only. Nothing is pushed straight to `main`.
- Synthetic data only. No PHI, real customer data or secrets in GitHub.
- Commit and push only when asked.
- The repo stays private.
- Commits use the GitHub no-reply address.

## 4. Integration contract (draft for review)

### 4.1 CSP reads from the CRM

Through a new CRM service API, called by `src/csp/crm_client/`:

- Accounts with hierarchy and owners; contacts per account; users.
- Contracts, subscriptions, renewals, ARR movements.
- Usage, document events, support ticket summaries without restricted content.
- Onboarding projects and milestones, while the CRM owns onboarding.
- Every list endpoint supports `updated_since` and a cursor.

Every call carries the CSP's service credential **and** the CRM user it is made for. The CRM applies record scope and redaction as that user, so a CSM sees in the CSP only what they could see in the CRM.

### 4.2 CRM tells the CSP about changes

The CRM sends events such as `account.updated`, `contact.updated`, `renewal.updated`, `opportunity.closed_won`, `support_ticket.updated` and `onboarding.milestone_changed`.

Each event carries an id, type, timestamp, CRM record id and version, and is signed with HMAC. The CSP stores the event id for idempotency and then re-reads the record through the API, rather than trusting the event body. A nightly reconciliation pull covers missed events.

### 4.3 CSP writes to the CRM

Kept to a short list:

- `accounts.health.score`, `health.status`, `health.trend`, `computed_at`, `methodology_version`, and a link to the CSP account page.
- Optionally, CS activities as CRM activities, so sales sees CS touchpoints on the timeline.

Nothing else. Renewals, contracts and opportunities stay CRM-owned.

## 5. Phased plan (proposal, pending the guide)

| Phase | Outcome | CRM changes? |
|---|---|---|
| 0 | These audit documents, reviewed and approved | No |
| 1 | CSP skeleton: repo tooling, CI, config, auth (Google OIDC plus dev sign-in), seed, empty pages. Contract drafted in `contracts/`. | No |
| 2 | CRM service API and events, in Fake-CRM PRs: service auth, read endpoints, `updated_at` and `updated_since`, signed outbound events, `csp` connector | **Yes**, through PRs in Fake-CRM |
| 3 | CSP sync: `crm_client`, event receiver, reconciliation, account 360 page | No |
| 4 | CSP-owned features: health model, success plans, playbooks and risk plays, CSM cockpit, write-back of health to the CRM. CRM health and success plans become read-only. | Yes, small |
| 5 | Demo deploy of both apps on Render with a persistent database, end-to-end tests | Config only |

## 6. Risks

| # | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R1 | No machine-to-machine access to the CRM. The CSP cannot integrate until the CRM gains a service API. | Certain | High | Schedule phase 2 before any CSP feature that needs live CRM data. Build the CSP against a fake CRM client until then. |
| R2 | Health, success plans and risk plays are owned by the CRM today. Two editable copies would disagree. | High | High | Decide ownership now (Q1). Make the losing side read-only in the same release the other side takes over. |
| R3 | CSP bypasses CRM permissions or copies PHI | Medium | High | All CRM reads made as a named user. Restricted classes excluded from the contract by default. A contract test fails if a restricted field appears. |
| R4 | CRM demo resets its in-memory data on every restart | Certain on Render free | Medium | A persistent MongoDB for both demos, or the CSP treats the CRM's deterministic seed as reference data and reconciles after each CRM restart |
| R5 | Free Render services sleep. Two cold services can mean a minute-long first request and event delivery failures. | High | Medium | Retries with backoff on events, nightly reconciliation, or a paid instance for demos |
| R6 | No incremental sync, so a full pull of every collection on each run | Certain until phase 2 | Medium | `updated_at` + `updated_since` in phase 2 |
| R7 | Contract drift between two repos | Medium | Medium | Contract files are the source; contract tests in both repos' CI |
| R8 | The implementation guide is missing, so this plan may not match the intended phases or document names | Unknown | Medium | Rename and re-scope these documents once the guide is shared |
| R9 | CRM webhook weaknesses (shared secret, no signature, 500 on bad JSON) copied into the CSP | Medium | Medium | The CSP's event receiver uses HMAC, timestamps and per-sender secrets from day one; the CRM's webhook is hardened in phase 2 |
| R10 | Four Dependabot PRs open on the CRM; more upkeep with a second repo | High | Low | Merge or close them before phase 2; same Dependabot set-up in the CSP |

## 7. Open questions and decisions

Approved on 2026-12-08: Q1–Q7 are decided as shown in the right-hand column. Q8 is still open.

| # | Question | Decision (default accepted) |
|---|---|---|
| Q1 | Should the CSP become the system of record for health, success plans and risk plays? | Yes, as in section 1 |
| Q2 | Same stack as the CRM (Python, FastAPI, Jinja2, MongoDB)? | Yes |
| Q3 | May the CSP edit renewal risk and next action, or only read renewals? | Read only; the CSP shows its own risk next to the CRM renewal |
| Q4 | Does onboarding stay in the CRM or move to the CSP? | Stays in the CRM for now |
| Q5 | Can Fake-CRM be changed in phase 2 to add the service API and events? | Yes, through PRs |
| Q6 | Persistent database for the demos (for example a free MongoDB Atlas cluster), or keep both in memory? | Atlas free cluster, with connection strings kept in Render secrets only |
| Q7 | Shared Google sign-in for both apps, with users matched by email? | Yes |
| Q8 | Can you share the "Fake CSP – Claude Code Implementation Guide"? | These documents stay provisional until then |
