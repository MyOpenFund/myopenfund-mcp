"""The macro tools: series, calendar and surprises, from a store or live, never a value that was not known at
as_of, never a gap left unsaid. Synthetic FRED and store: tests/macro_fixture.py."""
import datetime as dt
import json
import sys
import time
import warnings

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

pytest.importorskip("macro_data", reason="the [macro] extra is not installed")

from macro_fixture import (
    CAPTURED,
    ECB_ONLY_SERIES,
    FRED_CODE,
    KEY,
    MONTHS,
    NEXT_DAY,
    PAST_DAY,
    REVISED,
    REVISED_ON,
    REVISED_TO,
    SERIES,
    TIER_C_SERIES,
    seed_macro,
    transport,
    value,
)

from myopenfund_mcp.companies.store import CompaniesStore
from myopenfund_mcp.config import ConfigError, Settings
from myopenfund_mcp.server import build_server

pytestmark = pytest.mark.anyio
BEFORE_REVISION, AFTER_REVISION = "2024-06-01", "2024-07-01"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", KEY)
    for name in ("MACRO_DATA_USER_CATALOG", "MACRO_DATA_CONTACT_EMAIL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    import os

    old = os.environ.get("FRED_API_KEY")
    os.environ["FRED_API_KEY"] = KEY
    try:
        yield seed_macro(tmp_path_factory.mktemp("macro"))
    finally:
        os.environ.pop("FRED_API_KEY") if old is None else os.environ.update(FRED_API_KEY=old)


@pytest.fixture
def store(cfg):
    s = CompaniesStore(str(cfg.data_root), cfg.catalog)
    yield s
    s.close()


class BrokenStore:
    def __init__(self, wait=0.0):
        self.wait = wait

    def call(self, fn):
        time.sleep(self.wait)
        raise RuntimeError("postgresql://user:secret@host/db is down")


async def _call(tool, store=None, settings=None, http=None, **args):
    server = build_server(settings or Settings(), companies_store=store, macro_transport=http or transport())
    async with Client(server) as c:
        return (await c.call_tool(f"macro_{tool}", args)).data


def by_period(out):
    return {r["period"]: r for r in out["rows"]}


# --- listing ------------------------------------------------------------------------------------------
async def test_the_four_tools_are_listed_and_short():
    server = build_server(Settings())
    assert "macro_catalog" in server.instructions
    async with Client(server) as c:
        tools = {t.name: t for t in await c.list_tools() if t.name.startswith("macro_")}
        info = (await c.call_tool("server_info", {})).data
    assert set(tools) == {"macro_catalog", "macro_series", "macro_calendar", "macro_surprises"}
    assert all(len(t.description) <= 600 and t.annotations.read_only_hint for t in tools.values())
    assert "key" not in json.dumps([t.input_schema["properties"] for t in tools.values()]).lower().replace(
        "key_", "")
    assert info["toolsets"]["macro"] == "enabled" and info["libraries"]["myopenfund-macro-data"]


async def test_without_the_extra_the_server_starts_without_them(monkeypatch):
    monkeypatch.delitem(sys.modules, "myopenfund_mcp.macro.tools", raising=False)
    monkeypatch.setitem(sys.modules, "macro_data", None)
    async with Client(build_server(Settings())) as c:
        assert not [t.name for t in await c.list_tools() if t.name.startswith("macro_")]
        assert (await c.call_tool("server_info", {})).data["toolsets"]["macro"] == "not installed"
    with pytest.raises(ConfigError, match=r"MOF_MACRO_SOURCE is set to live but the \[macro\] extra"):
        build_server(Settings(macro_source="live"))


# --- catalogue ----------------------------------------------------------------------------------------
async def test_catalog_finds_a_series_in_words_with_no_store_and_no_key(monkeypatch):
    monkeypatch.delenv("FRED_API_KEY")
    out = await _call("catalog", query="euro area core inflation")
    assert [(s["series_id"], s["live"], s["in_store"]) for s in out["series"]] == [(TIER_C_SERIES, True, False)]
    assert (await _call("catalog", query="bitcoin"))["series"] == []
    with pytest.raises(ToolError, match="invalid_argument"):
        await _call("catalog", query="the series")


async def test_catalog_says_what_the_store_lists_and_survives_its_failure(store):
    out = await _call("catalog", store, query="unemployment rate")
    assert {s["series_id"]: s["in_store"] for s in out["series"]}[SERIES] is True
    broken = await _call("catalog", BrokenStore(), query="unemployment rate")
    assert broken["store_error"] == "backend_unavailable" and broken["returned"] == out["returned"]
    assert "secret" not in json.dumps(broken)


async def test_catalog_forwards_the_words_of_a_bad_query_only(monkeypatch, tmp_path, caplog):
    """A user catalogue that cannot be read is not the caller's argument: its text and path go nowhere."""
    broken = tmp_path / "user.toml"
    broken.write_text("[[series]]\nhunter2 = = 1\n")
    monkeypatch.setenv("MACRO_DATA_USER_CATALOG", str(broken))
    for query in ("unemployment rate", "the series"):
        caplog.clear()
        with pytest.raises(ToolError, match=r"\[backend_unavailable\] .*catalogue.*MACRO_DATA_USER_CATALOG") as err:
            await _call("catalog", query=query)
        ours = [r.getMessage() for r in caplog.records if r.name == "myopenfund_mcp.macro"]
        assert len(ours) == 1 and "Error" in ours[0]  # the class name
        for text in (str(err.value), caplog.text):
            assert str(tmp_path) not in text and "user.toml" not in text and "hunter2" not in text
            assert "at line" not in text


# --- series -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["store", "live"])
@pytest.mark.parametrize("code", [SERIES, FRED_CODE])
async def test_the_value_known_then_not_the_revised_one(store, mode, code):
    args = {"series_id": code, "start": REVISED.isoformat(), "end": REVISED.isoformat(), "mode": mode}
    then = await _call("series", store, as_of=BEFORE_REVISION, **args)
    after = await _call("series", store, as_of=AFTER_REVISION, **args)
    first = await _call("series", store, view="first_release", **args)
    assert [r["value"] for r in then["rows"]] == [value(REVISED)] == [r["value"] for r in first["rows"]]
    assert [r["value"] for r in after["rows"]] == [REVISED_TO]
    assert then["source"] == mode and then["series_id"] == SERIES and then["unit"] == "percent"
    assert then["as_known"].startswith(BEFORE_REVISION) and first["as_known"] == "now"


@pytest.mark.parametrize("mode", ["store", "live"])
async def test_nothing_known_after_as_of_is_ever_returned(store, mode):
    out = await _call("series", store, series_id=SERIES, start="2020-01-01", as_of="2022-03-04T23:00:00Z", mode=mode)
    assert out["rows"][-1]["period"] == "2022-01"
    assert all(r["known_at"] <= "2022-03-04T23:00:00" for r in out["rows"])


async def test_live_and_store_give_the_same_rows(store):
    a, b = [await _call("series", store, series_id=SERIES, start="2020-01-01", mode=m) for m in ("store", "live")]
    assert a["rows"] == b["rows"] and len(a["rows"]) == len(MONTHS)


async def test_without_start_the_latest_periods_and_the_count_of_the_others(store):
    out = await _call("series", store, series_id=SERIES)
    assert out["returned"] == 24 and out["earlier_periods"] == len(MONTHS) - 24
    assert out["rows"][-1]["period"] == "2024-12"
    few = await _call("series", store, Settings(macro_default_periods=3), series_id=SERIES)
    assert few["returned"] == 3
    with pytest.raises(ToolError, match="result_too_large"):
        await _call("series", store, Settings(macro_max_rows=5), series_id=SERIES, start="2020-01-01")


async def test_auto_says_why_it_went_live(store):
    assert "reason" not in await _call("series", store, series_id=SERIES)
    assert (await _call("series", series_id=SERIES))["reason"] == "no_store"
    assert (await _call("series", BrokenStore(), series_id=SERIES))["reason"] == "store_unavailable"


async def test_with_as_of_a_failing_store_is_an_error_not_a_live_read():
    seen = []
    with pytest.raises(ToolError, match="backend_unavailable") as err:
        await _call("series", BrokenStore(), http=transport(seen), series_id=SERIES, as_of=BEFORE_REVISION)
    assert not seen and "secret" not in str(err.value)


async def test_tier_c_is_withheld_and_said_unless_asked_for(store):
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # the library's words come in the answer, not as process warnings
        out = await _call("series", store, series_id=TIER_C_SERIES, mode="store")
        asked = await _call("series", store, series_id=TIER_C_SERIES, mode="store", allow_tier_c=True)
    assert out["rows"] == [] and "3 periods withheld" in {f["code"]: f["detail"] for f in out["findings"]}[
        "tier_c_withheld"]
    assert {r["pit_tier"] for r in asked["rows"]} == {"C"} and len(asked["rows"]) == 3
    assert any("not what was known" in n for n in asked["notes"])
    with pytest.raises(ToolError, match="invalid_argument"):
        await _call("series", store, series_id=TIER_C_SERIES, allow_tier_c=True, view="first_release")


@pytest.mark.parametrize("args", [
    {"series_id": "de_bund_yield_10y", "as_of": "2020-01-01"},  # only today's values
    {"series_id": "ea_hicp_yoy", "view": "first_release"},  # the flash is not read live
    {"series_id": "us_ust_par_10y"},  # no live source
])
async def test_what_a_live_read_cannot_say_is_refused_with_its_reason(args):
    seen = []
    with pytest.raises(ToolError, match=r"\[macro_live_unsupported\].*(store only|only today's values)"):
        await _call("series", http=transport(seen), **args)
    assert not seen


async def test_codes_for_a_missing_key_an_unknown_series_and_a_source_that_fails(monkeypatch, store):
    with pytest.raises(ToolError, match=r"\[macro_unknown_series\].*macro_catalog"):
        await _call("series", series_id="NOSUCH")
    with pytest.raises(ToolError, match=r"\[macro_unknown_series\]"):
        await _call("series", store, series_id="NOSUCH", mode="store")
    with pytest.raises(ToolError, match=r"\[backend_unavailable\]") as err:
        await _call("series", http=transport(down=True), series_id=SERIES)
    assert KEY not in str(err.value) and "refused" not in str(err.value)
    monkeypatch.delenv("FRED_API_KEY")
    with pytest.raises(ToolError, match=r"\[macro_key_missing\].*FRED_API_KEY"):
        await _call("series", series_id=SERIES)
    with pytest.raises(ToolError, match=r"\[invalid_argument\]"):
        await _call("series", series_id=SERIES, mode="store")


KEY_REFUSED = "Bad Request.  The value for variable api_key is not registered."


@pytest.mark.parametrize("tool", ["series", "surprises"])
@pytest.mark.parametrize("code", [SERIES, "NOTLISTED"])  # its values; the description of a code not catalogued
@pytest.mark.parametrize("answer, said, status", [
    ((400, KEY_REFUSED), r"\[macro_key_missing\] FRED refused .*FRED_API_KEY", "400"),
    ((401, "no"), r"\[macro_key_missing\] FRED refused .*FRED_API_KEY", "401"),
    ((429, f"Too Many Requests for {KEY}"), r"\[limit_exceeded\].*rate limit.*HTTP 429", "429"),
    ((400, f"Bad Request.  Variable limit for {KEY}"), r"\[backend_unavailable\]", "400"),
    ((400, "Bad Request.  Variable limit is wrong in ?limit=0&api_key=x"), r"\[backend_unavailable\]", "400"),
    ((400, "Bad Request.  Variable api_key is not set."), r"\[macro_key_missing\] FRED refused", "400"),
    ((403, "Access Denied"), r"\[backend_unavailable\]", "403"),  # an address refused, not the key
    ((500, "down"), r"\[backend_unavailable\]", "500"),
])
async def test_a_refused_key_and_a_rate_limit_have_their_own_words(monkeypatch, caplog, tool, code, answer, said,
                                                                   status):
    from macro_data.http import RateLimitedClient

    monkeypatch.setattr(RateLimitedClient, "_wait_turn", lambda self: None)  # no second between two tries
    with caplog.at_level("DEBUG"), pytest.raises(ToolError, match=said) as err:
        await _call(tool, http=transport(fred=answer), series_id=code)
    ours = [r.getMessage() for r in caplog.records if r.name == "myopenfund_mcp.macro"]
    assert any(f"HTTP {status}" in m for m in ours)
    for text in (str(err.value), *(r.getMessage() for r in caplog.records)):
        assert KEY not in text and "api_key" not in text and "stlouisfed.org/fred/" not in text
    assert not any(answer[1] in m for m in ours)


async def test_a_listed_series_never_loaded_is_not_an_empty_answer(store):
    with pytest.raises(ToolError, match=r"\[not_found\]"):
        await _call("series", store, series_id="us_payrolls", mode="store")


async def test_a_slow_source_times_out_and_keeps_its_slot(monkeypatch):
    from macro_data import live

    monkeypatch.setattr(live, "live_series", lambda *a, **k: time.sleep(3))
    server = build_server(Settings(macro_live_timeout_s=1))
    async with Client(server) as c:
        with pytest.raises(ToolError, match=r"\[timeout\]"):
            await c.call_tool("macro_series", {"series_id": SERIES})
        with pytest.raises(ToolError, match=r"\[macro_busy\]"):
            await c.call_tool("macro_series", {"series_id": SERIES})


async def test_nothing_is_written_to_standard_output(capfd):
    await _call("series", series_id=SERIES)  # stdout is the protocol of a stdio server
    assert capfd.readouterr().out == ""


async def test_no_answer_holds_the_key(store):
    for tool, args in (("series", {"series_id": SERIES, "mode": "live"}), ("catalog", {"query": "gdp"}),
                       ("surprises", {"series_id": SERIES, "mode": "live"})):
        assert KEY not in json.dumps(await _call(tool, store, **args))


async def test_a_store_without_the_flash_never_passes_the_ecb_figure_for_the_first(store):
    """The store holds the ECB's values of that series, not Eurostat's flash: its first release is not known."""
    assert (await _call("series", store, series_id=ECB_ONLY_SERIES, mode="store"))["rows"]
    with pytest.raises(ToolError, match=r"\[not_found\].*first releases"):
        await _call("series", store, series_id=ECB_ONLY_SERIES, view="first_release", mode="store")
    with pytest.raises(ToolError, match=r"\[macro_live_unsupported\]"):
        await _call("series", store, series_id=ECB_ONLY_SERIES, view="first_release")


@pytest.mark.parametrize("mode", ["store", "live"])
async def test_history_older_than_the_first_version_is_marked(store, mode):
    """The first version FRED gives (2020-08-05) carries seven months: their own release day is not known."""
    out = await _call("series", store, series_id=SERIES, start="2020-01-01", end="2020-12-31", mode=mode)
    marked = [r["period"] for r in out["rows"] if r.get("initial_backfill")]
    assert "2020-01" in marked and "2020-12" not in marked
    assert any(n.startswith("initial_backfill") for n in out["notes"])
    first = await _call("series", store, series_id=SERIES, start="2020-01-01", view="first_release", mode=mode)
    assert "2020-01" not in by_period(first)
    assert "older period" in {f["code"]: f["detail"] for f in first["findings"]}["first_release_unknown"]


async def test_before_the_first_version_the_answer_is_empty_and_says_so(store):
    out = await _call("series", store, series_id=SERIES, as_of="2019-01-01")
    assert out["rows"] == [] and any(n.startswith("no row") for n in out["notes"])


# --- how recent the read is -----------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["store", "live"])
@pytest.mark.parametrize("tool", ["series", "surprises"])
async def test_the_latest_period_of_the_whole_read_whatever_the_range(store, tool, mode):
    out = await _call(tool, store, series_id=SERIES, start="2022-01-01", end="2022-03-31", mode=mode)
    assert [r["period"] for r in out["rows"]] == ["2022-01", "2022-02", "2022-03"]
    assert out["latest_period"] == "2024-12" and out["latest_known_at"].startswith("2025-01-05")
    assert not any(n.startswith("no row in the range") for n in out["notes"])


@pytest.mark.parametrize("mode", ["store", "live"])
@pytest.mark.parametrize("tool", ["series", "surprises"])
async def test_an_empty_range_says_that_the_series_has_rows(store, tool, mode):
    out = await _call(tool, store, series_id=SERIES, start="2026-01-01", mode=mode)
    assert out["rows"] == [] and out["latest_period"] == "2024-12"
    assert any(n.startswith("no row in the range") for n in out["notes"])


@pytest.mark.parametrize("mode", ["store", "live"])
@pytest.mark.parametrize("tool", ["series", "surprises"])
async def test_the_latest_period_is_the_one_known_at_as_of(store, tool, mode):
    as_of = "2022-03-04T23:00:00Z"  # the February figure comes out the next day
    for span in ({}, {"start": "2023-01-01"}):
        out = await _call(tool, store, series_id=SERIES, as_of=as_of, mode=mode, **span)
        assert out["latest_period"] == "2022-01" and out["latest_known_at"][:10] == "2022-02-05"
    before = await _call(tool, store, series_id=SERIES, as_of="2019-01-01", mode=mode)
    assert before["latest_period"] is None and before["latest_known_at"] is None
    assert not any(n.startswith("no row in the range") for n in before["notes"])


async def test_a_revision_of_an_old_period_moves_latest_known_at_only(store):
    out = await _call("series", store, series_id=SERIES, as_of="2024-06-21T23:00:00Z", mode="store")
    assert out["latest_period"] == "2024-05" and out["latest_known_at"][:10] == REVISED_ON.isoformat()


async def test_tier_c_values_captured_later_never_give_the_latest_period(store):
    """allow_tier_c gives them (marked), but at as_of nobody here knew them."""
    args = {"series_id": TIER_C_SERIES, "allow_tier_c": True, "mode": "store"}
    then = await _call("series", store, as_of="2025-01-05", **args)
    assert len(then["rows"]) == 3 and then["latest_period"] is None and then["latest_known_at"] is None
    now = await _call("series", store, **args)
    assert now["latest_period"] == "2024-12" and now["latest_known_at"][:10] == CAPTURED.date().isoformat()


async def test_a_live_tier_c_read_has_a_latest_period():
    """Today's values, stamped as they are read: after the call started, and still what is known now."""
    out = await _call("series", series_id=TIER_C_SERIES, allow_tier_c=True, mode="live")
    assert [r["pit_tier"] for r in out["rows"]] == ["C", "C"]
    assert out["latest_period"] == "2024-12"
    assert out["latest_known_at"] == max(r["known_at"] for r in out["rows"])
    empty = await _call("series", series_id=TIER_C_SERIES, allow_tier_c=True, mode="live",
                        start="2026-01-01")
    assert empty["latest_period"] == "2024-12" and any(n.startswith("no row in the range") for n in empty["notes"])


async def test_an_empty_range_never_points_to_values_captured_after_as_of(store):
    out = await _call("series", store, series_id=TIER_C_SERIES, allow_tier_c=True, mode="store",
                      as_of="2025-01-05", start="2026-01-01")
    assert out["rows"] == [] and out["latest_period"] is None and out["latest_known_at"] is None
    assert not any(n.startswith("no row in the range") for n in out["notes"])


# --- calendar -----------------------------------------------------------------------------------------
FAR = {"start": "2099-01-01", "end": "2099-12-31"}


async def test_the_calendar_is_live_without_as_of_and_names_what_is_missing(store):
    out = await _call("calendar", store, **FAR)
    assert out["source"] == "live" and out["as_known"] == "now"
    assert [(e["day"], e["release_id"], e["event_status"]) for e in out["events"]] == [
        (NEXT_DAY.isoformat(), "bea.gdp", "scheduled")]
    assert out["releases_covered"] == ["bea.gdp"]
    assert out["missing"] == {"bls_calendar": "no_contact", "eurostat_calendar": "unreachable"}
    assert any("MACRO_DATA_CONTACT_EMAIL" in n for n in out["notes"])


@pytest.mark.parametrize("wanted", ["dol.claims", "bea.gpd", "gdp", ""])
async def test_a_release_no_calendar_covers_is_not_an_empty_month(wanted):
    """In the catalogue but in no calendar; mistyped; not an id."""
    with pytest.raises(ToolError, match=r"\[not_found\].*unknown here, not absent.*covered: bea\.gdp") as err:
        await _call("calendar", release_id=wanted, **FAR)
    assert "bls_calendar (no_contact)" in str(err.value)  # it may be in one that was not read


async def test_a_mistyped_release_on_a_store_names_those_it_covers(store):
    span = {"start": "2025-01-01", "end": "2025-12-31", "mode": "store"}
    with pytest.raises(ToolError, match=r"\[not_found\].*'bls\.cip'.*covered: bls\.employment_situation"):
        await _call("calendar", store, release_id="bls.cip", **span)
    with pytest.raises(ToolError, match=r"\[not_found\].*covered: none"):  # no calendar was stored yet
        await _call("calendar", store, release_id="bls.employment_situation", as_of="2025-01-15",
                    start="2025-01-01", end="2025-12-31")
    held = await _call("calendar", store, release_id="bls.employment_situation", start="2025-04-01",
                       end="2025-04-30", mode="store")
    assert held["events"] == []  # covered: a month without it is an answer


@pytest.mark.parametrize("wanted, reason", [
    ("bls.cpi", "bls_calendar.*no_contact.*MACRO_DATA_CONTACT_EMAIL"),
    ("eurostat.hicp", "eurostat_calendar.*unreachable"),
])
@pytest.mark.parametrize("down", [False, True])
async def test_a_release_whose_calendar_was_not_read_gives_the_reason(wanted, reason, down):
    with pytest.raises(ToolError, match=rf"\[not_found\].*{reason}") as err:
        await _call("calendar", http=transport(calendars_down=down), release_id=wanted, **FAR)
    assert "covered:" not in str(err.value)


async def test_the_contact_address_is_used_and_never_shown(monkeypatch):
    monkeypatch.setenv("MACRO_DATA_CONTACT_EMAIL", "someone@example.org")
    out = await _call("calendar", release_id="bls.cpi", **FAR)
    assert [e["release_id"] for e in out["events"]] == ["bls.cpi"] and "example.org" not in json.dumps(out)


async def test_a_past_as_of_reads_the_stored_calendar(store):
    span = {"start": "2025-01-01", "end": "2025-12-31"}
    before = await _call("calendar", store, as_of="2025-01-15", **span)
    assert before["events"] == [] and before["releases_covered"] == []
    seen = await _call("calendar", store, as_of="2025-02-02", **span)
    assert [(e["day"], e["event_status"]) for e in seen["events"]] == [(PAST_DAY.isoformat(), "scheduled")]
    assert seen["source"] == "store" and seen["calendars"][0]["captured_at"].startswith(CAPTURED.date().isoformat())
    later = await _call("calendar", store, mode="store", **span)
    assert [e["event_status"] for e in later["events"]] == ["unconfirmed"]
    assert any("moved" in n for n in later["notes"])


async def test_todays_calendar_never_answers_for_a_past_day(store):
    for args, held in (({"mode": "live"}, store), ({}, None)):
        with pytest.raises(ToolError, match=r"\[macro_live_unsupported\]"):
            await _call("calendar", held, as_of="2025-01-15", **FAR, **args)
    with pytest.raises(ToolError, match=r"\[backend_unavailable\]"):
        await _call("calendar", http=transport(calendars_down=True), **FAR)
    with pytest.raises(ToolError, match=r"\[backend_unavailable\]"):
        await _call("calendar", BrokenStore(), mode="store", **FAR)


# --- surprises ----------------------------------------------------------------------------------------
async def test_surprises_are_the_same_live_and_stored(store):
    a, b = [await _call("surprises", store, series_id=SERIES, start="2020-01-01", mode=m) for m in ("store", "live")]
    assert a["rows"] == b["rows"] and a["rows"]
    row = a["rows"][-1]
    assert row["surprise"] == pytest.approx(row["actual"] - row["expected"])
    assert row["expectation_known_at"] < row["released_at"]
    assert a["measured_as"] and any("not the analysts' consensus" in n for n in a["notes"])


@pytest.mark.parametrize("mode", ["store", "live"])
async def test_surprises_known_at_as_of_only(store, mode):
    out = await _call("surprises", store, series_id=SERIES, as_of=BEFORE_REVISION, mode=mode)
    assert out["rows"] and max(r["released_at"] for r in out["rows"]) < BEFORE_REVISION


async def test_surprises_never_computed_are_not_an_empty_store_answer(store):
    args = {"series_id": TIER_C_SERIES, "as_of": "2025-03-01"}
    with pytest.raises(ToolError, match=r"\[not_found\]"):
        await _call("surprises", store, mode="store", **args)
    with pytest.raises(ToolError, match=r"\[macro_live_unsupported\]"):  # auto goes on to the live read
        await _call("surprises", store, **args)


async def test_a_method_the_series_does_not_have(store):
    with pytest.raises(ToolError, match=r"\[macro_no_surprise\].*naive"):
        await _call("surprises", store, series_id=SERIES, method="survey")
    with pytest.raises(ToolError, match=r"\[macro_live_unsupported\]"):
        await _call("surprises", series_id=SERIES, method="nowcast")


# --- settings -----------------------------------------------------------------------------------------
def test_settings():
    s = Settings.from_env({"MOF_MACRO_SOURCE": "live", "MOF_MACRO_DEFAULT_PERIODS": "12", "MOF_MACRO_MAX_ROWS": "9",
                           "MOF_MACRO_LIVE_TIMEOUT_S": "5", "MOF_MACRO_LIVE_CONCURRENCY": "2"})
    assert (s.macro_source, s.macro_default_periods, s.macro_max_rows, s.macro_live_timeout_s,
            s.macro_live_concurrency) == ("live", 12, 9, 5, 2)
    with pytest.raises(ConfigError, match="MOF_MACRO_SOURCE must be one of auto, store, live"):
        Settings.from_env({"MOF_MACRO_SOURCE": "nope"})
    with pytest.raises(ConfigError, match="MOF_MACRO_SOURCE=store requires MOF_COMPANIES_CATALOG"):
        Settings.from_env({"MOF_MACRO_SOURCE": "store"})


async def test_a_future_as_of_reads_as_now(store):
    later = (dt.datetime.now(dt.UTC) + dt.timedelta(days=30)).isoformat()
    out = await _call("series", store, series_id=SERIES, as_of=later)
    assert out["as_known"] == "now" and out["as_of"] < later
