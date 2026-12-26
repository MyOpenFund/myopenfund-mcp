---
name: point-in-time
description: What was publicly known about an SEC filer's figures at a past date (as_of), when each value became public (known_at), restatements, filing times (accepted_utc) for backtests and event studies. Use for "as of", "known then", "restated?", "when was it filed". Not for latest figures (company-figures).
metadata:
  kind: base
  version: 0.5.0
---

# Point in time

1. **Pass `as_of`** to `companies_fundamentals` or `companies_facts`: only what was public at that instant comes back (ISO 8601, UTC when no offset; omitted = now). A bare date means midnight UTC, before that day's filings; use `T23:59:59Z` to include them. Example: `companies_fundamentals(companies=['AAPL'], concepts=['revenue'], frequency='annual', period_from='2023-09-01', period_to='2023-09-30', as_of='2024-01-15T23:59:59Z')`.
2. **Always state the `as_of` used** (the result echoes it in `as_of`).
3. **Read on each row:**
   - `known_at` = when that value became public (its filing, `filing_ref`). In a backtest, a value is usable from `known_at`, never from `period_end`.
   - `period_published` (with `period_accession`) = when the row's period was first published. On a `derived` quarter row `known_at` is the latest filing used, often a later one.
4. **Restatement:** run the same call at two `as_of` dates (just after the original filing, and now) and compare `value`, `filing_ref` and `known_at`. A different value = restated: give both, each with its filing. For a raw tag: `companies_facts(companies=['AAPL'], tags=['us-gaap:NetIncomeLoss'], frequency='annual', as_of='2023-01-01T00:00:00Z')`. A later restatement replaces the value only from its own filing date. `conflict` true on a fundamentals row = the candidate tags disagree or a later filing changed the value: say so and compare two `as_of`.
   - An ambiguity (`derived` 'ambiguous') can appear later, when the disagreeing input is published; before that, the quarter has an ordinary derived value.
5. **Event time:** `companies_filings(companies=['NVDA'], forms=['10-Q'], period_from='2024-01-01')`. `accepted_utc` is the moment the filing became public on EDGAR: the event time. `filed` is only the date; `report_date` the period reported on; `period_from`/`period_to` filter `report_date`, not the filing date. `companies_filings` takes no `as_of`.
   - `accepted_is_fallback` true = EDGAR gave no time: `accepted_utc` is 23:59:59 New York on the filing day, a bound. Treat the time as unknown and use the next trading day as the event date; say so.
   - Filing text as of a date: search it with `filed_to='2024-01-31'` (filing-text skill), which keeps what was filed by that day, included (public by the end of it in New York; for a decision before the close, give the day before). `period_to` does not do this: a December report is filed in February.
6. **Answer** with the `as_of`, each value's `known_at` and `filing_ref`, and flag every fallback time.

Out of scope: prices, returns (use market_prices if available), valuation, consensus estimates, ownership, transcripts and non-SEC issuers are not in these tools; say so and never estimate them.
