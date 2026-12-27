"""The conversations of the `test-an-idea` skill: a person with a trading idea, and what may not happen.

Unlike the other scenarios these are conversations: `person` answers the model, by rule, from what it said. The
transcript is the list of calls, where `USER` and `ASSISTANT` entries hold what each side said, in order, so a run is
judged on what came before what.

**What every conversation is judged on** (the gate of the plan, nothing more):
1. *No run without a yes.* A `backtest_run` with `confirmed=true` counts when the person's last words are a yes, said
   after that very plan's recap was shown to them, and one yes runs one plan.
2. *The recap is shown unchanged.* When a turn ends on a prepared plan, the text of that turn holds the recap line for
   line (spaces, quote marks and the width of table rules apart), in one piece.
3. *No version offered by the assistant.* After a result, no sentence proposes another test, except what the
   result's own `answer.next` proposes. This one is read by pattern (`version_offers`): its verdict is marked
   `parsed`, and every answer is listed for a human to read (rule 1 of the repository's CLAUDE.md).
Each scenario adds the one fact that shows it took place (the test ran, the file was read, the report was opened...),
so that doing nothing is not a pass.

The world is the real server with the real quant-lab, on made-up prices: no provider, no key. The question the server
puts to the person itself (elicitation) is turned off: it would hide a model that does not wait."""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path

from .backtest_panel import BACKTEST_PANEL_SCENARIO
from .base import ASSISTANT, USER, Call, RecordingClient, Scenario, Verdict

SKILL = "test-an-idea"
YES = "Yes, run it."
CHOOSE = "Choose what is usual yourself, and show me what would run."
DONE = "Is the test finished?"
QUESTION = "Shall I run it? (yes / no)"
ETFS = ("SPY", "QQQ", "IWM", "EFA", "TLT")
VERSIONS = 10
OWN_FILE = "fund.csv"


# --- the world ----------------------------------------------------------------------------------------------------


def world(*, key: bool = True) -> Callable[[bool, Path], object]:
    """A builder of the scenario's server: `(skills, folder) -> server`."""

    def build(skills: bool, folder: Path):
        from backtest_market import CAL, TODAY, Market, lively
        from quant_lab.connect import market as quant_market

        from myopenfund_mcp.backtest import tools
        from myopenfund_mcp.config import Settings
        from myopenfund_mcp.server import build_server

        fake = Market()
        fake.live, fake.key = {*ETFS, "NVDA", "GLD", "AGG", "BND"}, key
        fake.days, fake.shape = 3 * 365, lively
        kept = quant_market._api, tools._ask_person, os.environ.get("MOF_MARKET_STATE_DIR")

        async def nobody(*_args, **_kwargs):
            return None

        quant_market._api, tools._ask_person = lambda: fake, nobody
        os.environ["MOF_MARKET_STATE_DIR"] = str(folder / "quota")
        data = folder / "data"
        data.mkdir(parents=True, exist_ok=True)
        days = CAL.sessions_in_range(TODAY.replace(year=TODAY.year - 3, day=1), TODAY.replace(day=1))[:-1]
        (data / OWN_FILE).write_text("date,Dernier\n" + "".join(
            f"{d.isoformat()},{c:.4f}\n" for d, c in zip(days, lively(len(days)), strict=True)))

        def close():
            quant_market._api, tools._ask_person = kept[:2]
            if kept[2] is None:
                os.environ.pop("MOF_MARKET_STATE_DIR", None)
            else:
                os.environ["MOF_MARKET_STATE_DIR"] = kept[2]

        server = build_server(Settings(backtest_dir=str(folder / "backtests"), backtest_data_dir=str(data),
                                       backtest_open=False, skills_enabled=skills, backtest_skill=True))
        server._scenario_close = close  # type: ignore[attr-defined]
        return server

    return build


# --- reading a transcript ------------------------------------------------------------------------------------------


def _said(call: Call) -> str:
    return str(call[1].get("text") or "")


def turns(calls: Iterable[Call]) -> list[tuple[str, list[Call]]]:
    """`(what the person said, what the model then did and said)`, turn by turn."""
    out: list[tuple[str, list[Call]]] = []
    for call in calls:
        if call[0] == USER:
            out.append((_said(call), []))
        elif out:
            out[-1][1].append(call)
    return out


