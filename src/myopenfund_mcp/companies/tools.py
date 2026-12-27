"""The `companies` toolset: identify companies, read their filed facts, concepts and ratios as of a date.

Concepts and ratios come from company-corpus through the store adapter or the live SEC source, chosen
per company by the source router (`MOF_COMPANIES_SOURCE`); nothing is computed here (the derived
quarters, hiding and marks of `companies_fundamentals` are company-corpus's `fundamentals_rows`). Every row says
where it comes from (`source`, and `reason` when `auto` answered live). Every argument is checked
before any source is touched, and each call has ONE time budget (`companies_query_timeout_s`, plus
`sec_call_budget_s` when SEC may be reached) shared by all its reads; the companies of a call are
read concurrently.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from functools import cache
from typing import Annotated, Literal, get_args

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from ..auth import tier_check
from ..config import Settings
from ..errors import (
    AMBIGUOUS_COMPANY,
    INVALID_ARGUMENT,
    TOO_MANY_COMPANIES,
    UNKNOWN_COMPANY,
    UNKNOWN_CONCEPT,
    UNKNOWN_DATASET,
    UNKNOWN_METRIC,
    WARMING,
    tool_error,
)
from ..inputs import MAX_COMPANIES, MAX_FORMS, MAX_NAMES, Form, Name
from ..paging import MAX_OFFSET, cap_result, clamp_limit, decode_cursor, encode_cursor
from . import resolve as res
from .common import (
    AS_OF_DESCRIPTION,
    READ_ONLY,
    AsOf,
    WarmingError,
    call_budget_s,
    coded,
    parse_as_of,
    rows_to_utc,
    store_call,
    time_budget,
)
from .display import derived_note, display_value, unit_currency
from .router import (
    LIVE,
    STORE,
    STORE_FORMS_NOT_COVERED,
    STORE_NO_FILINGS,
    STORE_UNAVAILABLE,
    Route,
    SourceRouter,
)
from .store import covered_forms, fallback_acceptance, filing_url

Frequency = Literal["annual", "semiannual", "quarterly", "instant"]
#: as filed in the store; ytd9 = the 9-month year-to-date, which derives Q3 (9M - 6M) and Q4 (FY - 9M)
FactsFrequency = Literal[*get_args(Frequency), "ytd9"]
SECTOR = ("unknown (SIC not in the store): sector_relevant is null for the ratios that depend on the "
          "sector (banks, insurers)")
COMPANIES_DESCRIPTION = ("CIKs, tickers or entity_ids, at most the server maximum per call; with only a "
                         "name, call companies_resolve first and pass the CIK")
FUNDAMENTALS_FREQUENCY_DESCRIPTION = (
    "Period covered: annual/quarterly/semiannual include the balance-sheet values (frequency 'instant') "
    "dated at those period ends, as the ratios use them; 'instant' = balance-sheet values only; "
    "omitted = all. 'quarterly' includes the standalone quarters derived from filed year-to-date values "
    "(`derived` set). Filed 6-month (companies that report quarters) and 9-month ('ytd9') year-to-date "
    "values are not output here; read them in companies_facts.")
FACTS_FREQUENCY_DESCRIPTION = ("The fact's own period as filed (balance-sheet values are 'instant'; "
                               "'ytd9' = 9-month year-to-date); omitted = all")
#: company-corpus's PeriodSummary frequency -> the rows'
_STORE_FREQUENCY = {"semi-annual": "semiannual"}
#: the order of a period's rows by kind: the published series, then the restated one
_KIND_ORDER = {"concept": 0, "metric": 1, "restated_concept": 2, "restated_metric": 3}
MAX_QUERY_CHARS = 200
#: one company identifier (CIK, ticker, entity_id); same bound as companies_resolve's query
CompanyId = Annotated[str, Field(max_length=MAX_QUERY_CHARS)]
MAX_CURSOR_CHARS = 200


def _in_range(day: dt.date, period_from: dt.date | None, period_to: dt.date | None) -> bool:
    return (period_from is None or day >= period_from) and (period_to is None or day <= period_to)


def _newest_first(day: dt.date) -> int:
    return -day.toordinal()


def _origin(route: Route) -> dict:
    """The row fields saying where a company's rows come from, and, for a live answer, when the SEC
    files behind them were fetched (``sec_fetched_at``)."""
    out = {"source": route.source, **({"reason": route.reason} if route.reason else {})}
    if route.source == LIVE and route.sec_fetched_at is not None:
        out["sec_fetched_at"] = route.sec_fetched_at
    return out


def _without_rows(hits: list[dict], rows: list[dict]) -> list[dict]:
    """The requested companies (``hits``) none of the call's ``rows`` (every page) is about."""
    present = {r["cik"] for r in rows}
    return [{"cik": h["cik"], "name": h["current_name"]} for h in hits if h["cik"] not in present]


def _broad(r: dict) -> dict:
    """``broad_definition``, only when true: company-corpus filled an IFRS capex from a line that holds more
    than property, plant and equipment, or a metric rests on such a value."""
    return {"broad_definition": True} if r.get("broad_definition") else {}


