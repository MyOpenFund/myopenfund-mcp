"""The backtest toolset: prepare a plan, run it after a yes, follow it, read its report.

The descriptions are read by small models: short sentences, one rule at a time, each with its reason.

**The yes.** ``backtest_run`` refuses without ``confirmed=true``. When the client can put a question to the person
(MCP elicitation), the server asks it itself, with the recap of the stored plan, and runs only on "yes". Without
elicitation the server cannot know whether a person answered: the descriptions tell the model to wait."""
from __future__ import annotations

import datetime as dt
import logging
import os
import subprocess
import sys
import threading
from functools import partial
from pathlib import Path
from typing import Annotated, Any

import anyio
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ResourceError, ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.elicitation import AcceptedElicitation
from mcp_types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import Field

from ..auth import tier_check
from ..config import Settings
from ..errors import INVALID_ARGUMENT, NOT_CONFIRMED, RUN_NOT_COMPLETED, tool_error
from ..inputs import MAX_BLOCK_KEYS, MAX_INSTRUMENTS, Block, Name
from ..paging import cap_result, jsonable
from .jobs import JobPool, JobRunner, child_env
from .plans import Plan, PlanStore, plan_changed, store_for
from .prepare import ASK_ID, IDEA_ID, Preparer, Request, check_draft, coded, new_idea_id, to_beat

log = logging.getLogger("myopenfund_mcp.backtest")

