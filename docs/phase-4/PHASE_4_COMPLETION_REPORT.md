# Phase 4 completion report: Customer 360 and data synchronization

Format: implementation guide section 5. Date: 2026-12-09.

| Repository | Branch | From |
|---|---|---|
| Fake-CRM | `feature/csp-grant-object-scopes` | `main` at deb1c1c (the Phase 3 CRM merge) |
| Fake-CSP | `feature/phase-4-customer-360` | `main` at 24b4af8 (the Phase 3 CSP merge) |

Nothing is committed yet. The two repositories will have separate commits and pull requests; the Fake-CRM one (contract 1.1.0) merges first.

## 1. Phase and status

Guide Phase 4, Customer 360 and data synchronization. **Complete and awaiting review.** Every acceptance criterion is met and verified (section 12). One CRM-side policy question came out of the end-to-end run and needs a decision (section 11, item 1); it does not block the gate. Phase 5 has not been started.

## 2. Requirements addressed

| Guide item | Where |
|---|---|
| Synchronize account records and hierarchy | The Phase 3 sync fills `crm_accounts` and `crm_hierarchy_edges`; pages now read them (`services/customers.py`). Hierarchy uses `parent_id` and active hierarchy edges (`Child`, `Site`, sponsor relationships) |
| Synchronize contact references | `crm_contacts`, read per account through each contact's account links (stakeholder role, primary flag) |
| Synchronize product and subscription references | `crm_products`, `crm_subscriptions`; Products page and product detail; the Products tab on Customer 360 |
| CSM assignment management and history | `services/assignments.py`, `csm_assignments`, `csm_assignment_history`, `cs_teams`; import and shadow while the CRM owns it, edits (single, bulk, child sites) after cutover, projected through the outbox; CSM Assignments page |
| Account search and filtering | `/accounts`: name or CRM id; type, lifecycle, industry, region, data region, CRM health, CSM (primary or backup), CS team, top level or sites, unassigned; sort by name, ARR (COMMERCIAL only) or last CRM update; 25 per page |
| Customer 360 | `/accounts/{id}`: overview (CRM fields, assignment, hierarchy and rollup, usage, support, next renewal, onboarding), contacts with CSP relationship context, products, revenue (renewals, contracts, ARR movements), timeline. Later-phase tabs keep their placeholders |
| Account timeline | `services/timeline.py`: CSP activities and assignment history merged with CRM lifecycle, health, renewals, subscriptions, contracts, ARR movements, onboarding, usage and support; filters for kind, source (CSP or CRM) and dates. Activities are logged from the tab (`services/engagement.py`) |
| Data freshness and synchronization status | `customers.freshness`: every section states when its data was synced and flags data older than its BATCH_SYNC_CONTRACT target; stale accounts are re-read live; a CRM outage shows the cached copy with a warning. Sync runs stay on Integration health |
| Parent account and site navigation | Breadcrumb to the parent, list of visible sites with relationship type, "parent not visible" and "n more sites you cannot see" notes, rollup across visible sites, top-level and site filters |
| Role and account visibility throughout | `access.py`: the CRM access grant (contract 1.1.0 `object_scopes`) filters every query; record-level write rules in the services; 404 for hidden accounts everywhere |

## 3. Files created

**Fake-CSP**
- `src/csp/access.py`
- `src/csp/services/customers.py`, `assignments.py`, `engagement.py`, `timeline.py`
- `src/csp/web/customer_routes.py`
- `src/csp/web/templates/assignments.html`, `products.html`, `product_detail.html`
- `tests/test_customer_360.py`, `tests/test_assignments.py`
- `docs/phase-4/PHASE_4_COMPLETION_REPORT.md`

**Fake-CRM**: none.

## 4. Files modified

