# V2 Phase 0: design freeze review

| Field | Value |
|---|---|
| Phase | V2 Phase 0, V1 baseline audit and V2 design freeze |
| Date | 2026-12-14 |
| Reviews | [V2 PRD](../PRD.md) and [V2 technical architecture](../TECHNICAL_ARCHITECTURE.md) (drafts, PR #23) against the V1 code |
| Status | **Decisions D-01 to D-05 accepted by the project owner on 2026-12-14** (CSP-D-111 to CSP-D-115). The corrections to the drafts in §4 were made the same day. **Design frozen, pending your review of those edits** |

The V2 PRD says broad implementation must not begin before tenant architecture and V1 migration are approved
(PRD §10). This review lists what the V1 audit found that the drafts do not yet settle, with a recommendation for
each. Recommendations are proposals, not decisions; nothing here changes a V1 decision.

## 1. Already approved

| ID | Decision | Source |
|---|---|---|
| V2-AD-001 | Multi-tenant SaaS | Architecture §21 |
| V2-AD-002 | One MongoDB database per tenant | Architecture §21 |
| V2-AD-003 | Shared application layer (deployment details to be reviewed) | Architecture §21 |
| V2-AD-004 (§21) | A tenant may have one database per region where residency requires it | Architecture §9, §21 |
| V2-AD-005 (§21) | Each tenant connects to its own CRM deployment through an adapter; Fake CRM stays single-company | Architecture §10, §21; PRD §7 |

## 2. Needed before Phase 1

**All five accepted as recommended by the project owner on 2026-12-14** and recorded in `docs/DECISIONS.md`:
D-01 = CSP-D-111, D-02 = CSP-D-112, D-03 = CSP-D-113, D-04 = CSP-D-114, D-05 = CSP-D-115.

### D-01. Where the application runs: regional cells or one global deployment (accepted: CSP-D-111)

V1 runs one application cell per region, and each cell refuses to start outside its region (`residency`,
`AWS_REGION` check). "Shared application layer" (V2-AD-003) can mean either:

| Option | Effect |
|---|---|
| **A. One shared deployment per region** (recommended) | Each regional cell serves every tenant's database for that region. Ireland data is only ever processed by the Ireland cell, which keeps V1's enforcement (G4 stays per process). Needs a small global directory so a user who signs in at one cell is sent to the cell of the tenant-region they open |
| B. One global deployment | Simplest routing, but Ireland customer data would be processed and carried by an application outside Ireland. Reverses V1's residency model (P1-AD-17) |

Recommendation: **A**. It is the closest to V1, it settles architecture open decision §20.2 (one global control plane
with regional application cells), and the control plane holds only identity, membership and routing metadata.

### D-02. Account region as the routing key (accepted: CSP-D-112)

Architecture §9 routes by tenant plus authoritative account region. The audit shows what that touches: 63 of V1's 85
collections are per-account (inventory §2), and the V1 residency check covers only 14 because a V1 cell never
receives another region's records.

Recommendation:
- The authoritative region is the CRM account's `data_region` from the contract (as in V1). A record without a valid
  region fails closed into the existing integration-alert path; it is never defaulted.
- Every write of an R collection goes through the tenant-region handle chosen from the account, and the residency
  check covers all R collections.
- An account that changes region is handled as V1 does (tombstone in the old partition) plus an audited move of its
  CSP-owned records, run as a controlled job. Until that job exists, a region change raises an alert and stops
  CSP writes for that account.

### D-03. Where tenant-wide data lives when a tenant has two regions (accepted: CSP-D-113)

Twenty-two collections are tenant-wide (configuration, users, teams, audit, saved views, settings). The architecture
does not say which regional database holds them.

| Option | Effect |
|---|---|
| **A. Home region is authoritative; published versions are copied to every regional database** (recommended) | Each regional cell can run on its own (health models, playbooks, surveys at hand). Drafts, approval and history live in the home region. A publish writes the same immutable version id to each region, and reconciliation checks they match |
| B. Configuration only in the home region; other regions read across | Every scoring run or survey render in Ireland would read from the US (or the reverse). Configuration can contain customer text (survey wording, playbook steps), so this also needs a residency review |

Recommendation: **A**. Users and memberships are control-plane data; the tenant user record (with the CRM link) and
its preferences sit in the home region, and audit events are written in the region where the action happened.

### D-04. Identity split and the first tenant (accepted: CSP-D-114)

Recommendation:
- Keep each V1 `users._id` as the **tenant user id**. It is referenced by `owner_id`, `primary_csm_id`,
  `backup_csm_id`, `created_by`, `updated_by`, `recipients` and others throughout the data, so changing it means
  rewriting most collections.
- Add a control-plane `platform_users` record (verified email, identity-provider subject, status) and link it from
  the tenant user record. A `tenant_memberships` record carries the tenant role (the V1 `role`) and whether the
  person is a tenant administrator (the V1 `is_admin`).
- V1 `is_admin` becomes **tenant administrator**, never platform operations. Platform operators are created new.
- The CRM link (`crm_user_id`) stays in the tenant database and is re-matched by verified email at sign-in, as in V1.

### D-05. Schema versioning and the migration runner (accepted: CSP-D-115)

V1 has no schema version and no migration tool (baseline §4.5). Architecture §11.3, §12 and §13 all assume one.

Recommendation: a small in-repo runner (`csp/db/migrations/`): numbered, idempotent steps; a `schema_migrations`
record in every tenant database (step, checksum, started/finished, outcome); resumable after a crash; run by
provisioning and by an operator command; never by a web request. No new dependency is needed, which keeps within the
V1 rule of not adding technology without approval.

## 3. Can be decided in the phase that needs them

| ID | Question | Recommendation | Needed by |
|---|---|---|---|
| D-06 | Where do fully anonymous survey responses go when the tenant has two regions? They have no account and no region by design (CSP-D-093) | The region of the send or link that produced them; tenant home region for "anyone" links | V2 Phase 2 (migration) for existing responses; Phase 6 for new ones |
| D-07 | Do survey links emailed by V1 keep working? | Yes. For the first tenant, the bare `/s/{token}` route stays and resolves to that tenant until the last V1 distribution expires; new links carry a route | V2 Phase 2 |
| D-08 | How is in-flight work handled at the freeze? | Stop the worker, let immediate queues drain, copy delayed work as it is (playbook waits run for days), clear leases. The freeze window target stays V1's 30 minutes | V2 Phase 2 |
| D-09 | Who sends survey email? | One platform sender (when a provider is approved) with tenant branding and reply-to; per-tenant providers only on demand | V2 Phase 6 |
| D-10 | Should the CRM sync API filter by region? | Yes. With two tenant regions behind one CRM, a region filter (a minor contract version, Fake-CRM PR first) keeps other regions' personal data out of transit. Until then the V1 behaviour (read and discard in memory) continues | V2 Phase 2 |
| D-11 | Combined US and Ireland figures (tenant-wide ARR, GRR, NRR, health distribution) | Aggregate-only metrics from each regional database, computed without moving records; listed per metric in the Phase 4 metric catalog | V2 Phase 4 |
| D-12 | How does the CRM know where to send events for a tenant? | One event endpoint per CRM connection (connection id in the path, its own secret and key id). The CRM's webhook URL is configuration on the CRM deployment, not a CRM code change | V2 Phase 1 |

## 4. Corrections needed in the V2 drafts

**Items 1 to 4 were made on 2026-12-14 at the project owner's instruction.** Item 5 needs no edit.

1. **Decision ids collide.** Architecture §2 lists V2-AD-004 as "separate control-plane database" and V2-AD-005 as
   "tenant databases may share a regional cluster" (both proposed). §21 lists V2-AD-004 as "one database per region"
   and V2-AD-005 as "separate CRM per tenant" (both approved). Recommendation: keep §21's approved meanings and
   renumber §2's proposals from V2-AD-006.
   *Done:* §2 now lists V2-AD-004 and V2-AD-005 with their approved meanings, the proposals are renumbered V2-AD-006 to V2-AD-012, and §21 records CSP-D-111 to CSP-D-115.
2. **Open decisions are numbered 1, 2, 4, 5 …** in architecture §20; item 3 is missing.
   *Done:* §20 is numbered 1 to 9, and items settled by CSP-D-111, CSP-D-112 and CSP-D-114 are marked.
3. **PRD §12 lists as open what §21 has approved.** PRD §12.1 (CRM connection model) is settled by V2-AD-005, and
   §12.2 (regional placement) is partly settled by V2-AD-004.
   *Done:* PRD §12.1 is marked decided and §12.2 partly decided, with the decisions named.
4. **There is no V2 implementation guide.** `CLAUDE.md` points at the V1 guide and its phases. The V2 phases, gates
   and completion report need a home: either a V2 section in the guide or `docs/v2/IMPLEMENTATION_GUIDE.md`, with
   `CLAUDE.md` updated to say which applies. Until then this Phase 0 uses the V1 guide's §5 report format.
   *Done:* [docs/v2/IMPLEMENTATION_GUIDE.md](../IMPLEMENTATION_GUIDE.md) holds the V2 phases, gates and report format, and `CLAUDE.md` points to it.
5. **V1 never held real data.** V1 ran only with synthetic data (the seed and the us-east-2 rehearsal). The "existing
   single-company dataset" in architecture §13 is synthetic. The migration still needs full tooling and
   reconciliation, because V2 PRD §11 requires it to be resumable and reconciled, but there is no live cutover of
   real users. The plan in [V1_TO_V2_MIGRATION_PLAN.md](V1_TO_V2_MIGRATION_PLAN.md) treats Phase 2 as a rehearsed
   migration of the synthetic baseline.

## 5. Proposed adjustments to the phase sequence

PRD §10 is kept, with these additions:

| Phase | Addition |
|---|---|
| 1 | Include the migration runner (D-05), the request-scoped database handle replacing `get_db()` (G1), per-tenant CRM connections (G2, G3), tenant-bound jobs (G6) and test fixtures that stop setting `csp_db._db`. Run the existing suite in a single fixture tenant before adding a second |
| 1 | Build a second synthetic CRM fixture, so isolation tests can run two tenants with overlapping CRM ids (inventory finding 6) |
| 2 | Migrate the synthetic V1 baseline as a rehearsal, with the reconciliation in the migration plan |
| 8 | Regional gates need eu-west-1. The current AWS project cannot create resources there, so Phase 8's (now Phase 9, CSP-D-155) regional and recovery evidence needs a different AWS account, or stays deferred as in V1 |

## 6. Freeze status

| Item | Status |
|---|---|
| V1 baseline and current behaviour | Documented ([V1_BASELINE_AUDIT.md](V1_BASELINE_AUDIT.md)) |
| V1 data model inventory | Documented ([V1_COLLECTION_INVENTORY.md](V1_COLLECTION_INVENTORY.md)) |
| Deferred production items | Documented (baseline §6) |
| Migration plan | Documented as a proposal ([V1_TO_V2_MIGRATION_PLAN.md](V1_TO_V2_MIGRATION_PLAN.md)) |
| D-01 to D-05 | Accepted 2026-12-14 (CSP-D-111 to CSP-D-115) |
| Draft corrections (§4) | Made 2026-12-14: architecture §2, §20, §21; PRD §12; new V2 implementation guide; `CLAUDE.md` |
