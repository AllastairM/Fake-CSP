# Monitoring and alerting (guide Phase 10; PRD 15.4)

Each cell watches itself, and a small us-east-1 stack watches both cells from outside. All alarms notify the
cell's SNS topic. Subscribe an on-call list to it, not a person.

## Signals the application gives

| Signal | What it says | Used by |
|---|---|---|
| `GET /healthz` | The process is up and the database answers | Load balancer target health; container health check |
| `GET /readyz` | Ready to serve **and** process: database, every worker job succeeded within 3 of its intervals (at least 5 minutes; a job that runs but fails every time counts as stale), no dead work items, dead letters or failed write-backs, CRM events waiting under 30 minutes, residency check passing. 503 otherwise. Check names and pass or fail only | Route 53 uptime checks (`csp-uptime.yaml`) |
| `ops_metrics` log line, every minute | `inbox_backlog`, `inbox_oldest_minutes`, `dead_letters`, `outbox_failed`, `work_queued`, `dead_work_items`, `open_alerts`, `survey_bounces_24h`, `region`. Counts only | CloudWatch metric filters |
| `ops_alert` log line (ERROR) | An operational alert was raised (residency finding, reconcile drift) | Metric filter and alarm |
| Integration health page | Jobs, queues, dead letters, alerts, cache counts | CS Ops, daily |

The load balancer uses `/healthz`, not `/readyz`. Otherwise a stopped worker would make ECS replace healthy web
tasks.

## Alarms

| Alarm | Fires when | First response (RUNBOOK.md section 5) |
|---|---|---|
| NoHealthyTargets | No web task passes `/healthz` for 3 minutes | 5.1 Cell down |
| ServerErrors | More than 10 HTTP 5xx in 5 minutes | 5.2 Errors |
| Latency | p95 response above 1.5 s for 15 minutes | 5.3 Slow |
| WorkerDown | No `ops_metrics` line for 10 minutes | 5.4 Worker |
| DeadWork | Any dead work item (playbook step, automation, survey email) | 5.5 Queues |
| InboxAge | CRM events waiting more than 30 minutes | 5.5 Queues |
| DeadLetters | Any CRM event failed for good | 5.5 Queues |
| OutboxFailed | Any CRM write-back failed for good | 5.5 Queues |
| OpsAlert | Residency finding or reconcile drift | 5.6 Residency |
| ErrorLogs | More than 20 ERROR lines in 5 minutes | 5.2 Errors |
| WebCpu | Web CPU above 85% for 15 minutes after scaling | 5.3 Slow |
| UsCellDown / EuCellDown | A cell's `/readyz` fails from Route 53 for 3 minutes | 5.1 Cell down |

WAF metrics, ECS Container Insights and Atlas's own alerts (replication lag, disk, backup failures) complete
the picture. Atlas alerts go to the same on-call list (RUNBOOK.md section 2).

## Verified

`tests/test_monitoring.py`:
* `/readyz` fails until the worker has run, then passes;
* stale jobs, dead work, old events and a failed residency check each fail it;
* the metrics line holds counts only;
* alerts are raised once per kind.

`tests/test_deploy_templates.py` checks that every alarm exists, notifies the topic, and that metric filters
read fields the app actually logs.

## Not verified

The alarms have not fired in AWS. Before go-live, run the drills in RUNBOOK.md section 6 in staging: stop the
worker, kill the web tasks, and plant a dead letter. Confirm each alarm reaches the on-call list.
