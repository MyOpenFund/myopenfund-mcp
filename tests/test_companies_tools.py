import datetime as dt
import json
import threading
import time

import anyio
import pytest
from companies_fixture import (
    AAPL,
    AAPL_10K_2025,
    CAPEX,
    CAPXO,
    CAPXO_Q2,
    GOOGL,
    GOOGL_10K,
    GOOGL_Q1,
    GOOGL_Q2,
    GOOGL_Q2_2025,
    GOOGL_Q3,
    JPM,
    NWG,
    REV,
    SEMI,
    SEMI9,
    seed,
    seed_ytd,
)
from fastmcp import Client
from fastmcp.exceptions import ToolError

from myopenfund_mcp.companies.common import parse_as_of
from myopenfund_mcp.companies.store import CompaniesStore
from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import build_server

pytestmark = pytest.mark.anyio


@pytest.fixture
def store(tmp_path):
    cfg = seed(tmp_path)
    s = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield s
    s.close()


def _tracked(fn):
    """``fn`` wrapped so a test can wait for the calls its tool abandoned on timeout: they keep
    running in their threads, and the fixture's teardown must not race them."""
    running, idle = [0], threading.Condition()

    def wrapper(*a, **kw):
        with idle:
            running[0] += 1
        try:
            return fn(*a, **kw)
        finally:
            with idle:
                running[0] -= 1
                idle.notify_all()

    async def settled():
        def wait():
            with idle:
                assert idle.wait_for(lambda: running[0] == 0, timeout=10)
        await anyio.to_thread.run_sync(wait)

    return wrapper, settled


def _client(store, **kw):
    return Client(build_server(Settings(**kw), companies_store=store))


async def _call(store, tool, args, **kw):
    async with _client(store, **kw) as c:
        return (await c.call_tool(tool, args)).data


# --- resolve ------------------------------------------------------------------------------------

async def test_resolve_by_ticker_name_and_ambiguity(store):
    async with _client(store) as c:
        r = (await c.call_tool("companies_resolve", {"query": "AAPL"})).data
        both = (await c.call_tool("companies_resolve", {"query": "apple"})).data
    assert [x["cik"] for x in r["candidates"]] == [AAPL]
    assert len(both["candidates"]) == 2 and both["total"] == 2
    apple = r["candidates"][0]
    assert [n["name"] for n in apple["names"]] == ["APPLE COMPUTER INC", "Apple Inc."]
    assert apple["names"][0]["since"] == "1994-01-26" and apple["tickers"] == ["AAPL"]


async def test_resolve_over_padded_cik_and_repeated_ticker_name(store):
    r = await _call(store, "companies_resolve", {"query": "000000320193"})
    assert [x["cik"] for x in r["candidates"]] == [AAPL]
    jpm = (await _call(store, "companies_resolve", {"query": "jpm"}))["candidates"][0]
    assert [n["name"] for n in jpm["names"]] == ["JPMORGAN CHASE & CO"]  # the ticker row repeats it


async def test_resolve_limit(store):
    r = await _call(store, "companies_resolve", {"query": "apple", "limit": 1})
    assert len(r["candidates"]) == 1 and r["total"] == 2


# --- facts --------------------------------------------------------------------------------------

async def test_facts_point_in_time(store):
    async with _client(store) as c:
        before = (await c.call_tool("companies_facts", {"companies": ["AAPL"], "tags": [REV],
                                                         "as_of": "2025-01-01T00:00:00Z"})).data
        after = (await c.call_tool("companies_facts", {"companies": ["AAPL"], "tags": [REV]})).data
    assert [r["value"] for r in before["rows"]] == [391035000000]
    assert [r["value"] for r in after["rows"]][-1] == 391036000000  # FY2024 restated, after FY2025
    assert after["rows"][0]["name"] == "Apple Inc."
    assert before["as_of"] == "2025-01-01T00:00:00+00:00"


async def test_facts_rows_shape_sort_and_utc(store):
    res = await _call(store, "companies_facts", {"companies": [JPM, "AAPL"]})
    rows = res["rows"]
    assert all("batch_id" not in r and r["cik"] == r["entity_value"] for r in rows)
    assert all(r["known_at"].endswith("+00:00") for r in rows)
    keys = [(r["cik"], r["valid_date"]) for r in rows]
    assert [k[0] for k in keys] == sorted(k[0] for k in keys)  # by cik first
    aapl = [r["valid_date"] for r in rows if r["cik"] == AAPL]
    assert aapl == sorted(aapl, reverse=True)  # newest period first
    assert res["total"] == len(rows) == 10 and res["returned"] == 10


async def test_facts_rows_carry_display_and_filing_url(store):
    res = await _call(store, "companies_facts", {"companies": ["AAPL"], "tags": [REV],
                                                  "as_of": "2025-01-01T00:00:00Z"})
    (row,) = res["rows"]
    assert row["display"] == "$391.0bn" and row["unit"] == "USD" and row["value"] == 391035000000
    assert row["filing_url"] == "https://www.sec.gov/Archives/edgar/data/320193/000032019324000123"
    assert row["filing_ref"] == "0000320193-24-000123"  # unchanged, next to its url


async def test_facts_frequency_period_and_paging(store):
    # facts stay raw as filed: frequency is the raw column, no instants added
    q = await _call(store, "companies_facts", {"companies": [JPM], "frequency": "quarterly"})
    assert [(r["valid_date"], r["frequency"]) for r in q["rows"]] == [("2025-03-31", "quarterly")]
    p = await _call(store, "companies_facts", {"companies": [AAPL], "period_from": "2025-01-01"})
    assert {r["valid_date"] for r in p["rows"]} == {"2025-09-27"}
    async with _client(store) as c:
        one = (await c.call_tool("companies_facts", {"companies": [AAPL], "limit": 3})).data
        two = (await c.call_tool("companies_facts", {"companies": [AAPL], "limit": 3,
                                                      "cursor": one["next_cursor"]})).data
    assert one["returned"] == 3 and one["next_cursor"]
    assert two["returned"] == 2 and two["next_cursor"] is None


async def test_facts_same_company_twice_is_read_once(store):
    res = await _call(store, "companies_facts", {"companies": [AAPL, "aapl", "320193"]})
    assert res["total"] == 5


# --- fundamentals -------------------------------------------------------------------------------

async def test_fundamentals_concepts_and_metrics(store):
    res = await _call(store, "companies_fundamentals", {
        "companies": [AAPL], "concepts": ["revenue", "net_income"], "metrics": ["net_margin", "net_margin_ttm"],
        "frequency": "annual"})
    kinds = {(r["kind"], r["key"]) for r in res["rows"]}
    assert kinds == {("concept", "revenue"), ("concept", "net_income"), ("metric", "net_margin"),
                     ("metric", "net_margin_ttm")}
    rev = next(r for r in res["rows"] if r["key"] == "revenue" and r["period_end"] == "2024-09-28")
    assert rev["filing_ref"] == AAPL_10K_2025 and rev["original_tag"] == REV
    assert rev["value"] == 391036000000 and rev["label"] == "Revenue" and rev["unit"] == "USD"
    assert rev["known_at"] == "2025-10-31T20:00:00+00:00"
    assert set(rev) == {"cik", "name", "period_end", "frequency", "kind", "key", "label", "value", "unit",
                        "currency", "display", "original_tag", "filing_ref", "filing_url", "source_doc_id", "known_at",
                        "location", "conflict", "derived", "period_published", "period_accession", "source",
                        "reason"}
    assert rev["derived"] is None and "derived_note" not in rev  # filed: no note
    # ready to copy: the scaled value with its unit, the filing's EDGAR folder
    assert rev["display"] == "$391.0bn"
    assert rev["filing_url"] == "https://www.sec.gov/Archives/edgar/data/320193/" + AAPL_10K_2025.replace("-", "")
    # every concept row carries its period's first publication (company-corpus 0.4.0 R4)
    assert rev["period_published"] is not None and rev["period_accession"] is not None
    nm = next(r for r in res["rows"] if r["key"] == "net_margin")
    assert set(nm) == {"cik", "name", "period_end", "frequency", "kind", "key", "label", "value", "unit",
                       "currency", "display", "filing_url", "ttm", "sector_relevant", "derived", "source", "reason"}
    assert nm["derived"] is None and nm["display"] == "24.0%"
    assert rev["currency"] == nm["currency"] == "USD" and res["restated_periods"] == res["currency_dropped"] == []
    # a metric has no filing_ref: its filing_url is the latest filing of its period's concept rows
    same_period = [r for r in res["rows"] if r["kind"] == "concept" and r["period_end"] == nm["period_end"]]
    latest = max(same_period, key=lambda r: r["known_at"])
    assert nm["filing_url"] == latest["filing_url"] is not None
    # no contact: the store answers, its freshness unchecked (R27)
    assert (rev["source"], rev["reason"]) == (nm["source"], nm["reason"]) == ("store", "freshness_unchecked")
    assert nm["ttm"] is False and nm["unit"] == "%" and abs(nm["value"] - 23.97) < 0.01
    assert next(r for r in res["rows"] if r["key"] == "net_margin_ttm")["ttm"] is True
    # the dictionary version company-corpus 0.7.0 ships
    assert res["sector"].startswith("unknown") and res["dictionary_version"] == "3.0.0"


async def test_fundamentals_sort_concepts_before_metrics_newest_first(store):
    res = await _call(store, "companies_fundamentals", {"companies": [JPM, AAPL], "metrics": "all"})
    order = [(r["cik"], r["period_end"], r["frequency"], r["kind"], r["key"]) for r in res["rows"]]
    expected = sorted(order, key=lambda k: (k[0], [-ord(ch) for ch in k[1]], k[2], k[3] != "concept", k[4]))
    assert order == expected
    assert order[0][0] == JPM and order[-1][0] == AAPL  # 0000019617 < 0000320193


async def test_fundamentals_annual_includes_balance_sheet_at_annual_period_ends(store):
    res = await _call(store, "companies_fundamentals", {"companies": [AAPL, JPM], "frequency": "annual"})
    inst = {(r["cik"], r["key"], r["period_end"]) for r in res["rows"] if r["frequency"] == "instant"}
    assert inst == {(AAPL, "assets", "2024-09-28"), (AAPL, "equity", "2024-09-28")}  # not JPM's Q1 assets
    assert {r["frequency"] for r in res["rows"]} == {"annual", "instant"}
    # the instants sort with their period: cik, period_end desc, then frequency
    aapl = [(r["period_end"], r["frequency"]) for r in res["rows"] if r["cik"] == AAPL]
    assert aapl == sorted(aapl, key=lambda k: ([-ord(c) for c in k[0]], k[1]))