**Fake-CSP**
- Contract 1.1.0: `contracts/crm-api/openapi.yaml`, `contracts/README.md`, the fake client and fixture (`src/csp/crm_client/fake.py`, `fixtures/crm_fixture.json`), `scripts/export_crm_fixture.py`.
- App: `config.py` (`FAKE_CRM_CSP_OWNS`), `db.py` (indexes), `identity.py` (`link_all`), `seed.py` (CS teams, seed version 3), `integration/inbox.py` (grant expiry), `integration/outbox.py` (projection hook), `integration/worker.py` (`assignments` job), `services/__init__.py` (`Invalid`), `services/modules.py`, `web/app.py` (routes, `Invalid` handler, fake-mode bootstrap, version 0.4.0), `web/routes.py` (customer routes moved out), templates `_macros.html`, `account_detail.html`, `accounts_list.html`, `home.html`, `static/style.css`.
- Tests: `conftest.py` (test apps fill the cache as development does), `test_config.py`, `test_integration.py`, `test_live_crm.py`.
- Docs: `README.md`, `RELEASE_NOTES.md` (0.4.0), `.env.example`, `pyproject.toml` (0.4.0), `docs/DATA_MODEL.md`, `docs/SECURITY.md`, `docs/INTEGRATION.md`, `docs/DECISIONS.md` (CSP-D-030 to 039), `docs/TEST_PLAN.md`.

