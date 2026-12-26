# V2 Phase 10 rehearsal of the us-east-1 cell in us-east-2 (2026-12-26)

Gate item of V2 Phase 10 (CSP-D-175), deployed as in runbook section 2.2, CSP-D-109 and the Phase 9 rehearsal of
2026-12-24. Synthetic data only. The AWS project allows only us-east-2, so this run proves the deployment and the
Phase 10 workflows on the CSP side, not residency, and not the real CRM (a rehearsal runs with the fake CRM client).

## What was deployed

| Stack (us-east-2) | Template | Result |
| --- | --- | --- |
| `fake-csp-rehearsal-registry` | `csp-registry.yaml`, `CellRegion=us-east-1`, `RehearsalHostRegion=us-east-2` | `CREATE_COMPLETE`; ECR repository `fake-csp-us-east-1` |
| `fake-csp-rehearsal-cell-us-east-1` | `csp-cell.yaml` with the values of `parameters/rehearsal-us-east-2.json` (`EnvironmentName=staging`, the operator's `/32`) | `CREATE_COMPLETE`; no failed resource, no rollback |
| `fake-csp-rehearsal-build`, `fake-csp-rehearsal-image` | Rehearsal-only, outside the repository: the build instance's role and the one-off build instance | `CREATE_COMPLETE` |

* **Build:** `main` at 93842e2 (Fake-CSP PR #53 and Fake-CRM PR #25 merged), the Phase 10 build. The templates are
  unchanged since Phase 9.
* **Image:** built from the repository `Dockerfile` on a one-off EC2 instance that terminated itself (base image from
  the ECR Public mirror of the official Python image). Pushed as `fake-csp-us-east-1:v2-phase10`,
  `sha256:245d1177…4c9a3b`, 83 MB; the web and worker task definitions pin it by digest.
* **Certificate:** a self-signed certificate imported into ACM, valid 30 days. No domain was used. The key went to
  ACM through the private source bucket and was deleted from it straight after the import.
* **Load balancer:** accepts only the operator's address (`/32`) on 80 and 443.
* **Credentials.** CloudFormation still refuses the `aws login` session for the resources it creates: a probe stack
  holding one log group failed with "The security token included in the request is invalid" and was deleted. As on
  2026-12-24, the stacks were created with a rehearsal-only CloudFormation service role (`fake-csp-rehearsal-cfn`,
  AdministratorAccess, trusted by CloudFormation in this account only), approved by the project owner for this
  rehearsal, with the templates passed inline. EC2 API calls from the session still fail (`AuthFailure`). The role
  was deleted with the rest.

## Checks

| Check | Result |
| --- | --- |
| `https://<LoadBalancerDns>/healthz` | 200: `env` staging, `database` mongodb ok, `crm` fake ok, version 0.10.0, 2 tenants |
| `/readyz` | 200 `ready` at the first check, cell `us-east-1`, every check ok (database, worker jobs, inbox, dead work items, dead letters, failed outbox, residency) |
| HTTP | 301 to HTTPS |
| Sign-in page | 200 (dev sign-in, synthetic `example.com` users) |
| ECS services | web 2/2, worker 1/1, MongoDB 1/1; every rollout `COMPLETED`; no stopped task |
| Logs (`/fake-csp/us-east-1/app`) | No `job_failed` and no `Traceback`; `crm_sync_done` per object; `ops_metrics` every minute; MongoDB created `survey_projection_state` and its indexes (migration step 11) in the tenant database |
| Alarms | 13: 12 OK, 1 insufficient data (the scale-in alarm, no load) |

Both first-start findings of 2026-12-24 are gone: no web task stopped while the two seeded the empty database
together, and `/readyz` was ready at once instead of after 15 minutes. That is the first deployed evidence for
CSP-D-187 (PR #52).

## Workflows (Playwright against the rehearsal)

`CSP_E2E=1 CSP_E2E_BASE_URL=https://<LoadBalancerDns> pytest tests/e2e`: **16 passed, 1 skipped**, signed in through
the rehearsal's dev sign-in.

| Workflow | Signed in as | Result |
| --- | --- | --- |
| Phase 10: a contact answers a one-contact link (the form shows the notice not to include health information), the projection and delivery jobs run, and the survey page's "Results in the CRM" card shows the result sent, with no failure | CS Leader (Elena Petrova); the respondent in a separate browser with no sign-in | Passed |
| Phase 10: a CSM sees the CRM status but has no Retry, and Integration health answers 403 | CSM (Sam Patel) | Passed |
| Phase 10: the result on the real Fake-CRM pages, read-only, with the contact for a VP of CX and without it for a CSM | — | Skipped: runs only against local servers (below) |
| Phase 9: automation from a template; automation with a schedule and an "otherwise" branch; playbook duplicate, test, publish, launch, unpublish | CS Leader, CS Manager (Erik Lund), CS Ops (Tessa Wright) | Passed ×9 |
| Phase 9: survey pause and resume | CSM and the three above | Passed ×4 |
| Phase 9: a CSM cannot open automation editing | CSM | Passed |

The cross-app test needs the real Fake-CRM, which a rehearsal does not run. It passed locally the same day, with both
apps started as real servers (`crm_pair`: Fake-CRM with its synthetic seed, and a CSP in `CRM_MODE=http` with a
service key and signing key generated for the run): the answer reached the CRM over contract 1.5.0, the account's
Surveys tab showed it with the contact to Elena Petrova (VP of CX) and without the contact to Sam Patel (CSM), the tab
had no form or control, and `DELETE /api/v1/accounts/{id}/survey-results` answered 403.

## What this does not prove

Residency between two regions, Atlas, Google sign-in, the real CRM over https (including the CRM side of Phase 10 in a
deployed environment), the uptime stack, alarm emails and load, as on 2026-12-14 and 2026-12-24. A failed delivery
and its Retry were not forced against the rehearsal; in-process tests cover them. Invitation emails were not sent
(the rehearsal's email sender is the outbox), so the notice was checked on the survey form only; in-process tests
cover the email text.

## Cost and removal

About USD 5 a day while running (two NAT gateways, the load balancer, four Fargate tasks, WAF); the cell ran for
under 30 minutes.

Removed the same day: the cell, image, registry and build stacks were deleted (the repository emptied first), the
source bucket emptied and deleted, the imported certificate deleted, the Container Insights log group that ECS
creates outside the stack deleted, the CloudFormation service role deleted, and the cell's KMS key
(`eb3edc8c-…aceda`) scheduled for deletion on 2027-01-02, the shortest window KMS allows. A final inventory of
us-east-2 found no stack, load balancer, NAT gateway, ECS cluster or active task definition, repository, bucket,
certificate, log group, web ACL, secret, namespace, alarm, topic or role. The tagging index still listed some deleted
resources by tag; it catches up on its own.
