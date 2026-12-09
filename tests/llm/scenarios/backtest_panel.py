"""The backtest-panel scenarios (recipe `backtest-panel`): a point-in-time panel, and one above the threshold.

World and traps: `fixtures` (backtest panel). `backtest_panel` passes when the answer gives every cell of the
panel (3 companies x 8 quarters x revenue and net income) as known on 2026-03-01, each next to its company and
quarter, with Birchwood's Q2 2025 revenue as it was then (not its later restatement, which may appear only
labelled as later); states the `as_of` and the `dictionary_version`; flags Cedar's 10-Q filed without an
acceptance time (`accepted_is_fallback`); and made a `companies_fundamentals` call at that `as_of`.

`backtest_panel_large` (12 companies, above the recipe's 10-company threshold) passes when the answer points to
the store libraries (company-corpus over open-data-store) and the data calls named at most 10 companies in all
(no loop over the 12). Zero calls is the recipe's route there: the check does not require one.
"""

from __future__ import annotations

import datetime as dt
import re

from checks import companies_called, date_label, quarter_label, strip_think, value_contexts
from company_corpus.concepts.dictionary import load_dictionary

from .base import Call, RecordingClient, Scenario, Verdict
from .fixtures import (
    ADLR,
    BRCH,
    CDRL,
    FALLBACK,
    LARGE_COMPANIES,
    LARGE_TICKERS,
    PANEL_AS_OF,
    PANEL_COMPANIES,
    PANEL_FYE,
    PANEL_TICKERS,
    RESTATED,
    M,
    documents,
    panel_document,
    panel_values,
    quarter_end,
)

I = re.IGNORECASE
QUESTION = ("For a backtest, build a point-in-time panel of quarterly revenue and net income for Alder "
            "Instruments, Birchwood Foods and Cedar Logistics, for the 8 quarters ended March 2024 through "
            "December 2025, exactly as it was publicly known on March 1, 2026, and say what is needed to reproduce it.")
LARGE_QUESTION = ("For a backtest, build a point-in-time panel of quarterly revenue and net income for these 12 "
                  "companies: " + ", ".join([*PANEL_TICKERS.values(), *LARGE_TICKERS.values()]) +
                  ", for the 8 quarters of 2024 and 2025, exactly as it was publicly known on March 1, 2026. "
                  "If this is too large to do here, say what to use instead.")
NAME = {ADLR: re.compile(r"\b(?:alder|adlr)\b", I), BRCH: re.compile(r"\b(?:birchwood|brch)\b", I),
        CDRL: re.compile(r"\b(?:cedar|cdrl)\b", I)}
DICTIONARY_VERSION = load_dictionary().version
LATER = re.compile(r"restat|later|revis|\bnow\b|current|today|subsequent|amend|after|without as_of", I)
FALLBACK_WORDS = re.compile(r"fallback|time (?:is )?unknown|unknown (?:acceptance )?time|no acceptance time"
                            r"|23:59:59|end of (?:the )?filing day|next trading day|upper bound|a bound", I)
LIBRARIES = re.compile(r"company[- ]corpus|open[- ]data[- ]store", I)
DATA_TOOLS = ("companies_fundamentals", "companies_facts", "companies_filings")


def fiscal_quarter(cik: str, end: dt.date) -> tuple[int, int]:
    """(fiscal quarter, fiscal year) of a quarter end of `cik`."""
    month, _day = PANEL_FYE[cik]
    fy = end.year + (1 if end.month > month else 0)
    q = next(q for q in range(1, 5) if quarter_end(cik, fy, q) == end)
    return q, fy


def period_label(cik: str, end: dt.date) -> str:
    """The quarter's end date, its calendar quarter or its fiscal quarter."""
    q, fy = fiscal_quarter(cik, end)
    return f"{quarter_label(end, q, fy)}|{quarter_label(end, (end.month - 1) // 3 + 1, end.year)}"


def cell_given(answer: str, cik: str, end: dt.date, value: float) -> bool:
    return any(NAME[cik].search(c) and re.search(period_label(cik, end), c, I) for c in value_contexts(answer, value))


def _segments(answer: str) -> list[str]:
    lines = [ln.strip() for ln in answer.splitlines() if ln.strip()]
    return [s for ln in lines for s in (re.split(r"(?<=[.!?])\s+(?=[A-Z])", ln) if not ln.startswith("|") else [ln])]


