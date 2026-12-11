# Revenue rules and test cases (guide Phase 7)

How the CSP reports ARR, gross revenue retention (GRR) and net revenue retention (NRR). These rules settle PRD 9.4 ("document consistent cohort, period, currency and movement rules") and extend the Phase 1 rules in [CSP_DATA_MODEL.md](../phase-1/CSP_DATA_MODEL.md) section 6. The code is `src/csp/services/revenue.py`. The test cases at the end are read by `tests/test_revenue.py`, so this document and the tests cannot drift apart.

## 1. Sources

| What | Where it comes from | Owner |
|---|---|---|
| ARR movements: new, expansion, contraction, churn, with date, USD amount, and source currency, amount and rate | CRM `arr_movement` (contract 1.1.0), cached in `crm_arr_movements` | CRM |
| Today's ARR per account | Sum of the account's **active** CRM subscriptions (`crm_subscriptions`) | CRM |
| Segment | A CRM account field chosen in the revenue settings (company size by default; region or industry) | CRM |
| CSM | The account's primary CSM in the CSP (`csm_assignments`) | CSP |

Expansion, contraction and churn come **only** from the ledger. They are never inferred from a change in account ARR (PRD 9.2). The CSP writes nothing commercial back to the CRM.

## 2. Periods

- Calendar months, quarters and years, in UTC. The settings keep 3 to 36 months of history (default 12).
- Starting ARR is ARR at 00:00 UTC on the first day. Ending ARR is ARR at 00:00 UTC on the day after the last day. A movement belongs to the period that contains its date.
- **ARR at a point in time** = today's active subscription ARR − every movement dated on or after that point. This is how the CRM's own retention report works.
- **Chaining.** Each period starts where the previous one ended, whether that one is frozen or still open. The first period kept starts from the point-in-time ARR.
- **Unexplained difference.** The ending ARR worked out from movements is compared with the point-in-time ARR. A difference is shown on the page, never hidden. In the fake fixture one account has a one-cent rounding difference in the CRM seed.
- **The period in progress** shows figures to date, marked In progress.

## 3. Formulas

For each account in a period: `ending = starting + new + expansion − contraction − churn + adjustments`. The CRM records contraction and churn as negative amounts. Reports show them as positive losses.

The **cohort** is the accounts with starting ARR > 0.

- **GRR** = (cohort starting ARR − cohort losses) ÷ cohort starting ARR. An account's loss is its contraction plus churn, **capped at its starting ARR**: an account that expands and then churns everything has lost what it started with, not more.
- **NRR** = (cohort starting ARR − cohort contraction − cohort churn + cohort expansion) ÷ cohort starting ARR.
- If the cohort's starting ARR is 0, both are **None**, shown as "Not applicable", never 0% or 100%.

These are left out of both ratios but still count in ending ARR:

- **New ARR**, and every movement on an account that started the period at zero. It is reported on its own, with the count of new customers.
- **Adjustments**: late corrections to closed periods (section 4).

**Scopes.** Company, segment and CSM figures are sums of the account figures, with the ratios worked out again from the sums. They are never averages of account ratios.

Money is rounded to cents after each sum. Ratios are kept to 6 decimal places and shown to 1.

**By product** (contract 1.2.0, CSP-D-080). Each CRM ARR movement says how its amount splits across products, and each subscription has a product. The same formulas then run for each account's products, so:

- a product's figures are the sums of its account-product figures, and all products add up to the company (or to "Your accounts");
- a product's **cohort** is the accounts that had ARR in that product at the start. An account that adds a product (a cross-sell) shows that ARR as the CRM classed it, usually expansion, but it is outside that product's ratios. It still counts in the account's own NRR, because the account was in the company cohort;
- ARR the CRM did not split (a movement with no product lines, or lines that do not add up to its amount) goes to **"No product recorded"** and the movement is listed under data to check, so the products still add up;
- a late correction carries its per-product part too, so a correction that only moves ARR between products is carried as an adjustment of zero for the account and the matching amounts for the products.

## 4. Completeness, closing and late corrections

