"""`market_etfs`: which ETFs are available, found in ordinary words, through market-data's packaged catalogue
(`market_data.etf_catalog`: the list, its plain words, the search and its selection bias are the library's).
Nothing is computed here, and nothing is needed: no store, no key.

For the ETFs it lists, `prices` says where `market_prices` would read them under MOF_MARKET_SOURCE: the store
when it holds them (market-data's `price_spans`: each source, first and last session), else the default live
source, whose first session is not known before a fetch (null). A store that fails or is slow
(MOF_COMPANIES_QUERY_TIMEOUT_S) never hides the list: `store_error` holds the code. The short list
(no argument, or no match) carries no price information and reads no store.
"""
from __future__ import annotations

import logging
import os
from typing import Annotated, Literal

import market_data
from fastmcp import FastMCP
from market_data import api, etf_catalog
from pydantic import Field

from ..auth import tier_check
from ..config import Settings
from ..errors import BACKEND_UNAVAILABLE, INVALID_ARGUMENT, error_code, tool_error
from ..paging import cap_result
from .tools import KEY_ENVS, LIVE, STORE, _off_loop

log = logging.getLogger("myopenfund_mcp.market")

ANNOTATIONS = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
QUERY_DESCRIPTION = ("What the ETF should hold, in English words, one exposure per call: \"long US Treasuries\", "
                     "\"emerging markets\", \"iShares gold\". Region, issuer, index and ticker are words too. "
                     "Every word must match")
DATES_NOTE = ("first_session and last_session: first and last day with a price in that source of the store, as "
              "stored now, not the ETF's launch; for sessions outside them market_prices may read live. Null: a "
              "live source (known only once fetched), or a source whose own series disagree")
INDEX_NOTE = "index: the one tracked today; null means not verified, not that there is none"


def _short_list(entries, groups) -> dict[str, list[dict]]:
    """asset class -> its exposures in plain words, each with its tickers (the catalogue's order)."""
    out: dict[str, dict[str, list[str]]] = {}
    for e in entries:
        out.setdefault(e.asset_class, {}).setdefault(groups[e.exposure_group].label, []).append(e.ticker)
    return {c: [{"exposure": label, "tickers": tickers} for label, tickers in by_label.items()]
            for c, by_label in out.items()}


async def _stored_spans(store, tickers: list[str], settings: Settings) -> tuple[dict[str, list], str | None]:
    """(ticker -> the store's sources with their dates, None), or ({}, error code) when it cannot be read."""
    try:
        table = await _off_loop(lambda: store.call(lambda s: api.price_spans(tickers, store=s)),
                                settings.companies_query_timeout_s)
    except Exception as exc:  # noqa: BLE001 -- the list still answers; the class only is logged
        log.warning("market: ETF price dates not read (%s)", type(exc).__name__)
        return {}, error_code(exc, BACKEND_UNAVAILABLE)
    spans: dict[str, list] = {}
    for row in table.to_pylist():
        spans.setdefault(row["input"], []).append(
            {k: row[k] for k in ("source_code", "first_session", "last_session")})
    return spans, None


def add_market_etfs(mk: FastMCP, store, settings: Settings, *, auth_enabled: bool) -> None:
    """Add the tool to the market toolset ``mk`` (``store``: the CompaniesStore, or None)."""

    @mk.tool(name="etfs", auth=tier_check("read", auth_enabled=auth_enabled), annotations=ANNOTATIONS)
    async def market_etfs(
        query: Annotated[str | None, Field(description=QUERY_DESCRIPTION, max_length=100)] = None,
        asset_class: Annotated[Literal["equity", "fixed_income", "commodity", "currency", "real_estate",
                                       "multi_asset"] | None, Field(description="Keep one class")] = None,
    ) -> dict:
        """Which ETFs are available: a chosen list of US-listed ETFs, by what they hold. Without an argument,
        the whole list in short; with one, each ETF's exposure, issuer, index, and where market_prices reads
        its prices (`prices`: the store and since when, or live). When nothing matches, `available` shows what
        exists: say so, never offer a near miss as a match. Not every ETF on the market: `selection_note`."""
        try:
            entries = etf_catalog.search_catalog(query, asset_class=asset_class)
        except ValueError as exc:  # market-data's own words, about the caller's query only
            raise tool_error(INVALID_ARGUMENT, str(exc)) from None
        groups, info = etf_catalog.load_exposure_groups(), etf_catalog.catalog_info()
        result = {"source": f"myopenfund-market-data {market_data.__version__}, catalogue {info.code}",
                  "chosen_on": info.chosen_on.isoformat(), "selection_note": info.selection_note,
                  "returned": len(entries)}
        overview = query is None and asset_class is None
        if overview or not entries:
            shown = entries or etf_catalog.search_catalog(asset_class=asset_class)
            result |= {} if overview else {"etfs": []}
            result["available"] = _short_list(shown, groups)
            return cap_result(result, settings, hint="pass a query")

        mode, spans = settings.market_source, {}
        if mode != LIVE and store is not None:
            spans, failed = await _stored_spans(store, [e.ticker for e in entries], settings)
            if failed:
                result["store_error"] = failed
        elsewhere = {"from": None}
        if mode != STORE:
            code = api.DEFAULT_LIVE_SOURCE
            elsewhere = {"from": LIVE, "source_code": code, "first_session": None}
            result["live_key_configured"] = bool(os.environ.get(KEY_ENVS[code], "").strip())
        result |= {"dates_note": DATES_NOTE, "index_note": INDEX_NOTE}
        result["etfs"] = [{
            "ticker": e.ticker, "exposure": groups[e.exposure_group].label, "asset_class": e.asset_class,
            "region": e.region, "issuer": e.issuer_name, "index": e.benchmark_name,
            "legal_form": e.legal_form, "futures_based": e.futures_based,
            "prices": {"from": STORE, "spans": spans[e.ticker]} if e.ticker in spans else dict(elsewhere),
        } for e in entries]
        return cap_result(result, settings, hint="use a narrower query")
