# AWS rehearsal of the us-east-1 cell in us-east-2 (2026-12-14)

Runbook section 2.2, decision CSP-D-109. Synthetic data only. The AWS project used for Phase 10 allows only
us-east-2, so this run proves the deployment, not residency.

## What was deployed

| Stack (us-east-2) | Template | Result |
| --- | --- | --- |
| `fake-csp-rehearsal-registry` | `csp-registry.yaml`, `CellRegion=us-east-1`, `RehearsalHostRegion=us-east-2` | `CREATE_COMPLETE`; ECR repository `fake-csp-us-east-1` (immutable tags, scan on push, KMS) |
| `fake-csp-rehearsal-cell-us-east-1` | `csp-cell.yaml` with `parameters/rehearsal-us-east-2.json` | `CREATE_COMPLETE`; 69 resources, no failed resource, no rollback |
| `fake-csp-rehearsal-build` | Rehearsal-only, outside the repository: source bucket and build role | `UPDATE_COMPLETE` |

* **Image:** built from the repository `Dockerfile` on a one-off EC2 instance that terminated itself
  (`python:3.12-slim` pulled from the ECR Public mirror of the official image). Pushed as
  `fake-csp-us-east-1@sha256:c00b7fa7…4b95d14`, 64 MB, and the stack pins it by digest. The project's CodeBuild
  quota is 0 for every build type, so CodeBuild could not be used.
* **Certificate:** a self-signed certificate imported into ACM, valid 30 days. No domain was used.
* **Load balancer:** accepts only the operator's address (`/32`) on 80 and 443, as the template's rehearsal rule
  requires.

## Checks

| Check | Result |
| --- | --- |
| `https://<LoadBalancerDns>/healthz` | 200: `env` staging, `database` mongodb ok, `crm` fake ok, version 0.10.0 |
| `/readyz` | 200 `ready`, cell `us-east-1`: database, worker_jobs, inbox_oldest_minutes, dead_work_items, dead_letters, outbox_failed and residency all ok |
| HTTP | 301 to HTTPS |
| Sign-in page | 200 (dev sign-in, synthetic `example.com` users) |
| Load balancer targets | 2 of 2 healthy; `HealthyHostCount` 2 every minute |
| ECS services | web 2/2, worker 1/1, MongoDB 1/1; every rollout `COMPLETED`; no stopped tasks |
| Logs (`/fake-csp/us-east-1/app`, KMS-encrypted) | web, worker and mongo streams; JSON request lines; `crm_sync_done` per object; `ops_metrics` every minute; no `ERROR` lines |
| Alarms | 11 created. All OK except `WebCpu` (insufficient data, no load). `NoHealthyTargets` started in ALARM because the metric had no data yet (missing data counts as breaching), then went OK when the first data arrived |
| Template rules | Accepted `RehearsalHostRegion=us-east-2` only with `EnvironmentName=staging` and a narrowed CIDR |

## What this does not prove

Residency between two regions, Atlas (PrivateLink, customer-managed key, backups, point-in-time restore),
Google sign-in, the real CRM over https, the uptime stack (it needs us-east-1), alarm emails (the topic points at
`alarms@example.com`), forced alarm drills, and load. Readiness report items 2 to 6 stay open for those parts.

## Cost and removal

About USD 5 a day while running (two NAT gateways, the load balancer, four Fargate tasks, WAF), paid from the
project's credits.

Removed the same day: the cell, registry and build stacks were deleted (the repository and bucket emptied
first), the imported certificate deleted, the Container Insights log group that ECS creates outside the stack
deleted, and the cell's KMS key scheduled for deletion on 2026-12-21 (kept by design, 7-day minimum). A sweep of
us-east-2 afterwards found no stacks, instances, NAT gateways, addresses, VPCs, load balancers, clusters,
repositories, buckets, certificates, log groups, web ACLs, secrets, namespaces or topics.
