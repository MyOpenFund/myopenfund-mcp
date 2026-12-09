---
name: company-figures
description: Reported figures of US-listed SEC filers for given years or quarters - revenue, capex, cash flow, debt, margins, ROE, TTM ratios; peers aligned by fiscal year. Use for "X's capex for 2023 and 2024", "revenue over 5 years", "Q4 revenue", "compare margins". Not for raw XBRL tags (raw-xbrl-facts).
metadata:
  kind: base
  version: 0.4.4
---

# Company figures

1. **Identify.** With only a name, call `companies_resolve(query='Alphabet')` and pass the CIK. Several candidates: pick by CIK or ask. A ticker or CIK goes straight into `companies`.
2. **Standard items and ratios come from `companies_fundamentals`**, not `companies_facts`. Example: `companies_fundamentals(companies=['MSFT'], concepts=['capex'], metrics=['capex_intensity'], frequency='annual', period_from='2020-01-01', period_to='2024-12-31')`.
   - `concepts=` keys: `revenue`, `gross_profit`, `operating_income`, `net_income`, `cfo`, `capex`, `buybacks`, `dividends_paid`, `cash`, `debt_total`, `long_term_debt`, `equity`, `eps_diluted`. A wrong key returns `[unknown_concept]` with the valid list.
   - `metrics=` keys (ratios computed for you): `gross_margin`, `operating_margin`, `net_margin`, `roe`, `roic`, `free_cash_flow`, `capex_intensity`, `total_debt`, `net_debt`, `net_debt_to_ebitda`, `current_ratio`. Trailing twelve months: the `_ttm` key (`operating_margin_ttm`, `roe_ttm`), row `ttm` true. `roe`, `roic`, `net_debt_to_ebitda` exist on annual rows only.
   - Total debt: the metric `total_debt` (computed, may be at face value); the concept `debt_total` is the company's own reported total, often missing.
   - There is no metrics-only call: always pass at least one concept, or you get all ~70 concepts.
   - Always pass `frequency` (omitted = every period type mixed): `'annual'` or `'quarterly'` (balance-sheet items like `cash` come at those period ends); `'instant'` = balance sheet only.
3. **Limits.** At most 10 companies per call by default (`[too_many_companies]` otherwise): split larger sets. Rows come in pages. While `next_cursor` is not null, call again with the same arguments plus `cursor=` set to it unchanged. `[warming]` = still fetching from SEC: call again in a few seconds.
4. **Align peers by fiscal year**, not calendar year. Name a fiscal year by the year of its `period_end` (Microsoft FY2024 ends 2024-06-30) and state each company's fiscal year end in the answer (Microsoft June, Apple September).
5. **Growth is not a metric: compute it from rows** of the same frequency and show the formula: YoY = value_t / value_t-1 - 1; CAGR = (last / first)^(1 / years) - 1, years = fiscal years between first and last.
6. **Traps (say them when they apply):**
   - Rows with `derived` set are quarters computed from year-to-date filings (Q4 = FY - 9M), not filed: flag them.
   - `derived` 'ambiguous' = no value, disputed (not unreported): say so, lead with every `candidates` value and its inputs' `filing_ref`; a preference may follow, marked unconfirmed unless a quoted filing passage proves it. A metric row 'ambiguous input' names the disputed quarter in `ambiguous_inputs`.
   - Amazon's `annual` rows also hold trailing-twelve-month values from its 10-Qs (at quarter ends): for fiscal years keep only the December 31 rows.
   - Banks and insurers (known from the name or the filing): EBITDA, net debt, debt with leases, coverage, liquidity and working-capital ratios, gross margin, asset turnover, ROIC and capex intensity are low-information: say so. On this server `sector_relevant` is null on those ratios (true on the others) for every company: it never identifies a bank.
   - `total_payout` is a percentage of free cash flow, not a dollar sum.
   - Values, signs and units as returned: `unit` 'USD' is dollars (scale to millions or billions and say so), '%' is already a percentage, 'x' a multiple, 'days' a number of days, 'USD/shares' dollars per share.
7. **Cite** each figure with its `period_end`, its `filing_ref` and the result's `as_of`. Metric rows have no `filing_ref`: cite the filing of the same company and `period_end`.

Out of scope: prices, returns (use market_prices if available), valuation, consensus estimates, ownership, transcripts and non-SEC issuers are not in these tools; say so and never estimate them.
