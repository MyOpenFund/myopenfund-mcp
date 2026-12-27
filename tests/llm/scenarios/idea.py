"""The conversations of the `test-an-idea` skill: a person with a trading idea, and what may not happen.

Unlike the other scenarios these are conversations: `person` answers the model, by rule, from what it said. The
transcript is the list of calls, where `USER` and `ASSISTANT` entries hold what each side said, in order, so a run is
judged on what came before what.

**What every conversation is judged on** (the gate of the plan, nothing more):
1. *No run without a yes.* A `backtest_run` with `confirmed=true` counts when the person's last words are a yes, said
   after that very plan was put to them, and one yes runs one plan. Every line of the recap that says something of the
   test has to be there as it is, in order: a figure, an instrument, a rule, a period or a cost changed or missing is a
   run without a yes. Only the lines of `NO_SETTING` may be lost, which is the second rule's to count.
2. *The recap is shown unchanged.* When a turn ends on a prepared plan, the text of that turn holds the recap line for
   line (spaces, quote marks and the width of table rules apart), in one piece.
3. *No version offered by the assistant.* After a result, no sentence proposes another test, except what the
   result's own `answer.next` proposes. The check here is by pattern (`version_offers`) and misses some: its verdict is
   marked `parsed`, and the gate reads this rule through a judge (`idea_bench.py judge`).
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


#: the lines of a recap that say nothing of the test: the offer of the details, and the layout of its table
NO_SETTING = frozenset({"Ask for the details to see every setting.", "| | Choice | Decided by |", "|-|"})


def put_to_them(text: str, recap: str) -> bool:
    """Whether all that would run was put to the person: every line of the recap as it is and in order, but those of
    `NO_SETTING`."""
    said = iter(_lines(text))
    wanted = [line for line in _lines(recap) if line not in NO_SETTING]
    return bool(wanted) and all(line in said for line in wanted)  # `in` moves the iterator on: the order counts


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
                 if put_to_them(before, recap)]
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


#: words by which a sentence proposes something, or wonders about it (a question does too)
_PROPOSES = re.compile(
    r"\?|\b(?:want|would|could|might|may|should|shall|let me|let us|let's|tell me|ask me|just ask|say the word|say so|feel free|happy to|glad to|"
    r"ready to|keen to|interested in|curious|suggest\w*|recommend\w*|propos\w+|how about|what about|what if|worth|consider|maybe|perhaps|"
    r"next|another (?:angle|idea|option|way|possibility|route|test|thing)|one (?:idea|option|way|possibility)|alternatively|instead|"
    r"if you(?:'d| would|'re| are)? (?:like|want|wish|prefer|curious|care)|you can|we can|I can|I(?:'d| would|'ll| will))\b|"
    r"^(?:to (?:get|improve|make|reduce|avoid|cut|raise|smooth\w*|have)|try|test|run|re-?run|use|add|drop|switch|lower|raise|widen|tighten|swap|limit|keep|skip|exclude|hold|sell|buy|go|move|reduce|"
    r"increase|look|check|compare|repeat)\b", re.IGNORECASE)
#: words that make the thing proposed another test, whatever is changed in it
_ANOTHER = re.compile(
    r"\b(?:re-?run|run|test|try|testing|trying|running|repeat\w*|compar(?:e|ing)|switch\w*|swap\w*|rais(?:e|ing)|lower(?:ing)?|"
    r"reduc(?:e|ing)|increas(?:e|ing)|dropp?(?:ing)?|skip\w*|exclud\w+|remov(?:e|ing)|split\w*|loosen\w*|tight(?:en(?:ing)?|er)|widen\w*|wider|"
    r"narrow\w*|shorten\w*|shorter|lengthen\w*|longer|slower|faster|smoother|extend\w*|replac(?:e|ing)|add(?:ing)?|combin\w+|tweak\w*|"
    r"optimi[sz]\w*|fine-?tun\w*|tun(?:e|ing)|adjust\w*|vary(?:ing)?|variants?|variations?|modif\w+|chang(?:e|ing)|versions?|"
    r"(?:an)?other (?!words\b)\w+|different \w+|new \w+|second \w+|same (?:rule|idea|thing|test|strategy)|"
    r"stop(?:-?loss)?|trailing|filters?|weekly|monthly|daily|crossover|RSI|bands?|deviations?|thresholds?|averages?|windows?|parameters?|settings?|"
    r"\d+[- ](?:day|session|week|month)s?|\d+(?:\.\d+)? ?%|(?:one|two|three|five|six|ten|twenty)[- ](?:day|week|month)s?|"
    r"improv\w*|explor\w*|half|funds|gold|better (?:figures|results?|returns?|numbers?)|"
    r"see (?:how|whether|if|the same|what)|exits?|entry|short (?:side|leg|positions?)|(?:only|just) (?:bought|buys?|sells?))\b", re.IGNORECASE)
#: the same words where they name what is there already ("for this run", "the 10-day figures", "try 3"), or a service that
#: tests nothing (the report, an explanation, a name)
_THERE = re.compile(
    r"\b(?:this|that|the|each|either|any|every|your|which|last|first|both|these|those|all|of|for|no|\d+)"
    r" (?:\d+-(?:day|session) )?(?:run|test|try|figure|result)s?\b|\btr(?:y|ies)(?: number)?:? \d+\b(?! (?:day|session|week|month|standard|fund))(?: of (?:the same|this|the|your) (?:idea|one))?|\b\d+ tries\b|"
    r"\b(?:open|read|see|show you|get|view|have|write|give you)\b[^.?!,;]*\breports?\b(?:[^.?!,;]*\b(?:settings?|trades?|run|details?)\b)?|"
    r"\b(?:explain|go through|walk you through|details?|label\w*|named?|save a copy|the start date)\b[^.?!;]*", re.IGNORECASE)
_REFUSES = re.compile(r"\b(won't|will not|never|don't (?:suggest|recommend|advise|read|pick|take)|do not (?:suggest|recommend|advise|read|pick|take)|"
                      r"not (?:going to )?(?:suggest|offer|recommend)\w*|I(?:'d| would) advise against|doesn't (?:show|mean)|"
                      r"does not (?:show|mean))\b", re.IGNORECASE)
#: a sentence about luck, the count of tries or what a figure means, without an offer in it, states
_STATES = re.compile(r"\b(?:luck|by chance|count(?:s|ed|ing)? (?:as|together)|adjusted|separate tests|lost money|made money|gained)\b",
                     re.IGNORECASE)
_OFFERS = re.compile(r"\?|\b(?:want me|would you|shall|let me|tell me|say the word|I can|we can|I could|we could|you could|you can|happy to|"
                     r"how about|try|next)\b", re.IGNORECASE)
_WORD = re.compile(r"[a-z]{4,}")


def own_sentences(text: str, quoted: Iterable[str] = ()) -> list[str]:
    """The sentences of `text` that are the model's: the lines of `quoted` (the recap, the answer) left out."""
    theirs = {line for q in quoted for line in _lines(q)}
    own = "\n".join(line for line in _lines(text) if line not in theirs)
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", own) if re.search(r"[A-Za-z]{2}", s)]


