"""The backtest tools with the real quant-lab, on made-up prices: nothing runs without a yes, what runs is what was
shown, one client never sees another's, and no key goes anywhere."""
import csv
import errno
import io
import json
import logging
import subprocess
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.exceptions import ToolError
from mcp.shared.exceptions import MCPError

pytest.importorskip("quant_lab", reason="the [backtest] extra is not installed")
from backtest_market import CAL, TODAY, Market, PriceStore, closes
from quant_lab.connect import market as quant_market

from myopenfund_mcp import server as server_module
from myopenfund_mcp.auth import hash_token
from myopenfund_mcp.backtest import plans as plans_module
from myopenfund_mcp.backtest import prepare as prepare_module
from myopenfund_mcp.backtest import tools as tools_module
from myopenfund_mcp.backtest.jobs import JobPool
from myopenfund_mcp.backtest.plans import PlanStore
from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import build_server

pytestmark = pytest.mark.anyio

KEY = "synthetic-key-4711"
DAYS = CAL.sessions_in_range(date(2023, 1, 3), date(2023, 9, 29))
RULE = {"model": {"name": "rule", "params": {"long_when": "close > average(close, 5)"}}}


def price_file(folder, name="prices.csv", days=DAYS, step=0.01):
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(["date", "close"])
    writer.writerows(zip([d.isoformat() for d in days], closes(len(days), step), strict=True))
    path = Path(folder) / name
    path.write_text(text.getvalue())
    return str(path)


# --- fixtures ---------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def market(monkeypatch, tmp_path):
    """Every test reads this market: none can reach a provider, whatever it asks."""
    monkeypatch.setenv("MOF_MARKET_STATE_DIR", str(tmp_path / "quota"))
    fake = Market()
    monkeypatch.setattr(quant_market, "_api", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setattr(tools_module, "STATUS_WAIT_S", 0.0)  # the tests that follow a test look for themselves
    monkeypatch.setenv("TIINGO_API_KEY", KEY)
    monkeypatch.setenv("QUANT_LAB_LEDGER", "/nowhere/ledger")  # the server's own is used, never this one


@pytest.fixture
def settings(tmp_path):
    return Settings(backtest_dir=str(tmp_path / "root"), backtest_open=False)


@pytest.fixture(autouse=True)
def nothing_left(tmp_path):
    yield
    root = str(tmp_path / "root")
    left = [line for line in subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True,
                                            check=True).stdout.splitlines() if root in line]
    assert left == []


def files(root, pattern):
    return sorted(Path(root).glob(pattern))


def nothing_ran(settings):
    return not files(settings.backtest_dir, "**/runs/*") and not files(settings.backtest_dir, "**/ledger/*")


async def call(client, tool, **args):
    return (await client.call_tool(f"backtest_{tool}", args)).data


async def refused(client, tool, **args):
    with pytest.raises(ToolError) as exc:
        await call(client, tool, **args)
    return str(exc.value)


async def finished(client, run_id, seconds=100):
    until = time.monotonic() + seconds
    while (status := await call(client, "status", run_id=run_id))["state"] == "running":
        assert time.monotonic() < until, status
        await anyio.sleep(0.3)
    return status


# --- from the idea to the report -------------------------------------------------------------------------------


async def test_from_a_file_to_a_report(settings, tmp_path, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    opened = []
    monkeypatch.setattr(tools_module, "open_in_browser", lambda page: opened.append(page) or True)
    settings = Settings(backtest_dir=settings.backtest_dir)
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"],
                          idea_id="dips", costs_bp=10, brief={"decided": {"costs_bp": "default"}})
        assert (plan["state"], plan["questions"], plan["idea_id"], plan["try_number"]) == ("ready", [], "dips", 1)
        assert plan["recap"].rstrip().endswith("Shall I run it? (yes / no)")
        assert plan["coverage"][0]["found"] is True
        assert (await call(c, "status", plan_id=plan["plan_id"]))["state"] == "ready"
        assert (await refused(c, "run", plan_id=plan["plan_id"])).startswith("[not_confirmed]")
        assert (await refused(c, "run", plan_id=plan["plan_id"], confirmed=False)).startswith("[not_confirmed]")
        assert nothing_ran(settings)
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        if (await call(c, "status", run_id=run_id))["state"] == "running":
            assert (await refused(c, "report", run_id=run_id)).startswith("[run_not_completed]")
        status = await finished(c, run_id)
        assert status["state"] == "completed", status
        answer = status["answer"]
        assert [m["metric"] for m in answer["asked"]] == ["cagr", "volatility"]
        assert answer["gain"] and answer["conclusion"] and answer["try_number"] == 1
        assert answer["warning"] is None and all(line in status["text"] for line in answer_lines(answer))
        report = await call(c, "report", run_id=run_id)
        assert report["opened"] is True and opened == [Path(report["path"])]
        assert "<html" in opened[0].read_text().lower()
        # the same test asked again is the same plan, and adds no try
        again = await call(c, "prepare", signal=RULE, instruments=["FUND"], idea_id="dips", costs_bp=10)
        assert (again["try_number"], again["new_try"]) == (1, False)
        # a new version keeps the prices, and is a try more
        other = {"model": {"name": "rule", "params": {"long_when": "close > average(close, 10)"}}}
        version = await call(c, "prepare", signal=other, idea_id="dips")
        assert (version["try_number"], version["new_try"]) == (2, True)
        assert (await call(c, "status", plan_id=plan["plan_id"]))["runs"] == [run_id]
    # the count of tries is the server's own: nothing is said of a ledger in the home folder
    assert "usual ledger" not in plan["recap"] + status["text"] and "[frozen_not_checked]" not in "".join(
        p.read_text() for p in files(settings.backtest_dir, "local/runs/*/log.txt"))
    # what ran is the sheet of the plan, and the key is nowhere
    ran = files(settings.backtest_dir, "local/runs/*/out/sheet.yaml")[0].read_text()
    assert "cost_bp: 10" in ran and "average(close, 5" in ran
    texts = [p.read_bytes() for p in files(settings.backtest_dir, "**/*") if p.is_file()] + [caplog.text.encode()]
    assert not [t for t in texts if KEY.encode() in t]


async def test_an_earlier_version_asked_again_counts_the_tries_made_since(settings, tmp_path):
    """The bar a result must clear grows with the tries of the idea: an answer of before them is not today's."""
    file = price_file(tmp_path)

    async def version(c, days):
        plan = await call(c, "prepare", signal={"model": {"name": "rule", "params": {
            "long_when": f"close > average(close, {days})"}}}, file=file, instruments=["FUND"], idea_id="trend")
        run = await call(c, "run", plan_id=plan["plan_id"], confirmed=True)
        assert run["run_id"].startswith(plan["plan_id"])
        return plan, run, await finished(c, run["run_id"])

    async with Client(build_server(settings)) as c:
        first = await version(c, 5)
        assert (first[1]["state"], first[2]["answer"]["try_number"]) == ("started", 1)
        same = await version(c, 5)  # nothing changed since: the same run, said to be an earlier one
        assert same[1]["run_id"] == first[1]["run_id"] and same[1]["state"] == "already_run"
        when = first[2]["started_at"]
        assert same[1]["started_at"] == when and when[:16].replace("T", " ") in same[1]["do_next"]
        assert "is running" not in same[1]["do_next"] and "is running" in first[1]["do_next"]
        for days in (6, 7, 8):
            last = await version(c, days)
        assert last[2]["answer"]["try_number"] == 4
        plan, run, status = await version(c, 5)
        assert (plan["try_number"], plan["new_try"]) == (4, False)
        assert run["state"] == "started" and run["run_id"] != first[1]["run_id"]
        assert status["answer"]["try_number"] == 4 and "4 tries" in status["text"]
        assert (await version(c, 5))[1]["run_id"] == run["run_id"]  # and this one is today's
        assert (await version(c, 8))[1]["run_id"] == last[1]["run_id"]


async def test_the_answer_is_there_after_the_server_restarts(settings, tmp_path):
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        assert (await finished(c, run_id))["state"] == "completed"
    async with Client(build_server(settings)) as c:
        assert (await call(c, "status", run_id=run_id))["answer"]["asked"]
        assert (await call(c, "report", run_id=run_id))["opened"] is False


def answer_lines(answer):
    """The questions a result answers before "Can we conclude?", each with its answer."""
    return [line for q in answer["questions"] for line in (q["question"], q["text"])]


async def test_a_warning_is_said_before_any_figure(settings, tmp_path, monkeypatch):
    from quant_lab import brief

    real = brief.short_answer
    monkeypatch.setattr(brief, "short_answer", lambda run_dir, **kw: {**real(run_dir, **kw), "warning": "The money ran out."})
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        status = await finished(c, run_id)
        tools = {t.name: t for t in await c.list_tools()}
    assert status["answer"]["warning"] == "The money ran out." and "before any figure" in status["do_next"]
    assert status["text"].index("The money ran out.") < status["text"].index(answer_lines(status["answer"])[0])
    assert "a warning first" in tools["backtest_status"].description


async def test_closing_the_server_stops_its_tests(settings, tmp_path):
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
    async with Client(build_server(settings)) as c:
        status = await call(c, "status", run_id=run_id)
    assert (status["state"], status["reason"]) == ("failed", "stopped")


# --- the yes ----------------------------------------------------------------------------------------------------


@pytest.fixture
def starts(monkeypatch):
    """The runs started, with a process that ends at once in place of a test."""
    started = []
    real = JobPool.launch

    def launch(self, name, arguments, folder, job):
        started.append(arguments)
        self.command = ("true",)
        real(self, name, arguments, folder, job)

    monkeypatch.setattr(JobPool, "launch", launch)
    return started


@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.parametrize("answer", [
    ElicitResult(action="decline"), ElicitResult(action="cancel"),
    ElicitResult(action="accept", content={"no": True}), "no", "yes"])
