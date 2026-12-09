---
name: raw-xbrl-facts
description: Raw XBRL facts exactly as filed (any us-gaap tag or company extension tag) with companies_facts, for a line item no standard concept covers, e.g. remaining performance obligations or a company KPI. Use only when company-figures has no concept for it. Not for revenue, capex, debt or ratios.
metadata:
  kind: base
  version: 0.5.0
---

# Raw XBRL facts

1. **Last resort.** First check that no `companies_fundamentals` concept fits (its `[unknown_concept]` error lists them all). Standard concepts are cleaned and comparable across companies; raw tags are not.
2. **Tag known:** pass it as filed, `namespace:Tag`: `companies_facts(companies=['MSFT'], tags=['us-gaap:RevenueRemainingPerformanceObligation'], period_from='2022-01-01')`.
3. **Tag unknown:** there is no tag search. Call without `tags=` on one period end (no `frequency`, so balance-sheet values come too), then read the `original_tag` of the rows: `companies_facts(companies=['MSFT'], period_from='2024-06-30', period_to='2024-06-30', limit=200)`. While `next_cursor` is not null, call again with the same arguments plus `cursor=` set to it unchanged. Then call again with `tags=[...]` over the full window.
4. **Company extension tags** carry the company's own prefix (`msft:` for Microsoft): they exist only for that company. Never compare an extension tag across companies; a peer reports the same idea under another tag, or not at all.
5. **Rows are raw:** `valid_date` is the period end; `frequency` is the filed period ('instant' = balance sheet, 'ytd9' = 9-month year-to-date); no derived quarters; the same number may appear under several tags. `known_at` and `filing_ref` say when and where it was filed; `as_of` works as in the point-in-time skill.
6. **Segments** (e.g. Azure revenue, segment margins) are often not in these rows, which carry no segment axis: they are only in the filing text. Use the `filing-text` skill and quote the filing instead of guessing.
7. **Ambiguous quarter** (`candidates`): open each candidate's inputs with `companies_facts` using the input's `original_tag` and period, then compare the filed values.
8. **Cite** the tag, `value`, `unit`, `valid_date` and `filing_ref`; say it is a raw filed value.

Out of scope: prices, returns (use market_prices if available), valuation, consensus estimates, ownership, transcripts and non-SEC issuers are not in these tools; say so and never estimate them.
