"""The `market_etfs` tool: which ETFs the packaged catalogue holds, found in ordinary words, and where
market_prices would read each one. The search and the dates are market-data's; nothing is computed here."""
import datetime as dt
import json

import anyio
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

pytest.importorskip("market_data", reason="the [market] extra is not installed")

import market_data
from market_data.etf_catalog import catalog_info, load_catalog
from market_fixture import DAYS, I1, I2, seed_market

from myopenfund_mcp.companies.store import CompaniesStore
from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import build_server

pytestmark = pytest.mark.anyio

KEY = "synthetic-key-never-shown"
FIRST, LAST = DAYS[0].isoformat(), DAYS[-1].isoformat()


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch):
    for var in ("TIINGO_API_KEY", "MASSIVE_API_KEY", "MOF_MARKET_ADAPTERS"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def etf_store(tmp_path):
    """TLT is held (the fixture's `my_broker` series of I2, named TLT); VGLT is not."""
    cfg = seed_market(tmp_path, etf_alias="TLT", alias_of=I2)
    store = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield store
    store.close()


class _BrokenStore:
    def __init__(self, exc=None, wait=0.0):
        self.exc, self.wait = exc, wait

    def call(self, fn):
        import time

        time.sleep(self.wait)
        raise self.exc or RuntimeError("postgresql://user:secret@host/db is down")


async def _call(settings=None, store=None, **args):
    async with Client(build_server(settings or Settings(), companies_store=store)) as c:
        return (await c.call_tool("market_etfs", args)).data


async def test_the_tool_is_short_and_says_it_reads_nothing_outside():
    server = build_server(Settings())
    assert "market_etfs" in server.instructions
    async with Client(server) as c:
        tool = {t.name: t for t in await c.list_tools()}["market_etfs"]
        info = (await c.call_tool("server_info", {})).data
    assert set(tool.input_schema["properties"]) == {"query", "asset_class"}
    assert tool.input_schema.get("required", []) == []
    assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is False
    assert len(tool.description) <= 700
    assert info["toolsets"]["market"] == "enabled"


async def test_without_an_argument_the_whole_list_in_short():
    out = await _call()
    listed = [t for groups in out["available"].values() for g in groups for t in g["tickers"]]
    assert sorted(listed) == sorted(e.ticker for e in load_catalog())
    assert out["returned"] == 120 and "etfs" not in out
    assert {"exposure": "Gold", "tickers": ["GLD", "IAU"]} in out["available"]["commodity"]
    assert len(json.dumps(out)) < 10_000


async def test_every_answer_states_its_source_its_date_and_its_bias():
    info = catalog_info()
    for args in ({}, {"query": "gold"}, {"query": "bitcoin"}):
        out = await _call(**args)
        assert out["source"] == f"myopenfund-market-data {market_data.__version__}, catalogue mof_etf_v1"
        assert out["chosen_on"] == info.chosen_on.isoformat()
        assert out["selection_note"] == info.selection_note


async def test_a_question_in_words_without_a_store():
    out = await _call(query="long US Treasuries")
    assert [e["ticker"] for e in out["etfs"]] == ["TLT", "VGLT"] and out["returned"] == 2
    assert out["etfs"][0] == {
        "ticker": "TLT", "exposure": "US Treasury bonds, 20 years and more", "asset_class": "fixed_income",
        "region": "us", "issuer": "iShares", "index": "ICE US Treasury 20+ Year",
        "legal_form": "open_end_fund", "futures_based": False,
        "prices": {"from": "live", "source_code": "tiingo", "first_session": None},
    }
    assert out["live_key_configured"] is False and "available" not in out and "store_error" not in out
    assert "not the ETF's launch" in out["dates_note"]


async def test_a_configured_key_is_said_never_shown(monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", KEY)
    out = await _call(query="gold")
    assert out["live_key_configured"] is True and KEY not in json.dumps(out)


async def test_an_index_not_verified_is_null():
    out = await _call(query="oil", asset_class="commodity")
    assert [(e["ticker"], e["index"], e["futures_based"]) for e in out["etfs"]] == [("USO", None, True)]
    assert "not verified" in out["index_note"]


async def test_no_match_gives_no_etf_and_the_short_list():
    out = await _call(query="bitcoin")
    assert out["etfs"] == [] and out["returned"] == 0 and len(out["available"]) == 6
    one = await _call(query="gold", asset_class="currency")
    assert one["etfs"] == [] and list(one["available"]) == ["currency"]


async def test_a_class_alone_lists_its_etfs():
    out = await _call(asset_class="currency")
    assert out["returned"] == len(out["etfs"]) == 7


@pytest.mark.parametrize("args", [{"query": "which ETFs"}, {"query": " "}, {"query": "x" * 101},
                                  {"asset_class": "crypto"}])
async def test_a_query_that_says_nothing_is_refused(args):
    with pytest.raises(ToolError):
        await _call(**args)


async def test_the_store_says_which_source_and_since_when(etf_store):
    held, other = (await _call(store=etf_store, query="long US Treasuries"))["etfs"]
    assert held["prices"] == {"from": "store", "spans": [
        {"source_code": "my_broker", "first_session": FIRST, "last_session": LAST}]}
    assert other["prices"] == {"from": "live", "source_code": "tiingo", "first_session": None}


async def test_store_mode_never_promises_a_live_price(etf_store):
    out = await _call(Settings(market_source="store"), etf_store, query="long US Treasuries")
    assert [e["prices"]["from"] for e in out["etfs"]] == ["store", None]
    assert "live_key_configured" not in out


async def test_live_mode_never_reads_the_store():
    out = await _call(Settings(market_source="live"), _BrokenStore(), query="gold")
    assert {e["prices"]["from"] for e in out["etfs"]} == {"live"} and "store_error" not in out


@pytest.mark.parametrize(("mode", "source"), [("auto", "live"), ("store", None)])
async def test_a_failing_store_still_lists_the_etfs(mode, source):
    out = await _call(Settings(market_source=mode), _BrokenStore(), query="gold")
    assert out["store_error"] == "backend_unavailable" and out["returned"] == 2
    assert {e["prices"]["from"] for e in out["etfs"]} == {source}
    assert "secret" not in json.dumps(out)


async def test_a_slow_store_does_not_hold_the_answer():
    settings = Settings(companies_query_timeout_s=1)
    with anyio.fail_after(20):
        out = await _call(settings, _BrokenStore(wait=3), query="gold")
    assert out["store_error"] == "timeout" and out["returned"] == 2


async def test_the_short_list_never_reads_the_store():
    assert "store_error" not in await _call(store=_BrokenStore())


async def test_the_exposure_words_and_the_dates_are_the_librarys(monkeypatch, etf_store):
    """The tool relays market-data's rows as they are: a changed library answer changes the tool's."""
    from market_data import api

    real = api.price_spans

    def shifted(*args, **kw):
        t = real(*args, **kw)
        i = t.column_names.index("first_session")
        import pyarrow as pa
        return t.set_column(i, t.schema.field(i), pa.array([dt.date(1999, 1, 4)] * t.num_rows, pa.date32()))

    monkeypatch.setattr(api, "price_spans", shifted)
    out = await _call(store=etf_store, query="20 year treasury")
    assert out["etfs"][0]["prices"]["spans"][0]["first_session"] == "1999-01-04"


async def test_a_source_whose_series_disagree_has_no_dates_and_says_why(tmp_path):
    cfg = seed_market(tmp_path, conflict=True, etf_alias="TLT", alias_of=I1)
    store = CompaniesStore(str(cfg.data_root), cfg.catalog)
    try:
        out = await _call(store=store, query="20 year treasury")
    finally:
        store.close()
    assert out["etfs"][0]["prices"] == {"from": "store", "spans": [
        {"source_code": "tiingo", "first_session": None, "last_session": None}]}
    assert "disagree" in out["dates_note"]