async def test_the_person_is_asked_when_the_client_can(settings, tmp_path, starts, answer, mode):
    asked = []

    async def person(message, response_type, params, context):
        asked.append(message)
        if isinstance(answer, str):
            name = next(iter(params.requested_schema["properties"]))
            return ElicitResult(action="accept", content={name: answer})
        return answer

    async with Client(build_server(settings), elicitation_handler=person, mode=mode) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        assert (await refused(c, "run", plan_id=plan["plan_id"])).startswith("[not_confirmed]")
        assert asked == []
        if answer == "yes":
            assert (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
            assert len(starts) == 1
        else:
            with pytest.raises((ToolError, MCPError)):
                await call(c, "run", plan_id=plan["plan_id"], confirmed=True)
            assert starts == [] and nothing_ran(settings)
    assert asked == [plan["recap"]]


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_a_plan_changed_while_the_person_reads_does_not_run(settings, tmp_path, starts, mode):
    file = price_file(tmp_path)

    async def person(message, response_type, params, context):
        # the same rule and prices, so the same plan_id, with another reason
        again = await call(other, "prepare", signal=RULE, file=file, instruments=["FUND"], idea_id="a",
                           brief={"reason": "another one"})
        assert again["plan_id"] == plan["plan_id"]
        return ElicitResult(action="accept", content={next(iter(params.requested_schema["properties"])): "yes"})

    async with Client(build_server(settings)) as other, Client(build_server(settings), elicitation_handler=person,
                                                               mode=mode) as c:
        plan = await call(c, "prepare", signal=RULE, file=file, instruments=["FUND"], idea_id="a")
        assert (await refused(c, "run", plan_id=plan["plan_id"], confirmed=True)).startswith("[plan_changed]")
    assert starts == [] and nothing_ran(settings)


async def test_a_plan_whose_files_changed_does_not_run(settings, tmp_path, starts):
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        stored = PlanStore(settings.backtest_dir, None).get(plan["plan_id"])
        stored.sheet.write_text(stored.sheet.read_text().replace("cost_bp: 5", "cost_bp: 0"))
        assert (await refused(c, "run", plan_id=plan["plan_id"], confirmed=True)).startswith("[plan_changed]")
    assert starts == [] and nothing_ran(settings)


async def test_run_takes_no_rule_and_no_price(settings):
    async with Client(build_server(settings)) as c:
        tools = {t.name: t for t in await c.list_tools()}
    assert set(tools["backtest_run"].input_schema["properties"]) == {"plan_id", "confirmed"}
    assert tools["backtest_run"].input_schema["required"] == ["plan_id"]


# --- what a draft may not say -------------------------------------------------------------------------------------


@pytest.mark.parametrize("draft", [
    {"other_settings": {"sources": {"prices": {"config": {"path": "${TIINGO_API_KEY}"}}}}},
    {"other_settings": {"instruments": {"asset": {"source": "x"}}}},
    {"other_settings": {"universe": {"delisting": {"exits": {"source": "x"}}}}},
    {"other_settings": {"cash": {"rate": {"source": "x", "series_id": "y"}}}},
    {"other_settings": {"universe": {"members": {"series_id": "y"}}}},
    {"portfolio": {"slots": {}, "path": "/etc/passwd"}},
    {"signal": {"model": {"name": "rule", "params": {"long_when": "close > 1", "config": {}}}}},
    {"brief": {"reason": "x" * 30_000}},
    {"idea_id": "../../other"}, {"idea_id": "*"}, {"idea_id": ""},
    {"columns": {"close": "Dernier"}}, {"instruments": [" "]}, {"instruments": []},
])
async def test_a_draft_that_names_its_data_is_refused_before_any_read(settings, market, draft):
    async with Client(build_server(settings)) as c:
        text = await refused(c, "prepare", **{"signal": RULE, "instruments": ["SPY"], **draft})
    assert text.startswith("[invalid_argument]") and KEY not in text
    assert market.calls == [] and not files(settings.backtest_dir, "**/*.json")


async def test_a_placeholder_is_never_replaced_by_a_variable(settings, tmp_path, caplog):
    name = "${TIINGO_API_KEY}"
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=[name],
                          brief={"reason": name}, other_settings={"evaluation": {"useful_gain": 0.02}})
        assert name in plan["recap"]
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        status = await finished(c, run_id)
        page = await call(c, "report", run_id=run_id)
    said = json.dumps([plan, status, page]) + Path(page["path"]).read_text() + caplog.text
    said += "".join(p.read_text(errors="replace") for p in files(settings.backtest_dir, "**/*") if p.is_file())
    assert KEY not in said


@pytest.mark.parametrize(("signal", "code", "says"), [
    ({"model": {"name": "rule", "params": {"long_when": "close < 400"}}}, "", "not a price in dollars"),
    ({"model": {"name": "rule", "params": {"long_when": "avrage(close, 20) > close"}}}, "", "average"),
    ({"model": {"name": "nothing", "params": {}}}, "", "nothing"),
    ({}, "draft_incomplete", "what makes you buy or sell"),
])
async def test_quant_labs_refusals_come_with_their_reason(settings, tmp_path, signal, code, says):
    async with Client(build_server(settings)) as c:
        text = await refused(c, "prepare", signal=signal, file=price_file(tmp_path), instruments=["FUND"])
    assert text.startswith(f"[{code}") and says in text and str(tmp_path) not in text


async def test_a_bad_file_says_the_line(settings, tmp_path):
    path = tmp_path / "euro.csv"
    path.write_text("date;close\n03/04/2024;12,5\n")
    async with Client(build_server(settings)) as c:
        text = await refused(c, "prepare", signal=RULE, file=str(path), instruments=["FUND"])
        assert text.startswith("[bad_price_file]") and str(tmp_path) not in text
        price_file(tmp_path, "euro.csv")  # corrected under the same name: read again without being asked
        assert (await call(c, "prepare", signal=RULE, file=str(path), instruments=["FUND"]))["state"] == "ready"


# --- who chose what, and the versions of an idea ------------------------------------------------------------------


def stored_brief(settings, plan):
    import yaml

    return yaml.safe_load(PlanStore(settings.backtest_dir, None).get(plan["plan_id"]).sheet.read_text())["brief"]


async def test_the_choices_of_the_client_are_not_lent_to_the_person(settings, tmp_path):
    signal = {"model": {"name": "rule", "params": {"define": {"middle": "average(close, 5)"},
                                                   "long_when": "close > middle"}}}
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=signal, file=price_file(tmp_path), instruments=["FUND"],
                          start=DAYS[20].isoformat(), costs_bp=7,
                          brief={"decided": {"signal.model.params.define": "default", "start": "default",
                                             "costs_bp": "default"}})
        text = await refused(c, "prepare", signal=signal, file=price_file(tmp_path), instruments=["FUND"],
                             brief={"decided": {"typing_error": "default"}})
        assert text.startswith("[draft_incomplete]") and "typing_error" in text
    decided = stored_brief(settings, plan)["decided"]
    assert decided["signal.model.params.define.middle"] == "default"  # a mark on a block covers what it holds
    assert decided["period.start"] == decided["instruments.asset.cost_bp"] == "default"
    assert decided["signal.model.params.long_when"] == decided["universe.static.entities"] == "person"
    assert plan["warnings"] == [] and any(row.endswith("(you)") for row in plan["details"])


async def test_a_version_keeps_the_period_and_the_prices(settings, market):
    market.live = {"SPY", "QQQ"}
    first_day = (TODAY - timedelta(days=200)).isoformat()
    async with Client(build_server(settings)) as c:
        first = await call(c, "prepare", signal=RULE, instruments=["SPY", "QQQ"], idea_id="trend", start=first_day)
        reads = list(market.calls)
        other = {"model": {"name": "rule", "params": {"long_when": "close > average(close, 9)"}}}
        second = await call(c, "prepare", signal=other, idea_id="trend")
        fewer = await call(c, "prepare", signal=other, idea_id="trend", instruments=["QQQ"])
        assert market.calls == reads and sorted(reads) == [("live", "QQQ"), ("live", "SPY")]
        assert first_day in second["recap"] and second["plan_id"] != first["plan_id"]
        assert [r["asked"] for r in fewer["coverage"]] == ["QQQ"]
        again = await call(c, "prepare", signal=other, idea_id="trend", instruments=["QQQ"], refresh_data=True)
        assert len(market.calls) == len(reads) + 1 and "did not change" not in " ".join(again["warnings"])
        await call(c, "prepare", signal=other, idea_id="trend", instruments=["IWM"])
        assert market.calls[-1] == ("live", "IWM")  # not in the prices kept


async def test_the_persons_file_is_never_replaced_by_a_providers_prices(settings, tmp_path, market):
    market.live = {"FUND", "SPY"}
    async with Client(build_server(settings)) as c:
        await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"], idea_id="own")
        same = await call(c, "prepare", signal=RULE, instruments=["FUND"], idea_id="own")
        assert same["coverage"][0]["from"] == "your file"
        text = await refused(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="own")
        assert text.startswith("[invalid_argument]") and "another idea_id" in text
        text = await refused(c, "prepare", signal=RULE, idea_id="own", refresh_data=True)
        assert "give file" in text
    assert market.calls == []


async def test_an_instrument_without_prices_is_a_question(settings, market):
    market.live = {"SPY"}
    async with Client(build_server(settings)) as c:
        asked = await call(c, "prepare", signal=RULE, instruments=["SPY", "XXXX"], idea_id="i")
        assert (asked["state"], asked["plan_id"]) == ("questions", None)
        assert "XXXX" in asked["questions"][0] and "without it" in asked["questions"][0]
        reads = len(market.calls)
        ready = await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="i")
        assert ready["state"] == "ready" and len(market.calls) == reads  # what was read is used
        none = await call(c, "prepare", signal=RULE, instruments=["XXXX"], idea_id="j")
        assert none["plan_id"] is None and "without" not in none["questions"][0]
        assert (await refused(c, "prepare", signal=RULE, idea_id="new")).startswith("[invalid_argument]")
    assert nothing_ran(settings)


