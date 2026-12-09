# CSP data model: what is built

The full planned model, with the phase that builds each collection, is [phase-1/CSP_DATA_MODEL.md](phase-1/CSP_DATA_MODEL.md). This file lists only what exists in the code. Indexes and validators are defined in `src/csp/db.py`.

The CSP has its own MongoDB database (`MONGODB_DB`, default `fake_csp`). It never stores restricted CRM fields.

## Collections built in guide Phase 2

| Collection | Purpose | Key fields | Indexes |
|---|---|---|---|
| `users` | CSP users and their CRM link | `_id` (`csu_*`), `email`, `name`, `role`, `is_admin`, `active`, `crm_user_id`, `crm_matched_at`, `last_login_at`, `department`, `timezone`, `synthetic` | unique `email`; sparse unique `crm_user_id` |
| `crm_users` | Cached CRM user directory, used for matching and for showing owner names | `_id` (`usr_*`), `email`, `name`, `role`, `manager_id`, `active`, `refreshed_at` | unique `email` |
| `audit_log` | Who did what | `_id` (`aud_*`), `at`, `actor_id`, `actor_name`, `action`, `object`, `record_id`, `changes`, `detail`, `request_id` | `at`, `record_id`, `actor_id`, `request_id` |
| `meta` | Seed version | `_id: "seed"`, `version`, `seeded_at` | — |

`crm_users` is listed for Phase 3 in the Phase 1 data model. It was built early because email matching (a Phase 2 work item) needs the directory, and Customer 360 needs owner names without calling the integration-only `GET /users` while a person waits.

Validators (`moderate` mode, real MongoDB only): `users` requires `_id, email, name, role, active`; `audit_log` requires `_id, at, actor_id, action, object`.

## Identity

- CSP user ids are `csu_*`. CRM user ids are `usr_*`. `crm_user_id` is set only by `csp.identity` at sign-in, from the verified email; it is never typed in.
- CRM record ids (`acc_*`, `con_*`, `ren_*`, `sub_*`) are used as-is for references. The CSP does not mint ids for CRM records.