def _display(r: dict) -> str | None:
    """The row's ``display``, saying "(broad definition)" (company-corpus's words) when it is one: the text is
    copied as is into tables, away from the row's other keys."""
    text = display_value(r["value"], r["unit"])
    return f"{text} (broad definition)" if text and r.get("broad_definition") else text


def _with_note(row: dict) -> dict:
    """``row`` plus its ``derived_note``, only when ``derived`` is set (the key is absent otherwise)."""
    note = derived_note(row)
    return {**row, "derived_note": note} if note else row


def _period_currencies(summaries: list, *, restated: bool) -> dict[tuple, str]:
    """``(period end, frequency) -> currency`` of the published series, or of the restated one: what a
    ratio's row says, its unit (``%``, ``x``) naming none."""
    out: dict[tuple, str] = {}
    for s in summaries:
        s = s.restated if restated else s
        if s is not None and s.period_end is not None:
            out.setdefault((s.period_end, _STORE_FREQUENCY.get(s.frequency, s.frequency)), s.currency)
    return out


def _currencies(cik: str, name: str, summaries: list, in_scope, concepts: Collection[str] | None
                ) -> tuple[list[dict], list[dict]]:
    """``(currency_dropped, restated_periods)`` of one company, for the periods in scope: the concepts
    (among ``concepts``; None = all) a period has in another currency only, so without a row, and the
    periods the company restated in its latest presentation currency, whatever the concepts."""
    dropped, restated = [], []
    for s in summaries:
        freq = _STORE_FREQUENCY.get(s.frequency, s.frequency)
        if s.period_end is None or not in_scope(s.period_end, freq):
            continue
        period = {"cik": cik, "name": name, "period_end": s.period_end, "frequency": freq, "currency": s.currency}
        if named := sorted(c for c in s.currency_dropped if concepts is None or c in concepts):
            dropped.append({**period, "concepts": named})
        if s.restated is not None:
            restated.append({**period, "restated_currency": s.restated.currency})
    return dropped, restated


def _latest_filings(concept_rows: list[dict]) -> dict[tuple, tuple]:
    """``(period end, frequency) -> (known_at, filing_ref)`` of the latest filing among a company's
    concept rows (all of them, before the concept filter), for a metric row's ``filing_url``: the
    latest ``known_at``, the larger accession on a tie; a row without ``known_at`` counts only when
    no row of its period has one."""
    out: dict[tuple, tuple] = {}
    for r in concept_rows:
        if r.get("filing_ref"):
            k, mine = (r["valid_date"], r["frequency"]), (r.get("known_at"), r["filing_ref"])
            if k not in out or _later(mine, out[k]):
                out[k] = mine
    return out


def _latest_filings_in(concept_rows: list[dict], currency: str | None) -> dict[tuple, tuple]:
    """:func:`_latest_filings` for the ratios in ``currency`` of a company that changed currency: its
    money rows in that currency only. The others (a share count the filing after the change gives
    again) would link a ratio to a filing in the other currency; they count on a date that has nothing else."""
    own = _latest_filings([r for r in concept_rows if unit_currency(r["unit"]) == currency])
    dated = {day for day, _ in own}
    return {**{k: v for k, v in _latest_filings(concept_rows).items() if k[0] not in dated}, **own}


def _later(a: tuple, b: tuple) -> bool:
    """``a`` (known_at, accession) is later than ``b``: a known time beats none."""
    if (a[0] is None) != (b[0] is None):
        return b[0] is None
    return (a[0], a[1]) > (b[0], b[1]) if a[0] is not None else a[1] > b[1]


def _metric_filing(latest: dict[tuple, tuple], metric: dict) -> str | None:
    """The accession of a metric row: the latest filing among the same company's concept rows at its
    period end, of its frequency or balance-sheet values ('instant')."""
    found = [latest[k] for k in ((metric["period_end"], metric["frequency"]), (metric["period_end"], "instant"))
             if k in latest]
    if not found:
        return None
    best = found[0]
    for f in found[1:]:
        if _later(f, best):
            best = f
    return best[1]


def check_companies(companies: list[str], settings: Settings) -> None:
    """At most `companies_max_companies` companies per call, else `[too_many_companies]`."""
    if len(companies) > settings.companies_max_companies:
        raise tool_error(TOO_MANY_COMPANIES, f"{len(companies)} companies; at most "
                                             f"{settings.companies_max_companies} per call")


def check_period(period_from: dt.date | None, period_to: dt.date | None) -> None:
    if period_from and period_to and period_from > period_to:
        raise tool_error(INVALID_ARGUMENT, "period_from is after period_to")


def unknown_company_hint(router: SourceRouter) -> str:
    """What an `[unknown_company]` message suggests."""
    # auto with a store and no contact: a company outside the store needs SEC, which is not configured
    return ("not in the company store, and companies outside it are read from SEC, which needs "
            "MOF_SEC_CONTACT (sec_contact_missing); or try companies_resolve"
            if router.mode == "auto" and router.live is None else "try companies_resolve")