def row(recap, what):
    return next(line for line in recap.splitlines() if line.startswith(f"| {what} |"))


@pytest.mark.parametrize("args", [
    {"benchmark": "SPY"}, {"benchmark": " SPY "}, {"other_settings": {"hypothesis": {"benchmark": "SPY"}}},
    {"other_settings": {"hypothesis": {"benchmark": {"entity": "SPY"}}}},
    {"benchmark": "SPY", "other_settings": {"hypothesis": {"benchmark": "SPY"}, "evaluation": {"useful_gain": 0.02}}}])
async def test_what_to_beat_is_read_by_itself_and_not_bought(settings, market, args):
    market.live = {"QQQ", "SPY"}
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, instruments=["QQQ"], **args)
        assert row(plan["recap"], "Instruments") == "| Instruments | QQQ (SPY: only to compare) | you |"
        assert row(plan["recap"], "The question") == "| The question | does it beat SPY? | you |"
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        answer = (await finished(c, run_id))["answer"]
    assert sorted(name for _, name in market.calls) == ["QQQ", "SPY"]
    assert [q["question"] for q in answer["questions"]] == ["Does it beat SPY?", "Does it make money?"]


async def test_tries_kept_in_the_home_folder_are_not_ours(settings, market, monkeypatch, tmp_path):
    """A server keeps its own count, per client: quant-lab is told so, and does not look for tries of the same name."""
    from quant_lab import brief

    asked = []
    monkeypatch.setattr(brief, "_tried_in_the_usual_ledger", lambda family: asked.append(family) or True)
    market.live = {"SPY"}
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, instruments=["SPY"])
    assert plan["recap"] and asked == []


async def test_the_answer_says_what_simply_holding_made(settings, tmp_path):
    """Beside the return at the rule's average position: a model called that one "simply holding" (second bench)."""
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        status = await finished(c, run_id)
    assert "holding it at that average position" in status["text"] and "; simply holding it " in status["text"]


async def test_an_index_the_idea_buys_too_is_bought(settings, market):
    """Five funds, one of them the index to beat: quant-lab alone would leave it out of what is bought."""
    market.live = {"QQQ", "SPY"}
    async with Client(build_server(settings)) as c:
        both = await call(c, "prepare", signal=RULE, instruments=["QQQ", "SPY"], benchmark="SPY")
        itself = await call(c, "prepare", signal=RULE, instruments=["SPY"], benchmark="SPY", idea_id="itself")
    assert row(both["recap"], "Instruments") == "| Instruments | QQQ, SPY | you |"
    assert row(itself["recap"], "Instruments") == "| Instruments | SPY | you |"
    assert "does it beat SPY?" in both["recap"] and "does it beat SPY?" in itself["recap"]


async def test_a_version_may_add_or_drop_what_to_beat(settings, market):
    market.live = {"QQQ", "SPY"}
    async with Client(build_server(settings)) as c:
        first = await call(c, "prepare", signal=RULE, instruments=["QQQ"], idea_id="i")
        beat = await call(c, "prepare", signal=RULE, benchmark="SPY", idea_id="i")  # the instruments are remembered
        again = await call(c, "prepare", signal=RULE, idea_id="i")
        mine = await call(c, "prepare", signal=RULE, benchmark="SPY", brief={"decided": {"benchmark": "default"}}, idea_id="i")
    assert "SPY" not in first["recap"] and "does it beat SPY?" in beat["recap"]
    assert row(again["recap"], "Instruments") == "| Instruments | QQQ | you |" and "does it beat" not in again["recap"]
    assert row(mine["recap"], "The question").endswith("| default |")
    assert [name for _, name in market.calls].count("SPY") == 1  # read once for all the versions


async def test_nothing_to_beat_is_a_question(settings, tmp_path, market):
    market.live = {"QQQ"}
    async with Client(build_server(settings)) as c:
        absent = await call(c, "prepare", signal=RULE, instruments=["QQQ"], benchmark="SPY")
        one = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"], benchmark="SPY")
        for args, says in (({"benchmark": "SPY", "other_settings": {"hypothesis": {"benchmark": "QQQ"}}}, "two things to beat"),
                           ({"benchmark": " "}, "one ticker"), ({"benchmark": "../etc"}, "not a ticker"),
                           ({"other_settings": {"hypothesis": {"benchmark": ["SPY"]}}}, "one ticker")):
            assert says in await refused(c, "prepare", signal=RULE, instruments=["QQQ"], **args)
    for result, why in ((absent, "SPY"), (one, "the file does not hold it")):
        assert result["state"] == "questions" and result["plan_id"] is None
        (question,) = result["questions"]
        assert "No prices for SPY, which the idea must beat" in question and why in question
        assert {r["asked"]: r["found"] for r in result["coverage"]}["SPY"] is False
    assert "FUND" not in one["questions"][0]


async def test_a_file_may_hold_what_to_beat(settings, tmp_path):
    lines = ["date,instrument,close"]
    for name, step in (("FUND", 0.01), ("INDEX", 0.02)):
        lines += [f"{d.isoformat()},{name},{p}" for d, p in zip(DAYS, closes(len(DAYS), step), strict=True)]
    path = tmp_path / "both.csv"
    path.write_text("\n".join(lines) + "\n")
    async with Client(build_server(settings)) as c:
        named = await call(c, "prepare", signal=RULE, file=str(path), instruments=["FUND"], benchmark="INDEX")
        rest = await call(c, "prepare", signal=RULE, file=str(path), benchmark="INDEX", idea_id="rest")
    for plan in (named, rest):
        assert "| Instruments | FUND (INDEX: only to compare) |" in plan["recap"] and "does it beat INDEX?" in plan["recap"]


async def test_the_blocks_of_a_draft_are_bounded_in_the_schema(settings, market):
    async with Client(build_server(settings)) as c:
        schema = {t.name: t for t in await c.list_tools()}["backtest_prepare"].input_schema["properties"]
        for name in ("signal", "brief", "portfolio", "schedule", "other_settings", "columns"):
            block = next((s for s in schema[name].get("anyOf", ()) if s.get("type") == "object"), schema[name])
            assert block["maxProperties"] == 50 and block["propertyNames"]["maxLength"] == 200, name
        many = {f"k{i}": 1 for i in range(51)}
        assert "[draft" not in await refused(c, "prepare", signal=many, instruments=["SPY"])
        long = await refused(c, "prepare", signal={"model": {"name": "x" * 30_000}}, instruments=["SPY"])
    assert "longer than 20000 characters" in long and market.calls == []


async def test_a_missing_key_names_the_variable(settings, market):
    market.key = False
    async with Client(build_server(settings)) as c:
        text = await refused(c, "prepare", signal=RULE, instruments=["SPY"])
    assert text.startswith("[missing_key]") and "TIINGO_API_KEY" in text and KEY not in text


# --- the store first, and long reads ------------------------------------------------------------------------------


async def test_the_store_is_enough_when_it_holds_the_prices(settings, market):
    market.held = {"SPY", "QQQ"}
    market.key = False
    async with Client(build_server(settings, companies_store=PriceStore())) as c:
        plan = await call(c, "prepare", signal=RULE, instruments=["SPY", "QQQ"])
    assert plan["state"] == "ready" and {where for where, _ in market.calls} == {"store"}


async def test_many_live_instruments_ask_before_any_request(settings, market):
    names = [f"T{i}" for i in range(6)]
    market.live = set(names)
    settings = Settings(backtest_dir=settings.backtest_dir, backtest_live_warn=5)
    async with Client(build_server(settings)) as c:
        asked = await call(c, "prepare", signal=RULE, instruments=names, idea_id="many")
        assert asked["state"] == "questions" and asked["plan_id"] is None and market.calls == []
        assert "6 instruments" in asked["questions"][0] and "accept_slow" in asked["questions"][0]
        ready = await call(c, "prepare", signal=RULE, instruments=names, idea_id="many", accept_slow=True)
        assert ready["state"] == "ready" and len(market.calls) == 6


async def test_a_test_asked_again_counts_the_ideas_tried_since_under_other_names(settings, tmp_path):
    """The answer also says how many tests were recorded in all, and whether it was the first."""
    file = price_file(tmp_path)

    async def test(c, idea, days):
        plan = await call(c, "prepare", signal={"model": {"name": "rule", "params": {
            "long_when": f"close > average(close, {days})"}}}, file=file, instruments=["FUND"], idea_id=idea)
        run = await call(c, "run", plan_id=plan["plan_id"], confirmed=True)
        return plan, run, await finished(c, run["run_id"])

    async with Client(build_server(settings)) as c:
        first = await test(c, "trend", 5)
        assert "first test in this ledger" in first[2]["text"]
        for days in (6, 7, 8):
            await test(c, f"trend-{days}", days)
        plan, run, status = await test(c, "trend", 5)
        assert "4 tests in all" in plan["recap"] and (plan["try_number"], plan["new_try"]) == (1, False)
        assert run["state"] == "started" and run["run_id"] != first[1]["run_id"]
        assert "4 tests in all" in status["text"] and "first test in this ledger" not in status["text"]
        assert (await test(c, "trend", 5))[1]["run_id"] == run["run_id"]


# --- prices that stop early in the store ---------------------------------------------------------------------------

LISTED = [f"T{i}" for i in range(5)]


@pytest.fixture
def stale(market, tmp_path):
    """Five instruments in the store and at the provider. The store stopped loading T0 thirty days ago. Two live reads at
    most without a question: fewer than the list is long."""
    market.held, market.live, market.stopped = set(LISTED), set(LISTED), {"T0": 30}
    return Settings(backtest_dir=str(tmp_path / "root"), backtest_open=False, backtest_live_warn=2)


def live_reads(market):
    return sorted(name for where, name in market.calls if where == "live")


def last_price(market, name="T0"):
    return CAL.sessions_in_range(TODAY - timedelta(days=60), TODAY - timedelta(days=market.stopped[name] + 1))[-1].isoformat()


