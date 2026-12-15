# V2 Phase 2 completion report: V1 tenant migration and regression

Format: V1 implementation guide §5 plus the V2 extras in V2 implementation guide §6.
Date: 2026-12-15.

| Repository | Branch | From |
|---|---|---|
| Fake-CSP | `feature/v2-phase-2-migration` | `feature/v2-phase-1-tenancy` at 68c67ee (PR #25, V2 Phase 1), then `main` after PR #25 merged |
| Fake-CRM | `feature/sync-region-filter` | `main` at f71bc93 (Fake-CRM PR #17, CSP-D-125) |

Proposed by pull request against `main`. This repository's contract is unchanged (1.3.0). The CRM side of CSP-D-125
is proposed separately in Fake-CRM PR #17 (contract 1.4.0).

## 1. Phase name and status

V2 Phase 2, V1 tenant migration and regression (V2 guide §5).

**Complete and accepted by the project owner on 2026-12-15.** Every acceptance criterion passes in the test suite (section 12).
The phase settles D-06, D-07, D-08 and D-10 and adds three decisions of its own. All seven were accepted the same
day as CSP-D-122 to CSP-D-128. Migration was run on synthetic V1 databases in the mock database only. It was
not run on a real MongoDB server or on AWS, and no real V1 deployment exists to migrate (guide §3 rule 9).

## 2. Requirements addressed

| Guide Phase 2 work item | Where |
|---|---|
| Carry out the migration plan on the synthetic V1 baseline | `scripts/v1_baseline.py` builds a V1 database the way V1 did, through V1's own services. It has 83 collections, 62 with data, and covers both regions, every capability, survey links, an in-app application, a CRM event, worker passes and the freeze. `csp/migration` then moves it into a tenant |
| … and on `scripts/synthetic_volume.py` output | `v1_baseline.build(factor=N)` grows the finished baseline with `synthetic_volume`. Factor 10 gives 13,565 records over 429 accounts and migrates and reconciles in 6 s on the mock |
| Decide D-06, D-07, D-08 and D-10 | CSP-D-122 to CSP-D-125 (section 9 and `docs/DECISIONS.md`) |
| Rehearse rollback | Before the switch: tenant databases dropped, V1 unchanged, a second attempt succeeds. After the switch: tenant suspended, V1 links served by V1 again, V2 changes listed from the audit log |
| Plan §4 identity | V1 users become platform users and memberships with the same tenant user id; no V1 administrator becomes a platform role |
| Plan §5 collection placement | `csp/migration/plan.py`: one row per V1 collection (85) with placement, action and fallback (CSP-D-127) |
| Plan §7 procedure | `python -m csp.migration check|copy|reconcile|switch|rollback|status`. Steps 3 to 6 and 8 are automated; step 7 is the regression run (section 7) |
| Plan §8 reconciliation | `csp/migration/reconcile.py`: nine checks (section 12) |
| Plan §9 rollback | `v1.rollback` before and after the switch |

## 3. Files created

- `src/csp/migration/__init__.py`, `plan.py` (placement table), `v1.py` (freeze, fingerprint, routing, copy, users,
  switch, rollback), `reconcile.py`, `__main__.py` (command line)
- `scripts/v1_baseline.py` (synthetic V1 baseline builder; refuses database names without a test word, and V2
  tenant databases)
- `tests/test_migration.py` (18 tests)
- `docs/v2/phase-2/PHASE_2_REPORT.md` (this report)

## 4. Files modified

- `src/csp/tenancy/provisioning.py`: `provision(..., activate=False)` prepares the databases and leaves the tenant
  `provisioning`; `activate_tenant` activates a prepared tenant only from `provisioning`.
- `src/csp/web/survey_public.py`: a public link is looked up in the region that holds it (outside a cell, every
  region of the tenant, home first). The in-app API asks the region of the account. The pre-tenancy paths stop at
  `legacy_links_until` (CSP-D-123, CSP-D-128).
- `tests/conftest.py`: `CSP_TEST_VIA_MIGRATION=1` builds every fixture tenant by migrating a seeded V1 database.
- `tests/test_tenancy.py`: the control-plane allow-list includes `migration_jobs` ("provisioning and migration job
  state", guide Phase 1 work).
- `CLAUDE.md` (two commands), `docs/DECISIONS.md` (CSP-D-122 to CSP-D-128; open item on the CRM region filter),
  `docs/v2/IMPLEMENTATION_GUIDE.md` (Phase 2 status).

## 5. Database and schema changes

- Control plane: a new collection, `migration_jobs`. It holds the tenant, mode, regions, the source database name and
  fingerprint (count and SHA-256 per collection), counts per collection and region, and findings: at most 20 ids
  each, for unroutable and conflicting records. It keeps the reconciliation result as check names, pass or fail, and
  ids. It holds no business figures: ARR, NPS and status counts are returned to the caller but never stored. A test
  checks this.
- Tenant: `legacy_links_until` and `migrated_from` (job id, source database name) on the tenant record; a
  `prepared` provisioning step.
- Tenant databases: no shape change, so no new migration step (CSP-D-115). A migrated database holds V1 records with
  their ids and content unchanged, with these exceptions:
  - tenant user records gain `platform_user_id`;
  - worker job leases are cleared;
  - contact account links are trimmed to the region.
- The V1 source is only read. Its fingerprint is checked at reconciliation and at the switch.

## 6. API and integration changes

- No new HTTP routes. `/s/{token}` and `/api/inapp/v1/survey` now stop serving at the tenant's
  `legacy_links_until`. `/t/<tenant id>/s/<token>` and the in-app tenant path find the region that holds the token or
  account (CSP-D-128).
- New command line: `python -m csp.migration`. It prints counts, check names and ids only, never record content or
  keys.
- CRM contract: unchanged. D-10 (CRM sync region filter) is accepted as a later contract minor version with the
  Fake-CRM PR first (CSP-D-125). No code is written for it.

## 7. Tests executed

| Command | Purpose |
|---|---|
| `pytest` | Full suite, each fixture tenant provisioned and seeded as in Phase 1 |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | Plan §7 step 7: the whole V1 regression suite with every fixture tenant built by migrating a seeded V1 database (start, copy, reconcile, switch; V1 then discarded) |
| `pytest tests/test_migration.py` | The migration tests (section 13) |
| `ruff check src tests scripts` | Lint |
| `pip_audit -r requirements.txt` | Dependency audit |

## 8. Tests passed and failed

| Run | Result |
|---|---|
| `pytest` | 750 passed, 13 skipped, 0 failed (exit code 0) |
| `CSP_TEST_VIA_MIGRATION=1 pytest` | 750 passed, 13 skipped, 0 failed (exit code 0) |
| `tests/test_migration.py` | 18 passed |
| `ruff` | passed |
| `pip_audit` | no known vulnerabilities |

Both full runs started before the last two migration tests (the command line, prepared-tenant activation) were
added. Those two ran afterwards with the rest of `tests/test_migration.py`: 18 passed. The test count is Phase 1's
747 plus the migration tests.

The 13 skipped tests need a real MongoDB server (`CSP_TEST_MONGODB_URI`) or the live CRM, as in Phase 1.

Fixed during the phase:

- `synthetic_volume` must run after the V1 worker. The worker's CRM reconcile deletes cached accounts the fake CRM
  does not know, and that leaves their records orphaned. The first migration of volume output reported 234
  unroutable activities for this reason, and the builder now grows the data last.
- The per-account count check took 34 s at factor 10. It now reuses the record-id sets and takes 6 s.

## 9. Security and data-residency implications

- **Residency:** every record of an account goes to that account's region database (CSP-D-112). Reconciliation
  checks every per-account collection in every region, rebuilds the foreign-account map, and runs V1's own residency
  check. A record of another region found in a V1 cell is a finding and blocks the switch; it is never copied.
- **Fails closed:** a business record whose account cannot be found is never placed by guesswork. The job is then
  `blocked`, the switch is refused and the tenant stays `provisioning`, so nothing serves it.
- **No overwrites:** the copy only inserts. A target record with different content is reported as a conflict.
- **Control plane:** it holds identity, membership, routing and migration job state only (guide §3 rule 4; tested).
- **Secrets:** the development demo in-app application and its private key (`meta` `survey_inapp_demo`) are not
  migrated. Survey replay nonces are dropped. The CRM connection is written by provisioning as secret references
  (CSP-D-119), never copied from V1.
- **Legacy paths:** they close at the last V1 link's expiry, so they do not stay open indefinitely (CSP-D-123).
- **Development only:** a public link searches several regions only outside a cell. A production cell still reads
  only its own region (CSP-D-111).
- **Synthetic data only:** the baseline builder refuses database names without "test", "drill", "baseline",
  "synthetic" or "perf", and refuses V2 databases. The in-app key it generates is returned to the caller and never
  stored or printed.

## 10. Cross-repository changes required

None for Phase 2 itself. For CSP-D-125 (D-10), Fake-CRM PR #17 adds an optional `region` filter to batch sync as
contract 1.4.0. This repository then needs its own PR to copy the contract as 1.4.0 and to make each cell sync and
reconcile with its region. Until that lands, the live contract test (skipped without a live CRM) sees 1.4.0 on the
CRM against 1.3.0 here.

## 11. Outstanding issues and risks

- **Not run on a real server.** The migration and the migrated-suite run use the mock database. No MongoDB server was
  used, so validators, index builds and copy time at production volume are unmeasured. The freeze-window target is 30
  minutes (plan §7).
- **No real V1 to migrate.** Every source is synthetic. Plan §7 steps 1 and 2 (V1 suite on the release, backup
  restore drill) apply to a real V1 and were not run.
- **Cross-region figures.** In a V2 deployment each cell shows its own region's accounts. Outside a cell the
  development app serves the home region only, so after a split migration the dashboard shows US accounts. The smoke
  check therefore compares figures per cell (V1 EU cell against the V2 EU cell, equal). Combined figures are Phase 4
  (D-11).
- **Configuration from V1 cells differs by region.** Two V1 cells seeded their configuration separately, with
  different ids. A tenant migrated from cells keeps each region's own copy until Phase 3 publishes one version to
  every region (CSP-D-113).
- **Multi-cell switch:** the switch waits for every V1 cell already started for the tenant. A cell not started before
  the switch cannot be added afterwards; the operator must start every cell first.
- **The `seed` marker is kept**, unlike plan §5 (CSP-D-127), so that a later seed run cannot add the synthetic users
  again.
- **CRM sync region filter:** accepted (CSP-D-125). The CRM side is proposed in Fake-CRM PR #17; the CSP side is not built.

## 12. Acceptance criteria status

| Gate criterion | Status | Evidence |
|---|---|---|
| Migration is resumable | Pass | `test_an_interrupted_copy_resumes_where_it_stopped`: a copy stopped in the middle of `health_scores` resumes, skips the records already copied, copies the rest, and reconciles |
| Migration is idempotent | Pass | `test_a_rerun_copies_nothing_new_and_reuses_the_tenant`: a full re-run copies 0 records, skips more than 1,000, reuses the job and tenant, and reconciles |
| Reconciliation (plan §8) passes | Pass | On the V1 baseline split into two regions, on `synthetic_volume` output, on each V1 cell, and on two cells into one tenant. The nine checks are: source unchanged, copy complete, record ids per collection and region, counts per account, SHA-256 of every copied record, references, business totals, residency (all per-account collections plus the foreign-account map and V1's check), and identity. `test_reconciliation_finds_…` shows the checks fail on a changed, missing or misplaced record and on a changed source |
| V1 survey links keep working | Pass | Unanswered V1 links for a US account, an EU account and an "anyone" link open on `/s/{token}` and on the tenant path. An EU answer is stored in the EU database only. After `legacy_links_until` the bare path answers 404 and the tenant path still works |
| In-app apps keep working | Pass | The application registered in V1, signed with the key its owner kept, gets a survey for an EU contact on the old and the tenant path, and the embed link opens. An unknown app gets 401 |
| CRM idempotency keeps working | Pass | Re-queuing a V1 write returns the existing outbox record, not a new one. Projection versions continue from V1's sequence numbers. A redelivered V1 event is answered as a duplicate |
| V1 regression suite passes against the tenant databases | Pass | `CSP_TEST_VIA_MIGRATION=1 pytest`: 750 passed, 13 skipped, 0 failed |
| Rollback rehearsed | Pass | Two rollback tests (section 2) |
| D-06, D-07, D-08, D-10 decided | Pass | CSP-D-122 to CSP-D-125, accepted on 2026-12-15 |

## 13. Isolation tests (V2 extra)

`tests/test_migration.py`, 18 tests. Isolation-relevant ones:

- A tenant waiting in `provisioning` is not served.
- The control plane holds no business data from a migration.
- An unroutable record blocks activation.
- A V1 cell's record of another region is a finding.
- An EU survey answer lands only in the EU database.
- A suspended tenant (rollback after switch) is not served on any path.
- The V2 app in the EU cell shows only EU accounts.

Phase 1's 29 isolation tests pass in both suite runs.

## 14. Migration steps added (V2 extra)

None in `csp/db/migrations/`: Phase 2 changes no stored shape. The V1-to-V2 move is a separate, one-off tool
(`csp/migration`) run by an operator, never by a web request. Its progress lives in the control plane, while
`schema_migrations` covers schema steps (CSP-D-115).

## 15. Residency per region (V2 extra)

| Source | us-east-1 | eu-west-1 |
|---|---|---|
| V1 baseline, no cell (2,415 records, 39 accounts) | 32 accounts, 2,026 records | 7 accounts, 536 records |
| `synthetic_volume` factor 10 (13,565 records, 429 accounts) | 352 accounts, 11,166 records | 77 accounts, 2,936 records |
| V1 EU cell (1,055 records) | none | 7 accounts, 1,012 records |
| V1 US cell (2,025 records) | 32 accounts, 1,982 records | none |

The split targets hold more records than the source because configuration, people, the CRM catalogue and contacts
with accounts in both regions are copied to each region. The cell targets hold fewer because replay nonces, access
grants, CRM user links and the demo app are not copied. In every run, the residency check found nothing out of
region.

**Phase 2 is accepted.** Phase 3 starts only when you ask for it.