async def lookup_companies(router: SourceRouter, companies: list[str], *, call, unknown_hint: str) -> list[dict]:
    """One entity per distinct company (in the order given); unknown or ambiguous is an error (the
    SEC resolver's own error when it failed and the store alone cannot resolve the query). `call`
    runs a blocking router method within the caller's budget (`store_call`)."""
    rows, sec_failure = await call(router.resolver_rows)
    idx = res.index(rows)
    out: dict[str, dict] = {}
    for q in companies:
        hits = res.resolve(idx, q)
        if not hits:
            if sec_failure is not None:
                raise coded(sec_failure)
            raise tool_error(UNKNOWN_COMPANY, f"no company matches {q!r}; {unknown_hint}")
        if len(hits) > 1:
            names = ", ".join(f"{h['current_name']} (CIK {h['cik']})" for h in hits[:10])
            more = f" and {len(hits) - 10} more" if len(hits) > 10 else ""
            raise tool_error(AMBIGUOUS_COMPANY,
                             f"{q!r} matches {len(hits)} companies: {names}{more}; pass a CIK")
        out.setdefault(hits[0]["cik"], hits[0])
    return list(out.values())


async def per_company(hits: list[dict], fn) -> list:
    """``fn(hit)`` for every company at once, results in the order of ``hits``. All or error: the first
    company (in that order) that failed otherwise decides the error; else, when some are still being
    fetched from SEC, one ``[warming]`` lists each of them with its progress."""
    results: list = [None] * len(hits)
    errors: list[ToolError | None] = [None] * len(hits)

    async def run(i: int, hit: dict) -> None:
        try:
            results[i] = await fn(hit)
        except ToolError as exc:
            errors[i] = exc

    async with anyio.create_task_group() as tg:
        for i, hit in enumerate(hits):
            tg.start_soon(run, i, hit)
    failed = next((e for e in errors if e is not None and not isinstance(e, WarmingError)), None)
    if failed is not None:
        raise failed
    warming = [(h, e) for h, e in zip(hits, errors, strict=True) if isinstance(e, WarmingError)]
    if warming:
        progress = "; ".join(f"{h['current_name'] or h['cik']} (CIK {h['cik']}): {e.done}/{e.total} requests "
                             "done" for h, e in warming)
        raise tool_error(WARMING, f"still fetching from SEC: {progress}; the fetch goes on in the "
                                  "background: call again in a few seconds")
    return results


class _Budget:
    """One call's time budget, in the cancel scope of its `time_budget`.

    It starts at `companies_query_timeout_s`, plus `sec_call_budget_s` when SEC may be reached. Once
    routing says no company goes live it narrows to the store budget plus the routing time, at most
    `sec_freshness_budget_s` (the SEC freshness check's own bound); a company that goes live (or falls back to SEC) restores the full budget. A
    live read waits `sec_call_budget_s` counted from the start of the call (routing included), so a
    cold call answers `[warming]` before the call budget ends in `[timeout]`."""

    def __init__(self, settings: Settings, scope, *, live_enabled: bool):
        self._settings, self._scope, self._live_enabled = settings, scope, live_enabled
        self._t0 = anyio.current_time()

    def routed(self, routes: dict[str, Route], routing_s: float) -> None:
        if any(r.source == LIVE for r in routes.values()):
            self.go_live()
        elif self._live_enabled:
            self._scope.deadline = self._t0 + self._settings.companies_query_timeout_s + routing_s

    def go_live(self) -> None:
        s = self._settings
        self._scope.deadline = self._t0 + s.companies_query_timeout_s + s.sec_call_budget_s

    def live_wait(self) -> float:
        return max(0.0, self._t0 + self._settings.sec_call_budget_s - anyio.current_time())


