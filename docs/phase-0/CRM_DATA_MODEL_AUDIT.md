# Fake CRM: data model and data ownership audit (Phase 0)

| | |
|---|---|
| Subject | `AllastairM/Fake-CRM`, `main` at `10da709` |
| Audited | 2026-12-08 |
| Method | Read `src/crm/db.py`, `security.py` and the services; generated the seed in memory and listed the real fields and counts in each collection |
| Scope | Read-only. No schema, index or data change was made. |

## 1. Storage model

- MongoDB, one database (`MONGODB_DB`, default `fake_crm`), 29 collections.
- Ids are strings with a type prefix and a counter or random suffix, such as `acc_00001`, `opp_...`, `rsk_...`, `obj_...`. The seed produces the same ids on every run.
- Every seeded document carries `synthetic: true`.
- Timestamps are stored as UTC datetimes. `db.as_utc()` normalises naive values read back from mongomock.
- Most "child" data is embedded: health, usage, MEDDPIC, stage history, milestones, handoff and success-plan objectives all live inside their parent document.
- JSON-schema validators exist for four collections only (accounts, opportunities, leads, hierarchy_edges), and are applied only on a real MongoDB, not on mongomock. All other shape rules live in Python services.

## 2. Collection inventory

Counts are from one seed run (SEED_VERSION 4).

| Collection | Docs | Purpose | Indexes (from `db.INDEXES`) | Validator |
|---|---:|---|---|---|
| `accounts` | 205 | Prospects, customers, sponsors and sites | yes | yes |
| `hierarchy_edges` | 44 | Parent/child account links with effective dates | yes | yes |
| `sponsor_site_links` | 15 | Sponsor ↔ site program links | unique (sponsor, site) | no |
| `contacts` | 736 | People | yes | no |
| `account_contacts` | 739 | Contact ↔ account roles, primary flag | unique pair | no |
| `leads` | 209 | Inbound and outbound leads, MQL/SQL/CSQL | yes | yes |
| `opportunities` | 174 | Pipeline, MEDDPIC, line items, FX | yes | yes |
| `products` | 16 | Catalogue and entitlements | none | no |
| `contracts` | 123 | Signed agreements | yes | no |
| `subscriptions` | 271 | Product lines on contracts, per site | yes | no |
| `renewals` | 123 | One per contract: forecast, risk, outcome | unique `contract_id` | no |
| `arr_movements` | 84 | New, expansion, contraction, churn ledger | yes | no |
| `onboarding_projects` | 65 | Implementation projects, milestones, sales handoff | yes | no |
| `success_plans` | 66 | One per account, objectives list | **none** | no |
| `risk_plays` | 7 | Open risk interventions and escalations | **none** | no |
| `health_history` | 200 | Score snapshots over time | yes | no |
| `activities` | 986 | Emails, calls, meetings, notes | `account_ids` + `occurred_at` | no |
| `tasks` | 171 | To-dos | yes | no |
| `support_tickets` | 304 | Intercom-sourced tickets | unique `intercom_id` | no |
| `doc_processing_events` | 209 | Pendo document-processing events | yes | no |
| `campaigns` | 8 | Marketing campaigns | none | no |
| `users` | 39 | Staff directory and roles | unique `email` | no |
| `notifications` | 78 | In-app alerts with dedupe keys | yes | no |
| `integrations` | 8 | Connector state and health | none | no |
| `sync_events` | 44 | Inbound sync ledger, idempotency, replay payloads | unique `idempotency_key` | no |
| `audit_log` | 0 at seed | Who did what, masked values | yes | no |
| `config` | 0 at seed | Admin overrides; defaults live in code | none | no |
| `automation_runs` | 4 | Automation run log | none | no |
| `meta` | 1 | Seed version and date | none | no |

## 3. Objects a CSP will depend on

### 3.1 `accounts`