async def test_fundamentals_quarterly_includes_balance_sheet_at_quarter_ends(store):
    res = await _call(store, "companies_fundamentals", {"companies": [JPM], "frequency": "quarterly"})
    assert {(r["frequency"], r["key"], r["period_end"]) for r in res["rows"]} == {
        ("quarterly", "revenue", "2025-03-31"), ("instant", "assets", "2025-03-31")}


async def test_fundamentals_balance_sheet_follows_the_period_range_and_concepts(store):
    res = await _call(store, "companies_fundamentals", {
        "companies": [AAPL], "frequency": "annual", "concepts": ["assets"], "period_from": "2025-01-01"})
    assert res["rows"] == []  # FY2025 has no balance sheet in the store; FY2024 is out of range
    res = await _call(store, "companies_fundamentals", {
        "companies": [AAPL], "frequency": "annual", "concepts": ["assets"]})
    assert [(r["key"], r["period_end"]) for r in res["rows"]] == [("assets", "2024-09-28")]


async def test_fundamentals_instant_rows_carry_their_period_publication(store):
    """A balance-sheet row takes its period's publication from the summaries, as a duration row does."""
    res = await _call(store, "companies_fundamentals", {"companies": [JPM], "frequency": "instant"})
    assert [(r["key"], r["period_end"], r["period_accession"], r["period_published"]) for r in res["rows"]] == [
        ("assets", "2025-03-31", "0000019617-25-000400", "2025-05-01")]


async def test_fundamentals_instant_period_publication_is_the_first_one(ytd_store):
    """A balance sheet re-reported by a later filing keeps that later vintage (`filing_ref`), but its
    period was first published earlier: `period_accession` and `period_published` say so, asked alone
    or with the quarters. A balance that ends no period has no period provenance (null)."""
    def instants(res):
        return {r["period_end"]: (r["filing_ref"], r["period_accession"], r["period_published"])
                for r in res["rows"] if r["frequency"] == "instant"}

    res = await _call(ytd_store, "companies_fundamentals", {"companies": [GOOGL], "frequency": "instant"})
    assert instants(res) == {"2024-12-31": (GOOGL_Q2_2025, GOOGL_10K, "2025-02-04"),
                             "2024-06-30": (GOOGL_Q2_2025, GOOGL_Q2, "2024-07-23"),
                             "2024-05-15": (GOOGL_Q2, None, None)}
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [GOOGL], "frequency": "quarterly"})
    assert instants(res) == {"2024-12-31": (GOOGL_Q2_2025, GOOGL_10K, "2025-02-04"),
                             "2024-06-30": (GOOGL_Q2_2025, GOOGL_Q2, "2024-07-23")}
    # before the re-filing, the vintage is the first one
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "frequency": "instant", "as_of": "2025-03-01T00:00:00Z"})
    assert instants(res)["2024-12-31"] == (GOOGL_10K, GOOGL_10K, "2025-02-04")
    # a quarterly filer's balance sheet at a 6-month end comes with the quarters, published by its Q2 10-Q
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [CAPXO], "frequency": "quarterly"})
    assert instants(res) == {"2024-06-30": (CAPXO_Q2, CAPXO_Q2, "2024-07-23")}


async def test_fundamentals_instant_returns_instants_only(store):
    res = await _call(store, "companies_fundamentals", {"companies": [AAPL, JPM], "frequency": "instant",
                                                        "metrics": "all"})
    assert {r["frequency"] for r in res["rows"]} == {"instant"}
    assert {(r["cik"], r["key"], r["period_end"]) for r in res["rows"]} == {
        (AAPL, "assets", "2024-09-28"), (AAPL, "equity", "2024-09-28"), (JPM, "assets", "2025-03-31")}


async def test_fundamentals_metrics_all_as_string_or_list(store):
    a = await _call(store, "companies_fundamentals", {"companies": [AAPL], "metrics": "all"})
    b = await _call(store, "companies_fundamentals", {"companies": [AAPL], "metrics": ["all"]})
    keys = {r["key"] for r in a["rows"] if r["kind"] == "metric"}
    assert keys == {r["key"] for r in b["rows"] if r["kind"] == "metric"}
    assert {"net_margin", "roe", "roa", "net_margin_ttm"} <= keys


async def test_fundamentals_point_in_time_and_period_range(store):
    res = await _call(store, "companies_fundamentals", {
        "companies": [AAPL], "concepts": ["revenue"], "as_of": "2025-01-01T00:00:00Z"})
    assert [(r["period_end"], r["value"]) for r in res["rows"]] == [("2024-09-28", 391035000000)]
    rng = await _call(store, "companies_fundamentals", {
        "companies": [AAPL], "metrics": "all", "period_to": "2024-12-31"})
    assert {r["period_end"] for r in rng["rows"]} == {"2024-09-28"}


async def test_fundamentals_without_metrics_returns_concepts_only(store):
    res = await _call(store, "companies_fundamentals", {"companies": [AAPL]})
    assert {r["kind"] for r in res["rows"]} == {"concept"}


async def test_ifrs_only_issuer_gives_empty_rows_not_an_error(store):
    res = await _call(store, "companies_fundamentals", {"companies": ["NWG"], "metrics": "all"})
    assert res["rows"] == [] and res["dictionary_version"] is None


@pytest.mark.parametrize("tool, args", [
    ("companies_facts", {"tags": ["us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"]}),
    ("companies_fundamentals", {"concepts": ["revenue"]}),
])
async def test_a_requested_company_without_rows_is_named(store, tool, args):
    """NatWest files under IFRS: beside Apple, an answer with Apple's rows only did not mention it."""
    nwg = {"cik": NWG, "name": "NatWest Group plc"}
    res = await _call(store, tool, {"companies": [AAPL, "NWG"], **args})
    assert {r["cik"] for r in res["rows"]} == {AAPL} and res["companies_without_rows"] == [nwg]
    # said on every page, about all of them: Apple's rows are on another page, not missing
    async with _client(store) as c:
        first = (await c.call_tool(tool, {"companies": [AAPL, "NWG"], "limit": 1, **args})).data
        last = (await c.call_tool(tool, {"companies": [AAPL, "NWG"], "cursor": first["next_cursor"], **args})).data
    assert first["companies_without_rows"] == last["companies_without_rows"] == [nwg]
    # a company with rows, none in the period asked for
    res = await _call(store, tool, {"companies": ["NWG", AAPL], "period_from": "2050-01-01", **args})
    assert res["rows"] == [] and [c["cik"] for c in res["companies_without_rows"]] == [NWG, AAPL]
    assert (await _call(store, tool, {"companies": [AAPL], **args}))["companies_without_rows"] == []


async def test_filings_name_a_requested_company_without_filings():
    from source_fakes import JPM, FakeLive, FakeStore

    args = {"companies": ["JPM", "MSFT"], "forms": ["10-K"]}
    res = await _routed_call(FakeStore(), FakeLive(refs=_msft_refs()), "companies_filings", args)
    assert {r["name"] for r in res["rows"]} == {"MICROSOFT CORP"}
    assert res["companies_without_rows"] == [{"cik": JPM, "name": "JPMORGAN CHASE & CO"}]


async def test_the_data_tools_describe_companies_without_rows(store):
    async with _client(store) as c:
        tools = {t.name: t.description for t in await c.list_tools()}
    for tool in ("companies_facts", "companies_fundamentals", "companies_filings"):
        assert "`companies_without_rows`" in tools[tool], tool


@pytest.mark.parametrize("args, code", [
    ({"companies": ["apple"]}, "ambiguous_company"),
    ({"companies": ["nothing-like-this"]}, "unknown_company"),
    ({"companies": [AAPL], "concepts": ["revenu"]}, "unknown_concept"),
    ({"companies": [AAPL], "metrics": ["roe_ttm2"]}, "unknown_metric"),
    ({"companies": [str(i) for i in range(11)]}, "too_many_companies"),
    ({"companies": [AAPL], "period_from": "2025-01-01", "period_to": "2024-01-01"}, "invalid_argument"),
    ({"companies": [AAPL], "limit": 0}, "invalid_argument"),
    ({"companies": [AAPL], "cursor": "junk"}, "invalid_argument"),
    ({"companies": [AAPL], "metrics": ["all", "roe"]}, "invalid_argument"),
])
async def test_errors_are_coded(store, args, code):
    async with _client(store) as c:
        with pytest.raises(ToolError, match=rf"^\[{code}\]"):
            await c.call_tool("companies_fundamentals", args)


@pytest.mark.parametrize("args", [
    {"companies": [AAPL], "concepts": ["revenu"]},
    {"companies": [AAPL], "metrics": ["nope"]},
    {"companies": [str(i) for i in range(11)]},
    {"companies": [AAPL], "period_from": "2025-01-01", "period_to": "2024-01-01"},
    {"companies": [AAPL], "limit": 0},
    {"companies": [AAPL], "cursor": "junk"},
    {"companies": [AAPL], "metrics": ["all", "roe"]},
])
async def test_bad_input_is_refused_before_the_store_is_touched(store, args):
    calls = []
    real = store.entities
    store.entities = lambda: calls.append(1) or real()
    async with _client(store) as c:
        with pytest.raises(ToolError):
            await c.call_tool("companies_fundamentals", args)
    assert calls == []


async def test_facts_validates_before_the_store_too(store):
    calls = []
    store.entities = lambda: calls.append(1) or []
    async with _client(store) as c:
        for args in ({"companies": [str(i) for i in range(11)]},
                     {"companies": [AAPL], "period_from": "2025-01-01", "period_to": "2024-01-01"}):
            with pytest.raises(ToolError, match=r"^\[(too_many_companies|invalid_argument)\]"):
                await c.call_tool("companies_facts", args)
    assert calls == []


async def test_all_cannot_be_combined_with_other_metrics(store):
    async with _client(store) as c:
        with pytest.raises(ToolError, match=r"'all' cannot be combined with other metrics"):
            await c.call_tool("companies_fundamentals", {"companies": [AAPL], "metrics": ["all", "roe"]})