- **Complete.** A period is complete when the ARR movement sync watermark is past its end. Until then it is shown as provisional.
- **Closing.** A period closes when four conditions hold:
  - it has ended;
  - it is complete;
  - the grace days have passed (setting, default 5);
  - the period before it is closed.

  The revenue job closes periods automatically (setting, on by default). CS Ops can close an ended, complete period early.
- **Frozen.** Closing freezes the period's snapshots. A frozen snapshot is never updated, and its database update is guarded by `frozen: false`. The period records the id, amount and product split of each movement it included.
- **Late corrections.** The CRM may later add, change or remove a movement dated in a closed period. The difference from what the period froze becomes an **adjustment** in the earliest open period:
  - it is flagged on the page;
  - it is kept in `revenue_adjustments`;
  - it is audited the first time it is seen;
  - it is left out of GRR and NRR.

  When that open period closes, it records the adjustments it carried, per movement and per product, so the same correction is never counted twice.
- **Safe closing.** Closing is leased (`closing` status), so two workers cannot close one period at once. If a close crashes partway, the period stays open and is closed again from current data on the next run.

## 5. Snapshots and stability

- `revenue_snapshots` holds one row per period, scope and scope id. Each row carries:
  - the components above;
  - the cohort components;
  - counts of accounts, cohort accounts, customers lost and new customers;
  - GRR and NRR;
  - completeness, in-progress and frozen flags;
  - the sync watermark it was built on;
  - a hash of its inputs.
- **Idempotent recomputing.** The revenue job recomputes open periods every 15 minutes, and soon after an ARR movement, subscription or account event. It writes a snapshot only when its input hash changed, so running it again with the same data changes nothing, not even `computed_at`.
- **What is stable:**
  - a closed period's snapshots never change, whatever the CRM does later;
  - an open period's snapshots change only when the CRM data they rest on changes.

## 6. Currency

Reporting currency is USD (`arr_usd`, converted by the CRM). The CRM keeps each movement's source currency, amount, rate and rate date (PRD 9.5). The CSP reports in USD and does no conversion of its own.

## 7. Access

- **Who can read revenue:** executives, CS leaders, CS managers, CSMs, CS Ops and Sales (ROLE_MAPPING). The CRM grant must also include the COMMERCIAL class and ARR movements. Otherwise the page explains why nothing is shown, and the refusal is audited.
- **All accounts:** people whose grant covers every account see the stored company, segment, CSM and product snapshots.
- **Some accounts:** everyone else sees "Your accounts", and their products, combined from the snapshots of the accounts the CRM lets them see. Company figures are never shown to someone who cannot see every account.

## 8. Test cases

Each case is one period. `accounts` lists each account's starting ARR, its movements in the period (signed as the CRM records them) and any adjustments. `expected` lists the results. Ratios are compared to 6 decimal places, money to the cent. `null` means "Not applicable". In RC-11 the two "accounts" are one product on two accounts, worked out the same way.

| Case | What it checks | GRR | NRR | Ending ARR |
|---|---|---|---|---|
| RC-01 | No movements | 100% | 100% | 100,000 |
| RC-02 | One of two accounts churns | 50% | 50% | 100,000 |
| RC-03 | Contraction on one account, expansion on another | 93.3% | 106.7% | 160,000 |
| RC-04 | A new customer, which also expands, is left out of both ratios | 100% | 100% | 135,000 |
| RC-05 | No cohort: only a new customer | n/a | n/a | 40,000 |
| RC-06 | Expands, then churns everything: the loss is capped at starting ARR | 0% | 0% | 0 |
| RC-07 | Cents and rounding | 66.7% | 66.7% | 22,222.22 |
| RC-08 | A late correction counts in ending ARR, not the ratios | 100% | 100% | 105,000 |
| RC-09 | Mixed portfolio | 80.0% | 91.4% | 345,000 |
| RC-10 | Expansion does not offset contraction in GRR | 90% | 110% | 110,000 |
| RC-11 | One product on two accounts: the account that adds it (a cross-sell) is outside that product's ratios | 100% | 125% | 13,000 |