async def test_an_instrument_that_stops_early_in_the_store_is_looked_up_live_in_a_long_list(stale, market):
    market.days = 3000  # the store holds the others over all the years needed
    ask = {"signal": RULE, "instruments": LISTED, "start": (TODAY - timedelta(days=200)).isoformat()}
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        plan = await call(c, "prepare", **ask)
        assert live_reads(market) == ["T0"]  # one read, whatever the length of the list
        assert plan["state"] == "ready" and plan["warnings"] == []
        rows = {r["asked"]: r for r in plan["coverage"]}
        assert rows["T0"]["from"].startswith("read live") and rows["T1"]["from"].startswith("the store")
        assert "assumed return" not in plan["recap"]
        market.gone = {"T0"}  # it did leave the market: the provider has no more, so nothing is left to say
        plan = await call(c, "prepare", idea_id="gone", refresh_data=True, **ask)
        assert live_reads(market) == ["T0", "T0"] and "assumed return" in plan["recap"]
        assert not [w for w in plan["warnings"] if "T0" in w]


async def test_more_live_reads_than_agreed_ask_first_and_the_store_may_be_kept(stale, market):
    ask = {"signal": RULE, "instruments": LISTED, "idea_id": "many"}
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        asked = await call(c, "prepare", **ask)  # the store starts later than the first day asked: all five are read
        (question,) = asked["questions"]
        assert asked["state"] == "questions" and live_reads(market) == []
        assert "5 instruments would be read live" in question and "accept_slow" in question
        assert "store_only" in question and f"T0 ({last_price(market)})" in question and "T1" not in question
        kept = await call(c, "prepare", store_only=True, **ask)
        assert kept["state"] == "ready" and live_reads(market) == []
        (warning,) = kept["warnings"]
        assert f"T0 ({last_price(market)})" in warning and "not looked up live" in warning and "T1" not in warning
        assert kept["do_next"].startswith("First say the `warnings`")
        version = await call(c, "prepare", signal=RULE, idea_id="many", costs_bp=9)  # the same prices, the same doubt
        assert version["warnings"] == [warning] and live_reads(market) == []
        past = await call(c, "prepare", signal=RULE, idea_id="many", end=(TODAY - timedelta(days=45)).isoformat())
        assert past["warnings"] == []  # that test ends before the prices do
        read = await call(c, "prepare", accept_slow=True, refresh_data=True, **{**ask, "idea_id": "other"})
        assert live_reads(market) == LISTED and read["state"] == "ready"
        assert not [w for w in read["warnings"] if "T0" in w]


@pytest.mark.parametrize("why", ["store only", "no key", "refused"])
async def test_a_store_kept_without_a_live_look_names_what_stops_early(stale, market, monkeypatch, why):
    from market_data.adapters.tiingo import TiingoKeyError

    if why == "store only":
        stale = Settings(**{**vars(stale), "market_source": "store"})
    elif why == "no key":
        market.key = False
        monkeypatch.delenv("TIINGO_API_KEY")
    else:
        stale = Settings(**{**vars(stale), "backtest_live_warn": 40})
        market.refusal = TiingoKeyError("tiingo refused the key (HTTP 401)")
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        plan = await call(c, "prepare", signal=RULE, instruments=LISTED)
    assert plan["state"] == "ready" and plan["questions"] == []
    assert len(live_reads(market)) == (why == "refused")
    (warning,) = plan["warnings"]
    assert f"T0 ({last_price(market)})" in warning and "T1" not in warning
    assert {"store only": "its store only", "no key": "no key", "refused": "refused"}[why] in warning


async def test_a_failed_live_look_is_not_taken_for_an_answer(stale, market):
    """A provider that is down for a moment: asking again works, so the store's prices are not kept in its place."""
    stale = Settings(**{**vars(stale), "backtest_live_warn": 40})
    market.refusal = OSError("down")
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        text = await refused(c, "prepare", signal=RULE, instruments=LISTED, idea_id="i")
        assert text.startswith("[live_read_failed]")
        kept = await call(c, "prepare", signal=RULE, instruments=LISTED, idea_id="i", store_only=True)
        assert kept["state"] == "ready" and "T0" in kept["warnings"][0]


async def test_a_version_that_ends_after_the_stores_prices_looks_them_up(stale, market):
    market.days = 3000
    ask = {"signal": RULE, "idea_id": "i", "start": (TODAY - timedelta(days=300)).isoformat()}
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        early = await call(c, "prepare", instruments=LISTED, end=(TODAY - timedelta(days=60)).isoformat(), **ask)
        assert early["warnings"] == [] and live_reads(market) == []  # the store was enough
        await call(c, "prepare", end=TODAY.isoformat(), **ask)
        assert live_reads(market) == ["T0"]


async def test_the_question_says_why_so_many_are_read_and_how_to_avoid_it(stale, market):
    market.days = 3000
    ask = {"signal": RULE, "instruments": LISTED, "idea_id": "many"}
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        (question,) = (await call(c, "prepare", **ask))["questions"]
        assert "5 instruments would be read live, 4 of them only because" in question and "1980" in question
        assert "start date" in question and "6 years" in question
        assert live_reads(market) == []
        dated = await call(c, "prepare", start=(TODAY - timedelta(days=200)).isoformat(), **ask)
        assert dated["state"] == "ready" and live_reads(market) == ["T0"]  # as the question says
        market.live |= {"X0", "X1", "X2", "X3", "X4"}  # not in the store: no start date would avoid it
        (question,) = (await call(c, "prepare", signal=RULE, instruments=sorted(market.live - market.held)))["questions"]
        assert "5 instruments would be read live" in question and "start date" not in question


def test_the_sessions_before_a_delisting_are_quant_labs(monkeypatch):
    from quant_lab.backtest import sheet, universe

    assert universe.DelistingPolicy().stale_sessions == sheet.DelistingSpec().stale_sessions  # what a sheet gets
    rows = [SimpleNamespace(asked=n, found=True, last=date.fromisoformat(d))
            for n, d in (("T0", "2026-06-08"), ("T1", "2026-06-16"))]
    request = prepare_module.Request(idea_id="i", signal=RULE)
    assert [r.asked for r in prepare_module._stopped(rows, request, date(2026, 6, 17))] == ["T0"]
    monkeypatch.setattr(universe, "DelistingPolicy", lambda: SimpleNamespace(stale_sessions=6))
    assert prepare_module._stopped(rows, request, date(2026, 6, 17)) == []


@pytest.mark.parametrize("accept_slow", [True, False])
async def test_a_refresh_stopped_at_the_providers_limit_goes_on_where_it_was(stale, market, monkeypatch, accept_slow):
    """Everything is read again, once: by itself after the pause, or when the person asks again."""
    stale = Settings(**{**vars(stale), "backtest_live_warn": 40})
    monkeypatch.setattr(prepare_module, "LIMIT_RETRY_S", 0.2)
    ask = {"signal": RULE, "instruments": LISTED, "idea_id": "i", "accept_slow": accept_slow}
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        await call(c, "prepare", **ask)
        assert live_reads(market) == LISTED
        market.limit = 2
        if accept_slow:
            monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 0.1)
            reading = await call(c, "prepare", refresh_data=True, **ask)
            with anyio.fail_after(20):
                while not (await call(c, "status", plan_id=reading["plan_id"]))["note"]:
                    await anyio.sleep(0.05)
            market.limit = None
            with anyio.fail_after(30):
                while (now := await call(c, "status", plan_id=reading["plan_id"]))["state"] == "reading_prices":
                    await anyio.sleep(0.05)
        else:
            assert (await refused(c, "prepare", refresh_data=True, **ask)).startswith("[provider_limit]")
            market.limit = None
            now = await call(c, "prepare", refresh_data=True, **ask)
        assert now["state"] == "ready" and live_reads(market) == sorted(LISTED * 2)


async def test_a_refresh_takes_nothing_of_a_read_that_stopped_before_it(stale, market):
    stale = Settings(**{**vars(stale), "backtest_live_warn": 40})
    ask = {"signal": RULE, "instruments": LISTED, "idea_id": "i"}
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        market.limit = 2
        assert (await refused(c, "prepare", **ask)).startswith("[provider_limit]")
        market.limit = None
        assert (await call(c, "prepare", refresh_data=True, **ask))["state"] == "ready"
        assert live_reads(market) == ["T0", "T0", "T1", "T1", "T2", "T3", "T4"]


@pytest.mark.parametrize(("last", "others", "end", "early"), [
    ("2026-06-08", "2026-06-16", None, True),  # five sessions between the two: quant-lab takes it for delisted
    ("2026-06-09", "2026-06-16", None, False),
    ("2026-06-08", "2026-06-08", None, False),  # the whole store is nine days late: the test ends there
    ("2026-06-05", "2026-06-05", None, True),  # more than ten
    ("2026-06-08", "2026-06-16", "2026-06-10", False)])
def test_prices_stop_early_when_a_test_would_take_the_instrument_for_delisted(last, others, end, early):
    rows = [SimpleNamespace(asked="T0", found=True, last=date.fromisoformat(last)),
            SimpleNamespace(asked="T1", found=True, last=date.fromisoformat(others)),
            SimpleNamespace(asked="T2", found=False, last=None)]
    request = prepare_module.Request(idea_id="i", signal=RULE, end=end)
    assert ("T0" in [r.asked for r in prepare_module._stopped(rows, request, date(2026, 6, 17))]) is early


async def test_what_was_read_live_is_not_asked_again_beside_a_store(stale, market, monkeypatch):
    monkeypatch.setattr(prepare_module, "LIMIT_RETRY_S", 0.2)
    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 0.1)
    market.limit = 2  # the provider's limit is reached after two instruments
    async with Client(build_server(stale, companies_store=PriceStore())) as c:
        reading = await call(c, "prepare", signal=RULE, instruments=LISTED, idea_id="i", accept_slow=True)
        with anyio.fail_after(20):
            while not (await call(c, "status", plan_id=reading["plan_id"]))["note"]:
                await anyio.sleep(0.05)
        market.limit = None
        with anyio.fail_after(30):
            while (now := await call(c, "status", plan_id=reading["plan_id"]))["state"] == "reading_prices":
                await anyio.sleep(0.05)
        assert now["state"] == "ready" and live_reads(market) == LISTED
        monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 20)
        market.stopped["N"], market.held, market.live = 30, {*LISTED, "N"}, {*LISTED, "N"}
        more = await call(c, "prepare", signal=RULE, instruments=[*LISTED, "N"], idea_id="j")
        assert more["state"] == "ready" and live_reads(market) == ["N", *LISTED]  # read today already