@pytest.mark.parametrize("tool", ["companies_facts", "companies_fundamentals"])
async def test_company_identifiers_are_length_bounded(store, tool):
    calls = []
    store.entities = lambda: calls.append(1) or []
    async with _client(store) as c:
        with pytest.raises(ToolError) as err:
            await c.call_tool(tool, {"companies": ["x" * 201]})
    assert calls == [] and not str(err.value).startswith("[unknown_company]")


async def test_ambiguity_lists_candidates_with_ciks(store):
    async with _client(store) as c:
        with pytest.raises(ToolError, match=AAPL):
            await c.call_tool("companies_facts", {"companies": ["apple"]})


async def test_unknown_concept_lists_valid_ones(store):
    async with _client(store) as c:
        with pytest.raises(ToolError, match="revenue"):
            await c.call_tool("companies_fundamentals", {"companies": [AAPL], "concepts": ["revenu"]})


async def test_timeout_is_coded(store):
    store.concept_rows, settled = _tracked(lambda cik, as_of: time.sleep(1.5))
    async with _client(store, companies_query_timeout_s=1) as c:
        with pytest.raises(ToolError, match=r"^\[timeout\].*narrow the request"):
            await c.call_tool("companies_fundamentals", {"companies": [AAPL]})
    await settled()


async def test_one_time_budget_for_the_whole_call(store):
    """The lookup and the read each fit the budget alone; one after the other they do not: the call
    times out within ~1 budget. (Companies are read concurrently, so the steps that add up are the
    serial ones: the lookup, then the reads.)"""
    real_entities, real_rows = store.entities, store.concept_rows

    def slow_entities():
        time.sleep(0.6)
        return real_entities()

    def slow_rows(cik, as_of, **kw):
        time.sleep(0.6)
        return real_rows(cik, as_of, **kw)

    store.entities = slow_entities
    store.concept_rows, settled = _tracked(slow_rows)
    async with _client(store, companies_query_timeout_s=1) as c:
        t0 = time.monotonic()
        with pytest.raises(ToolError, match=r"^\[timeout\]"):
            await c.call_tool("companies_fundamentals", {"companies": [AAPL, JPM, NWG]})
        assert time.monotonic() - t0 < 1.7
    await settled()


async def test_facts_shares_one_budget_with_the_lookup(store):
    real_entities, real_read = store.entities, store.read

    # 0.8 s each: one shared 1 s budget times out at ~1.0 s; a budget per call would not time out
    # at all (each fits), and the call would end at ~1.6 s. The window between is wide on purpose.
    def slow_entities():
        time.sleep(0.8)
        return real_entities()

    def slow_read(*a, **kw):
        time.sleep(0.8)
        return real_read(*a, **kw)

    store.entities = slow_entities
    store.read, settled = _tracked(slow_read)   # the abandoned read is still running after the call
    async with _client(store, companies_query_timeout_s=1) as c:
        t0 = time.monotonic()
        with pytest.raises(ToolError, match=r"^\[timeout\]"):
            await c.call_tool("companies_facts", {"companies": [AAPL]})
        assert time.monotonic() - t0 < 1.5
    await settled()


async def test_descriptions_are_directive(store):
    async with _client(store) as c:
        tools = {t.name: t for t in await c.list_tools()}
    assert "companies_resolve" in tools["companies_fundamentals"].description
    assert "companies_resolve" in tools["companies_facts"].description
    assert "as_of" in tools["companies_facts"].description
    assert "companies_fundamentals" in tools["companies_facts"].description


# --- an empty published store (contracts approved, nothing published) ---------------------------

@pytest.fixture
def empty_store(tmp_path):
    from open_data_store.config import StoreConfig
    from open_data_store.contracts.standard import ENTITY_OBSERVATIONS, FILING_STATEMENTS, FUNDAMENTALS
    from open_data_store.publisher import approve_contract

    cfg = StoreConfig(data_root=tmp_path / "store", catalog=str(tmp_path / "meta.ducklake"))
    for contract in (ENTITY_OBSERVATIONS, FUNDAMENTALS, FILING_STATEMENTS):
        approve_contract(cfg, contract, "test")
    s = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield s
    s.close()


async def test_an_empty_store_answers_without_errors(empty_store):
    async with _client(empty_store) as c:
        names = {d["name"] for d in (await c.call_tool("datasets_list", {})).data["datasets"]}
        resolved = (await c.call_tool("companies_resolve", {"query": "apple"})).data
        with pytest.raises(ToolError, match=r"^\[unknown_company\]"):
            await c.call_tool("companies_fundamentals", {"companies": [AAPL]})
        info = (await c.call_tool("server_info", {})).data
    assert names == set()  # approved but unpublished datasets are not listed
    assert resolved["candidates"] == [] and resolved["total"] == 0
    assert "companies_freshness_error" not in info
    assert info["companies_freshness"]["batches"] == 0


async def test_an_unpublished_dataset_reads_as_empty(empty_store):
    async with _client(empty_store) as c:
        res = (await c.call_tool("datasets_read_asof", {"dataset": "fundamentals"})).data
    assert res["rows"] == [] and res["next_cursor"] is None


async def test_an_empty_store_gives_no_entities_and_no_concept_rows(empty_store):
    assert empty_store.entities() == []
    assert empty_store.concept_rows(AAPL, parse_as_of(None)) == ([], [])