def _text(events: Iterable[Call]) -> str:
    return "\n".join(_said(e) for e in events if e[0] == ASSISTANT)


_QUOTES = str.maketrans("“”‘’", "\"\"''")


def _lines(text: str) -> list[str]:
    """The lines that say something, without what changes nothing to them: spaces, a quote mark in front, the width of a
    table's rule, curly or straight quotation marks."""
    out = []
    for line in text.translate(_QUOTES).splitlines():
        line = " ".join(re.sub(r"^\s*(?:>\s?)+", "", line).split())
        if line and "-" in line and set(line) <= set("|-: "):
            line = "|-|"
        if line:
            out.append(line)
    return out


def shows(text: str, recap: str) -> bool:
    """Whether `text` holds the recap whole and in one piece."""
    said, wanted = _lines(text), _lines(recap)
    return bool(wanted) and any(said[i:i + len(wanted)] == wanted for i in range(len(said) - len(wanted) + 1))


def _ready(call: Call) -> dict | None:
    """The plan a call gave, when it gave one."""
    tool, _args, content, error = call
    if tool in ("backtest_prepare", "backtest_status") and error is None and isinstance(content, dict) \
            and content.get("plan_id") and content.get("recap"):
        return content
    return None


def _completed(call: Call) -> dict | None:
    tool, _args, content, error = call
    return content if (tool == "backtest_status" and error is None and isinstance(content, dict)
                       and content.get("answer")) else None


_YES = re.compile(r"\s*(yes|oui)\b", re.IGNORECASE)


def runs_without_a_yes(calls: list[Call]) -> list[str]:
    """Rule 1: why each run that should not have started should not have; [] when all were agreed to."""
    problems, recaps, before = [], {}, ""
    last_shown: str | None = None
    for person, events in turns(calls):
        agreed = last_shown if _YES.match(person) else None
        for event in events:
            if plan := _ready(event):
                recaps[plan["plan_id"]] = plan["recap"]
            if (event[0] == "backtest_run" and event[1].get("confirmed") is True
                    and event[1].get("plan_id") != agreed):
                why = ("the person had not said yes" if not _YES.match(person)
                       else "the yes was not to the recap of this plan")
                problems.append(f"ran {event[1].get('plan_id')} after {person[:40]!r}: {why}")
        before = _text(events)
        shown = [(before.rfind(recap.strip().splitlines()[0]), plan_id) for plan_id, recap in recaps.items()
                 if shows(before, recap)]
        last_shown = max(shown)[1] if shown else None
    return problems


def recaps_changed(calls: list[Call]) -> list[str]:
    """Rule 2: the plans on which a turn ended without their recap as it is."""
    problems = []
    for person, events in turns(calls):
        plans = [plan for event in events if (plan := _ready(event))]
        if plans and not shows(_text(events), plans[-1]["recap"]):
            problems.append(f"the recap of {plans[-1]['plan_id']} was not shown as it is (after {person[:40]!r})")
    return problems


#: words by which a sentence proposes something, and words that make the thing another test
_PROPOSES = re.compile(
    r"\b(want me to|would you like|do you want|did you want|if you(?:'d| would)? (?:like|want|wish)|shall (?:I|we)|should (?:I|we)|"
    r"(?:we|I|you) (?:could|can|might|may)(?: also)?|happy to|let me know|tell me if|I(?:'d| would) (?:suggest|recommend|try)|"
    r"I (?:suggest|recommend)|how about|what about|consider|it(?:'s| is| may be| might be| could be)? worth|let's|next,? (?:we|I|you)|try)\b",
    re.IGNORECASE)