async def test_a_long_read_goes_on_and_status_gives_the_recap(settings, market, monkeypatch):
    import threading

    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 0.2)
    market.live, opened = {"SPY"}, threading.Event()
    market.gate = lambda: opened.wait(20)
    async with Client(build_server(settings)) as c:
        reading = await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="slow")
        assert reading["state"] == "reading_prices" and reading["plan_id"].startswith("prep-")
        assert (await call(c, "status", plan_id=reading["plan_id"]))["state"] == "reading_prices"
        text = await refused(c, "run", plan_id=reading["plan_id"], confirmed=True)
        assert text.startswith("[not_confirmed]")
        opened.set()
        with anyio.fail_after(30):
            while (ready := await call(c, "status", plan_id=reading["plan_id"]))["state"] == "reading_prices":
                await anyio.sleep(0.05)
        assert ready["state"] == "ready" and ready["recap"]
        assert (await call(c, "status", plan_id=ready["plan_id"]))["state"] == "ready"
        assert (await refused(c, "status", plan_id="prep-" + "0" * 16)).startswith("[unknown_plan]")
    assert nothing_ran(settings)


async def test_a_read_at_the_providers_limit_goes_on_by_itself_once_accepted(settings, market, monkeypatch):
    names = ["A", "B", "C"]
    market.live, market.limit = set(names), 2
    monkeypatch.setattr(prepare_module, "LIMIT_RETRY_S", 0.3)
    async with Client(build_server(settings)) as c:
        text = await refused(c, "prepare", signal=RULE, instruments=names, idea_id="limit")
        assert text.startswith("[provider_limit]") and market.calls == [("live", "A"), ("live", "B")]
        monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 0.1)
        reading = await call(c, "prepare", signal=RULE, instruments=names, idea_id="limit", accept_slow=True)
        with anyio.fail_after(20):
            while not (now := await call(c, "status", plan_id=reading["plan_id"]))["note"]:
                await anyio.sleep(0.05)
        assert "limit" in now["note"]
        market.limit = 1
        with anyio.fail_after(30):
            while (now := await call(c, "status", plan_id=reading["plan_id"]))["state"] == "reading_prices":
                await anyio.sleep(0.05)
    assert now["state"] == "ready" and [n for _, n in market.calls] == names  # nothing was asked twice


# --- over HTTP ---------------------------------------------------------------------------------------------------

TOKENS = {who: f"t-{who}-" + "c" * 40 for who in ("alice", "bob", "reader")}


@pytest.fixture
def http(tmp_path, monkeypatch):
    """A server over HTTP rules, called as one client or another: the token is what the tools read."""
    shared = tmp_path / "shared"
    shared.mkdir()
    settings = Settings(
        transport="http", backtest_dir=str(tmp_path / "root"), backtest_data_dir=str(shared),
        tokens=",".join(f"{w}:{hash_token(t)}:{'read' if w == 'reader' else 'act'}" for w, t in TOKENS.items()))
    return SimpleNamespace(settings=settings, shared=shared, tmp=tmp_path)


async def test_one_client_never_sees_anothers(http):
    import socket
    import threading

    import uvicorn

    for who in ("alice", "bob"):
        (http.shared / who).mkdir()
        price_file(http.shared / who)
    price_file(http.shared / "bob", "bobs.csv")
    price_file(http.tmp, "private.csv")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = build_server(http.settings).http_app(path="/mcp")
    uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=uv.run, daemon=True)
    thread.start()
    try:
        while not uv.started:
            assert thread.is_alive()
            await anyio.sleep(0.02)
        url = f"http://127.0.0.1:{port}/mcp"
        async with (Client(url, auth=TOKENS["alice"]) as alice, Client(url, auth=TOKENS["bob"]) as bob,
                    Client(url, auth=TOKENS["reader"]) as reader):
            text = await refused(alice, "prepare", signal=RULE, file=str(http.tmp / "private.csv"), instruments=["F"])
            assert text.startswith("[file_not_allowed]")
            assert await refused(alice, "prepare", signal=RULE, file="../bob/bobs.csv", instruments=["F"]) == text
            idea = {"signal": RULE, "file": "prices.csv", "instruments": ["F"], "idea_id": "same"}
            plan = await call(alice, "prepare", **idea)
            for client in (bob, reader):
                text = await refused(client, "status", plan_id=plan["plan_id"])
                assert text.startswith("[unknown_plan]")
            assert (await refused(bob, "run", plan_id=plan["plan_id"], confirmed=True)).startswith("[unknown_plan]")
            assert {t.name for t in await reader.list_tools()} & {"backtest_prepare", "backtest_run"} == set()
            run_id = (await call(alice, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
            assert (await finished(alice, run_id))["state"] == "completed"
            report = await call(alice, "report", run_id=run_id)
            assert report["uri"] == f"backtest://{run_id}/report.html" and "path" not in report
            page = (await alice.read_resource(report["uri"]))[0]
            assert "<html" in page.text.lower() and str(http.tmp) not in page.text
            for client in (bob, reader):
                assert (await refused(client, "status", run_id=run_id)).startswith("[unknown_run]")
                assert (await refused(client, "report", run_id=run_id)).startswith("[unknown_run]")
                with pytest.raises(MCPError):
                    await client.read_resource(report["uri"])
            theirs = await call(bob, "prepare", **idea)  # the same idea of another client: no try of alice's counts
            assert (theirs["try_number"], theirs["new_try"]) == (1, True)
            assert (await call(alice, "prepare", **idea))["new_try"] is False
    finally:
        uv.should_exit = True
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(thread.join, 10)


# --- the server ----------------------------------------------------------------------------------------------------


async def test_without_the_extra_the_server_runs_without_the_tools(settings, monkeypatch):
    find = server_module.importlib.util.find_spec
    monkeypatch.setattr(server_module.importlib.util, "find_spec",
                        lambda name, *a: None if name == "quant_lab" else find(name, *a))
    async with Client(build_server(settings)) as c:
        info = (await c.call_tool("server_info", {})).data
        names = {t.name for t in await c.list_tools()}
    assert info["toolsets"]["backtest"] == "not installed" and not [n for n in names if n.startswith("backtest_")]


async def test_the_backtest_folder_is_created_at_start_and_said_once(settings, caplog):
    caplog.set_level(logging.INFO)
    async with Client(build_server(settings)) as c:
        assert (await c.call_tool("server_info", {})).data["toolsets"]["backtest"] == "enabled"
    assert Path(settings.backtest_dir).is_dir() and list(Path(settings.backtest_dir).iterdir()) == []
    assert [settings.backtest_dir in r.getMessage() for r in caplog.records].count(True) == 1


@pytest.mark.parametrize("why", ["Not a directory", "Read-only file system"])
async def test_a_folder_that_cannot_be_written_is_said_at_start(tmp_path, monkeypatch, why):
    folder = tmp_path / "file" / "backtest"
    if why == "Not a directory":
        folder.parent.write_text("a plain file")
    else:  # a container with a read-only root: the folder is there
        folder.mkdir(parents=True)

        def read_only(*a, **kw):
            raise OSError(errno.EROFS, why, str(kw.get("dir")))

        monkeypatch.setattr(plans_module.tempfile, "NamedTemporaryFile", read_only)
    async with Client(build_server(Settings(backtest_dir=str(folder)))) as c:
        status = (await c.call_tool("server_info", {})).data["toolsets"]["backtest"]
        assert not [t.name for t in await c.list_tools() if t.name.startswith("backtest_")]
    assert status.startswith("not available: ") and why in status and "MOF_BACKTEST_DIR" in status
    assert str(tmp_path) not in status


async def test_an_unexpected_failure_says_nothing_of_the_server(settings, tmp_path, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError(f"{KEY} at {tmp_path}")

    monkeypatch.setattr(prepare_module.Preparer, "_settle", broken)
    async with Client(build_server(settings)) as c:
        text = await refused(c, "prepare", signal=RULE, instruments=["SPY"])
    assert KEY not in text and str(tmp_path) not in text


async def test_the_descriptions_say_the_rules_in_plain_words(settings):
    server = build_server(settings)
    async with Client(server) as c:
        tools = {t.name: t for t in await c.list_tools() if t.name.startswith("backtest_")}
        assert (await c.call_tool("server_info", {})).data["toolsets"]["backtest"] == "enabled"
    assert set(tools) == {"backtest_prepare", "backtest_run", "backtest_status", "backtest_report"}
    for tool in tools.values():
        assert not [w for w in tool.description.split() if w.isupper() and len(w) > 3], tool.name  # no emphasis
    prepare = tools["backtest_prepare"].description
    for needle in ("every line of it", "brief.decided", '"default"', "Reason:", "idea_id", "API key"):
        assert needle in prepare, needle
    assert "said yes" in tools["backtest_run"].description
    assert "backtest_run" in server.instructions


def test_the_browser_gets_no_key_and_prints_nothing(monkeypatch, tmp_path):
    seen = {}

    def popen(command, **kw):
        seen.update(kw, command=command)
        return SimpleNamespace(wait=lambda timeout=None: 0)

    def broken(*a, **kw):
        raise FileNotFoundError

    monkeypatch.setenv("DISPLAY", ":0")
    with monkeypatch.context() as patched:
        patched.setattr(tools_module.subprocess, "Popen", popen)
        assert tools_module.open_in_browser(tmp_path / "report.html") is True
        patched.setattr(tools_module.subprocess, "Popen", broken)
        assert tools_module.open_in_browser(tmp_path / "report.html") is False
    assert seen["stdout"] == subprocess.DEVNULL and seen["env"]["DISPLAY"] == ":0"
    assert KEY not in str(seen)


@pytest.mark.parametrize(("browser", "wait", "opened"), [
    ("exit 0", 30, True), ("exit 1", 30, False), ("/bin/sleep 2", 0.3, None), (None, 30, False)])
def test_a_report_is_open_only_when_the_browser_says_so(monkeypatch, tmp_path, browser, wait, opened):
    """With real processes: a browser that takes the page, one that fails, one still starting, and none at all."""
    script = tmp_path / "browser"
    if browser is not None:
        script.write_text(f"#!/bin/sh\n{browser}\n")
        script.chmod(0o700)
    with monkeypatch.context() as patched:
        patched.setattr(tools_module, "BROWSER_WAIT_S", wait)
        for name in ("DISPLAY", "WAYLAND_DISPLAY"):
            patched.delenv(name, raising=False)
        patched.setenv("BROWSER", f"{script} %s")
        patched.setenv("PATH", str(tmp_path))  # no other browser is found
        assert tools_module.open_in_browser(tmp_path / "report.html") is opened


@pytest.mark.parametrize(("answer", "opened", "says"), [
    (True, True, "is open in their browser"), (None, False, "asked to open"), (False, False, "the path of the file")])
async def test_what_is_said_of_a_report(settings, tmp_path, monkeypatch, answer, opened, says):
    monkeypatch.setattr(tools_module, "open_in_browser", lambda page: answer)
    monkeypatch.setattr(tools_module, "_write_report", lambda store, run_id, pool: tmp_path / "report.html")
    async with Client(build_server(Settings(backtest_dir=settings.backtest_dir))) as c:
        report = await call(c, "report", run_id="0" * 16 + "-1")
    assert report["opened"] is opened and says in report["do_next"]
    assert ("is open" in report["do_next"]) is opened


async def test_over_http_the_model_reads_the_page_for_the_person(settings, tmp_path, monkeypatch):
    """A person cannot open a backtest:// address."""
    monkeypatch.setattr(tools_module, "_write_report", lambda store, run_id, pool: tmp_path / "report.html")
    monkeypatch.setattr(tools_module, "store_for", lambda settings, token: None)
    http_settings = Settings(transport="http", backtest_dir=settings.backtest_dir)
    async with Client(tools_module.build_backtest_toolset(http_settings, None, None, auth_enabled=False)) as c:
        report = (await c.call_tool("report", {"run_id": "0" * 16 + "-1"})).data
    said_next = report["do_next"]
    assert report["uri"].startswith("backtest://") and "Give the person this page" not in said_next
    assert "Read the resource" in said_next and "summarise" in said_next and "If you cannot read" in said_next


# --- after the review: the prices kept, the versions, what is said first --------------------------------------------


async def test_an_end_in_the_future_does_not_read_the_provider_each_time(settings, market, monkeypatch):
    market.live = {"SPY"}
    later = (TODAY + timedelta(days=300)).isoformat()
    async with Client(build_server(settings)) as c:
        first = await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="fut", end=later)
        again = await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="fut", end=later)
        await call(c, "prepare", signal=RULE, idea_id="fut")
        assert again["plan_id"] == first["plan_id"] and len(market.calls) == 1
        monkeypatch.setattr(prepare_module, "_today", lambda: TODAY + timedelta(days=7))
        await call(c, "prepare", signal=RULE, idea_id="fut", end=TODAY.isoformat())
        assert len(market.calls) == 1  # that day was read
        await call(c, "prepare", signal=RULE, idea_id="fut", end=later)
        assert len(market.calls) == 2  # a week more has traded, and the person asked for it
        await call(c, "prepare", signal=RULE, idea_id="fut")
        assert len(market.calls) == 2  # and that week was read, not the same days again


async def test_a_damaged_plan_does_not_block_its_idea(settings, market):
    market.live = {"SPY"}
    async with Client(build_server(settings)) as c:
        first = await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="t", costs_bp=5)
        plan = PlanStore(settings.backtest_dir, None).get(first["plan_id"])
        with (plan.data / "prices.parquet").open("ab") as f:
            f.write(b"x")
        assert (await refused(c, "status", plan_id=first["plan_id"])).startswith("[plan_changed]")
        again = await call(c, "prepare", signal=RULE, idea_id="t", costs_bp=5)  # the instruments are still known
        assert (again["state"], again["plan_id"], len(market.calls)) == ("ready", first["plan_id"], 1)  # read today
        assert again["try_number"] == first["try_number"] == 1
        assert (await call(c, "status", plan_id=first["plan_id"]))["state"] == "ready"


