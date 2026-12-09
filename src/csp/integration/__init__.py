"""CRM integration (guide Phase 3).

* `receiver`: verifies signed CRM change events and stores them in the durable `event_inbox`.
* `inbox`: processes inbox events with leases, retries and a dead letter.
* `sync`: checkpointed, resumable batch sync and reconciliation.
* `outbox`: the three CSP -> CRM write-backs, retried until they land or fail for good.
* `cache`: the CSP's versioned copy of CRM records (integration scope; never restricted classes).
* `worker`: the job scheduler that runs all of the above; state lives in MongoDB, so restarts resume.
* `status`: what the Integration health page shows.

All CRM access goes through `csp.crm_client`: APIs and webhooks only, never the CRM database.
"""