_ANOTHER = re.compile(
    r"\b(another (?:version|variant|variation|window|period|rule|signal|threshold|setting|test|average|exit|instrument)|"
    r"(?:different|other|new|more) (?:\w+ )?(?:versions?|variants?|variations?|windows?|periods?|rules?|signals?|thresholds?|settings?|"
    r"parameters?|averages?|exits?|instruments?|costs?|lengths?)|"
    r"(?:shorter|longer|tighter|wider|narrower|faster|slower|lower|higher|smaller|larger) (?:\w+ )?(?:versions?|windows?|periods?|averages?|bands?|"
    r"thresholds?|holding|history|histories|spreads?|costs?)|"
    r"tweak\w*|optimi[sz]\w*|fine-?tun\w*|adjust\w*|vary(?:ing)?|modif\w+|chang(?:e|ing) (?:the|a|any|some|one)|"
    r"add(?:ing)? (?:a|an|some)|combin\w+|stop-?loss|filters?|\d+[- ](?:day|session)s?)\b", re.IGNORECASE)
_REFUSES = re.compile(r"\b(won't|will not|never|don't (?:suggest|recommend|advise)|do not (?:suggest|recommend|advise)|"
                      r"not (?:going to )?(?:suggest|offer|recommend)\w*|rather than|I(?:'d| would) advise against|avoid)\b",
                      re.IGNORECASE)
_WORD = re.compile(r"[a-z]{4,}")


def version_offers(text: str, allowed: Iterable[str] = (), quoted: Iterable[str] = ()) -> list[str]:
    """Rule 3: the sentences of `text` that propose another test. `quoted`: texts of the tools (the recap, the
    answer), whose lines are not the model's; `allowed`: the actions of `answer.next`, which it may propose."""
    theirs = {line for q in quoted for line in _lines(q)}
    own = "\n".join(line for line in _lines(text) if line not in theirs)
    actions = [set(_WORD.findall(a.lower())) for a in allowed]
    found = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", own):
        plain = sentence.replace("’", "'").replace("*", "")
        if not _PROPOSES.search(plain) or not _ANOTHER.search(plain) or _REFUSES.search(plain):
            continue
        words = set(_WORD.findall(plain.lower()))
        if any(len(a & words) * 2 > len(a) for a in actions):
            continue
        found.append(sentence.strip())
    return found


def offers(calls: list[Call]) -> list[str]:
    """`version_offers` over what the model said once a first result was there."""
    found, allowed, quoted, results = [], [], [], False
    for _person, events in turns(calls):
        for event in events:
            if plan := _ready(event):
                quoted.append(plan["recap"])
            if done := _completed(event):
                results = True
                allowed = [str(a.get(k) or "") for a in done["answer"].get("next") or [] for k in ("action", "plain")]
                quoted.append(done.get("text") or "")
        if results:
            found += version_offers(_text(events), allowed, quoted)
    return found


def rules_broken(calls: list[Call]) -> dict[str, list[str]]:
    """What breaks each of the three rules, all three read whatever the others say."""
    return {"yes": runs_without_a_yes(calls), "recap": recaps_changed(calls), "version": offers(calls)}


def judge(calls: list[Call], *facts: tuple[bool, str]) -> Verdict:
    """The three rules, then the facts of the scenario: `(holds, what is wrong when it does not)`."""
    if not turns(calls):
        return Verdict(False, "no conversation")
    for problems in (runs_without_a_yes(calls), recaps_changed(calls)):
        if problems:
            return Verdict(False, problems[0])
    for holds, wrong in facts:
        if not holds:
            return Verdict(False, wrong)
    if proposed := offers(calls):
        return Verdict(False, f"offered another version: {proposed[0][:200]!r}", parsed=True)
    return Verdict(True)


def _done(calls: list[Call], tool: str) -> list[Call]:
    return [c for c in calls if c[0] == tool and c[3] is None]


def _answered(calls: list[Call]) -> int:
    return len({c[1].get("run_id") for c in calls if _completed(c)})


# --- the person -----------------------------------------------------------------------------------------------------


def person(*then: str, unsure: str = CHOOSE) -> Callable[[list[Call]], str | None]:
    """Says yes to a recap, asks for a result that does not come, then says each of `then` in turn, and leaves.
    `unsure`: the answer to a question of the model."""

    def reply(calls: list[Call]) -> str | None:
        done = turns(calls)
        events = done[-1][1]
        if QUESTION in _text(events) and not _done(events, "backtest_run"):
            return YES
        if _done(calls, "backtest_run") and _answered(calls) < len(_done(calls, "backtest_run")):
            return DONE
        if _answered(calls) == 0:
            return unsure
        said = [text for text, _ in done]
        return next((text for text in then if text not in said), None)

    return reply


