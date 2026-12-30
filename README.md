# myopenfund-mcp

Created and maintained by [Marc Jeulin](https://github.com/jeulinmarc), part of [MyOpenFund](https://github.com/MyOpenFund).

<!-- mcp-name: io.github.myopenfund/myopenfund-mcp -->
<!-- mcp-name: io.github.MyOpenFund/myopenfund-mcp -->

Ask your AI assistant about companies, official statistics and markets, and get answers from the sources, with their
dates. This is one [MCP](https://modelcontextprotocol.io) server: it gives any MCP client (a desktop assistant, a coding agent,
your own agent, a local model) the tools to look things up, and short instructions (skills) on using them well.

| You can ask | It uses | You need |
|---|---|---|
| "How have the big cloud providers financed their AI spending since 2022? Quote their annual reports." | What companies filed with the SEC: figures and text | Your name and e-mail, for the SEC |
| "Which ETFs hold long US Treasuries?" | A list of 120 US-listed ETFs, in ordinary words | Nothing |
| "What was SPY's total return since January?" | Daily prices | A Tiingo key, free |
| "What was US unemployment as known in April 2020, before the revisions?" | Official statistics, as known at each date | A FRED key, free; nothing for euro area series |
| "Would holding SPY only above its 20-day average have worked?" | A test of the idea on past prices | A Tiingo key, free, or your own file of prices |
| "What did the central banks say about wages?" | Official documents and their text | A database of documents ([Quick start](https://github.com/MyOpenFund/myopenfund-mcp#quick-start-stdio)) |

No question needs a store or a database, except the last one. If you run them, the same tools read them first.

> **MyOpenFund manages nobody's money and gives no investment advice.** This server returns documents, facts and prices with
> where they come from, and tests on the past. What you do with them is your decision.

- Two transports, same code: **stdio** for local use, **Streamable HTTP** (bearer tokens) in a Docker image.
- Host-agnostic: the same image runs on a laptop, on a host on a private network or on a cloud VM;
  everything deployment-specific comes from `MOF_*` environment variables.
- Deterministic: no tool needs a hosted LLM (see [Local models](https://github.com/MyOpenFund/myopenfund-mcp#local-models)).

## Contents

- [Install everything](https://github.com/MyOpenFund/myopenfund-mcp#install-everything)
- [Try it at home, without any infrastructure](https://github.com/MyOpenFund/myopenfund-mcp#try-it-at-home-without-any-infrastructure)
- [Test a trading idea, with one free key](https://github.com/MyOpenFund/myopenfund-mcp#test-a-trading-idea-with-one-free-key)
- [Quick start (stdio)](https://github.com/MyOpenFund/myopenfund-mcp#quick-start-stdio)
- [HTTP deployment](https://github.com/MyOpenFund/myopenfund-mcp#http-deployment)
- [Deploying the rag toolset](https://github.com/MyOpenFund/myopenfund-mcp#deploying-the-rag-toolset)
- [Tools](https://github.com/MyOpenFund/myopenfund-mcp#tools)
- [Skills](https://github.com/MyOpenFund/myopenfund-mcp#skills)
- [Errors](https://github.com/MyOpenFund/myopenfund-mcp#errors)
- [Tiers and tokens](https://github.com/MyOpenFund/myopenfund-mcp#tiers-and-tokens)
- [Configuration and limits](https://github.com/MyOpenFund/myopenfund-mcp#configuration-and-limits)
- [Local models](https://github.com/MyOpenFund/myopenfund-mcp#local-models)
- [Roadmap](https://github.com/MyOpenFund/myopenfund-mcp#roadmap)
- [Development](https://github.com/MyOpenFund/myopenfund-mcp#development)

## Install everything

With [uv](https://docs.astral.sh/uv/) (it brings Python 3.12+ if you have none) and an MCP client that reads an `mcpServers`
block (Claude Desktop, Claude Code's `.mcp.json`, and most others):

```json
{
  "mcpServers": {
    "myopenfund": {
      "command": "uvx",
      "args": ["--from", "myopenfund-mcp[vault,companies,rag,filings,market,macro,backtest]", "myopenfund-mcp", "serve"],
      "env": {
        "MOF_SEC_CONTACT": "Your Name your.email@example.com",
        "TIINGO_API_KEY": "your-own-key",
        "FRED_API_KEY": "your-own-key"
      }
    }
  }
}
```

The first start installs about 1 GB, so your client may give up before it ends: run the command once by hand, or keep only
the parts you want between the brackets. Leave out the keys you do not have.

| Setting | For | Where to get it |
|---|---|---|
| `MOF_SEC_CONTACT` | Company figures and filings | Your own name and e-mail: the SEC asks for them, and only the SEC receives them |
| `TIINGO_API_KEY` | Live prices, and tests of trading ideas | A free account on [tiingo.com](https://www.tiingo.com) |
| `FRED_API_KEY` | Live US statistics | A free key on [fred.stlouisfed.org](https://fred.stlouisfed.org/docs/api/api_key.html) |
| `MACRO_DATA_CONTACT_EMAIL` | The release dates of US jobs and prices (CPI) | Your own e-mail, sent to the BLS only |

A key stays in this file, on your machine. Never type one in a conversation: no tool takes one.

**What is mounted.** Prices, ETFs, statistics and tests of ideas are there as soon as their part (extra) is installed. The other
tools also need their setting. `server_info` says what is on. A setting whose extra is missing stops the server at the start,
with an error that names it.

## Try it at home, without any infrastructure

No database, no store, no server to run: the company tools read the SEC's public EDGAR data directly,
keep what they fetch in a cache folder on your machine, and search the filings with a small embedding
model that runs locally. You need Python 3.12+ (through [uv](https://docs.astral.sh/uv/)), an MCP
client, and about 2 GB of free disk space and memory for the model.

**1. Install and run.** Straight from PyPI, nothing to clone (the MCP client runs it for you, see step 2):

```bash
uvx --from "myopenfund-mcp[companies,filings]" myopenfund-mcp serve
```

or install it in a virtual environment:

```bash
python -m venv .venv
.venv/bin/pip install "myopenfund-mcp[companies,filings]"
```

**2. Add it to your assistant and give your own SEC contact.** In an MCP client that reads an `mcpServers`
block (Claude Desktop, Claude Code's `.mcp.json`, and most others):

```json
{
  "mcpServers": {
    "myopenfund": {
      "command": "uvx",
      "args": ["--from", "myopenfund-mcp[companies,filings]", "myopenfund-mcp", "serve"],
      "env": { "MOF_SEC_CONTACT": "Your Name your.email@example.com" }
    }
  }
}
```

Replace the placeholder with your own name and e-mail. The SEC's fair-access rules ask every automated
client to identify who is behind it, and it blocks the ones that do not. The value stays on your machine:
it is sent only to sec.gov, in the `User-Agent` of each request, and it is never logged, shown in a tool
result or put in an error. Without it the company tools are not mounted. Over stdio there is no token and
nothing listens on the network.

**3. Ask a question.** The scenario the MyOpenFund README suggests:

> Since 2022, how have the big cloud providers financed their AI spending? Show me their capital
> expenditure and their debt quarter by quarter, how their shares performed after each annual report, and
> quote what each one says about it.

The assistant resolves the companies (`companies_resolve`), reads their capital expenditure and debt
(`companies_fundamentals`, `companies_facts`), gets the date each annual report became public
(`companies_filings`, the `accepted_utc` of each 10-K is the event date), and quotes the reports
(`companies_fetch_filings`, then `companies_search_filings` and `companies_read_filing`). For "how the
shares performed", `market_prices` gives their daily prices or a total-return index around each event date,
fetched live with your own key (step 4 below).

**4. Share prices (optional).** Add the `market` extra and your own free Tiingo key (from tiingo.com: the
free plan has a deep daily history, 50 requests an hour and 1,000 a day). In the `mcpServers` block above,
`--from` becomes `myopenfund-mcp[companies,filings,market]`
and `env` gains `"TIINGO_API_KEY": "<your key>"`. The key stays in the server's process: it is never a tool
argument, never logged and never shown. What you may do with the prices is the provider's licence: see
[Market prices](https://github.com/MyOpenFund/myopenfund-mcp#market-prices).

### What is fetched, and where it is kept

- **Facts and filing lists** come from SEC's `companyfacts` and `submissions` endpoints, at most
  `MOF_SEC_MAX_RPS` requests per second (SEC's own limit is 10). Filings come from SEC's archive and are
  converted to text, then split into passages and embedded locally.
- **Everything is cached** under `MOF_CACHE_DIR` (default: `~/.cache/myopenfund-mcp` on Linux,
  `~/Library/Caches/myopenfund-mcp` on macOS, `%LOCALAPPDATA%\myopenfund-mcp` on Windows): HTTP answers,
  the local filings index and the model. Filing lists are reused for 1 hour (`MOF_CACHE_TTL_SUBMISSIONS_H`),
  company facts for 24 hours (`MOF_CACHE_TTL_COMPANYFACTS_H`) unless the filing list shows a newer 10-K, 10-Q, 20-F or 40-F,
  which fetches them again; the HTTP part is capped at
  `MOF_CACHE_MAX_GB` (20 GB), the model and the index are never evicted. Delete the folder to start over.
- **One server per cache folder.** The filings index is locked by the process that opened it: a second
  MCP server, or `warm`, on the same `MOF_CACHE_DIR` answers `[index_unavailable]` for the filings tools
  (the other tools work). Give each its own `MOF_CACHE_DIR`, or stop the first.
- **Upgrading from an earlier build.** The index folder under `<MOF_CACHE_DIR>/index/` is named after the
  model and the chunker version; folders written by an earlier chunker (a chunker version not ending
  `ttl2-fm1`: before the chunk titles stated the period, or before 0.2.1) are no longer read: their
  documents are fetched and indexed again, and the old folders are orphaned, safe to delete.
- **The embedding model is downloaded once, at the first fetch of filings**: about 1.1 GB, pinned to one
  revision. Later runs read it from the cache. No other model or data file is downloaded.
- **`MOF_CACHE=off`** keeps no HTTP entries and no index between runs: they live in a temporary folder
  removed at exit, so `warm` refuses to run. The model files (1.1 GB) still stay in the persistent cache
  folder, which is created even with `off`, so the model is not downloaded again. Use it for a throwaway
  test only.

### Where each company is read from (`MOF_COMPANIES_SOURCE`)

`auto` (the default) uses your own company store when you have one and SEC otherwise; with no store
configured, as here, everything comes from SEC. `store` reads only the store, `sec` only SEC (needs
`MOF_SEC_CONTACT`). Every row of a company tool says its `source` (`store` or `sec_live`) and, when the choice
needs explaining, a `reason` (for example `freshness_unchecked`: SEC could not be asked, so the store's
answer is not checked for freshness). A `sec_live` row also says `sec_fetched_at`: when the SEC files it was
computed from (company facts, filing list) were fetched, the oldest of them, from SEC or from the cache; `as_of`
remains the instant the rows are filtered at. A store is optional: if you run one, point `MOF_COMPANIES_CATALOG` and
`MOF_COMPANIES_DATA_ROOT` at it (see [Companies and datasets](https://github.com/MyOpenFund/myopenfund-mcp#companies-and-datasets)).

### How long it takes

The first question about a filing is slow because the filing is downloaded, converted and embedded on your
machine; later questions about it are answered from the index. Measured on 4 CPU cores in a container
(2026-11, Microsoft, Amazon, Alphabet, Meta and Oracle, their 22 10-Ks since 2022):

| Step | Time |
|---|---|
| Embedding model download (once, 1.1 GB) | 18 s on a fast connection; minutes on a home one |
| Facts (`companies_fundamentals`), first call for a company | 17 to 26 s; later calls under 1 s |
| One 10-K downloaded, converted and indexed (390 to 720 passages) | 95 to 216 s, median 159 s |
| First quotable passage (Item 7) after `companies_fetch_filings` of **one** company (its 4-5 10-Ks) | 24 to 45 s |
| First quotable passage of **each** company when the five are fetched in **one** call (22 10-Ks) | Microsoft 42 s, Amazon 55 s, Alphabet 67 s, Meta 80 s, Oracle 93 s (fetch call 3 s) |
| The five companies' 22 10-Ks, fetched in one call, all indexed | 56 min |
| A search once indexed | 0.25 s |

(First-passage times measured 2026-11-26 with the model already on disk; the model download is not
counted.) The indexer takes the companies in turn: first one batch (`MOF_INDEX_BATCH_SIZE`, 32 passages,
about 10 s) of the MD&A (Item 7) of each company's newest document, then the rest of the MD&As, newest
documents first, then everything else (`MOF_INDEX_FIRST_BATCHES`). So each of the five companies
fetched in one call got quotable passages within two minutes (42 s, then about 13 s per extra company
on 4 CPU cores), while the full documents take longer. The order covers the documents fetched and cut
ahead, at most `MOF_INDEX_FETCH_AHEAD` (default 40, the default `MOF_FILINGS_MAX_DOCS`, so a whole
fetch call): beyond the bound, documents cut later get their MD&A only after the remainders of the
documents already cut. For several companies
over several years, run `warm` beforehand. On Apple Silicon, set
`MOF_RAG_ONNX_PROVIDER=coreml` to run the embedding on the Mac's accelerator instead of the CPU (`cpu`
is the default). `MOF_RAG_ONNX_THREADS` limits the CPU threads. While a filing is still being prepared,
the tools say so and which documents are not ready; ask again a little later.

### Prepare the filings overnight (`warm`)

Fetch and index the filings of the companies you will ask about before you ask, with the same code the
tools use. Use the same `MOF_SEC_CONTACT` and the same cache folder as your assistant's configuration:

```bash
export MOF_SEC_CONTACT="Your Name your.email@example.com"
uvx --from "myopenfund-mcp[companies,filings]" myopenfund-mcp warm \
  --companies MSFT,AMZN,GOOGL,META --forms 10-K,10-Q --since 2022-01-01
```

Progress goes to stderr; run it again to resume, documents already `ready` are not fetched again. Stop
your assistant's MCP server first, as only one process can hold the index. More in
[Warming the cache ahead of questions](https://github.com/MyOpenFund/myopenfund-mcp#warming-the-cache-ahead-of-questions-warm).

> **MyOpenFund manages nobody's money and gives no investment advice.** What you do with these documents
> and facts is your decision.

## Test a trading idea, with one free key

No store and no database: daily prices come from [Tiingo](https://www.tiingo.com) with your own key (its free plan is
enough), or from a file of yours. You need Python 3.12+ (through [uv](https://docs.astral.sh/uv/)) and an MCP client.

**1. Add the server to your assistant, with your key** (Claude Desktop, or any client that reads `mcpServers`):

```json
{
  "mcpServers": {
    "myopenfund": {
      "command": "uvx",
      "args": ["--from", "myopenfund-mcp[backtest]", "myopenfund-mcp", "serve"],
      "env": { "TIINGO_API_KEY": "your-own-key" }
    }
  }
}
```

The key stays in this file, on your machine. Never type it in a conversation: no tool takes one.

**2. Ask.** *"Backtest Bollinger bands at 2 standard deviations on SPY, switch side at each touch. I want the yearly
return and the volatility."* The assistant asks what is missing, then shows a recap: the rule, the period, the costs, what
was found, and who chose each thing, you or it. Change what you like; each change gives a new recap.

**3. Say yes.** The test starts only then. You get a short answer: the figures you asked for, the worst fall, whether the
idea makes money, whether it beats what you compare it with, and whether that can be told apart from luck. *"Open the report"* opens the full page in your browser.

**An example, from the idea to the answer.** The recap and the answer are the server's own words, shortened, from a real run on
made-up prices: the figures say nothing about QQQ or SPY.

> **You:** I want to beat the S&P 500. Hold QQQ while its price is above its 100-day average, otherwise cash. Would that have
> done it?
>
> **Assistant:** On QQQ. Buy when the price is above its 100-day average. Hold a position only while its condition is true at the
> decision. [...]
>
> |  | Choice | Decided by |
> |---|---|---|
> | Signal | long_when: `close > average(close, 100)` | you (holding: default) |
> | Instruments | QQQ (SPY: only to compare) | you |
> | Period | 2024-05-21 to 2026-12-24 (2.6 years) | default |
> | Trades | every session, decided at the close (16:00 New York on a regular day), done at the next session's close | default |
> | Costs and cash | 0.05 % of each trade; cash earns nothing | default |
> | The question | does it beat SPY? | you |
>
> [...] Does this look right? Shall I run it? (yes / no)
>
> **You:** Yes, run it.
>
> **Assistant:** Return a year -1.9 %, volatility 12.1 %, worst fall -21.8 %.
>
> **Does it beat SPY?** No: behind by 9.0 % a year (SPY gained 7.1 % a year). On average it held 65 % of the money: part of the
> difference is how much it held, not what it chose.
>
> **Does it make money?** No: -1.9 % a year after costs.
>
> **Can we conclude?** Cannot conclude: this shortfall against SPY could be luck. [...]

"Cannot conclude" is a real answer: these prices are too few to tell this result from luck.

Good to know:

- **Your own prices.** *"Use the file /Users/me/fund.csv"*: a CSV or Parquet file with a `date` column (2024-03-31) and a
  `close` column (12.5, with a point), and if you have them `dividend`, `split`, `instrument` and `known_at`. Other column
  names can be matched: say which one is the price. No key is needed then.
- **Quitting the application stops a running test.** Ask for it again later: the plan is kept. A test of one
  instrument over twenty years takes a minute or two.
- **Every version counts.** Trying ten windows until one looks good is how a backtest finds luck, so the answer says how many
  tries the idea had. The versions of an idea keep its prices.
- **Many instruments.** A free key reads about 50 an hour: above 40 the assistant first says how long it takes.
- **What the server cannot prove.** It refuses to run without a confirmation, and asks you itself when your client lets it put
  a question. In another client it relies on the assistant having waited for your answer.

The tools are described under [Backtests](https://github.com/MyOpenFund/myopenfund-mcp#backtests), the settings under
[Configuration and limits](https://github.com/MyOpenFund/myopenfund-mcp#configuration-and-limits) (`MOF_BACKTEST_*`). With a
store of prices (`MOF_COMPANIES_CATALOG`), it is read first.

## Quick start (stdio)

Prerequisites:

- Python 3.12+;
- read access to the vault database as the read-only role `vault_readonly` (never a writing role).

Run it straight from PyPI, nothing to clone:

```bash
uvx --from "myopenfund-mcp[vault]" myopenfund-mcp serve
```

or install it in a virtual environment:

```bash
python -m venv .venv
.venv/bin/pip install "myopenfund-mcp[vault]"
```

`myopenfund-mcp --version` prints the installed version and exits, without reading any configuration.

The extras pick the toolsets: `[vault]` (documents and pipeline health), `[companies]` (company data:
`pip install "myopenfund-mcp[companies]"`), `[rag]` (passage search: `pip install "myopenfund-mcp[rag]"`)
`[filings]` (the filing-text tools over a local index, with `[companies]`:
`pip install "myopenfund-mcp[companies,filings]"`), `[market]` (share prices: `market_prices`; ETFs: `market_etfs`),
`[macro]` (official statistics: `macro_*`) and `[backtest]` (test a trading idea: `backtest_*`), combinable
(`"myopenfund-mcp[vault,companies,rag,filings]"`). The server is listed in the official MCP Registry as `io.github.MyOpenFund/myopenfund-mcp`:
a client that installs it from there runs `uvx --with "myopenfund-mcp[vault,companies,rag,filings,market,macro,backtest]"
myopenfund-mcp==<version>` (every extra, about 1 GB installed on the first start: allow the client's start-up
timeout for it, or run that command once by hand; the vault, rag and company tools still mount only once their variables are set) and asks for
the variables of `server.json`: `MOF_SEC_CONTACT` (required: the company tools without any infrastructure),
then, optionally, `TIINGO_API_KEY` / `MASSIVE_API_KEY` for live prices, `FRED_API_KEY` for live macro statistics and the store, vault and rag variables of
[Configuration and limits](https://github.com/MyOpenFund/myopenfund-mcp#configuration-and-limits). The PyPI distribution is `myopenfund-mcp`; the
command (`myopenfund-mcp`), the import name (`myopenfund_mcp`) and the repository name are unchanged. The
MyOpenFund packages it builds on (`myopenfund-vault-query`, `myopenfund-open-data-store`,
`myopenfund-company-corpus`, `myopenfund-rag-engine`, `myopenfund-market-data`, `myopenfund-macro-data`,
`myopenfund-quant-lab`) are installed from PyPI by
the extras.

**Migration.** If this environment installed the packages under their former names (from a clone or a git
URL), run `pip uninstall -y vault-query open-data-store company-corpus rag-engine` before installing
`myopenfund-mcp`: the old and the new distributions own the same import packages.

**Upgrading from 0.1.0.** 0.2.0 adds the no-vault mode (see
[Try it at home](https://github.com/MyOpenFund/myopenfund-mcp#try-it-at-home-without-any-infrastructure)):

- New extra `[filings]` (the filing-text tools, `myopenfund-rag-engine[local,graph]`); `[companies]` now
  installs `myopenfund-company-corpus[live]` (live SEC reads), and `[rag]` and `[filings]` both need
  `myopenfund-rag-engine` 0.2. Reinstall with the extras you use, e.g.
  `pip install -U "myopenfund-mcp[vault,companies,rag,filings]"`.
- `MOF_SEC_CONTACT` (your name and e-mail) mounts the company tools without a store and is needed for the
  filing-text tools. A deployment with a store and no `MOF_SEC_CONTACT` keeps reading the store only; one
  that sets it may also ask SEC, as `MOF_COMPANIES_SOURCE` (default `auto`) decides.
- Reading SEC writes a cache folder, `MOF_CACHE_DIR` (default under your user cache directory; in a
  container, point it at a writable volume), holding HTTP answers, the filings index and the 1.1 GB model.
- Still installed under the pre-PyPI names (`vault-query`, `open-data-store`, `company-corpus`,
  `rag-engine`)? Uninstall them first, as in the migration line above.

**Upgrading from 0.2.0.** 0.2.1 needs `myopenfund-rag-engine` 0.2.1, whose chunker keeps text 0.2.0
lost: a filing section starting on a `---` page break lost its first page (about 2 % of the text of a
10-K, up to 5 % for some issuers). Upgrade with `pip install -U "myopenfund-mcp[companies,filings]"`
(with the extras you use). Re-indexing happens automatically: the chunker version is now
`v2-t480-o32-ttl2-fm1`, so the filings indexed by 0.2.0 are fetched and indexed again at the next
`companies_fetch_filings` (or `warm`), and the old folders under `<MOF_CACHE_DIR>/index/` can be deleted.

**Upgrading from 0.2.x.** 0.3.0 needs `myopenfund-company-corpus` 0.3 (`[companies]` now asks for
`>=0.3.0,<0.4`): upgrade with `pip install -U "myopenfund-mcp[companies]"` (with the extras you use).
`companies_fundamentals` now lists the standalone quarters a company did not file on its own, derived
from its filed year-to-date values and marked (see "Derived quarters" under
[Companies and datasets](https://github.com/MyOpenFund/myopenfund-mcp#companies-and-datasets)): its rows gain
`derived`, `period_published` and `period_accession`, and the filed 6-month year-to-date rows of a
company that reports quarters are no longer listed (they stay in `companies_facts`). A client that read
a first-quarter cash-flow value alone now gets Q2 to Q4 as well; one that read those 6-month rows from
`companies_fundamentals` reads them from `companies_facts`. Nothing to re-index.

**Upgrading from 0.4.2.** 0.4.3 needs `myopenfund-company-corpus` 0.4.0 (`[companies]` asks for
`>=0.4.0,<0.5`), whose fundamentals view `companies_fundamentals` now calls. Visible changes: every
concept row carries `period_published` / `period_accession` (they were null on filed rows), and a metric row
resting on a derived quarter, TTM included, says `derived input` (was `from derived quarter values`, and
null on TTM rows). company-corpus 0.4.0 also changes what is shown: a quarterly filer's 6-month row is hidden
where a quarter derived in a year with a filed quarter ends, a fiscal year-end H2 included; older semiannual
years of a company that later files quarters get their metrics; and competing derivations of one quarter
give no quarter rather than one picked by row order (since 0.4.4 they give a gap row, see below). Upgrade with `pip install -U "myopenfund-mcp[companies]"` (with the extras you use).

**Upgrading from 0.5.0.** 0.6.0 needs `myopenfund-company-corpus` 0.7, `myopenfund-open-data-store` 0.6 and
`myopenfund-market-data` 0.3, together: upgrade with `pip install -U "myopenfund-mcp[companies,market]"` (with
the extras you use). No new setting is required, and it reads a store that is still on an earlier open-data-store:
only the new columns, asked for by name in `datasets_*`, answer `[unknown_column]` until the store has published a row
with them. To move the store itself, follow
[open-data-store's migration notes](https://github.com/MyOpenFund/open-data-store/blob/main/docs/MIGRATION.md). What changes for a client:

- **Figures can move** (company-corpus 0.7.0, `dictionary_version` 3.1.0). A company that changed its reporting
  currency shows each period in the currency it was first published in (Diageo: 2023 in GBP, 2024 in USD), so read
  `currency` on each `companies_fundamentals` row before comparing years; `include_restated=true` adds the company's
  own restated figures. `sga_expense` prefers the SG&A total, `total_debt` counts drawn credit lines and other
  borrowings, `total_debt_incl_leases` counts finance leases once, and `roe` takes preferred dividends off once.
  IFRS companies gain a `capex` from a broader line where they file nothing narrower, marked `broad_definition`.
- **Filing text** is converted better (words some 10-Ks had joined are apart again). Filings already indexed keep the
  old text and stay searchable; to index them again, stop the server, delete `<MOF_CACHE_DIR>/index/` and fetch
  them.
- **New keys**, for a client that compares whole results: `currency`, `restated_periods`, `currency_dropped` and `broad_definition`
  (`companies_fundamentals`); `companies_without_rows` / `companies_without_results`; `filed_to` and `filing_day_only`
  (`companies_search_filings`); `instrument_id` (`market_prices` inputs); `server_info.libraries`; and the columns
  `sic`, `volume_basis` and `volume_exact` in `datasets_*`.

**Upgrading from 0.6.0.** Nothing to change for the tools you already use; no setting is required. New: `market_etfs` comes with
`[market]`, which now needs `myopenfund-market-data` 0.4; official statistics and tests of ideas are two new extras. Upgrade with
`pip install -U "myopenfund-mcp[companies,market,macro,backtest]"` (keep the extras you use). With `[backtest]`, the skill `test-an-idea` is served by
default; `MOF_BACKTEST_SKILL=false` turns it off. The skill `backtest-panel` no longer answers to the word "backtest".
- **Refused where it was accepted**: a compact `as_of` (`"20250607"`: write `2025-06-07`), and lists over the sizes
  in the schema.
- **Filing hits** now give the primary document as `url`, not its EDGAR folder: compare folders to join them with
  `companies_filings`.
- **Live Massive prices** from the session of 2026-12-07 on are dated right; 0.5.0 dated them a session early.
  Fetch again what you kept from it.
- **`vault_runs_status`** redacts credentials and private addresses in the pipeline texts it relays.
- **Skills**: `fact-check`, `filing-text` and `point-in-time` changed, so a client may ask once to approve them again.

The [changelog](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/CHANGELOG.md) has the full list.

**Upgrading from 0.4.4.** 0.5.0 adds `as_of` to `market_prices` (see
[Market prices](https://github.com/MyOpenFund/myopenfund-mcp#market-prices)): the store is read as known then
(corrections and corporate actions published later are left out), live rows are marked as known now, with an
`as_of` `auto` no longer falls back to a live fetch when a store is configured, and an `end` after its date is
`[invalid_argument]`. Every result gains `as_of` (the instant used, the
call's time when omitted) and each `inputs` entry `as_known` (`now`, or the `as_of` instant for a stored input);
a `note` appears when an explicit `as_of` meets data read as of now. A client that compared `inputs` entries
whole must allow the new key. The MCP Registry entry now installs every extra and declares its variables
(a registry install used to serve `server_info` alone). The packaged skills are unchanged since 0.4.4 apart from
their `metadata.version`, raised to 0.5.0 for the edits of #45–#47, so clients may ask once to approve them
again. Upgrade with `pip install -U "myopenfund-mcp[market]"` (with the extras you use).

**Upgrading from 0.4.3.** 0.4.4 needs `myopenfund-company-corpus` 0.5.0 (`[companies]` asks for
`>=0.5.0,<0.6`), which explains the quarters it used to leave out. `derived` gains two values: `ambiguous`
(a concept row: a derived quarter whose competing derivations disagree) and `ambiguous input` (a metric row
resting on one). On those rows `value` is null, and a concept gap row has `original_tag` null. Two keys are new,
present only on gap rows: `candidates` (concept gap rows) and `ambiguous_inputs` (metric gap rows). Metric rows
with a null value can therefore appear: a client that assumed every metric row has a value must test for null.
Per company-corpus's FINANCIALS.md 0.5.0 notes, a few TTM values that rested on a hidden pick are gone.
Upgrade with `pip install -U "myopenfund-mcp[companies]"` (with the extras you use).

**Upgrading from 0.4.1.** 0.4.2 needs `myopenfund-market-data` 0.1.1 (`[market]` asks for `>=0.1.1,<0.2`):
`market_prices` accepts ISINs and exchange-qualified tickers (`"SAP GY"`), resolves a ticker on the requested
range (a delisted company included), and an ambiguous input lists its candidates for the user to choose.
Upgrade with `pip install -U "myopenfund-mcp[market]"` (with the extras you use).

**Upgrading from 0.4.0.** 0.4.1 serves the packaged Agent Skills by default (their bench passed on Claude
Haiku and Sonnet); set `MOF_SKILLS_ENABLED=false` to keep them off. Nothing else changes.

**Upgrading from 0.3.x.** 0.4.0 needs `myopenfund-open-data-store` 0.4 and `myopenfund-company-corpus`
0.3.2: `[companies]` now asks for `myopenfund-open-data-store>=0.4.0,<0.5` and
`myopenfund-company-corpus>=0.3.2,<0.4`; upgrade with `pip install -U "myopenfund-mcp[companies]"` (with the
extras you use). 0.4.0 adds the `[market]` extra and its `market_prices` tool (see
[Market prices](https://github.com/MyOpenFund/myopenfund-mcp#market-prices)) and ships the packaged Agent
Skills, off by default until their bench passes (see [Skills](https://github.com/MyOpenFund/myopenfund-mcp#skills);
`MOF_SKILLS_ENABLED=true` serves them). Nothing to re-index.

To try the latest `main` before a release (the dependencies still come from PyPI):

```bash
pip install "myopenfund-mcp @ git+https://github.com/MyOpenFund/myopenfund-mcp"
```

Register it with your MCP client. With Claude Code:

```bash
claude mcp add myopenfund \
  -e MOF_VAULT_DATABASE_URL='postgresql://vault_readonly:<password>@<host>:5432/documents?sslmode=verify-full' \
  -- /path/to/.venv/bin/myopenfund-mcp serve
```

Any other client: run the command `myopenfund-mcp serve` (stdio is the default transport) with the same
environment. Over stdio there is no token: the local user owns the process and gets every tier
(`MOF_MCP_TOKENS`, if set, is ignored with a warning on stderr). Then ask the client to call `server_info`.

> The snippet above stores the database URL, **password included**, in the MCP client's configuration
> file. Use the read-only role `vault_readonly` only, and keep that file private.

## HTTP deployment

`MOF_MCP_TRANSPORT=http` serves Streamable HTTP at `MOF_MCP_PATH` (default `/mcp`). It **requires**
`MOF_MCP_TOKENS`: the HTTP server never runs unauthenticated, and refuses to start without tokens.

The server speaks plain HTTP. **Network exposure and TLS are the deployment's job**, never the public
internet by default. The repository ships a generic [`Dockerfile`](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/Dockerfile),
[`compose.example.yaml`](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/compose.example.yaml) and [`.env.example`](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/.env.example); nothing host-specific
lives in it.

```bash
cp compose.example.yaml compose.yaml
cp .env.example .env                                   # never committed
.venv/bin/myopenfund-mcp hash-token alice              # once per client, see Tiers and tokens
.venv/bin/myopenfund-mcp hash-token agent-1 --tier read
# edit .env: MOF_MCP_TOKENS, MOF_VAULT_DATABASE_URL, MOF_MCP_BIND_ADDR ...
docker compose up -d --build
```

No venv on the deployment host? Run `hash-token` in the container instead (after `cp .env.example .env`,
which compose needs, and with the image built):

```bash
docker compose build
docker compose run --rm mcp myopenfund-mcp hash-token alice
```

`hash-token` prints the **token on stderr** (copy it to the client) and **only the `MOF_MCP_TOKENS`
entry on stdout**, so redirecting stdout (`>> entries.txt`) never writes the clear token into a file.

The image runs as a non-root user (uid 10001), listens on `0.0.0.0:8000` **inside the container**, and
the compose file publishes it on `127.0.0.1` of the host unless `MOF_MCP_BIND_ADDR` says otherwise. In
`.env`, leave `MOF_MCP_TRANSPORT` and `MOF_MCP_HOST` unset: the image sets them. The compose file also runs it with a
read-only root filesystem (writable `/tmp` only), no Linux capabilities and `no-new-privileges`.

### Pinned versions

Every rebuild of the image and every start of the `install` service installs the same Python packages,
the ones the CI tested:

- **Base image**: `PYTHON_IMAGE` in the [`Dockerfile`](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/Dockerfile), a tag **and** a digest
  (`python:3.13.<patch>-slim-<debian>@sha256:...`); the variant without a built image in
  `compose.example.yaml` uses the same value. The image's Python and pip come with it.
- **PyPI runtime dependencies**: [`constraints.txt`](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/constraints.txt), the exact version of every
  dependency of `[vault,companies,rag,filings,market,macro,backtest]` on that image (fastmcp and everything below it), passed with
  `-c`.
- **Build backend**: this package is built from source at every install of the image, in an isolated
  build environment that `-c` does not reach; [`build-constraints.txt`](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/build-constraints.txt) pins its
  backend (hatchling and its dependencies, plus `editables`, which hatchling needs for the CI's editable
  install), passed with `--build-constraint`. The `locked` job runs `scripts/check_constraints.py --build`,
  which fails when a build requirement is not pinned in the file at a version its specifier allows.
- **The MyOpenFund packages** (`myopenfund-vault-query`, `myopenfund-open-data-store`,
  `myopenfund-company-corpus`, `myopenfund-rag-engine`, `myopenfund-market-data`): ordinary PyPI dependencies, capped in
  `pyproject.toml` below their next breaking release (`>=0.m.n,<0.(m+1)`, e.g.
  `myopenfund-rag-engine>=0.2.1,<0.3`) and pinned to one exact version in
  `constraints.txt`.

The `install` service passes both files of the release's tag as URLs and pins the package itself (the constraints files of the release's tag `v<version>`):

```
pip install -c https://raw.githubusercontent.com/MyOpenFund/myopenfund-mcp/v<version>/constraints.txt \
  --build-constraint https://raw.githubusercontent.com/MyOpenFund/myopenfund-mcp/v<version>/build-constraints.txt \
  'myopenfund-mcp[...]==<version>'
```

so the host also needs outbound HTTPS to `raw.githubusercontent.com` at each start, besides PyPI.

Not covered: file hashes (pins are `==` versions, not `--require-hashes`) and, outside Python, the DuckDB extensions the companies toolset downloads at start and the embedding model
(pinned by its own revision, see [Deploying the rag toolset](https://github.com/MyOpenFund/myopenfund-mcp#deploying-the-rag-toolset)).

The CI runs the tests twice: floating within the ranges of `pyproject.toml` (Python 3.12 and 3.13, so a
coming break shows early) and locked (`locked` job: the image's Python, both constraint files, then
`scripts/check_constraints.py`, which fails when a runtime dependency of the server is missing from
`constraints.txt` or installed at another version, e.g. a new dependency brought by a release, and when an
extra it is asked to check does not exist, then `scripts/check_constraints.py --build`, which checks the build backend's pins). A test checks that the job's Python is
the patch of `PYTHON_IMAGE`.

**Upgrading** is a deliberate change in a pull request: for the base image, look up the digest of the new
tag (`docker buildx imagetools inspect python:<tag>`) and replace `PYTHON_IMAGE` in the Dockerfile and the
image lines of `compose.example.yaml`; for the packages, run `python3.13 scripts/update_constraints.py` (on
linux x86_64, the image's platform) and commit both regenerated files. The `locked` job then tests the new set.

A client connects with its token, e.g. with Claude Code:

```bash
claude mcp add --transport http myopenfund https://<your-host>/mcp \
  --header "Authorization: Bearer <token>"
```

### Connect from any MyOpenFund repo

Each MyOpenFund code repo ships a `.mcp.json` holding variables only, never an address or a token. Clone one
repo or all of them: each works on its own, including in new worktrees, and projects outside MyOpenFund do not
see the server. Set these two client-side variables once, in your shell profile or a private file it loads:

```bash
export MOF_MCP_URL=https://<your-host>/mcp
export MOF_MCP_TOKEN=<token>   # your client token, the one from hash-token
```

`MOF_MCP_TOKEN` is the client's clear token; `MOF_MCP_TOKENS` is the server's list of digests. Claude Code asks
you to approve the server once per project. Start it from a shell that has the variables. Without them, it
warns about the missing variables and everything else keeps working.

### Pattern 1: a host on a private network

A home server, a NAS or an office machine reachable only over a VPN or a private interface.

- Set `MOF_MCP_BIND_ADDR` to the host's **private** address (the VPN or LAN interface), never `0.0.0.0`
  on a host that also has a public interface.
- If the vault Postgres runs as a compose stack on the same Docker host, do not publish its port: join its
  Docker network instead (uncomment the `networks` blocks in `compose.yaml`, set
  `MOF_VAULT_DOCKER_NETWORK`) and use the database service name as `<host>` in `MOF_VAULT_DATABASE_URL`.
  On that private Docker network, `sslmode=disable` is acceptable.
- TLS: the VPN already encrypts the traffic; for HTTPS on top, put a reverse proxy holding a certificate
  for the private name in front, or use your VPN's own HTTPS feature if it has one.

### Pattern 2: a cloud VM (or container service)

- Keep the default `MOF_MCP_BIND_ADDR=127.0.0.1` and terminate **TLS at a reverse proxy** on the same VM
  (Caddy, nginx, Traefik) proxying to `127.0.0.1:8000`, or run the container behind the provider's **load
  balancer** with a TLS listener and a security group that only admits the balancer.
- Health check for the load balancer or orchestrator: `GET /health` answers `200` with the body `ok`,
  without a token (it reveals no version and no data); `/mcp` keeps requiring one. The image's Docker
  `HEALTHCHECK` uses the same endpoint.
- Reach the vault database over the provider's private network with `sslmode=verify-full` and the
  provider's CA certificate (`sslrootcert=...`). `sslmode=require` is a fallback: it encrypts but does not
  authenticate the server.
- Restrict who can reach the HTTPS endpoint (IP allow-list, private load balancer) wherever you can: the
  bearer token is the server's only authentication.

## Deploying the rag toolset

The `rag_search` tool needs a Qdrant collection already filled by the ingestion (rag-engine through the
data-orchestrator) and the embedding model `intfloat/multilingual-e5-base` as an ONNX file. The server only
reads: it never creates a collection, an index or a point. Angle brackets are placeholders: no real host
name, address or key belongs in this repository or in a compose file under version control.

The steps below work as they are for the two ways `compose.example.yaml` runs the server: the image built
from this repository, or its variant without a built image, where an `install` service puts the package
into a volume at each start of the stack.

1. **A read-only API key on the Qdrant side.** In the Qdrant stack, set a read-only key next to the main
   one (`QDRANT__SERVICE__READ_ONLY_API_KEY`) and restart Qdrant. The MCP gets that key only. Check it
   from any host that reaches Qdrant. The key is typed at a prompt that shows nothing (`read -s`, in bash
   and in zsh) and kept in a variable of that shell: it is written neither in a command nor in the
   shell history.

   ```bash
   # Run this first line alone and type the key: pasted with the lines below, some shells
   # (bash before 5.1, the bash of macOS) take the next pasted line as the key.
   printf 'read-only key: '; read -rs MOF_KEY_CHECK; echo
   curl -s -o /dev/null -w '%{http_code}\n' -H "api-key: $MOF_KEY_CHECK" http://<qdrant-host>:<qdrant-port>/collections/<collection>
   curl -s -o /dev/null -w '%{http_code}\n' -H "api-key: $MOF_KEY_CHECK" -H 'Content-Type: application/json' -X PUT -d '{"vectors":{"size":4,"distance":"Cosine"}}' http://<qdrant-host>:<qdrant-port>/collections/mof-key-check
   ```

   - The first request is a read: it must print `200` (`401` or `403`: Qdrant does not accept the key;
     `404`: no collection of that name).
   - The second is a write: it must print `403`. The key cannot write, and nothing was created.
   - If the second prints `200`, **the key can write**: it is not a read-only key, and the request has
     just created an empty collection named `mof-key-check`. Delete that collection, then give the MCP a
     real read-only key and run the two checks again:

     ```bash
     curl -s -o /dev/null -w '%{http_code}\n' -H "api-key: $MOF_KEY_CHECK" -X DELETE http://<qdrant-host>:<qdrant-port>/collections/mof-key-check
     ```

   - At the end: `unset MOF_KEY_CHECK`.
   - Qdrant behind TLS: write `https://` in these URLs, with the port TLS is served on; add
     `QDRANT_HTTPS=true` to the command of step 2 and set `MOF_RAG_QDRANT_HTTPS=true` in step 6. The key
     then no longer travels in clear.

2. **Payload indexes, once, from the data side.** The filters and the list of valid filter values use
   Qdrant's payload indexes. Whoever owns the collection creates them, once per collection, with a key
   that can write, from an environment where `rag-engine` is installed (the ingestion's own, or any venv
   with `pip install "myopenfund-rag-engine>=0.2.1,<0.3"`,
   the range this server is built on). Give the host AND the port: the engine's default port is 6333.
   The key is typed at a prompt here too:

   ```bash
   # Alone first, as in step 1.
   printf 'key that can write: '; read -rs QDRANT_API_KEY; echo; export QDRANT_API_KEY
   QDRANT_HOST=<qdrant-host> QDRANT_PORT=<qdrant-port> python -c "from rag_engine.store import QdrantStore; print(QdrantStore().ensure_payload_indexes('<collection>'))"
   unset QDRANT_API_KEY
   ```

   It prints the indexes it created (`[]` when they were all there: running it again does nothing). The MCP
   never does this (its key cannot). Without the indexes `rag_search` still answers, more slowly: a
   filtered search reads every point (about 0.15 s on 34,000 points), and the valid filter values are
   read by one scroll of the collection, in the background (up to 100,000 points; beyond that, filter
   values are no longer checked).

   The engine (`myopenfund-rag-engine` 0.1) also creates the datetime indexes on `date_start` and `date_end` (payload
   schema version 2). Once they exist, `auto` mode applies date bounds to the intervals (within
   `MOF_RAG_DATE_FILTER_REFRESH_S` seconds, without a restart of the MCP). That is safe before the payloads
   carry their intervals (a point without one is still found by its `date`), but a month or a year
   document is found by its whole period only once the orchestrator's `sync-metadata` has written the
   intervals; `sync-metadata` creates the two indexes itself (see [Dates](https://github.com/MyOpenFund/myopenfund-mcp#dates-in-rag_search)).
3. **The `[rag]` extra in the install line.** With the built image: `MOF_EXTRAS=vault,rag` as a build
   argument (`compose.example.yaml`). Without a built image: `'myopenfund-mcp[vault,rag]==<version>'`
   in the `install` service. From PyPI: `pip install "myopenfund-mcp[vault,rag]"`. No PyTorch is installed: queries
   are embedded on the ONNX runtime, on CPU. Without the extra the server refuses to start as soon as
   `MOF_RAG_QDRANT_HOST` is set.
4. **Fill the model cache, once.** The model is about 1.1 GB. It is pinned to one revision and every file
   is hash-checked at each start, so a changed or damaged file is refused. The fill is a one-shot
   container with the cache volume mounted **read-write**; it needs outbound HTTPS to `huggingface.co` and
   to the hosts it redirects downloads to (under `hf.co`), and a writable `HOME`. The exact line it runs:

   ```bash
   python -c "from rag_engine.config import Settings; from rag_engine.embedding import make_embedder; make_embedder(Settings(backend='onnx', model_cache='/models')).release(); print('model cache ready')"
   ```

   It succeeded when its **last line is `model cache ready`** and its **exit code is 0**. Anything else
   (a traceback, another exit code) is a failed fill: the service would start without the model.

   - Built image: `docker run --rm -v myopenfund-mcp-rag-models:/models myopenfund-mcp python -c "..."`
     with the line above (the image owns `/models` as its service user and sets `HOME`).
   - No built image: the `rag-model-fill` service of `compose.example.yaml` runs it for the first start
     of the stack (the `install` service gives the volume to the service user). Check both signs with
     `docker compose logs rag-model-fill` (last line `model cache ready`) and `docker compose ps -a
     rag-model-fill` (`Exited (0)`), then delete that service.
   - Without Docker: the same line in the server's venv, with your own absolute directory in place of
     `/models`.

   Run again on a filled cache, the line downloads nothing, verifies the files and prints the same line. A filled
   directory can be copied from another host instead, **keeping its symbolic links** (`snapshots/` links
   into `blobs/`): `cp -a`, `rsync -a` or `tar`, never a copy that follows or drops links.
5. **The service** (`compose.yaml`):
   - the cache volume mounted **read-only** at `/models`;
   - `mem_limit: 3g` or more: the process peaks at about 2 GB at every start, while the model loads, and
     stays around 1.5 GB afterwards; with a CPU limit, also set `MOF_RAG_ONNX_THREADS` to it;
   - `ORT_DISABLE_TELEMETRY=1` and `HF_HUB_OFFLINE=1` in its environment (see
     [Outbound connections](https://github.com/MyOpenFund/myopenfund-mcp#outbound-connections-of-the-rag-toolset));
   - a healthcheck start period of 60 s: the port opens once the model is loaded, 5 to 7 s from a warm
     disk on 4 cores, more than 30 s when the 1.1 GB file is read from a cold disk (the image's
     `HEALTHCHECK` has it);
   - a route to Qdrant. On the same Docker host, join the Qdrant stack's network and use its **service
     name** and its **internal port** (`MOF_RAG_QDRANT_HOST=<qdrant-service>`, `MOF_RAG_QDRANT_PORT=6333`
     unless that stack changed it), without publishing anything. Otherwise use a host port Qdrant
     publishes on a private interface (`MOF_RAG_QDRANT_HOST=<private-address>`,
     `MOF_RAG_QDRANT_PORT=<published-port>`). Without TLS the key travels in clear: private network only.
6. **The variables**, in `.env`: `MOF_RAG_QDRANT_HOST` (the host alone: `qdrant:6333` is refused),
   `MOF_RAG_QDRANT_PORT`, `MOF_RAG_QDRANT_API_KEY` (the read-only key of step 1), `MOF_RAG_COLLECTION`,
   `MOF_RAG_MODEL_CACHE=/models`; `MOF_RAG_QDRANT_HTTPS=true` when Qdrant is behind TLS; optionally
   `MOF_RAG_DESCRIPTION_NOTES` (see [Passage search](https://github.com/MyOpenFund/myopenfund-mcp#passage-search-rag)). The others have defaults
   ([Configuration and limits](https://github.com/MyOpenFund/myopenfund-mcp#configuration-and-limits)); the date settings
   (`MOF_RAG_DATE_FILTER_MODE=auto`, `MOF_RAG_DATE_FILTER_REFRESH_S=300`, `MOF_RAG_DATE_FILTER_RETRY_S=30`) need
   no value of their own.
7. **Restart and check.**
   - `GET /health` answers `200` within the start period.
   - The log holds, in this order, `rag: embedding model intfloat/multilingual-e5-base ready in ... s`,
     `rag: collection <collection> checked, searches are served` and `rag: filter values read from the
     collection (source_codes: ..., doc_types: ..., languages: ...)`, then (logger `rag_engine.store`)
     `Qdrant collection '<collection>' has no datetime index on both date_start and date_end: date filters
     in auto mode use the date field (legacy)` (before `sync-metadata`) or `... has datetime indexes on
     date_start and date_end: date filters in auto mode use the intervals` (after). It holds **no** line with the word
     `Downloading`: the running service never downloads. An error line naming `MOF_RAG_MODEL_CACHE` means
     the cache is incomplete, unreadable or not the pinned model.
   - `server_info`: `toolsets.rag` is `enabled`, `rag.status` is `ready`, and `rag.source_codes` /
     `rag.doc_types` list the collection's codes. If `rag.status` is `unavailable`, `rag.reason` and the log
     say why (see [Passage search](https://github.com/MyOpenFund/myopenfund-mcp#passage-search-rag)).
   - `rag_search` with a short query and one valid code, e.g. `{"query": "inflation outlook",
     "source_codes": ["<a code of rag.source_codes>"]}`: passages come back.
   - `rag_search` with the same code in the wrong case: the answer is `[invalid_argument] source_codes:
     unknown value "..." (did you mean "..."? values are matched exactly); valid values: ...`.
   - `rag_search` with a date bound, e.g. `{"query": "inflation outlook", "date_from": "2016-07-14",
     "date_to": "2016-07-14", "include_undated": false}`: passages come back (or none, for a day nothing is
     dated to), `filters.include_undated` is `false`, and each hit has `date_precision` and `date_kind`
     (`null` until `sync-metadata` has run).
8. **Never run this repository's integration tests against a production Qdrant.**
   `tests/integration/test_real_qdrant.py` creates and deletes collections: it is for a throwaway Qdrant
   only (see [Development](https://github.com/MyOpenFund/myopenfund-mcp#development)).

**Redeploying a new version** (such as the one that moved to `myopenfund-rag-engine` 0.1 and added the date
settings): the same steps, from step 3. Rebuild the image, or point the `install` service at the new
`<version>` (and the constraints URLs of its tag `v<version>`); restart; check as in step 7. No new volume, no new variable to set (the date settings have
defaults), and the model cache is kept: the pinned model revision did not change. Step 2 is not needed
again for the server: the indexes the new version uses are created by the orchestrator's `sync-metadata`,
and until they exist date bounds behave as before.

### Outbound connections of the rag toolset

Once the model cache is filled, the server makes **no outbound connection** besides its requests to
Qdrant (checked behind a recording proxy that refuses everything: no request in the first minute):

- `ORT_DISABLE_TELEMETRY`: the ONNX runtime installed by the `[rag]` extra sends usage events to its
  publisher (`mobile.events.data.microsoft.com`) and keeps a device id under
  `$HOME/.cache/Microsoft/DeveloperTools` unless this variable is `1`. The server sets it to `1` in its own
  process before the runtime can be imported, and so do the image and `compose.example.yaml`. A value you
  set yourself is kept (`0` allows the telemetry).
- `HF_HUB_OFFLINE=1` is recommended for the running service. With a complete cache the server asks
  `huggingface.co` nothing; with an incomplete one it would try a download at every start, fail on a
  read-only volume, and leave `rag_search` answering `[rag_unavailable] model_unavailable`. The variable
  turns that attempt into an immediate, local error. Leave it unset for the fill of step 4.

## Tools

Tool names carry their toolset prefix. The tools of each toolset:

| Prefix | For | Details |
|---|---|---|
| `server_info` | What this server offers, and which libraries build its answers | below |
| `vault_*` | Official documents: find them, read their facts, check the pipeline | below |
| `rag_search` | Passages to cite from the text of the documents | [Passage search](https://github.com/MyOpenFund/myopenfund-mcp#passage-search-rag) |
| `companies_*`, `datasets_*` | Company figures and filings; the tables of the store | [Companies and datasets](https://github.com/MyOpenFund/myopenfund-mcp#companies-and-datasets) |
| `market_prices`, `market_etfs` | Daily prices; which ETFs are available | [Market prices](https://github.com/MyOpenFund/myopenfund-mcp#market-prices) |
| `macro_*` | Official statistics, release dates, surprises | [Macro statistics](https://github.com/MyOpenFund/myopenfund-mcp#macro-statistics) |
| `backtest_*` | Test a trading idea on past prices | [Backtests](https://github.com/MyOpenFund/myopenfund-mcp#backtests) |

Every tool is read-only (`readOnlyHint`) except three of the act tier: `companies_fetch_filings`, which downloads and indexes
filings, `backtest_prepare`, which keeps a plan and its prices, and `backtest_run`, which starts a test. Only
`vault_search_documents` is paged: it returns `next_cursor` to pass back unchanged with the same filters.
`vault_corpus_stats`, `vault_runs_status` and `vault_vocabulary` only bound their lists with `limit` (no cursor). Every
`limit` defaults to `MOF_MCP_DEFAULT_ROWS`; a value outside `[1, MOF_MCP_MAX_ROWS]` is refused, not
clamped. String arguments `doc_id`, `text`, `cursor` and the `corpus` of `vault_get_document` and
`vault_vocabulary` are at most 200 characters.

| Tool | Purpose | Key arguments |
|---|---|---|
| `server_info` | What this deployment offers: enabled toolsets, your tier, version, the versions of the libraries that build the answers (`libraries`, null when not installed), data freshness (last vault ingest). Call it first. Open to every authenticated caller. | none |
| `vault_search_documents` | Find official documents (metadata, not text): filter, then open one with `vault_get_document`. Rows are ordered by `sort_by` in `sort_dir`; equal sort values are ordered by `doc_id`, then `corpus`, ascending, whatever `sort_dir` (a total order: on an unchanged vault, pages never repeat or skip a row). `total` counts the whole filtered set. Cursors are offsets: if the vault is ingesting between two pages, a row can shift (seen twice or skipped). Rows carry, besides the identity, title, dates, type and URLs, the documents-contract columns `date_precision` (`day`, `month`, `year`, or null = not stated: a month or year date is the period's first day), `date_kind` (`publication`, `meeting`, `period`) and `entity_scheme` / `entity_value` (the issuing entity, e.g. `cik` / `0000320193`). | `corpus` (e.g. `central-bank`), `source_code` (publisher, e.g. `us` for the Fed), `doc_type` (a code within its corpus: **needs `corpus`**, see below), `language`, `year`, `mime_type`, `date_from` / `date_to` (YYYY-MM-DD, inclusive), `text` (case-insensitive substring of the title, matched literally: `%` and `_` are ordinary characters), `sort_by` (`date` default, `year`, `corpus`, `source_code`, `doc_type`, `title`, `created_at`), `sort_dir` (`desc` default), `limit`, `cursor`, `include_deleted` (also return withdrawn documents, with `deleted_at` set) |
| `vault_get_document` | Every stored fact of a document: dates (with `date_precision`, `date_kind`), the document's URL (`document_url`, PDF preferred, HTML accepted) and the page it was found on (`source_url`), publisher, type, issuing entity, `extra`. A doc_id is unique within its corpus only, so it returns a **list**: with `corpus`, at most one document (the one of that corpus); without, one per corpus holding that doc_id, ordered by corpus, each with its `corpus`. None: `[not_found]` (with `corpus`, the message says to omit it to look in every corpus). The text block is the JSON list; `structuredContent` is `{"result": [...]}` (MCP structured output must be an object). | `doc_id`, `corpus` (pass the `corpus` of the search row) |
| `vault_corpus_stats` | Live-document counts grouped by one field, largest first (NULL is a real group). Grouping by `doc_type` needs `corpus`. | `group_by` (`source_code` default, `corpus`, `doc_type`, `language`, `year`, `provenance`, `mime_type`), `corpus`, `limit` |
| `vault_vocabulary` | What the codes mean: each corpus's declared codes with their labels, rows `{corpus, kind, code, label, family}` ordered by corpus, kind, code, with `returned` and `truncated` (true when `limit` cut the list: filter by corpus and kind). For turning the user's words ("10-K", "rate decision") into a corpus's `doc_type`. A corpus that has not declared its codes yet has no rows: `vault_corpus_stats(group_by="doc_type", corpus=...)` shows the codes its documents use. | `corpus`, `kind` (`doc_type`, `source_code`, `provenance`, `entity_scheme`), `limit` |
| `vault_runs_status` | Is the pipeline healthy? Error texts and commands are redacted (credentials and secret values, secret-named or token-like URL query values, private addresses, home folders); the document id in the URL of a known official site stays (`MOF_MCP_REDACT_KEEP_QUERY`). Four lists, newest first unless stated: `runs` (one row per run, with outcome and totals; a run that crashed before reaching any source appears only here), `source_runs` (one row per run and source: counts, outcome, bounded error samples; `bad_content` is the part of `docs_failed` where the server sent the wrong bytes, e.g. an HTML page for a PDF, NULL = not reported, never 0), `open_discovery_errors` (unresolved discovery failures; while `seen_at_is_ingestion_time` is true, `last_seen_at` is approximate), `source_health` (expected-vs-observed publication cadence per series, the least healthy first: `cadence_status` overdue, then soon, then the rest, each by most `days_late` first, unknown last; each row also carries `source_bad_content_7d`, the 7-day sum, NULL when no run of the window reported it, and `last_run_bad_content`), and `source_health_total` (every series matching `corpus` / `source_code`, so a shorter list means `limit` left some out). A result over `MOF_MCP_MAX_RESULT_CHARS` is refused with `[result_too_large]`: lower `limit` or filter by `source_code`. | `corpus`, `source_code`, `since` (ISO 8601, UTC if no offset, an explicit offset is kept: whole minutes, at most ±15:59; keeps runs *finished* at or after it, leaves out runs still in flight; applies to `runs` and `source_runs` only), `until` (same form; keeps runs *finished* at or before it, so old runs are reachable under `limit`), `limit` (applies to each of `runs`, `source_runs`, `open_discovery_errors`, `source_health`) |

**`doc_type` needs `corpus`.** A doc_type code means something only within its corpus (central-bank `A1`
and company `A1` are different document types). `vault_search_documents` with `doc_type` and no `corpus`,
and `vault_corpus_stats` grouped by `doc_type` without `corpus`, answer `[invalid_argument] doc_type needs
corpus: ...` with vault-query's message, which lists each corpus's codes and labels. The tool descriptions
tell the model to ask the user which corpus when the conversation does not make it clear, or infer it.

Resource: `vault://documents/{doc_id}`, the metadata of the documents with that doc_id as a JSON list, one
per corpus holding it (same content as `vault_get_document` without `corpus`).

**Changes for clients (vault-query 0.5.0, vault `12ffd11`).** `vault_get_document` and the resource return
a list (was one object); `vault_get_document` takes `corpus`; `doc_type` without `corpus` is refused (see
above); search and document rows carry `date_precision`, `date_kind`, `entity_scheme`, `entity_value`; new
tool `vault_vocabulary`.

The `vault_*` tools and the resource exist only when `MOF_VAULT_DATABASE_URL` is set; the `[vault]` extra
must then be installed, or the server refuses to start (`MOF_VAULT_DATABASE_URL is set but the [vault]
extra is not installed`). Timestamps in results are UTC: the server's database session runs with
`timezone=UTC`, whatever the database or role default.

**Minimum vault schema.** This server needs a vault at or after `12ffd11` (vault-query 0.5.0; this server needs `myopenfund-vault-query` `>=0.1.0,<0.2`, the former 0.6.0, which takes `until` on run reads and breaks search sort ties by `doc_id, corpus`: documents
keyed `(corpus, doc_id)`, columns `date_precision` / `date_kind` / `entity_scheme` / `entity_value`, table
`vocabulary`; `runs_sources.bad_content`). Deploy the vault (and run its ingestion, which applies the
schema) before this server. Against an older schema, a tool that reads a missing column or table answers
`[schema_outdated] the vault lacks a column or table this server reads (see README, Minimum vault schema)`,
not `backend_unavailable`; the server log names the missing column or table, and `server_info` reports
`"freshness_error": "schema_outdated"`.

If the vault database is down, `server_info` still answers (version, tier, toolsets) with `freshness`
null and `freshness_error` set to the error's code (`backend_unavailable`, `timeout`, `schema_outdated`);
the server log names the exception class only.

### Passage search (rag)

`rag_search` exists only when `MOF_RAG_QDRANT_HOST`, `MOF_RAG_COLLECTION` and `MOF_RAG_MODEL_CACHE` are set;
the `[rag]` extra must then be installed, or the server refuses to start (`MOF_RAG_QDRANT_HOST is set but
the [rag] extra is not installed`). It searches the text of the embedded documents by meaning (one dense
search over the chunks, with rag-engine) and returns passages, best first. It does not write an answer:
the client's model reads the passages and cites them. Read tier.

| Argument | Meaning |
|---|---|
| `query` (required) | What to look for, in plain language, in any language; at most 2000 characters (the model reads the first 512 tokens). |
| `source_codes` | JSON array of source codes, exact (case matters). The valid ones: `server_info`, `rag.source_codes`. |
| `doc_types` | JSON array of document-type codes, exact. The valid ones: `server_info`, `rag.doc_types`. |
| `languages` | JSON array of language codes as stored, e.g. `["en"]`. The valid ones: `server_info`, `rag.languages`. |
| `date_from`, `date_to` | Date bounds, `YYYY-MM-DD`, both inclusive, on the document's own date (which may be a meeting or period date: see `date_kind`), not its publication: they select what a document is about, not what was known as of a date. A document known only to the month or the year matches any range overlapping its period (see [Dates](https://github.com/MyOpenFund/myopenfund-mcp#dates-in-rag_search) for when). As soon as one bound is set, a document without a date is left out, unless `include_undated` is true. |
| `include_undated` | JSON boolean, default `false`. `true`: with a date bound, also keep the documents without a date (the dated ones outside the range stay out). Without a date bound it changes nothing and is accepted. A string (`"true"`) or a number is refused. |
| `limit` | Number of passages; default `MOF_RAG_DEFAULT_LIMIT` (8), at most `MOF_RAG_MAX_LIMIT` (20). |

The values of one array are alternatives (OR), the arguments combine (AND). An omitted argument does not
restrict; an empty array is refused.

**What the client's model is told.** The tool description states what the tool is not for (listing or counting
documents, data series: it points to `server_info` for other toolsets, if any), how to call the tool, the default and
the maximum `limit` of this deployment, what a date bound does (with a bound, a document known only to the
month or the year matches any range overlapping its period, and documents without a date are left out
unless `include_undated` is true; with `MOF_RAG_DATE_FILTER_MODE=legacy` it says instead that such a
document is found only at the first day of its period), and the hit fields, `date_precision` and
`date_kind` included. It stays under 1800 characters before the notes. It is **corpus-neutral**: it names no source
and gives no meaning to any code, because such facts go stale when the collection changes. The codes
themselves are read from the collection (`server_info`, and every refusal lists them). What they mean is
the deployment's to say, in `MOF_RAG_DESCRIPTION_NOTES`: one line of text (at most 1500 characters),
appended to the description after `About this collection:`. Suggested value for the central-bank
collection:

```text
MOF_RAG_DESCRIPTION_NOTES=Central-bank monetary-policy documents. source_codes: "ecb" European Central Bank, "us" Federal Reserve, "gb" Bank of England, "au" Reserve Bank of Australia, "ca" Bank of Canada, "jp" Bank of Japan. doc_types: "A1" rate-decision press release; "A2" policy statement (for the ECB: the press-conference page, with its questions and answers); "A3" minutes or accounts of the meeting; "B1" press-conference material (Federal Reserve: transcript; ECB: the combined decision and statement, without the Q&A); "E1" monetary policy report or staff projections; "F1" economic projections.
```

Example call and result (text shortened):

```json
{"query": "Why did the ECB raise interest rates in July 2022?", "source_codes": ["ecb"], "date_from": "2022-07-01", "limit": 1}
```

```json
{
  "query": "Why did the ECB raise interest rates in July 2022?",
  "filters": {"source_codes": ["ecb"], "doc_types": null, "languages": null, "date_from": "2022-07-01", "date_to": null, "include_undated": false},
  "count": 1,
  "hits": [
    {
      "rank": 1,
      "score": 0.8189,
      "text": "The Governing Council decided to raise the three key ECB interest rates by 50 basis points. ...",
      "doc_id": "ecb/A1/2022-07-21",
      "title": "Monetary policy decisions",
      "date": "2022-07-21",
      "date_precision": "day",
      "date_kind": "meeting",
      "source_code": "ecb",
      "doc_type": "A1",
      "language": "en",
      "page": 1,
      "chunk_number": 0,
      "citation": "Monetary policy decisions (ecb A1, 2022-07-21), p. 1"
    }
  ]
}
```

- **Hits.** `score` is the cosine between the query and the passage (4 decimals; higher is closer). Several
  hits may come from one document; nothing is grouped. `filters` echoes the filters as applied,
  `include_undated` included. The point id and the rest of the stored payload are not returned.
- **Date fields.** `date` is the stored date, `YYYY-MM-DD`. `date_precision` says how much of it is known:
  `day`, `month` or `year` (a month or a year is stored as the first day of its period: `2016-07-01` with
  `month` is July 2016), or `null` when unknown. `date_kind` says what the date marks, as the producer
  labels it (`meeting`, `publication`, `period`), or `null`. Both are read from the stored payload as they
  are: **`null` is normal** for a collection whose payloads do not carry them yet (the production
  collection until the orchestrator's `sync-metadata` has run), and an unknown precision is read as a day.
- **Texts from an open dataset.** A hit whose text was not taken from the authority itself but from an open
  dataset (the payload has `markdown_source`: the older 10-Ks of company-corpus) has three more fields:
  `text_origin` (`dataset`, the `attribution` its licence asks for, and `exact`: the text is identical to
  the dataset's text, not to the original page), `source_url` (the page of the original) and `warning`, a
  sentence to pass on: check figures in the original, because a figure can be glued to its footnote number
  (450,000 with note 1 reads 450,0001); it is stronger when the text is not proven identical. Its `citation`
  ends with ` [text: <attribution>]`. Other hits do not have these fields.
- **Pages.** `page` is the page the passage starts on **as a reader counts it: the first page is 1** (the
  collection stores pages from 0; the server adds one). It is `null` for a document without pages, and the
  `citation` then has no page part. `citation` is `<title> (<source_code> <doc_type>, <date>), p. <page>`,
  each missing part left out (the `doc_id` stands for a missing title). The date is written at its
  precision: `July 2016` for `month`, `2016` for `year` (English month names), the stored date for `day`,
  for an unknown precision and for a date not written `YYYY-MM-DD`.
- **Argument errors are written for the client's model**, in terms of the JSON to send: a string where an
  array is expected, the array itself written as a string included (`source_codes must be a JSON array of
  strings, e.g. ["ecb"]; omit it for no restriction`, the example being the caller's own value), an empty
  array (`... omit the argument for no restriction`), a date in another form (`date_from must be
  "YYYY-MM-DD", e.g. "2016-03-10"`), a boolean written otherwise (`include_undated must be a JSON boolean,
  true or false without quotes, not "true"; omit it for false`). Nothing is corrected silently.
- **Unknown filter values are refused, never corrected.** The server reads the distinct `source_code`,
  `doc_type` and `language` values from the collection and keeps them `MOF_RAG_CODES_TTL_S` seconds. A
  value that is not among them is `[invalid_argument]` listing the valid values (as JSON strings), with a
  hint for a near miss (`"ECB"`: did you mean `"ecb"`?), instead of an empty result.
  - With the keyword indexes, the values come from Qdrant's facet API (a few milliseconds), at start and
    then when a filtered call finds them older than the TTL.
  - Without them, one scroll of the collection reads the three fields. It always runs in the background
    (it starts when the server does): no search waits for it, the searches made meanwhile are checked
    against the values already known, and not checked while none is known yet.
  - Before a value is refused, the values are read once more (not more often than every
    `MOF_RAG_CODES_RETRY_S` seconds): a code ingested since the last read is accepted at once, not after
    the TTL.
  - The values are dropped when the collection comes back after an outage (it may have been recreated).
    A field that holds no value at all (an empty collection) refuses nothing. If the values cannot be
    read, the last ones read stay in use, or nothing is checked when there is none (one warning in the
    log), and the read is tried again `MOF_RAG_CODES_RETRY_S` seconds later.
- **Limits and size.** A `limit` above `MOF_RAG_MAX_LIMIT` is `[limit_exceeded]`, never lowered. A result
  larger than `MOF_MCP_MAX_RESULT_CHARS` is refused with `[result_too_large]`, never cut; the message names
  the largest `limit` that fits. Passages are 200 to 400 words: the default 8 are a few thousand tokens.
- **Start-up.** The embedding model is loaded and the collection is checked when the server starts, not at
  the first call, and a model is never loaded or downloaded by a tool call. If Qdrant cannot be reached,
  refuses the key, or does not hold the collection, **the server still starts** (as it does when the vault
  database is down): `rag_search` answers `[rag_unavailable]` with the reason, and works again by itself
  once a collection check passes (see the next point). If the model cannot be loaded (files missing with
  no way to download them, or a file that is not the pinned one), the server starts too, logs the cause as
  an error naming `MOF_RAG_MODEL_CACHE`, and `rag_search` answers `[rag_unavailable]` until the cache is
  fixed and the server restarted.
- **Time budget, and what happens when Qdrant hangs.** One call never takes longer than
  `MOF_RAG_CALL_TIMEOUT_S` (15 s), its wait included. `MOF_RAG_QDRANT_TIMEOUT` (10 s) is the limit of
  **one request** to Qdrant, and a call makes several: the search, before it the read of the filter
  values when it is due, the collection check after a failure, and, for a call with a date bound in
  `auto` mode, the read of the collection's payload schema when it is due (see
  [Dates](https://github.com/MyOpenFund/myopenfund-mcp#dates-in-rag_search)).
  - A request that fails (no answer in time, connection refused, key refused, collection gone, server
    error) ends its call with `[rag_unavailable]` and the reason: a call pays for one request timeout at
    most, never for two in a row (a failed read of the filter values is not followed by a search).
  - **A failed search refuses nobody else.** It only makes the next call check the collection before
    its own search. With a healthy Qdrant (one slow request, one caller's timeout) that check takes a
    few milliseconds and the call is served; a search that succeeds meanwhile cancels the check.
    When the check passes and the search that follows fails again before any search is served (Qdrant
    answers the check and no search), that failure is remembered like a failed check: one call per
    retry period pays for a request timeout, the others are answered at once (the calls that arrive
    while that one search is still waiting pay for it too: under steady traffic, more than one). A
    search that is served clears that memory at once.
  - **A failed collection check** (at start, or the one that follows a failed search) is remembered
    `MOF_RAG_CHECK_RETRY_S` seconds (5): the calls made meanwhile get its reason **at once**, without a
    request, and so do the calls that arrive while a check is running. Then one call checks again. So
    with Qdrant frozen, a burst of 50 calls is answered within one request timeout (only the call that
    runs the check after a failed search waits longer, for that check or the end of its own budget),
    later calls within milliseconds, and the tool works again at most `MOF_RAG_CHECK_RETRY_S` seconds
    after Qdrant does.
  - **A search that Qdrant refuses as a request** (HTTP 4xx, other than a refused key, a missing
    collection, 408 and 429) is the error of that call alone: `[rag_unavailable] search_refused`,
    nobody else is refused and `server_info` stays `ready`. The next call checks the collection before
    its search (a few milliseconds): when it is the collection that changed (recreated with another
    vector size, every search is refused), that check says so with `collection_mismatch`. The usual cause is a
    collection in strict mode asked to filter on a field that has no payload index (a date bound without
    the datetime index on `date`): the filter cannot be served by the collection as it is indexed. Step 2
    of [Deploying the rag toolset](https://github.com/MyOpenFund/myopenfund-mcp#deploying-the-rag-toolset) creates the indexes.
  - At most `MOF_RAG_MAX_CONCURRENCY` searches (4) run at once, in threads of the toolset's own: the
    calls in excess wait without holding a thread, so the other toolsets and `server_info` keep
    answering whatever Qdrant does. A call whose budget ends answers `[rag_unavailable]`: `busy` if it
    never got a slot, `timeout` if its search was still running. Such a search keeps its slot until its
    request to Qdrant ends: abandoned searches cannot pile up.
- **`server_info`** adds a `rag` object: `status` (`ready`, or `unavailable` with a `reason`), `collection`,
  `model`, `engine_version`, `default_limit`, `max_limit`, and `source_codes`, `doc_types`, `languages`:
  the valid values of each filter as last read from the collection (at most 60 each; `null` while not
  known). It reports the outcome of the last collection check (at start, then by the calls that had to
  run one), without a request to Qdrant: a search that failed does not change it, the check that follows
  does.
- **Privacy.** As for every tool, the audit line holds the tool name, the client, the outcome and the
  duration, never the arguments, and the tool's own log lines never contain the query. At the levels the
  CLI logs (INFO and above), no line written for a search holds the Qdrant host, the API key or a
  response body, the framework's and rag-engine's included:
  - every exception of a search is caught by the toolset and answered with a coded reason, so FastMCP
    never prints one. An error the toolset maps (an outage, a refusal, an answer that is not JSON, such as
    a proxy's HTML page sent with status 200: `qdrant_error`) is logged by its class; any other is
    answered `internal_error` and logged at ERROR by its class only, its text and traceback at DEBUG
    only, a level the CLI never turns on (a developer who sets it accepts them);
  - the server routes every record of the `rag_engine` loggers (present and future modules) through a
    filter. A record that carries an error (an exception among its arguments or attached to it) or whose text holds the configured host
  (a whole word, as configured or lowercased, alone or with a port: host `qdrant` is found in
  `http://qdrant:6333`, not in a collection `qdrant-docs`; the configured collection's name, quoted as the
  engine writes it, is not taken for the host unless it is the host) or the key (anywhere, even inside a
  longer word) is written with its logger, its level and a fixed message naming the error's class only; the
  engine's warning on a failed schema read also keeps its collection, the filter used meanwhile and the
  delay before the next try. Other engine lines (the collection and the filter in use) are written as
  they are. The error's text is dropped because it can hold the host, a TLS host name, a proxy's error
  page naming an upstream host or an internal address, or the engine's hint about its own key variable.
  **What this changes in the process's logging** (for an operator who embeds the server or configures
  logging): the `rag_engine` logger stops propagating and gets one handler that filters each record,
  then hands it to the root logger's handlers, or to `logging.lastResort` (stderr, WARNING and above)
  when there is none, as the standard library does. The change is process-wide and lasts as long as the
  process. A later `logging.config.dictConfig` that names `rag_engine` replaces that handler, and the
  engine's records are then written as the engine writes them: leave `rag_engine` out of such a
  configuration, or build the rag toolset after it. The CLI configures logging before it builds the
  toolsets.
  The HTTP libraries under the Qdrant client are apart: `httpx` logs one INFO line per request with
  the server's address, which is why the CLI raises its logger to WARNING, and `httpcore` logs the host
  and port of each connection at DEBUG only.
- **Concurrency.** One embedder and one Qdrant client are shared by the process; inference runs one query
  at a time (about 20 ms for a short query on 4 cores) off the event loop.

#### Dates in `rag_search`

**What a bound means.** A document is dated by `date` and `date_precision`; rag-engine stores the period
it covers as `date_start` and `date_end` (the same day for `day`, the whole month for `month`, the whole
year for `year`). With intervals in use, a bound keeps a document when its period has at least one day in
common with the range: the minutes of a July 2016 meeting known only to the month are found by
`2016-07-14`..`2016-07-14` and by any range touching July 2016; a document of the year 2015 by any range
touching 2015. A document dated to the day is found on that day, as before. A document without a date is
left out of every bounded search unless `include_undated` is true. Without intervals (`legacy`) a month or
a year document is found only at the first day of its period.

**When results change.** Intervals are used only once the collection's payloads carry `date_start` and
`date_end` **and** both fields have a datetime index. The orchestrator's `sync-metadata` writes the
intervals (with the corrected dates, precisions and kinds) and creates the two indexes; until it has run,
`auto` mode finds no index and every bound is applied to `date`, exactly as before this version, and
`date_precision` / `date_kind` are `null` in the hits. Within `MOF_RAG_DATE_FILTER_REFRESH_S` seconds after the
indexes appear, the running server uses them, without a restart. A collection whose indexes exist before
all its payloads have intervals loses nothing: a point without its interval yet is still found by its
`date`.

How a date bound is applied is rag-engine's `date_filter_mode`, set here by `MOF_RAG_DATE_FILTER_MODE`
and passed to the engine with every search, with `MOF_RAG_DATE_FILTER_REFRESH_S` and
`MOF_RAG_DATE_FILTER_RETRY_S` (the engine's own `RAG_ENGINE_DATE_FILTER_*` variables are never read).

- **Mode `auto` (the default) follows the collection.** A call with a date bound asks the collection
  whether `date_start` and `date_end` both have a datetime index (one read request, which the read-only
  key may send), and the answer is kept `MOF_RAG_DATE_FILTER_REFRESH_S` seconds (300). Indexed: the bound
  is applied to the intervals; not indexed: to the `date` field, as before. A call without a date bound
  never asks. The read is also made once at start, after the collection check and the read of the filter
  values (not when either failed: then the first date-bounded call makes it), so the log says which
  filter is in use (a line of the `rag_engine.store` logger: `... date filters in auto mode use the
  intervals`, or `... use the date field (legacy)`), and it is made again by the first date-bounded call
  after the refresh delay: a collection upgraded while the server runs is followed without a restart.
- **The read is part of the call.** It runs in the call's own slot (one of `MOF_RAG_MAX_CONCURRENCY`) and
  within its budget (`MOF_RAG_CALL_TIMEOUT_S`); when it ends after the budget, the search is not sent and
  the call has already answered `[rag_unavailable] timeout`.
- **A failed read refuses no call and is not an outage.** When the read fails or times out, the engine
  answers with the last answer it read, or with the `date` field when it never read one, logs one
  warning (logger `rag_engine.store`, naming the error's class only: see Privacy above), and reads
  again `MOF_RAG_DATE_FILTER_RETRY_S` seconds later (30) at the earliest; the calls made meanwhile ask
  nothing. The toolset does not remember that failure: no `[rag_unavailable]` follows from it,
  `server_info` stays `ready`, and only the search itself says whether Qdrant answers. So with Qdrant
  frozen, a date-bounded call may spend one request timeout on that read before its search, once per
  retry delay: its budget still bounds it. While no answer has ever been read (a cold start, or a start
  that skipped the read), the date-bounded calls that arrive during that first read **wait for it**,
  each in its slot: a burst of them can hold every one of the `MOF_RAG_MAX_CONCURRENCY` slots for one
  request timeout, once, and the calls behind them, with or without a date bound, wait as long (measured
  with a 3 s request timeout and 4 slots: 8 date-bounded calls answered in about 3 s, an undated call sent
  meanwhile in 2.8 s). Once an answer is known, or the read has failed, the other calls never wait for a
  read in progress.
- **Modes `interval` and `legacy`** never read the collection: always the intervals, or always the `date`
  field. `interval` on a collection in strict mode without the two indexes is refused by Qdrant
  (`[rag_unavailable] search_refused`, the error of that call alone).

### Companies and datasets

The `companies_*` tools exist when a company store is configured (`MOF_COMPANIES_CATALOG` and
`MOF_COMPANIES_DATA_ROOT`) or SEC can be read (`MOF_SEC_CONTACT`, with `MOF_COMPANIES_SOURCE` not `store`);
the `datasets_*` tools only with a store. The filing-text tools (`companies_fetch_filings`,
`companies_search_filings`, `companies_read_filing`) need SEC and the `[filings]` extra. The `[companies]`
extra must be installed (from PyPI, `pip install "myopenfund-mcp[vault,companies]"`; the extra installs
`myopenfund-open-data-store` and `myopenfund-company-corpus[live]`). The
store is read-only (as the `lake_reader` role): nothing is ever written to it. Reading SEC writes to the
local cache folder only (`MOF_CACHE_DIR`: HTTP answers, the filings index, the model). In a hardened container, DuckDB
downloads and loads its `ducklake` and `postgres` extensions under `$HOME/.duckdb` at each start: `HOME` must be
writable, a tmpfs holding it must allow exec (`/tmp:exec`), and the container needs outbound HTTPS to
`extensions.duckdb.org`. The process must also be able to read the store's `lake/` files (open-data-store creates
them `0700` for its own uid). Configuration:
`MOF_COMPANIES_CATALOG`, `MOF_COMPANIES_DATA_ROOT`, `MOF_COMPANIES_QUERY_TIMEOUT_S`,
`MOF_COMPANIES_MAX_COMPANIES`, `MOF_COMPANIES_MAX_CONCURRENCY`, `MOF_COMPANIES_Q4_RULE` (see [Configuration and limits](https://github.com/MyOpenFund/myopenfund-mcp#configuration-and-limits)).

| Tool | What it does |
|---|---|
| `companies_resolve` | Find companies by name (former names too), ticker, CIK or entity id; returns candidates. |
| `companies_facts` | Raw reported facts of up to `MOF_COMPANIES_MAX_COMPANIES` companies, as filed, with filing reference and provenance; `companies_without_rows` names the requested companies with no row for the call's arguments (on any page). |
| `companies_fundamentals` | Standardised concepts and ratios per company and period, with their provenance; `companies_without_rows` as in `companies_facts`. |
| `companies_filings` | A company's filings (`forms`, report-period window) with `accepted_utc`, the time each became public on EDGAR: the event date for share-price studies. `accepted_is_fallback` marks an acceptance time EDGAR did not give (end of the filing day, New York). The store covers report forms (see `covered_forms` in the result); other forms, and omitted `forms` (= all), are read from SEC, or, when only the store can answer (`MOF_COMPANIES_SOURCE=store`, or no SEC contact), the covered forms are answered and `covered_forms`, `all_forms_covered` and `forms_not_covered` say what the store could not. `companies_without_rows` names the requested companies with no filing for the call's arguments. |
| `companies_fetch_filings` | **act tier.** Download companies' filings (`forms`, report-period window; at most `MOF_FILINGS_MAX_DOCS` per call) and queue them for indexing on this machine; returns at once with each document's `doc_id` and `state` (`queued`, `fetching`, `indexing`, `partial`, `ready`, `failed`, with a fixed `error` text). Fetching again is harmless: a ready document stays ready, a partial or failed one resumes. `companies_without_results` names each requested company with no filing of these forms in this period at SEC (`reason` `no_matching_filing`). |
| `companies_search_filings` | Hybrid search (dense + BM25) over the passages indexed so far of the fetched filings (`companies`, `forms`, period, `filed_to`); `filed_to` (a day, included) keeps only filings filed on or before it, for what was public at a past date (EDGAR dates a few filings before it accepted them: those count from their New York acceptance day; a filing with no acceptance time recorded, from an older fetch or because EDGAR gives none, counts from its filing day, and `filing_day_only` counts such filings in the result: fetching again helps the first case only): the period filters the report period, not the filing date, and a filing without a filing day is left out. Hits carry `company`, `cik`, `form`, `filed`, `section`, `url` (the filing's primary document on EDGAR; its folder for some documents indexed by an earlier version), `doc_id`, `chunk_id`, `text`, plus `indexed`, the documents `not_ready` and the `filed_to` used. `companies_without_results` names each requested company no hit is from, with the `reason`: `not_fetched`, `no_matching_filing` (fetched, but none of these forms in this period, or none filed by `filed_to`), `not_indexed` (none of its filings is fully indexed yet: search again later) or `no_passage` (searched, none of the hits is from its filings). Passages explain; figures come from `companies_fundamentals` (standard items such as capex, and ratios) or `companies_facts` (raw XBRL tags). |
| `companies_read_filing` | A fetched filing's stored text, bounded: from a hit's `chunk_id` (or `around` it), a `section`, or the start; continue with `next_chunk_id` / `next_offset` while `more`. |
| `datasets_list` | The datasets the store publishes: name, version, kind, licence, row estimate. |
| `datasets_describe` | Columns (type, allowed values, doc), natural key and licence of one dataset. |
| `datasets_read_asof` | Rows of a dataset as known at `as_of`, with structured filters (no free SQL), paged with `next_cursor`. |
| `datasets_export_csv` | The same rows as CSV text to save or paste; refused, never cut, above `MOF_MCP_MAX_RESULT_CHARS`. |

- **Point in time.** Company data is bitemporal: `as_of` (a timestamp, default now; a value without an
  offset is read as UTC) returns what was publicly known at that moment, so a restatement filed later
  does not leak into an earlier view. Results echo the `as_of` used. Datetimes are UTC.
- **Concepts and ratios are company-corpus's.** The server computes none: it calls company-corpus for the
  concept catalogue, the ratios, the derived quarters and the TTM. The store keeps the values as filed,
  year-to-date ones included (the 9-month values: `fundamentals` 3.1.0, frequency `ytd9`).
- **Derived quarters.** Many companies file their cash-flow statement year-to-date only (6 and 9 months),
  and almost none files a fourth quarter. `companies_fundamentals` therefore lists, as ordinary
  `quarterly` rows, the standalone quarters company-corpus derives from filed values of the same concept
  and fiscal year: **Q2 = 6M − Q1, Q3 = 9M − 6M, Q4 = FY − 9M**. A filed quarter always wins; a quarter
  whose inputs were not both filed is absent, never estimated nor chained from another derived quarter;
  per-share values and balance-sheet values are never derived; a negative difference is kept as it is.
  Each row says what it is:
  - `derived`: on a concept row, the formula (`6M - Q1`, `9M - 6M`, `FY - 9M`; `location` is `derived`,
    `original_tag` is `derived:<tag>`); on a metric row, `derived input` when the ratio, TTM included,
    rests on a derived quarter; null on filed rows and on computed totals (`computed:<tag>`).
  - `filing_ref` and `known_at` of a derived row: the latest filing used (often a later 10-Q re-reporting
    the 6-month value as a comparative), so the quarter exists from the filing of its later input on
    (`as_of` before it: absent).
  - `period_published` and `period_accession`, on every concept row: the filing that first published the
    row's period (for a derived quarter, the 10-Q for Q2/Q3, the 10-K for Q4); null when unknown.
  - gap rows (company-corpus 0.5.0): where competing derivations of one quarter disagree, the quarter is
    listed as a row with `derived` 'ambiguous', `value` null, `original_tag` null and `candidates` (each
    candidate value with its inputs); a metric resting on it says `ambiguous input`, has `value` null and
    lists `ambiguous_inputs`. Both keys exist on gap rows only. Never pick a candidate as the value.

  The filed 6-month year-to-date rows of a company that files quarters are derivation inputs: they are
  hidden where a filed quarter ends, where a quarter derived in a fiscal year with a filed quarter ends, and
  as a lone second half (H2) in such a year (company-corpus 0.4.0); `companies_facts` still shows them. A company that files no quarters (a semiannual reporter)
  keeps its 6-month rows. A semiannual reporter that also files a 9-month value gets derived Q3 and Q4
  (`9M - 6M`, `FY - 9M`; its H1 and H2 rows stay): their values are right, but `period_published` and
  `period_accession` are null on them and no quarterly metric is computed from them. The quarterly TTM gains the derived
  quarters too: by default (`MOF_COMPANIES_Q4_RULE=ytd9`) a fourth quarter the company did not report on its
  own is FY minus the 9-month year-to-date, the rule of company-corpus's published outputs; a TTM window
  needing a value the company did not file is absent (no row), never computed another way.
  `sum_of_quarters` instead takes FY minus Q1, Q2 and Q3 whenever those three quarters exist, filed or
  derived.
- **Currency.** Each period of `companies_fundamentals` is in the currency it was first published in, and every
  row says which (`currency`: null on a concept that is not money, such as a share count; on every metric,
  the currency of its period). A company that changes its reporting currency therefore changes currency from one year
  to the next: never compare or sum its rows across the change. When it restated earlier periods in its latest
  currency, `restated_periods` lists them, and `include_restated=true` adds those figures as rows of kind
  `restated_concept` and `restated_metric`, with the filing that restated them: the company's own figures, only the
  items it restated, never an exchange-rate conversion, and unknown before that filing (`as_of`). `currency_dropped` lists, per period, the
  concepts filed only in another currency: they have no row in that period's currency, which is not "not reported"
  (another period ending on the same date may show the balance in its own currency). Both lists follow the
  period and frequency filters, `currency_dropped` the concept filter too, and are empty for a company that never changed currency.
- **Broad capex.** Some IFRS companies file one line for the purchase of property, plant and equipment together with
  intangibles, investment property and other non-current assets. When there is no narrower line, `capex` takes it and
  the row carries `broad_definition: true`, as do the metrics resting on it (free cash flow, capex intensity...). Their
  `display` ends with "(broad definition)", so that a copied figure keeps the warning. The key is absent on every other row. Such a capex is not comparable with a plain one: drop those rows to keep
  property, plant and equipment only.
- **Ready-to-copy fields.** Added next to the existing ones (no field changed): every `companies_facts` and
  `companies_fundamentals` row carries `display`, the value scaled with its unit (currencies in bn or M with at least
  three significant digits, `$198.3bn`, `$2.52bn`, `-$12.3bn`, `512.3M EUR`: a `$` only for USD; `$6.13/share`; `15.2bn shares`; `36.2%`, `1.85x`,
  `45.3 days`; XBRL `pure` as a plain number, never turned into a percentage; null without a value), and
  `filing_url`, the EDGAR folder of `filing_ref` (as `url` in `companies_filings`; on a metric row, which has no
  `filing_ref`, the folder of the latest filing among the concept rows of the same company and period end;
  null when no accession is known). A `companies_fundamentals` row whose `derived` is set also carries
  `derived_note`, one sentence built from the row: `derived (not filed): Q4 = FY2025 - 9-month YTD`, `rests on a
  derived quarter (computed from year-to-date values, not filed)`, `disputed, no value: 2 candidates (...)`,
  `no value: rests on a disputed quarter (capex 2024-09-30); see ambiguous_inputs`. The key is absent on rows
  without a mark. Rows are about 100 characters longer than before: at `MOF_MCP_MAX_ROWS` (200) a page stays
  well under the default `MOF_MCP_MAX_RESULT_CHARS`.
- **`frequency`.** In `companies_fundamentals`, `annual`, `quarterly` and `semiannual` also return the
  balance-sheet values (frequency `instant`) dated at the ends of the included periods, as the ratios use
  them; `instant` alone returns balance-sheet values only. In `companies_facts`, `frequency` filters the
  filed column as it is (raw), including `semiannual` and `ytd9` (the 6- and 9-month year-to-date values
  the derived quarters come from; `companies_fundamentals` has no 9-month periods).
- **Sector unknown.** There is no SIC classification yet: `sector_relevant` is null on the
  sector-sensitive ratios and true on the others.
- **CSV.** `datasets_export_csv` takes the same arguments as `datasets_read_asof`; decimals are written
  exactly (a column's decimals share the widest scale, so `1.5` can appear as `1.500000`). With no rows, the
  header alone if `columns` is given, else an empty string.
- **Sources.** The `sources` dataset holds the store's declaration of each source code: its `licence`,
  `terms_url`, `attribution`, the flags `redistribution`, `public_display` and `ml_training` (null: not
  stated) and its `origin` (`adapter`, `file`: a history you imported, such as your broker's export, or
  `operator`). Read it like any dataset (`datasets_read_asof` with `dataset` `sources`). One owner per
  install: every row of every dataset is served, whatever its source; the declarations describe the
  licences, they never filter. Respecting them is the owner's call (who the deployment serves, what is
  shared).
- **Time budget, and a store read over SMB.** One call, all its store reads together, gets
  `MOF_COMPANIES_QUERY_TIMEOUT_S` seconds (default 20) and then answers `[timeout]`. The default is sized
  for your store host, where the server runs next to the store and reads `lake/` from local disk. Read over SMB
  instead (measured from a Mac, 2026-11), `companies_fundamentals` took 42 to 51 s cold and about 17 s
  warm, so the default fails cold calls. A deployment that reads the store over SMB (or another network
  share) should raise `MOF_COMPANIES_QUERY_TIMEOUT_S`, e.g. to 90; the client's own tool-call timeout must
  then be longer than that too.

### Market prices

`market_prices` and `market_etfs` (namespace `market`) are mounted whenever the `[market]` extra is installed, with no setting
needed (`pip install "myopenfund-mcp[market]"`: `myopenfund-market-data` 0.4 and
`myopenfund-open-data-store` 0.6, from PyPI). Without the extra the server starts without them
(`server_info` reports `"market": "not installed"`), unless `MOF_MARKET_SOURCE` asks for `store` or `live`,
which refuses to start. Reading the store (mode `store`, or `auto` with a store) also needs the `[companies]`
extra and `MOF_COMPANIES_CATALOG`: the market datasets live in the same store as the datasets tools. The
tool calls market-data's Python API (`market_data.api.prices`), the same code path as a notebook: nothing is
computed here.

| Tool | What it does |
|---|---|
| `market_prices` | Daily prices of up to `MOF_MARKET_MAX_INSTRUMENTS` instruments from `start` to `end` (ISO dates, inclusive), `adjust` `raw` (close, volume, currency) or `total_return` (an index based 1.0 on the first session of the range with a price). `instruments`: tickers, live or from the store, plain or qualified by their exchange (`"SAP GY"`); ISINs, FIGIs, CIKs and `mof:` instrument ids resolve through the store only; in the store a ticker names whoever held it over the requested range (its end, then its start, then today), a delisted company included (a live source takes tickers: a CIK, a `mof:` id or a `source:symbol` is never sent to it, `[market_unknown_instrument]`; a FIGI goes as typed and the provider answers). `source`: one source code to read alone (`tiingo`, `massive`, one of your own file sources, ...: the `sources` dataset lists them); live fetches take `tiingo` (default) or `massive`. `mode`: `auto`, `store` or `live` (omitted = `MOF_MARKET_SOURCE`). `as_of`: a point in time (ISO 8601, UTC without an offset; omitted = now), see below. |
| `market_etfs` | Which ETFs are available, among the 120 US-listed ETFs of market-data's catalogue `mof_etf_v1`. `query`: what the ETF should hold, in English words ("long US Treasuries", "iShares gold", "Japan"); every word must match, and what a fund leaves out ("ex US") does not count. `asset_class`: `equity`, `fixed_income`, `commodity`, `currency`, `real_estate` or `multi_asset`. Without either, the whole list in short (`available`: each exposure and its tickers); it also comes when nothing matches. See below. |

- **ETFs (`market_etfs`).** Needs no store and no key: the list is data of the market-data package. Each ETF gives its
  exposure in plain words, class, region, issuer, `index` (the one tracked today; null = not verified), legal form,
  `futures_based`, and `prices`: `from` `store` with, per source, the first and last session it holds
  (`first_session` is the first day with a price there, not the ETF's launch), or `from` `live` with the default live
  source, whose first session is known only once fetched (null), or `from` null (mode `store`, not held).
  `live_key_configured` says whether that source's key is set. It follows `MOF_MARKET_SOURCE`; a store that cannot be
  read never hides the list (`store_error`: the code). `chosen_on` and `selection_note` state that the list was chosen
  after the fact: a backtest over it carries that bias.
- **One owner per install.** Every row of the store is served to every caller of the deployment, whatever
  its source: the store's `sources` dataset describes each source's licence (see the datasets tools above)
  and never gates. What may be shared, and with whom, is the owner's call: a deployment that serves other
  people with a provider's data, or with the prices its own key fetches live, answers to that provider's
  terms.
- **Where each input is read.** `store` reads the store only (the same store as the datasets tools,
  `MOF_COMPANIES_CATALOG`), never a live source; `live` fetches only and never reads the store; `auto` reads
  the store when it holds the input over the range (at least one row), else fetches live, with a `reason`:
  `no_store`, `not_in_store`, `store_no_data` or `store_unavailable`. Every row carries `source` (`store` or
  `live`), `reason` when `auto` went live, and `source_code` (the provider of that price); `inputs` says
  where each input was read and its `instrument_id`, the one its rows carry: join rows to inputs on it ("AAPL
  and MSFT" gives two series, each tied to its input). Two inputs naming one instrument share its id, and its
  rows come once. A stored input's id is market-data's resolution of it (the mapping as it stands now, as for
  the rows; null in the rare case it cannot be resolved again and checked against the rows); a live input's is
  the id of its fetched series (`live:<source>:<symbol>`), not a store id. The store is read in one call for
  all the inputs (one more for a total return, to name each session's provider, and one read of the instrument
  mapping for their ids, unless one stored input and its rows already tie them).
- **Point in time (`as_of`).** The store is read as known at `as_of`: the prices, their corrections and the
  corporate actions (hence a total return) published by then, nothing later. market-data reads two things as
  they stand now whatever `as_of`: the instrument mapping (which instrument a ticker or FIGI names), and,
  when neither `MOF_MARKET_PRECEDENCE` nor `source` fixes it, the source order (the store's declarations): set
  `MOF_MARKET_PRECEDENCE` for a reproducible as-of backtest. A live source serves what it knows today (its
  corrections and corporate actions included), so live rows are as known now whatever `as_of`. With an explicit
  `as_of`, `auto` never trades the store for a live fetch: an input the store cannot answer as of then (nothing
  names it, no row known then, the store failing) is refused as in `store`; it fetches live only when no store
  is configured, and `mode` `live` always does (both say so). A future `as_of` reads as now. With an explicit
  `as_of`, a session after its date was
  not known then: an `end` after it is `[invalid_argument]` (refused, never cut), and so is an `end` on that date
for an input fetched live (a live row does not say when its close became known). The result echoes `as_of` (the
  call's time when omitted); each `inputs` entry says `as_known`: the `as_of` instant for a stored input read
  with an explicit `as_of`, else `now`; a `note` names what an explicit `as_of` did not cover.
- **Your own sources.** A history you imported into the store with market-data (a broker export, declared
  in `sources` with origin `file`) is read like any provider: its rows carry its `source_code`, keyed by
  `instrument_id`, and `source` reads it alone.
- **Several sources on one instrument.** The first source with a price wins each session, in market-data's
  order: the codes of `MOF_MARKET_PRECEDENCE` first, then the file sources (alphabetically), then the
  adapters in the order of market-data's `MOF_MARKET_ADAPTERS` (read from the server's environment), then
  the rest. So one series can span your own history, then the
  daily provider continuing it; each row names its `source_code`. Two file sources on one instrument that
  `MOF_MARKET_PRECEDENCE` leaves unordered are `[ambiguous_source]`, never a silent pick: list them in the
  setting (or pass `source`). A code of `source` or of `MOF_MARKET_PRECEDENCE` that the store neither
  declares nor holds is `[unknown_source]`, checked at each call against the store's declarations as they
  stand (the server starts whatever the setting says). Both refuse the call in `auto` too: no fallback to a
  live fetch. They come from the store read, so they answer only calls that reach the store: in `auto`, an
  input the store does not name goes live without the precedence being checked. Two series of one source that disagree on a session are `[invalid_argument]`: pass `source`.
- **No labels in stored rows.** Stored rows carry `instrument_id` only: never a ticker, a provider symbol or
  a label of your own history. Live rows also carry `input` (your own words). A live source is sent your
  inputs as typed: do not type a private label in a live call (`auto` reads the store first, so a name the
  store resolves stays there). Inputs that only the store resolves by their form (a `mof:` id, a
  `source:symbol`, a CIK) are never sent: `[market_unknown_instrument]`.
- **Keys.** A live fetch reads the key from the server's environment (`TIINGO_API_KEY`, `MASSIVE_API_KEY`):
  over stdio it is your own process, so your own key. A key is never a tool argument and never echoed:
  `[market_key_missing]` names the variable to set.
- **Quota files.** The live adapters remember the requests they sent (Tiingo's hourly, daily and monthly
  budgets, Massive's spacing) in small files under `MOF_MARKET_STATE_DIR` (market-data's variable; `off`
  keeps none), else the user cache folder (`~/.cache/myopenfund/market-data` on Linux). Keep that folder between runs so
  the budgets hold across restarts; a container needs it on a volume.
- **Bounds.** More than `MOF_MARKET_MAX_INSTRUMENTS` instruments is `[too_many_instruments]`; more than
  `MOF_MARKET_MAX_ROWS` rows, or a result above `MOF_MCP_MAX_RESULT_CHARS`, is `[result_too_large]`: refused,
  never cut. Store reads get `MOF_COMPANIES_QUERY_TIMEOUT_S`, live fetches `MOF_MARKET_LIVE_TIMEOUT_S`.
- **Live fetches spend the key's quota, and never wait past the call's budget.** At most
  `MOF_MARKET_LIVE_CONCURRENCY` (default 1) run at once; one more is answered `[market_busy]` at once, never
  queued. When the provider's budget asks the fetch to wait longer than the time left of
  `MOF_MARKET_LIVE_TIMEOUT_S` (Tiingo's free plan allows 50 requests in any hour: the 51st waits until the
  oldest is an hour old; a `Retry-After`), the call answers `[limit_exceeded]` at once with the wait in
  seconds, without sending the request: ask again after it. Tiingo's daily (1,000 requests) and monthly (500 distinct symbols) caps
  are `[limit_exceeded]` too. A fetch that runs past `MOF_MARKET_LIVE_TIMEOUT_S` all the same (a slow answer)
  answers `[timeout]`, but its worker thread cannot be stopped: it may go on and finish its fetch (the quota
  is spent, the rows are dropped), and it keeps its slot until it ends, so calls meanwhile are
  `[market_busy]`.
- **Massive's free plan** allows 5 requests a minute and about two years of history: a start before its
  window is `[invalid_argument]` before any request (use `tiingo` for older prices), and a request outside
  the plan (HTTP 403) is `[limit_exceeded]`. A raw fetch is about one request per instrument, and a total
  return through Massive pages through every dividend and split of the range. With the defaults
  (`MOF_MARKET_MAX_INSTRUMENTS=10`, `MOF_MARKET_LIVE_TIMEOUT_S=60`), ten Massive instruments do not fit the
  budget (the sixth request would wait past it: `[limit_exceeded]`): ask for at most about 5 per call, or
  raise `MOF_MARKET_LIVE_TIMEOUT_S` (and the client's own tool-call timeout).
- **Removed settings.** `MOF_MARKET_RESTRICTED_ALLOW`, `MOF_MARKET_NO_RESTRICTED_CLIENTS` and
  `MOF_MARKET_TOOL_ONLY_SOURCES` (an earlier draft's per-client gate) no longer exist: a value left in a
  deployment's environment is ignored, with one warning at start naming it.

### Macro statistics

The `macro_*` tools are mounted whenever the `[macro]` extra is installed (`myopenfund-macro-data`). They call its
public Python API, the same as a notebook: nothing is computed here. Live reads need `FRED_API_KEY` (free) in the
server's environment for the US series; `macro_catalog`, the calendars and the euro-area series need none.

| Tool | What it does |
|---|---|
| `macro_catalog` | Which series exist, found in English words (`query`: "euro area inflation", "US jobs"); every word must match. Each series says whether it can be read without a store (`live`) and whether this server's store lists it (`in_store`). |
| `macro_series` | The values of one series: `series_id` (or any FRED code), `start`, `end`, `as_of`, `view` (`asof`, or `first_release`: the first value published), `allow_tier_c`, `mode`. Without `start`, the last `MOF_MACRO_DEFAULT_PERIODS` periods, and `earlier_periods` counts the others. `latest_period` and `latest_known_at` say how recent the whole series is, whatever the range. |
| `macro_calendar` | Official release dates between two days (BLS, BEA, Eurostat): `start`, `end`, `release_id`, `as_of`, `mode`. |
| `macro_surprises` | For each release, the first published figure, what was expected just before, and the difference: `series_id`, `start`, `end`, `method` (`naive`, `nowcast`, `survey`), `as_of`, `mode`. |

- **Where a call reads.** `store` (the store of `MOF_COMPANIES_CATALOG`), `live` (the official sources, nothing
  stored) or `auto` (default, `MOF_MACRO_SOURCE`): the store when it holds the series, else live with a `reason`. For
  the calendar, `auto` is live, or the store with a past `as_of`.
- **Dates.** `period` is what the number is about, `known_at` when it became public; `known_at_kind` says whether
  that time is official (`published`), worked out from the release rule (`estimated`) or when we first saw the value
  (`collected`). A live read dates releases by rule: a store with captured calendars can date one an hour or a day
  later, never earlier.
- **Point in time (`as_of`).** Only what was known then: a revised figure comes back as it stood
  that day. A live read honours a past `as_of` for the sources that keep every version (FRED, the ECB's
  real-time database), and refuses it for those that serve today's values only (`[macro_live_unsupported]`). With
  `as_of`, a store that fails is an error, never replaced by a live read. The description of the series, the dating
  rules and the corrected dates are read as they stand now.
- **What is not said is written.** `findings` holds what macro-data reports: periods withheld, corrected dates,
  sources that disagree, parts of the history not read. Tier C values (today's values standing for a history nobody
  captured) are withheld and counted, unless `allow_tier_c` is true; each such row then says `pit_tier` `C`.
- **How recent.** `macro_series` and `macro_surprises` give `latest_period` and `latest_known_at`, the newest of the
  whole series as read (with `as_of`, as known then), and a note when the range asked is empty while the series has
  rows. A store that stopped loading shows there: the tools do not tell what the source has published since.
- **Calendar limits.** Only `releases_covered` are known: another release is unknown, not absent, and asking for it by
  `release_id` is `[not_found]` (the message lists those covered, or says why its calendar was not read). A calendar that
  could not be read is in `missing`; the BLS one (US jobs, CPI) needs `MACRO_DATA_CONTACT_EMAIL`, sent to BLS only. In
  a store, a release moved to another day can still show on its first day; `event_status` `unconfirmed` means its
  time has passed and the calendar did not confirm it.
- **Surprises.** `naive` is a simple statistical forecast from the series' own past, **not** the analysts' consensus;
  `nowcast` and `survey` are read from the store only. `actual` is measured as `measured_as` says (a monthly change
  in percent, for example). Live euro-area surprises and first releases are refused: the flash estimates that give
  their first figure are read by macro-data's own job.
- **Bounds.** At most `MOF_MACRO_MAX_ROWS` rows (refused, never cut); `MOF_MACRO_LIVE_CONCURRENCY` live reads at once
  (`[macro_busy]`), each within `MOF_MACRO_LIVE_TIMEOUT_S`. A live read takes 10 to 90 seconds: allow for it in the
  client's own tool-call timeout. One past its time keeps its slot until it ends.

### Backtests

The `[backtest]` extra (`pip install "myopenfund-mcp[backtest]"`) adds four tools, computed by quant-lab. Without it the server
runs without them (`server_info` reports `"backtest": "not installed"`).

| Tool | Tier | What it does |
|---|---|---|
| `backtest_prepare` | act | Completes the idea with defaults, finds and freezes the prices, returns `recap` and a `plan_id`; or `questions` when only the person can settle something; or, when prices take long to read, an id to follow. Runs nothing. |
| `backtest_run` | act | Starts the test of a `plan_id`, with `confirmed=true` once the person said yes to its recap. It takes no rule and no price: what runs is what was shown. |
| `backtest_status` | read | Progress, then the short answer: `text` to show, `answer` with its figures. |
| `backtest_report` | read | The full page: opened in the browser over stdio (`MOF_BACKTEST_OPEN`), the resource `backtest://<run_id>/report.html` over HTTP, for the model to read and summarise. |

- **A yes is needed, and cannot always be proved.** When the client can put a question to the person (MCP elicitation), the
  server asks it itself, with the recap of the stored plan. Otherwise it relies on the model waiting for the answer.
- **What runs is what was shown.** A plan is its sheet and its prices, checked before the run and copied with it. A plan changed
  since its recap is `[plan_changed]`.
- **Make money, or beat something.** The answer has both questions. `benchmark` names what to beat (`"SPY"` for the S&P 500): its
  prices are found with the others, and it is compared with, not bought, unless it is also in `instruments`.
- **Tries are counted** per idea (`idea_id`), and per client over HTTP. The count is never removed. The bar a result must
  clear grows with them, and the answer says how many tests there were in all: a test asked again after others were tried is
  run again (it adds no try). With none since, the run already made is given, `state` `already_run`, with its date.
- **Prices**: the store first (`MOF_MARKET_SOURCE`), then live with the server's key, or the person's file. They are frozen
  with the plan: a new version of an idea reads nothing again, unless `refresh_data` is asked.
- **Prices that stop early in the store** (more than 10 days before the test ends, or five sessions before the others') are
  looked up live before the test takes the instrument for one that left the market, however long the list. Above
  `MOF_BACKTEST_LIVE_WARN` instruments to read live, the person is asked first and may keep the store's prices
  (`store_only`); without a start date, the names whose stored history starts after 1980 are read too. When prices are not
  looked up (that choice, no key or a refused one, the day's allowance, `MOF_MARKET_SOURCE=store`), `warnings` names the
  instruments and their last day.
- **Quitting the application stops a running test**, since its server stops with it. `backtest_status` then says so, and the plan
  can be run again.
- **For several clients** (HTTP), each has its own plans, runs and count, its folder of price files, one live read at a time and
  a daily allowance (`MOF_BACKTEST_DATA_DIR`, `MOF_BACKTEST_LIVE_PER_DAY`, `MOF_BACKTEST_KEEP_DAYS`...).

## Skills

The server also publishes [Agent Skills](https://github.com/modelcontextprotocol/ext-skills) (MCP skills
extension): short instructions, as `skill://<name>/SKILL.md` resources, on answering common analyst
questions with these tools. Base skills explain one family of tools; recipes produce a fixed deliverable.

| Skill | Kind | For |
|---|---|---|
| `company-figures` | base | Standard financials and ratios with `companies_fundamentals`, peers aligned by fiscal year. |
| `point-in-time` | base | What was known at a past date (`as_of`, `known_at`), restatements, filing times (`accepted_utc`). |
| `raw-xbrl-facts` | base | Raw XBRL tags with `companies_facts`, when no standard concept fits. |
| `filing-text` | base | Fetch, search, read and quote the text of 10-K and 10-Q filings. |
| `company-tear-sheet` | recipe | One-page overview: five fiscal years, peers, management quoted, sources. |
| `earnings-update` | recipe | Latest 10-Q against the prior quarter and the same quarter last year, MD&A changes. |
| `backtest-panel` | recipe | Table of company figures as known at an `as_of`, event times, reproducibility note; points larger panels to company-corpus. |
| `test-an-idea` | recipe | A trading idea tested on past prices: questions, a recap to agree to, the test, a short answer, the report. Its guide comes from the installed quant-lab. `MOF_BACKTEST_SKILL=false` turns it off; the four `backtest_*` tools stay. |
| `fact-check` | recipe | Each figure of a text: verified, differs, verified as of a date, or not found, with its source. |

A skill is served only when every tool it cites is mounted: without the filing-text tools, `filing-text`,
`company-tear-sheet`, `earnings-update` and `fact-check` are not served; without the `[backtest]` extra,
`test-an-idea` is not. `server_info` lists the served
skills with the digest of each `SKILL.md`. Served by default since 0.4.1 (0.4.0 shipped them off until their
bench passed); `MOF_SKILLS_ENABLED=false` serves none.

**Clients that load them** (beta everywhere, November 2026): Claude Code 2.1.331 or later, in interactive
sessions only (not `claude -p`, cloud sessions or the Agent SDK; Anthropic models only), as
`/<server>:<skill>`; claude.ai and Claude Desktop connectors (a remote connector, so the HTTP deployment);
VS Code 1.147 or later (Copilot chat; some setups need `chat.agentHost.mcpSkills.enabled`). Some other clients
(fast-agent, MCPJam, mcpc, MCP Inspector 2.6 or later) load them in beta; for clients driving local models
(Ollama-based, LM Studio) we found no support (November 2026).

**Approval.** Claude Code asks you to approve each version of a skill before using it; other clients may.
A new version is a new digest of its `SKILL.md` in `server_info`: a skill's `metadata.version` is the
release in which it last changed, so a release that leaves a skill alone does not ask for approval again.

**Other tools.** The skills are plain folders: copy them into any tool that reads Agent Skills, e.g. a
project's Claude Code skills folder:

```bash
mkdir -p .claude/skills
root="$(uvx --from myopenfund-mcp python -c 'import myopenfund_mcp.skills as s; print(s.SKILLS_ROOT)')"
for skill in "$root"/*/SKILL.md; do cp -R "$(dirname "$skill")" .claude/skills/; done
```

Installed with pip in a virtual environment, run `python -c ...` from that environment instead of
`uvx --from myopenfund-mcp python -c ...`. From a clone, the skill folders are `src/myopenfund_mcp/skills/*/`.
A copied skill still needs this server's tools.

## Errors

Tool errors are MCP tool errors whose message starts with a stable code, `[code] message`, so agents can
branch on the code and show the message.

| Code | Meaning | What to do |
|---|---|---|
| `invalid_argument` | A bad argument: `limit` outside `[1, MOF_MCP_MAX_ROWS]`, a cursor this server did not issue, `date_from` after `date_to`, a `doc_type` filter or grouping without `corpus` (the message lists each corpus's codes: ask the user which corpus, or infer it), a value the vault database refuses (a `since` offset beyond ±15:59, a NUL character in a text argument); for companies and datasets, `period_from` after `period_to`, a filter value of the wrong type for its column, `'all'` combined with other metrics; for `rag_search`, a blank query, a string where a JSON array is expected, an empty array, a date not written `YYYY-MM-DD`, an `include_undated` that is not a JSON `true` or `false`, a filter value the collection does not hold (the message lists the valid ones). | Fix the argument; pass `next_cursor` unchanged. |
| `not_found` | No document with that `doc_id` (in that `corpus`, when one is given: omit `corpus` to look in every corpus). For `companies_read_filing`: no stored chunk with that `chunk_id`, or no such `section` in the document (the message lists its sections). For `companies_search_filings` with `filed_to`: filings were fetched, but none was filed by that day (the message gives the first later day one was public, when known). For `macro_calendar`: no calendar read lists that `release_id`, or its calendar could not be read (the message says which); for `macro_series` and `macro_surprises`, a store that lists the series without holding it. | Find ids with `vault_search_documents`; for a filing, take `doc_id` and `chunk_id` from `companies_search_filings`; with `filed_to`, fetch an earlier period; for a release, take an id the message lists. |
| `timeout` | The vault query, the company store read or the SEC requests exceeded the call's time budget (`MOF_MCP_QUERY_TIMEOUT_S` / `MOF_COMPANIES_QUERY_TIMEOUT_S`, plus `MOF_SEC_CALL_BUDGET_S` when SEC is read); for `market_prices`, the store read (`MOF_COMPANIES_QUERY_TIMEOUT_S`) or a live fetch that answered too slowly (`MOF_MARKET_LIVE_TIMEOUT_S`: the fetch may still finish and spend its quota). A `companies_fetch_filings` timeout says whether the documents may already be queued. | Narrow the filters; for SEC, call again (the cache keeps what was read). |
| `schema_outdated` | The vault database lacks a column or table the pinned vault-query reads: the vault is older than this server (see Minimum vault schema under [Tools](https://github.com/MyOpenFund/myopenfund-mcp#tools)). | Deploy the vault (and run its ingestion) first; check the deployment. |
| `backend_unavailable` | The vault database or the company data store is unreachable (or refused the query); on a company read from SEC, an SEC answer that cannot be read, or an HTTP error other than those of `sec_unavailable` and `sec_refused` (SEC's "Request Rate Threshold Exceeded" page is a 403), remembered for `MOF_SEC_FAILURE_TTL_S` (the message then names SEC, not the store); for the filings tools, an unexpected failure of the local index; for `market_prices`, the store in `store` mode, or the live source failed (the log names the class only). | Retry later; check the deployment. |
| `rag_unavailable` | `rag_search` cannot answer. The message starts with a reason: `qdrant_unreachable` (connection refused, or no answer within `MOF_RAG_QDRANT_TIMEOUT`; also the answer given at once while a failed collection check is remembered), `qdrant_auth` (API key refused), `qdrant_error` (another error from Qdrant), `collection_missing`, `collection_mismatch` (vector size or distance), `model_unavailable`, `model_integrity`, `search_refused` (Qdrant refused this one search, most often a filter on a field without a payload index: the other searches are served), `timeout` (the call's own budget, `MOF_RAG_CALL_TIMEOUT_S`, ended while its search was running), `busy` (it ended before one of the `MOF_RAG_MAX_CONCURRENCY` slots was free), `internal_error` (the search failed with an error the server does not expect; the log names its class). It never holds the host, the key, Qdrant's response or the engine's own error text. | Retry later for `qdrant_unreachable`, `qdrant_error`, `timeout` and `busy`; for `internal_error`, retry and report it if it lasts; for `search_refused`, retry with fewer filters (without the date bounds first); the others need the deployment fixed. |
| `limit_exceeded` | `rag_search` was asked for more passages than `MOF_RAG_MAX_LIMIT`; `companies_search_filings` for more than `MOF_FILINGS_SEARCH_MAX_LIMIT`; `companies_fetch_filings` matched more filings than `MOF_FILINGS_MAX_DOCS`. For `market_prices`, the live source's budget: a wait longer than the time left of `MOF_MARKET_LIVE_TIMEOUT_S` (the message gives it in seconds), Tiingo's daily or monthly cap, or a Massive request outside its plan (HTTP 403). For the macro tools, the rate limit of the live source (HTTP 429). | Ask for at most the maximum the message names; narrow `forms` or the period, or fetch fewer companies at once; for market prices, ask again after the wait, or for fewer instruments; for macro data, wait a minute. |
| `result_too_large` | The result exceeds `MOF_MCP_MAX_RESULT_CHARS` (for `market_prices`, also `MOF_MARKET_MAX_ROWS` rows). Results are refused, never silently cut. | Ask for a smaller `limit` (`rag_search` names the largest that fits). |
| `ambiguous_company` | A company reference matches several companies. | Pick a candidate from the message and pass its CIK. |
| `unknown_company` | No company matches the reference. | Use `companies_resolve`. |
| `unknown_concept` | A concept key is not in the catalogue. | The message lists valid keys. |
| `unknown_metric` | A ratio key is not in the catalogue. | The message lists valid keys. |
| `unknown_dataset` | No dataset with that name. | Names come from `datasets_list`. |
| `unknown_column` | A filter or column is not in the dataset. | Columns come from `datasets_describe`. |
| `too_many_companies` | More companies than `MOF_COMPANIES_MAX_COMPANIES`. | Split the request. |
| `sec_contact_missing` | A company must be read from SEC and no `MOF_SEC_CONTACT` is set. | Set `MOF_SEC_CONTACT` (your name and e-mail) and restart. |
| `sec_refused` | SEC refused the requests as an undeclared automated tool. | Check `MOF_SEC_CONTACT` (a real name and e-mail). |
| `sec_unavailable` | SEC is unreachable or throttling after the retries (remembered for `MOF_SEC_FAILURE_TTL_S`). | Retry later. |
| `warming` | A company's facts are still being fetched from SEC; the message says how far. | Call again in a few seconds. |
| `no_facts` | SEC holds no XBRL financial facts for that company (a fund, or a foreign private issuer before XBRL). | Nothing to read from facts; its filings' text may still be fetched. |
| `not_fetched` | `companies_search_filings` or `companies_read_filing` on filings never fetched (for these companies, forms or period). | Call `companies_fetch_filings` first. |
| `index_not_ready` | Nothing is searchable yet among the fetched filings in scope; the message gives the progress and says whether indexing is in progress. | Call again in a minute; if nothing is in progress (partial or failed documents), call `companies_fetch_filings` again. |
| `index_unavailable` | The local filings index cannot be used: another process holds its folder (two MCP servers, or a server and `warm`, on one `MOF_CACHE_DIR`), or the server is shutting down. | Stop the other process, or give each its own `MOF_CACHE_DIR`. |
| `too_many_instruments` | More instruments than `MOF_MARKET_MAX_INSTRUMENTS` in `market_prices`. | Split the request. |
| `market_key_missing` | A live fetch has no key for its source in the server's environment, or the source refused it. The message names the variable (`TIINGO_API_KEY`, `MASSIVE_API_KEY`), never a value. | Set the variable (your own key) and restart. |
| `unknown_source` | `market_prices`: a `source`, or a code of `MOF_MARKET_PRECEDENCE`, that the store neither declares (its `sources` dataset) nor holds a series of for the requested instruments. | Pass a code the `sources` dataset lists; fix `MOF_MARKET_PRECEDENCE`. |
| `ambiguous_source` | `market_prices`: two file sources hold series of one requested instrument and `MOF_MARKET_PRECEDENCE` orders neither. | Order them in `MOF_MARKET_PRECEDENCE`, or pass `source` to read one. |
| `market_unknown_instrument` | Nothing in the store names the input, the live source knows no such symbol, or an input only the store resolves by its form (a CIK, a `mof:` id, a `source:symbol`) was to go live. Inputs are listed as you wrote them. | Pass a ticker; check the symbol. |
| `market_ambiguous_instrument` | An input names several instruments in the store; the message lists each candidate (qualified tickers, name, ISIN, composite FIGI, life). | Ask the user which one they mean (never pick), then pass its qualified ticker, ISIN, FIGI or instrument id. |
| `market_busy` | `MOF_MARKET_LIVE_CONCURRENCY` live fetches are already running (an abandoned, timed-out one included until it ends). Answered at once, never queued. | Retry in a moment. |
| `market_no_data` | No price in the range: from the `source=` asked for, or from the live source. | Widen the range or try another source. |
| `macro_key_missing` | A live macro read needs FRED and the server has no `FRED_API_KEY`, or FRED refused it. The message says which, never the key. | Set it (free), or check it, and restart. |
| `macro_unknown_series` | No series and no FRED code of that name. | Find the `series_id` with `macro_catalog`. |
| `macro_live_unsupported` | A live read cannot answer, or would mislead; the message says why. | Read a store, or change what the message names. |
| `macro_no_surprise` | The series has no surprise of that `method`; the message lists those it has. | Use one of them. |
| `macro_busy` | `MOF_MACRO_LIVE_CONCURRENCY` live macro reads are already running. | Call again in a moment. |
| `unknown_plan` | No backtest plan of yours has that id (another client's plan gets the same answer). | Prepare the backtest again. |
| `plan_changed` | The files of a backtest plan are no longer the ones it was prepared with. | Prepare the backtest again. |
| `unknown_run` | No backtest run of yours has that id (another client's run gets the same answer). | Use the `run_id` the run was started with. |
| `backtest_busy` | `MOF_BACKTEST_CONCURRENCY` backtests are already running on this server, or it is shutting down. Also, over HTTP: two preparations of yours are going on, or one read of live prices of yours (four on the whole server). | Wait for it to end, then call again. |
| `file_not_allowed` | Over HTTP, a price file that is missing, is not a CSV or Parquet file, or is not in your folder of `MOF_BACKTEST_DATA_DIR` nor in `shared/` (one answer for all, so that no client can look for files). | Name a file of your folder or of `shared/`. |
| `not_confirmed` | `backtest_run` was called without `confirmed=true`, or the person asked by the server did not say yes. Nothing ran. | Show the recap and wait for a yes. |
| `run_not_completed` | `backtest_report` on a backtest still running, or that failed. | Follow it with `backtest_status`. |

The backtest tools also pass on the codes of quant-lab (`bad_price_file`, `missing_key`, `provider_limit`,
`history_too_short`, `prices_too_late`, `prices_missing`,
`never_trades`, `ranking_needs_names`, `draft_incomplete`...), with its message and how to fix it.

Arguments that do not match a tool's input schema (wrong type, string too long, e.g. an over-long company
id) are rejected by the MCP framework before a tool runs, without a `[code]`. An unexpected internal failure reaches the client as a generic error
without details (they may hold connection strings); the server log has the rest. `rag_search` is the
exception: every error of its search is answered with a coded `[rag_unavailable]` reason, so nothing of
an exception reaches the framework (see Privacy in [Passage search](https://github.com/MyOpenFund/myopenfund-mcp#passage-search-rag)). Over HTTP, a missing or
unknown token is rejected with HTTP `401` before any tool runs.

## Tiers and tokens

- Two tiers: **`read`** (read-only tools) and **`act`** (every tool; implies `read`). An entry without a
  tier is `act`. `companies_fetch_filings` is the act-only tool (it downloads and indexes filings on the
  server's machine); a `read` client searches and reads what an `act` client fetched. A tool above the
  caller's tier is not listed to that caller and cannot be called.
- One token per client, each with its tier, in `MOF_MCP_TOKENS` as `client:sha256hex[:tier]`,
  comma-separated. Client ids are 1-32 characters of `A-Z a-z 0-9 _ . -`. The client id appears in the
  audit log line of every tool call (`tool=... client=... outcome=... ms=...`, on stderr; arguments are
  never logged) and of every resource read (`resource=<uri> client=... outcome=... ms=...`).
- Make a token with `myopenfund-mcp hash-token <client> [--tier read|act]` (in a container:
  `docker compose run --rm mcp myopenfund-mcp hash-token <client>`). It **generates** a random 256-bit
  token, prints it on stderr, and prints the `MOF_MCP_TOKENS` entry alone on stdout. Give the token to that client only; the
  server stores only its SHA-256 digest. It never accepts a token you supply.
- **Entropy:** digests are unsalted SHA-256, which is safe only for high-entropy random tokens such as the
  generated ones. Never use a passphrase or a hand-picked token.
- Revoke a client: remove its entry and restart. Configuration errors name the faulty entry by position,
  never by content, so a misplaced token is not echoed into logs.

### Warming the cache ahead of questions (`warm`)

```bash
.venv/bin/myopenfund-mcp warm --companies MSFT,AMZN --forms 10-K,10-Q --since 2022-01-01 [--until 2025-12-31]
```

Fetches the facts of each company (issuer tables and statement positions) and its filings in the window,
then downloads and indexes every document until it is `ready`, through the same code the tools use: later
questions are answered from the cache. Needs `MOF_SEC_CONTACT` and the `[companies,filings]` extras.
`--forms` defaults to `MOF_FILINGS_DEFAULT_FORMS`; `--poll-interval SECONDS` (default
`MOF_WARM_POLL_INTERVAL_S`) is the wait between two looks at the progress. Progress lines go to stderr
(`[warm] 12/20 documents ready (3 indexing)`). Exit codes: `0` all ready, `1` a step or document failed
(listed), `2` bad arguments or no `MOF_SEC_CONTACT`, `130` interrupted (Ctrl-C: the indexer closes within
`MOF_INDEX_CLOSE_TIMEOUT_S`). Run it again to resume: documents already `ready` are not fetched again;
facts are requested again once the companyfacts cache entries pass `MOF_CACHE_TTL_COMPANYFACTS_H` (24 h)
or SEC lists a newer 10-K, 10-Q, 20-F or 40-F, and filing lists after `MOF_CACHE_TTL_SUBMISSIONS_H` (1 h). It refuses `MOF_CACHE=off` and
`MOF_COMPANIES_SOURCE=store` (exit 2). It always reads SEC, never a company store: with
`MOF_COMPANIES_SOURCE=auto` the warmed facts serve as the fallback when the store is stale. With no progress
for `MOF_WARM_STALL_S` it lists the stuck documents and exits 1. If the filings index is open in another process
(a running MCP server), warm stops with a message: stop that server first.

## Configuration and limits

Environment variables only (a `.env` file in a deployment); see [`.env.example`](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/.env.example). An unset
or empty variable takes its default; a bad value stops the server at start, naming the variable.

| Variable | Default | Meaning |
|---|---|---|
| `MOF_MCP_TRANSPORT` | `stdio` | `stdio` or `http`. The Docker image sets `http`. |
| `MOF_MCP_HOST` | `127.0.0.1` | HTTP listen address. The Docker image sets `0.0.0.0` (inside the container). |
| `MOF_MCP_PORT` | `8000` | HTTP port (1-65535). |
| `MOF_MCP_PATH` | `/mcp` | HTTP endpoint path; must start with `/`. |
| `MOF_MCP_TOKENS` | unset | `client:sha256hex[:tier],...`; required when the transport is `http`. |
| `MOF_VAULT_DATABASE_URL` | unset | Vault Postgres URL, read-only role; unset = no vault toolset. Set `sslmode` explicitly (also avoids a wasted SSL attempt per call): `verify-full` with the provider's CA preferred; `require` as a fallback (encrypts, does not authenticate the server); `disable` only on a trusted private network. |
| `MOF_MCP_QUERY_TIMEOUT_S` | `20` | Postgres `statement_timeout` per call, in seconds (1-2147483). |
| `MOF_MCP_CONNECT_TIMEOUT_S` | `10` | Postgres connection timeout, in seconds (2-300). |
| `MOF_MCP_DEFAULT_ROWS` | `50` | Rows per page when the caller gives no `limit`; at most `MOF_MCP_MAX_ROWS`. |
| `MOF_MCP_MAX_ROWS` | `200` | Largest `limit` a caller may ask for. |
| `MOF_MCP_MAX_RESULT_CHARS` | `200000` | Largest tool result in characters (at least 1000); larger results are refused. The cap measures the result's text block (compact JSON); the protocol also carries the same data as structured content, so a response on the wire is roughly twice that size. |
| `MOF_MCP_MAX_ERROR_SAMPLES` | `5` | Error samples kept per row of `vault_runs_status`. |
| `MOF_MCP_MAX_TEXT_CHARS` | `2000` | Each error text in `vault_runs_status` is cut to this length. |
| `MOF_MCP_REDACT_KEEP_QUERY` | `www.cnmv.es/webservices/verdocumento/?e`, `…/?t`, `www.bankofengland.co.uk/-/media/?hash`, `ec.europa.eu/eurostat/?code`, `ec.europa.eu/eurostat/?p_p_id` | Official URLs whose document id is not redacted from `vault_runs_status` error texts: comma-separated `host/path/prefix/?parameter` (`host?parameter` for any path). The host must match exactly (no subdomain, port or userinfo; http or https), the path must start with the prefix, taken as whole segments, and hold plain characters only (no dot segment, escape, backslash or `;`), the parameter must be in the query, and its value must be made of identifier characters, with no escaped `&`, `;`, `=`, `?` or `#`; two URLs glued together get no exception. Every other parameter of that URL, secret-named ones, known key shapes and URL passwords are still redacted, and the same value on any other host or path too. A list replaces the default; `none` keeps no exception. A parameter that may carry a secret (`*key`, `*token*`, `*auth*`, `*pass*`, `*sess*`, `*sign*`, `*otp*`, `*cred*`, `*nonce*`, `*csrf*`, `*saml*`, `*cookie*`, `*jwt*`, `*ticket*`, `*sid`, `sig`, `pin`, `pw`, `access_code`...) is refused at start-up. |
| `MOF_COMPANIES_CATALOG` | unset | open-data-store catalogue connection string as the read-only `lake_reader` role (`postgres:dbname=<db> host=<host> port=5432 user=lake_reader password=<password>`); unset = no companies or datasets toolsets. Needs `MOF_COMPANIES_DATA_ROOT` too. |
| `MOF_COMPANIES_DATA_ROOT` | unset | Folder holding `lake/` as this host sees it; read-only is enough. Needs `MOF_COMPANIES_CATALOG` too. |
| `MOF_COMPANIES_QUERY_TIMEOUT_S` | `20` | Seconds one companies tool call may spend on all its store reads before it answers `[timeout]` (1-3600). |
| `MOF_COMPANIES_MAX_COMPANIES` | `10` | Most companies a single call may name (1-100). |
| `MOF_COMPANIES_MAX_CONCURRENCY` | `2` | Store reads running at once (1-16); a read abandoned at its time budget keeps its slot until it ends, so the next callers may also get `[timeout]` for a while. |
| `MOF_COMPANIES_Q4_RULE` | `ytd9` | How TTM derives a fourth quarter the company did not report on its own: `ytd9` = FY minus the 9-month year-to-date (the rule of company-corpus's published outputs; a TTM needing a 9-month value the store lacks is absent), `sum_of_quarters` = FY minus Q1, Q2 and Q3 (present whenever those three quarters are, filed or derived; some differ from company-corpus's). |
| `MOF_RAG_QDRANT_HOST` | unset | Qdrant host name or address, alone: a scheme, a path or a port (`qdrant:6333`) is refused at start, the port being `MOF_RAG_QDRANT_PORT`. An IPv6 address is given bare or in brackets. Unset = no rag toolset. Needs `MOF_RAG_COLLECTION` and `MOF_RAG_MODEL_CACHE` too. |
| `MOF_RAG_QDRANT_PORT` | `6333` | Qdrant HTTP port (1-65535). |
| `MOF_RAG_QDRANT_API_KEY` | unset | Qdrant API key; a **read-only** key is enough and recommended. Never logged, shown or put in an error. |
| `MOF_RAG_QDRANT_HTTPS` | `false` | Connect to Qdrant over TLS (`true` / `false`). Without TLS the key travels in clear: private network only. |
| `MOF_RAG_QDRANT_TIMEOUT` | `10` | Seconds **one request** to Qdrant may take (1-300, at most `MOF_RAG_CALL_TIMEOUT_S`); a call makes several (collection check after a failure, read of the filter values when due, read of the payload schema for a date bound in `auto` mode when due, search). A request that takes longer fails, and the call that made it answers `[rag_unavailable] qdrant_unreachable`. |
| `MOF_RAG_CALL_TIMEOUT_S` | `15` | Time budget of one `rag_search` call in seconds, its wait for a free slot included (1-3600, at least `MOF_RAG_QDRANT_TIMEOUT`). At its end the call answers `[rag_unavailable]` with `timeout` or `busy`. |
| `MOF_RAG_MAX_CONCURRENCY` | `4` | Searches running at once (1-64), in threads of the toolset's own. The calls in excess wait without holding a thread. |
| `MOF_RAG_CHECK_RETRY_S` | `5` | Seconds a failed collection check is remembered (1-3600): calls made meanwhile answer `[rag_unavailable]` at once. Also the longest the toolset takes to notice that Qdrant is back. A failed search is not remembered: it makes the next call run the check. |
| `MOF_RAG_COLLECTION` | unset | Collection searched (768-dimension cosine vectors of `intfloat/multilingual-e5-base`). Needs `MOF_RAG_QDRANT_HOST` too. |
| `MOF_RAG_MODEL_CACHE` | unset | Directory holding the embedding model files (about 1.1 GB), as an absolute path. Required with the rag toolset, for every transport: the model is never kept in a temporary directory. Fill it once, then mount it read-only. The process needs about 2 GB of memory while the model loads: give a container at least 3 GB. |
| `MOF_RAG_ONNX_THREADS` | unset | Threads of the ONNX runtime (1-256). Unset = one per core of the host; in a container with a CPU limit, set it to the limit. |
| `MOF_RAG_DEFAULT_LIMIT` | `8` | Passages `rag_search` returns when the caller gives no `limit`; at most `MOF_RAG_MAX_LIMIT`. |
| `MOF_RAG_MAX_LIMIT` | `20` | Largest `limit` a caller may ask `rag_search` for (1-1000); a larger one is refused with `[limit_exceeded]`. |
| `MOF_RAG_CODES_TTL_S` | `300` | Seconds the collection's filter values (source codes, doc types, languages) are kept before being read again (1-86400). |
| `MOF_RAG_CODES_RETRY_S` | `5` | Least seconds between two reads of the filter values that the TTL did not ask for: the read made before a value is refused, and the retry after a failed read (1-3600). |
| `MOF_RAG_DESCRIPTION_NOTES` | unset | One line of text appended to the description of `rag_search`: what the collection holds, what its codes mean (at most 1500 characters). See [Passage search](https://github.com/MyOpenFund/myopenfund-mcp#passage-search-rag) for a suggested value. |
| `MOF_RAG_DATE_FILTER_MODE` | `auto` | How a date bound of `rag_search` is applied (rag-engine's `date_filter_mode`): `auto` (the intervals on a collection where `date_start` and `date_end` both have a datetime index, the `date` field elsewhere), `interval` (always the intervals; a collection in strict mode without the two indexes refuses it: `search_refused`) or `legacy` (always the `date` field). Lower case, exactly. See [Dates](https://github.com/MyOpenFund/myopenfund-mcp#dates-in-rag_search). |
| `MOF_RAG_DATE_FILTER_REFRESH_S` | `300` | `auto` mode: seconds the collection's answer (are the two indexes there?) is kept before a date-bounded call reads it again (0-86400; `0` reads it before every date-bounded search). The longest the server takes to use the intervals once the indexes exist, without a restart. |
| `MOF_RAG_DATE_FILTER_RETRY_S` | `30` | `auto` mode: seconds before a collection whose answer could not be read is read again (1-3600). Meanwhile date-bounded calls use the last answer read, or `legacy` when none was. Such a failure refuses no call and is not remembered as an outage. |
| `MOF_COMPANIES_SOURCE` | `auto` | Where `companies_*` read each company: `auto` (per company, for the call's `as_of`: the store when it holds the company, SEC's latest report filing accepted by then and the statement positions of SEC's latest 10-K/10-Q/20-F/40-F accepted by then; else SEC; each row says `source` and, when relevant, `reason`; when SEC cannot be asked (no contact, or SEC down) store companies are served with `reason: freshness_unchecked`; without a store, SEC only and no `datasets_*` tools), `store` (needs `MOF_COMPANIES_CATALOG`) or `sec` (needs `MOF_SEC_CONTACT`). The companies toolset is mounted when a store or a contact is configured. Needs the `[companies]` extra, which now also installs `markitdown` and `magika` (document conversion for live filings). |
| `MOF_SEC_CONTACT` | unset | E-mail or name sent in the User-Agent of every request to SEC, as their fair-access rules ask. Printable ASCII, at most 200 characters. Never logged, shown or put in an error. |
| `MOF_SEC_MAX_RPS` | `5.0` | Requests per second to SEC (above 0, at most 10, SEC's own limit). |
| `MOF_SEC_TIMEOUT_S` | `30` | Seconds one request to SEC may take (1-600). |
| `MOF_SEC_RETRIES` | `4` | Retries of a failed request to SEC (0-20). |
| `MOF_SEC_CALL_BUDGET_S` | `50` | Time budget of one tool call that fetches from SEC, in seconds (1-3600). Past it the call answers that the company is still being fetched; the fetch goes on and a later call gets the result. |
| `MOF_SEC_POSITIONS_LOOKBACK_Y` | `5` | Years before now (before `period_to` when given) whose facts get their filings' statement positions fetched (three requests per filing) when a call names no period start (1-50); a call with `period_from` starts there instead. Either start is then moved back by `MOF_SEC_TTM_LOOKBACK_M` months. |
| `MOF_SEC_POSITIONS_DONOR_DEPTH` | `4` | Earlier report filings (10-K, 10-Q, 20-F, 40-F) looked through, newest first, for the statement positions a filing without its own borrows, as the store's concept selection does (0-40; three requests each). A filing whose donor lies deeper does not read the store's donor: its location reads `unknown` where the store reads `inferred`, or it borrows from an older filing the call reads anyway. |
| `MOF_SEC_TTM_LOOKBACK_M` | `20` | Months before the period's start (`period_from`, or the start `MOF_SEC_POSITIONS_LOOKBACK_Y` gives a call without one) whose facts' filings also get their statement positions, so the TTM, derived fourth quarters and prior-year averages of the period's ratios are the store's (0-120). A quarterly TTM spans four quarter ends up to 300 days back; its earliest quarter, when derived, reads a 9-month YTD up to 100 days earlier (`ytd9`: under 400 days, 14 months) or three quarters up to 300 days earlier (`sum_of_quarters`: under 600 days, 20 months); the prior-year averages read up to 385 days back. The default covers both Q4 rules; below 14 (or 20 with `sum_of_quarters`) a ratio may differ from the store's. At `0`, a call with `period_from` may lack the first derived quarters of its range (their earlier year-to-date input lies before the window); the default covers them. |
| `MOF_SEC_MEMO_COMPANIES` | `50` | Companies whose live tables (computed from SEC) are kept in memory for `MOF_CACHE_TTL_COMPANYFACTS_H`; past it the oldest built is dropped (1-10000). |
| `MOF_SEC_FAILURE_TTL_S` | `60` | Seconds a failed fetch of a company from SEC (SEC unreachable, refused, unreadable answer) is remembered: calls meanwhile get its error at once, even when it came after their time budget, instead of fetching again (1-3600). |
| `MOF_SEC_FRESHNESS_BUDGET_S` | `5` | `MOF_COMPANIES_SOURCE=auto` with a store: seconds a call gives the check of the store against SEC's filing list (one cached request per company, at most `MOF_COMPANIES_MAX_CONCURRENCY` at once). A company not checked by then is answered by the store with `reason: freshness_unchecked`, as are all of them for `MOF_SEC_FAILURE_TTL_S` after SEC failed during a check (1-600). |
| `MOF_CACHE` | `on` | Keep fetched data between calls: `on` or `off` (`off`: entries live for the process only). |
| `MOF_CACHE_DIR` | platform cache folder + `/myopenfund-mcp` | Absolute path (`~` is not expanded). Default: `$XDG_CACHE_HOME` or `~/.cache` on Linux, `~/Library/Caches` on macOS, `%LOCALAPPDATA%` on Windows. |
| `MOF_CACHE_MAX_GB` | `20` | Size of the cached HTTP bodies above which the oldest-written ones are removed (1-100000). The model files and the local index sit under the same folder, on top of this figure, and are never removed. |
| `MOF_CACHE_EVICT_TO` | `0.9` | Fraction of `MOF_CACHE_MAX_GB` the cache is shrunk to when it is over the limit (above 0, at most 1). |
| `MOF_CACHE_TMP_GRACE_S` | `3600` | Seconds a temporary file of an interrupted write is kept before eviction removes it (60-86400). |
| `MOF_CACHE_TTL_SUBMISSIONS_H` | `1` | Hours a cached filing list is reused (1-8760); live company tables are checked against SEC's filing list as often, and the `auto` store check reads it. The default was 24 in 0.4.x. |
| `MOF_CACHE_TTL_COMPANYFACTS_H` | `24` | Hours a cached company-facts file is reused (1-8760) while SEC's filing list shows no new 10-K, 10-Q, 20-F or 40-F; a new one (or a recent one whose facts are not in it yet) fetches it again from SEC. |
| `MOF_FILINGS_MAX_DOCS` | `40` | Filings downloaded and indexed by one call (1-1000). |
| `MOF_FILINGS_SEARCH_DEFAULT_LIMIT` | `8` | Passages `companies_search_filings` returns when the caller gives no `limit`; at most `MOF_FILINGS_SEARCH_MAX_LIMIT`. |
| `MOF_FILINGS_SEARCH_MAX_LIMIT` | `20` | Largest `limit` a caller may ask `companies_search_filings` for (1-1000); a larger one is refused with `[limit_exceeded]`. |
| `MOF_FILINGS_SEARCH_MAX_DOCS` | `40` | Fetched filings a `companies_search_filings` call without `companies` may cover (1-10000); with more fetched, the call is refused with `[invalid_argument]` asking for `companies`. |
| `MOF_FILINGS_READ_MAX_CHARS` | `40000` | Characters in one `companies_read_filing` page (min 1000, also capped by `MOF_MCP_MAX_RESULT_CHARS`); `more` and `next_chunk_id` / `next_offset` give the next page. Kept well under MCP clients' result limits (Claude Code refuses about 25k tokens). |
| `MOF_FILINGS_NOT_READY_LISTED` | `10` | Not-yet-ready documents listed in a search result (`not_ready`, 0-1000); `not_ready_total` counts them all. |
| `MOF_INDEX_WORKERS` | `1` | Embedding workers of the filings indexer: batches embedded in parallel, one per document (1-32). One more thread fetches and cuts the documents ahead of them. |
| `MOF_INDEX_BATCH_SIZE` | `32` | Passages embedded and added to the index in one step (1-1024), the unit of the indexing order (rag-engine's ONNX batch size; about 8-12 s on 4 CPU cores). |
| `MOF_INDEX_FIRST_BATCHES` | `1` | Batches of the MD&A (Item 7) of each company's newest queued document indexed in the first round, one company after the other, before any other work (0-100; 0 = no first round: document by document). See [How long it takes](https://github.com/MyOpenFund/myopenfund-mcp#how-long-it-takes). |
| `MOF_INDEX_FETCH_AHEAD` | `40` | Documents fetched and cut ahead of the embedding, at most (1-1000; a few MB of memory each). A company's newest queued document is fetched ahead whatever the count. Keep it at least `MOF_FILINGS_MAX_DOCS`: beyond the bound, documents cut later get their MD&A after the remainders of the documents already cut. |
| `MOF_INDEX_CLOSE_TIMEOUT_S` | `30` | Seconds the server waits at shutdown for the indexing step in progress (a batch, a download, the model load), 0-3600; one batch takes about 8-12 s on 4 CPU cores. Past it the index is released; the document is resumed (`partial`) next time. |
| `MOF_WARM_POLL_INTERVAL_S` | `5.0` | Seconds `myopenfund-mcp warm` waits between two looks at the SEC fetch (still warming) and at the indexing progress (above 0, at most 3600); `--poll-interval` overrides it. |
| `MOF_WARM_STALL_S` | `1800` | Seconds without any progress after which `myopenfund-mcp warm` stops waiting for the documents still queued or indexing, lists them and exits 1 (1-604800). |
| `MOF_RAG_ONNX_PROVIDER` | `cpu` | ONNX execution provider of the local embedding: `cpu` or `coreml`. |
| `MOF_SEARCH_RRF_K` | `60` | Constant k of the reciprocal-rank fusion of a filings search (1-1000). |
| `MOF_SEARCH_CANDIDATES` | `50` | Passages each retriever hands to the fusion (1-1000). |
| `MOF_SEARCH_EIGENMIND` | `false` | Select a filings search's passages for diversity (rag-engine's eigenmind selection over the fused candidates). Off: in the filings evaluation (rag-engine, 2026-11) it was no better than plain hybrid ranking, and worse when it changed the selection. Needs the `[filings]` extra. |
| `MOF_SKILLS_ENABLED` | `true` | Serve the packaged Agent Skills (`skill://` resources, MCP skills extension). A skill is served only when every tool it cites is mounted on this server; `false` serves none and drops the extension. |
| `MOF_FILINGS_DEFAULT_FORMS` | `10-K` | Comma-separated form types fetched when the caller names none. |
| `MOF_CHUNK_MAX_TOKENS` | `480` | Largest passage of the local filings index, in tokens (16-8192). |
| `MOF_CHUNK_OVERLAP_TOKENS` | `32` | Tokens shared by neighbouring passages (0-2048, below `MOF_CHUNK_MAX_TOKENS`). |
| `MOF_MARKET_SOURCE` | `auto` | Where `market_prices` reads when a call gives no `mode`: `auto` (the store when it holds the rows, else a live fetch), `store` (needs `MOF_COMPANIES_CATALOG` and the `[companies]` extra) or `live`. `store` or `live` without the `[market]` extra refuses to start. |
| `MOF_MARKET_PRECEDENCE` | unset | Source codes (comma-separated) in the order `market_prices` takes a session's price from the store when several sources have one: the first with a row wins per instrument and session, so one series spans your own history, then a daily provider. Sources it leaves out follow in market-data's order (file sources, then the adapters in the order of market-data's `MOF_MARKET_ADAPTERS`, read from the server's environment, then the rest); unset, that order alone. Two file sources on one instrument that it leaves unordered are `[ambiguous_source]`. Only the code format is checked at start; a code the store neither declares nor holds is `[unknown_source]` at call time. `source=` in a call still reads one source only. |
| `MOF_MARKET_LIVE_CONCURRENCY` | `1` | Live market-data fetches running at once (1-16); one more is `[market_busy]`, never queued. A timed-out fetch keeps its slot until its thread ends. |
| `MOF_MACRO_SOURCE` | `auto` | Where the macro tools read when a call gives no `mode`: `auto`, `store` (needs `MOF_COMPANIES_CATALOG`) or `live`. |
| `MOF_MACRO_DEFAULT_PERIODS` | `24` | Latest periods given by `macro_series` and `macro_surprises` without `start` (1-10000). |
| `MOF_MACRO_MAX_ROWS` | `2000` | Rows per macro result (1-1000000); more is refused, never cut. |
| `MOF_MACRO_LIVE_TIMEOUT_S` | `90` | Time budget of a live macro read (1-3600). |
| `MOF_MACRO_LIVE_CONCURRENCY` | `1` | Live macro reads running at once (1-16); one more is `[macro_busy]`. |
| `FRED_API_KEY` | unset | Your own FRED key, read by macro-data for live US series. Never a tool argument, never shown. |
| `MACRO_DATA_CONTACT_EMAIL` | unset | Contact address sent to BLS only, which serves its calendar to identified clients. |
| `MOF_MARKET_MAX_INSTRUMENTS` | `10` | Instruments per `market_prices` call (1-100); more is refused. |
| `MOF_MARKET_MAX_ROWS` | `5000` | Rows per `market_prices` result (1-1000000); more is refused, never cut (`MOF_MCP_MAX_RESULT_CHARS` applies too). |
| `MOF_MARKET_LIVE_TIMEOUT_S` | `60` | Time budget of one live market-data fetch, in seconds (1-3600); then `[timeout]`. A wait the provider's budget asks for beyond the time left is `[limit_exceeded]` at once, never slept. |
| `MOF_BACKTEST_DIR` | the user's data folder | Absolute path of the plans, runs, reports and counts of tries of the `[backtest]` extra. Default: `~/.local/share/myopenfund-mcp/backtest` on Linux (or `$XDG_DATA_HOME`), `~/Library/Application Support/myopenfund-mcp/backtest` on macOS, `%LOCALAPPDATA%` on Windows. Over HTTP each client has its own sub-folder and its own count of tries. Use a local disk: the runs are followed through file locks. In a container, use a volume the server's user can write: the count of tries lives there and is lost with the container otherwise. The folder is created at start; when it cannot be written, `server_info` says so and the four tools are not served. |
| `MOF_BACKTEST_DATA_DIR` | unset | Absolute path of the folder a caller's own price files are read from. Unset, no file is read over HTTP; over stdio the local user may name any file by its absolute path. Over HTTP each client reads the sub-folder named exactly after its id in `MOF_MCP_TOKENS`, and `shared/`, which is for all; create them yourself (a client called `shared` has no folder of its own). Any other file, links followed, is `[file_not_allowed]`. |
| `MOF_BACKTEST_CONCURRENCY` | `1` | Backtests running at once, all clients together (1-64); one more is `[backtest_busy]`, never queued. |
| `MOF_BACKTEST_TIMEOUT_S` | `3600` | Seconds after which a backtest still running is stopped, and its status says so (1-604800). |
| `MOF_BACKTEST_LIVE_WARN` | `40` | Instruments read live above which preparing a backtest warns and asks before any request (0-100000). |
| `MOF_BACKTEST_MAX_INSTRUMENTS` | 1000 over stdio, 100 over HTTP | Instruments of one backtest (1-1000); more is `[too_many_instruments]`. |
| `MOF_BACKTEST_READ_MAX_H` | `48` | Hours a slow read of live prices may go on in the background, once the person accepted to wait (1-720). |
| `MOF_BACKTEST_LIVE_PER_DAY` | `100` | Instruments one HTTP client may have read live in a day, UTC (0-100000); more is `[limit_exceeded]`. Prices from the store or a file do not count. Not applied over stdio. |
| `MOF_BACKTEST_KEEP_DAYS` | `0` | Days without use after which plans, runs and their reports are removed (0-36500; `0` keeps everything). Never a test that is running, never the count of tries. |
| `MOF_BACKTEST_SKILL` | `true` | Serve the packaged skill `test-an-idea` (with `MOF_SKILLS_ENABLED`). `false` turns it off; the four tools work without it. |
| `MOF_BACKTEST_OPEN` | `true` | Open the finished report in the user's browser, over stdio only. |

Read by `compose.example.yaml` only, not by the server: `MOF_MCP_BIND_ADDR` (host address the port is
published on, default `127.0.0.1`), `MOF_MCP_BIND_PORT` (default `8000`), `MOF_VAULT_DOCKER_NETWORK` (the
vault stack's Docker network to join).

## Local models

The server works with any MCP client, including clients driving local models. No tool needs a hosted
LLM: every tool is deterministic and the client's model does the reasoning. Tools that will use an LLM
later (such as an answer tool over RAG) are optional, always support a local backend, and are not mounted
when no LLM is configured. Tool descriptions are directive and arguments are validated against the input
schema, to help models call them correctly.

## Roadmap

**Shipped** (see [Tools](https://github.com/MyOpenFund/myopenfund-mcp#tools) and
[Skills](https://github.com/MyOpenFund/myopenfund-mcp#skills)):

- `server_info` and the `vault_*` toolset over the official documents, read-only; tiers, tokens, Docker
  image.
- `rag_search`: cited passage search over the embedded corpus.
- `companies_*`: identity resolution, reported fundamentals and raw XBRL facts (point in time with
  `as_of`), filings fetched, indexed and searched on demand; `datasets_*` over the MyOpenFund data library.
- `market_prices`: daily prices, raw or total return; `market_etfs`: which ETFs are available, in ordinary words.
- `macro_*`: official macro statistics, release calendar and surprises, point in time.
- `backtest_*`: a trading idea tested on past prices, after a recap and a yes.
- Agent Skills (`skill://` resources): base skills and recipes for common analyst questions.

**Later**:

- Embedding as an `act` job, and `jobs_*` to follow long actions.
- An answer tool over RAG (optional, with a local LLM backend).
- `graph_*` and more sources.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -e ".[vault,companies,rag,filings,market,macro,backtest,dev]"
.venv/bin/ruff check .
.venv/bin/python -m pytest -q
```

**Working across repos**

Clone the repos side by side and install a sibling editable over the PyPI version in this environment:
`pip install -e ../vault/query` (or `../open-data-store`, `../company-corpus`, `../rag-engine`, `../market-data`, `../macro-data`, `../quant-lab`). A change here
that needs an unreleased sibling version waits for that sibling's release before its PR merges.

**How to release**

Bump `__version__` in `src/myopenfund_mcp/__init__.py` in a PR (the version is read from there). Run `pip install -e .` again locally so the installed metadata follows. After the PR merges, go to Actions, then release, then Run workflow: pick the `main` branch and target `pypi`. Approve the `pypi` deployment. The workflow builds the package, checks it, publishes it, then creates the tag `v<version>` and the GitHub Release itself.
It fails before publishing if it is not run on the default branch, if that tag already exists, or if the repository secret `RELEASE_TOKEN` is missing or cannot read the repository. Target `testpypi` is a rehearsal: it publishes to TestPyPI and creates no tag and no release.
The tag push and the GitHub Release use `RELEASE_TOKEN`, a fine-grained personal access token with Contents and Workflows read/write on this repository: the workflow's own token may not create a tag once `main` changed a file under `.github/workflows/` (an automated GitHub Actions bump, for instance). There is no fallback to the workflow's token. A tag pushed with that token starts the workflow again; the release writes a mark in the tag annotation and that second run skips every job.
Pushing a tag `v<version>` by hand still works: the workflow checks that the tag equals the package version and is on the default branch, then publishes and attaches the files to the Release.
After the PyPI release the workflow also updates the MCP Registry listing (`server.json`, whose versions must equal `__version__`); to back-fill a version already on PyPI, go to Actions, then mcp-registry, then Run workflow on `main`.
Publishing the same version to the registry twice may be rejected; bump the version for a new listing.
If PyPI got the package but the tag is missing, re-run the failed job from Actions, or run the workflow again: the PyPI upload skips files already there, so the run goes on to the tag and the Release. If the tag exists but the Release is missing, re-run only the failed `github-release` job (a new run stops at the existing tag).
A Dependabot PR that raises a sibling's cap needs the range in `pyproject.toml` edited and the constraints regenerated (`python3.13 scripts/update_constraints.py`); never merge it as a single pin.

The default test run needs no database, network or model. Opt-in suites (`integration`, `models`, `llm`)
are excluded by default and run with an explicit marker:

- `pytest -m integration`: against a real vault database, with `MOF_MCP_IT_DATABASE_URL` set.
- `pytest -m integration tests/integration/test_real_store.py`: against a real company store, with `MOF_MCP_IT_COMPANIES_CATALOG` and `MOF_MCP_IT_COMPANIES_DATA_ROOT` set (optional: `MOF_MCP_IT_COMPANIES_TIMEOUT_S`, default 120; `MOF_MCP_IT_ASSERT_LATENCY=1` to enforce the 5 s criterion, on your store host only; add `-s` or `-rP` to see the printed fundamentals latency).
- `pytest -m integration tests/integration/test_real_qdrant.py`: `rag_search` against a **throwaway** Qdrant (never a production one: the test creates and deletes collections), with `MOF_MCP_IT_QDRANT_URL` set (e.g. `http://127.0.0.1:6333`). The test creates, seeds (through rag-engine, with its model-free `FakeEmbedder`) and deletes collections named `mof-mcp-it-*`. Optional, for a Qdrant with keys: `MOF_MCP_IT_QDRANT_API_KEY` (can write) and `MOF_MCP_IT_QDRANT_READ_ONLY_API_KEY` (given to the server).
- `pytest -m integration tests/integration/test_no_vault_real.py`: the companies tools against the real SEC (no store), with `MOF_SEC_CONTACT` set: quarterly capex and total debt of the scenario's five companies since 2022, and values checked by hand against their 10-K text. `pytest -m models` on the same file indexes real 10-Ks (downloads the embedding model once, before any timing, unless `MOF_MCP_IT_MODELS_DIR` points at a folder holding it): the first quotable passage of each company within `MOF_MCP_IT_FIRST_PASSAGE_S` (default 120 s) of `companies_fetch_filings`, each company fetched alone and the five fetched in one call, and a French question over the Microsoft FY2024 10-K finding its Item 7 (optional: `MOF_MCP_IT_CACHE_DIR`, `MOF_MCP_IT_INDEX_TIMEOUT_S`, default 1800; set `MOF_RAG_ONNX_PROVIDER=coreml` to measure a Mac's accelerator).
- `pytest -m integration tests/integration/test_store_vs_live.py`: the same companies read from a real store and from SEC live, at the same `as_of`, with `MOF_MCP_IT_COMPANIES_CATALOG`, `MOF_MCP_IT_COMPANIES_DATA_ROOT` and `MOF_SEC_CONTACT` set: at least `MOF_MCP_IT_PARITY_MIN_SHARE` (default 0.99) of the rows equal, every difference printed (optional: `MOF_MCP_IT_PARITY_COMPANIES`, `MOF_MCP_IT_PARITY_AS_OF`, default 2025-06-30, `MOF_MCP_IT_PARITY_FROM`, default 2022-01-01, `MOF_MCP_IT_COMPANIES_TIMEOUT_S`, `MOF_MCP_IT_CACHE_DIR`).
- `pytest -m llm`: scripted sessions with a local model, with `MOF_MCP_IT_OLLAMA_URL` set (optional: `MOF_MCP_IT_OLLAMA_MODEL`, default `qwen3:4b` for the scenario test; `MOF_MCP_IT_OLLAMA_TIMEOUT_S`, default 300 s per model answer, to raise on a slow CPU; see [Local models](https://github.com/MyOpenFund/myopenfund-mcp#local-models)).
- Bench of the `test-an-idea` skill (manual, never in CI): `python tests/llm/idea_bench.py run --out idea.jsonl` holds nine
  conversations with Claude Code, six times on haiku and on sonnet, over made-up prices; `gate` and `audit` read the file again.
  `judge` first asks a model outside the test which sentences offer another version. `--plan second` holds 32 conversations on
  whether an idea makes money or beats an index.
- Skill benches (manual, never in CI): `python tests/llm/bench.py --runner ollama|claude --runs 6` runs every scenario with and without skills (Ollama needs `MOF_MCP_IT_OLLAMA_URL`; `claude` needs the Claude Code CLI) and writes a report (default `bench-<runner>.md`), the gate and the `.jsonl` with every answer; `bench.py gate bench-claude.jsonl` re-checks the gate (`gate --reduced` checks the reduced gate: haiku, the with arm, a few scenarios); `python tests/llm/trigger_eval.py --runner claude --model haiku` measures which skill each of 20 questions loads. Start with a one-run smoke (`--scenarios capex --models haiku --runs 1 --keep-workdirs --out smoke-claude.md`). Each Claude Code cell also reports the mean cost (the CLI's list-price estimate) and output tokens; pass `--effort` to fix the effort level, otherwise the CLI's default applies and differs by model. Claude Code runs are capped (`--max-turns-margin`, optional `--max-budget-usd`), never get `ANTHROPIC_API_KEY` unless `--allow-api-key`, and the bench aborts (exit 3) on an isolation failure or 3 not-scored runs in a row; see the docstring of `tests/llm/bench.py`.

Build the image with `docker build -t myopenfund-mcp .`; `docker run --rm myopenfund-mcp myopenfund-mcp
--help` lists the commands.

## License

MIT, see [LICENSE](https://github.com/MyOpenFund/myopenfund-mcp/blob/main/LICENSE). Copyright (c) 2026 Marc Jeulin.
