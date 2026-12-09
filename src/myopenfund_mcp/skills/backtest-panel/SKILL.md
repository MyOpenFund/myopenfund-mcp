---
name: backtest-panel
description: Point-in-time panel for a backtest - company x period x concept or ratio as known at an as_of date (or one per rebalancing date), event times (accepted_utc), restatements kept out, reproducibility note. Use for "backtest", "panel as of", "no look-ahead". Not for today's figures (company-figures).
metadata:
  kind: recipe
  version: 0.4.4
---

# Backtest panel

**When:** the user wants figures of several companies over several periods exactly as they were publicly known at a past date (or at each rebalancing date), to feed a backtest without look-ahead. Replace the tickers, concepts and dates below with the user's.

## Steps

1. **Size check first, before any other call (this skill's default threshold: 10 companies × 20 quarters).** Count the companies and the quarters asked (a year counts 4 quarters). If there are **more than 10 companies, or more than 20 quarters, stop: make no tool call at all** (not even `companies_resolve`, nor batches of 10, however small the data looks). Example: 12 companies × 8 quarters is above (12 > 10): no calls. Say instead that a panel this size belongs in the store libraries, not in a loop of tool calls: company-corpus (PyPI `myopenfund-company-corpus`, the concepts and ratios these tools return) over open-data-store (`myopenfund-open-data-store`), read at the same `as_of`; offer a sample within the threshold to run here. Each rebalancing date is a separate panel: keep dates × companies small too.
2. **Identify.** With only a name: `companies_resolve(query='Microsoft')`; take the CIK (several candidates: pick by CIK or ask).
3. **Fix the `as_of`.** The rebalancing instant, ISO 8601 UTC. A bare date means midnight UTC, before that day's filings; to include them write `T23:59:59Z`. Never leave `as_of` out (omitted = now = look-ahead).
4. **Panel.** At most 10 companies per call by default (`[too_many_companies]` otherwise): split larger sets. There is no metrics-only call: always pass at least one concept, or you get all ~70 concepts. `companies_fundamentals(companies=['MSFT', 'AAPL', 'NVDA'], concepts=['revenue', 'net_income'], metrics=['operating_margin'], frequency='quarterly', period_from='2022-01-01', period_to='2023-12-31', as_of='2024-03-01T23:59:59Z')`. While `next_cursor` is not null, call again with the same arguments plus `cursor=` set to it unchanged.
   - Keep from the result: `as_of` (echoed) and `dictionary_version` (top-level field: the version of company-corpus's concept dictionary that mapped the tags; null when no concept row came back).
   - Keep per row: `cik`, `period_end`, `key`, `value`, `display`, `derived`, `derived_note`, `filing_url`, `source`; on concept rows also `known_at`, `filing_ref`, `period_published`, `conflict` (metric rows have none: see Traps).
5. **Event times.** `companies_filings(companies=['MSFT', 'AAPL', 'NVDA'], forms=['10-Q', '10-K'], period_from='2022-01-01')` (page with `next_cursor` as above). It takes no `as_of`: drop rows whose `accepted_utc` is after your `as_of`. Match each figure's `filing_ref` to a row's `accession`; take its `accepted_utc` (the moment it became public on EDGAR), `accepted_is_fallback` and `url`.
6. **Restatement check (optional, if context allows).** The same call without `as_of` (now). A `value` that differs = restated later: the panel keeps the value at your `as_of`; report the later one next to it with its `filing_ref` and `known_at`.
7. **Several rebalancing dates:** repeat step 4 once per date with its own `as_of`; never reuse one date's panel for another.

## Output (these sections, in this order)

1. **Panel:** one row per company × `period_end` × item: value (the row's `display`, copied), `known_at`, `filing_ref`, `accepted_utc` (for a metric, those taken from its concept rows). Mark derived rows (`derived_note`), fallback times.
2. **Flags:** every `accepted_is_fallback` row, every `derived` row, every `conflict` row, every restatement found (value at `as_of` vs now, each with its filing), every missing value ("not reported"), every `derived` 'ambiguous' / 'ambiguous input' cell (disputed).
3. **Reproducibility note:** one line each for the exact `as_of` and the `dictionary_version` value, then the calls made with their arguments, the event times used (`accepted_utc`), `source` (store or sec_live) of each company, and the server `version` and the company store's last publication (when shown) from `server_info()`.

## Traps (say them in the answer when they apply)

- A value is usable from its `known_at` (or the filing's `accepted_utc`), never from `period_end`.
- Metric rows have no `known_at` or `filing_ref`: use the latest `known_at` (and its `filing_ref`) of the same company's concept rows at that `period_end`, and say so.
- `derived` set = a quarter computed from year-to-date filings, not filed: its `known_at` is the latest filing used; `period_published` says when the period was first published. On a metric row, 'derived input' = the ratio (TTM included) rests on such a quarter.
- `accepted_is_fallback` true = EDGAR gave no time: `accepted_utc` is 23:59:59 New York on the filing day, a bound. Treat the time as unknown and use the next trading day as the event date.
- An ambiguous cell (no value) stays empty and flagged, never filled with a `candidates` value.
- `conflict` true = candidate tags disagree or a later filing changed the value: say so, compare two `as_of`.
- Fiscal quarters are not calendar quarters: align by `period_end` and state each company's fiscal year end.
- `source` sec_live = read from SEC now, filtered to `as_of`; store = a published batch: say which, for reproducibility.
- Banks and insurers (known from the name or the filing): EBITDA, net debt, debt with leases, coverage, liquidity and working-capital ratios, gross margin, asset turnover, ROIC and capex intensity are low-information: say so. On this server `sector_relevant` is null on those ratios (true on the others) for every company: it never identifies a bank.

Out of scope: prices, returns (use market_prices if available), valuation, consensus estimates, ownership, transcripts and non-SEC issuers are not in these tools; say so and never estimate them.
