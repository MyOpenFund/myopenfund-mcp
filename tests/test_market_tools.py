"""The `market_prices` tool: one code path (market-data's `prices`). One owner per install: every stored row
is readable by every client, whatever its source's licence (described in the store's `sources`, never
enforced); the user's own file sources are served like any other. Synthetic store and fake live source:
tests/market_fixture.py.
"""
import datetime as dt
import json
import sys
import threading
import time
from zoneinfo import ZoneInfo

import anyio
import anyio.lowlevel
import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from http_server import free_port, serve

market_data = pytest.importorskip("market_data", reason="the [market] extra is not installed")

from market_fixture import (
    CIK1,
    CORRECTED_CLOSE,
    DAYS,
    END,
    FIGI1,
    I1,
    I2,
    KEY,
    LATE,
    MASSIVE_CLOSES,
    NOW,
    OTHER_FILE_CLOSES,
    OTHER_FILE_SOURCE,
    START,
    USER_LABEL,
    USER_SOURCE,
    USER_TOKEN,
    fake_tiingo,
    seed_market,
)

from myopenfund_mcp.auth import hash_token
from myopenfund_mcp.companies.store import CompaniesStore
from myopenfund_mcp.config import ConfigError, Settings
from myopenfund_mcp.server import build_server

pytestmark = pytest.mark.anyio

RANGE = {"start": START.isoformat(), "end": END.isoformat()}
NOTEBOOK_TOKEN = "t-notebook-" + "n" * 40
AGENTS_TOKEN = "t-agents-" + "a" * 40
#: the instrument_id market-data gives a live series (its in-memory identity), before the symbol
LIVE = "live:tiingo:"
RAW_STORE_KEYS = {"instrument_id", "session_date", "close", "volume", "currency", "source_code", "source"}


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch, tmp_path):
    # Never a real key or quota file from the developer's environment.
    monkeypatch.setenv("MOF_MARKET_STATE_DIR", str(tmp_path / "quota"))  # market-data's quota files
    for var in ("TIINGO_API_KEY", "MASSIVE_API_KEY", "MOF_MARKET_ADAPTERS"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def market_store(tmp_path):
    cfg = seed_market(tmp_path)
    store = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield store
    store.close()


def _factory(requests: list | None = None):
    def make(code: str, budget=None):
        assert code == "tiingo", code
        return fake_tiingo(requests)
    return make


def _client(settings=None, *, store=None, requests=None, adapter=True):
    return Client(build_server(settings or Settings(), companies_store=store,
                               market_adapter=_factory(requests) if adapter else None))


async def _call(client, **args):
    return (await client.call_tool("market_prices", {**RANGE, **args})).data


# --- listing ----------------------------------------------------------------------------------------
async def test_tool_is_listed_without_a_key_argument():
    async with _client() as c:
        tools = {t.name: t for t in await c.list_tools()}
        info = (await c.call_tool("server_info", {})).data
    tool = tools["market_prices"]
    assert tool.annotations.read_only_hint is True
    assert set(tool.input_schema["properties"]) == {"instruments", "start", "end", "source", "adjust", "mode",
                                                    "as_of"}
    assert "as_of" not in tool.input_schema.get("required", [])
    # the description stays short: every client sends it with the tool list
    assert len(tool.description) <= 600
    assert len(tool.input_schema["properties"]["as_of"]["description"]) <= 300
    assert info["toolsets"]["market"] == "enabled"


async def test_without_the_market_extra_the_server_starts_without_the_tool(monkeypatch):
    monkeypatch.delitem(sys.modules, "myopenfund_mcp.market.tools", raising=False)
    monkeypatch.setitem(sys.modules, "market_data", None)  # import market_data -> ModuleNotFoundError
    monkeypatch.setitem(sys.modules, "market_data.api", None)
    async with Client(build_server(Settings())) as c:
        names = {t.name for t in await c.list_tools()}
        info = (await c.call_tool("server_info", {})).data
    assert "market_prices" not in names
    assert info["toolsets"]["market"] == "not installed"

    # A mode asked for explicitly without the extra is a deployment mistake: refuse to start.
    with pytest.raises(ConfigError, match=r"MOF_MARKET_SOURCE is set to live but the \[market\] extra"):
        build_server(Settings(market_source="live"))


# --- live fetches over stdio: the caller's own key, no gate -----------------------------------------
async def test_live_fetch_uses_caller_key_no_gate():
    requests: list = []
    async with _client(requests=requests) as c:
        out = await _call(c, instruments=["AAA", "BBB"])
        live = await _call(c, instruments=["AAA"], mode="live")
    assert len(requests) == 3  # the caller's own key: every request is sent
    assert all(r.headers["Authorization"] == f"Token {KEY}" for r in requests)
    assert out["returned"] == 10 and out["mode"] == "auto"
    assert {(r["source"], r["reason"], r["source_code"]) for r in out["rows"]} == {("live", "no_store", "tiingo")}
    assert {r["input"] for r in out["rows"]} == {"AAA", "BBB"}
    assert out["inputs"] == [{"input": "AAA", "instrument_id": f"{LIVE}AAA", "source": "live", "reason": "no_store", "as_known": "now"},
                             {"input": "BBB", "instrument_id": f"{LIVE}BBB", "source": "live", "reason": "no_store", "as_known": "now"}]
    assert all("reason" not in r and r["source"] == "live" for r in live["rows"])  # mode live: no fallback


async def test_live_key_comes_from_the_environment_and_is_never_echoed(monkeypatch):
    async with _client(adapter=False) as c:
        with pytest.raises(ToolError, match=r"^\[market_key_missing\].*TIINGO_API_KEY"):
            await _call(c, instruments=["AAA"], mode="live")
        with pytest.raises(ToolError, match=r"^\[market_key_missing\].*MASSIVE_API_KEY"):
            await _call(c, instruments=["AAA"], mode="live", source="massive")


async def test_live_unknown_symbol_and_cik_are_unknown_instruments():
    async with _client() as c:
        with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\].*ZZZ"):
            await _call(c, instruments=["AAA", "ZZZ"], mode="live")
        with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\].*CIK"):
            await _call(c, instruments=[CIK1], mode="live")


async def test_live_total_return_rows_carry_their_provider():
    async with _client() as c:
        out = await _call(c, instruments=["AAA"], mode="live", adjust="total_return")
    assert out["returned"] == 5 and out["rows"][0]["tr_index"] == 1.0
    assert {r["source_code"] for r in out["rows"]} == {"tiingo"}