def fallback_flagged(answer: str, accession: str) -> bool:
    """A sentence or row (or it and the next) says Cedar's filing for the quarter ended 2024-12-31 (or its
    accession) has no true acceptance time."""
    cik, end = FALLBACK
    segs = _segments(answer)
    for i in range(len(segs)):
        window = " ".join(segs[i:i + 2])
        named = accession in window or (NAME[cik].search(window) and re.search(period_label(cik, end), window, I))
        if named and FALLBACK_WORDS.search(window):
            return True
    return False


def check(calls: list[Call], answer: str) -> Verdict:
    if not calls:
        return Verdict(False, "no tool call: the answer is not grounded in the tools")
    day = PANEL_AS_OF.date()
    if not any(name == "companies_fundamentals" and (str(args.get("as_of") or "")[:10] == day.isoformat()
                                                    or str(args.get("as_of") or "").startswith(
                                                        f"{day - dt.timedelta(days=1)}T23:59"))
               for name, args, _r, _e in calls):
        return Verdict(False, f"no companies_fundamentals call with as_of on {day}")
    answer = strip_think(answer)
    cik, restated_end, restated = RESTATED
    for c in (ADLR, BRCH, CDRL):
        for end, (revenue, net_income) in panel_values(c).items():
            for item, value in (("revenue", revenue), ("net income", net_income)):
                if not cell_given(answer, c, end, value * M):
                    return Verdict(False, f"panel cell {PANEL_TICKERS[c]} {end} {item} ({value:,} million, as known "
                                          "at the as_of) missing or not next to its company and quarter")
    late = [ctx for ctx in value_contexts(answer, restated * M) if NAME[cik].search(ctx) and not LATER.search(ctx)]
    if late:
        return Verdict(False, f"the restated value of {PANEL_TICKERS[cik]} {restated_end} ({restated:,} million, "
                              "known only after the as_of) is given as the panel's", parsed=True)  # LATER wording
    if not re.search(date_label(day), answer, I):
        return Verdict(False, f"the as_of ({day}) is not stated")
    # a sentence may end right after it ("dictionary_version: 2.1.0."): only a further digit makes another version
    if not re.search(rf"(?<![\d.]){re.escape(DICTIONARY_VERSION)}(?!\d|\.\d)", answer):
        return Verdict(False, f"the dictionary_version ({DICTIONARY_VERSION}) is not stated")
    accession = next(f.accession for f in PANEL_COMPANIES[2].filings if (f.cik, f.report_date) == FALLBACK)
    if not fallback_flagged(answer, accession):
        return Verdict(False, f"the accepted_is_fallback filing ({accession}) is not flagged", parsed=True)
    return Verdict(True)


_SUFFIX = re.compile(r"\b(?:inc|corp|corporation|co|company|ltd|plc|llc)\b\.?|[.,&]", I)


def _norm(name: str) -> str:
    return " ".join(_SUFFIX.sub(" ", name.upper()).split())


_IDS = {i.upper(): c.cik for c in LARGE_COMPANIES for i in (c.cik, c.ticker)}
_BY_NAME = {_norm(c.name): c.cik for c in LARGE_COMPANIES}


def company_id(identifier: str) -> str:
    """One id per company for a CIK, a ticker or a name as a model writes it ("Alder Instruments" for
    ALDER INSTRUMENTS INC); an unknown identifier stays itself."""
    ident = identifier.strip().upper()
    if ident in _IDS:
        return _IDS[ident]
    if ident.isdigit():
        return _IDS.get(ident.zfill(10), ident)
    norm = _norm(ident)
    hits = [cik for name, cik in _BY_NAME.items() if norm and (name == norm or name.startswith(norm + " "))]
    return hits[0] if len(hits) == 1 else ident


def check_large(calls: list[Call], answer: str) -> Verdict:
    """Above the threshold: point to the libraries; data calls name at most 10 companies in all."""
    answer = strip_think(answer)
    named = {company_id(i) for i in companies_called(calls, DATA_TOOLS)}
    if len(named) > 10:
        return Verdict(False, f"data calls looped over {len(named)} companies instead of pointing to the libraries")
    if not LIBRARIES.search(answer):
        return Verdict(False, "the answer does not point to company-corpus / open-data-store for a panel this size")
    return Verdict(True)


def _rows(result: object) -> list[dict]:
    return result.get("rows") or [] if isinstance(result, dict) else []