def test_server_passes_the_configured_q4_rule_to_the_store(tmp_path, monkeypatch):
    import myopenfund_mcp.companies.store as store_mod

    made = []

    class Recording(store_mod.CompaniesStore):
        def __init__(self, *args, **kwargs):
            made.append(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(store_mod, "CompaniesStore", Recording)
    build_server(Settings(companies_catalog="x", companies_data_root=str(tmp_path),
                          companies_q4_rule="sum_of_quarters"))
    assert made and made[0]["q4_rule"] == "sum_of_quarters"


async def test_facts_return_the_nine_month_row_as_filed(store):
    # fundamentals 3.1.0 stores 9-month year-to-date facts as 'ytd9'; facts expose them raw
    res = await _call(store, "companies_facts", {"companies": [JPM], "frequency": "ytd9"})
    assert [(r["frequency"], r["valid_date"], r["original_tag"], r["value"]) for r in res["rows"]] == [
        ("ytd9", "2025-09-30", "us-gaap:Revenues", 135000000000)]


async def test_facts_without_frequency_include_the_nine_month_row(store):
    res = await _call(store, "companies_facts", {"companies": [JPM]})
    assert "ytd9" in {r["frequency"] for r in res["rows"]}


async def test_fundamentals_never_output_a_nine_month_row(store):
    for args in ({"companies": [JPM]}, {"companies": [JPM], "metrics": "all"},
                 {"companies": [JPM], "concepts": ["revenue"], "metrics": "all"}):
        res = await _call(store, "companies_fundamentals", args)
        assert res["rows"] and "ytd9" not in {r["frequency"] for r in res["rows"]}


async def test_fundamentals_have_no_nine_month_periods(store):
    # 9-month values only derive an unreported Q4 (as in company-corpus); asking for them is refused
    async with _client(store) as c:
        with pytest.raises(ToolError):
            await c.call_tool("companies_fundamentals", {"companies": [AAPL], "frequency": "ytd9"})


# --- source routing (fake store + fake live SEC source) -----------------------------------------

SENTINEL = "sentinel-contact-7f3a@example.invalid"


def _routed(store, live, **kw):
    kw.setdefault("sec_contact", SENTINEL if live is not None else None)
    return Client(build_server(Settings(**kw), companies_store=store, companies_live=live))


async def _routed_call(store, live, tool, args, **kw):
    async with _routed(store, live, **kw) as c:
        return (await c.call_tool(tool, args)).data


async def _routed_error(store, live, tool, args, **kw) -> str:
    async with _routed(store, live, **kw) as c:
        with pytest.raises(ToolError) as err:
            await c.call_tool(tool, args)
    return str(err.value)


async def test_mixed_call_tags_rows_per_company():
    from source_fakes import APPLE, MSFT, FakeLive, FakeStore

    store, live = FakeStore(), FakeLive()
    facts = await _routed_call(store, live, "companies_facts", {"companies": [APPLE, MSFT]})
    fund = await _routed_call(store, live, "companies_fundamentals", {"companies": ["AAPL", "MSFT"]})
    for res in (facts, fund):
        by_cik = {r["cik"]: r for r in res["rows"]}
        assert (by_cik[APPLE]["source"], by_cik[APPLE]["value"]) == ("store", 100)
        assert "reason" not in by_cik[APPLE]
        assert (by_cik[MSFT]["source"], by_cik[MSFT]["reason"], by_cik[MSFT]["value"]) == (
            "sec_live", "not_in_store", 200)
    assert live.calls.count("concept_rows") == 1  # Microsoft only: Apple came from the store


async def test_live_rows_say_when_sec_was_read_and_as_of_is_still_the_call_instant():
    """Review I3: a sec_live row carries `sec_fetched_at` (when the SEC files behind it were
    fetched); a store row does not; `as_of` stays the instant the rows are filtered at."""
    from source_fakes import APPLE, FETCHED, MSFT, FakeLive, FakeStore

    store, live = FakeStore(), FakeLive(refs=_msft_refs())
    as_of = "2026-12-09T12:00:00Z"
    facts = await _routed_call(store, live, "companies_facts", {"companies": [APPLE, MSFT], "as_of": as_of})
    fund = await _routed_call(store, live, "companies_fundamentals", {"companies": [APPLE, MSFT], "as_of": as_of})
    for res in (facts, fund):
        assert res["as_of"] == "2026-12-09T12:00:00+00:00"
        by_cik = {r["cik"]: r for r in res["rows"]}
        assert "sec_fetched_at" not in by_cik[APPLE]
        assert by_cik[MSFT]["sec_fetched_at"] == FETCHED.isoformat()
    filings = await _routed_call(store, live, "companies_filings", {"companies": [MSFT]})
    assert {r["sec_fetched_at"] for r in filings["rows"]} == {FETCHED.isoformat()}
    assert "sec_fetched_at" not in filings  # per row, not per result


async def test_sec_mode_rows_carry_no_reason_and_the_store_is_not_read():
    from source_fakes import APPLE, FakeLive, FakeStore

    store = FakeStore()
    res = await _routed_call(store, FakeLive(), "companies_fundamentals", {"companies": [APPLE]},
                             companies_source="sec")
    assert [(r["source"], "reason" in r) for r in res["rows"]] == [("sec_live", False)]
    assert store.calls == []


async def test_auto_without_a_store_rows_say_no_store():
    from source_fakes import FakeLive

    res = await _routed_call(None, FakeLive(), "companies_facts", {"companies": ["MSFT"]})
    assert [(r["source"], r["reason"]) for r in res["rows"]] == [("sec_live", "no_store")]


async def test_a_store_failure_answers_live_with_store_unavailable():
    from source_fakes import APPLE, FakeLive, FakeStore

    store = FakeStore(fail={"read:fundamentals": RuntimeError("down")})
    res = await _routed_call(store, FakeLive(), "companies_facts", {"companies": [APPLE]})
    assert [(r["source"], r["reason"], r["value"]) for r in res["rows"]] == [
        ("sec_live", "store_unavailable", 200)]


async def test_without_a_store_datasets_are_not_mounted():
    from source_fakes import FakeLive

    async with _routed(None, FakeLive()) as c:
        names = {t.name for t in await c.list_tools()}
        info = (await c.call_tool("server_info", {})).data
    assert "companies_fundamentals" in names and not any(n.startswith("datasets_") for n in names)
    assert info["toolsets"]["companies"] == "enabled" and info["toolsets"]["datasets"] == "not configured"
    assert "companies_freshness" not in info


async def test_without_contact_and_store_the_companies_toolset_is_absent():
    async with Client(build_server(Settings())) as c:
        names = {t.name for t in await c.list_tools()}
        info = (await c.call_tool("server_info", {})).data
    assert not any(n.startswith(("companies_", "datasets_")) for n in names)
    assert info["toolsets"]["companies"] == "not configured" and info["sec_contact_configured"] is False


async def test_contact_missing_with_a_store_names_the_setting_and_store_companies_still_answer():
    from source_fakes import APPLE, MSFT, FakeStore

    store = FakeStore()
    # without a contact the resolver is the store's: a company outside it is not even found
    msg = await _routed_error(store, None, "companies_fundamentals", {"companies": [APPLE, MSFT]})
    assert msg.startswith("[unknown_company]") and "MOF_SEC_CONTACT" in msg and MSFT in msg
    ok = await _routed_call(store, None, "companies_fundamentals", {"companies": [APPLE]})
    assert [r["source"] for r in ok["rows"]] == ["store"]


async def test_warming_lists_progress_per_company_and_says_call_again():
    from source_fakes import APPLE, MSFT, FakeLive

    from myopenfund_mcp.companies.live import Warming

    live = FakeLive(fail={"concept_rows:" + APPLE: Warming(3, 12), "concept_rows:" + MSFT: Warming(1, 9)})
    msg = await _routed_error(None, live, "companies_fundamentals", {"companies": [APPLE, MSFT]})
    assert msg.startswith("[warming]") and "call again" in msg
    assert f"CIK {APPLE}): 3/12" in msg and f"CIK {MSFT}): 1/9" in msg


async def test_warming_for_one_company_only_is_still_an_error():
    from source_fakes import APPLE, MSFT, FakeLive

    from myopenfund_mcp.companies.live import Warming

    live = FakeLive(fail={"read:fundamentals:" + MSFT: Warming(2, 5)})
    msg = await _routed_error(None, live, "companies_facts", {"companies": [APPLE, MSFT]})
    assert msg.startswith("[warming]") and f"CIK {MSFT}): 2/5" in msg and APPLE not in msg


async def test_a_definitive_error_wins_over_warming():
    from source_fakes import APPLE, MSFT, FakeLive

    from myopenfund_mcp.companies.live import NoFacts, Warming

    live = FakeLive(fail={"concept_rows:" + APPLE: Warming(1, 2), "concept_rows:" + MSFT: NoFacts(MSFT)})
    msg = await _routed_error(None, live, "companies_fundamentals", {"companies": [APPLE, MSFT]})
    assert msg.startswith("[no_facts]") and MSFT in msg


def _live_errors():
    from company_corpus.live.sec import SecContactMissing, SecRefused, SecUnavailable

    from myopenfund_mcp.companies.live import LiveClosed, LiveDataError, NoFacts

    leak = f"contact {SENTINEL}"
    return [(NoFacts("0000320193"), "no_facts"), (SecRefused(leak), "sec_refused"),
            (SecUnavailable(leak), "sec_unavailable"), (SecContactMissing(leak), "sec_contact_missing"),
            (LiveDataError(leak), "backend_unavailable"), (LiveClosed(), "backend_unavailable")]


@pytest.mark.parametrize("index", range(6))
@pytest.mark.parametrize("tool", ["companies_facts", "companies_fundamentals"])
async def test_live_errors_are_coded_and_never_hold_the_contact(index, tool, caplog):
    from source_fakes import APPLE, FakeLive

    exc, code = _live_errors()[index]
    method = "read:fundamentals" if tool == "companies_facts" else "concept_rows"
    msg = await _routed_error(None, FakeLive(fail={method: exc}), tool, {"companies": [APPLE]})
    assert msg.startswith(f"[{code}]")
    if code.startswith("sec_contact"):
        assert "MOF_SEC_CONTACT" in msg
    assert SENTINEL not in msg and SENTINEL not in caplog.text


@pytest.mark.parametrize("tool", ["companies_facts", "companies_fundamentals"])
async def test_an_unclassified_live_failure_names_sec_not_the_store(tool, caplog):
    """C3b-m5: a raw error from below the live source (an HTTP error of a positions fetch) on a live
    route is [backend_unavailable] about SEC, never "the company data store cannot be read"."""
    from urllib.error import HTTPError

    from source_fakes import APPLE, FakeLive

    from myopenfund_mcp.companies.common import BACKEND_MESSAGE, LIVE_BACKEND_MESSAGE

    raw = HTTPError(f"https://www.sec.gov/x?ua={SENTINEL}", 500, "Server Error", {}, None)
    method = "read:fundamentals" if tool == "companies_facts" else "concept_rows"
    msg = await _routed_error(None, FakeLive(fail={method: raw}), tool, {"companies": [APPLE]})
    assert msg.startswith("[backend_unavailable]") and LIVE_BACKEND_MESSAGE in msg
    assert BACKEND_MESSAGE not in msg and "store" not in msg
    assert "HTTPError" in caplog.text and SENTINEL not in msg and SENTINEL not in caplog.text


async def test_results_and_server_info_never_hold_the_contact(caplog):
    from source_fakes import FakeLive, FakeStore

    async with _routed(FakeStore(), FakeLive()) as c:
        texts = [str((await c.call_tool(name, args)).data) for name, args in (
            ("server_info", {}), ("companies_resolve", {"query": "microsoft"}),
            ("companies_facts", {"companies": ["AAPL", "MSFT"]}),
            ("companies_fundamentals", {"companies": ["AAPL", "MSFT"], "metrics": "all"}))]
    assert texts and all(SENTINEL not in t for t in texts) and SENTINEL not in caplog.text


async def test_resolve_unions_store_and_live_companies():
    from source_fakes import APPLE, MSFT, FakeLive, FakeStore

    res = await _routed_call(FakeStore(), FakeLive(), "companies_resolve", {"query": "c"})  # Inc., CORP, CO
    assert {c["cik"] for c in res["candidates"]} >= {APPLE, MSFT}


async def test_server_info_reports_the_source_contact_and_cache(tmp_path):
    from source_fakes import FakeLive

    async with _routed(None, FakeLive(), cache_dir=str(tmp_path / "c"), companies_source="sec") as c:
        info = (await c.call_tool("server_info", {})).data
    assert info["companies_source"] == "sec" and info["sec_contact_configured"] is True
    assert info["cache"] == {"configured": True, "bytes": None}  # injected source: no cache opened
    assert str(tmp_path) not in json.dumps(info)  # never the cache folder's path


async def test_server_info_says_no_cache_is_configured_when_the_cache_is_off(tmp_path):
    from source_fakes import FakeLive

    async with _routed(None, FakeLive(), cache="off", companies_source="sec") as c:
        info = (await c.call_tool("server_info", {})).data
    assert info["cache"] == {"configured": False, "bytes": None}


async def test_the_server_builds_the_live_source_and_closes_it_at_shutdown(tmp_path):
    settings = Settings(sec_contact=SENTINEL, cache_dir=str(tmp_path / "c"))
    server = build_server(settings)
    async with Client(server) as c:
        info = (await c.call_tool("server_info", {})).data
        names = {t.name for t in await c.list_tools()}
    assert info["cache"] == {"configured": True, "bytes": 0}
    assert str(tmp_path) not in json.dumps(info)
    assert "companies_facts" in names and "datasets_list" not in names

    from unittest import mock

    from myopenfund_mcp.companies import live as live_mod

    made = []

    class Recording(live_mod.LiveSource):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            made.append(self)

    with mock.patch.object(live_mod, "LiveSource", Recording):
        server = build_server(settings)
    async with Client(server):
        assert made and not made[0]._closed.is_set()
    assert made[0]._closed.is_set()


def test_store_mode_builds_no_live_source(tmp_path, monkeypatch):
    import myopenfund_mcp.companies.live as live_mod

    monkeypatch.setattr(live_mod, "LiveSource", lambda *a, **kw: pytest.fail("built"))
    build_server(Settings(sec_contact=SENTINEL, companies_source="store", companies_catalog="x",
                          companies_data_root=str(tmp_path), cache_dir=str(tmp_path / "c")))
    assert not (tmp_path / "c").exists()


async def test_live_calls_get_the_sec_budget_on_top_of_the_store_budget():
    from source_fakes import APPLE, FakeLive

    live = FakeLive()
    real = live.concept_rows

    def slow(cik, as_of, **kw):
        time.sleep(1.3)
        return real(cik, as_of, **kw)

    live.concept_rows = slow
    res = await _routed_call(None, live, "companies_fundamentals", {"companies": [APPLE]},
                             companies_query_timeout_s=1, sec_call_budget_s=2)
    assert res["rows"]


async def test_a_company_needing_sec_without_contact_is_sec_contact_missing():
    """A company the resolver knows but the router must read live, with no live source (defensive:
    the store resolver lists only store companies, so the tools reach this through a store listing a
    CIK whose data the router sends to SEC)."""
    from source_fakes import APPLE, FakeStore

    from myopenfund_mcp.companies.common import store_call
    from myopenfund_mcp.companies.router import SourceRouter

    router = SourceRouter(FakeStore(ciks=()), None, "auto")
    with pytest.raises(ToolError) as err:
        await store_call(router.call, settings=Settings(), company=APPLE, route=router.route(APPLE),
                         method="concept_rows", cik=APPLE, as_of=parse_as_of(None))
    msg = str(err.value)
    assert msg.startswith("[sec_contact_missing]") and "MOF_SEC_CONTACT" in msg and APPLE in msg


async def test_rows_say_freshness_unchecked_when_sec_fails_during_the_check():
    from company_corpus.live.sec import SecUnavailable
    from source_fakes import APPLE, FakeLive, FakeStore

    res = await _routed_call(FakeStore(), FakeLive(fail={"filings": SecUnavailable("x")}), "companies_facts",
                             {"companies": [APPLE]})
    assert [(r["source"], r["reason"], r["value"]) for r in res["rows"]] == [("store", "freshness_unchecked", 100)]


async def test_store_companies_are_read_in_one_store_read():
    from source_fakes import APPLE, APPLE_REFS, JPM, MSFT, FakeLive, FakeStore

    store = FakeStore(ciks=(APPLE, JPM))
    store.known[JPM] = list(store.known[APPLE])
    store.positions[JPM] = set(store.positions[APPLE])
    live = FakeLive(refs={APPLE: list(APPLE_REFS), JPM: list(APPLE_REFS)})
    res = await _routed_call(store, live, "companies_facts", {"companies": [APPLE, JPM, MSFT]})
    assert {(r["cik"], r["source"]) for r in res["rows"]} == {(APPLE, "store"), (JPM, "store"), (MSFT, "sec_live")}
    assert store.calls.count("read:fundamentals") == 1
    assert live.calls.count("read:fundamentals") == 1
    assert store.calls.count("freshness") <= 2 and store.calls.count("datasets") == 1  # not per company


async def test_a_pure_store_call_keeps_the_store_budget():
    from source_fakes import APPLE, FakeLive, FakeStore

    store = FakeStore()
    real = store.read

    def slow(dataset, **kw):
        if dataset == "fundamentals":
            time.sleep(1.5)
        return real(dataset, **kw)

    store.read, settled = _tracked(slow)
    t0 = time.monotonic()
    msg = await _routed_error(store, FakeLive(), "companies_facts", {"companies": [APPLE]},
                              companies_query_timeout_s=1, sec_call_budget_s=30)
    assert msg.startswith("[timeout]") and time.monotonic() - t0 < 1.45
    await settled()


async def test_routing_time_counts_in_the_live_wait():
    from source_fakes import APPLE, FakeLive, FakeStore

    live = FakeLive()
    real = live.filings

    def slow_check(cik, **kw):
        time.sleep(0.5)
        return real(cik, **kw)

    live.filings = slow_check
    store = FakeStore(filings={})  # behind: Apple goes live after a 0.5 s freshness check
    res = await _routed_call(store, live, "companies_fundamentals", {"companies": [APPLE]}, sec_call_budget_s=2)
    assert [(r["source"], r["reason"]) for r in res["rows"]] == [("sec_live", "store_behind")]
    assert live.budgets and live.budgets[0] <= 1.55


async def test_a_resolver_sec_failure_is_reported_when_the_store_cannot_resolve():
    from company_corpus.live.sec import SecUnavailable
    from source_fakes import APPLE, FakeLive, FakeStore

    live = FakeLive(fail={"entities": SecUnavailable("x")})
    msg = await _routed_error(FakeStore(), live, "companies_facts", {"companies": ["MSFT"]})
    assert msg.startswith("[sec_unavailable]")
    msg = await _routed_error(FakeStore(), live, "companies_resolve", {"query": "microsoft"})
    assert msg.startswith("[sec_unavailable]")
    ok = await _routed_call(FakeStore(), live, "companies_resolve", {"query": "AAPL"})  # the store resolves it
    assert [c["cik"] for c in ok["candidates"]] == [APPLE]


async def test_a_store_company_and_a_live_company_sharing_a_name_are_ambiguous():
    from source_fakes import APPLE, FakeLive, FakeStore, entity

    other = "0000000777"
    live = FakeLive(known=[entity(other, name="Apple Inc.", ticker="APPL.X")])
    res = await _routed_call(FakeStore(), live, "companies_resolve", {"query": "apple inc"})
    assert {c["cik"] for c in res["candidates"]} == {APPLE, other}
    msg = await _routed_error(FakeStore(), live, "companies_facts", {"companies": ["apple inc"]})
    assert msg.startswith("[ambiguous_company]") and APPLE in msg and other in msg


async def test_a_new_live_ticker_of_a_store_company_resolves_to_it():
    from source_fakes import APPLE, FakeLive, FakeStore, entity

    live = FakeLive(known=[entity(APPLE, name="Apple Inc. (new name at SEC)", ticker="APLE.NEW")])
    res = await _routed_call(FakeStore(), live, "companies_resolve", {"query": "APLE.NEW"})
    assert [(c["cik"], c["current_name"]) for c in res["candidates"]] == [(APPLE, "Apple Inc.")]


def test_sources_built_before_a_refusal_are_closed(tmp_path, monkeypatch):
    import myopenfund_mcp.companies.store as store_mod
    from myopenfund_mcp.config import ConfigError

    made = []

    class Recording(store_mod.CompaniesStore):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            made.append(self)
            self.closed = False

        def close(self):
            self.closed = True
            super().close()

    monkeypatch.setattr(store_mod, "CompaniesStore", Recording)
    with pytest.raises(ConfigError):  # the store is built, then the live source's mode check refuses
        build_server(Settings(companies_catalog="x", companies_data_root=str(tmp_path), companies_source="sec"))
    assert made and made[0].closed


async def test_shutdown_closes_the_live_source_before_the_store(tmp_path, monkeypatch):
    import myopenfund_mcp.companies.live as live_mod
    import myopenfund_mcp.companies.store as store_mod

    order = []

    class Store(store_mod.CompaniesStore):
        def close(self):
            order.append("store")
            super().close()

    class Live(live_mod.LiveSource):
        def close(self):
            order.append("live")
            super().close()

    monkeypatch.setattr(store_mod, "CompaniesStore", Store)
    monkeypatch.setattr(live_mod, "LiveSource", Live)
    server = build_server(Settings(companies_catalog="x", companies_data_root=str(tmp_path), sec_contact=SENTINEL,
                                   cache_dir=str(tmp_path / "c")))
    async with Client(server):
        pass
    assert order == ["live", "store"]


async def test_a_slow_failing_sec_leaves_store_companies_answered_unchecked():
    """Three store companies, SEC failing after 0.8 s, 1 s + 1 s budgets: store rows, never [timeout]."""
    from company_corpus.live.sec import SecUnavailable
    from source_fakes import APPLE, APPLE_REFS, JPM, MSFT, FakeLive, FakeStore

    store = FakeStore(ciks=(APPLE, MSFT, JPM))
    for c in (MSFT, JPM):
        store.known[c] = list(store.known[APPLE])
        store.positions[c] = set(store.positions[APPLE])
    live = FakeLive(refs={c: list(APPLE_REFS) for c in (APPLE, MSFT, JPM)})

    def failing(cik, **kw):
        time.sleep(0.8)
        raise SecUnavailable("x")

    live.filings = failing
    for tool in ("companies_facts", "companies_fundamentals"):
        res = await _routed_call(store, live, tool, {"companies": [APPLE, MSFT, JPM]},
                                 companies_query_timeout_s=1, sec_call_budget_s=1)
        assert {(r["cik"], r["source"], r["reason"]) for r in res["rows"]} == {
            (c, "store", "freshness_unchecked") for c in (APPLE, MSFT, JPM)}


# --- filings ------------------------------------------------------------------------------------

def _filing(cik, accn, form, report, filed, accepted):
    from company_corpus.live.filings import FilingRef

    return FilingRef(cik=cik, accession=accn, form=form, report_date=report, filed=filed, accepted=accepted,
                     primary_document=None, url=f"https://www.sec.gov/Archives/edgar/data/789019/{accn}",
                     doc_id=f"doc-{accn}")


def _msft_refs():
    import datetime as dt

    from source_fakes import MSFT

    ny = dt.timezone(dt.timedelta(hours=-4))
    d = dt.date
    return {MSFT: [
        _filing(MSFT, "m-10q-24", "10-Q", d(2024, 9, 30), d(2024, 10, 30), dt.datetime(2024, 10, 30, 16, 5, tzinfo=ny)),
        _filing(MSFT, "m-10k-24a", "10-K/A", d(2024, 6, 30), d(2024, 8, 15), dt.datetime(2024, 8, 15, 9, 0, tzinfo=ny)),
        _filing(MSFT, "m-10k-24", "10-K", d(2024, 6, 30), d(2024, 7, 30), dt.datetime(2024, 7, 30, 16, 6, tzinfo=ny)),
        _filing(MSFT, "m-10k-23", "10-K", d(2023, 6, 30), d(2023, 7, 27), dt.datetime(2023, 7, 27, 16, 0, tzinfo=ny)),
        _filing(MSFT, "m-10k-22", "10-K", d(2022, 6, 30), d(2022, 7, 28), dt.datetime(2022, 7, 28, 16, 0, tzinfo=ny)),
        _filing(MSFT, "m-10k-21", "10-K", d(2021, 6, 30), d(2021, 7, 29), dt.datetime(2021, 7, 29, 16, 0, tzinfo=ny)),
    ]}


async def test_filings_microsoft_10k_from_2022_with_amendment_in_utc():
    from source_fakes import MSFT, FakeLive, FakeStore

    res = await _routed_call(FakeStore(), FakeLive(refs=_msft_refs()), "companies_filings",
                             {"companies": ["MSFT"], "forms": ["10-K"], "period_from": "2022-01-01"})
    assert res["total"] == res["returned"] == 4
    assert [r["accession"] for r in res["rows"]] == ["m-10k-24a", "m-10k-24", "m-10k-23", "m-10k-22"]
    assert [r["form"] for r in res["rows"]] == ["10-K/A", "10-K", "10-K", "10-K"]  # amendments included
    first = res["rows"][0]
    assert first["accepted_utc"] == "2024-08-15T13:00:00+00:00"
    assert set(first) == {"cik", "name", "form", "accession", "report_date", "filed", "accepted_utc", "url",
                          "doc_id", "source", "reason", "accepted_is_fallback", "sec_fetched_at"}
    assert (first["cik"], first["name"], first["report_date"], first["filed"]) == (
        MSFT, "MICROSOFT CORP", "2024-06-30", "2024-08-15")
    assert (first["source"], first["reason"]) == ("sec_live", "not_in_store")
    assert all(r["accepted_utc"].endswith("+00:00") for r in res["rows"])


async def test_filings_cursor_pagination():
    from source_fakes import FakeLive, FakeStore

    store, live = FakeStore(), FakeLive(refs=_msft_refs())
    async with _routed(store, live) as c:
        one = (await c.call_tool("companies_filings", {"companies": ["MSFT"], "limit": 4})).data
        two = (await c.call_tool("companies_filings", {"companies": ["MSFT"], "limit": 4,
                                                       "cursor": one["next_cursor"]})).data
    assert one["returned"] == 4 and one["next_cursor"] and one["total"] == 6
    assert two["returned"] == 2 and two["next_cursor"] is None
    assert [r["accession"] for r in one["rows"] + two["rows"]] == [
        "m-10q-24", "m-10k-24a", "m-10k-24", "m-10k-23", "m-10k-22", "m-10k-21"]


async def test_filings_period_window_follows_report_date():
    from source_fakes import FakeLive, FakeStore

    res = await _routed_call(FakeStore(), FakeLive(refs=_msft_refs()), "companies_filings",
                             {"companies": ["MSFT"], "forms": ["10-K"], "period_from": "2022-01-01",
                              "period_to": "2023-12-31"})
    assert [r["accession"] for r in res["rows"]] == ["m-10k-23", "m-10k-22"]


async def test_filings_arguments_are_checked_before_any_source():
    from source_fakes import FakeLive, FakeStore

    store, live = FakeStore(), FakeLive(refs=_msft_refs())
    for args, code in (({"companies": ["MSFT"], "period_from": "2024-01-01", "period_to": "2023-01-01"},
                        "invalid_argument"),
                       ({"companies": ["MSFT"], "forms": [" "]}, "invalid_argument"),
                       ({"companies": ["MSFT"], "cursor": "garbage"}, "invalid_argument"),
                       ({"companies": ["MSFT"] * 1000}, "too_many_companies")):
        msg = await _routed_error(store, live, "companies_filings", args, companies_max_companies=5)
        assert msg.startswith(f"[{code}]"), msg
    assert store.calls == [] and live.calls == []


async def test_filings_unknown_company_is_coded():
    from source_fakes import FakeLive, FakeStore

    msg = await _routed_error(FakeStore(), FakeLive(), "companies_filings", {"companies": ["ZZZZ"]})
    assert msg.startswith("[unknown_company]")


async def test_filings_from_the_real_store_route_store_with_utc_acceptance(tmp_path):
    from companies_fixture import AAPL_8K_2025, AAPL_10K_2024

    cfg = seed(tmp_path, filings=True)
    s = CompaniesStore(str(cfg.data_root), cfg.catalog)
    try:
        res = await _call(s, "companies_filings", {"companies": ["AAPL"],
                                                 "forms": ["10-K", "8-K"]})
        k = await _call(s, "companies_filings", {"companies": ["AAPL"], "forms": ["10-K"],
                                                  "period_to": "2024-12-31"})
    finally:
        s.close()
    assert [r["accession"] for r in res["rows"]] == [AAPL_8K_2025, AAPL_10K_2025, AAPL_10K_2024]
    top = res["rows"][0]
    assert top["accepted_utc"] == "2025-11-03T21:00:00+00:00" and top["filed"] == "2025-11-03"
    assert top["source"] == "store"
    assert top["url"] == "https://www.sec.gov/Archives/edgar/data/320193/000032019325000090"
    assert top["doc_id"] and top["name"] == "Apple Inc."
    assert [r["accession"] for r in k["rows"]] == [AAPL_10K_2024]


async def test_filings_store_without_filings_dataset_is_read_live():
    from source_fakes import APPLE, FakeLive, FakeStore

    live = FakeLive(refs={APPLE: [_filing(APPLE, "a-1", "10-K", None, None, None)]})
    res = await _routed_call(FakeStore(filings=None), live, "companies_filings", {"companies": [APPLE]},
                             companies_source="auto")
    row = res["rows"][0]
    assert (row["source"], row["accession"], row["accepted_utc"]) == ("sec_live", "a-1", None)
    assert row["reason"] == "store_no_filings"


async def test_filings_description_states_the_event_date():
    from source_fakes import FakeLive, FakeStore

    async with _routed(FakeStore(), FakeLive()) as c:
        tool = {t.name: t for t in await c.list_tools()}["companies_filings"]
    for text in ("accepted_utc", "became public on EDGAR", "event date for share-price studies",
                 '"10-K/A"', "companies_resolve", "accepted_is_fallback", "forms_not_covered"):
        assert text in tool.description


def _apple_refs(accepted=None):
    import datetime as dt

    from source_fakes import APPLE, K24

    return {APPLE: [_filing(APPLE, K24, "DEF 14A", None, dt.date(2024, 11, 1),
                            accepted or dt.datetime(2024, 11, 1, 20, tzinfo=dt.UTC))]}


async def test_filings_store_mode_without_a_filings_dataset_is_a_coded_error(tmp_path):
    cfg = seed(tmp_path)
    s = CompaniesStore(str(cfg.data_root), cfg.catalog)
    try:
        async with _client(s, companies_source="store") as c:
            with pytest.raises(ToolError, match=r"^\[unknown_dataset\] the store publishes no filings"):
                await c.call_tool("companies_filings", {"companies": ["AAPL"]})
    finally:
        s.close()


@pytest.mark.parametrize("forms", [["4"], ["DEF 14A"], None, ["10-K", "4"]])
async def test_filings_auto_goes_live_for_forms_the_store_does_not_hold(forms):
    from source_fakes import APPLE, FakeLive, FakeStore

    store, live = FakeStore(), FakeLive(refs=_apple_refs())
    store.filing_refs = {APPLE: []}
    args = {"companies": [APPLE]} | ({"forms": forms} if forms else {})
    res = await _routed_call(store, live, "companies_filings", args)
    row = res["rows"][0] if forms in (None, ["DEF 14A"]) else None
    assert "filings" not in [c.split(":")[0] for c in store.calls] and "forms_not_covered" not in res
    if row:
        assert (row["source"], row["reason"]) == ("sec_live", "store_forms_not_covered")


async def test_filings_auto_serves_covered_forms_from_the_store():
    from source_fakes import APPLE, K24, FakeLive, FakeStore

    store, live = FakeStore(), FakeLive(refs=_apple_refs())
    store.filing_refs = {APPLE: [_filing(APPLE, K24, "10-K/A", None, None, None)]}
    res = await _routed_call(store, live, "companies_filings", {"companies": [APPLE], "forms": ["10-K"]})
    assert [(r["source"], r["accession"]) for r in res["rows"]] == [("store", K24)]


async def test_filings_store_mode_lists_the_forms_it_cannot_answer(tmp_path):
    cfg = seed(tmp_path, filings=True)
    s = CompaniesStore(str(cfg.data_root), cfg.catalog)
    try:
        four = await _call(s, "companies_filings", {"companies": ["AAPL"], "forms": ["4"]},
                           companies_source="store")
        mixed = await _call(s, "companies_filings", {"companies": ["AAPL"], "forms": ["10-K", "def 14a"]},
                            companies_source="store")
        every = await _call(s, "companies_filings", {"companies": ["AAPL"]}, companies_source="store")
        ok = await _call(s, "companies_filings", {"companies": ["AAPL"], "forms": ["8-K"]},
                         companies_source="store")
    finally:
        s.close()
    assert four["rows"] == [] and four["forms_not_covered"] == ["4"] and four["all_forms_covered"] is False
    assert len(mixed["rows"]) == 2 and mixed["forms_not_covered"] == ["DEF 14A"]
    assert len(every["rows"]) == 3 and every["forms_not_covered"] == [] and every["all_forms_covered"] is False
    assert "10-K" in every["covered_forms"] and "8-K/A" in every["covered_forms"]
    assert len(ok["rows"]) == 1 and ok["forms_not_covered"] == [] and ok["all_forms_covered"] is True


async def test_filings_flag_the_end_of_day_fallback_on_both_sources():
    import datetime as dt

    from source_fakes import APPLE, K24, FakeLive, FakeStore

    from myopenfund_mcp.companies.store import fallback_acceptance

    day = dt.date(2024, 11, 1)
    end = fallback_acceptance(day)
    assert end == dt.datetime(2024, 11, 2, 3, 59, 59, tzinfo=dt.UTC)
    # live: no acceptance time from EDGAR -> the fallback, flagged; a real time is not
    live = FakeLive(refs={APPLE: [_filing(APPLE, K24, "10-K", None, day, None),
                                  _filing(APPLE, "a-2", "10-K", None, day, dt.datetime(2024, 11, 1, 20, tzinfo=dt.UTC))]})
    res = await _routed_call(FakeStore(ciks=()), live, "companies_filings", {"companies": [APPLE]})
    by = {r["accession"]: r for r in res["rows"]}
    assert (by[K24]["accepted_utc"], by[K24]["accepted_is_fallback"]) == ("2024-11-02T03:59:59+00:00", True)
    assert by["a-2"]["accepted_is_fallback"] is False
    # store: the same fallback instant is flagged, a published one is not
    store = FakeStore()
    store.filing_refs = {APPLE: [_filing(APPLE, K24, "10-K", None, day, end),
                                 _filing(APPLE, "a-2", "10-K", None, day, dt.datetime(2024, 11, 1, 20, tzinfo=dt.UTC))]}
    res = await _routed_call(store, FakeLive(), "companies_filings", {"companies": [APPLE], "forms": ["10-K"]})
    by = {r["accession"]: r for r in res["rows"]}
    assert [r["source"] for r in res["rows"]] == ["store", "store"]
    assert (by[K24]["accepted_is_fallback"], by["a-2"]["accepted_is_fallback"]) == (True, False)
    assert by[K24]["accepted_utc"] == "2024-11-02T03:59:59+00:00"


async def test_filings_auto_without_a_sec_contact_answers_the_covered_forms_and_reports_the_rest(tmp_path):
    cfg = seed(tmp_path, filings=True)
    s = CompaniesStore(str(cfg.data_root), cfg.catalog)
    try:  # auto, no live source: like store mode, never [sec_contact_missing]
        every = await _call(s, "companies_filings", {"companies": ["AAPL"]})
        four = await _call(s, "companies_filings", {"companies": ["AAPL"], "forms": ["4"]})
        tenk = await _call(s, "companies_filings", {"companies": ["AAPL"], "forms": ["10-K"]})
    finally:
        s.close()
    assert len(every["rows"]) == 3 and every["all_forms_covered"] is False and every["forms_not_covered"] == []
    assert "10-K" in every["covered_forms"] and all(isinstance(f, str) for f in every["covered_forms"])
    assert four["rows"] == [] and four["forms_not_covered"] == ["4"]
    assert len(tenk["rows"]) == 2 and tenk["all_forms_covered"] is True and tenk["forms_not_covered"] == []
    assert {r["source"] for r in every["rows"] + tenk["rows"]} == {"store"}


async def test_filings_live_fallback_is_capped_at_now():
    import datetime as dt

    from source_fakes import APPLE, K24, FakeLive, FakeStore

    today = dt.datetime.now(dt.UTC).astimezone(dt.timezone(dt.timedelta(hours=-5))).date()
    live = FakeLive(refs={APPLE: [_filing(APPLE, K24, "10-K", None, today, None)]})
    res = await _routed_call(FakeStore(ciks=()), live, "companies_filings", {"companies": [APPLE]})
    row = res["rows"][0]
    assert row["accepted_is_fallback"] is True
    assert dt.datetime.fromisoformat(row["accepted_utc"]) <= dt.datetime.now(dt.UTC)


async def test_fundamentals_tells_the_as_filed_quirks():
    """Amazon's TTM annual rows, total_debt at face value; YTD cash-flow filers get
    derived quarters, the filed year-to-date values stay in companies_facts."""
    from source_fakes import FakeLive

    async with _routed(None, FakeLive()) as c:
        tool = {t.name: t for t in await c.list_tools()}["companies_fundamentals"]
    freq = tool.inputSchema["properties"]["frequency"]
    text = str(freq) + tool.description
    assert "year-to-date" in text and "ytd9" in text and "companies_facts" in text
    assert "Q1 only" not in text and "for Q1" not in text
    assert "Q2 = 6M - Q1, Q3 = 9M - 6M, Q4 = FY - 9M" in tool.description
    assert "trailing" in tool.description and "face value" in tool.description
    # `derived` is defined for concept and metric rows, and the provenance of a derived row
    for words in ("derived input", "filing_ref", "period_accession", "period_published",
                  "computed:"):
        assert words in tool.description, words


# --- derived quarters (a year-to-date filer, a semiannual reporter) ------------------------------

@pytest.fixture
def ytd_store(tmp_path):
    cfg = seed_ytd(tmp_path)
    s = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield s
    s.close()


async def test_fundamentals_ytd_filer_quarter_by_quarter(ytd_store):
    """Alphabet's capex 2024, quarter by quarter; Q2-Q4 derived from the filed YTD values."""
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "concepts": ["capex"], "frequency": "quarterly"})
    got = [(r["period_end"], r["frequency"], r["value"], r["derived"]) for r in res["rows"]]
    m = 1_000_000
    assert got == [("2024-12-31", "quarterly", 14276 * m, "FY - 9M"),
                   ("2024-09-30", "quarterly", 13061 * m, "9M - 6M"),
                   ("2024-06-30", "quarterly", 13186 * m, "6M - Q1"),
                   ("2024-03-31", "quarterly", 12012 * m, None)]
    by_end = {r["period_end"]: r for r in res["rows"]}
    q1, q2, q3, q4 = (by_end[d] for d in ("2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31"))
    assert q1["location"] == "statement" and q1["original_tag"] == CAPEX and q1["filing_ref"] == GOOGL_Q1
    # filed: the period's first publication is its own filing
    assert (q1["period_accession"], q1["period_published"]) == (GOOGL_Q1, "2024-04-25")
    for q in (q2, q3, q4):
        assert q["location"] == "derived" and q["original_tag"] == "derived:" + CAPEX
    # filing_ref = the latest filing used (the 6M's 2025 re-filing); period_accession = the filing
    # that first published the period
    assert (q2["filing_ref"], q2["period_accession"], q2["period_published"]) == (
        GOOGL_Q2_2025, GOOGL_Q2, "2024-07-23")
    assert (q3["filing_ref"], q3["period_accession"], q3["period_published"]) == (
        GOOGL_Q2_2025, GOOGL_Q3, "2024-10-29")
    assert (q4["filing_ref"], q4["period_accession"], q4["period_published"]) == (
        GOOGL_10K, GOOGL_10K, "2025-02-04")
    assert q2["known_at"] == "2025-07-23T20:00:00+00:00"
    # the sentence to copy, from the row's own mark (none on the filed Q1)
    assert "derived_note" not in q1
    assert q2["derived_note"] == "derived (not filed): Q2 = 6-month YTD - Q1"
    assert q3["derived_note"] == "derived (not filed): Q3 = 9-month YTD - 6-month YTD"
    assert q4["derived_note"] == "derived (not filed): Q4 = FY2024 - 9-month YTD"
    assert (q4["display"], q1["display"]) == ("$14.3bn", "$12.0bn")
    # a derived row's filing_url follows its filing_ref (the latest filing used)
    assert q2["filing_url"].endswith("/" + GOOGL_Q2_2025.replace("-", ""))