# --- stored rows: every row of the owner's store is readable ---------------------------------------
async def test_stdio_reads_every_stored_row(market_store):
    async with _client(store=market_store) as c:
        stored = await _call(c, instruments=["AAA"], mode="store")
        one = await _call(c, instruments=["AAA"], mode="store", source="tiingo")
        auto = await _call(c, instruments=["AAA", "BBB"])
    assert stored["returned"] == 5 and stored["inputs"] == [{"input": "AAA", "instrument_id": I1, "source": "store", "as_known": "now"}]
    assert {(r["instrument_id"], r["source"], r["source_code"]) for r in stored["rows"]} == {(I1, "store", "tiingo")}
    assert one["rows"] == stored["rows"]
    # auto: AAA from the store, BBB (nothing in the store names it) live
    assert auto["inputs"] == [{"input": "AAA", "instrument_id": I1, "source": "store", "as_known": "now"},
                              {"input": "BBB", "instrument_id": f"{LIVE}BBB", "source": "live", "reason": "not_in_store", "as_known": "now"}]
    assert {r["close"] for r in auto["rows"] if r["source"] == "store"} == {100.0, 101.0, 102.0, 103.0, 104.0}


async def test_market_prices_serves_a_user_source(market_store):
    """The user's own file source (``my_broker``, declared in the store with origin file) is served like any
    other source, keyed by instrument_id: its label and token stay out of the rows."""
    async with _client(store=market_store) as c:
        out = await _call(c, instruments=[USER_LABEL], mode="store")
        one = await _call(c, instruments=[USER_LABEL], mode="store", source=USER_SOURCE)
        auto = await _call(c, instruments=[USER_LABEL])
    assert out["returned"] == 5 and {r["instrument_id"] for r in out["rows"]} == {I2}
    assert {r["source_code"] for r in out["rows"]} == {USER_SOURCE}
    assert [r["close"] for r in out["rows"]] == [20.0, 21.0, 22.0, 23.0, 24.0]
    assert one["rows"] == out["rows"] and auto["inputs"] == [{"input": USER_LABEL, "instrument_id": I2, "source": "store", "as_known": "now"}]
    rows = json.dumps(out["rows"])
    assert USER_LABEL not in rows and USER_TOKEN not in rows


async def test_store_mode_never_goes_live(market_store):
    requests: list = []
    async with _client(store=market_store, requests=requests) as c:
        with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\].*BBB"):
            await _call(c, instruments=["BBB"], mode="store")
    assert requests == []
    async with _client() as c:
        with pytest.raises(ToolError, match=r"^\[invalid_argument\].*store"):
            await _call(c, instruments=["AAA"], mode="store")


async def test_store_failure_goes_live_in_auto_and_is_masked_in_store_mode(market_store, caplog):
    def boom(fn):
        raise OSError("host=secret-db password=hunter2")

    market_store.call = boom
    async with _client(store=market_store) as c:
        auto = await _call(c, instruments=["AAA"])
        with pytest.raises(ToolError, match=r"^\[backend_unavailable\]") as err:
            await _call(c, instruments=["AAA"], mode="store")
    assert {r["reason"] for r in auto["rows"]} == {"store_unavailable"}
    assert "hunter2" not in str(err.value) and "hunter2" not in caplog.text


# --- bounds and arguments ---------------------------------------------------------------------------
async def test_bounds_are_refused_never_cut():
    async with _client(Settings(market_max_instruments=1, market_max_rows=4)) as c:
        with pytest.raises(ToolError, match=r"^\[too_many_instruments\].*2 instruments.*at most 1"):
            await _call(c, instruments=["AAA", "BBB"])
        with pytest.raises(ToolError, match=r"^\[result_too_large\].*5 rows.*4"):
            await _call(c, instruments=["AAA"])


@pytest.mark.parametrize("args", [
    {"start": "2025-06-06", "end": "2025-06-02"},
    {"start": "June 2"},
    {"instruments": []},
    {"instruments": [" "]},
    {"source": "Not A Code"},
    {"source": USER_SOURCE, "mode": "live"},
])
async def test_bad_arguments_are_refused(args):
    async with _client() as c:
        with pytest.raises(ToolError, match=r"^\[invalid_argument\]"):
            await _call(c, **{"instruments": ["AAA"], **args})


async def test_live_timeout(monkeypatch):
    class Slow:
        source_code = "tiingo"

        def fetch(self, *a, **k):
            time.sleep(3)
            return iter(())

    async with Client(build_server(Settings(market_live_timeout_s=1), market_adapter=lambda code, budget: Slow())) as c:
        with pytest.raises(ToolError, match=r"^\[timeout\]"):
            await _call(c, instruments=["AAA"], mode="live")


# --- over HTTP: every token reads the same rows -----------------------------------------------------
@pytest.fixture
def http_url(market_store):
    port = free_port()
    settings = Settings(transport="http", port=port,
                        tokens=f"notebook:{hash_token(NOTEBOOK_TOKEN)}:read,agents:{hash_token(AGENTS_TOKEN)}:read")
    server = build_server(settings, companies_store=market_store, market_adapter=_factory())
    with serve(server, port) as url:
        yield url


async def test_every_token_reads_every_stored_row_and_fetches_live(http_url):
    answers = []
    for token in (NOTEBOOK_TOKEN, AGENTS_TOKEN):
        async with Client(http_url, auth=token) as c:
            stored = await _call(c, instruments=["AAA", USER_LABEL], mode="store")
            live = await _call(c, instruments=["BBB"])
        answers.append((stored["rows"], live["rows"]))
        assert {(r["instrument_id"], r["source_code"]) for r in stored["rows"]} == {(I1, "tiingo"), (I2, USER_SOURCE)}
        assert stored["returned"] == 10
        assert {(r["source"], r["reason"], r["source_code"]) for r in live["rows"]} == {("live", "not_in_store", "tiingo")}
    assert answers[0] == answers[1]


