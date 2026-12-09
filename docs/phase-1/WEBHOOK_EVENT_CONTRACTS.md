# Phase 1: webhook event contracts (CRM → CSP)

| | |
|---|---|
| Machine-readable contract | [contracts/events/crm-change-event.schema.json](../../contracts/events/crm-change-event.schema.json) (JSON Schema 2020-12) |
| Sender | Fake-CRM (guide Phase 3, CRM-side items 7 and 8) |
| Receiver | Fake-CSP `POST /integrations/crm/events` (guide Phase 3, CSP side) |
| PRD | 14.1 (webhooks), 14.3 (signing, replay protection, per-integration secrets), 14.4 (duplicates, ordering, no silent drops) |
| Status | Draft for review |

## 1. Principles

1. **Reference, not record.** An event says *what* changed (object, id, account, version, field names). It never carries field values. The CSP re-reads the record through the API as the integration user. No restricted data travels in an event, and the CSP always ends up with the CRM's current state.
2. **At-least-once delivery.** The CRM may send an event more than once and out of order. The CSP must cope with both.
3. **Nothing is lost silently.** Every event is either processed, ignored for a recorded reason, or dead-lettered and visible to an administrator.

## 2. Envelope

```json
{
  "id": "evt_01JF3Q8T6M2Y9W4K7B5N1C0D2E",
  "type": "subscription.updated",
  "occurred_at": "2026-12-09T14:05:00Z",
  "source": "fake-crm",
  "schema_version": "1.0",
  "record": {
    "object": "subscription",
    "id": "sub_00042",
    "account_id": "acc_00007",
    "version": 12
  },
  "changed_fields": ["quantity", "arr_usd"],
  "data_region": "us-east-1",
  "synthetic": true
}
```

| Field | Rule |
|---|---|
| `id` | Unique per event, `evt_` + 26-character ULID. The CSP's idempotency key |
| `type` | One of the types in section 4 |
| `occurred_at` | When the change was committed in the CRM |
| `schema_version` | `1.0`. The CSP rejects unknown major versions with 422 |
| `record.version` | The record's `version` after the change. Used for ordering |
| `changed_fields` | Field **names** only. May be omitted |
| `data_region` | The account's data region, so a regional deployment can route without a lookup |

## 3. Delivery and signing

**Request:** `POST {CSP_BASE_URL}/integrations/crm/events`, `Content-Type: application/json`, body ≤ 64 KB.

| Header | Value |
|---|---|
| `X-CRM-Event-Id` | Same as the body's `id` |
| `X-CRM-Timestamp` | Unix seconds when this delivery attempt was signed |
| `X-CRM-Signature` | `v1=` + hex HMAC-SHA256 of `"{timestamp}.{raw body}"` using the CSP integration's event secret. During secret rotation the CRM sends two values separated by a comma |

**CSP checks, in order (any failure is answered without processing):**

| Check | Response on failure |
|---|---|
| Body is ≤ 64 KB and valid JSON | 400 |
| Timestamp within 5 minutes of the CSP's clock | 401 |
| Signature matches, using constant-time comparison (`hmac.compare_digest`), against the current or previous secret | 401 |
| Header event id equals body `id` | 400 |
| Body validates against the schema | 422; stored as `rejected` with the reason |
| Event id already in `event_inbox` | 200 with `{"duplicate": true}` and no new work |

**Acceptance:** the CSP inserts the event into `event_inbox` (unique index on `event_id`) and answers **202** only after that write succeeds. Processing happens later in the worker. The CSP never does slow work inside the request.

**Secrets:** one event secret per integration, distinct from the service key and the assertion key. Kept in the host's secret store. Rotation: add the new secret, the CRM signs with both, remove the old one.

**Retries (CRM side):** any non-2xx response or a timeout after 10 seconds is retried with backoff: 1 minute, 5 minutes, 15 minutes, 1 hour, 6 hours, then every 6 hours until 72 hours after the first attempt. After that the event is dead-lettered in the CRM's `sync_events` ledger, where an administrator can replay it. Each retry is re-signed with a fresh timestamp.

**Replay window:** the CSP keeps processed event ids for 7 days, longer than the CRM's 72-hour retry period, so a late retry is still recognised as a duplicate.

## 4. Event types