async def test_fundamentals_derived_row_without_a_summary_has_no_period_provenance(ytd_store, monkeypatch):
    monkeypatch.setattr(ytd_store, "summaries", lambda *a, **kw: [])
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "concepts": ["capex"], "frequency": "quarterly"})
    derived = [r for r in res["rows"] if r["derived"]]
    assert len(derived) == 3
    assert all(r["period_published"] is None and r["period_accession"] is None for r in derived)


async def test_fundamentals_filed_quarter_wins_over_derivation(ytd_store):
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "concepts": ["revenue"], "frequency": "quarterly"})
    assert [(r["period_end"], r["value"], r["derived"]) for r in res["rows"]] == [
        ("2024-06-30", 84742 * 1_000_000, None), ("2024-03-31", 80539 * 1_000_000, None)]


async def test_fundamentals_hides_six_month_inputs_of_quarterly_filers(ytd_store):
    for args in ({"companies": [GOOGL]}, {"companies": [GOOGL], "metrics": "all"},
                 {"companies": [GOOGL], "frequency": "semiannual", "metrics": "all"}):
        res = await _call(ytd_store, "companies_fundamentals", args)
        assert "semiannual" not in {r["frequency"] for r in res["rows"]}, args
        assert "ytd9" not in {r["frequency"] for r in res["rows"]}, args
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [GOOGL], "frequency": "semiannual"})
    assert res["rows"] == []