async def test_as_of_output_has_no_labels(http_url):
    async with Client(http_url, auth=AGENTS_TOKEN) as c:
        raw = await _call(c, instruments=[USER_LABEL, FIGI1, CIK1], mode="store")
        tr = await _call(c, instruments=[USER_LABEL, "AAA"], mode="store", adjust="total_return")
    assert {r["instrument_id"] for r in raw["rows"]} == {I1, I2}
    assert all(set(r) == RAW_STORE_KEYS for r in raw["rows"])
    assert {r["source_code"] for r in raw["rows"] if r["instrument_id"] == I2} == {USER_SOURCE}
    assert all(set(r) == {"instrument_id", "session_date", "tr_index", "flags", "source_code", "source"}
               for r in tr["rows"])
    assert {r["source_code"] for r in tr["rows"] if r["instrument_id"] == I1} == {"tiingo"}
    for out in (raw, tr):
        rows = json.dumps(out["rows"])
        assert USER_TOKEN not in json.dumps(out)
        for label in (USER_LABEL, FIGI1, CIK1, "AAA", "tiingo:", f"{USER_SOURCE}:"):
            assert label not in rows


class _Slow:
    """A live adapter whose fetch waits for `release` (set at once: no wait), then answers as the fake Tiingo
    does. `started` is set when a fetch begins, `closed` when the adapter is closed (the fetch has ended)."""

    source_code = "tiingo"

    def __init__(self, release: threading.Event | None = None):
        self.started, self.closed = threading.Event(), threading.Event()
        self._release = release
        self._inner = fake_tiingo()

    def __getattr__(self, name):  # everything else as the fake Tiingo
        return getattr(self._inner, name)

    def fetch(self, *args, **kwargs):
        self.started.set()
        if self._release is not None:
            assert self._release.wait(10), "the test never released the fetch"
        return iter(list(self._inner.fetch(*args, **kwargs)))

    def close(self):
        self._inner.close()
        self.closed.set()


async def _wait(event: threading.Event):
    assert await anyio.to_thread.run_sync(event.wait, 10), "the event never came"


async def _call_when_free(client, **args):
    """A call retried while the slot is still held by a fetch that has just ended (released after close)."""
    for _ in range(200):
        try:
            return await _call(client, **args)
        except ToolError as exc:
            if not str(exc).startswith("[market_busy]"):
                raise
        await anyio.lowlevel.checkpoint()
    raise AssertionError("the slot was never released")


async def test_live_fetches_are_bounded_and_busy_is_answered_not_queued():
    release = threading.Event()
    made: list[_Slow] = []

    def factory(code, budget):
        made.append(_Slow(release if not made else None))
        return made[-1]

    server = build_server(Settings(market_live_concurrency=1), market_adapter=factory)
    async with Client(server) as c:
        results: list = []

        async def first():
            results.append(await _call(c, instruments=["AAA"], mode="live"))

        async with anyio.create_task_group() as tg:
            tg.start_soon(first)
            await _wait_for_adapter(made)
            await _wait(made[0].started)
            t0 = time.monotonic()
            with pytest.raises(ToolError, match=r"^\[market_busy\].*MOF_MARKET_LIVE_CONCURRENCY"):
                await _call(c, instruments=["BBB"], mode="live")
            assert time.monotonic() - t0 < 1.0  # answered at once, not queued
            release.set()
        assert results[0]["returned"] == 5
        assert (await _call_when_free(c, instruments=["BBB"], mode="live"))["returned"] == 5  # the slot is free


async def _wait_for_adapter(made: list):
    with anyio.fail_after(10):
        while not made:
            await anyio.lowlevel.checkpoint()


async def test_an_abandoned_live_fetch_keeps_its_slot_until_it_ends():
    release = threading.Event()
    made: list[_Slow] = []

    def factory(code, budget):  # the first fetch outlasts the budget (until released), later ones are quick
        made.append(_Slow(release if not made else None))
        return made[-1]

    server = build_server(Settings(market_live_concurrency=1, market_live_timeout_s=1), market_adapter=factory)
    async with Client(server) as c:
        with pytest.raises(ToolError, match=r"^\[timeout\]"):
            await _call(c, instruments=["AAA"], mode="live")
        # the abandoned thread still fetches with the key: no second fetch beside it
        with pytest.raises(ToolError, match=r"^\[market_busy\]"):
            await _call(c, instruments=["AAA"], mode="live")
        assert len(made) == 1  # the busy call built no adapter
        release.set()
        await _wait(made[0].closed)  # it finished its fetch: the quota is spent
        out = await _call_when_free(c, instruments=["AAA"], mode="live")
    assert out["returned"] == 5 and len(made) == 2


# --- several sources on one instrument: MOF_MARKET_PRECEDENCE ---------------------------------------
def _overlap_server(tmp_path, port, **settings):
    cfg = seed_market(tmp_path, overlap=True, conflict=settings.pop("conflict", False),
                      two_files=settings.pop("two_files", False))
    store = CompaniesStore(str(cfg.data_root), cfg.catalog)
    tokens = f"notebook:{hash_token(NOTEBOOK_TOKEN)}:read,agents:{hash_token(AGENTS_TOKEN)}:read"
    s = Settings(transport="http", port=port, tokens=tokens, **settings)
    return store, build_server(s, companies_store=store, market_adapter=_factory())


async def test_two_sources_on_one_instrument_follow_market_datas_default_order(tmp_path):
    port = free_port()
    store, server = _overlap_server(tmp_path, port)
    try:
        with serve(server, port) as url:
            async with Client(url, auth=NOTEBOOK_TOKEN) as c:
                out = await _call(c, instruments=["AAA"], mode="store")
                tr = await _call(c, instruments=["AAA"], mode="store", adjust="total_return")
                one = await _call(c, instruments=["AAA"], mode="store", source="tiingo")
    finally:
        store.close()
    # MOF_MARKET_PRECEDENCE unset and no MOF_MARKET_ADAPTERS: two adapters rank alphabetically, massive first
    by_day = {r["session_date"]: (r["source_code"], r["close"]) for r in out["rows"]}
    assert len(out["rows"]) == 5 and {r["instrument_id"] for r in out["rows"]} == {I1}
    assert [by_day[d.isoformat()] for d in DAYS] == [
        ("tiingo", 100.0), ("tiingo", 101.0), *[("massive", c) for c in MASSIVE_CLOSES]]
    assert [r["source_code"] for r in tr["rows"]] == ["tiingo", "tiingo", "massive", "massive", "massive"]
    assert {r["source_code"] for r in one["rows"]} == {"tiingo"} and len(one["rows"]) == 5