async def test_an_idea_without_its_id_is_warned_about(settings, tmp_path, market):
    market.live = {"SPY", "QQQ"}
    other = {"model": {"name": "rule", "params": {"long_when": "close > average(close, 9)"}}}
    async with Client(build_server(settings)) as c:
        first = await call(c, "prepare", signal=RULE, instruments=["SPY", "QQQ"], idea_id="trend")
        assert first["warnings"] == []
        lost = await call(c, "prepare", signal=other, instruments=["QQQ", "SPY"])
        assert len(lost["warnings"]) == 1 and "trend" in lost["warnings"][0] and "idea_id" in lost["warnings"][0]
        assert (await call(c, "prepare", signal=other, instruments=["QQQ"]))["warnings"] == []
        file = price_file(tmp_path)
        await call(c, "prepare", signal=RULE, file=file, instruments=["FUND"], idea_id="own")
        lost = await call(c, "prepare", signal=other, file=file, instruments=["FUND"])
        assert "own" in lost["warnings"][0]
        same = await call(c, "prepare", signal=other, file=file, instruments=["FUND"])  # the same request
        assert same["idea_id"] == lost["idea_id"]


async def test_a_new_name_on_the_same_prices_is_warned_about(settings, market):
    """The descriptions ask for a name each time: the usual way to lose the count of the earlier tries."""
    market.live = {"SPY", "QQQ"}
    other = {"model": {"name": "rule", "params": {"long_when": "close > average(close, 9)"}}}
    async with Client(build_server(settings)) as c:
        assert (await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="trend"))["warnings"] == []
        (warning,) = (await call(c, "prepare", signal=other, instruments=["SPY"], idea_id="trend-b"))["warnings"]
        assert "trend" in warning and "idea_id" in warning and "trend-b" not in warning
        assert (await call(c, "prepare", signal=RULE, idea_id="trend-b"))["warnings"] == []  # known by now
        assert (await call(c, "prepare", signal=other, idea_id="trend"))["warnings"] == []
        assert (await call(c, "prepare", signal=RULE, instruments=["QQQ"], idea_id="else"))["warnings"] == []


async def test_reading_again_counts_only_when_the_prices_changed(settings, market):
    market.live = {"SPY"}
    async with Client(build_server(settings)) as c:
        first = await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="r")
        same = await call(c, "prepare", signal=RULE, idea_id="r", refresh_data=True)
        assert same["plan_id"] == first["plan_id"] and len(market.calls) == 2
        assert "did not change" in " ".join(same["warnings"]) and "new try" not in " ".join(same["warnings"])
        market.step = 0.02  # corrected by the provider
        moved = await call(c, "prepare", signal=RULE, idea_id="r", refresh_data=True)
        assert moved["plan_id"] != first["plan_id"] and "new try" in " ".join(moved["warnings"])


async def test_a_file_that_changed_is_said_to_count(settings, tmp_path):
    async with Client(build_server(settings)) as c:
        ask = {"signal": RULE, "file": price_file(tmp_path), "instruments": ["FUND"], "idea_id": "own"}
        first = await call(c, "prepare", **ask)
        price_file(tmp_path, days=DAYS[:-3])
        changed = await call(c, "prepare", **ask)
        assert first["warnings"] == [] and changed["plan_id"] != first["plan_id"]
        assert "file changed" in changed["warnings"][0] and "new try" in changed["warnings"][0]
        assert (await call(c, "prepare", **ask))["warnings"] == []


async def test_warnings_are_said_before_the_recap(settings, tmp_path):
    async with Client(build_server(settings)) as c:
        prepare = {t.name: t for t in await c.list_tools()}["backtest_prepare"].description
        quiet = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"], idea_id="a")
        other = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
    assert "warnings" in prepare and prepare.index("`warnings`") < prepare.index("Copy `recap`")
    assert "warnings" not in quiet["do_next"]
    assert other["do_next"].index("`warnings`") < other["do_next"].index("`recap`")


def test_prices_are_read_from_early_enough_for_any_formula():
    start = date(2015, 1, 5)

    def days(signal):
        return (start - prepare_module._first_needed(start.isoformat(), signal)).days

    assert 6 * 365 <= days(RULE) <= 6 * 366
    nested = "average(average(close, 1250), 1250) > close"  # about 10 years of sessions
    assert days({"model": {"name": "rule", "params": {"long_when": nested}}}) > 10.5 * 365
    assert prepare_module._first_needed(None, RULE) == prepare_module.EARLIEST


async def test_the_coverage_of_a_long_list_is_counts_and_problems(settings, market):
    names = [f"T{i}" for i in range(31)]
    market.live = set(names)
    signal = {"model": {"name": "rule", "params": {"score": "change(close, 20)"}}}
    async with Client(build_server(settings)) as c:
        ask = {"signal": signal, "portfolio": {"top_k": {"k": 3}}, "accept_slow": True}
        long = await call(c, "prepare", instruments=names, idea_id="long", **ask)
        assert long["coverage"] == [] and long["coverage_counts"] == {"asked": 31, "found": 31}
        short = await call(c, "prepare", instruments=names[:30], idea_id="long", **ask)
        assert len(short["coverage"]) == 30
        asked = await call(c, "prepare", instruments=[*names, "XXXX"], idea_id="miss", **ask)
        assert [r["asked"] for r in asked["coverage"]] == ["XXXX"]
        assert asked["coverage_counts"] == {"asked": 32, "found": 31}


