# Backup and restore drill, 2026-12-13

**Result: PASSED** (synthetic data, local MongoDB 8.0.23)

| Measure | Value |
|---|---|
| Collections / documents | 82 / 57,827 |
| Data size / gzip archive | 19.0 MB / 1.0 MB |
| Backup (mongodump) | 0.34 s |
| Restore (mongorestore) | 2.9 s |
| Verification | 4.08 s |
| Recovery total (restore + verify) | 6.98 s |
| RTO 2 h met locally | yes |
| Collections matching after restore | 82 of 82 |
| Indexes restored | yes |
| Pages served from the restored database | `/` 200, `/reports/portfolio` 200, `/accounts` 200, `/health` 200, `/revenue` 200 |
| Default saved view still applied | yes |

Projected restore minutes at 1 / 10 / 50 GB at this throughput: 2.7 / 27.3 / 136.4.

Measured on a local single-node server with mongodump/mongorestore. Production uses Atlas continuous backup and point-in-time restore in each region; its restore time and RPO are not measured here and remain unverified.