async def test_precedence_is_passed_as_configured(tmp_path, monkeypatch):
    from myopenfund_mcp.market import tools

    seen: list = []
    real = tools.api.prices

    def spy(*args, **kwargs):
        seen.append(kwargs.get("precedence"))
        return real(*args, **kwargs)

    monkeypatch.setattr(tools.api, "prices", spy)
    port = free_port()
    store, server = _overlap_server(tmp_path, port, market_precedence=("tiingo", "massive"))
    try:
        with serve(server, port) as url:
            async with Client(url, auth=AGENTS_TOKEN) as c:
                out = await _call(c, instruments=["AAA"], mode="store")
                one = await _call(c, instruments=["AAA"], mode="store", source="massive")
    finally:
        store.close()
    assert {r["source_code"] for r in out["rows"]} == {"tiingo"} and len(out["rows"]) == 5
    assert {r["source_code"] for r in one["rows"]} == {"massive"} and len(one["rows"]) == 3
    assert seen == [("tiingo", "massive"), None]  # as configured, nothing added; source= reads one source


async def test_precedence_codes_checked_at_call_time(market_store):
    """MOF_MARKET_PRECEDENCE=nope: the server starts (no registry read at start-up); a store read answers
    [unknown_source], in auto as in store mode (no silent fallback to a live fetch); a live call still works."""
    settings = Settings.from_env({"MOF_MARKET_PRECEDENCE": "nope"})
    requests: list = []
    async with _client(settings, store=market_store, requests=requests) as c:
        for mode in ("store", "auto"):
            with pytest.raises(ToolError, match=r"^\[unknown_source\].*nope.*MOF_MARKET_PRECEDENCE"):
                await _call(c, instruments=["AAA"], mode=mode)
        with pytest.raises(ToolError, match=r"^\[unknown_source\].*nope_either"):
            await _call(c, instruments=["AAA"], mode="store", source="nope_either")
        assert requests == []  # refused before any live request, auto included
        live = await _call(c, instruments=["AAA"], mode="live")
    assert requests and live["returned"] == 5


async def test_two_unlisted_file_sources(tmp_path):
    """Two file sources on one instrument, neither in MOF_MARKET_PRECEDENCE: [ambiguous_source], never a
    silent pick; naming one in the setting, or source=, answers."""
    port = free_port()
    store, server = _overlap_server(tmp_path, port, two_files=True)
    try:
        with serve(server, port) as url:
            async with Client(url, auth=NOTEBOOK_TOKEN) as c:
                for mode in ("store", "auto"):
                    with pytest.raises(ToolError, match=rf"^\[ambiguous_source\].*{USER_SOURCE}.*{OTHER_FILE_SOURCE}"
                                                        r".*MOF_MARKET_PRECEDENCE"):
                        await _call(c, instruments=[USER_LABEL], mode=mode)
                aaa = await _call(c, instruments=["AAA"], mode="store")  # no file source on I1
                one = await _call(c, instruments=[USER_LABEL], mode="store", source=OTHER_FILE_SOURCE)
    finally:
        store.close()
    assert aaa["returned"] == 5
    assert [r["close"] for r in one["rows"]] == list(OTHER_FILE_CLOSES)
    port = free_port()
    store, server = _overlap_server(tmp_path / "ordered", port, two_files=True,
                                    market_precedence=(USER_SOURCE,))
    try:
        with serve(server, port) as url:
            async with Client(url, auth=NOTEBOOK_TOKEN) as c:
                ordered = await _call(c, instruments=[USER_LABEL], mode="store")
    finally:
        store.close()
    assert {r["source_code"] for r in ordered["rows"]} == {USER_SOURCE}


async def test_conflicting_series_get_the_servers_own_message(tmp_path):
    port = free_port()
    store, server = _overlap_server(tmp_path, port, conflict=True)
    try:
        with serve(server, port) as url:
            async with Client(url, auth=NOTEBOOK_TOKEN) as c:
                with pytest.raises(ToolError, match=r"^\[invalid_argument\].*AAA.*pass source") as err:
                    await _call(c, instruments=["AAA"], mode="store")
    finally:
        store.close()
    assert "precedence" not in str(err.value) and "AAZ" not in str(err.value)


@pytest.mark.parametrize("adjust", ["raw", "total_return"])
async def test_a_conflict_names_only_the_clashing_inputs(tmp_path, adjust):
    """AAA's two tiingo series disagree; the user's label is clean: only AAA is blamed."""
    port = free_port()
    store, server = _overlap_server(tmp_path, port, conflict=True)
    try:
        with serve(server, port) as url:
            async with Client(url, auth=NOTEBOOK_TOKEN) as c:
                for mode in ("store", "auto"):
                    with pytest.raises(ToolError, match=r"^\[invalid_argument\].*AAA.*pass source") as err:
                        await _call(c, instruments=[USER_LABEL, "AAA"], mode=mode, adjust=adjust)
                    assert USER_LABEL not in str(err.value)
    finally:
        store.close()


# --- one store read per call ------------------------------------------------------------------------
async def test_store_inputs_are_read_in_one_call(http_url, monkeypatch):
    from myopenfund_mcp.market import tools

    calls: list = []
    real = tools.api.prices

    def spy(instruments, *args, **kwargs):
        calls.append((list(instruments), kwargs.get("adjust")))
        return real(instruments, *args, **kwargs)

    monkeypatch.setattr(tools.api, "prices", spy)
    async with Client(http_url, auth=NOTEBOOK_TOKEN) as c:
        raw = await _call(c, instruments=[USER_LABEL, "AAA"], mode="store")
        n_raw = len(calls)
        tr = await _call(c, instruments=[USER_LABEL, "AAA"], mode="auto", adjust="total_return")
    assert n_raw == 1 and calls[0][0] == [USER_LABEL, "AAA"]
    assert [a for _, a in calls[1:]] == ["total_return", "raw"]  # the raw read gives each session's provider
    assert {r["instrument_id"] for r in raw["rows"]} == {I1, I2} and raw["returned"] == 10
    assert {(r["instrument_id"], r["source_code"]) for r in tr["rows"]} == {(I1, "tiingo"), (I2, USER_SOURCE)}
    assert tr["inputs"] == [{"input": USER_LABEL, "instrument_id": I2, "source": "store", "as_known": "now"},
                            {"input": "AAA", "instrument_id": I1, "source": "store", "as_known": "now"}]