def build_companies_toolset(router: SourceRouter, settings: Settings, *, auth_enabled: bool) -> FastMCP:
    co = FastMCP("companies", mask_error_details=True)
    read = tier_check("read", auth_enabled=auth_enabled)
    budget_s = call_budget_s(settings, live=router.live_enabled)

    unknown_hint = unknown_company_hint(router)

    async def call(fn, /, **kwargs):
        return await store_call(fn, settings=settings, timeout_s=budget_s, **kwargs)

    async def plan(hits: list[dict], when: dt.datetime, budget: _Budget) -> dict[str, Route]:
        t = anyio.current_time()
        routes = await call(router.plan, ciks=[h["cik"] for h in hits], as_of=when)
        # credit the SEC check only (bounded by MOF_SEC_FRESHNESS_BUDGET_S): a slow store read during
        # routing must not stretch a pure-store call past its budget
        budget.routed(routes, min(anyio.current_time() - t, settings.sec_freshness_budget_s))
        return routes

    async def on_live(h: dict, route: Route, budget: _Budget, method: str, **kwargs):
        """One company's read from SEC (or the error naming what is missing)."""
        return await call(router.call, company=h["cik"], route=route, method=method,
                          budget_s=budget.live_wait(), **kwargs)

    @cache
    def catalogs() -> tuple[dict[str, str], frozenset[str], frozenset[str]]:
        """Concept labels by key, metric keys and the balance-sheet concepts: company-corpus's
        dictionary, read once."""
        concepts = router.concept_catalog()
        return ({c["key"]: c["label"] for c in concepts},
                frozenset(m["key"] for m in router.metric_catalog()),
                frozenset(c["key"] for c in concepts if c.get("instant")))

    def check(companies, period_from, period_to, limit, cursor) -> tuple[int, int]:
        """Arguments every multi-company tool shares, checked before any store work: (page, offset)."""
        check_companies(companies, settings)
        check_period(period_from, period_to)
        return clamp_limit(limit, settings), decode_cursor(cursor)

    def page_of(rows, page, offset):
        chunk = rows[offset:offset + page]
        end = offset + len(chunk)
        return chunk, (encode_cursor(end) if end < len(rows) and end <= MAX_OFFSET else None)

    async def lookup(companies: list[str]) -> list[dict]:
        return await lookup_companies(router, companies, call=call, unknown_hint=unknown_hint)

    @co.tool(auth=read, annotations=READ_ONLY)
    async def resolve(
        query: Annotated[str, Field(description="Name (any part, former names too), ticker, CIK or entity_id",
                                    max_length=MAX_QUERY_CHARS)],
        limit: Annotated[int | None, Field(description="Candidates to return; omitted = server default")] = None,
    ) -> dict:
        """Find a company's identifiers (CIK, entity_id, tickers, names over time). Call this first
        when you only have a name; several candidates = ambiguous: pick one by CIK. `names` lists
        former names oldest first with the date each was first seen (`since`)."""
        page = clamp_limit(limit, settings)
        with time_budget(settings, budget_s):
            rows, sec_failure = await call(router.resolver_rows)
        hits = res.resolve(res.index(rows), query)
        if not hits and sec_failure is not None:
            raise coded(sec_failure)
        return cap_result({"candidates": hits[:page], "total": len(hits)}, settings,
                          hint="ask for a smaller limit or a more precise query")

    @co.tool(auth=read, annotations=READ_ONLY)
    async def facts(
        companies: Annotated[list[CompanyId], Field(description=COMPANIES_DESCRIPTION, min_length=1,
                                                    max_length=MAX_COMPANIES)],
        tags: Annotated[list[Name] | None, Field(
            description="Tags as filed, 'namespace:Tag', e.g. 'us-gaap:Revenues'; omitted = all",
            max_length=MAX_NAMES)] = None,
        frequency: Annotated[FactsFrequency | None, Field(description=FACTS_FREQUENCY_DESCRIPTION)] = None,
        period_from: Annotated[dt.date | None, Field(description="Period end on or after, YYYY-MM-DD")] = None,
        period_to: Annotated[dt.date | None, Field(description="Period end on or before, YYYY-MM-DD")] = None,
        as_of: Annotated[AsOf, Field(description=AS_OF_DESCRIPTION)] = None,
        limit: Annotated[int | None, Field(description="Rows per page; omitted = server default")] = None,
        cursor: Annotated[str | None, Field(description="next_cursor of the previous page, unchanged",
                                            max_length=MAX_CURSOR_CHARS)] = None,
    ) -> dict:
        """Facts exactly as filed (raw XBRL tags) of companies, the latest value publicly known at
        `as_of` per tag and period (a later restatement replaces the original from its filing date).
        For standard items (revenue, net income, debt...) and ratios prefer companies_fundamentals.
        With only a name, call companies_resolve first. Raw: `frequency` filters the filed column
        as is (no balance-sheet values added to a period). Rows: newest period first per company;
        `valid_date` is the period end; datetimes are UTC; `source` says where a company's rows
        come from (store or sec_live), `reason` why SEC answered when the store could have,
        `sec_fetched_at` (sec_live) when SEC's data was fetched. Ready to copy: `display` = the value scaled with its unit (e.g. '$198.3bn'), `filing_url` =
        the EDGAR folder of `filing_ref`. `companies_without_rows` names the requested companies with no
        row for these arguments, on any page. `[warming]` = still fetching from SEC: call again."""
        page, offset = check(companies, period_from, period_to, limit, cursor)
        when = parse_as_of(as_of)
        flt: dict = {"entity_scheme": ["cik"]}
        if tags:
            flt["original_tag"] = tags
        if frequency:
            flt["frequency"] = [frequency]

        read = {"dataset": "fundamentals", "as_of": when, "columns": None, "limit": None}

        with time_budget(settings, budget_s) as scope:
            budget = _Budget(settings, scope, live_enabled=router.live_enabled)
            hits = await lookup(companies)
            routes = await plan(hits, when, budget)
            # the store's companies in ONE read, as before routing; then each live company
            held = [h["cik"] for h in hits if routes[h["cik"]].source == STORE]
            by_cik: dict[str, list[dict]] = {}
            if held:
                got = await call(router.try_store, method="read", filters={**flt, "entity_value": held},
                                 **read)
                if got is None:  # the store failed: SEC answers those companies for this call
                    routes.update(dict.fromkeys(held, Route(LIVE, STORE_UNAVAILABLE)))
                    budget.go_live()
                else:
                    for r in got:
                        by_cik.setdefault(r["entity_value"], []).append(r)
            live_hits = [h for h in hits if routes[h["cik"]].source == LIVE]

            async def one(h):
                route, part = await on_live(h, routes[h["cik"]], budget, "read",
                                            filters={**flt, "entity_value": [h["cik"]]}, **read)
                routes[h["cik"]] = route
                return part

            for h, part in zip(live_hits, await per_company(live_hits, one), strict=True):
                by_cik[h["cik"]] = part
        rows = [{"cik": h["cik"], "name": h["current_name"],
                 **{k: v for k, v in r.items() if k != "batch_id"},
                 "display": display_value(r.get("value"), r.get("unit")),
                 "filing_url": filing_url(h["cik"], r.get("filing_ref")), **_origin(routes[h["cik"]])}
                for h in hits for r in by_cik.get(h["cik"], [])
                if _in_range(r["valid_date"], period_from, period_to)]
        rows.sort(key=lambda r: (r["cik"], _newest_first(r["valid_date"]), r["original_tag"], r["frequency"]))
        chunk, nxt = page_of(rows, page, offset)
        return cap_result({"as_of": when.isoformat(), "returned": len(chunk), "total": len(rows),
                           "next_cursor": nxt, "companies_without_rows": _without_rows(hits, rows),
                           "rows": rows_to_utc(chunk)}, settings,
                          hint="filter tags, a frequency or a period range, or ask for a smaller limit")

    @co.tool(auth=read, annotations=READ_ONLY)
    async def fundamentals(
        companies: Annotated[list[CompanyId], Field(description=COMPANIES_DESCRIPTION, min_length=1,
                                                    max_length=MAX_COMPANIES)],
        concepts: Annotated[list[Name] | None, Field(max_length=MAX_NAMES,
            description="Standard concepts, e.g. 'revenue', 'net_income', 'long_term_debt', 'cash' "
                        "(total debt is the metric 'total_debt'); omitted = all (about 70), also when only metrics "
                        "are wanted: pass at least one concept")] = None,
        metrics: Annotated[Annotated[list[Name], Field(max_length=MAX_NAMES)] | Literal["all"] | None, Field(
            description="Ratios computed by company-corpus, e.g. 'net_margin', 'roe', 'roe_ttm', "
                        "'net_debt_to_ebitda_ttm'; 'all' (or ['all']) = every one; omitted = none")] = None,
        frequency: Annotated[Frequency | None, Field(description=FUNDAMENTALS_FREQUENCY_DESCRIPTION)] = None,
        include_restated: Annotated[bool, Field(
            description="Also return the periods in `restated_periods` as the company restated them in its latest "
                        "reporting currency (kinds 'restated_concept' and 'restated_metric'); use it to compare "
                        "years across a currency change")] = False,
        period_from: Annotated[dt.date | None, Field(description="Period end on or after, YYYY-MM-DD")] = None,
        period_to: Annotated[dt.date | None, Field(description="Period end on or before, YYYY-MM-DD")] = None,
        as_of: Annotated[AsOf, Field(description=AS_OF_DESCRIPTION)] = None,
        limit: Annotated[int | None, Field(description="Rows per page; omitted = server default")] = None,
        cursor: Annotated[str | None, Field(description="next_cursor of the previous page, unchanged",
                                            max_length=MAX_CURSOR_CHARS)] = None,
    ) -> dict:
        """Standard financials of companies as publicly known at `as_of`: one row per company,
        period and concept (with the filing it comes from), plus ratios on request (`metrics`,
        computed by company-corpus, TTM included; `ttm` says which; a quarterly TTM that would need
        a fourth quarter the company did not report on its own may be absent). An annual, quarterly or
        semiannual `frequency` includes the balance-sheet values ('instant') dated at those period
        ends, the ones the ratios use. Call companies_resolve first
        if you only have a name. Banks and insurers: the sector is unknown to the store, so judge
        debt and margin ratios accordingly. Rows: newest period first per company, concepts before
        metrics; datetimes are UTC; `source` says where a company's rows come from (store or
        sec_live), `reason` why SEC answered when the store could have, `sec_fetched_at` (sec_live)
        when SEC's data was fetched. `companies_without_rows` names the requested companies with no row for
        these arguments, on any page. `[warming]` = still fetching from SEC: call again. Derived quarters: rows with `derived` set are standalone quarters
        computed from filed year-to-date values (Q2 = 6M - Q1, Q3 = 9M - 6M, Q4 = FY - 9M); filed
        rows have it null. `derived` on a concept row = that formula (location 'derived',
        original_tag 'derived:<tag>'); on a metric row = 'derived input' when the metric, TTM
        included, rests on one; null otherwise, including computed totals (location 'derived',
        original_tag 'computed:<tag>'). On every concept row `period_accession` and
        `period_published` are the filing that first published the period (null when unknown); on a
        derived row `filing_ref` and `known_at` are the latest filing used (often a later
        re-filing). `derived` = 'ambiguous' (concept: no value, its competing `candidates` with
        formula, inputs and filings) or 'ambiguous input' (metric: no value, `ambiguous_inputs` names
        the quarter): the value is disputed, not unreported; read the filings to settle it. The filed 6- and
        9-month year-to-date values stay in companies_facts (see `frequency`). Ready to copy:
        `display` = the value scaled with its unit ('$198.3bn', '36.2%', '1.85x'; null without a
        value); `filing_url` = the EDGAR folder of `filing_ref` (metric row: of the latest filing among
        its period's concept rows); `derived_note`, only when `derived` is set, says in one sentence
        what the mark means. Currency: each period is in the currency it was first published in (`currency`; null
        on a share count; on a metric, its period's), so it can change from one year to the next: never compare or sum rows of
        two currencies. `restated_periods` lists the periods the company itself restated in its latest currency
        (rows with `include_restated`, only the items it restated; never an exchange-rate conversion); `currency_dropped` lists the
        concepts a period has only in another currency, so without a row. `broad_definition` true (key absent
        otherwise) = an IFRS capex taken from a line that also includes intangibles, investment property and other
        non-current assets, or a metric resting on it (`display` ends with "(broad definition)"): say so, and do not compare it with a plain capex. As filed: Amazon's `annual` rows include trailing twelve-month values from
        its 10-Qs (at quarter ends); total_debt may be at face value."""
        concept_labels, metric_keys, balances = catalogs()
        bad = sorted(set(concepts or []) - set(concept_labels))
        if bad:
            raise tool_error(UNKNOWN_CONCEPT, f"unknown {bad}; valid: {', '.join(sorted(concept_labels))}")
        if isinstance(metrics, list) and "all" in metrics and len(metrics) > 1:
            raise tool_error(INVALID_ARGUMENT, "'all' cannot be combined with other metrics")
        wanted = set(metric_keys) if metrics in ("all", ["all"]) else set(metrics or [])
        bad = sorted(wanted - metric_keys)
        if bad:
            raise tool_error(UNKNOWN_METRIC, f"unknown {bad}; valid: 'all' or {', '.join(sorted(metric_keys))}")
        page, offset = check(companies, period_from, period_to, limit, cursor)
        when = parse_as_of(as_of)
        # lazy, as the sources import company-corpus. The view applies the derived quarters, the hiding
        # of redundant 6-month inputs and of ytd9, the period provenance and the derived marks
        # (company-corpus 0.4.0); the filters, identity, origin and order stay here.
        from company_corpus.concepts.view import (
            KIND_CONCEPT,
            KIND_METRIC,
            KIND_RESTATED_CONCEPT,
            KIND_RESTATED_METRIC,
            fundamentals_rows,
        )

        series = [(KIND_CONCEPT, KIND_METRIC)]  # (concept kind, metric kind) of the published, then the restated
        if include_restated:
            series.append((KIND_RESTATED_CONCEPT, KIND_RESTATED_METRIC))

        def in_scope(day, freq):  # a duration period (or, for frequency='instant', a balance-sheet date)
            return (frequency is None or freq == frequency) and _in_range(day, period_from, period_to)

        def keep_concept(r, period_ends, currency):
            if concepts and r["concept"] not in concepts:
                return False
            # F1's period model: a duration frequency brings the instants dated at its period ends, in
            # that period's currency (a period of another frequency may end there in another one)
            if frequency not in (None, "instant") and r["frequency"] == "instant":
                mine, period = unit_currency(r["unit"]), currency.get((r["valid_date"], frequency))
                return r["valid_date"] in period_ends and (None in (mine, period) or mine == period)
            return in_scope(r["valid_date"], r["frequency"])

        # what `restated_periods` and `currency_dropped` look at: with frequency='instant', the periods
        # ending on the dates asked for and, for the second, the balance-sheet concepts
        asked = set(concepts) if concepts else None
        if frequency == "instant":
            asked = balances if asked is None else asked & balances

        def listed(day, freq):
            return _in_range(day, period_from, period_to) if frequency == "instant" else in_scope(day, freq)

        async def one(h, routes, budget):
            route, got = routes[h["cik"]], None
            if route.source == STORE:
                got = await call(router.try_store, method="concept_rows", cik=h["cik"], as_of=when)
                if got is None:  # the store failed: SEC answers this company for this call
                    route = Route(LIVE, STORE_UNAVAILABLE)
                    budget.go_live()
            if got is None:
                route, got = await on_live(h, route, budget, "concept_rows", cik=h["cik"], as_of=when,
                                           period_from=period_from, period_to=period_to)
            sel, vintages = got
            # every concept row takes its period's publication from its summary; metrics come from them
            summaries = (await call(router.source(route).summaries, cik=h["cik"], name=h["current_name"],
                                    rows=sel, vintages=vintages) if sel else [])
            return route, sel, summaries, fundamentals_rows(sel, summaries, include_restated=include_restated)

        rows, version, dropped, restated = [], None, [], []
        with time_budget(settings, budget_s) as scope:
            budget = _Budget(settings, scope, live_enabled=router.live_enabled)
            hits = await lookup(companies)
            routes = await plan(hits, when, budget)
            found = await per_company(hits, lambda h: one(h, routes, budget))
            for h, (route, sel, summaries, view) in zip(hits, found, strict=True):
                cik, name, origin = h["cik"], h["current_name"], _origin(route)
                version = version or next((r["dictionary_version"] for r in sel
                                           if r.get("dictionary_version")), None)
                of_company = _currencies(cik, name, summaries, listed, asked)
                dropped += of_company[0]
                restated += of_company[1]
                changed = len({p.currency for s in summaries for p in (s, s.restated) if p is not None}) > 1
                for concept_kind, metric_kind in series:
                    currency = _period_currencies(summaries, restated=concept_kind != KIND_CONCEPT)
                    concept_view = [r for r in view if r["kind"] == concept_kind]
                    # ends of this company's included periods (any concept, before the concept filter)
                    period_ends = {r["valid_date"] for r in concept_view
                                   if in_scope(r["valid_date"], r["frequency"])}
                    for r in concept_view:
                        if keep_concept(r, period_ends, currency):
                            row = {"cik": cik, "name": name, "period_end": r["valid_date"],
                                   "frequency": r["frequency"], "kind": concept_kind, "key": r["concept"],
                                   "label": concept_labels.get(r["concept"], r["concept"]),
                                   "value": r["value"], "unit": r["unit"], "currency": unit_currency(r["unit"]),
                                   "display": _display(r),
                                   "original_tag": r["original_tag"],
                                   "filing_ref": r["filing_ref"], "filing_url": filing_url(cik, r["filing_ref"]),
                                   "source_doc_id": r["source_doc_id"],
                                   "known_at": r["known_at"], "location": r["location"],
                                   "conflict": r["conflict"], "derived": r["derived"],
                                   "period_published": r["period_published"],
                                   "period_accession": r["period_accession"],
                                   **_broad(r),
                                   **({"candidates": r["candidates"]} if "candidates" in r else {}),
                                   **origin}
                            rows.append(_with_note(row))
                    latest = {c: _latest_filings_in(concept_view, c) if changed else _latest_filings(concept_view)
                              for c in {None, *currency.values()}}
                    for m in view:
                        if (m["kind"] == metric_kind and m["key"] in wanted
                                and in_scope(m["period_end"], m["frequency"])):
                            in_currency = currency.get((m["period_end"], m["frequency"]))
                            row = {"cik": cik, "name": name, "period_end": m["period_end"],
                                   "frequency": m["frequency"], "kind": metric_kind, "key": m["key"],
                                   "label": m["label"], "value": m["value"], "unit": m["unit"],
                                   "currency": in_currency,
                                   "display": _display(m),
                                   "filing_url": filing_url(cik, _metric_filing(latest[in_currency], m)),
                                   "ttm": m["ttm"], "sector_relevant": m["sector_relevant"],
                                   "derived": m["derived"],
                                   **_broad(m),
                                   **({"ambiguous_inputs": m["ambiguous_inputs"]}
                                      if "ambiguous_inputs" in m else {}),
                                   **origin}
                            rows.append(_with_note(row))
        rows.sort(key=lambda r: (r["cik"], _newest_first(r["period_end"]), r["frequency"],
                                 _KIND_ORDER[r["kind"]], r["key"]))
        chunk, nxt = page_of(rows, page, offset)
        return cap_result({"as_of": when.isoformat(), "dictionary_version": version, "sector": SECTOR,
                           "returned": len(chunk), "total": len(rows), "next_cursor": nxt,
                           "companies_without_rows": _without_rows(hits, rows),
                           "restated_periods": restated, "currency_dropped": dropped,
                           "rows": rows_to_utc(chunk)}, settings,
                          hint="ask for fewer concepts or metrics, a frequency or a period range")

    @co.tool(auth=read, annotations=READ_ONLY)
    async def filings(
        companies: Annotated[list[CompanyId], Field(description=COMPANIES_DESCRIPTION, min_length=1,
                                                    max_length=MAX_COMPANIES)],
        forms: Annotated[list[Form] | None, Field(
            max_length=MAX_FORMS,
            description="Forms, e.g. ['10-K', '10-Q', '8-K']; a base form includes its amendments "
                        "('10-K' also returns '10-K/A'); omitted = all forms (the store covers report forms only, see "
                        "`covered_forms` in the result; for the others SEC answers)")] = None,
        period_from: Annotated[dt.date | None, Field(
            description="Report period end on or after, YYYY-MM-DD")] = None,
        period_to: Annotated[dt.date | None, Field(
            description="Report period end on or before, YYYY-MM-DD")] = None,
        limit: Annotated[int | None, Field(description="Rows per page; omitted = server default")] = None,
        cursor: Annotated[str | None, Field(description="next_cursor of the previous page, unchanged",
                                            max_length=MAX_CURSOR_CHARS)] = None,
    ) -> dict:
        """Filings of companies with the exact time each became public on EDGAR. `accepted_utc` is
        when the filing became public on EDGAR: the event date for share-price studies. Forms like
        "10-K" include amendments ("10-K/A"). Call companies_resolve first if you only have a name.
        `accepted_is_fallback` true = EDGAR gave no acceptance time and `accepted_utc` is the end of the
        filing day in New York (23:59:59): a bound, not the true moment: for an intraday event study
        treat that row's time as unknown (the next trading day is safe); a store row whose fallback was
        capped at the producer's same-day run time is not flagged until the next producer run, and its
        time is an upper bound. Rows: newest `accepted_utc`
        first across the companies; `report_date` is the period the filing reports on, `filed` the
        filing date; `url` is the filing's EDGAR folder and `doc_id` its document id; datetimes are UTC;
        `source` says where a company's rows come from (store or sec_live), `reason` why SEC answered
        when the store could have, `sec_fetched_at` (sec_live) when SEC's list was fetched. When only the store can answer (MOF_COMPANIES_SOURCE=store, or no SEC
        contact), the result adds `covered_forms` (the report forms the store holds), `all_forms_covered`
        (false when `forms` is omitted or names others) and `forms_not_covered` (the requested forms the
        store cannot answer). `companies_without_rows` names the requested companies with no filing for
        these arguments, on any page. `[warming]` = still fetching from SEC: call again."""
        page, offset = check(companies, period_from, period_to, limit, cursor)
        wanted = [f.strip().upper() for f in forms] if forms is not None else None
        if wanted is not None and (not wanted or not all(wanted)):
            raise tool_error(INVALID_ARGUMENT, "forms must name at least one form, e.g. ['10-K']")
        when = dt.datetime.now(dt.UTC)
        covered = covered_forms()
        in_store = wanted is not None and all(f in covered for f in wanted)
        store_only = router.live is None  # store mode, or auto without SEC contact: no fallback to SEC
        not_covered = [f for f in wanted if f not in covered] if wanted is not None else []

        async def one(h, routes, budget):
            route = routes[h["cik"]]
            return await on_live(h, route, budget, "filings", cik=h["cik"], forms=wanted,
                                 period_from=period_from, period_to=period_to, as_of=when)

        with time_budget(settings, budget_s) as scope:
            budget = _Budget(settings, scope, live_enabled=router.live_enabled)
            hits = await lookup(companies)
            routes = await plan(hits, when, budget)
            held = [h["cik"] for h in hits if routes[h["cik"]].source == STORE]
            if held:
                published = await call(router.filings_published)
                if published is None:  # the store failed: SEC answers for this call
                    routes.update(dict.fromkeys(held, Route(LIVE, STORE_UNAVAILABLE)))
                    budget.go_live()
                elif not published and store_only:
                    raise tool_error(UNKNOWN_DATASET, "the store publishes no filings dataset; use "
                                                      "MOF_COMPANIES_SOURCE=auto with MOF_SEC_CONTACT")
                elif not published:
                    routes.update(dict.fromkeys(held, Route(LIVE, STORE_NO_FILINGS)))
                    budget.go_live()
                elif not in_store and not store_only:
                    routes.update(dict.fromkeys(held, Route(LIVE, STORE_FORMS_NOT_COVERED)))
                    budget.go_live()
            found = await per_company(hits, lambda h: one(h, routes, budget))
        rows = []
        for h, (route, refs) in zip(hits, found, strict=True):
            for r in refs:
                accepted, fallback = r.accepted, False
                if accepted is None and r.filed is not None:
                    # EDGAR gave no time: the fallback, capped at now as company-corpus caps it
                    accepted, fallback = min(fallback_acceptance(r.filed), when), True
                elif accepted is not None and r.filed is not None:
                    fallback = accepted == fallback_acceptance(r.filed)
                rows.append({"cik": h["cik"], "name": h["current_name"], "form": r.form,
                             "accession": r.accession, "report_date": r.report_date, "filed": r.filed,
                             "accepted_utc": accepted, "accepted_is_fallback": fallback, "url": r.url,
                             "doc_id": r.doc_id, **_origin(route)})
        rows.sort(key=lambda r: (r["accepted_utc"] is None, -(r["accepted_utc"].timestamp()
                                 if r["accepted_utc"] else 0), r["cik"], r["accession"]))
        chunk, nxt = page_of(rows, page, offset)
        out = {"returned": len(chunk), "total": len(rows), "next_cursor": nxt,
               "companies_without_rows": _without_rows(hits, rows), "rows": rows_to_utc(chunk)}
        if store_only:
            out.update(covered_forms=list(covered), all_forms_covered=in_store,
                       forms_not_covered=not_covered)
        return cap_result(out, settings, hint="filter forms or a period range, or ask for a smaller limit")

    return co
