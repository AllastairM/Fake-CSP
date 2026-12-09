# Phase 1: batch synchronization contract

| | |
|---|---|
| Endpoints | `GET /sync/{object}` and `GET /sync/{object}/ids` in [contracts/crm-api/openapi.yaml](../../contracts/crm-api/openapi.yaml) |
| Context | Always the CSP integration user ([CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 2.3) |
| PRD | 14.1 (batch APIs: initial sync, large loads, historical imports, incremental reconciliation, checkpointed and resumable jobs), 14.4 |
| Status | Draft for review |

## 1. Purpose

Events keep the CSP's cache current. Batch sync covers what events cannot:

| Job | When | What |
|---|---|---|
| **Initial load** | First connection, or after a cache reset | Every record of every synced object |
| **Incremental** | Every 15 minutes, and on demand from the admin page | Records changed since the last checkpoint |
| **Reconciliation** | Nightly at 02:00 in each region | Compares ids and versions with the CRM and repairs differences |
| **Historical import** | Once, during each ownership cutover | Imports CRM-owned history the CSP is taking over (see [OWNERSHIP_AND_MIGRATION_PLAN.md](OWNERSHIP_AND_MIGRATION_PLAN.md)) |

## 2. Synced objects

| Object | CRM collection | Cached in CSP | Restricted fields excluded by the CRM |
|---|---|---|---|
| `account` | `accounts` | `crm_accounts` | `phi_notes`; embedded `health` internals |
| `hierarchy_edge` | `hierarchy_edges`, `sponsor_site_links` | `crm_hierarchy` | — |
| `contact` | `contacts`, `account_contacts` | `crm_contacts` | — |
| `product` | `products` | `crm_products` | — |
| `contract` | `contracts` | `crm_contracts` | `document_ref` content |
| `subscription` | `subscriptions` | `crm_subscriptions` | — |
| `renewal` | `renewals` | `crm_renewals` | — |
| `arr_movement` | `arr_movements` | `crm_arr_movements` | — |
| `opportunity` | `opportunities` (Expansion with a `csql_id` only) | `crm_opportunities` | MEDDPIC evidence text |
| `usage_summary` | `accounts.usage` | `crm_usage` | — |
| `support_summary` | computed from `support_tickets` | `crm_support_summary` | `content`, `engineering_notes`, `contains_phi` tickets' details |
| `onboarding_project` | `onboarding_projects` | `crm_onboarding` | `handoff` free text |
| `user` | `users` | `crm_users` | `quota_usd`, HR fields |

Migration-only objects (read once at cutover, not kept in sync): `health_history`, `success_plan`, `risk_play`.

## 3. Request and response

```
GET /api/service/v1/sync/subscription?updated_since=2026-12-09T13:45:00Z&limit=200
GET /api/service/v1/sync/subscription?cursor=eyJ1IjoiMjAyNi0xMi0wOVQxMzo1MDoxMloiLCJpIjoic3ViXzAwMDQyIn0&limit=200
```

```json
{
  "object": "subscription",
  "items": [ { "id": "sub_00042", "version": 12, "updated_at": "2026-12-09T13:50:12Z", "deleted": false, "record": { } } ],
  "next_cursor": "eyJ1Ijoi...",
  "high_watermark": "2026-12-09T14:00:00Z",
  "snapshot_at": "2026-12-09T14:00:03Z"
}
```

| Rule | Detail |
|---|---|
| Order | Ascending `(updated_at, id)`. The cursor encodes the last pair, so paging is stable while records keep changing |
| `updated_since` | Inclusive. Omit for a full load. Only on the first page; later pages use `cursor` |
| `high_watermark` | The CRM's commit time up to which this run is complete: `snapshot_at` minus 5 seconds, so a transaction still committing is not skipped. Returned on the last page |
| Tombstones | Deleted or archived records come back as `{ "id", "version", "updated_at", "deleted": true }` with no `record`. The CRM keeps tombstones for at least 30 days |
| `record` | Same shape as the single-record endpoint for that object (see OpenAPI) |
| Page size | 1–500, default 200 |
| Errors | 410 when a cursor is older than 24 hours; the job restarts from its last checkpoint. 429 backs off per `Retry-After` |

`GET /sync/{object}/ids` returns every `(id, version)` pair for the object, paged the same way, for reconciliation.

## 4. Checkpoints and resumability

The CSP stores one document per object in `sync_checkpoints`:

| Field | Meaning |
|---|---|
| `object` | Object name |
| `watermark` | `high_watermark` of the last completed run |
| `run_id` | Current or last run |
| `cursor` | Cursor of the last page fully written. Null between runs |
| `status` | `idle`, `running`, `failed` |
| `lease_owner`, `lease_expires_at` | Which worker holds the run; leases last 2 minutes and are renewed each page |
| `pages`, `records`, `errors` | Counters for the current run |

A run:

1. Takes the lease (a conditional update, so two workers cannot run the same object).
2. Requests the first page with `updated_since = watermark - 60 seconds` (overlap absorbs small clock differences; duplicates are harmless because writes compare versions).
3. For each page: upserts each record **only if its `version` is newer** than the cached one; applies tombstones; then saves `cursor` and counters. Records and checkpoint are written in one transaction where the database supports it (Atlas); on mongomock the version check alone keeps replays harmless.
4. On the last page, saves `watermark = high_watermark`, clears `cursor`, sets `idle`.
5. A crashed run leaves `running` with an expired lease. The next worker takes over from `cursor`. If the CRM answers 410 for that cursor, it restarts from `watermark`.

Every run is recorded in `sync_runs` (object, kind, start, end, records, errors, outcome) for the integration health page.

**Failed records:** a record that fails validation against the contract is not dropped. It goes to `sync_errors` with the object, id, version, error and attempt count (never the record body if it fails the restricted-field check). The run continues. The admin page lists open errors; each can be retried.

## 5. Reconciliation

Nightly, per object:

1. Page through `GET /sync/{object}/ids` and compare with the cache.
2. **Missing in CSP or older version:** fetch through `GET /sync/{object}?ids=...` (up to 100 ids per call) and upsert.
3. **In CSP but not in CRM:** mark deleted.
4. Record counts (`checked`, `fetched`, `deleted`, `errors`) in `sync_runs`. More than 1% repaired for an object raises an integration-health alert, because it means events are being lost.

## 6. Freshness

| Data | Freshness limit before an interactive read refreshes from the CRM |
|---|---|
| Account, contacts, hierarchy | 15 minutes |
| Subscriptions, contracts, renewals, ARR movements | 1 hour |
| Usage and support summaries | 24 hours (sources update daily) |
| Access grant | 15 minutes; expired immediately by `user.updated`, `access.changed`, `account.owners_changed` and `account.hierarchy_changed` events |

Every CSP screen showing CRM data shows its `synced_at` time and source (PRD 6: "Display data freshness and source").

## 7. Volume assumptions

Seed scale today: about 205 accounts, 736 contacts, 271 subscriptions. A full load is a few dozen pages. The design is sized for 50,000 accounts and 1 million subscriptions without change: keyset paging and indexed `(updated_at, _id)` keep each page constant-cost. Larger volumes would need parallel runs per region, which the lease model already allows.

## 8. CRM-side dependencies

Same as [CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 7, items C4 (`updated_at` and `version`), C5 (tombstones) and C6 (endpoints), plus:

| # | Change in Fake-CRM |
|---|---|
| B1 | `GET /sync/{object}` and `/ids` for the objects in section 2 |
| B2 | Cursor encoding with a 24-hour expiry |
| B3 | Server-side support summary per account (also needed by the read API) |