```json
[
  {"id": "RC-01", "accounts": [{"starting_arr": 100000, "movements": []}],
   "expected": {"grr": 1.0, "nrr": 1.0, "ending_arr": 100000, "new_arr": 0, "churned_logos": 0}},
  {"id": "RC-02", "accounts": [{"starting_arr": 100000, "movements": [{"type": "churn", "arr_usd": -100000}]},
                               {"starting_arr": 100000, "movements": []}],
   "expected": {"grr": 0.5, "nrr": 0.5, "ending_arr": 100000, "new_arr": 0, "churned_logos": 1}},
  {"id": "RC-03", "accounts": [{"starting_arr": 100000, "movements": [{"type": "contraction", "arr_usd": -10000}]},
                               {"starting_arr": 50000, "movements": [{"type": "expansion", "arr_usd": 20000}]}],
   "expected": {"grr": 0.933333, "nrr": 1.066667, "ending_arr": 160000, "new_arr": 0, "churned_logos": 0}},
  {"id": "RC-04", "accounts": [{"starting_arr": 100000, "movements": []},
                               {"starting_arr": 0, "movements": [{"type": "new", "arr_usd": 30000},
                                                                {"type": "expansion", "arr_usd": 5000}]}],
   "expected": {"grr": 1.0, "nrr": 1.0, "ending_arr": 135000, "new_arr": 30000, "expansion_arr": 5000,
                "new_logos": 1, "churned_logos": 0}},
  {"id": "RC-05", "accounts": [{"starting_arr": 0, "movements": [{"type": "new", "arr_usd": 40000}]}],
   "expected": {"grr": null, "nrr": null, "ending_arr": 40000, "new_arr": 40000, "churned_logos": 0}},
  {"id": "RC-06", "accounts": [{"starting_arr": 80000, "movements": [{"type": "expansion", "arr_usd": 20000},
                                                                    {"type": "churn", "arr_usd": -100000}]}],
   "expected": {"grr": 0.0, "nrr": 0.0, "ending_arr": 0, "new_arr": 0, "churned_logos": 1}},
  {"id": "RC-07", "accounts": [{"starting_arr": 33333.33, "movements": [{"type": "contraction", "arr_usd": -11111.11}]}],
   "expected": {"grr": 0.666667, "nrr": 0.666667, "ending_arr": 22222.22, "new_arr": 0, "churned_logos": 0}},
  {"id": "RC-08", "accounts": [{"starting_arr": 100000, "movements": [], "adjustments": 5000}],
   "expected": {"grr": 1.0, "nrr": 1.0, "ending_arr": 105000, "adjustments_arr": 5000, "churned_logos": 0}},
  {"id": "RC-09", "accounts": [{"starting_arr": 100000, "movements": [{"type": "contraction", "arr_usd": -20000}]},
                               {"starting_arr": 50000, "movements": [{"type": "churn", "arr_usd": -50000}]},
                               {"starting_arr": 0, "movements": [{"type": "new", "arr_usd": 25000}]},
                               {"starting_arr": 200000, "movements": [{"type": "expansion", "arr_usd": 40000}]}],
   "expected": {"grr": 0.8, "nrr": 0.914286, "ending_arr": 345000, "new_arr": 25000, "churned_logos": 1,
                "new_logos": 1}},
  {"id": "RC-10", "accounts": [{"starting_arr": 100000, "movements": [{"type": "expansion", "arr_usd": 20000},
                                                                     {"type": "contraction", "arr_usd": -10000}]}],
   "expected": {"grr": 0.9, "nrr": 1.1, "ending_arr": 110000, "new_arr": 0, "churned_logos": 0}},
  {"id": "RC-11", "accounts": [{"starting_arr": 8000, "movements": [{"type": "expansion", "arr_usd": 2000}]},
                               {"starting_arr": 0, "movements": [{"type": "expansion", "arr_usd": 3000}]}],
   "expected": {"grr": 1.0, "nrr": 1.25, "ending_arr": 13000, "expansion_arr": 5000, "cohort_expansion_arr": 2000,
                "new_arr": 0, "accounts": 2, "cohort_accounts": 1}}
]
```