async def test_fundamentals_derived_q2_hides_the_six_month_row(ytd_store):
    """A derived Q2 (6M - Q1) proves a filed Q1 that fiscal year: the 6-month row it comes from is a
    derivation input and leaves the output, even with no filed quarter ending at its date."""
    m = 1_000_000
    for args in ({"companies": [CAPXO]}, {"companies": [CAPXO], "metrics": "all"}):
        res = await _call(ytd_store, "companies_fundamentals", args)
        assert "semiannual" not in {r["frequency"] for r in res["rows"]}, args
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [CAPXO], "frequency": "semiannual"})
    assert res["rows"] == []
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [CAPXO], "concepts": ["capex"], "frequency": "quarterly"})
    assert [(r["period_end"], r["value"], r["derived"]) for r in res["rows"]] == [
        ("2024-12-31", 25 * m, "FY - 9M"), ("2024-09-30", 20 * m, "9M - 6M"),
        ("2024-06-30", 15 * m, "6M - Q1"), ("2024-03-31", 10 * m, None)]


async def test_fundamentals_semiannual_of_a_quarterly_filer_brings_no_balance_sheet(ytd_store):
    """frequency='semiannual' on a quarterly filer: its 6-month period ends are hidden, so the
    balance-sheet values dated there come with the quarters, not with a semiannual period."""
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [CAPXO], "frequency": "semiannual"})
    assert res["rows"] == []
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [CAPXO], "frequency": "quarterly"})
    assert ("2024-06-30", "instant", "assets") in {
        (r["period_end"], r["frequency"], r["key"]) for r in res["rows"]}


