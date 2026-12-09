"""`market_prices`: each `inputs` entry carries the `instrument_id` its rows carry (deep review I2), so a
caller can tie every series back to what it asked for. Additive: rows unchanged, stored rows still carry no
label. Synthetic store and fake live source: tests/market_fixture.py."""
import pyarrow as pa
import pytest
from fastmcp import Client

pytest.importorskip("market_data", reason="the [market] extra is not installed")

from market_data import api
from market_fixture import (
    CIK1,
    DAYS,
    END,
    FIGI1,
    I1,
    I2,
    START,
    USER_LABEL,
    USER_SOURCE,
    _ident,
    fake_tiingo,
    seed_market,
)
from open_data_store.contracts.standard.market import INSTRUMENT_IDENTIFIERS
from open_data_store.publisher import publish_pending
from open_data_store.writer import write_batch

from myopenfund_mcp.companies.store import CompaniesStore
from myopenfund_mcp.config import Settings
from myopenfund_mcp.market import tools
from myopenfund_mcp.server import build_server

pytestmark = pytest.mark.anyio

RANGE = {"start": START.isoformat(), "end": END.isoformat()}
AFTER = "2025-06-10T00:00:00Z"


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("MOF_MARKET_STATE_DIR", str(tmp_path / "quota"))
    for var in ("TIINGO_API_KEY", "MASSIVE_API_KEY", "MOF_MARKET_ADAPTERS"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def market_store(tmp_path):
    cfg = seed_market(tmp_path, late=True)
    store = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield store
    store.close()


#: a ticker held by I2 until DAYS[2], then by I1 (a reused ticker): who held it over the range decides
SWAP = "SWAP"


@pytest.fixture
def swap_store(tmp_path):
    cfg = seed_market(tmp_path)
    rows = [{**_ident(I2, "ticker", SWAP, USER_SOURCE), "valid_to": DAYS[2]},
            {**_ident(I1, "ticker", SWAP, "openfigi"), "valid_date": DAYS[2]}]
    write_batch(INSTRUMENT_IDENTIFIERS, pa.Table.from_pylist(rows, schema=INSTRUMENT_IDENTIFIERS.schema),
                landing_root=cfg.landing, run_id="swap", producer="test")
    assert publish_pending(cfg).exit_code == 0
    store = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield store
    store.close()


def _client(store=None):
    return Client(build_server(Settings(), companies_store=store,
                               market_adapter=lambda code, budget=None: fake_tiingo()))


async def _call(client, **args):
    return (await client.call_tool("market_prices", {**RANGE, **args})).data


def _ids(out) -> dict[str, str | None]:
    return {i["input"]: i["instrument_id"] for i in out["inputs"]}


def _row_ids(out) -> set[str]:
    return {r["instrument_id"] for r in out["rows"]}


@pytest.mark.parametrize("adjust", ["raw", "total_return"])
@pytest.mark.parametrize("mode", ["store", "auto"])
async def test_two_stored_inputs_each_carry_their_own_id(market_store, mode, adjust):
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode=mode, adjust=adjust)
    assert _ids(out) == {"AAA": I1, USER_LABEL: I2}
    by_id = {i: [r for r in out["rows"] if r["instrument_id"] == i] for i in (I1, I2)}
    assert len(by_id[I1]) == 5 and len(by_id[I2]) == 5 and _row_ids(out) == {I1, I2}
    # additive: the other keys of each entry are as before, and stored rows still carry no input
    assert [set(i) for i in out["inputs"]] == [{"input", "source", "as_known", "instrument_id"}] * 2
    assert all("input" not in r for r in out["rows"])


@pytest.mark.parametrize("other", [I1, FIGI1, CIK1, "aaa"])
async def test_two_inputs_naming_one_instrument_share_its_id(market_store, other):
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", other], mode="store")
    assert _ids(out) == {"AAA": I1, other: I1}
    assert out["returned"] == 5 and _row_ids(out) == {I1}  # its rows once


async def test_a_stored_input_without_a_row_in_the_range_keeps_its_id(market_store):
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode="store", start="2024-01-02", end="2024-01-05")
    assert out["returned"] == 0 and _ids(out) == {"AAA": I1, USER_LABEL: I2}


async def test_with_as_of_the_stored_ids_are_those_of_the_rows(market_store):
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode="store", as_of=AFTER)
    assert _ids(out) == {"AAA": I1, USER_LABEL: I2} and _row_ids(out) == {I1, I2}
    assert all(i["as_known"] == out["as_of"] for i in out["inputs"])


async def test_live_inputs_carry_the_id_of_their_live_rows(market_store):
    async with _client() as c:  # no store
        no_store = await _call(c, instruments=["AAA", "BBB"])
    async with _client(market_store) as c:
        live = await _call(c, instruments=["AAA"], mode="live")
        mixed = await _call(c, instruments=["AAA", "BBB"])  # AAA stored, BBB not in the store
    for out in (no_store, live, mixed):
        for entry in (e for e in out["inputs"] if e["source"] == "live"):  # live rows name their input
            mine = {r["instrument_id"] for r in out["rows"] if r.get("input") == entry["input"]}
            assert mine == {entry["instrument_id"]}, (entry, mine)
    assert _ids(no_store) == {"AAA": f"{api.LIVE_PREFIX}tiingo:AAA", "BBB": f"{api.LIVE_PREFIX}tiingo:BBB"}
    assert _ids(live) == {"AAA": f"{api.LIVE_PREFIX}tiingo:AAA"}
    assert _ids(mixed) == {"AAA": I1, "BBB": f"{api.LIVE_PREFIX}tiingo:BBB"}