| Type | Object | Raised when | CSP reaction |
|---|---|---|---|
| `account.created` | account | A new account is created | Fetch; add to cache if it is in scope (OI-05) |
| `account.updated` | account | Any CRM-owned account field changes | Fetch; refresh cache; raise "account synchronized" trigger (PRD 11.1) |
| `account.archived` | account | Account archived or deleted | Mark the cache entry deleted; keep CSP records, read-only |
| `account.hierarchy_changed` | account | Parent/child or sponsor/site link added, ended or changed | Fetch hierarchy for both accounts; refresh access grants for affected users |
| `account.owners_changed` | account | `owner_id`, `ae_id`, `sdr_id` or `onboarding_owner_id` changes (not `csm_id`, which the CSP owns) | Fetch; mark affected users' access grants stale |
| `contact.created` / `contact.updated` / `contact.archived` | contact | Contact or its account link changes | Fetch; refresh cache |
| `product.updated` | product | Catalogue entry changes | Fetch product |
| `contract.updated` | contract | Contract created or changed | Fetch |
| `subscription.updated` | subscription | Subscription created, changed or ended | Fetch; raise "product or subscription change" trigger |
| `renewal.updated` | renewal | Commercial renewal changes, including outcome | Fetch; link to the renewal assessment; raise "renewal approaching" re-evaluation |
| `arr_movement.created` | arr_movement | New ARR movement | Fetch; mark revenue snapshots for that period for recalculation (open periods only) |
| `opportunity.updated` | opportunity | An Expansion opportunity linked to a CSP CSQL changes stage or closes | Fetch; update CSQL status (PRD 9.7) |
| `usage.updated` | usage_summary | The account's usage summary is refreshed | Fetch; raise "product usage decline" evaluation |
| `support_summary.updated` | support_summary | Ticket counts, severity or escalations change | Fetch the summary (never ticket content); raise "support escalation" trigger |
| `onboarding.updated` | onboarding_project | Onboarding status or milestone changes | Fetch status and dates |
| `user.updated` | user | CRM user created, deactivated, or role or manager changed | Re-match the CSP user; expire their access grant |
| `access.changed` | user | Anything that changes a user's visible accounts or field classes and is not covered above | Expire that user's access grant |

The CRM sends `opportunity.updated` only for Expansion opportunities that carry a `csql_id`, to keep sales pipeline traffic out of the CSP.

## 5. Processing rules (CSP side)

1. The worker claims inbox events in `occurred_at` order per record, with a lease.
2. It fetches the record by id as the integration user.
3. **Ordering:** if the fetched `version` is lower than or equal to the cached `version`, the event is marked `ignored_stale`. Because the CSP always re-reads current state, an old event arriving late cannot roll data back.
4. **Missing record:** a 404 on fetch means archived, deleted or out of the integration user's scope. The cache entry is marked deleted and the event is `processed`.
5. **Errors:** a 5xx or timeout from the CRM puts the event back with the standard job backoff ([SECURITY_AND_DATA_BOUNDARIES.md](SECURITY_AND_DATA_BOUNDARIES.md) section 7: 30 seconds doubling, capped at 1 hour; up to 10 attempts for events). After that it is `dead_letter`, visible on the CSP's integration health page, and can be retried by an administrator. Retries are audited.
6. **Triggers** (PRD 11.1) fire after the cache is updated, once per event id, recorded in `automation_runs` with the event id as the dedupe key.
7. **Lost events:** reconciliation ([BATCH_SYNC_CONTRACT.md](BATCH_SYNC_CONTRACT.md) section 5) repairs anything a lost event missed.

## 6. Event states in `event_inbox`

`received` → `processing` → `processed` | `ignored_stale` | `ignored_out_of_scope` | `retry_wait` → … → `dead_letter`. Rejected deliveries are stored as `rejected` with the reason and **no** body beyond the envelope fields.

## 7. Events the CSP sends

None. CSP → CRM changes are REST calls ([CRM_API_CONTRACT.md](CRM_API_CONTRACT.md) section 5) so they get a synchronous answer, idempotency and version checks. If a later phase needs CSP → CRM notifications, they need a new approved contract (PRD 14.2).

## 8. CRM-side dependencies

| # | Change in Fake-CRM |
|---|---|
| E1 | Outbound event sender with a durable ledger (extend `sync_events` with direction `outbound`) |
| E2 | Emit events from the services that change each object, after the database commit |
| E3 | Per-integration event secret with two-secret rotation |
| E4 | Retry schedule, dead-letter and admin replay for outbound events (the CRM already has replay for inbound) |
| E5 | `version` on every record the events reference (same as API dependency C4) |
