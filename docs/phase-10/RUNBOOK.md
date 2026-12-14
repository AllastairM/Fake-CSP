# Operations runbook (guide Phase 10)

This runbook is for the release engineer and the on-call person. Do every step once per cell: us-east-1 first,
then eu-west-1. Never point a cell at the other region's database, secret or key.

**Status:** none of these steps has been run against a real AWS account or Atlas project. They are written
from the templates in `deploy/` and checked offline only (the release readiness report).

## 1. Release a version

1. Merge to `main` through a pull request with green CI: lint, tests, cfn-lint, dependency audit, and the
   real-MongoDB job.
2. Run the backup drill locally (`scripts/backup_drill.py`). Commit its evidence with the release notes.
3. Build the image from the merge commit and tag it with the version (`fake-csp:1.0.0`). Push it to **each
   region's** ECR repository. Tags are immutable, and ECR scans each image on push: stop if the scan reports
   critical findings.
4. Update the stack (section 2.3) with the new `ImageUri`, in staging first and then production. ECS rolls
   the tasks. The circuit breaker rolls back if new tasks fail their health checks.
5. Watch the cell's alarms and `/readyz` for 30 minutes. Then repeat for the other cell.

**Rollback:** update the stack with the previous `ImageUri`. Database changes are additive only (new
collections and indexes), so the previous version runs on the newer data.

## 2. Create a cell

1. **Atlas** (`deploy/atlas/README.md`): create the project and the cluster from `cluster-<region>.json`.
   Apply `backup-policy-<region>.json`. Create database users: the app with `readWrite` on `csp`, and backup
   and restore with `backup` and `restore`. Turn on Atlas alerts to the on-call list.
2. **Registry:** deploy `csp-registry.yaml` in the region with `CellRegion=<region>`. Push the image.
3. **Cell stack:** deploy `csp-cell.yaml` in the region with `parameters/<region>.json`. Replace every
   `REPLACE_` value first, and pass the Atlas PrivateLink and encryption values. The stack refuses any other
   region.
4. **Encryption at rest:** in Atlas, use the outputs `CellKeyArn` and `AtlasEncryptionRoleArn`.
5. **Secrets:** fill `fake-csp/<region>/app` in Secrets Manager. `SECRET_KEY` is generated. Set
   `MONGODB_URI` (the PrivateLink connection string), the CRM service key, assertion key and event secret
   (from the CRM team), and the Google client secret. The values never go into the repository, tickets or chat.
6. **DNS:** point the cell's host name at `LoadBalancerDns`.
7. **Uptime:** deploy `csp-uptime.yaml` once, in us-east-1, with both host names.
8. **Check:**
   * `https://<host>/healthz` answers 200, with `"database": {"kind": "mongodb"}`;
   * `/readyz` answers 200 once the worker has run;
   * Integration health shows a full sync with `other_region` counts for the other cell's records;
   * the residency job shows OK;
   * a test alarm reaches the on-call list.

### 2.2 Rehearse a cell in us-east-2 (staging only, CSP-D-109)

For an AWS account that cannot use the cell's region. Synthetic data only; nothing from a real CRM.

1. **Registry:** deploy `csp-registry.yaml` in us-east-2 with `CellRegion=<cell>` and
   `RehearsalHostRegion=us-east-2`. Build the image and push it there.
2. **Certificate:** import a self-signed certificate into ACM in us-east-2 (no domain is needed; browsers warn).
3. **Cell stack:** deploy `csp-cell.yaml` in us-east-2 with `parameters/rehearsal-us-east-2.json`, replacing
   every `REPLACE_` value. `RehearsalAllowedCidr` is your own address (`/32`): a rehearsal has dev sign-in.
   No secrets need filling, no Atlas and no uptime stack (that one needs us-east-1).
4. **Check:** `https://<LoadBalancerDns>/healthz` answers 200 with `"database": {"kind": "mongodb"}`, `/readyz`
   answers 200 once the worker has run, sign-in shows the synthetic users, and the app log group has web,
   worker and mongo streams.