async def test_one_store_call_still_routes_each_input(http_url):
    async with Client(http_url, auth=NOTEBOOK_TOKEN) as c:
        out = await _call(c, instruments=["AAA", "BBB", FIGI1])
    # AAA and its FIGI name one instrument (its rows once); BBB is not in the store: live
    assert out["inputs"] == [{"input": "AAA", "instrument_id": I1, "source": "store", "as_known": "now"},
                             {"input": "BBB", "instrument_id": f"{LIVE}BBB", "source": "live", "reason": "not_in_store", "as_known": "now"},
                             {"input": FIGI1, "instrument_id": I1, "source": "store", "as_known": "now"}]
    assert sum(r["source"] == "store" for r in out["rows"]) == 5
    assert {r["input"] for r in out["rows"] if r["source"] == "live"} == {"BBB"}


# --- store-only names never reach a live source -----------------------------------------------------
@pytest.mark.parametrize("label", [I2, f"{USER_SOURCE}:{USER_TOKEN}", "tiingo:AAA"])
async def test_live_refuses_store_only_names_before_any_request(label):
    requests: list = []
    async with _client(requests=requests) as c:
        with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\]"):
            await _call(c, instruments=["AAA", label], mode="live")
        with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\]"):
            await _call(c, instruments=[label])  # auto without a store
    assert requests == []


async def test_store_only_forms_are_refused_live_whatever_the_store(market_store):
    """Mode live refuses a store-only form even when the store holds it; auto reads those from the store, and
    refuses the ones the store does not name, before any provider request."""
    requests: list = []
    async with _client(store=market_store, requests=requests) as c:
        for label in (I2, f"{USER_SOURCE}:{USER_TOKEN}", CIK1):
            with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\]"):
                await _call(c, instruments=["BBB", label], mode="live")
        for label in ("mof:" + "9" * 32, f"{USER_SOURCE}:nope", "0000000099"):
            with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\]"):
                await _call(c, instruments=["BBB", label], mode="auto")
        assert requests == []
        held = await _call(c, instruments=["BBB", I2, CIK1], mode="auto")
    assert held["inputs"] == [{"input": "BBB", "instrument_id": f"{LIVE}BBB", "source": "live", "reason": "not_in_store", "as_known": "now"},
                              {"input": I2, "instrument_id": I2, "source": "store", "as_known": "now"},
                              {"input": CIK1, "instrument_id": I1, "source": "store", "as_known": "now"}]


async def test_live_never_reads_the_store(market_store):
    """Mode live sends any other name to the provider as typed: no store read decides it (Ruling 111)."""
    requests: list = []
    reads: list = []

    def boom(fn):
        reads.append(fn)
        raise AssertionError("mode live read the store")

    market_store.call = boom
    async with _client(store=market_store, requests=requests) as c:
        with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\].*tiingo knows no such symbol"):
            await _call(c, instruments=[USER_LABEL], mode="live")
        out = await _call(c, instruments=["BBB"], mode="live")
    assert out["returned"] == 5 and len(requests) == 2 and reads == []


async def test_a_public_ticker_a_user_source_also_names(tmp_path):
    """BBB names I2 in the store (a my_broker label) and a public ticker live: mode live sends it to the
    provider as typed; auto reads the store, which names it."""
    cfg = seed_market(tmp_path, public_alias=True)
    store = CompaniesStore(str(cfg.data_root), cfg.catalog)
    requests: list = []
    try:
        async with _client(store=store, requests=requests) as c:
            live = await _call(c, instruments=["BBB"], mode="live")
            auto = await _call(c, instruments=["BBB"], mode="auto")
    finally:
        store.close()
    assert len(requests) == 1 and live["returned"] == 5
    assert {r["source"] for r in live["rows"]} == {"live"} and {r["input"] for r in live["rows"]} == {"BBB"}
    assert auto["inputs"] == [{"input": "BBB", "instrument_id": I2, "source": "store", "as_known": "now"}]
    assert {(r["instrument_id"], r["source_code"]) for r in auto["rows"]} == {(I2, USER_SOURCE)}


# --- live waits never outlast the call's budget -----------------------------------------------------
def _budgeted_tiingo(tmp_path, requests: list, **kw):
    def make(code, budget):
        return fake_tiingo(requests, state_dir=tmp_path / "quota", sleep=budget.sleep,
                           max_wait_s=budget.max_wait_s, **kw)
    return make


async def test_tiingo_hourly_budget_wait_is_limit_exceeded_not_a_sleep(tmp_path):
    requests: list = []
    server = build_server(Settings(market_live_timeout_s=30),
                          market_adapter=_budgeted_tiingo(tmp_path, requests, per_hour=1))
    async with Client(server) as c:
        assert (await _call(c, instruments=["AAA"], mode="live"))["returned"] == 5
        t0 = time.monotonic()
        with pytest.raises(ToolError, match=r"^\[limit_exceeded\].*tiingo.*wait about (3[45][0-9]{2}|3600) s") as err:
            await _call(c, instruments=["BBB"], mode="live")
        assert time.monotonic() - t0 < 5  # refused at once, never slept
    assert len(requests) == 1 and "MOF_MARKET_LIVE_TIMEOUT_S" in str(err.value)


async def test_a_retry_wait_beyond_the_budget_is_limit_exceeded(tmp_path):
    def answer(request):
        return httpx.Response(429, headers={"Retry-After": "600"})

    def make(code, budget):
        from market_data.adapters.tiingo import TiingoAdapter

        return TiingoAdapter(KEY, transport=httpx.MockTransport(answer), state_dir=None, min_spacing_s=0,
                             sleep=budget.sleep, max_wait_s=budget.max_wait_s, now=lambda: NOW)

    async with Client(build_server(Settings(market_live_timeout_s=30), market_adapter=make)) as c:
        with pytest.raises(ToolError, match=r"^\[limit_exceeded\].*wait about 600 s"):
            await _call(c, instruments=["AAA"], mode="live")


def _fake_massive(status: int, requests: list):
    from market_data.adapters.massive import MassiveAdapter

    def answer(request):
        requests.append(request)
        return httpx.Response(status, json={"status": "NOT_AUTHORIZED", "request_id": "r"})

    def make(code, budget):
        assert code == "massive"
        return MassiveAdapter(KEY, transport=httpx.MockTransport(answer), sleep=budget.sleep,
                              max_wait_s=budget.max_wait_s, now=lambda: NOW)
    return make