Fields: `_id, account_type, lifecycle_stage, status, display_name, legal_name, domain, website, industry, sub_industry, employee_band, hq_country, region, data_region, org_role, owner_id, sdr_id, ae_id, csm_id, onboarding_owner_id, customer_since, go_live_date, churned_at, arr_usd, billing_status, phi_notes, health{}, usage{}, last_meaningful_engagement, external_ids{}, attribution, scenario, source_system, created_at, created_by, updated_at, synthetic`.

- `external_ids` holds the keys for other systems, such as `{"intercom": "ic_00001", "pendo": "pd_00001", "netsuite": "ns_00001"}`. **There is no `csp` key yet.** This is the natural place for the CSP's id.
- `org_role` and the hierarchy collections model sponsor → site. Access to a parent includes its child sites.
- `phi_notes` is PHI. `arr_usd` and `billing_status` are commercial. Both are redacted by role.

**Embedded `health`**: `computed_score, computed_status, trend, previous_score, components, signals, recommended_actions, weights, methodology_version, computed_at, override, score, status`.

- `score` and `status` are the effective values. They equal the computed values unless a CSM sets `override`.
- Weights default to adoption 30, support 20, relationship 20, value 15, commercial 15. Thresholds: green ≥ 70, yellow ≥ 50, and any single dimension at or below 25 caps the account below yellow.
- Snapshots go to `health_history` (`account_id, at, score, status`).

**Embedded `usage`** (from Pendo): `licensed_users, active_users, feature_adoption_pct, trend_pct, docs_processed_30d, last_synced`.

### 3.2 Customer success objects

| Collection | Fields |
|---|---|
| `success_plans` | `_id, account_id, owner_id, objectives[]`. Each objective: `_id (obj_), objective, measure, target, status, due_date, owner_id, evidence`. One plan per account. |
| `risk_plays` | `_id (rsk_), account_id, owner_id, risk_reason, action_plan, next_review, status, escalated, escalated_to, opened_at, opened_by, updates[]` |
| `renewals` | `_id, contract_id, account_id, owner_id, renewal_date, effective_date, current_arr_usd, expected_arr_usd, renewal_arr_usd, forecast_confidence, risk, plan, next_action, outcome, outcome_reason, alerts_sent` |
| `onboarding_projects` | `_id, account_id, contract_id, opportunity_id, owner_id, name, template, scope, products, status, kickoff_date, target_go_live, actual_go_live, go_live_evidence, milestones[], handoff{}` |
| `tasks` | `_id, account_id, owner_id, title, priority, status, due_date, completed_at, related, created_at, created_by` |
| `activities` | `_id, account_ids[], user_id, type, subject, body, call_content, occurred_at, related, source_system` |
| `support_tickets` | `_id, intercom_id, account_id, contact_id, subject, content, category, severity, status, sla_breached, first_response_minutes, csat, contains_phi, engineering_notes, engineering_status, github_issue, opened_at, closed_at, last_synced_at, source_url` |

### 3.3 Commercial objects

`contracts` (`account_id, name, status, start_date, end_date, term_months, arr_usd, total_value_usd, currency, auto_renew, document_ref, netsuite_sync`), `subscriptions` (`account_id, contract_id, product_id, site_id, quantity, arr_usd, start_date, end_date, status`) and `arr_movements` (`account_id, type, arr_usd, date, ref_id, source`) give a CSP everything it needs for renewal dates, entitlements and ARR at risk.

### 3.4 `users`

`_id, email, name, role, is_admin, department, manager_id, timezone, active, pilot, quota_usd, bamboohr_id, created_at`. Email is unique and is the sign-in key. A CSP using the same Google sign-in can match its users to CRM users by email.

## 4. Data classification

Field-level classes from `security.FIELD_CLASSES`:

| Class | Fields | Roles allowed |
|---|---|---|
| PHI | `account.phi_notes` | ceo, vp_cx, csm, support, onboarding |
| SUPPORT_CONTENT | `support.content` | ceo, vp_cx, csm, support, head_eng |
| ENGINEERING_INTERNAL | `support.engineering_notes` | head_eng, support |
| CALL_CONTENT | `activity.call_content` | ceo, vp_sales, vp_cx, ae, csm, sdr |
| QUOTA_FINANCIAL | `user.quota_usd` | ceo, coo, vp_sales, finance |
| COMMERCIAL | `account.arr_usd`, `account.billing_status` | ceo, coo, vp_sales, vp_cx, ae, csm, sdr, onboarding, finance, vp_marketing |

`support_tickets.contains_phi` flags tickets whose content may include PHI. The CSP should not copy PHI, support content, engineering notes or call content into its own store unless a later phase explicitly needs it and applies the same classes.

## 5. Current system of record

| Data | Owner today | Written by |
|---|---|---|
| Accounts, hierarchy, contacts | CRM | CRM users |
| Leads, opportunities, products, campaigns | CRM | CRM users |
| Contracts, subscriptions, ARR movements | CRM (NetSuite mirrors billing) | Sales and finance; NetSuite nightly (simulated) |
| Renewals | CRM | CSMs and VP CX |
| Onboarding projects and handoff | CRM | Onboarding team |
| Health score, history, overrides | CRM | Computed by `services/health.py`; CSMs override |
| Success plans, risk plays | CRM | CSMs |
| Usage, document events | Pendo | Pendo connector |
| Support tickets | Intercom | Intercom webhook |
| Users | BambooHR for HR fields, CRM for role | BambooHR nightly (simulated) and CRM admins |

The CRM already holds what is normally the core of a CSP: health scoring, success plans, risk plays, renewals and onboarding. That overlap is the main data-ownership decision for this project.

## 6. Recommended ownership after the CSP exists

The recommendation is that each record has exactly one writer. Fields that are copied between systems are marked read-only on the side that does not own them.

| Data | Recommended owner | CRM role | CSP role |
|---|---|---|---|
| Accounts, contacts, hierarchy, users | **CRM** | Owns and edits | Reads; stores the CRM id and a cached display copy |
| Opportunities, contracts, subscriptions, ARR, products | **CRM** | Owns | Reads |
| Renewals (date, ARR, outcome) | **CRM** | Owns the commercial record | Reads; may propose risk and next action (see open question Q3) |
| Health score, components, history | **CSP** | Shows the CSP's score, read-only | Computes and owns; writes `health.score` and `health.status` back |
| Success plans, objectives | **CSP** | Shows a summary or link | Owns |
| Risk plays, playbooks, CTAs | **CSP** | Shows open count or link | Owns |
| CS tasks and timeline notes | **CSP** for CSP-created items | Receives a copy as an activity, if wanted | Owns |
| Onboarding projects | Decide in Phase 1 (Q4) | Owns today | Could own if onboarding moves to the CSP |
| Usage and support signals | Pendo and Intercom | Holds today | Reads from the CRM in phase 1; could connect directly later |

Once the CSP owns health, success plans and risk plays, the CRM's versions of these should become read-only displays. Leaving both editable would give two different health scores for one customer.

## 7. Data model risks

| # | Risk | Severity |
|---|---|---|
| D1 | Health, success plans and risk plays are owned by the CRM today and overlap with the CSP's purpose. Without a decision, both systems will edit them. | High |
| D2 | No `updated_at` on many collections (`success_plans`, `risk_plays`, `renewals`, `subscriptions`, `contracts`) and no change log, so the CSP cannot sync just what changed | High |
| D3 | `success_plans` and `risk_plays` have no indexes and no validators | Medium |
| D4 | Validators are skipped on mongomock, so the demo accepts shapes production would reject | Medium |
| D5 | No `csp` key in `accounts.external_ids` and no CSP connector in the registry | Medium; needs a CRM change in a later phase |
| D6 | Deterministic ids are stable, but seed dates move daily and the demo database resets on restart | Medium for demos |
| D7 | PHI and other restricted fields sit next to ordinary fields in the same documents; a careless bulk copy into the CSP would leak them | High |