5. **Remove it when done:** delete the cell stack, then empty the registry and delete its stack. The cell key is
   kept by design: schedule its deletion in KMS. The log groups are removed with the stack.

### 2.3 Update a cell

Update the stack with the same parameter file and the new `ImageUri`. Review the change set before you apply it:
it must show no replacement of `CellKey`, `AppSecrets`, `AppLogGroup` or the load balancer.

## 3. Rotate secrets

| Secret | How |
|---|---|
| `SECRET_KEY` | Put the new value in the secret, then restart the services. Everyone has to sign in again |
| `CRM_EVENT_SECRET` | Set the old value as `CRM_EVENT_SECRET_PREVIOUS`, the new one as `CRM_EVENT_SECRET`, and restart. Ask the CRM team to switch. Remove the previous value a day later |
| CRM service key and assertion key | Coordinate with the CRM team: they accept both during the change (INTEGRATION.md) |
| Atlas database password | Create the new password in Atlas, update `MONGODB_URI`, restart, then revoke the old one |

## 4. Restore from backup

### 4.1 Decide

Restore only for data loss or corruption: a bad deployment that wrote wrong data, or an operator error. For an
outage of the cluster itself, Atlas fails over within the replica set, so wait for it.

### 4.2 Restore a cell (target: serving again within 2 hours)

1. Declare the incident. Note the time of the last known good state (T).
2. In Atlas, restore to **a new cluster in the same region** from point in time T (continuous backup).
   Never restore into the other region.
3. Put the new cluster's PrivateLink connection string in `MONGODB_URI` in the cell's secret.
4. Restart the web and worker services (force a new deployment).
5. The worker runs a full sync and a reconcile from the CRM, which brings the CRM cache up to date.
   Integration health shows the run.
6. Check: `/readyz` passes; the residency job is OK; the dashboard and a few accounts match what users
   expect; the audit log continues from T.
7. Record the timings (incident start, restore started, serving again) in the incident report. Compare them
   with RTO 2 hours and RPO 1 hour.

### 4.3 Quarterly restore test

Every quarter, restore production's latest snapshot into a staging cluster in the same region, following 4.2
against staging. Record the timings in `docs/phase-10/evidence/`. Until the first of these is done, the
production RTO and RPO remain unverified.

## 5. Incident responses

| | Check | Usual cause, then fix |
|---|---|---|
| 5.1 Cell down | ECS service events; `/healthz`; Atlas status | Bad release, so roll back (section 1). Database unreachable, so check Atlas, PrivateLink and the secret |
| 5.2 Errors | `ErrorLogs` in CloudWatch Logs Insights, by `request_id` | Fix forward or roll back. Never paste log lines with ids into tickets outside the company |
| 5.3 Slow | Latency by path in the ALB logs; Atlas performance advisor | Missing index (add it in `db.INDEXES` and release); scale the web service |
| 5.4 Worker | Worker service events and logs | Restart the worker service. Jobs resume from their leases (INTEGRATION.md) |
| 5.5 Queues | Integration health: dead letters, failed write-backs, dead work items | Fix the cause, then use **Retry** on the page. CRM unavailable, so wait: the queues drain |
| 5.6 Residency | Integration health alert `residency`; `meta.residency_check` | A record from the other region was stored. Treat it as a privacy incident: find it from the check's findings, delete it from this cell, find how it arrived, and inform the data protection lead |

## 6. Drills before go-live (staging)

1. Stop the worker service. `WorkerDown` and the uptime alarm must fire within 10 minutes.
2. Set the web service to 0 tasks. `NoHealthyTargets` must fire within 3 minutes.
3. Send an event with a bad record id. A dead letter appears and `DeadLetters` fires.
4. Restore drill (4.3).
5. Check that alarm emails reach the on-call list for both cells.

Record each drill and its result in `docs/phase-10/evidence/`.