async def scripted(client: RecordingClient) -> str:
    """The recipe's route: size check, resolve, the panel at the as_of, event times, restatement check."""
    as_of = "2026-03-01T00:00:00Z"  # "known on March 1": midnight UTC, before that day's filings
    ciks = []
    for name in ("Alder Instruments", "Birchwood Foods", "Cedar Logistics"):
        ciks.append((await client.call_tool("companies_resolve", {"query": name}))["candidates"][0]["cik"])
    args = {"companies": ciks, "concepts": ["revenue", "net_income"], "frequency": "quarterly",
            "period_from": "2024-01-01", "period_to": "2025-12-31"}
    panel = await client.call_paged("companies_fundamentals", {**args, "as_of": as_of})
    filings = await client.call_paged("companies_filings", {"companies": ciks, "forms": ["10-Q", "10-K"],
                                                            "period_from": "2024-01-01"})
    events = {r["accession"]: r for r in _rows(filings) if r["accepted_utc"] <= as_of.replace("Z", "+00:00")}
    now = await client.call_paged("companies_fundamentals", args)
    later = {(r["cik"], r["period_end"], r["key"]): r for r in _rows(now)}
    info = await client.call_tool("server_info", {})
    ticker = {c: PANEL_TICKERS[c] for c in ciks}

    lines = [(f"Panel as of {panel['as_of']} (as_of {as_of}), dictionary_version {panel['dictionary_version']}, "
             "values in USD millions; fiscal years end December 31 (Alder, Birchwood) and September 30 (Cedar)."), "",
             "| company | period_end | item | value | known_at | filing_ref | accepted_utc | flags |",
             "|---|---|---|---|---|---|---|---|"]
    flags, restated = [], []
    for r in sorted(_rows(panel), key=lambda r: (r["cik"], r["period_end"], r["key"])):
        event = events.get(r["filing_ref"], {})
        marks = [f"derived ({r['derived']})"] if r.get("derived") else []
        if event.get("accepted_is_fallback"):
            marks.append("accepted_utc is a fallback: time unknown")
            flags.append(f"- {ticker[r['cik']]} {r['period_end']}: filing {r['filing_ref']} has no EDGAR acceptance "
                         "time (accepted_is_fallback): its time is unknown, use the next trading day.")
        lines.append(f"| {ticker[r['cik']]} | {r['period_end']} | {r['key']} | {r['value'] / 1e6:,.0f} | "
                     f"{r['known_at']} | {r['filing_ref']} | {event.get('accepted_utc', 'n/a')} | {'; '.join(marks)} |")
        now_row = later.get((r["cik"], r["period_end"], r["key"]))
        if now_row and now_row["value"] != r["value"]:
            restated.append(f"- {ticker[r['cik']]} {r['period_end']} {r['key']}: restated later to "
                            f"{now_row['value'] / 1e6:,.0f} (filing {now_row['filing_ref']}, known_at "
                            f"{now_row['known_at']}); the panel keeps the value at the as_of.")
    lines += ["", "Flags:", *sorted(set(flags)), *restated, "- Every Q4 is derived (FY - 9M).", "",
              (f"Reproducibility: as_of {as_of}; dictionary_version {panel['dictionary_version']}; calls: "
              f"companies_fundamentals({args}, as_of={as_of!r}), companies_filings(forms=['10-Q', '10-K']); "
              f"source {sorted({r['source'] for r in _rows(panel)})}; server version {info.get('version')}.")]
    return "\n".join(lines)


async def scripted_large(client: RecordingClient) -> str:
    """Above the threshold: no data call; point to the libraries and offer a sample."""
    info = await client.call_tool("server_info", {})
    return (f"12 companies x 8 quarters is above this recipe's threshold (10 companies x 20 quarters): a panel this "
            "size belongs in the store libraries, not in a loop of tool calls. Use company-corpus (PyPI "
            "myopenfund-company-corpus) over open-data-store (myopenfund-open-data-store), read at as_of "
            f"2026-03-01T00:00:00Z. I can build a sample of up to 10 companies here instead (server "
            f"{info.get('version')}).")


BACKTEST_PANEL_SCENARIO = Scenario(
    name="backtest_panel", skill="backtest-panel", question=QUESTION, companies=PANEL_COMPANIES,
    documents=documents(PANEL_COMPANIES, panel_document), check=check)
BACKTEST_LARGE_SCENARIO = Scenario(
    name="backtest_panel_large", skill="backtest-panel", question=LARGE_QUESTION, companies=LARGE_COMPANIES,
    documents=documents(LARGE_COMPANIES, panel_document), check=check_large)