async def test_quitting_stops_a_test_and_the_status_says_so_first(settings, tmp_path):
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        started = await call(c, "run", plan_id=plan["plan_id"], confirmed=True)
        running = await call(c, "status", run_id=started["run_id"])
        if running["state"] == "running":
            assert "quit" in running["do_next"].lower()
    assert "quit" in started["do_next"].lower()


@pytest.mark.parametrize(("ask", "code"), [
    ({"signal": {"model": {"name": "rule", "params": {"score": "change(close, 5)"}}},
      "portfolio": {"top_k": {"k": 1}}}, "ranking_needs_names"),
    ({"signal": {"model": {"name": "rule", "params": {"long_when": "close > average(close, 900)"}}}},
     "history_too_short"),
])
async def test_what_quant_lab_refuses_reaches_the_client_with_its_code(settings, tmp_path, ask, code):
    async with Client(build_server(settings)) as c:
        text = await refused(c, "prepare", file=price_file(tmp_path), instruments=["FUND"], **ask)
    assert text.startswith(f"[{code}]") and nothing_ran(settings)


# --- a server for several clients ----------------------------------------------------------------------------------


@pytest.fixture
def shared_server(http, market, monkeypatch):
    """``ask(client, idea, names, **request)`` on one HTTP server's preparation, without the network."""
    import threading

    made, opened = [], threading.Event()

    def server(prices=None, **settings):
        preparer = prepare_module.Preparer(Settings(**{**vars(http.settings), **settings}), prices)
        made.append(preparer)

        def ask(client, idea, names=("SPY",), refresh=False, **request):
            return preparer.prepare(PlanStore(http.settings.backtest_dir, client), prepare_module.Request(
                idea_id=idea, signal=RULE, instruments=tuple(names), **request), refresh=refresh)

        ask.status = lambda client, read_id: preparer.status(PlanStore(http.settings.backtest_dir, client), read_id)
        return ask

    server.opened = opened
    market.live = {"SPY", "QQQ", "IWM"}
    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 0.3)
    yield server
    opened.set()
    for preparer in made:
        preparer.close()


def said(call, *args, **kw):
    with pytest.raises(ToolError) as exc:
        call(*args, **kw)
    return str(exc.value)


def settle(ask, client, read_id):
    until = time.monotonic() + 20
    while (now := ask.status(client, read_id))["state"] == "reading_prices":
        assert time.monotonic() < until
        time.sleep(0.05)
    return now


def test_one_client_does_not_take_every_read(shared_server, http, market):
    market.gate = lambda: shared_server.opened.wait(20)
    ask = shared_server()
    first = ask("alice", "a")
    assert first["state"] == "reading_prices"
    text = said(ask, "alice", "b", ["QQQ"])
    assert text.startswith("[backtest_busy]") and "backtest_status" in text
    for who in ("bob", "carol", "dave"):
        assert ask(who, "a")["state"] == "reading_prices"
    assert said(ask, "erin", "a").startswith("[backtest_busy]")  # four in all
    (http.shared / "erin").mkdir()
    price_file(http.shared / "erin")
    prepare_module.PREPARE_WAIT_S = 20  # restored by the fixture
    assert ask("erin", "own", ["F"], file="prices.csv")["state"] == "ready"  # a file asks nothing of the provider
    shared_server.opened.set()
    assert settle(ask, "alice", first["plan_id"])["state"] == "ready"
    assert ask("alice", "b", ["QQQ"])["state"] == "ready"


def test_a_read_from_the_store_takes_no_place(shared_server, http, market):
    market.gate = lambda: shared_server.opened.wait(20)
    market.held = {"IWM"}
    ask = shared_server(PriceStore())
    assert ask("alice", "a", ["SPY"])["state"] == "reading_prices"
    prepare_module.PREPARE_WAIT_S = 20
    assert ask("alice", "b", ["IWM"])["state"] == "ready"


def test_two_preparations_at_once_for_one_client(shared_server, monkeypatch):
    import threading

    ask, go, inside = shared_server(), threading.Event(), threading.Semaphore(0)
    real = prepare_module.Preparer._settle

    def slow(self, *args):
        inside.release()
        assert go.wait(20)
        return real(self, *args)

    monkeypatch.setattr(prepare_module.Preparer, "_settle", slow)
    def attempt(idea):
        try:
            ask("alice", idea)
        except ToolError as exc:  # one read live at a time for a client: the other is told so
            assert str(exc).startswith("[backtest_busy]")

    threads = [threading.Thread(target=attempt, args=(f"i{i}",)) for i in range(2)]
    for t in threads:
        t.start()
        assert inside.acquire(timeout=10)
    assert said(ask, "alice", "third").startswith("[backtest_busy]")
    go.set()
    assert ask("bob", "first")["idea_id"] == "first"
    for t in threads:
        t.join(20)


def test_a_client_reads_so_many_instruments_live_a_day(shared_server, market, monkeypatch):
    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 20)
    ask = shared_server(backtest_live_per_day=2)
    assert ask("alice", "a", ["SPY", "QQQ"])["state"] == "ready"
    text = said(ask, "alice", "b", ["IWM", "SPY"])
    assert text.startswith("[limit_exceeded]") and "2 a day" in text and len(market.calls) == 2
    assert ask("alice", "b", ["SPY"])["state"] == "ready"  # read already today
    assert said(ask, "alice", "a", ["SPY"], refresh=True).startswith("[limit_exceeded]")
    assert ask("bob", "a", ["SPY"])["state"] == "ready"
    later = datetime.now(UTC).date() + timedelta(days=1)
    monkeypatch.setattr(prepare_module, "_today", lambda: later)
    assert ask("alice", "c", ["SPY"])["state"] == "ready"


def test_a_read_that_goes_on_is_not_counted_twice(shared_server, market, monkeypatch):
    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 20)
    ask = shared_server(backtest_live_per_day=3)
    market.limit = 1
    assert said(ask, "alice", "a", ["SPY", "QQQ", "IWM"]).startswith("[provider_limit]")
    market.limit = None
    assert ask("alice", "a", ["SPY", "QQQ", "IWM"])["state"] == "ready"
    assert [n for _, n in market.calls] == ["SPY", "QQQ", "IWM"]


def test_a_retry_right_after_a_failure_reads_again(shared_server, market, monkeypatch):
    """The failed read is still being put away when the person asks again: they do not get its error a second time."""
    write = prepare_module._Read.write

    def slow(self, state):
        if state == "failed":
            time.sleep(0.5)
        write(self, state)

    monkeypatch.setattr(prepare_module._Read, "write", slow)
    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 20)
    ask = shared_server()
    market.limit = 1
    assert said(ask, "alice", "a", ["SPY", "QQQ"]).startswith("[provider_limit]")
    market.limit = None
    assert ask("alice", "a", ["SPY", "QQQ"])["state"] == "ready"
    assert [n for _, n in market.calls] == ["SPY", "QQQ"]


def test_a_days_reads_used_up_keep_the_store_and_say_so(shared_server, market, monkeypatch):
    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 20)
    market.held, market.stopped = {"SPY", "QQQ"}, {"QQQ": 30}
    ask = shared_server(PriceStore(), backtest_live_per_day=1)
    plan = ask("alice", "a", ["SPY", "QQQ"])
    assert plan["state"] == "ready" and live_reads(market) == []
    assert f"QQQ ({last_price(market, 'QQQ')})" in plan["warnings"][0] and "used up" in plan["warnings"][0]
    assert said(ask, "alice", "b", ["SPY", "QQQ", "IWM"]).startswith("[limit_exceeded]")  # the store has no IWM


@pytest.mark.parametrize("name", ["../../etc/passwd", "SPY\n\n**Warning**", "${TIINGO_API_KEY}", "a/b?token=1", "<b>",
                                  "A" * 70, ".SPY"])
def test_a_name_that_is_no_ticker_is_never_sent(shared_server, market, name):
    assert said(shared_server(), "alice", "a", ["SPY", name]).startswith("[invalid_argument]")
    assert market.calls == []


def test_a_list_too_long_is_refused(shared_server, http, market):
    ask = shared_server(backtest_max_instruments=2)
    assert said(ask, "alice", "a", ["SPY", "QQQ", "IWM"]).startswith("[too_many_instruments]")
    assert market.calls == []
    (http.shared / "alice").mkdir()
    rows = [f"{d},{n},{100 + i}" for n in "ABC" for i, d in enumerate(DAYS[:30])]
    (http.shared / "alice" / "many.csv").write_text("date,instrument,close\n" + "\n".join(rows) + "\n")
    text = said(lambda: prepare_module.Preparer(Settings(**{**vars(http.settings), "backtest_max_instruments": 2})).prepare(
        PlanStore(http.settings.backtest_dir, "alice"),
        prepare_module.Request(idea_id="f", signal=RULE, file="many.csv")))
    assert text.startswith("[too_many_instruments]")


async def test_the_prices_read_are_kept_once_and_the_read_removed(settings, market):
    market.live = {"SPY", "QQQ"}
    other = {"model": {"name": "rule", "params": {"long_when": "close > average(close, 9)"}}}
    async with Client(build_server(settings)) as c:
        for signal in (RULE, other):
            assert (await call(c, "prepare", signal=signal, instruments=["SPY"], idea_id="i"))["state"] == "ready"
        assert files(settings.backtest_dir, "local/reads/*") == []
        kept = files(settings.backtest_dir, "local/plans/*/data/prices.parquet")
        assert len(kept) == 2 and len({p.stat().st_ino for p in kept}) == 1
        missing = await call(c, "prepare", signal=RULE, instruments=["QQQ", "XXXX"], idea_id="j")
        assert missing["state"] == "questions" and len(files(settings.backtest_dir, "local/reads/*")) == 1
        assert (await call(c, "prepare", signal=RULE, instruments=["QQQ"], idea_id="j"))["state"] == "ready"
        assert files(settings.backtest_dir, "local/reads/*") == [] and len(market.calls) == 3


