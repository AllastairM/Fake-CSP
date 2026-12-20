# Performance (guide Phase 10)

## Budgets

| What | Budget on a real MongoDB | Ceiling on the in-memory mock |
|---|---|---|
| Dashboard, and each report, for an executive (largest scope) | under 1.5 s | under 6 s |
| Page response, p95 over dashboard, catalog, five reports and the customer list | under 1.5 s | under 8 s |
| Excel export of the whole portfolio | under 5 s, under 5 MB | under 15 s |

The production alarm uses the same 1.5 s p95 (`LatencyAlarm`). The mock ceilings catch a report going
quadratic. The mock is much slower than a server, so they are not a production measure.

## Test data

`scripts/synthetic_volume.py` copies every seed account 25 times for the tests (about 1,000 accounts) and 50
times for the backup drill (about 2,000). Each copy brings its subscriptions, renewals, contracts, ARR
movements, usage, assignment and current health. Every account also gets 12 monthly health scores, 6
activities and 3 tasks. The script refuses any database whose name does not mark it as a test, drill or perf
database.

## Tests

`tests/test_performance.py` (marker `performance`) runs every report and the dashboard for the executive, the
page p95 and the full export. It runs on the mock in every test run. In CI's real-MongoDB job, and wherever
`CSP_TEST_MONGODB_URI` is set, it also runs on the server with the production budgets.

Each timed section first collects and freezes the test process's heap (`gc.freeze`). After the rest of the
suite the process holds millions of objects, and a full garbage collection over them during a timed request
paused it for over 2 seconds in a full migration-mode run: a cost of the test process, not of the page.

## Results

Recorded in the release readiness report.

## Not verified

* **Load from many users at once.** The tests time one user's requests in sequence. Concurrency at
  production traffic needs a load test against a staging cell. No load-testing tool was approved in V1; the
  project owner has since chosen Locust, with a target of 50,000 customers, for V2 Phase 9 (CSP-D-153,
  CSP-D-156).
* **Production data volume and Atlas instance sizes.** The cluster specs start at M30 with autoscaling to
  M50. Check this against real volumes before go-live.
