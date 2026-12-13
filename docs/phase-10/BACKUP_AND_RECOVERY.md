# Backup, restore and recovery objectives (guide Phase 10; PRD 15.4; P1-AD-19)

## Objectives

| Objective | Target | How production meets it |
|---|---|---|
| Availability | 24/7 | Two or more web tasks in two availability zones, ECS circuit-breaker rollback, a three-node Atlas replica set per cell, uptime checks and alarms (MONITORING.md) |
| Backups | Daily at least | Atlas Cloud Backup: snapshots every 6 hours (kept 2 days), daily (35 days), weekly (8 weeks), monthly (12 months), plus continuous backup |
| **RPO** (data that may be lost) | **1 hour** | Continuous backup with point-in-time restore (7-day window). Restore to a minute before the incident |
| **RTO** (time to serve again) | **2 hours** | Restore into a new cluster in the same region, point the cell's secret at it, restart the tasks. Runbook section 4 |
| Restore tests | Quarterly | The local drill below for every release, and a staging restore from Atlas every quarter (runbook section 4.3) |

Backups stay in their region: the backup policy has no copy to another region (`deploy/atlas`). The CRM stays
the system of record for CRM data. After a restore, a full sync and a reconcile bring the cache up to date
(INTEGRATION.md). What only the CSP holds (health history, tasks, playbooks, plans, surveys, saved views,
audit log) depends on the backup.

## The drill (`scripts/backup_drill.py`)

The drill runs against a real MongoDB server with the MongoDB Database Tools:

1. It builds a drill database from synthetic data only: the seed, a sync from the fake CRM, synthetic CS
   notes, 50 synthetic copies of every account (about 2,000 accounts with their records, a year of health
   history, activities and tasks), and a shared default view.
2. It fingerprints every collection (count and a SHA-256 of every document in `_id` order) and every index.
3. It backs up with `mongodump --gzip`, drops the database (the disaster), then restores with
   `mongorestore --drop`.
4. It compares the fingerprints and indexes. It then serves the dashboard, a report, the customer list,
   health and revenue pages from the restored database through the app, and checks that the saved default view
   still applies. Finally it runs the residency and readiness checks.
5. It writes `docs/phase-10/evidence/backup-drill-<date>.json` and `.md` with the timings and the comparison
   against the RTO.

```powershell
.venv\Scripts\python scripts\backup_drill.py --uri mongodb://localhost:27017 --factor 50
```

The drill passes only if every collection and index matches, every page answers 200, the default view applies,
and restore plus verification fit within the RTO.

## Results

**Passed on 2026-12-13** against a local MongoDB 8.0.23 with Database Tools 100.20.1
([evidence](evidence/backup-drill-2026-12-13.md), [JSON](evidence/backup-drill-2026-12-13.json)).

| Measure | Result |
|---|---|
| Volume | 82 collections, 57,827 documents; 19.0 MB of data, a 1.0 MB gzip archive |
| Backup (mongodump) | 0.34 s |
| Restore (mongorestore) | 2.9 s |
| Verification | 4.08 s |
| Recovery total (restore + verify) | 6.98 s, within the 2-hour RTO |
| Collections matching after restore | 82 of 82 (counts and content hashes) |
| Indexes | All restored |
| Pages from the restored database | `/`, `/reports/portfolio`, `/accounts`, `/health`, `/revenue`: all 200 |
| Saved default view | Still applied |

An earlier run the same day, while the disk was busy with another copy, also passed (recovery 14.57 s). The
evidence files keep the later run.

## Not verified

* **An Atlas restore.** The drill uses mongodump on a single local server. It shows that the CSP's data and
  indexes survive a dump and restore, and that the app runs on the result. It does not measure Atlas
  point-in-time restore, so the production RPO and RTO stay unverified until the first quarterly staging
  restore (runbook 4.3) is timed and recorded.
* **Restore at production volume.** The drill projects restore time by data size from its own throughput.
  That is an estimate. At the measured rate it projects 2.7 minutes for 1 GB, 27 minutes for 10 GB and
  136 minutes for 50 GB, so a mongorestore of a cell larger than about 44 GB would miss the 2-hour RTO. Production
  restores from Atlas snapshots rather than mongorestore, which is why the staging restore must be timed at
  realistic volume.
