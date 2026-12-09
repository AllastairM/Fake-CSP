# CSP data model

The CSP has its own MongoDB database (`MONGODB_DB`, default `fake_csp`). It never stores copies of CRM records beyond what a feature needs, and never stores restricted CRM fields. Indexes and validators are defined in `src/csp/db.py`.

## Collections in phase 1

| Collection | Purpose | Key fields | Indexes |
|---|---|---|---|
| `users` | CSP users and their CRM link | `_id` (`csu_*`), `email`, `name`, `role`, `is_admin`, `active`, `crm_user_id`, `department`, `timezone`, `synthetic` | unique `email`; `crm_user_id` |
| `audit_log` | Who did what | `_id` (`aud_*`), `at`, `actor_id`, `actor_name`, `action`, `object`, `record_id`, `changes`, `detail` | `at`, `record_id`, `actor_id` |
| `meta` | Seed version | `_id: "seed"`, `version`, `seeded_at` | — |

Validators (`moderate` mode, real MongoDB only): `users` requires `_id, email, name, role, active`; `audit_log` requires `_id, at, actor_id, action, object`.

## Planned collections

These are not built yet. Shapes are a starting point for review.

| Collection | Phase | Purpose |
|---|---|---|
| `crm_events` | 3 | Received change events: `_id` = event id (dedupe), type, record ref, received_at, status, attempts |
| `crm_sync_state` | 3 | Per-object reconciliation cursor and last run |
| `account_refs` | 3 | Minimal cached account card for lists (id, display name, CSM, parent): no commercial or restricted fields. Refreshed from events and reconciliation |
| `health_scores` | 4 | Current CSP health per account: score, status, components, weights, methodology version, override, computed_at, write-back status |
| `health_history` | 4 | Score snapshots |
| `success_plans` | 4 | Objectives, measures, targets, evidence, owners |
| `playbooks`, `plays` | 4 | Playbook definitions and running plays (risk plays) with tasks and escalation |
| `cs_tasks` | 4 | CSP-owned tasks |
| `config` | 4 | Admin-tunable weights and thresholds |

## Identity

- CSP user ids are `csu_*`. CRM user ids are `usr_*`, and CSP users point to them in `crm_user_id`.
- CSP users and CRM users share the same email address. The seed uses the CRM seed's synthetic `example.com` addresses.
- CRM record ids (`acc_*`, `con_*`, `ren_*`, `sub_*`) are used as-is for references. The CSP does not mint its own ids for CRM records.