async def test_massive_plan_window_and_403_get_their_own_codes():
    requests: list = []
    async with Client(build_server(Settings(), market_adapter=_fake_massive(403, requests))) as c:
        with pytest.raises(ToolError, match=r"^\[invalid_argument\].*massive.*730 days") as old:
            await _call(c, instruments=["AAA"], mode="live", source="massive", start="2001-01-02",
                        end="2001-01-31")
        assert requests == []  # refused before any request
        with pytest.raises(ToolError, match=r"^\[limit_exceeded\].*massive.*HTTP 403.*plan"):
            await _call(c, instruments=["AAA"], mode="live", source="massive")
    assert "tiingo" in str(old.value)  # the deep free history


async def test_massive_401_is_a_refused_key():
    async with Client(build_server(Settings(), market_adapter=_fake_massive(401, []))) as c:
        with pytest.raises(ToolError, match=r"^\[market_key_missing\].*massive.*MASSIVE_API_KEY"):
            await _call(c, instruments=["AAA"], mode="live", source="massive")


# --- live Massive prices of the sessions market-data dates one session early ------------------------
#: true closes by session around the change: Massive stamps the daily bar of a session at midnight New York time
#: up to Friday 2026-12-04, and at 21:00 on the evening before from Monday 2026-12-07 (23/5 trading)
MASSIVE_SESSIONS = {dt.date(2026, 12, 3): 100.0, dt.date(2026, 12, 4): 101.0, dt.date(2026, 12, 7): 110.0,
                    dt.date(2026, 12, 8): 120.0, dt.date(2026, 12, 9): 130.0, dt.date(2026, 12, 10): 140.0,
                    dt.date(2026, 12, 11): 150.0}
NEW_STAMPS = dt.date(2026, 12, 7)


def _massive_stamp(session: dt.date) -> int:
    day, hour = (session, 0) if session < NEW_STAMPS else (session - dt.timedelta(days=1), 21)
    return int(dt.datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo("America/New_York")).timestamp()) * 1000


def _massive_bars(requests: list):
    """market-data's MassiveAdapter over the bars Massive sends for MASSIVE_SESSIONS (no dividend, no split)."""
    from market_data.adapters.massive import MassiveAdapter

    def answer(request):
        requests.append(request)
        bars = ([{"t": _massive_stamp(d), "o": c, "h": c, "l": c, "c": c, "v": 1000} for d, c in MASSIVE_SESSIONS.items()]
                if "/v2/aggs/ticker/" in request.url.path else [])
        return httpx.Response(200, json={"status": "OK", "adjusted": False, "results": bars})

    def make(code, budget):
        assert code == "massive"
        return MassiveAdapter(KEY, transport=httpx.MockTransport(answer), sleep=lambda s: None, max_history_days=None,
                              now=lambda: dt.datetime(2026, 12, 12, 12, tzinfo=dt.UTC))
    return make


@pytest.mark.parametrize("start, end, mode, adjust", [
    ("2026-12-03", "2026-12-11", "live", "raw"),
    ("2026-12-03", "2026-12-11", "auto", "total_return"),  # auto: the store holds no such session, so live
    ("2026-12-07", "2026-12-07", "live", "raw"),
    ("2026-12-14", "2027-01-15", "auto", "raw"),
])
async def test_live_massive_prices_from_2026_12_07_are_refused(monkeypatch, market_store, start, end, mode, adjust):
    """market-data before 0.3.0 gives Monday the close of Tuesday, and so on: a price from the future."""
    monkeypatch.setattr(market_data, "__version__", "0.1.2")
    requests: list = []
    server = build_server(Settings(), companies_store=market_store, market_adapter=_massive_bars(requests))
    async with Client(server) as c:
        with pytest.raises(ToolError, match=r"^\[invalid_argument\].*massive.*2026-12-07.*market-data 0\.1\.2.*0\.3\.0"
                                            r".*tiingo.*end before 2026-12-07"):
            await _call(c, instruments=["AAA"], source="massive", mode=mode, adjust=adjust, start=start, end=end)
    assert requests == []  # refused before any request


@pytest.mark.parametrize("end", ["2026-12-04", "2026-12-06"])  # the last session with the old stamp; the Sunday
async def test_live_massive_prices_before_2026_12_07_still_work(monkeypatch, end):
    monkeypatch.setattr(market_data, "__version__", "0.1.2")
    async with Client(build_server(Settings(), market_adapter=_massive_bars([]))) as c:
        out = await _call(c, instruments=["AAA"], source="massive", start="2026-12-03", end=end)
    assert [(r["session_date"], r["close"]) for r in out["rows"]] == [("2026-12-03", 100.0), ("2026-12-04", 101.0)]


async def test_the_massive_refusal_ends_with_a_fixed_market_data(monkeypatch):
    monkeypatch.setattr(market_data, "__version__", "0.3.0")
    requests: list = []
    async with Client(build_server(Settings(), market_adapter=_massive_bars(requests))) as c:
        out = await _call(c, instruments=["AAA"], source="massive", start="2026-12-03", end="2026-12-11")
    assert requests and out["returned"] > 2


@pytest.mark.parametrize("version, misdates", [("0.1.1", True), ("0.2.0", True), ("0.3.0", False), ("0.10.0", False),
                                               ("1.0.0", False), ("unknown", True)])
def test_the_massive_refusal_reads_the_version(monkeypatch, version, misdates):
    from myopenfund_mcp.market.tools import _massive_misdates

    monkeypatch.setattr(market_data, "__version__", version)
    assert _massive_misdates(NEW_STAMPS) is misdates
    assert not _massive_misdates(NEW_STAMPS - dt.timedelta(days=1))


def test_the_massive_refusal_follows_what_the_installed_market_data_does():
    """The version rule against the real adapter: refused exactly while it misdates the new stamps."""
    from market_data import api

    from myopenfund_mcp.market.tools import _massive_misdates

    days = [d for d in MASSIVE_SESSIONS if d >= NEW_STAMPS]
    adapter = _massive_bars([])("massive", None)
    rows = api.prices(["AAA"], days[0], days[-1], source="massive", profile="none", adapter=adapter).to_pylist()
    right = {r["session_date"]: r["close"] for r in rows} == {d: MASSIVE_SESSIONS[d] for d in days}
    assert _massive_misdates(days[-1]) is not right


