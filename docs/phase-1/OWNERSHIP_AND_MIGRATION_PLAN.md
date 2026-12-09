# Phase 1: data ownership, synchronization matrix and migration plan

| | |
|---|---|
| PRD | 1.2 ("one owner per data element"), 5.1, 5.2, 9.1, 9.6, 9.7, 14.2 |
| Guide | Rules 5–9 and 15; Phase 1 work items 2, 8, 9, 10 |
| Phase 0 inputs | Data model audit sections 5 and 6; strategy decisions Q1, Q3, Q4 |
| Status | Draft for review |

## 1. Ownership principles

1. Every field has exactly one owner and one writer. The other system holds a read-only copy or nothing.
2. The CRM owns customer and commercial source records. The CSP owns the Customer Success operating layer (PRD 1.2).
3. A field moves owner only through the cutover steps in section 4, and the old owner becomes read-only in the **same release** that the new owner takes over.
4. CSP → CRM writes are limited to three projections (PRD 14.2). Anything else needs a new approved contract.

## 2. Field-level ownership and synchronization matrix

**Direction:** CRM → CSP means the CSP caches a copy (events, batch sync and on-demand reads). CSP → CRM means the CRM stores a read-only projection.

### 2.1 Accounts and hierarchy

| Field or group | Owner | Direction | CSP behaviour | CRM behaviour after cutover |
|---|---|---|---|---|
| `id`, `display_name`, `legal_name`, `domain`, `website` | CRM | CRM → CSP | Read-only cache | Unchanged |
| `account_type`, `lifecycle_stage`, `status` | CRM | CRM → CSP | Read-only | Unchanged |
| `industry`, `sub_industry`, `employee_band` | CRM | CRM → CSP | Read-only | Unchanged |
| `region`, `hq_country`, `data_region` | CRM | CRM → CSP | Read-only; `data_region` routes storage (P1-AD-17) | Unchanged |
| Parent/child hierarchy, sponsor/site links | CRM | CRM → CSP | Read-only | Unchanged |
| `owner_id`, `ae_id`, `sdr_id`, `onboarding_owner_id` | CRM | CRM → CSP | Read-only | Unchanged |
| `customer_since`, `go_live_date`, `churned_at` | CRM | CRM → CSP | Read-only | Unchanged |
| `arr_usd`, `billing_status` | CRM | CRM → CSP | Read-only; COMMERCIAL class | Unchanged |
| `external_ids` | CRM | CRM → CSP | Read-only | Gains `csp` key |
| `phi_notes` | CRM | **None** | Never received | Unchanged |
| **Primary CSM** (`csm_id`) | **CSP** | **CSP → CRM** | Edited in CSP with history | `csm_id` read-only, set only by the projection |
| **Backup CSM, CS team** | **CSP** | **CSP → CRM** | Edited in CSP | Read-only `cs_assignment` block |
| **CS segment, health model assignment** | **CSP** | None | Edited in CSP | Not stored |
| Embedded `health` (score, status, trend) | **CSP** | **CSP → CRM** (summary only) | Computed in CSP | Read-only display, `source: csp`; CRM stops computing |
| Embedded `health` components, signals, weights, overrides | CRM today; retired | CRM → CSP once (migration) | Imported to `health_legacy_history` | Hidden, then removed in a later CRM release |
| Embedded `usage` | CRM (from Pendo) | CRM → CSP | Read-only | Unchanged |

### 2.2 Contacts

| Field | Owner | Direction | Notes |
|---|---|---|---|
| Name, title, email, phone, account links, `stakeholder_role`, `is_primary` | CRM | CRM → CSP | Read-only in CSP (PRD 5.4) |
| Relationship roles (executive sponsor, champion, decision maker, primary relationship contact), relationship status, last engagement | **CSP** | None | Stored in `contact_relationships`. Never written to CRM contact fields |

### 2.3 Products and commercial records

| Object | Owner | Direction | Notes |
|---|---|---|---|
| Products (catalogue) | CRM | CRM → CSP | |
| Contracts | CRM | CRM → CSP | No document content |
| Subscriptions | CRM | CRM → CSP | |
| ARR movements | CRM | CRM → CSP | The only source of new, expansion, contraction and churn ARR |
| Renewals (date, ARR, forecast, outcome) | CRM | CRM → CSP | Phase 0 Q3: read-only in CSP |
| **Renewal assessments** (risk, confidence, sentiment, strategy, next action, review date) | **CSP** | None | Linked by `crm_renewal_id`. Not a second renewal object (PRD 9.6) |
| Opportunities | CRM | CRM → CSP (Expansion with `csql_id` only) | Read-only |
| **CSQLs** (qualification before submission, submission status) | **CSP** | **CSP → CRM** (creates one Expansion opportunity and a CSQL lead) | CRM opportunity is authoritative after creation (PRD 9.7) |
| Leads (MQL, SQL) | CRM | None | Not needed by the CSP |

### 2.4 Customer Success records

| Object | Owner today | Owner after cutover | Direction after cutover |
|---|---|---|---|
| Health score, history, model | CRM | **CSP** (Phase 5) | Summary CSP → CRM |
| Success plans | CRM | **CSP** (Phase 8) | None. CRM shows a link to the CSP |
| Risk plays | CRM | **CSP** (Phase 8), as playbook executions | None. CRM shows open count and link |
| Playbooks, automations | — | **CSP** | None |
| CS activities and notes created in CSP | — | **CSP** | None (copying to CRM activities would need a new contract) |
| CRM activities (emails, calls, meetings) | CRM | CRM | Not synced in MVP. Timeline shows "approved CRM activity references" only once a contract for them is approved (open item OM-04) |
| Tasks created in CSP | — | **CSP** | None |
| CRM tasks | CRM | CRM | None |
| Onboarding projects | CRM | CRM (Phase 0 Q4) | CRM → CSP, status and dates |
| Support tickets | CRM (from Intercom) | CRM | Summary only CRM → CSP |
| Surveys, responses | — | **CSP** | None. CRM has a Qualtrics registry entry that is not built; no conflict |
| Users | CRM (role), BambooHR (HR fields) | CRM | CRM → CSP for matching; CSP keeps its own role |