**Fake-CRM**
- `src/crm/services/csp_api.py` (contract 1.1.0 `object_scopes`), `src/crm/web/app.py` (version 0.2.1), `tests/test_csp_service_api.py`.
- `contracts/csp-service-api/openapi.yaml` and `README.md` (exact copy of the CSP's 1.1.0).
- `README.md`, `RELEASE_NOTES.md` (0.2.1), `docs/DECISIONS.md` (T-25 and an open item), `docs/TEST_PLAN.md`, `pyproject.toml`.

## 5. Database and schema changes

New CSP collections (details in [DATA_MODEL.md](../DATA_MODEL.md)):

| Collection | Purpose |
|---|---|
| `access_grants` | Each person's CRM access grant, at most 15 minutes old; TTL purge a day after expiry |
| `csm_assignments` | Current primary CSM, backup CSM and CS team per account, with projection status |
| `csm_assignment_history` | Every change, imported (`migration`) or made in the CSP (`csp`) |
| `cs_teams` | CSP-owned CS teams |
| `contact_relationships` | CSP relationship roles, status and last engagement per contact and account |
| `activities` | Meetings, calls, emails and notes logged in the CSP |

Also: `meta.crm_ownership` (the CRM's ownership flags, cached for 60 seconds); new indexes on `crm_accounts`, `crm_contacts` and `crm_subscriptions` for search, hierarchy and product lookups; seed version 3 adds two CS teams. Every CSP-owned record carries the account's `data_region`. No migration is needed: the new collections start empty and the first import fills `csm_assignments`. The CRM's database is untouched by the CSP.

## 6. API and integration changes

- **Contract 1.1.0 (additive).** `GET /me/access` adds optional `object_scopes`: per contract object, `all`, `assigned` or `none`. Fake-CRM derives it from `READ_SCOPE` with the same object mapping its service reads use, never wider than the account scope (Fake-CRM T-25). Both repositories carry identical contract files; the live test fails if they differ. 1.0.0 clients ignore the field.
- **Pages read the cache** instead of calling the CRM per page. The only live reads left are a stale account on Customer 360 (as the person) and the access grant.
- **CSM assignment projection is now used.** After cutover each change queues `PUT /accounts/{id}/csm-assignment` with the next per-account version; imports raise the version floor to the CRM's stored `assignment_version`, so the first CSP write is always newer.
- **Ownership flags** are read from `GET /meta` (cached 60 seconds).
- **Inbox** expires grants on `user.updated`, `access.changed`, `account.owners_changed`, `account.hierarchy_changed`, `account.created` and `account.archived`.
- **New worker job** `assignments` (every 15 minutes): mirrors CRM assignments while the CRM owns them; skipped after cutover.
- **New pages and forms:** `/accounts` (filters, bulk reassign), `/accounts/{id}` (tabs, assignment, apply to child sites, relationship context, activities), `/assignments` (and `POST /assignments/import`), `/products`, `/products/{id}`. All forms need CSRF.

## 7. Tests executed

- **Fake-CRM**
  - `ruff check src tests`
  - `pytest`: 109 tests, 1 new (`test_access_grant_states_object_scopes`: csm, support, VP CX and SDR).
  - `pip_audit -r requirements.txt`
- **Fake-CSP**
  - `ruff check src tests scripts`
  - `pytest`: 255 tests, 59 of them new: 30 in `test_customer_360.py`, 24 in `test_assignments.py`, 2 in `test_config.py`, 3 live. That includes 28 live tests that run the real HTTP client against Fake-CRM's real app in the same process; with no Fake-CRM checkout (as in CI) they skip cleanly.
  - `pip_audit -r requirements.txt`
  - The CI build check (`create_app(load_settings())`, version 0.4.0).
  - A render sweep: every page and every Customer 360 tab for all 16 seeded users, before and after cutover, with no server error.
- **End to end with two servers** (Fake-CRM on 8000, Fake-CSP on 8100 with `CRM_MODE=http` and the worker on; synthetic credentials kept in the session's temporary folder):
  - The first sync cached the CRM seed and the import matched every CSM (147 assignments imported, 0 unmatched).
  - Sam Patel (CSM) saw 32 accounts, 5 renewals due in 90 days and no unassigned customers. Customer 360 showed CRM fields, usage, support counts and the next renewal; the timeline merged CSP and CRM entries.
  - Elena Petrova (CS leader) saw the full list, paging and filters, and a parent account with its two sites, breadcrumb and rollup.
  - The CRM administrator set `csm_assignment` to CSP. Within the 60-second cache the CSP showed "CSP owns" and offered editing.
  - Elena reassigned Aurora Clinical Research to Amara Obi (backup Diego Santos, team Enterprise), then applied it to both sites. The worker delivered all three; the CRM showed Amara as CSM; the CSP showed "Up to date"; the CRM's change events reached the CSP receiver (202) and the differences report agreed.
  - Signed in as Amara, the reassigned site opened for her.
  - Neither server logged an error.

## 8. Tests passed and failed

All passed:
- Fake-CRM: ruff clean, 109 of 109, no known vulnerabilities.
- Fake-CSP: ruff clean, 255 of 255, no known vulnerabilities, build ok.

Found during verification and fixed, each with a regression test where it is behaviour:
1. **Assignment import missed CSMs who had never signed in** (users are linked to the CRM at sign-in). The import now re-matches every user to the CRM directory by email first (CSP-D-034).
2. **Products were limited by the account scope** in the grant, so a CSM saw no product catalog. Products are not tied to accounts and now follow their own scope.
3. **Timeline dates were a day early** for all-day CRM dates (a renewal on 8 January showed as 7 January in New York). All-day dates now show as calendar days (CSP-D-037).
4. Wording: an imported assignment showed "Not sent"; it now says "Mirrors the CRM". Recent changes now name the account instead of its id. A renewal outcome reads "Renewal outcome: Renewed".

## 9. Security and data-residency implications

- **The CRM still decides who sees what.** The cache is integration-scope, but every read goes through the person's grant: accounts, each object on them (contract 1.1.0), and the COMMERCIAL class. A support user sees accounts and support counts but no renewals, subscriptions or amounts; a CSM sees only assigned accounts and their sites. The fake CRM's imitation of these rules is checked against the real CRM for five roles.
- **Fail closed and prompt revocation:** no grant, no data; grants last at most 15 minutes and end at once on access events or a confirmed reassignment; a live CRM 404 expires the grant and is audited.
- **No disclosure by existence:** hidden accounts are 404 on every page and form, bulk actions report "Not found", and rollups and counts cover visible accounts only.
- **Writes** check role, grant and record-level rule in the service; refusals are audited; a team lead may only choose and change within their team; assignment changes need CSP ownership and a CRM-linked user. Changes are audited with before and after values; activity text never enters the audit log.
- **No sensitive content added:** support is counts only, usage is summaries, activity forms warn against patient data; CRM contact fields are never written.
- **Data residency:** CSP-owned records carry the account's `data_region` for the regional placement planned in Phase 10. Nothing new leaves the two systems.
- **Credentials** for the two-server run were synthetic, generated locally and never committed; `.env` files are git-ignored.

## 10. Cross-repository changes required

- **Fake-CRM, contract 1.1.0** (this phase, branch `feature/csp-grant-object-scopes`): must merge before or with the CSP. The CSP reads `object_scopes` as "none" when absent, so against a 1.0.0 CRM every non-account object would be hidden.
- **Decision needed on the CRM side** (section 11, item 1). No code change was made for it.

## 11. Outstanding issues and risks

1. **CSM projection and account ownership.** *Resolved after review: option A, the owner follows the CSM (Fake-CRM T-26, CSP-D-040).* In the CRM seed every customer's CSM is also its `owner_id`. The CRM's CSM projection updates `csm_id` only, so after a CSP reassignment the previous CSM keeps CRM access, and therefore CSP access, as account owner. Seen in the live test: the test hands ownership to the AE first to isolate the CSM rule. Options: have the projection also move `owner_id` for customer accounts, or keep ownership a CRM matter and accept the wider access. Recorded in both repositories' open items.
2. **Team leads see only what the CRM shows them.** Every CRM CSM reports to the VP CX, so Erik Lund (CSP `cs_manager`, CRM `csm`) sees his own accounts only, in both modes. CSP teams let him reassign within that view but do not widen it (CSP-D-035).
3. **Ownership flag lag.** The CSP caches the CRM's ownership flags for 60 seconds, so for up to a minute after cutover it can still refuse edits (never the reverse: the CRM refuses projections it does not accept).
4. **CRM activities are not synced** (emails, calls, meetings; open item OM-04). The timeline says so.
5. **The fake fixture lacks contracts, ARR movements, onboarding and support summaries**, so those sections are empty in fake mode. They are exercised by the live tests and the two-server run.
6. **CI does not run the live tests** (CSP-D-029); 28 tests and the cutover run depend on a local Fake-CRM checkout.
7. **Deferred by design:** CSP tasks (Phase 8), saved segments (Phase 10), editing CSP-owned account fields when a phase needs them.

## 12. Acceptance criteria status

| Criterion | Status | Evidence |
|---|---|---|
| CRM data displays accurately | Met | Live `test_customer_360_reads_match_the_crm` (visible account count and names equal the CRM's, hidden accounts absent); the fixture-based list, detail and products tests; two-server run on the full CRM seed |
| CSP assignment ownership works | Met | `test_changes_are_refused_while_the_crm_owns`, `test_leader_changes_an_assignment_end_to_end`, import, shadow and post-cutover import tests, team-lead tests; live `test_csp_assignment_change_reaches_the_crm_and_moves_access`; two-server cutover with single and child-site changes reaching the CRM |
| Hierarchy and access rules are correct | Met | `test_hierarchy_navigation`, `test_hierarchy_hides_what_the_grant_hides`, `test_tabs_respect_object_scopes`, grant tests (support, unlinked, refusal, outage, event expiry), `test_detail_hidden_accounts_are_404`, bulk "Not found"; live `test_grant_object_scopes_match_the_fake_crm` |
| Customer 360 and timeline are usable and tested | Met | Customer 360, timeline, activity and relationship tests; regression test for calendar days; render sweep for all users and tabs; two-server walkthrough as a CSM, a CS leader and the new CSM |

**STOP for review.** Nothing is committed or pushed. Phase 5 will not start until you ask.