async def test_live_total_return_inputs_carry_their_rows_id():
    async with _client() as c:
        out = await _call(c, instruments=["AAA", "BBB"], mode="live", adjust="total_return")
    assert _ids(out) == {"AAA": f"{api.LIVE_PREFIX}tiingo:AAA", "BBB": f"{api.LIVE_PREFIX}tiingo:BBB"}
    assert {(r["input"], r["instrument_id"]) for r in out["rows"]} == {(k, v) for k, v in _ids(out).items()}


@pytest.mark.parametrize("mode", ["store", "auto"])
async def test_stored_inputs_from_one_source(market_store, mode):
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", FIGI1], mode=mode, source="tiingo")
    assert _ids(out) == {"AAA": I1, FIGI1: I1} and _row_ids(out) == {I1}


@pytest.mark.parametrize(("start", "end", "held_by"), [("2025-06-02", "2025-06-03", I2), (START.isoformat(),
                                                       END.isoformat(), I1)])
async def test_a_reused_ticker_names_its_holder_over_the_range(swap_store, start, end, held_by):
    """SWAP named I2 until DAYS[2], then I1: the id is the holder over the range, as for the rows (a resolution
    on today's mapping only would give I1 for the early range)."""
    async with _client(swap_store) as c:
        out = await _call(c, instruments=[SWAP, USER_LABEL if held_by == I1 else "AAA"], mode="store",
                          start=start, end=end)
    assert _ids(out)[SWAP] == held_by and held_by in _row_ids(out)
    assert set(_ids(out).values()) == _row_ids(out)


async def test_without_the_resolver_the_ids_are_null(market_store, monkeypatch):
    monkeypatch.setattr(tools, "_resolver", None)  # a market-data release without it
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode="store")
        one = await _call(c, instruments=["AAA"], mode="store")
    assert out["returned"] == 10 and _ids(out) == {"AAA": None, USER_LABEL: None}
    assert _ids(one) == {"AAA": I1}  # one input, one instrument in its rows: no resolution needed


async def test_a_failed_mapping_read_gives_null_ids_never_a_failed_call(market_store, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("backend down")

    monkeypatch.setattr(tools, "_read_mapping", broken)
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode="store")
        again = await _call(c, instruments=["AAA"], mode="store")  # the store still answers afterwards
    assert out["returned"] == 10 and _ids(out) == {"AAA": None, USER_LABEL: None}
    assert again["returned"] == 5


async def test_a_failed_resolution_gives_a_null_id_never_a_failed_call(market_store, monkeypatch):
    """The stored inputs are resolved again with market-data's resolver: if that fails (a library change),
    the entries say null and the call still answers."""
    def broken(*args, **kwargs):
        raise RuntimeError("resolver changed")

    monkeypatch.setattr(tools, "_resolver", broken)
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode="store")
    assert out["returned"] == 10 and _ids(out) == {"AAA": None, USER_LABEL: None}


async def test_a_mapping_changed_since_the_price_read_gives_null_never_a_wrong_id(market_store, monkeypatch):
    """The second resolution names an instrument none of the rows carry: the ids are null, never wrong."""
    monkeypatch.setattr(tools, "_resolver", lambda labels, mapping, on: {label: "mof:" + "9" * 32
                                                                          for label in labels})
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode="store")
    assert _ids(out) == {"AAA": None, USER_LABEL: None}


@pytest.mark.parametrize(("mode", "source", "figi_id"), [("auto", None, None), ("store", "tiingo", None),
                                                           ("store", None, I2)])
async def test_an_input_resolved_to_an_instrument_without_rows(market_store, monkeypatch, mode, source, figi_id):
    """In auto, or with source, every stored input has rows: one the second resolution ties to an instrument
    absent from the rows is null. In store mode without source an input may have no row: the id stands."""
    monkeypatch.setattr(tools, "_resolver", lambda labels, mapping, on: {"AAA": I1, FIGI1: I2})
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", FIGI1], mode=mode, **({"source": source} if source else {}))
    assert _row_ids(out) == {I1} and _ids(out) == {"AAA": I1, FIGI1: figi_id}


async def test_one_unresolvable_input_does_not_null_the_others(market_store, monkeypatch):
    real = tools._resolver

    def picky(labels, identifiers, on):
        if USER_LABEL in labels:
            raise api.UnknownInstrumentError([USER_LABEL], "gone")
        return real(labels, identifiers, on)

    monkeypatch.setattr(tools, "_resolver", picky)
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode="store")
    assert _ids(out) == {"AAA": I1, USER_LABEL: None}


async def test_inputs_refused_one_error_after_another_null_only_themselves(market_store, monkeypatch):
    """market-data reports ambiguous inputs before unknown ones: each refused input is dropped in turn."""
    real = tools._resolver

    def strict(labels, identifiers, on):
        if FIGI1 in labels:
            raise api.AmbiguousInstrumentError([FIGI1], {})
        if CIK1 in labels:
            raise api.UnknownInstrumentError([CIK1], "gone")
        return real(labels, identifiers, on)

    monkeypatch.setattr(tools, "_resolver", strict)
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", FIGI1, CIK1, USER_LABEL], mode="store")
    assert _ids(out) == {"AAA": I1, FIGI1: None, CIK1: None, USER_LABEL: I2}