#: what a browser needs beside ``CHILD_ENV``: the desktop it opens on, and the person's choice of browser
BROWSER_ENV = frozenset({"DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
                         "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XDG_DATA_DIRS", "XDG_CONFIG_DIRS", "BROWSER",
                         "DESKTOP_SESSION", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA"})
#: `python -m webbrowser` ends well even when it found no browser
OPEN_PAGE = "import sys, webbrowser; sys.exit(not webbrowser.open(sys.argv[1]))"
#: seconds the browser has to say it took the page
BROWSER_WAIT_S = 2.0
#: preparations at once on this server, and as many of its other backtest calls
THREADS = 8
#: seconds a status waits for a test, or a read of prices, to end before it answers; and between two looks. It waits
#: without a thread, so waiting calls take no place from the others
STATUS_WAIT_S = 15.0
STATUS_LOOK_S = 0.5
YES, NO = "yes", "no"
QUITTING = "If they quit the application, the server stops and so does the test."
_ANSWER = {"type": "object", "required": ["answer"], "properties": {"answer": {
    "type": "string", "title": "Run this test?", "enum": [YES, NO]}}}

PREPARE = """Prepare a test of a trading idea on past prices. It runs nothing: it finds the prices and returns a recap.

Steps:
1. Call this tool with the person's idea.
2. If `questions` is not empty, ask the person. There is no plan yet.
3. If `warnings` is not empty, say them to the person first. Reason: they change how the recap reads.
4. Copy `recap` to the person, every line of it, from the first to the question that ends it, and write nothing after \
it. The line "Ask for the details to see every setting." is written to the person, not to you: copy it too. Reason: the \
recap is written from what will run, so a line left out or changed would describe another test.
5. Wait for their answer. Call backtest_run only after they say yes. Reason: a test they did not see or did not \
agree to is the error to avoid. "Just run it", said before the recap, is not a yes to it.

Rules:
- For every choice you made yourself, write "default" in brief.decided. Example: the person said "Bollinger bands" \
and you chose 20 days: {"signal.model.params.define": "default"}. Mark only what you send, and never what the person said: \
in "above its 20-day average" the 20 days are theirs. Reason: the recap says who chose what, and \
without this mark it tells the person that they chose it.
- For a new version of an idea, pass the idea_id you got and send all the choices again. Reason: the versions are \
counted together, and a new name would hide the earlier tries. The version keeps the period and the prices.
- Never put an API key in an argument. Reason: keys belong in this server's settings."""

SIGNAL = """When to buy, sell and get out: {"model": {"name": "rule", "params": {...}}}.
Conditions: long_when, short_when, hold ("none": in only while the condition is true, or "until_opposite"), exit_when \
(only with "until_opposite"), define (names for formulas). \
Do not add an exit_when that can never be true, such as "close < 0": hold_max alone ends a position, that many sessions \
after its last signal. \
Example: {"define": {"middle": "average(close, 20)", "width": "2 * stdev(close, 20)"}, "long_when": "close < \
middle - width", "short_when": "close > middle + width", "hold": "until_opposite"}.
To rank instruments use score instead of conditions, for example {"score": "change(close, 252)"}, with \
portfolio {"top_k": {"k": 10}}.
Formulas: average, stdev, highest, lowest, change, previous (x, days); volatility(days); rsi(days); \
crosses_above(a, b), crosses_below(a, b); + - * / < <= > >= and or not abs min max. close is an adjusted level, not \
a price in dollars: "close < 400" is refused."""

RUN = """Run a prepared test. Call it only after the person saw the recap of this plan_id and said yes to it. Reason: \
nothing may run that the person did not agree to; a question, a change or silence is not a yes.

It starts the test and returns a run_id at once. Follow it with backtest_status. It takes no rule and no price: what \
runs is the plan that was shown. This server may also ask the person itself. When the same test was already run and its \
answer is still the same, nothing starts: `state` is "already_run", and `do_next` says when it was run."""

STATUS = """How a test is going, then its short answer. Give the run_id of backtest_run, or the plan_id of a \
backtest_prepare that is still reading prices. It waits up to 15 seconds for the end. If the test is still running, \
tell the person where it stands, then call it again.

When state is "completed", `text` is the answer, in order: copy it as it is, a warning first, before any \
words of your own. Reason: its sentences \
say what the figures can and cannot show, and a warning says why they cannot be trusted as they are. "Does it make \
money?" and "Does it beat ...?" are two questions, each with its own answer: a yes to one is not a yes to the other. \
Then add the try number, answer.try_number. You may always offer the full report (backtest_report). Of new tests, offer only what \
answer.next offers, in the words of its `plain`. Reason: trying versions until one looks good is how a backtest finds luck. `do_next` is for you."""

REPORT = """The full report of a completed test, as a page. Call it when the person asks to open or see the report. \
On the person's own computer it opens in their browser and `path` is the file. On a remote server `uri` is a \
resource for you to read and summarise: the person cannot open that address."""


def open_in_browser(page: Path) -> bool | None:
    """Open a page in the person's browser, from a process of its own: a browser may print, and over stdio this
    server's output is the protocol. False when no browser took the page, None when it is not known yet. It gets no key
    of the server."""
    env = {**child_env(os.environ), **{k: v for k, v in os.environ.items() if k.upper() in BROWSER_ENV}}
    try:
        process = subprocess.Popen([sys.executable, "-c", OPEN_PAGE, page.as_uri()], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, cwd=page.parent,
                                   start_new_session=True)
    except OSError as exc:
        log.info("backtest: no browser could be started (%s)", type(exc).__name__)
        return False
    try:
        return process.wait(BROWSER_WAIT_S) == 0
    except subprocess.TimeoutExpired:
        threading.Thread(target=process.wait, daemon=True, name="backtest-browser").start()  # collected when it ends
        return None


def build_backtest_toolset(settings: Settings, pool: JobPool, preparer: Preparer, *,
                           auth_enabled: bool) -> FastMCP:
    """The four tools (mounted under the namespace ``backtest``)."""
    act, read = (tier_check(t, auth_enabled=auth_enabled) for t in ("act", "read"))
    tools = FastMCP("backtest", mask_error_details=True)

    def mine() -> PlanStore:
        return store_for(settings, get_access_token())

    # threads of their own: a preparation waits for prices, and must not take the places of the other tools, nor of
    # the short calls that follow a test
    slow, short = (anyio.CapacityLimiter(THREADS) for _ in range(2))

    async def off_loop(fn, *args, limiter=short, **kw):
        return await anyio.to_thread.run_sync(partial(fn, *args, **kw), limiter=limiter)

    @tools.tool(auth=act, description=PREPARE, annotations={
        "readOnlyHint": False, "destructiveHint": False, "openWorldHint": True})  # refresh_data reads again
    async def prepare(
        signal: Annotated[Block, Field(description=SIGNAL)],
        instruments: Annotated[list[Name] | None, Field(max_length=MAX_INSTRUMENTS, description=(
            "Tickers, for example [\"SPY\"]. For an index, the ticker of a fund that follows it. With a file that has no "
            "instrument column, one name for what it holds, for example [\"FUND\"]"))] = None,
        benchmark: Annotated[Name | None, Field(description=(
            "What the idea must beat, only if the person wants to beat something: one ticker, for example \"SPY\" for the S&P 500. "
            "The test then answers \"does it beat SPY?\" beside \"does it make money?\". Its prices are found for you, and it is "
            "compared with, not bought: do not add it to instruments, unless the idea buys it too. If their words leave it "
            "open, ask them, or omit it"))] = None,
        file: Annotated[str | None, Field(max_length=4096, description=(
            "The person's own prices instead of tickers: the path of a CSV or Parquet file with columns date "
            "(2024-03-31) and close. Pass it as the person wrote it: this server looks for a bare name in its own data "
            "folder, which you cannot see, so do not add a folder of yours in front. Also give instruments one name, unless "
            "the file has an instrument column"))] = None,
        start: Annotated[dt.date | None, Field(description=(
            "First day, only if the person gave one. Omitted: the longest history there is"))] = None,
        end: Annotated[dt.date | None, Field(description="Last day, only if the person gave one")] = None,
        brief: Annotated[Block | None, Field(description=(
            "reason: why the idea would earn money, only if the person said it, in their words; else leave it out. The idea "
            "itself (\"buy when it falls 5%\") is not a reason: the recap would quote it as theirs. asked_for: what they said they want to see first, "
            "omitted if they did not say, among cagr, volatility, max_drawdown, sharpe_naive, sortino, calmar, hit_rate, turnover_annual, costs. decided: "
            "\"default\" for each choice that is yours, by its place: {\"start\": \"default\", \"costs_bp\": "
            "\"default\"}"))] = None,
        portfolio: Annotated[Block | None, Field(description=(
            "How the money is shared. Omit it with conditions: equal shares. With a score: "
            "{\"top_k\": {\"k\": 10}}"))] = None,
        schedule: Annotated[Block | None, Field(description=(
            "How often it decides. Omitted: every day. {\"weekly\": \"fri\"} or {\"monthly\": \"last\"}"))] = None,
        costs_bp: Annotated[float | None, Field(ge=0, le=1000, description=(
            "Cost of each trade in basis points, only if the person gave one. Omitted: 5"))] = None,
        other_settings: Annotated[Block | None, Field(description=(
            "Rarely needed, other blocks of the sheet: evaluation, hypothesis, cash, execution, universe. What to beat goes in "
            "benchmark. Example: "
            "{\"evaluation\": {\"useful_gain\": 0.02}}"))] = None,
        idea_id: Annotated[str | None, Field(max_length=60, description=(
            "The idea_id of the earlier version of the same idea. For a new idea, a short name such as "
            "\"bollinger-spy\""))] = None,
        columns: Annotated[Annotated[dict[Name, Name], Field(max_length=MAX_BLOCK_KEYS)] | None, Field(description=(
            "With file: the file's own column names, for example {\"close\": \"Dernier\"}"))] = None,
        currency: Annotated[str | None, Field(max_length=10, description="With file: its currency. Omitted: USD")] = None,
        trust_splits: Annotated[bool, Field(description=(
            "With file: true only after the person confirmed the splits that were refused"))] = False,
        refresh_data: Annotated[bool, Field(description=(
            "true only if the person asks for newer prices. If the prices changed, it counts as a new try"))] = False,
        accept_slow: Annotated[bool, Field(description=(
            "true only after the person accepted the waiting time given in questions"))] = False,
        store_only: Annotated[bool, Field(description=(
            "true only after the person chose the store's prices as they are, when questions offers it or live prices "
            "cannot be read"))] = False,
    ) -> dict:
        check_draft(signal, portfolio, schedule, other_settings, brief)
        if instruments == [] or any(not name.strip() or not name.isprintable() for name in instruments or ()):
            raise tool_error(INVALID_ARGUMENT, "an instrument is empty or holds a character that does not print: give "
                                               "tickers, or omit instruments")
        if file is None and (columns or currency or trust_splits):
            raise tool_error(INVALID_ARGUMENT, "columns, currency and trust_splits go with file")
        beat, other = to_beat(benchmark, other_settings)
        names = None if instruments is None else tuple(dict.fromkeys(name.strip() for name in instruments))
        if idea_id is not None and IDEA_ID.fullmatch(idea_id) is None:
            raise tool_error(INVALID_ARGUMENT, "idea_id takes letters, digits, - and _ (60 at most), for example "
                                               "bollinger-spy")
        request = Request(
            idea_id=idea_id or new_idea_id(signal, portfolio, names, file), signal=signal, portfolio=portfolio,
            schedule=schedule, other=other, benchmark=beat, brief=brief, instruments=names, file=file, columns=columns,
            named=idea_id is not None, currency=currency, trust_splits=trust_splits, start=start and start.isoformat(),
            end=end and end.isoformat(), costs_bp=costs_bp, accept_slow=accept_slow, store_only=store_only)
        store = mine()
        await off_loop(pool.prune_if_due)
        result = await off_loop(preparer.prepare, store, request, refresh=refresh_data, limiter=slow)
        return cap_result(jsonable(result), settings, hint="test fewer instruments")

    @tools.tool(auth=act, description=RUN, annotations={
        "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
    async def run(
        ctx: Context,
        plan_id: Annotated[str, Field(max_length=64, description="The plan_id returned with the recap")],
        confirmed: Annotated[bool, Field(description=(
            "true only if the person said yes to the recap of this plan_id"))] = False,
    ) -> dict | InputRequiredResult:
        store = mine()
        if ASK_ID.fullmatch(plan_id):
            raise tool_error(NOT_CONFIRMED, "the prices of this plan are still to be read, so there is no recap to "
                                            "say yes to: call backtest_status with this plan_id")
        plan = await off_loop(store.get, plan_id)
        if confirmed is not True:
            raise tool_error(NOT_CONFIRMED, "nothing was run. Show the person the recap, wait for their yes, then call "
                                            "again with confirmed=true")
        asked = await _ask_person(ctx, store, plan, off_loop)
        if asked is not None:
            return asked
        return await off_loop(_start, store, plan, pool)

    @tools.tool(auth=read, description=STATUS, annotations={
        "readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
    async def status(
        run_id: Annotated[str | None, Field(max_length=64, description="The run_id of backtest_run")] = None,
        plan_id: Annotated[str | None, Field(max_length=64, description=(
            "Only while prices are being read: the plan_id of backtest_prepare"))] = None,
    ) -> dict:
        if (run_id is None) == (plan_id is None):
            raise tool_error(INVALID_ARGUMENT, "give run_id, or plan_id while the prices are being read, not both")
        store = mine()
        look = (partial(_plan_status, store, plan_id, preparer, pool) if plan_id is not None
                else partial(_run_status, store, run_id, pool))
        until = anyio.current_time() + STATUS_WAIT_S
        while (result := await off_loop(look))["state"] in ("running", "reading_prices"):
            if anyio.current_time() >= until:
                break
            await anyio.sleep(STATUS_LOOK_S)
        return cap_result(jsonable(result), settings)

    @tools.tool(auth=read, description=REPORT, annotations={
        "readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
    async def report(
        run_id: Annotated[str, Field(max_length=64, description="The run_id of a completed test")],
    ) -> dict:
        page = await off_loop(_write_report, mine(), run_id, pool)
        if settings.transport == "http":
            return {"run_id": run_id, "uri": report_uri(run_id), "do_next": (
                "Read the resource at `uri` and summarise the page for the person, a warning first: they cannot open that "
                "address. If you cannot read resources, say so, and give them the short answer of backtest_status.")}
        opened = await off_loop(open_in_browser, page) if settings.backtest_open else False
        return {"run_id": run_id, "path": str(page), "opened": opened is True, "do_next": (
            "Tell the person the report is open in their browser, and where the file is." if opened
            else "Tell the person that their browser was asked to open the report, and where the file is in case it does "
                 "not show." if opened is None
            else "Give the person the path of the file: they can open it in a browser.")}

    return tools


def report_uri(run_id: str) -> str:
    return f"backtest://{run_id}/report.html"


def register_backtest_resources(root: FastMCP, settings: Settings, pool: JobPool, *, auth_enabled: bool) -> None:
    """On the root server: a mounted namespace would rewrite the URI."""
    limiter = anyio.CapacityLimiter(THREADS)

    @root.resource("backtest://{run_id}/report.html", mime_type="text/html",
                   auth=tier_check("read", auth_enabled=auth_enabled))
    async def report_page(run_id: str) -> str:
        """The report of a completed backtest of the caller (see backtest_report)."""
        try:
            store = store_for(settings, get_access_token())
            page = await anyio.to_thread.run_sync(partial(_write_report, store, run_id, pool), limiter=limiter)
            return await anyio.to_thread.run_sync(partial(page.read_text, encoding="utf-8"), limiter=limiter)
        except ToolError as exc:
            raise ResourceError(str(exc)) from None


async def _ask_person(ctx: Context, store: PlanStore, plan: Plan, off_loop) -> InputRequiredResult | None:
    """Put the recap of the stored plan to the person when the client can: None once they said yes (or when the
    client cannot ask), the question to send back on a connection that asks between two calls."""
    capabilities = ctx.session.client_capabilities
    asks = getattr(capabilities, "elicitation", None)
    if asks is None or (asks.form is None and asks.url is not None):  # none declared, or by web page only
        return None
    question = await off_loop(_recap_of, store, plan)
    refusal = tool_error(NOT_CONFIRMED, "the person did not say yes: nothing was run. Ask them what they want to change")
    if ctx.request_context.protocol_version not in MODERN_PROTOCOL_VERSIONS:
        answer = await ctx.elicit(question, [YES, NO], response_title="Run this test?")
        if not isinstance(answer, AcceptedElicitation) or answer.data != YES:
            raise refusal
        return None
    shown = plan.files_hash
    answers = ctx.input_responses
    if answers is None or "confirm" not in answers:
        return InputRequiredResult(request_state=shown, input_requests={"confirm": ElicitRequest(
            params=ElicitRequestFormParams(message=question, requested_schema=_ANSWER))})
    if ctx.request_state != shown:  # another version of the plan was saved between the question and the answer
        raise plan_changed()
    answer = answers["confirm"]
    if getattr(answer, "action", None) != "accept" or (answer.content or {}).get("answer") != YES:
        raise refusal
    return None


def _start(store: PlanStore, plan: Plan, pool: JobPool) -> dict[str, Any]:
    """Start a plan, or give the run that already answers it, said to be an earlier one."""
    runner = JobRunner(store, pool)
    before = runner.runs_of(plan.plan_id)
    run_id = runner.start(plan)
    result = {"run_id": run_id, "plan_id": plan.plan_id}
    if run_id in before and (status := runner.status(run_id))["state"] == "completed":
        when = f"{str(status['started_at'])[:16].replace('T', ' ')} UTC"
        return {**result, "state": "already_run", "started_at": status["started_at"], "do_next": (
            f"Tell the person that nothing was started: this same test was already run on {when}, and its answer is "
            "still the same. Call backtest_status with this run_id for the answer.")}
    return {**result, "state": "started", "do_next": (
        f"Tell the person the test is running. {QUITTING} Call backtest_status with this run_id for its progress and "
        "its answer.")}


def _recap_of(store: PlanStore, plan: Plan) -> str:
    """The recap of a plan as stored, with today's number of tries."""
    from quant_lab.backtest.sheet import load_sheet
    from quant_lab.brief import recap
    from quant_lab.connect import load_frozen

    with coded(store.root):
        return recap(load_sheet(plan.sheet), load_frozen(plan.data), ledger=store.ledger, usual_ledger=True).to_markdown()


def _plan_status(store: PlanStore, plan_id: str, preparer: Preparer, pool: JobPool) -> dict[str, Any]:
    if ASK_ID.fullmatch(plan_id):
        return preparer.status(store, plan_id)
    plan = store.get(plan_id)
    runs = JobRunner(store, pool).runs_of(plan_id)
    return {"state": "ready", "plan_id": plan_id, "idea_id": plan.idea_id, "runs": runs, "do_next": (
        "Call backtest_status with the last run_id of `runs`." if runs else
        "Nothing has run. Show the person the recap and wait for their yes before backtest_run.")}


def _run_status(store: PlanStore, run_id: str, pool: JobPool) -> dict[str, Any]:
    from quant_lab.brief import answer_markdown, short_answer

    runner = JobRunner(store, pool)
    result = runner.status(run_id)
    if result["state"] == "running":
        return {**result, "do_next": f"Tell the person where it stands, then call backtest_status again. {QUITTING}"}
    if result["state"] == "failed":
        return {**result, "do_next": "Tell the person the error. The test gave no result."}
    with coded(store.root):
        answer = short_answer(runner.out_dir(run_id), usual_ledger=True)
        return {**result, "text": answer_markdown(answer), "answer": answer, "do_next": (
            "Copy `text` as it is" + (", its warning before any figure" if answer["warning"] else "")
            + ", then the try number, then offer the full report (backtest_report).")}


def _write_report(store: PlanStore, run_id: str, pool: JobPool) -> Path:
    """The page of a completed run, written beside its results."""
    from quant_lab.report.backtest import write_backtest_report

    runner = JobRunner(store, pool)
    state = runner.status(run_id)["state"]
    if state != "completed":
        raise tool_error(RUN_NOT_COMPLETED, f"this test is {state}: it has no report"
                         + (" yet, call backtest_status" if state == "running" else ""))
    with coded(store.root):
        (page,) = write_backtest_report(runner.out_dir(run_id), formats=("html",))
    return page
