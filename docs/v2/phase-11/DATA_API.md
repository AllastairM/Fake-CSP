# Data management API (V2 Phase 11)

The CSP's API for its own operational records: tasks, activities, success plans and survey preferences
(addendum §7; CSP-D-190 to CSP-D-195). The pages under **Data management** call the same service, so validation,
permissions, duplicate detection and history are the same at every door. CRM-owned fields (accounts, contacts,
commercial data) are not written here: they stay mastered by the CRM.

The interactive schema is at `/api/docs` in development.

## Authentication

| Caller | How | Writes |
|---|---|---|
| An integration | `Authorization: Bearer cspk_...`, a key issued by a tenant administrator on **Administration → API keys** | No CSRF token |
| A person | The signed-in session | `X-CSRF-Token` header, from `GET /api/v1/me` |

A key belongs to one tenant, which comes from the key's record, never from the request. It can do only what its
scopes allow: per object, none, `read`, or `write` (which includes read). It works on every account of its tenant in
the region it is called in, and nothing else: no pages, no `/api/v1/me`, no automations or playbooks, no
administration. The key is shown once when it is issued; the CSP keeps only its digest, in the secret store.
Revoking takes effect on the next call.

Every call made with a key is recorded in the tenant's audit log (`api_call`: method, route, status). A refused key is
recorded in the platform audit (`api_key_refused`: the reason and key id, never the key).

People keep their own role and account rules: a CSM can change tasks on their own accounts, a Support user cannot
change tasks at all (ROLE_MAPPING section 6).

## Objects

| Path | Scope name | Fields (create; `*` required) | One per |
|---|---|---|---|
| `/api/v1/tasks` | `tasks` | `account_id`*, `title`* (≤120), `description` (≤1000), `owner_id`, `due_date` (YYYY-MM-DD), `priority` (low, normal, high), `status` (open, done, cancelled; a new task is open), `external_id` | — |
| `/api/v1/activities` | `activities` | `account_id`*, `type`* (meeting, call, email, note), `subject`* (≤200), `body` (≤5000), `occurred_on` (YYYY-MM-DD, not in the future; default today), `contact_id` (a contact of the account), `external_id` | — |
| `/api/v1/success-plans` | `success_plans` | `account_id`*, `status` (draft, active, at_risk, achieved, closed), `summary` (≤2000), `owner_id`, `external_id` | account |
| `/api/v1/survey-contacts` | `survey_contacts` | `contact_id`*, `do_not_survey` (default true), `reason` (asked, bounced, legal, other), `note` (≤300), `external_id` | contact |

`account_id`, `contact_id` and the person fields are ids: a kept CRM account or contact in the tenant's region, and an
active CSP user who can own work. Free text that looks like health, payment or identity details is refused.
Success plans are written only after the tenant's success plan cutover; their objectives and milestones are edited
on the account's page. A contact whose survey preference says do not survey is skipped by every survey send.

## Endpoints

| Method and path | Does |
|---|---|
| `GET /api/v1/{object}` | List records you can see, oldest id first. Query: `account_id`, `contact_id` (survey contacts), `external_id`, `include_archived=true`, `updated_since` (ISO 8601), `after` (an id, for the next page), `limit` (≤200, default 100). Returns `{"items": [...], "next_after": id or null}` |
| `POST /api/v1/{object}` | Create. Add `"allow_duplicate": true` to store a likely duplicate. Returns the record, `201` |
| `GET /api/v1/{object}/{id}` | Read one |
| `PATCH /api/v1/{object}/{id}` | Update the fields given; `null` clears an optional field. Give `"version"` to refuse the change if the record has changed since you read it. Fields marked one per (and `account_id`) cannot change; `external_id` can be set once |
| `POST /api/v1/{object}/{id}/archive` | Archive (body may give `version`) |
| `POST /api/v1/{object}/{id}/restore` | Restore |
| `GET /api/v1/{object}/{id}/history` | Every change, newest first: `at`, `actor_id`, `actor`, `source` (ui, api, import:&lt;id&gt;, system), `action`, `changes` ({field: {from, to}}) |
| `POST /api/v1/imports?object=tasks&filename=...` | Preview a CSV import (body: the file as `text/csv`, or JSON `{"csv": "..."}`). Nothing changes. Returns the import with a plan per row, `201` |
| `GET /api/v1/imports/{id}` | The import, its plan and, once applied, its results |
| `POST /api/v1/imports/{id}/apply` | Apply the preview's create and update rows. Once only |

Every record carries `id` (the CSP's own id, which never changes), `version`, `external_id`, `archived`,
`archived_at`, `created_at` and `updated_at`.

### Archive, not delete

Records are archived and restored, never deleted (CSP-D-193). An archived record is left out of working lists, the
timeline, reports, health and intelligence, and cannot be changed until it is restored. Permanent deletion waits for
the retention rules of V2 Phase 12.

## Errors

All errors are JSON `{"detail": "..."}`.

| Status | Meaning |
|---|---|
| 401 | No session, or the key is missing, malformed, unknown, revoked or of an inactive workspace (`WWW-Authenticate: Bearer`) |
| 403 | Your role or the key's scopes do not allow it, or a session write without its CSRF token |
| 404 | No such record, or one you cannot see (including any record of another workspace) |
| 409 | `{"code": ..., "detail": ..., "existing_id": ..., "current_version": ...}` where `code` is `duplicate` (the same `external_id`, or a second plan for the account or preference for the contact), `possible_duplicate` (an open task with the same title on the account; an activity with the same type, subject and day), `version_conflict` or `archived` |
| 422 | Invalid input, with the reason |

### Safe retries

Give every record you create an `external_id`. A retried create then fails with `409 duplicate` and the
`existing_id` instead of creating a second record, and `GET /api/v1/{object}?external_id=...` finds it. Give
`version` on updates so a retry after someone else's change is refused rather than overwriting it.

## CSV import

On **Data management** (or through `/api/v1/imports`): choose the object, upload the file, read the preview, apply.
The columns are `id`, `version` and the object's fields above; download the template or an export to start from. A
row with an `id`, or with an `external_id` already stored, updates that record and leaves empty cells as they are;
any other row creates a record. The preview shows each row as create, update, no change, likely duplicate (skipped
unless you allow duplicates) or error, with the reason. Applying runs the accepted rows in order, each on its own,
and shows each row's result (created, updated, unchanged, skipped, failed). Up to 1,000 rows and 1 MB a file, UTF-8.

Exports (`/data/export/{object}.csv`) contain only the records you can see, in the import's columns.

## Example

```powershell
$h = @{ Authorization = "Bearer $env:CSP_API_KEY" }
$task = Invoke-RestMethod -Method Post -Uri http://localhost:8100/api/v1/tasks -Headers $h -ContentType 'application/json' `
  -Body '{"account_id": "acc_00001", "title": "Send the renewal quote", "external_id": "TICKET-4411"}'
Invoke-RestMethod -Method Patch -Uri "http://localhost:8100/api/v1/tasks/$($task.id)" -Headers $h -ContentType 'application/json' `
  -Body (@{ status = "done"; version = $task.version } | ConvertTo-Json)
Invoke-RestMethod -Uri "http://localhost:8100/api/v1/tasks/$($task.id)/history" -Headers $h
```