## 3. The three CSP → CRM projections

### 3.1 CSM assignment

- **Trigger:** any change to `csm_assignments` (single, bulk, or migration).
- **Flow:** CSP writes assignment, history and an outbox message in one transaction → worker sends `PUT /accounts/{id}/csm-assignment` with `assignment_version` → CRM validates, stores, audits, notifies the new CSM → CSP marks `projection_status: synced`.
- **Bulk reassignment:** one outbox message per account, so a partial failure leaves the failed accounts visible as `failed` with their errors, not an unknown state.
- **Failure:** retries with backoff; after 8 attempts, `failed` shows on the account and on the integration health page. Until it lands, the CSM's CRM (and therefore CSP) visibility follows the **old** assignment. The UI says so: "Assignment saved; CRM access updates when the CRM confirms."
- **Hierarchy:** assignments are per account. Child sites keep their own assignment; the CSP offers "apply to child sites" as an explicit bulk action. (In the CRM seed, child sites copy their parent's CSM; the migration imports each as it is.)
- **Never:** the CRM never sends a CSM change back to the CSP. If the CRM detects a write to `csm_id` from anywhere other than the projection after cutover, it refuses it.

### 3.2 Health summary

- **Trigger:** a new `health_current` value whose score, status or trend differs from the last projected one, or every 24 hours as a heartbeat.
- **Flow:** outbox → `PUT /accounts/{id}/health-summary` with `summary_version` → CRM stores as read-only display.
- **Content:** score, status, CRM colour, trend, change, model id and version, time, link. Not categories, inputs or explanations.

### 3.3 CSQL opportunity creation

- **Flow:** CSM submits a qualified CSQL → CSP sets `status: submitted` and writes an outbox message with `idempotency_key = csql_id` → worker calls `POST /opportunities/expansion` → on 201 or 200, stores `crm_opportunity_id`, `status: created` → later CRM `opportunity.updated` events move it to `won` or `lost`.
- **Retries:** any number of retries with the same key produce at most one opportunity. A 422 (for example, the account is no longer a Customer) is not retried; the CSQL goes back to `draft` with the CRM's message.

## 4. Migration and cutover

Each capability moves separately, in the guide phase that builds it. All four follow the same steps.

| Step | What happens | Exit check |
|---|---|---|
| 1. Prepare | CRM adds the ownership flag for the capability (default `crm`), the projection endpoint, and `version` fields | Contract tests pass in both repos |
| 2. Import | CSP batch-imports the CRM's current data as the starting point, tagged `source: migration` | Counts match per account; spot checks by a CS leader |
| 3. Shadow | CSP runs the capability with its UI in preview. The CRM remains the owner. Differences are reported, not projected | Differences explained or accepted |
| 4. Freeze | A short window (target under 30 minutes) where the CRM side is read-only and the flag is not yet switched. A final delta import runs | Delta import is clean |
| 5. Cutover | Flag set to `csp`. The CRM side stays read-only; the CSP starts projecting | First projections confirmed in the CRM |
| 6. Verify | 7 days of monitoring: projection failures, reconciliation differences, user reports | No unexplained difference |
| Rollback | Set the flag back to `crm`. The CSP stops projecting and its UI for that capability becomes read-only. The CRM resumes from its own data plus any changes the CSP made, which the CSP exports for re-entry. Possible until the old CRM code is removed | Rehearsed in the demo before the production cutover |

### 4.1 Capability order

| Capability | Guide phase | Imported from CRM | Notes |
|---|---|---|---|
| CSM assignment | 4 | `accounts.csm_id` → primary CSM, `assigned_by: migration`, `reason: Imported from CRM`; no backup or team (none exist) | Must land first: CRM visibility depends on it |
| Health | 5 | `health_history` → `health_legacy_history`; current CRM score kept as legacy, not as a CSP model result | Shadow compares the CSP model with the CRM score for 2 weeks; PRD statuses replace Green/Yellow/Red in the CSP |
| Success plans | 8 | `success_plans` with objectives → `success_plans` | One plan per account, as in the CRM |
| Risk plays | 8 | `risk_plays` → `playbook_executions` of an "At-Risk Customer (imported)" template, with updates as step log entries | Open plays stay open; escalations keep `escalated_to` |

Renewals stay in the CRM; renewal assessments start empty in the CSP (Phase 7). Onboarding stays in the CRM.

## 5. Open items

| ID | Question | Recommended default |
|---|---|---|
| OM-01 | Should CRM users with role `csm` still be able to edit success plans and risk plays in the CRM between Phase 4 and Phase 8? | Yes, until each cutover. Only CSM assignment moves in Phase 4 |
| OM-02 | Who may approve a cutover? | `cs_leader` plus the system administrator |
| OM-03 | Does the CRM keep its own health computation code after cutover for rollback? | Yes, for one release after the 7-day verification, then removed in a CRM PR |
| OM-04 | Should CRM activities (emails, calls, meetings) appear on the CSP timeline? | Later. Needs a contract that excludes `call_content` and `body`, sending subject, type, date and participants only |