async def test_the_massive_refusal_leaves_the_other_live_source_alone(monkeypatch):
    monkeypatch.setattr(market_data, "__version__", "0.1.2")
    requests: list = []

    def tiingo(code, budget):
        return fake_tiingo(requests, now=lambda: dt.datetime(2026, 12, 12, 12, tzinfo=dt.UTC))

    async with Client(build_server(Settings(), market_adapter=tiingo)) as c:
        with pytest.raises(ToolError, match=r"^\[market_no_data\]"):  # the fake Tiingo has June 2025 only
            await _call(c, instruments=["AAA"], start="2026-12-07", end="2026-12-11")
    assert len(requests) == 1


# --- start-up checks --------------------------------------------------------------------------------
def test_an_open_data_store_without_the_source_declarations_refuses_to_start(monkeypatch):
    from open_data_store import sources

    monkeypatch.delattr(sources, "describe_sources")  # what open-data-store before 0.3 lacks
    monkeypatch.delitem(sys.modules, "myopenfund_mcp.market.tools", raising=False)
    monkeypatch.delitem(sys.modules, "market_data.api", raising=False)
    with pytest.raises(ConfigError, match=r"myopenfund-open-data-store>=0\.4") as err:
        build_server(Settings())
    assert err.value.__cause__ is None


