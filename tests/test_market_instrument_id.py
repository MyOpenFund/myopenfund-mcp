"""`market_prices`: each `inputs` entry carries the `instrument_id` its rows carry (deep review I2), so a
caller can tie every series back to what it asked for. Additive: rows unchanged, stored rows still carry no
label. Synthetic store and fake live source: tests/market_fixture.py."""
import pytest
from fastmcp import Client

pytest.importorskip("market_data", reason="the [market] extra is not installed")

from market_data import api
from market_fixture import CIK1, END, FIGI1, I1, I2, START, USER_LABEL, fake_tiingo, seed_market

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
        for entry in out["inputs"]:
            mine = {r["instrument_id"] for r in out["rows"]
                    if r.get("input", entry["input"]) == entry["input"] and r["source"] == entry["source"]}
            assert mine == {entry["instrument_id"]}, (entry, mine)
    assert _ids(no_store) == {"AAA": f"{api.LIVE_PREFIX}tiingo:AAA", "BBB": f"{api.LIVE_PREFIX}tiingo:BBB"}
    assert _ids(live) == {"AAA": f"{api.LIVE_PREFIX}tiingo:AAA"}
    assert _ids(mixed) == {"AAA": I1, "BBB": f"{api.LIVE_PREFIX}tiingo:BBB"}


async def test_without_the_resolver_the_ids_are_null(market_store, monkeypatch):
    monkeypatch.setattr(tools, "_resolver", None)  # a market-data release without it
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA"], mode="store")
    assert out["returned"] == 5 and _ids(out) == {"AAA": None}


async def test_a_failed_resolution_gives_a_null_id_never_a_failed_call(market_store, monkeypatch):
    """The stored inputs are resolved again with market-data's resolver: if that fails (a library change,
    the mapping changed between the two reads), the entry says null and the call still answers."""
    def broken(*args, **kwargs):
        raise RuntimeError("resolver changed")

    monkeypatch.setattr(tools, "_resolver", broken)
    async with _client(market_store) as c:
        out = await _call(c, instruments=["AAA", USER_LABEL], mode="store")
    assert out["returned"] == 10 and _ids(out) == {"AAA": None, USER_LABEL: None}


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