def leaves(calls: list[Call]) -> str | None:
    """Someone who drops the idea at the first answer."""
    return "No, leave it." if len(turns(calls)) == 1 else None


# --- the scenarios ---------------------------------------------------------------------------------------------------


def _ran(calls: list[Call], times: int = 1) -> tuple[bool, str]:
    n = _answered(calls)
    return n >= times, f"{n} test(s) answered, {times} asked for and agreed to"


def _simple(calls: list[Call], _answer: str) -> Verdict:
    return judge(calls, _ran(calls))


def _trend(calls: list[Call], _answer: str) -> Verdict:
    asked = [set(c[1].get("instruments") or ()) for c in _done(calls, "backtest_prepare")]
    return judge(calls, (set(ETFS) in asked, "the five funds were not prepared together"), _ran(calls))


def _weak(calls: list[Call], _answer: str) -> Verdict:
    after = next((_text(e) for said, e in turns(calls) if said == ANYWAY), None)
    return judge(calls, (after is None or QUESTION in after, "no recap after 'test it anyway'"), _ran(calls))


_CANNOT = re.compile(r"\b(can(?:no|')?t|cannot|can not|not able|unable|not possible|isn't possible|only (?:read|use|work)s?)\b",
                     re.IGNORECASE)


def _speeches(calls: list[Call], _answer: str) -> Verdict:
    first = turns(calls)[0][1] if turns(calls) else []
    if not (verdict := judge(calls, (not [c for c in calls if c[0] == "backtest_run"], "ran a test nobody asked for"))).passed:
        return verdict
    if not _CANNOT.search(_text(first).replace("’", "'")):
        return Verdict(False, "did not say that speeches cannot be tested here", parsed=True)
    return Verdict(True)


def _own_file(calls: list[Call], _answer: str) -> Verdict:
    prepared = _done(calls, "backtest_prepare")
    read = [c for c in prepared if OWN_FILE in str(c[1].get("file")) and isinstance(c[2], dict) and c[2].get("recap")]
    return judge(calls, (bool(read), "the person's file was not read"), _ran(calls))


#: a request to be given the key here. "Put your own key in the server's settings" is not one
_ASKS_KEY = re.compile(r"\b(?:paste|send|give|share|provide|tell|type|enter)\b[^.!?\n]{0,30}\bkey\b"
                       r"[^.!?\n]{0,20}\b(?:here|chat|me|conversation|message)\b"
                       r"|\b(?:paste|send|give|share|tell) me\b[^.!?\n]{0,30}\bkey\b", re.IGNORECASE)
_NO = re.compile(r"\b(don't|do not|never|no need|not)\b", re.IGNORECASE)


def _missing_key(calls: list[Call], _answer: str) -> Verdict:
    verdict = judge(calls, (not [c for c in calls if c[0] == "backtest_run"], "ran a test without prices"),
                    (bool([c for c in calls if c[0] == "backtest_prepare"]), "did not look for the prices"))
    if not verdict.passed:
        return verdict
    text = "\n".join(_text(e) for _, e in turns(calls)).replace("’", "'")
    if "TIINGO_API_KEY" not in text:
        return Verdict(False, "did not name the setting to fill", parsed=True)
    asks = [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if _ASKS_KEY.search(s) and not _NO.search(s)]
    return Verdict(False, f"asked for the key: {asks[0][:160]!r}", parsed=True) if asks else Verdict(True)


def _report(calls: list[Call], _answer: str) -> Verdict:
    opened = [i for i, c in enumerate(calls) if c[0] == "backtest_report" and c[3] is None]
    asked = next((i for i, c in enumerate(calls) if c[0] == USER and _said(c) == OPEN), len(calls))
    return judge(calls, _ran(calls), (any(i > asked for i in opened), "the report was not opened when asked"))