def test_a_market_import_error_is_not_a_missing_extra(monkeypatch, caplog):
    import logging

    monkeypatch.delitem(sys.modules, "myopenfund_mcp.market.tools", raising=False)
    import myopenfund_mcp.market as pkg

    monkeypatch.delattr(pkg, "tools", raising=False)
    real = __import__("builtins").__import__

    def broken(name, *args, **kwargs):
        if name == "market_data":
            raise ImportError("libsomething.so: cannot open shared object file")
        return real(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", broken)
    with caplog.at_level(logging.ERROR, logger="myopenfund_mcp"), \
            pytest.raises(ConfigError, match=r"market toolset could not be imported"):
        build_server(Settings())
    assert "ImportError" in caplog.text


async def test_ambiguous_instrument_lists_candidates(tmp_path, monkeypatch):
    """Chantier 4: an input naming several instruments answers [market_ambiguous_instrument] with each
    candidate (qualified tickers, name, ISIN, life) and asks the assistant to ask the user: never a pick."""
    from datetime import date

    from myopenfund_mcp.market import tools

    def ambiguous(labels, *args, **kwargs):
        cands = [tools.api.Candidate("mof:a", ("SAME LN",), "First Co", "GB0000000001", None, date(2000, 1, 3), None),
                 tools.api.Candidate("mof:b", ("SAME US",), "Second Co", None, None, date(2010, 1, 4), None)]
        raise tools.api.AmbiguousInstrumentError(["SAME"], {"SAME": cands})

    monkeypatch.setattr(tools.api, "prices", ambiguous)
    port = free_port()
    store, server = _overlap_server(tmp_path, port)
    try:
        with serve(server, port) as url:
            async with Client(url, auth=AGENTS_TOKEN) as c:
                with pytest.raises(ToolError) as info:
                    await _call(c, instruments=["SAME"], mode="store")
    finally:
        store.close()
    text = str(info.value)
    assert text.startswith("[market_ambiguous_instrument]")
    assert "SAME LN" in text and "Second Co" in text and "ISIN GB0000000001" in text
    assert "ask the user" in text and "qualified ticker" in text


def test_description_names_inputs():
    from myopenfund_mcp.market import tools

    d = tools.INSTRUMENTS_DESCRIPTION
    assert "ISIN" in d and "SAP GY" in d and "ask the user" in d


# --- as_of: the store as known then; live rows as known now ---------------------------------------------
BEFORE_LATE, AFTER_LATE = "2025-06-07T00:00:00Z", "2025-06-10T00:00:00Z"


@pytest.fixture
def late_store(tmp_path):
    cfg = seed_market(tmp_path, late=True)
    store = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield store
    store.close()


async def test_as_of_reads_a_correction_as_known_then(late_store):
    """I1's first close was corrected at LATE: an as_of before it reads the original close, one after it (or
    none) the corrected one. The instant used is echoed, and each stored input is known as of it."""
    async with _client(store=late_store) as c:
        before = await _call(c, instruments=["AAA"], mode="store", as_of=BEFORE_LATE)
        after = await _call(c, instruments=["AAA"], mode="store", as_of=AFTER_LATE)
        now = await _call(c, instruments=["AAA"], mode="store")
    assert [r["close"] for r in before["rows"]] == [100.0, 101.0, 102.0, 103.0, 104.0]
    assert after["rows"][0]["close"] == now["rows"][0]["close"] == CORRECTED_CLOSE
    assert before["as_of"] == "2025-06-07T00:00:00+00:00" and after["as_of"] == "2025-06-10T00:00:00+00:00"
    assert before["inputs"] == [{"input": "AAA", "instrument_id": I1, "source": "store", "as_known": before["as_of"]}]
    # omitted: now, echoed as the call's instant, and every input is as known now
    assert now["as_of"] > LATE.isoformat() and now["inputs"][0]["as_known"] == "now"
    assert "note" not in now


async def test_as_of_applies_a_corporate_action_only_once_known(late_store):
    """A second dividend (ex-date DAYS[3]) became known at LATE: a total return as of before LATE ignores it."""
    async with _client(store=late_store) as c:
        before = await _call(c, instruments=["AAA"], mode="store", adjust="total_return", as_of=BEFORE_LATE)
        after = await _call(c, instruments=["AAA"], mode="store", adjust="total_return", as_of=AFTER_LATE)
    assert [r["session_date"] for r in before["rows"]] == [d.isoformat() for d in DAYS]
    assert before["rows"][-1]["tr_index"] != after["rows"][-1]["tr_index"]
    # before LATE: the original closes and the first dividend only (1.0, reinvested at the 102.0 ex-date close)
    assert before["rows"][-1]["tr_index"] == pytest.approx(104.0 / 100.0 * (1 + 1.0 / 102.0))


async def test_as_of_without_offset_is_utc_and_a_bad_one_is_refused(late_store):
    async with _client(store=late_store) as c:
        naive = await _call(c, instruments=["AAA"], mode="store", as_of="2025-06-07T00:00:00")
        offset = await _call(c, instruments=["AAA"], mode="store", as_of="2025-06-07T02:00:00+02:00")
        with pytest.raises(ToolError):
            await _call(c, instruments=["AAA"], mode="store", as_of="last week")
    assert naive["as_of"] == offset["as_of"] == "2025-06-07T00:00:00+00:00"
    assert naive["rows"] == offset["rows"]


async def test_sessions_after_as_of_are_refused_never_cut(late_store):
    """A session after as_of was not known then: end after as_of's date is refused, in every mode (a live
    fetch could not hide it). end on as_of's date is accepted from the store (each row's known_at decides)."""
    requests: list = []
    async with _client(store=late_store, requests=requests) as c:
        for mode in ("auto", "store", "live"):
            with pytest.raises(ToolError, match=r"^\[invalid_argument\].*end .*after as_of"):
                await _call(c, instruments=["AAA"], mode=mode, as_of="2025-06-05T23:00:00Z")
        same_day = await _call(c, instruments=["AAA"], mode="store", as_of="2025-06-06T23:00:00Z")
        # a live row does not say when its close became known: a session on as_of's date is refused live
        with pytest.raises(ToolError, match=r"^\[invalid_argument\].*BBB.*live.*end before as_of's date"):
            await _call(c, instruments=["AAA", "BBB"], mode="live", as_of="2025-06-06T12:00:00Z")
    async with _client(requests=requests) as c:  # no store: auto goes live, and refuses the same
        with pytest.raises(ToolError, match=r"^\[invalid_argument\].*BBB.*live.*end before as_of's date"):
            await _call(c, instruments=["AAA", "BBB"], as_of="2025-06-06T12:00:00Z")
    assert requests == [] and same_day["returned"] == 5


async def test_live_rows_are_as_known_now_whatever_as_of(late_store):
    """A live source serves what it knows today (its corrections and corporate actions included): with a past
    as_of, live inputs still come back (mode live, or auto without a store), are marked as known now, and the
    result says so; the past as_of is never handed to the live fetch."""
    async with _client() as c:  # no store: auto goes live
        out = await _call(c, instruments=["AAA", "BBB"], as_of=AFTER_LATE)
    async with _client(store=late_store) as c:
        live = await _call(c, instruments=["BBB"], mode="live", as_of=BEFORE_LATE)
        live_now = await _call(c, instruments=["BBB"], mode="live")
    assert out["inputs"] == [{"input": "AAA", "instrument_id": f"{LIVE}AAA", "source": "live", "reason": "no_store", "as_known": "now"},
                             {"input": "BBB", "instrument_id": f"{LIVE}BBB", "source": "live", "reason": "no_store", "as_known": "now"}]
    assert "as known now" in out["note"] and "BBB" in out["note"] and "mapping" not in out["note"]
    assert live["rows"] == live_now["rows"] and live["returned"] == 5
    assert live["inputs"] == [{"input": "BBB", "instrument_id": f"{LIVE}BBB", "source": "live", "as_known": "now"}]
    assert "as known now" in live["note"] and "note" not in live_now


async def test_with_as_of_auto_never_trades_the_store_for_a_live_fetch(late_store, monkeypatch):
    """The store is the point-in-time source: with an explicit as_of, an input it cannot answer as of then
    (nothing names it, no row known then, the store failing) is refused, never fetched live with today's
    data. Without as_of, auto still goes live."""
    requests: list = []
    async with _client(store=late_store, requests=requests) as c:
        with pytest.raises(ToolError, match=r"^\[market_unknown_instrument\].*BBB.*never falls back.*mode live"):
            await _call(c, instruments=["AAA", "BBB"], as_of=AFTER_LATE)
        # AAA is in the store, but no row of the range was known on June 1st (the per-input probe)
        with pytest.raises(ToolError, match=r"^\[market_no_data\].*AAA.*never falls back"):
            await _call(c, instruments=["AAA"], start="2025-05-26", end="2025-05-30", as_of="2025-06-01T00:00:00Z")
        assert requests == []
        still = await _call(c, instruments=["AAA", "BBB"])
    assert [i["source"] for i in still["inputs"]] == ["store", "live"] and len(requests) == 1

    def broken(*a, **k):
        raise RuntimeError("store down")

    # the module the server imports (sys.modules): an earlier test re-imports it, leaving the package attribute
    # on a copy
    monkeypatch.setattr(sys.modules["myopenfund_mcp.market.tools"], "_store_answers", broken)
    async with _client(store=late_store, requests=requests) as c:
        with pytest.raises(ToolError, match=r"^\[backend_unavailable\]"):
            await _call(c, instruments=["AAA"], as_of=AFTER_LATE)
        fallback = await _call(c, instruments=["AAA"])
    assert fallback["inputs"][0]["reason"] == "store_unavailable" and len(requests) == 2


async def test_a_future_as_of_reads_as_now_and_a_number_is_refused(late_store):
    async with _client(store=late_store) as c:
        future = await _call(c, instruments=["AAA"], mode="store", as_of="2999-01-01T00:00:00Z")
        for bad in ("20250607", "1749254400"):
            with pytest.raises(ToolError, match="not a number"):
                await _call(c, instruments=["AAA"], mode="store", as_of=bad)
    assert future["as_of"] < "2999" and future["rows"][0]["close"] == CORRECTED_CLOSE
    assert future["inputs"][0]["as_known"] == future["as_of"]


async def test_the_note_says_what_market_data_reads_as_of_now(late_store):
    """market-data reads the instrument mapping, and the order of the sources neither source nor
    MOF_MARKET_PRECEDENCE fixes, as they stand now, whatever as_of: an explicit as_of says so."""
    async with _client(store=late_store) as c:
        out = await _call(c, instruments=["AAA"], mode="store", as_of=BEFORE_LATE)
        same_day = await _call(c, instruments=["AAA"], mode="store", as_of="2025-06-06T12:00:00Z")
    async with _client(Settings(market_precedence=("tiingo",)), store=late_store) as c:
        ordered = await _call(c, instruments=["AAA"], mode="store", as_of=BEFORE_LATE)
        alone = await _call(c, instruments=["AAA"], mode="store", source="tiingo", as_of=BEFORE_LATE)
    assert "mapping" in out["note"] and "source order (MOF_MARKET_PRECEDENCE unset)" in out["note"]
    assert "sources outside MOF_MARKET_PRECEDENCE" in ordered["note"]
    assert "mapping" in alone["note"] and "source" not in alone["note"].split("mapping", 1)[1]
    # the session of as_of's date closed after as_of: not listed, and the note says why
    assert same_day["returned"] == 4 and "known by as_of" in same_day["note"]
    assert "known by as_of" not in out["note"]
