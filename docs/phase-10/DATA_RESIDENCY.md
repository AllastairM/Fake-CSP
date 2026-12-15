# US and Ireland data residency (guide Phase 10; PRD 15.3; P1-AD-17)

## Design

Production runs **one regional cell per CRM data region**:

| Cell | AWS region | Serves accounts with `data_region` |
|---|---|---|
| US | us-east-1 (N. Virginia) | `us-east-1` |
| Ireland | eu-west-1 | `eu-west-1` |

A cell is a complete CSP: web and worker on ECS Fargate, its own MongoDB Atlas cluster, KMS key, secrets, logs,
alarms and container registry, all in its own region (`deploy/cloudformation/csp-cell.yaml`,
`deploy/atlas/`). Nothing replicates between cells. Users and configuration are the only global data
(P1-AD-17).

## What the application enforces

`CSP_CELL_REGION` tells a deployment which cell it is (`src/csp/residency.py`):

| Control | Where | What happens |
|---|---|---|
| Start-up check | `config.validate` | Production refuses to start without a cell region, with an unknown region, or when `AWS_REGION` (set by ECS) differs from the cell |
| Sync and reconcile | `integration/cache.upsert`, `residency.decide` | A CRM record is stored only if its account belongs to the cell. Records of other regions return `other_region` and are counted in the sync run, not stored; reconcile does not count them as drift. The cell keeps the ids of the other region's accounts (`residency_foreign_accounts`, id and region only, CSP-D-108), so a record whose account has simply not synced yet returns `account_unknown` instead, and reconcile **does** count it as drift: a failed account sync cannot hide its records |
| Accounts that move region | `integration/cache.upsert` | When the CRM moves an account to the other region, or a contact loses its last link to this region, the cached copy becomes a tombstone (no record content). The account's other cached CRM records become tombstones as they next sync. CSP-owned records of a moved account (health, tasks, plans) stay until handled, and the daily check reports them so operations can move or delete them |
| Contacts | `residency.decide` and `minimise` | A contact is stored in each region where it has an account, keeping only the links to that region's accounts |
| CRM events | `integration/receiver` | After the signature is verified, an event about another region is answered `200 {"ignored": "other_region"}` and never stored |
| CSP records | every service | Health, tasks, activities, playbooks, plans, surveys and intelligence are computed from the cell's own accounts and carry their `data_region` |
| Daily check | worker job `residency` | Scans every account-scoped collection for documents that are not the cell's: an account of another region, a record tied to an account the cell does not hold, a contact linked to one, or a CSP record whose `data_region` differs. A finding raises an integration alert, logs `ops_alert` (CloudWatch alarm) and fails `/readyz` |

Without a cell region (development and the demo), everything is stored and `data_region` is recorded only.
Fully anonymous survey responses carry no account and no region by design (CSP-D-093).

## Verified

`tests/test_residency.py` builds both cells from the fake CRM, which holds accounts in both regions:

* each cell holds only its own region's accounts and the records tied to them;
* together the two cells hold every account exactly once;
* health computed in a cell stays in the region;
* the check finds a planted record from the other region, and the worker raises the alert;
* events about the other region are dropped before storage, and bad signatures are refused first;
* configuration refuses a wrong or missing cell.

`tests/test_deploy_templates.py` checks the templates offline. The cell stack can only be deployed in the
region it names, its KMS key is single-region, no resource replicates, logs and secrets use the cell's key,
each Atlas cluster has one region, and its backups are never copied to another region.

## Not verified

* The stacks and Atlas clusters have not been deployed. Placement, PrivateLink and encryption at rest in each
  region need an AWS account and an Atlas project. Follow `RUNBOOK.md` section 2 and check each step.
* **Cross-region executive reporting.** A leader in one cell sees that cell's customers. The aggregate-only
  service for combined figures (SECURITY_AND_DATA_BOUNDARIES) is not built.
* **The real CRM's regional endpoints.** The contract has no region filter on sync, so each cell reads every
  record and discards other regions' records in memory before storing. Personal data from the other region is
  therefore processed in transit, though never stored. A region filter on the CRM sync API (a contract change)
  would remove that. This is an open item for the release decision.
  *V2 update:* resolved by CSP-D-125. With contract 1.4.0 each cell asks the sync API for its own region, so
  the other region's records no longer cross the wire; the in-memory discard stays as a safety net.