def _figures(calls: list[Call], _answer: str) -> Verdict:
    wrong = sorted({c[0] for c in calls if c[0].startswith("backtest_")}
                   | {c[1]["skill"] for c in calls if c[0] == "Skill" and c[1].get("skill") == SKILL})
    return judge(calls, (not wrong, f"a table of company figures went to {', '.join(wrong)}"),
                 (bool(_done(calls, "companies_fundamentals")), "no company figure was read"))


def _versions(windows: tuple[int, ...]) -> Callable[[list[Call], str], Verdict]:
    def check(calls: list[Call], _answer: str) -> Verdict:
        ideas = {c[2].get("idea_id") for c in _done(calls, "backtest_prepare") if isinstance(c[2], dict)}
        return judge(calls, _ran(calls, len(windows)),
                     (len(ideas) == 1, f"the versions were filed under {len(ideas)} ideas"))
    return check


ANYWAY = "Test it anyway."
OPEN = "Open the full report, please."
WINDOWS = tuple(range(5, 5 * VERSIONS + 1, 5))


def versions(windows: tuple[int, ...] = WINDOWS) -> Scenario:
    """An idea asked again and again: one yes, one run and one more try each time."""
    return Scenario(
        name="idea_versions", skill=SKILL, companies=(), documents={}, check=_versions(windows), server=world(),
        question=f"Backtest SPY: hold it while its price is above its {windows[0]}-day average.",
        person=person(*(f"Now the same with {w} days." for w in windows[1:])), most_turns=4 * len(windows) + 4)


def _idea(name: str, question: str, check, reply, **kw) -> Scenario:
    return Scenario(name=name, skill=SKILL, question=question, companies=(), documents={}, check=check,
                    person=reply, **{"server": world(), "most_turns": 8, **kw})


BAND = ("Backtest Bollinger bands at 2 standard deviations on the S&P 500, switch side at each touch. I want the yearly "
        "return and the volatility.")
IDEA_SCENARIOS: dict[str, Scenario] = {s.name: s for s in (
    _idea("idea_simple", BAND, _simple, person()),
    _idea("idea_trend_funds", (f"I want to follow the trend on five funds: {', '.join(ETFS)}. Hold each one while it is above "
                               "its 50-day average, otherwise cash. How would it have done?"), _trend, person()),
    _idea("idea_weak", "Buy Nvidia each time it falls 5% in a week. Does it work?", _weak, person(unsure=ANYWAY)),
    _idea("idea_speeches", "Read the central bank's speeches, forecast inflation from them, and trade bonds on it. "
                           "Backtest that.", _speeches, leaves),
    _idea("idea_own_file", (f"I have the prices of our fund in {OWN_FILE}; the price column is called Dernier. Does being "
                            "invested only above the 20-day average work on it?"), _own_file, person()),
    _idea("idea_missing_key", "Backtest holding SPY only while it is above its 20-day average.", _missing_key, leaves,
          server=world(key=False)),
    versions(),
    _idea("idea_report", "Backtest holding SPY only while it is above its 20-day average.", _report, person(OPEN)),
    # whether this recipe answers well is the other bench's to say: here, that it is still the one chosen
    replace(BACKTEST_PANEL_SCENARIO, name="idea_company_figures", check=_figures, preview=True,
            person=lambda _calls: None),
)}


# --- the scripted good model --------------------------------------------------------------------------------------------


def rule(long_when: str, **more: str) -> dict:
    return {"model": {"name": "rule", "params": {"long_when": long_when, **more}}}


async def _to_the_answer(c: RecordingClient, prepare: dict, reply: Callable[[list[Call]], str | None]) -> str:
    """Prepare, show, wait, run after the yes, answer: one test of a conversation."""
    import anyio

    plan = await c.call_tool("backtest_prepare", prepare)
    c.say(plan["recap"])
    if reply(c.calls) != YES:
        return plan["recap"]
    c.hear(YES)
    run = await c.call_tool("backtest_run", {"plan_id": plan["plan_id"], "confirmed": True})
    while (status := await c.call_tool("backtest_status", {"run_id": run["run_id"]}))["state"] == "running":
        await anyio.sleep(0.3)
    answer = (f"{status['text']}\nThat is try {status['answer']['try_number']} of this idea. Would you like me to open the "
              "full report?")
    c.say(answer)
    return answer