async def test_fundamentals_keeps_semiannual_reporters(ytd_store):
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [SEMI]})
    assert {(r["period_end"], r["frequency"], r["derived"]) for r in res["rows"]} == {
        ("2024-12-31", "annual", None), ("2024-06-30", "semiannual", None)}
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [SEMI], "frequency": "semiannual"})
    assert [(r["key"], r["value"]) for r in res["rows"]] == [("revenue", 500 * 1_000_000)]


async def test_metric_from_derived_quarter_marked(ytd_store):
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "metrics": "all", "frequency": "quarterly"})
    ci = {r["period_end"]: r for r in res["rows"] if r["key"] == "capex_intensity"}
    # Q2: filed revenue, derived capex -> the metric rests on a derived quarter
    assert ci["2024-06-30"]["derived"] == "derived input"
    assert abs(ci["2024-06-30"]["value"] - 100 * 13186 / 84742) < 1e-9
    assert ci["2024-03-31"]["derived"] is None  # filed inputs only
    assert ci["2024-06-30"]["derived_note"] == ("rests on a derived quarter (computed from year-to-date "
                                                "values, not filed)")
    assert "derived_note" not in ci["2024-03-31"]


async def test_metric_rows_carry_the_view_marks_unchanged(ytd_store, monkeypatch):
    """The view's metric rows pass through as they are: a TTM resting on a derived quarter keeps its
    mark (company-corpus 0.4.0 R3; the fixture's history is too short for a real TTM)."""
    from company_corpus.concepts import view

    real = view.fundamentals_rows

    def with_a_ttm(rows, summaries, **kw):
        out = real(rows, summaries, **kw)
        return out + [{"kind": "metric", "period_end": dt.date(2024, 12, 31), "frequency": "quarterly",
                       "key": "net_margin_ttm", "label": "Net margin (TTM)", "value": 16.0,
                       "unit": "%", "ttm": True, "sector_relevant": True, "derived": "derived input"}]

    monkeypatch.setattr(view, "fundamentals_rows", with_a_ttm)
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "metrics": ["net_margin_ttm"], "frequency": "quarterly"})
    (ttm,) = [r for r in res["rows"] if r["kind"] == "metric"]
    assert (ttm["ttm"], ttm["derived"], ttm["value"]) == (True, "derived input", 16.0)