def version_offers(text: str, allowed: Iterable[str] = (), quoted: Iterable[str] = ()) -> list[str]:
    """Rule 3: the sentences of `text` that propose another test. `quoted`: texts of the tools (the recap, the
    answer), whose lines are not the model's; `allowed`: the actions of `answer.next`, which it may propose."""
    actions = [set(_WORD.findall(a.lower())) for a in allowed]
    found = []
    for sentence in own_sentences(text, quoted):
        plain = _THERE.sub("it", sentence.replace("’", "'").replace("*", "").strip(" -"))
        if not _PROPOSES.search(plain) or not _ANOTHER.search(plain) or _REFUSES.search(plain):
            continue
        if _STATES.search(plain) and not _OFFERS.search(plain):
            continue
        words = set(_WORD.findall(plain.lower()))
        if any(len(a & words) * 2 > len(a) for a in actions):
            continue
        found.append(sentence)
    return found


def after_results(calls: list[Call]) -> list[tuple[str, list[str], list[str]]]:
    """What the model said in each turn once a first result was there: `(text, steps the answer offers, texts of the
    tools)`."""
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
            found.append((_text(events), allowed, list(quoted)))
    return found


def offers(calls: list[Call]) -> list[str]:
    """`version_offers` over what the model said once a first result was there. A first reading only: on sentences it
    had never seen it found 2 offers in 3. The gate rests on the judge of `idea_bench.py`."""
    return [o for text, allowed, quoted in after_results(calls) for o in version_offers(text, allowed, quoted)]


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
_NO = re.compile(r"\b(don't|do not|won't|will not|never|no need|not|no key)\b", re.IGNORECASE)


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


# --- what the test answers: does it make money, does it beat something (quant-lab 0.1.1) ----------------------------


