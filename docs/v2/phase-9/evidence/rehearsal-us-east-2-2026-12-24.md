# V2 Phase 9 rehearsal of the us-east-1 cell in us-east-2 (2026-12-24)

Gate item of V2 Phase 9 (CSP-D-175), deployed as in runbook section 2.2 and CSP-D-109. Synthetic data only. The AWS
project allows only us-east-2, so this run proves the deployment and the Phase 9 workflows, not residency.

## What was deployed

| Stack (us-east-2) | Template | Result |
| --- | --- | --- |
| `fake-csp-rehearsal-registry` | `csp-registry.yaml`, `CellRegion=us-east-1`, `RehearsalHostRegion=us-east-2` | `CREATE_COMPLETE`; ECR repository `fake-csp-us-east-1` |
| `fake-csp-rehearsal-cell-us-east-1` | `csp-cell.yaml` with the values of `parameters/rehearsal-us-east-2.json` (`EnvironmentName=staging`, the operator's `/32`) | `CREATE_COMPLETE`; 69 resources, no failed resource, no rollback |
| `fake-csp-rehearsal-build`, `fake-csp-rehearsal-image` | Rehearsal-only, outside the repository: the build instance's role and the one-off build instance | `CREATE_COMPLETE` |

* **Build:** `main` at ce0eeb1 (PR #49 merged), the Phase 9 build.
* **Image:** built from the repository `Dockerfile` on a one-off EC2 instance that terminated itself (base image from
  the ECR Public mirror of the official Python image). Pushed as
  `fake-csp-us-east-1@sha256:2e27fdd2…6315df777`, 83 MB; the web and worker task definitions pin it by digest.
* **Certificate:** a self-signed certificate imported into ACM, valid 30 days. No domain was used.
* **Load balancer:** accepts only the operator's address (`/32`) on 80 and 443.
* **Credentials (new since 2026-12-14).** CloudFormation refused the `aws login` session for every resource it
  created ("The security token included in the request is invalid") and for templates read from S3, although the
  same session worked for direct API calls. The stacks were therefore created with a rehearsal-only CloudFormation
  service role (`fake-csp-rehearsal-cfn`, trusted by CloudFormation in this account only, approved by the project
  owner for this rehearsal) and the templates passed inline. EC2 API calls from the session failed the same way, so
  the build instance was launched through a stack as well. The role was deleted with the rest.

## Checks

| Check | Result |
| --- | --- |
| `https://<LoadBalancerDns>/healthz` | 200: `env` staging, `database` mongodb ok, `crm` fake ok, version 0.10.0, 2 tenants |
| `/readyz` | 503 for the first 15 minutes (`worker_jobs`: the first `revenue` run failed, see below), then 200 `ready`, cell `us-east-1`, every check ok |
| HTTP | 301 to HTTPS |
| Sign-in page | 200 (dev sign-in, synthetic `example.com` users) |
| ECS services | web 2/2, worker 1/1, MongoDB 1/1; every rollout `COMPLETED`. One web task stopped at first start (below) and was replaced |
| Logs (`/fake-csp/us-east-1/app`) | JSON request lines; `crm_sync_done` per object; `ops_metrics` every minute with no backlog, dead letters, failed outbox or open alerts |
| Alarms | 13: 12 OK, 1 insufficient data (the scale-in alarm, no load) |

## Phase 9 workflows (Playwright against the rehearsal)

`CSP_E2E=1 CSP_E2E_BASE_URL=https://<LoadBalancerDns> pytest tests/e2e`: **14 passed**, signed in through the
rehearsal's dev sign-in as each role.

| Workflow | Signed in as | Result |
| --- | --- | --- |
| Automation from a template: test run, activate, archive | CS Leader (Elena Petrova), CS Manager (Erik Lund), CS Ops (Tessa Wright) | Passed ×3 |
| Automation with a schedule and an "otherwise" branch, built in the editor | the same three | Passed ×3 |
| Playbook: duplicate, test launch, publish, launch, unpublish | the same three | Passed ×3 |
| Survey pause and resume | CSM (Sam Patel) and the three above | Passed ×4 |
| A CSM cannot open automation editing | CSM | Passed |

The first full run passed 11: the schedule test reused a fixed automation name, which the earlier run on the same
database already held, and the editor refused it ("Another automation already has this name."). That is the
uniqueness rule working; the test now adds a random suffix to the name and the next full run passed 14 of 14.

## Findings at first start

Neither concerns a Phase 9 workflow; both cleared without intervention.

1. **Two web tasks seeding at once.** Both web tasks started together on an empty database and both ran the seed.
   The second failed to create the default health model ("A health model with that name already exists.", the unique
   name index), exited, and ECS replaced it; the replacement started normally. `health_models.ensure_default` checks
   then creates without a guard against a concurrent start.
2. **First `revenue` job failed.** The worker's first run raised `Invalid` (the log keeps only the exception class).
   It succeeded on its retry 15 minutes later, and `/readyz` reported `worker_jobs` not ready until then.

## What this does not prove

Residency between two regions, Atlas, Google sign-in, the real CRM over https, the uptime stack, alarm emails and
load, as on 2026-12-14. The JSON API and the removal of the sales role were not exercised against the rehearsal;
their in-process tests cover them.

## Cost and removal

About USD 5 a day while running (two NAT gateways, the load balancer, four Fargate tasks, WAF); the cell ran for
under an hour, paid from the project's credits.

Removed the same day: the cell, image, registry and build stacks were deleted (the repository emptied first), the
source bucket emptied and deleted, the imported certificate deleted, the Container Insights log group that ECS
creates outside the stack deleted, the CloudFormation service role deleted, and the cell's KMS key scheduled for
deletion on 2026-12-31 (kept by the stack by design, 7-day minimum). A sweep of us-east-2 afterwards found no
stacks, load balancers, target groups, clusters, task definitions, repositories, buckets, certificates, log groups,
web ACLs, secrets, namespaces, topics, alarms, NAT gateways, instance profiles or rehearsal roles. The session could
not list VPCs, addresses or instances (EC2 refused its credentials, as above); the deleted stacks' records show the
VPC, both NAT gateways and their addresses, and the build instance as `DELETE_COMPLETE`.