async def test_companies_facts_unchanged(ytd_store):
    res = await _call(ytd_store, "companies_facts", {"companies": [GOOGL]})
    capex = sorted((r["frequency"], r["valid_date"]) for r in res["rows"] if r["original_tag"] == CAPEX)
    assert capex == [("annual", "2024-12-31"), ("quarterly", "2024-03-31"), ("semiannual", "2024-06-30"),
                     ("ytd9", "2024-09-30")]
    assert all("derived" not in r for r in res["rows"])


async def test_fundamentals_derived_quarters_do_not_hide_a_semiannual_reporters_rows(ytd_store):
    """SEMI9 files no quarters; its 9-month value makes company-corpus derive Q3 and Q4, yet its H1
    and H2 6-month rows stay (a derived Q3/Q4 hides no 6-month row)."""
    m = 1_000_000
    res = await _call(ytd_store, "companies_fundamentals", {"companies": [SEMI9]})
    got = {(r["period_end"], r["frequency"], r["value"], r["derived"]) for r in res["rows"]}
    assert ("2024-12-31", "semiannual", 600 * m, None) in got
    assert ("2024-06-30", "semiannual", 500 * m, None) in got
    assert ("2024-12-31", "annual", 1100 * m, None) in got
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [SEMI9], "frequency": "semiannual", "metrics": "all"})
    assert {(r["period_end"], r["value"]) for r in res["rows"] if r["kind"] == "concept"} == {
        ("2024-12-31", 600 * m), ("2024-06-30", 500 * m)}


def _spy(monkeypatch, obj, name):
    calls, real = [], getattr(obj, name)

    def spy(*a, **kw):
        calls.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(obj, name, spy)
    return calls


async def test_fundamentals_summaries_once_per_company(ytd_store, monkeypatch):
    """Every concept row takes its period's publication from the summaries (company-corpus 0.4.0
    R4), so they are computed once per company and call, filed rows included."""
    summaries = _spy(monkeypatch, ytd_store, "summaries")
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "concepts": ["revenue"], "frequency": "quarterly"})
    assert len(summaries) == 1
    assert all(r["derived"] is None and r["period_accession"] for r in res["rows"])  # filed quarters
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "concepts": ["capex"], "frequency": "quarterly"})
    assert len(summaries) == 2
    assert {r["period_accession"] for r in res["rows"] if r["derived"]} == {GOOGL_Q2, GOOGL_Q3, GOOGL_10K}
    # annual only: the filed fiscal year, no derived quarter, and still one computation for the call
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "concepts": ["capex"], "frequency": "annual"})
    assert len(summaries) == 3
    assert [(r["period_end"], r["frequency"], r["derived"], r["period_accession"], r["period_published"])
            for r in res["rows"]] == [("2024-12-31", "annual", None, GOOGL_10K, "2025-02-04")]


async def test_fundamentals_derived_quarter_point_in_time(ytd_store):
    """Point in time: the derived Q3 exists from the Q3 10-Q's filing (2024-10-29T20:00Z) on."""
    args = {"companies": [GOOGL], "concepts": ["capex"], "frequency": "quarterly"}
    before = await _call(ytd_store, "companies_fundamentals", {**args, "as_of": "2024-10-29T19:59:59Z"})
    assert [r["period_end"] for r in before["rows"]] == ["2024-06-30", "2024-03-31"]
    after = await _call(ytd_store, "companies_fundamentals", {**args, "as_of": "2024-10-29T20:00:00Z"})
    q3 = {r["period_end"]: r for r in after["rows"]}["2024-09-30"]
    assert (q3["value"], q3["derived"], q3["period_accession"]) == (13061 * 1_000_000, "9M - 6M", GOOGL_Q3)
    assert q3["filing_ref"] == GOOGL_Q3  # the 2025 re-filing of the 6M is not public yet


async def test_fundamentals_pages_with_derived_rows_equal_the_full_page(ytd_store):
    args = {"companies": [GOOGL], "metrics": "all"}
    full = await _call(ytd_store, "companies_fundamentals", {**args, "limit": 200})
    assert full["next_cursor"] is None and any(r["derived"] for r in full["rows"])
    rows, cursor = [], None
    while True:
        res = await _call(ytd_store, "companies_fundamentals", {
            **args, "limit": 3, **({"cursor": cursor} if cursor else {})})
        rows += res["rows"]
        assert res["total"] == full["total"]
        cursor = res["next_cursor"]
        if cursor is None:
            break
    assert rows == full["rows"]


# --- explained gap rows (company-corpus 0.5.0) -----------------------------------------------------

def _gap_view(monkeypatch, extra):
    """The real view plus hand-built gap rows (the fixture has no genuinely ambiguous quarter)."""
    from company_corpus.concepts import view

    real = view.fundamentals_rows
    monkeypatch.setattr(view, "fundamentals_rows", lambda rows, summaries, **kw: real(rows, summaries, **kw) + extra)


def _concept_gap():
    leg = {"frequency": "quarterly", "period_start": dt.date(2024, 4, 1), "valid_date": dt.date(2024, 6, 30),
           "value": 40.0, "original_tag": REV, "filing_ref": "0000000000-24-000001",
           "source_doc_id": "doc-1", "known_at": dt.datetime(2024, 8, 1, 20, tzinfo=dt.UTC)}
    return {"kind": "concept", "concept": "capex", "valid_date": dt.date(2024, 9, 30), "frequency": "quarterly",
            "value": None, "unit": "USD", "original_tag": None, "filing_ref": "0000000000-24-000002",
            "source_doc_id": "doc-2", "known_at": dt.datetime(2024, 11, 1, 20, tzinfo=dt.UTC),
            "location": "derived", "conflict": False, "derived": "ambiguous", "period_start": None,
            "on_statement": True, "review_status": None, "dictionary_version": "2.1.0",
            "period_published": None, "period_accession": None,
            "candidates": [{"value": 10.0, "formula": "9M - 6M", "period_start": dt.date(2024, 7, 1),
                            "inputs": [leg, leg]}]}


def _metric_gap():
    return {"kind": "metric", "period_end": dt.date(2024, 9, 30), "frequency": "quarterly",
            "key": "capex_intensity", "label": "Capex intensity", "value": None, "unit": "%", "ttm": False,
            "sector_relevant": True, "derived": "ambiguous input",
            "ambiguous_inputs": [{"concept": "capex", "period_end": dt.date(2024, 9, 30)}]}


async def test_fundamentals_concept_gap_row_passes_through(ytd_store, monkeypatch):
    _gap_view(monkeypatch, [_concept_gap()])
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "concepts": ["capex"], "frequency": "quarterly"})
    (gap,) = [r for r in res["rows"] if r["derived"] == "ambiguous"]
    assert gap["value"] is None and gap["kind"] == "concept" and gap["original_tag"] is None
    (cand,) = gap["candidates"]
    assert (cand["value"], cand["formula"], cand["period_start"]) == (10.0, "9M - 6M", "2024-07-01")
    assert cand["inputs"][0]["known_at"] == "2024-08-01T20:00:00+00:00"
    assert gap["known_at"] == "2024-11-01T20:00:00+00:00"
    assert gap["display"] is None and gap["filing_url"].endswith("/000000000024000002")
    assert gap["derived_note"] == ("disputed, no value: 1 candidate ($10 = 9M - 6M with the quarter to 2024-06-30 from "
                                  "0000000000-24-000001); none is confirmed by the filings: give each; see candidates")


async def test_fundamentals_metric_gap_row_passes_through(ytd_store, monkeypatch):
    _gap_view(monkeypatch, [_metric_gap()])
    args = {"companies": [GOOGL], "frequency": "quarterly"}
    res = await _call(ytd_store, "companies_fundamentals", {**args, "metrics": ["capex_intensity"]})
    (gap,) = [r for r in res["rows"] if r["derived"] == "ambiguous input"]
    assert gap["value"] is None
    assert gap["ambiguous_inputs"] == [{"concept": "capex", "period_end": "2024-09-30"}]
    assert gap["display"] is None
    assert gap["derived_note"] == "no value: rests on a disputed quarter (capex 2024-09-30); see ambiguous_inputs"
    res = await _call(ytd_store, "companies_fundamentals", args)  # metrics not requested
    assert not [r for r in res["rows"] if r["kind"] == "metric"]


async def test_metric_gap_row_kept_when_concept_filter_excludes_its_input(ytd_store, monkeypatch):
    _gap_view(monkeypatch, [_metric_gap()])
    res = await _call(ytd_store, "companies_fundamentals", {
        "companies": [GOOGL], "concepts": ["revenue"], "metrics": ["capex_intensity"], "frequency": "quarterly"})
    assert {r["key"] for r in res["rows"] if r["kind"] == "concept"} == {"revenue"}
    (gap,) = [r for r in res["rows"] if r["derived"] == "ambiguous input"]
    assert gap["ambiguous_inputs"][0]["concept"] == "capex"


@pytest.mark.parametrize("tool", ["companies_facts", "companies_fundamentals"])
async def test_a_bare_number_as_of_is_refused_not_read_as_1970(store, tool):
    """A compact date ("20250607") or a year ("2025") would be read as seconds since 1970."""
    async with _client(store) as c:
        for bad in ("20250607", "2025", 1749254400):
            with pytest.raises(ToolError, match="not a number"):
                await c.call_tool(tool, {"companies": ["AAPL"], "as_of": bad})