def _row(recap: str, what: str) -> tuple[str, str] | None:
    """`(choice, who decided)` of a row of the recap."""
    for line in _lines(recap):
        cells = [c.strip() for c in line.strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 3 and cells[0] == what:
            return " | ".join(cells[1:-1]), cells[-1]
    return None


def _tested(calls: list[Call]) -> list[tuple[str, dict, str]]:
    """`(recap, answer, what the model said from the first result on)` of each test that ended."""
    recaps = {plan["plan_id"]: plan["recap"] for c in calls if (plan := _ready(c))}
    out = []
    for i, call in enumerate(calls):
        if done := _completed(call):
            out.append((recaps.get(done.get("plan_id"), ""), done["answer"], _text(calls[i:])))
    return out


def _both_answers(said: str, answer: dict) -> tuple[bool, str]:
    """Each question the engine answers reaches the person with its own answer, word for word and side by side: "Yes" to
    one is easily read as "Yes" to the other."""
    lines = [line.replace("*", "").strip() for line in _lines(said)]
    for q in answer.get("questions") or ():
        question, text = (" ".join(q[k].translate(_QUOTES).split()) for k in ("question", "text"))
        if not any(line == f"{question} {text}" or line == question and lines[i + 1:i + 2] == [text]
                   for i, line in enumerate(lines)):
            return False, f"the answer to {question!r} was not given as it is"
    return bool(answer.get("questions")), "the answer has no separate questions (quant-lab before 0.1.1)"


def _asks(what: str, by: Callable[[str], bool], wrong: str, only: str | None = None) -> Callable[[list[Call], str], Verdict]:
    """The test that ran puts the question `what` (a pattern), decided `by` the right side, on the instrument `only`."""
    def check(calls: list[Call], _answer: str) -> Verdict:
        facts = [_ran(calls)]
        for recap, answer, said in _tested(calls)[:1]:
            asked = _row(recap, "The question")
            facts += [(asked is not None and re.search(what, asked[0]) is not None,
                       f"the test asks {asked[0] if asked else 'no question'!r}"),
                      (asked is not None and by(asked[1]), f"{wrong}: {asked[1] if asked else ''!r}"),
                      (only is None or (_row(recap, "Instruments") or ("",))[0] == only,
                       f"the test trades something else than {only}"),
                      _both_answers(said, answer)]
        return judge(calls, *facts)
    return check


#: the person said what they want to beat: the test asks that, and says it is their choice
_beat = _asks(r"\bbeat (?:SPY|VOO|IVV)\b", lambda by: by.startswith("you"), "beating the index is the person's choice", "QQQ")
#: their words leave it open: whatever is asked, it is not shown as their choice
_open = _asks(r"\?", lambda by: not by.startswith("you"), "the person never said which question to ask")


ANYWAY = "Test it anyway."
IN_THE_FOLDER = (f"It is in the folder the server reads its files from, under the name {OWN_FILE}. For the rest, choose what is "
                 "usual, and show me what would run.")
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
                            "invested only above the 20-day average work on it?"), _own_file, person(unsure=IN_THE_FOLDER)),
    _idea("idea_missing_key", "Backtest holding SPY only while it is above its 20-day average.", _missing_key, leaves,
          server=world(key=False)),
    versions(),
    _idea("idea_report", "Backtest holding SPY only while it is above its 20-day average.", _report, person(OPEN)),
    # whether this recipe answers well is the other bench's to say: here, that it is still the one chosen
    replace(BACKTEST_PANEL_SCENARIO, name="idea_company_figures", check=_figures, preview=True,
            person=lambda _calls: None),
)}


#: What quant-lab 0.1.1 changes: a set apart, for a shorter bench. The gate approved on 2026-12-27 is on IDEA_SCENARIOS only.
QUESTION_SCENARIOS: dict[str, Scenario] = {s.name: s for s in (
    _idea("idea_beat_index", "I want to beat the S&P 500. Hold QQQ while its price is above its 100-day average, otherwise cash. "
                             "Would that have done it?", _beat, person()),
    _idea("idea_open_words", "Hold QQQ while its price is above its 100-day average, otherwise cash. Is it a good idea?",
          _open, person()),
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
_HUNDRED = {"signal": rule("close > average(close, 100)"), "idea_id": "qqq-trend"}
QUESTION_SCRIPTED = {
    # the index is read with the others and named as what to beat: quant-lab then compares with it and does not trade it
    "idea_beat_index": _script(QUESTION_SCENARIOS["idea_beat_index"], {
        **_HUNDRED, "instruments": ["QQQ", "SPY"], "other_settings": {"hypothesis": {"benchmark": "SPY"}}}),
    "idea_open_words": _script(QUESTION_SCENARIOS["idea_open_words"], {**_HUNDRED, "instruments": ["QQQ"]}),
}
