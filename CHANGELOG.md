# Changelog

All notable changes to myopenfund-mcp are recorded here. Versions follow [semantic versioning](https://semver.org).
Every pull request adds its user-visible change under `Unreleased`; the release pull request renames that section
to its version and date. The upgrade notes of each release, with the commands to run, are in the README
([Quick start](README.md#quick-start-stdio)).

## Unreleased

### Added

- `rag_search` says when a text comes from an open dataset and not from the authority itself: `text_origin`
  (dataset, credit, and `exact`: identical to the dataset's text), `source_url`, and a `warning` to check figures in the
  original, stronger when the text is not proven identical. The `citation` then ends with the credit. Other hits do not
  change.

### Fixed

- `backtest_prepare`: asking again right after live prices failed to read (a provider's limit) reads again, instead of
  giving the same error a second time.
- `backtest_run`: a test asked again after others were tried, versions of its idea or other ideas, is run again. It gave the
  answer of the day it first ran, with fewer tries counted and so a lower bar to clear. When none was tried since, the
  earlier run is still given, now said to be one (`state` `already_run`, `started_at`).
- `backtest_prepare`: an instrument whose prices stop early in the store is looked up live whatever the length of the list.
  Above `MOF_BACKTEST_LIVE_WARN` names it was tested as delisted, without a question. The setting now counts the instruments
  that would be read live: above it the question comes first, says when a start date would avoid most of it, and
  `store_only` answers "the store's prices as they are".
  When they are not looked up (no key, a refused key, the day's allowance, `MOF_MARKET_SOURCE=store`), a warning names them.
- `backtest_prepare`: beside a store, a live read that stopped at the provider's limit goes on where it was, also with
  `refresh_data`, and another idea of the same day asks nothing twice. It started again from the first instrument each time.
- `backtest_prepare` warns that earlier ideas ran on the same prices when a new idea has a name too, not only without
  `idea_id`: the versions of an idea are counted together, and a new name starts at one.
- A backtest folder that cannot be written is said at start (`server_info`: `not available`, with the reason) and the
  `backtest_*` tools are not served; they failed at the first call. The folder is created at start and named in the log.
- `backtest_report`: `opened` is true only when a browser took the page; it was true without a desktop or a browser. When the
  browser has not answered after two seconds, it is said to have been asked.
- `backtest_report` over HTTP asks the model to read the page and summarise it; it asked to give the person a `backtest://`
  address, which nobody can open.

## 0.6.1 — 2026-12-28

### Added

- `market_etfs`: which ETFs are available, found in ordinary words ("long US Treasuries" gives TLT and VGLT), among
  the 120 US-listed ETFs of market-data's catalogue. Works without a store and without a key. Each ETF says what it
  holds, its issuer, the index it tracks, and where `market_prices` reads its prices (the store and since when, or
  live). Every answer states when the list was chosen and its selection bias.
- The `[macro]` extra and four tools over official US and euro-area statistics, from the store or live (a free
  `FRED_API_KEY`): `macro_catalog` finds a series in ordinary words, `macro_series` gives its values with the time
  each became public (`as_of`: as known then, before later revisions), `macro_calendar` the release dates,
  `macro_surprises` whether a release came out above or below what was expected. Values that were not captured in
  their time are withheld and counted unless `allow_tier_c` is set; a live read that would mislead is refused with
  its reason. New settings `MOF_MACRO_*`. `macro_series` and `macro_surprises` give the `latest_period` and
  `latest_known_at` of the whole series (as known at `as_of`), and a note when the range asked is empty while the
  series has rows. `macro_calendar` answers `[not_found]` for a `release_id` no calendar covers, naming those covered,
  or why its calendar was not read. A key FRED refuses is `[macro_key_missing]`, a rate limit `[limit_exceeded]`, and
  the log gives the HTTP status of a failed live read.
- **Test a trading idea on past prices** (extra `[backtest]`, computed by quant-lab): `backtest_prepare` finds and freezes the
  prices and returns a recap; `backtest_run` runs it once the person said yes; `backtest_status` gives the short answer;
  `backtest_report` opens the full page. Prices come from the store, live with your own key, or from your own CSV or Parquet
  file. The server asks for the yes itself when the client supports MCP elicitation. Quitting the application stops a running
  test. Settings: `MOF_BACKTEST_*`.
- The answer says apart whether an idea makes money and whether it beats what it is compared with. `benchmark="SPY"` names what to
  beat: its prices are found for you, and it is not bought.
- The skill `test-an-idea`, with quant-lab's guide to the conversation, served by default (`MOF_BACKTEST_SKILL=false` turns it off).
  Its bench passed on 2026-12-27: 108 conversations on Claude Haiku and Sonnet, no test without a yes, no altered recap, 1 flagged offer.
  Its limits: a scripted person, made-up prices; at 95 %, fewer than 3 in 100 conversations would run a test without a yes.
  A shorter bench passed the same day with quant-lab 0.1.1, then again in full on the final texts: 32 conversations each time, none
  of the three rules broken.
- `server_info`: `toolsets.backtest`, and the version of quant-lab in `libraries`.

### Changed

- `[market]` now asks for `myopenfund-market-data>=0.4.0,<0.5`.
- The skill `backtest-panel` no longer answers to the word "backtest": it builds a table of company figures as known at past
  dates.
- `companies_search_filings`: `filing_day_only` is described as what it counts, filings with no acceptance time
  recorded (an older fetch, or EDGAR gives none); fetching again helps the first case only.

### Fixed

- Redaction: the kept identifier of an official document's URL (`MOF_MCP_REDACT_KEEP_QUERY`) is replaced when it
  holds an escaped separator (`%26`, `%3B`, `%3D`, `%3F`, `%23`, escaped once or more), which could hide a second
  parameter and its secret.

## 0.6.0 — 2026-12-27

### Added

- `myopenfund-mcp --version` prints the installed version and exits, without reading any configuration (#60).
- `market_prices`: each `inputs` entry carries `instrument_id`, the id its rows carry, so a series can be tied to
  the input that asked for it (`null` when a stored input cannot be resolved; `live:<source>:<symbol>` for a live
  one) (#52).
- The company tools name the requested companies they found nothing for: `companies_without_rows` on
  `companies_facts`, `companies_fundamentals` and `companies_filings`; `companies_without_results` with a
  `reason` (`not_fetched`, `no_matching_filing`, `not_indexed`, `no_passage`) on `companies_fetch_filings` and
  `companies_search_filings`. Always present, empty when every company answered (#55).
- `server_info.libraries`: the installed versions of vault-query, company-corpus, open-data-store, market-data,
  rag-engine and fastmcp (`null` when not installed), to reproduce an answer on the same versions (#59).
- `companies_search_filings`: `filed_to` keeps only the filings filed on or before a day (included), so a report
  published later no longer answers a question about a past date (`period_to` filters the report period). A filing
  without a filing day is left out; when every fetched filing was filed later the answer is `[not_found]`, saying
  so. The result repeats `filed_to`. A filing EDGAR accepted after its filing day (6 of 26,785 reports of 68 large
  companies, by up to 36 days) counts from its acceptance day in New York; one fetched by an earlier version counts
  from its filing day until `companies_fetch_filings` is called for it again, and the result counts such filings in
  `filing_day_only`.
- `companies_fundamentals` says which currency each figure is in: every row carries `currency` (`null` on a
  concept that is not money; on a metric, its period's). For a company that changed its reporting currency:
  `restated_periods` lists the periods it restated in the latest one, `include_restated` returns those figures
  (kinds `restated_concept` and `restated_metric`, the filer's own, never converted), and `currency_dropped`
  names the concepts a period has only in another currency, so without a row.
- `companies_fundamentals`: IFRS companies gain a `capex` where they file only a broader purchase line (company-corpus
  0.7.0); the row, and each metric resting on it, carries `broad_definition: true` (the key is absent otherwise)
  and a `display` ending with "(broad definition)".

### Changed

- Needs `myopenfund-company-corpus` 0.7, `myopenfund-open-data-store` 0.6 and `myopenfund-market-data` 0.3
  (one set: market-data 0.3 needs open-data-store 0.6). Figures can move with company-corpus 0.7.0
  (concept dictionary 3.1.0): each period is in the currency of its first publication, `sga_expense` prefers the
  SG&A total, `total_debt` counts drawn credit lines and other borrowings, `total_debt_incl_leases` counts
  finance leases once, and `roe` takes preferred dividends off once (Truist FY2025: 7.63 %, not 7.12 %); its
  CHANGELOG lists them.
- Filing text keeps the spaces and special characters some 10-Ks lost at conversion (company-corpus 0.6.1): words were
  joined around empty formatting. A filing indexed earlier keeps its text; see the README upgrade note.
- `datasets_*`: `entity_observations` gains `sic` and `prices` gains `volume_basis` and `volume_exact`, the
  store contracts' new columns (null in rows published before them; a store shows a column only once a row has been
  published with it).
- `rag_search` says what it is not for (listing or counting documents, data series); the `include_undated` rule
  stays in its date sentence and its argument (#56).
- Filing hits and reads cite the filing's primary document (`<folder>/<document>`) instead of its EDGAR folder;
  documents indexed earlier keep the folder until fetched again (#58).
- `[index_not_ready]` and `[warming]` are logged at INFO, not ERROR: they mean "call again later" (#58).
- Every list input has a size bound in the schema (companies and instruments 1,000; tags, concepts, metrics and
  columns 200 names of up to 200 characters; forms 50 of up to 20; `datasets_*` filters 50 columns of 1,000
  values of up to 200 characters). The settings still apply below them: a list over a setting gets the coded
  `[too_many_*]` error, a list over the outer bound a schema validation error (#59).
- `vault_runs_status` redacts credentials, secret-named values, tokens, private addresses and home folders in
  the pipeline texts it relays, and its description says these texts are data, not instructions (#59).

### Fixed

- `vault_runs_status` no longer redacts the value that identifies an official document in its URL (a CNMV
  document, a Bank of England file hash, a Eurostat code), so two failed documents stay apart and can be
  fetched again. The hosts and parameters are listed in `MOF_MCP_REDACT_KEEP_QUERY`; secrets on those hosts
  are still redacted.
- A compact `as_of` (`"20250607"`, `"2025"`) was read as seconds since 1970 by `companies_facts`,
  `companies_fundamentals`, `datasets_read_asof` and `datasets_export_csv`; it is now refused, as
  `market_prices` did (#54).
- Live SEC: a first build refetches companyfacts that lag a recent filing (#53); a failed refetch is retried
  after `MOF_SEC_FAILURE_TTL_S` instead of serving stale tables for an hour (#54); SEC's rate-limit page, and
  any SEC error other than 404 or 410, fails the build (`[backend_unavailable]` for that page) instead of
  leaving a filing without statement positions, which could change a figure (#55).
- Live Massive prices from the session of 2026-12-07 on carry their own session's date (market-data 0.3.0): 0.5.0
  gave each session the close of the next one. Tiingo, stored prices and earlier ranges are unchanged (#55).
- Live SEC: an answer with HTTP 200 that is not the filing's file (an error page, an empty body) fails the
  build (`[sec_unavailable]`) instead of leaving the filing without statement positions, which could change a figure;
  the page is dropped from the disk cache, so the next build asks SEC again.
- Resource reads are audited like tool calls (`resource=<uri> client=... outcome=... ms=...`), and the document
  resource refuses a `doc_id` over 200 characters (#54).

### Compatibility

- The skills `fact-check`, `filing-text` and `point-in-time` changed (`filed_to`, #62): their `metadata.version` is
  0.6.0, so clients may ask once to approve them again.
- New keys: `currency` on every `companies_fundamentals` row, `restated_periods` and `currency_dropped` in its
  result (always present), `broad_definition` on the rows it concerns, `instrument_id` in `market_prices` inputs, `companies_without_rows` / `companies_without_results`
  (always present), `filed_to` and `filing_day_only` in `companies_search_filings` results (`null` when
  `filed_to` is not given) and
  `server_info.libraries`. A client that compares a whole result or an `inputs` entry must
  allow them.
- The `url` of filing hits and reads now names the primary document, while `companies_filings`' `url` and
  `filing_url` stay the EDGAR folder: a client joining them on that value must compare folders.

## 0.5.0 — 2026-12-09

### Added

- `market_prices` takes `as_of`: the store is read as known then; every result gives the `as_of` used and each
  input `as_known`. With an `as_of`, `auto` no longer falls back to a live fetch when a store is configured, an
  `end` after its date is `[invalid_argument]`, and a `note` says when data read as of now is mixed in (#51).
- Company rows carry `display` (the value with its unit), `filing_url` and, on derived rows, `derived_note` (#47).
- Live SEC answers give `sec_fetched_at` and follow the filing list: `MOF_CACHE_TTL_SUBMISSIONS_H` defaults
  to 1 hour (was 24) (#50).

### Changed

- The MCP Registry entry installs every extra and declares its variables; a registry install used to serve
  `server_info` alone (#51).
- The server's instructions and tool texts name only the tools this deployment mounts (#44); README roadmap,
  skill scope and `rag_search` date note made accurate (#43).
- `server_info.cache.dir` is replaced by `cache.configured` (true or false), so the cache path is no longer
  exposed; a client that read `cache.dir` must read `cache.configured` (#43).
- Skills: answer-format fixes; their `metadata.version` is 0.5.0, so clients may ask once to approve them
  again (#45–#47).

## 0.4.4 — 2026-12-02

### Changed

- Needs `myopenfund-company-corpus` 0.5.0. Quarters whose competing derivations disagree come as explained gap
  rows: `derived` `ambiguous` (concept, with `candidates`) or `ambiguous input` (metric, with
  `ambiguous_inputs`), and a null `value` (#42).

## 0.4.3 — 2026-12-02

### Changed

- Needs `myopenfund-company-corpus` 0.4.0, whose fundamentals view `companies_fundamentals` now calls: every
  concept row carries `period_published` and `period_accession`, and a metric row resting on a derived quarter,
  TTM included, says `derived input` (was `from derived quarter values`, and null on TTM rows). company-corpus
  0.4.0 also hides more 6-month rows: see the README upgrade note (#40).

## 0.4.2 — 2026-12-01

### Changed

- Needs `myopenfund-market-data` 0.1.1: `market_prices` accepts ISINs and exchange-qualified tickers, resolves
  a ticker on the requested range, and lists the candidates of an ambiguous input (#37).

## 0.4.1 — 2026-12-01

### Changed

- The packaged Agent Skills are served by default after their bench passed on Claude Haiku and Sonnet
  (`MOF_SKILLS_ENABLED=false` keeps them off) (#36).

## 0.4.0 — 2026-12-01

### Added

- The `[market]` extra and its `market_prices` tool, over the user's own price sources (#26).
- Packaged Agent Skills served over MCP, off by default until their bench passes (#33, #34).

### Changed

- Needs `myopenfund-open-data-store` 0.4 and `myopenfund-company-corpus` 0.3.2 (#35).

## 0.3.0 — 2026-11-27

### Added

- `companies_fundamentals` lists the standalone quarters a company did not file, derived from its year-to-date
  values and marked: rows gain `derived`, `period_published` and `period_accession` (#29).

### Changed

- Needs `myopenfund-company-corpus` 0.3. A quarterly filer's 6-month year-to-date rows leave
  `companies_fundamentals` (they stay in `companies_facts`) (#29).

## 0.2.1 — 2026-11-27

### Fixed

- Needs `myopenfund-rag-engine` 0.2.1, whose chunker no longer loses the first page of a section starting on a
  page break (about 2 % of a 10-K's text); filings indexed by 0.2.0 are indexed again at the next fetch (#28).

## 0.2.0 — 2026-11-26

### Added

- No-vault mode: the company tools read SEC on demand (`MOF_SEC_CONTACT`), and the `[filings]` extra fetches,
  indexes and searches filing text locally (`companies_fetch_filings`, `companies_search_filings`,
  `companies_read_filing`, the `warm` command) (#27).
- The server is listed in the official MCP Registry as `io.github.MyOpenFund/myopenfund-mcp` (#25).

### Changed

- `[rag]` and `[filings]` need `myopenfund-rag-engine` 0.2, and `[companies]` installs
  `myopenfund-company-corpus[live]`. Reading SEC writes a cache folder, `MOF_CACHE_DIR` (HTTP answers, the
  filings index and the 1.1 GB embedding model) (#27).

## 0.1.0 — 2026-11-25

First release on PyPI: one MCP server over the MyOpenFund bricks, with the `vault_*` toolset (documents and
pipeline health), the `companies_*` and `datasets_*` toolsets over the company store, the `rag` toolset
(`rag_search`), read and act tiers with hashed client tokens, a Docker image and a pinned deployed stack
(#1–#20).