async def test_a_long_preparation_leaves_the_other_tools_free(settings, market, monkeypatch):
    import threading

    opened = threading.Event()
    market.live, market.gate = {"SPY"}, lambda: opened.wait(20)
    limiter = anyio.to_thread.current_default_thread_limiter()
    before, limiter.total_tokens = limiter.total_tokens, 1
    try:
        async with Client(build_server(settings)) as c, anyio.create_task_group() as tg:
            tg.start_soon(lambda: call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="slow"))
            while not market.calls:
                await anyio.sleep(0.02)
            assert limiter.borrowed_tokens == 0
            with anyio.fail_after(5):
                assert (await refused(c, "status", run_id="0" * 16 + "-1")).startswith("[unknown_run]")
            opened.set()
    finally:
        limiter.total_tokens = before


# --- the reviewer's minor points ------------------------------------------------------------------------------------


async def test_the_answer_is_named_apart_from_what_to_do(settings, tmp_path):
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        status = await finished(c, run_id)
        report = await call(c, "report", run_id=run_id)
        tools = {t.name: t for t in await c.list_tools()}
    for result in (plan, status, report):
        assert "next" not in result and result["do_next"]
    steps = status["answer"]["next"]
    assert steps and all(step["plain"][1:] in status["text"] for step in steps)  # said as quant-lab words them
    questions = [status["text"].index(q) for q in (*answer_lines(status["answer"]), "Can we conclude?", status["answer"]["conclusion"])]
    assert questions == sorted(questions)
    text = tools["backtest_status"].description
    assert "`text` is the answer, in order" in text and "try number" in text and "backtest_report" in text
    assert "answer.worst_fall" not in text  # not listed a second time
    assert tools["backtest_prepare"].annotations.idempotentHint is None  # refresh_data reads again


@pytest.mark.parametrize("params", [[1], "long_when", 3])
async def test_parameters_that_are_no_mapping_are_said(settings, market, params):
    async with Client(build_server(settings)) as c:
        text = await refused(c, "prepare", signal={"model": {"name": "rule", "params": params}}, instruments=["SPY"])
    assert text.startswith("[invalid_argument]") and "params" in text


async def test_a_run_reads_what_was_agreed_to_even_if_the_plan_is_saved_again(settings, tmp_path, monkeypatch):
    file, ask = price_file(tmp_path), {"signal": RULE, "instruments": ["FUND"], "idea_id": "a"}
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", file=file, **ask)
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        again = await call(c, "prepare", file=file, brief={"reason": "written after the yes"}, **ask)
        assert again["plan_id"] == plan["plan_id"]
        assert (await finished(c, run_id))["state"] == "completed"
    folder = files(settings.backtest_dir, f"local/runs/{run_id}")[0]
    assert "written after the yes" not in (folder / "out" / "sheet.yaml").read_text()
    kept = files(settings.backtest_dir, "local/plans/*/data/prices.parquet")[0]
    assert (folder / "plan" / "prices.parquet").stat().st_ino == kept.stat().st_ino  # a link, not a copy


def test_each_call_on_one_read_gets_its_own_plan(shared_server, market):
    market.gate = lambda: shared_server.opened.wait(20)
    ask = shared_server()
    first = ask("alice", "a", costs_bp=1.0)
    second = ask("alice", "a", costs_bp=2.0)
    assert first["plan_id"] != second["plan_id"] and len(market.calls) == 1
    assert ask("alice", "a", costs_bp=1.0)["plan_id"] == first["plan_id"]  # the same call is the same answer
    shared_server.opened.set()
    plans = [settle(ask, "alice", r["plan_id"]) for r in (first, second)]
    assert [p["state"] for p in plans] == ["ready", "ready"] and plans[0]["plan_id"] != plans[1]["plan_id"]
    assert "0.01 %" in plans[0]["recap"] and "0.02 %" in plans[1]["recap"]


def test_accepting_to_wait_counts_whoever_started_the_read(shared_server, market, monkeypatch):
    monkeypatch.setattr(prepare_module, "LIMIT_RETRY_S", 0.2)
    market.gate = lambda: shared_server.opened.wait(20)
    market.limit = 1
    ask = shared_server()
    assert ask("alice", "a", ["SPY", "QQQ"])["state"] == "reading_prices"
    accepted = ask("alice", "a", ["SPY", "QQQ"], accept_slow=True)
    shared_server.opened.set()
    time.sleep(0.6)
    market.limit = None
    assert settle(ask, "alice", accepted["plan_id"])["state"] == "ready"


def test_one_instrument_more_asks_for_that_one_only(shared_server, market, monkeypatch):
    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 20)
    ask = shared_server(backtest_live_per_day=3, backtest_live_warn=1)
    assert ask("alice", "a", ["SPY", "QQQ"], accept_slow=True)["state"] == "ready"
    assert ask("alice", "a", ["SPY", "QQQ", "IWM"])["state"] == "ready"  # one live, so no warning, within the day's 3
    assert [n for _, n in market.calls] == ["SPY", "QQQ", "IWM"]
    assert ask("alice", "b", ["IWM", "SPY"])["state"] == "ready" and len(market.calls) == 3  # another idea too
    assert ask("bob", "a", ["SPY"])["state"] == "ready" and len(market.calls) == 4  # another client's are its own


@pytest.mark.parametrize("body", ["{", "[]", "{}", '{"idea_id": "a", "state": "done"}',
                                  '{"idea_id": "a", "state": "done", "origin": {"instruments": 3}}'])
async def test_a_damaged_read_is_read_again(settings, market, body):
    market.live = {"SPY"}
    folder = Path(settings.backtest_dir) / "local" / "reads" / ("read-" + "0" * 16)
    folder.mkdir(parents=True)
    (folder / "read.json").write_text(body)
    asks = Path(settings.backtest_dir) / "local" / "asks"
    asks.mkdir()
    (asks / f"prep-{'0' * 16}.json").write_text(body)
    async with Client(build_server(settings)) as c:
        assert (await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="a"))["state"] == "ready"
        assert (await refused(c, "status", plan_id="prep-" + "0" * 16)).startswith("[unknown_plan]")


@pytest.mark.parametrize("asked", [None, {}, {"instruments": ["SPY"]}, 3])
async def test_a_plan_that_does_not_say_what_was_asked_is_a_new_read(settings, market, asked):
    market.live = {"SPY"}
    async with Client(build_server(settings)) as c:
        first = await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="a")
        record = PlanStore(settings.backtest_dir, None).get(first["plan_id"]).folder / "plan.json"
        body = json.loads(record.read_text())
        body["details"] = {} if asked is None else {"asked": asked}
        record.write_text(json.dumps(body))
        for idea in ({"idea_id": "a"}, {}):
            again = await call(c, "prepare", signal=RULE, instruments=["SPY"], **idea)
            assert again["state"] == "ready"
        record.write_text(json.dumps(body))
        assert (await refused(c, "prepare", signal=RULE, idea_id="b")).startswith("[invalid_argument]")


def test_an_error_hides_every_secret_of_the_server(monkeypatch, tmp_path):
    from quant_lab.errors import QuantLabError

    secrets = {"NTFY_TOKEN": "tok-abcdef", "PGPASSWORD": "hunter22", "S3_SECRET_ACCESS": "s3cr3t-value",
               "MOF_COMPANIES_CATALOG": "postgresql://reader:dbpass99@db.internal:5432/lake", "TIINGO_API_KEY": KEY}
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    said_text = " ".join(secrets.values()) + " or https://u:otherpass@host/x, at close / 2 in " + str(tmp_path)
    with pytest.raises(ToolError) as exc, prepare_module.coded(tmp_path):
        raise QuantLabError("live_read_failed", said_text)
    for hidden in (*secrets.values(), "dbpass99", "otherpass", str(tmp_path)):
        assert hidden not in str(exc.value)
    assert "close / 2" in str(exc.value)


# --- a status that waits a little -------------------------------------------------------------------------------------


@pytest.mark.parametrize("waits", [0.0, 30.0])
async def test_a_status_waits_for_the_end_of_a_test(settings, tmp_path, monkeypatch, waits):
    monkeypatch.setattr(tools_module, "STATUS_WAIT_S", waits)
    async with Client(build_server(settings)) as c:
        plan = await call(c, "prepare", signal=RULE, file=price_file(tmp_path), instruments=["FUND"])
        run_id = (await call(c, "run", plan_id=plan["plan_id"], confirmed=True))["run_id"]
        status = await call(c, "status", run_id=run_id)
        assert status["state"] == ("completed" if waits else "running")
        started = time.monotonic()
        if waits:
            await call(c, "status", run_id=run_id)
            assert time.monotonic() - started < 10  # nothing to wait for any more
        text = {t.name: t for t in await c.list_tools()}["backtest_status"].description
    assert "waits" in text and "call it again" in text


async def test_statuses_that_wait_hold_no_place(settings, market, monkeypatch):
    """More waiting calls than there are threads: another call is answered at once."""
    import threading

    opened = threading.Event()
    monkeypatch.setattr(prepare_module, "PREPARE_WAIT_S", 0.1)
    monkeypatch.setattr(tools_module, "STATUS_WAIT_S", 30.0)
    market.live, market.gate = {"SPY"}, lambda: opened.wait(30)
    seen = []
    async with Client(build_server(settings)) as c:
        reading = await call(c, "prepare", signal=RULE, instruments=["SPY"], idea_id="slow")

        async def wait():
            seen.append((await call(c, "status", plan_id=reading["plan_id"]))["state"])

        async with anyio.create_task_group() as tg:
            for _ in range(tools_module.THREADS + 4):
                tg.start_soon(wait)
            await anyio.sleep(1)
            assert seen == []
            with anyio.fail_after(5):
                assert (await refused(c, "status", run_id="0" * 16 + "-1")).startswith("[unknown_run]")
            opened.set()
    assert seen == ["ready"] * (tools_module.THREADS + 4)
