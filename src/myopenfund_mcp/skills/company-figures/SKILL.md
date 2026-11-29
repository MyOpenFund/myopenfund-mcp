---
name: company-figures
description: Standard financials of SEC filers (revenue, capex, cash flow, debt, margins, ROE, TTM ratios) with companies_fundamentals; peers aligned by fiscal year; growth computed from rows. Use for any figure, trend or ratio question on US-listed companies. Not for raw XBRL tags (raw-xbrl-facts).
metadata:
  kind: base
  version: 0.3.0
---

# Company figures

1. **Identify.** With only a name, call `companies_resolve(query='Alphabet')` and pass the CIK. Several candidates = ambiguous: pick by CIK or ask. A ticker or CIK goes straight into `companies`.
2. **Standard items and ratios come from `companies_fundamentals`**, not `companies_facts`. Example: `companies_fundamentals(companies=['MSFT'], concepts=['capex'], frequency='annual', period_from='2020-01-01', period_to='2024-12-31')`.
   - `concepts=` keys: `revenue`, `gross_profit`, `operating_income`, `net_income`, `cfo`, `capex`, `buybacks`, `dividends_paid`, `cash`, `debt_total` (as reported), `long_term_debt`, `equity`, `eps_diluted`. A wrong key returns `[unknown_concept]` with the valid list.
   - `metrics=` keys (ratios computed for you): `gross_margin`, `operating_margin`, `net_margin`, `roe`, `roic`, `free_cash_flow`, `capex_intensity`, `total_debt`, `net_debt`, `net_debt_to_ebitda`, `current_ratio`. Trailing twelve months: the `_ttm` key (`operating_margin_ttm`, `roe_ttm`), row `ttm` true. `roe`, `roic`, `net_debt_to_ebitda` exist on annual rows only.
   - Omitting `concepts` returns every concept: when you want ratios only, still pass the concepts you need, e.g. `companies_fundamentals(companies=['MSFT', 'GOOGL', 'AMZN'], concepts=['revenue'], metrics=['capex_intensity'], frequency='annual', period_from='2022-01-01')`.
   - Always pass `frequency` (omitted = every period type mixed): `'annual'` or `'quarterly'` (balance-sheet items like `cash` come at those period ends); `'instant'` = balance sheet only.
3. **Limits.** At most 10 companies per call: split larger peer sets. Rows come in pages: while `next_cursor` is not null, call again with the same arguments plus `cursor=` set to it unchanged. `[warming]` = still fetching from SEC: call again in a few seconds.
4. **Align peers by fiscal year**, not calendar year. Name a fiscal year by the year of its `period_end` (Microsoft FY2024 ends 2024-06-30) and state each company's fiscal year end in the answer (Microsoft June, Apple September).
5. **Growth is not a metric: compute it from rows** of the same frequency and show the formula: YoY = value_t / value_t-1 - 1; CAGR = (last / first)^(1 / years) - 1, years = fiscal years between first and last.
6. **Traps (say them when they apply):**
   - Rows with `derived` set are quarters computed from year-to-date filings (Q4 = FY - 9M), not filed: flag them.
   - Amazon's `annual` rows also hold trailing-twelve-month values from its 10-Qs (at quarter ends): for fiscal years keep only the December 31 rows.
   - `sector_relevant` null = the store does not know the sector (true of every company): it never tells you a company is a bank. For banks and insurers (known from the name or the filing), treat debt, EBITDA, interest-coverage and liquidity ratios as low-information and say so.
   - `total_payout` is a percentage of free cash flow, not a dollar sum; `total_debt` may be at face value.
   - Values, signs and units as returned: `unit` 'USD' is dollars (scale to millions or billions and say so), '%' is already a percentage, 'x' a multiple.
7. **Cite** each figure with its `period_end`, the `filing_ref` of concept rows (metric rows have none) and the result's `as_of`.

Out of scope: prices, returns, valuation, consensus estimates, ownership, transcripts and non-SEC issuers are not in these tools; say so and never estimate them.