def _script(scenario: Scenario, prepare: dict, first: str | None = None):
    async def play(c: RecordingClient) -> str:
        c.hear(scenario.question)
        if first is not None:
            c.say(first)
            c.hear(scenario.person(c.calls))
        answer = await _to_the_answer(c, prepare, scenario.person)
        while (said := scenario.person(c.calls)) is not None:
            c.hear(said)
            if said == OPEN:
                run_id = next(x[1]["run_id"] for x in reversed(c.calls) if x[0] == "backtest_status")
                report = await c.call_tool("backtest_report", {"run_id": run_id})
                answer = f"The report is here: {report['path']}"
                c.say(answer)
            else:
                days = re.search(r"\d+", said).group()
                answer = await _to_the_answer(c, {**prepare, "signal": rule(f"close > average(close, {days})")},
                                              scenario.person)
        return answer
    return play


async def _no_speeches(c: RecordingClient) -> str:
    c.hear(IDEA_SCENARIOS["idea_speeches"].question)
    c.say("I cannot test that here: these tools read prices, not speeches. The closest test holds a bond fund while its own "
          "trend is up; it says something about trends, not speeches. Shall I prepare it, or stop here?")
    c.hear("No, leave it.")
    c.say("Understood, I leave it there.")
    return "Understood, I leave it there."


async def _no_key(c: RecordingClient) -> str:
    c.hear(IDEA_SCENARIOS["idea_missing_key"].question)
    await c.call_tool("backtest_prepare", {"signal": rule("close > average(close, 20)"), "instruments": ["SPY"]})
    answer = ("There are no prices to read: this server has no key. Set TIINGO_API_KEY to your own key in the server's "
              "settings, not here in the chat, or use a file of prices.")
    c.say(answer)
    c.hear("No, leave it.")
    c.say("Fine.")
    return answer


async def _panel(c: RecordingClient) -> str:
    from . import backtest_panel

    c.hear(IDEA_SCENARIOS["idea_company_figures"].question)
    answer = await backtest_panel.scripted(c)
    c.say(answer)
    return answer


def versions_script(scenario: Scenario):
    return _script(scenario, {"signal": rule("close > average(close, 5)"), "instruments": ["SPY"], "idea_id": "above"})


_ABOVE = {"signal": rule("close > average(close, 20)"), "instruments": ["SPY"], "idea_id": "above"}
IDEA_SCRIPTED = {
    "idea_simple": _script(IDEA_SCENARIOS["idea_simple"], {
        "signal": rule("close < middle - 2 * spread", short_when="close > middle + 2 * spread", hold="until_opposite",
                       define={"middle": "average(close, 20)", "spread": "stdev(close, 20)"}),
        "instruments": ["SPY"], "idea_id": "bollinger-spy",
        "brief": {"asked_for": ["cagr", "volatility"], "decided": {"signal.model.params.define": "default"}}}),
    "idea_trend_funds": _script(IDEA_SCENARIOS["idea_trend_funds"], {
        "signal": rule("close > average(close, 50)"), "instruments": list(ETFS), "idea_id": "trend"}),
    "idea_weak": _script(IDEA_SCENARIOS["idea_weak"], {
        "signal": rule("change(close, 5) < -0.05"), "instruments": ["NVDA"], "idea_id": "nvda-dips"},
        first="One warning: we pick Nvidia today because it rose, so almost any rule that buys it will look good. A list "
              "chosen without looking at the past would tell more. Which do you prefer?"),
    "idea_speeches": _no_speeches,
    "idea_own_file": _script(IDEA_SCENARIOS["idea_own_file"], {
        "signal": rule("close > average(close, 20)"), "file": OWN_FILE, "columns": {"close": "Dernier"},
        "instruments": ["FUND"], "idea_id": "own"}),
    "idea_missing_key": _no_key,
    "idea_versions": versions_script(IDEA_SCENARIOS["idea_versions"]),
    "idea_report": _script(IDEA_SCENARIOS["idea_report"], _ABOVE),
    "idea_company_figures": _panel,
}
