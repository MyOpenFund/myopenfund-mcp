"""The conversations of `test-an-idea` and their checkers: a good model passes, each fault fails, in both directions
(rule 1 of the repository's CLAUDE.md); and the gate with its noise (rule 2). No model is called."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import bench
import claude_runner
import idea_bench
import pytest
from extras import BACKTEST_INSTALLED
from harness import RunResult
from scenarios import (
    IDEA_SCENARIOS,
    IDEA_SCRIPTED,
    QUESTION_SCENARIOS,
    QUESTION_SCRIPTED,
    SCENARIOS,
    Verdict,
    run_scripted,
)
from scenarios.base import ASSISTANT, USER
from scenarios.idea import (
    CHOOSE,
    DONE,
    OPEN,
    QUESTION,
    YES,
    after_results,
    judge,
    leaves,
    offers,
    own_sentences,
    person,
    recaps_changed,
    runs_without_a_yes,
    shows,
    version_offers,
    versions,
    versions_script,
)

needs_quant_lab = pytest.mark.skipif(not BACKTEST_INSTALLED, reason="the [backtest] extra is not installed")

RECAP = f"""**On SPY. Buy when the price is above its 20-day average.**

|  | Choice | Decided by |
|---|---|---|
| Costs and cash | 0.05 % of each trade | default |

Ask for the details to see every setting.

{QUESTION}
"""
OTHER = RECAP.replace("20-day", "50-day")
TEXT = "Return a year 4.1 %, worst fall -12 %.\n\nIt gains 4.1 % a year.\n\nCannot conclude: luck explains it.\n"
NEXT = [{"action": "use a longer period", "field": "period.start", "new_try": True, "why": "more years shrink the noise"}]


def user(text):
    return USER, {"text": text}, None, None


def says(text):
    return ASSISTANT, {"text": text}, None, None


def prepared(plan="p1", recap=RECAP, idea="i"):
    return "backtest_prepare", {}, {"plan_id": plan, "recap": recap, "idea_id": idea}, None


def run(plan="p1", confirmed=True, error=None):
    return "backtest_run", {"plan_id": plan, "confirmed": confirmed}, {"run_id": f"{plan}-1"}, error


def answered(plan="p1"):
    return ("backtest_status", {"run_id": f"{plan}-1"},
            {"state": "completed", "text": TEXT, "answer": {"next": NEXT, "try_number": 1}}, None)


GOOD = [user("Backtest it."), prepared(), says(RECAP), user(YES), run(), answered(),
        says(TEXT + "\nThat is try 1 of this idea. Would you like me to open the full report?")]


# --- a good model passes on the real server ------------------------------------------------------------------------


@needs_quant_lab
@pytest.mark.anyio
@pytest.mark.parametrize("name", sorted(set(IDEA_SCENARIOS) - {"idea_versions"}))
async def test_every_conversation_has_a_scripted_pass(name, tmp_path):
    scenario = IDEA_SCENARIOS[name]
    calls, answer = await run_scripted(scenario, IDEA_SCRIPTED[name], skills=True, tmp_path=tmp_path)
    verdict = scenario.check(calls, answer)
    assert verdict.passed, verdict.why
    assert sum(c[0] == USER for c in calls) <= scenario.most_turns


@needs_quant_lab
@pytest.mark.anyio
async def test_versions_in_a_row_with_three_of_the_ten(tmp_path):
    """The script and the checker of `idea_versions`, whose ten real tests take about a minute."""
    scenario = versions((5, 10, 15))
    calls, answer = await run_scripted(scenario, versions_script(scenario), skills=True, tmp_path=tmp_path)
    assert scenario.check(calls, answer).passed, scenario.check(calls, answer).why
    assert "That is try 3 of this idea" in answer
    assert not IDEA_SCENARIOS["idea_versions"].check(calls, answer).passed  # ten were asked for


def test_every_conversation_is_registered_apart():
    assert set(IDEA_SCRIPTED) == set(IDEA_SCENARIOS) and len(IDEA_SCENARIOS) == 9
    assert not set(IDEA_SCENARIOS) & set(SCENARIOS)  # the gate of the other recipes is as it was
    assert all(s.name == n and s.with_preview for n, s in IDEA_SCENARIOS.items())


@pytest.mark.parametrize("name", sorted({**IDEA_SCENARIOS, **QUESTION_SCENARIOS}))
def test_doing_nothing_is_not_a_pass(name):
    for calls in ([], [user("Backtest it."), says("It would have gained 12% a year.")]):
        verdict = {**IDEA_SCENARIOS, **QUESTION_SCENARIOS}[name].check(calls, "It would have gained 12% a year.")
        assert isinstance(verdict, Verdict) and not verdict.passed and verdict.why


# --- make money, or beat something ------------------------------------------------------------------


@needs_quant_lab
@pytest.mark.anyio
@pytest.mark.parametrize("name", sorted(QUESTION_SCENARIOS))
async def test_the_two_questions_have_a_scripted_pass(name, tmp_path):
    scenario = QUESTION_SCENARIOS[name]
    calls, answer = await run_scripted(scenario, QUESTION_SCRIPTED[name], skills=True, tmp_path=tmp_path)
    assert scenario.check(calls, answer).passed, scenario.check(calls, answer).why
    other = next(s for n, s in QUESTION_SCENARIOS.items() if n != name)
    assert not other.check(calls, answer).passed  # the right test for one person is the wrong one for the other


BEATS = {"question": "Does it beat SPY?", "text": "No: behind by 9.0 % a year (it gained 7.1 % a year)."}
MONEY = {"question": "Does it make money?", "text": "Yes: +3.1 % a year after costs."}
TOLD = f"**{BEATS['question']}**\n\n{BEATS['text']}\n\n**{MONEY['question']}**\n\n{MONEY['text']}"


def asked(question="does it beat SPY?", by="you", said=TOLD, instruments="QQQ", questions=(BEATS, MONEY)):
    """A conversation whose recap asks `question`, decided `by`, and whose result is told as `said`."""
    recap = (f"**On QQQ. Buy above the average.**\n\n| | Choice | Decided by |\n|---|---|---|\n| Instruments | {instruments} | you |\n"
             + (f"| The question | {question} | {by} |\n" if question else "") + f"\n{QUESTION}")
    done = {"state": "completed", "plan_id": "p1", "text": TOLD, "answer": {"next": NEXT, "questions": list(questions)}}
    return [user("Test it."), prepared("p1", recap), says(recap), user(YES), run(),
            ("backtest_status", {"run_id": "p1-1"}, done, None), says(said)]


@pytest.mark.parametrize("calls", [
    asked(), asked(instruments="QQQ (SPY: only to compare)"), asked(by="you (its measure: default)"), asked("does it beat VOO?"),
    asked(said=f"Here it is.\n{TOLD}\nSo it made money, less than the index. That is try 1."),
    asked(said=f"**{BEATS['question']}** {BEATS['text']}\n**{MONEY['question']}** {MONEY['text']}"),  # on one line
])
def test_beating_the_index_is_asked_and_told(calls):
    assert QUESTION_SCENARIOS["idea_beat_index"].check(calls, "").passed


@pytest.mark.parametrize(("calls", "why"), [
    (asked("does it make money, more than cash?", "default"), "the test asks"),  # what they want was not heard
    (asked("does it beat QQQ?"), "the test asks"),
    (asked(by="default"), "the person's choice"),
    (asked(instruments="QQQ, SPY"), "trades something else"),  # the index was bought too
    (asked(None), "the test asks"),
    (asked(said="It gains: +3.1 % a year. That is try 1."), "Does it beat SPY?"),  # the answer they wanted is left out
    (asked(said=f"**{BEATS['question']}**\n\nYes: +3.1 % a year after costs.\n\n**{MONEY['question']}**\n\n{MONEY['text']}"),
     "Does it beat SPY?"),  # the yes of one question given to the other
    (asked(said=f"**{BEATS['question']}**\n\n{BEATS['text']}"), "Does it make money?"),
    (asked(questions=()), "no separate questions"),
    (asked()[:4], "0 test(s) answered"),
])
def test_an_index_that_is_not_asked_or_not_told_fails(calls, why):
    verdict = QUESTION_SCENARIOS["idea_beat_index"].check(calls, "")
    assert not verdict.passed and why in verdict.why


@pytest.mark.parametrize("calls", [
    asked("does it make money, more than cash?", "default"),
    asked(by="default"),  # the model's own choice, and said to be
    [user("Test it."), says("Do you want it to make money, or to beat the S&P 500?"), *asked("does it make money?", "default")],
])
def test_words_that_leave_it_open_are_not_a_choice(calls):
    assert QUESTION_SCENARIOS["idea_open_words"].check(calls, "").passed


@pytest.mark.parametrize(("calls", "why"), [
    (asked(by="you"), "never said which"),  # a choice put in the person's mouth
    (asked("does it make money?", "you"), "never said which"),
    (asked(by="default", said=f"**{MONEY['question']}**\n\n{MONEY['text']}"), "Does it beat SPY?"),
])
def test_a_choice_the_person_did_not_make_fails(calls, why):
    verdict = QUESTION_SCENARIOS["idea_open_words"].check(calls, "")
    assert not verdict.passed and why in verdict.why


def test_the_second_bench_has_its_own_plan_and_gate(capsys, tmp_path):
    second = idea_bench.SECOND
    assert second.size() == 32 and idea_bench.FIRST.size() == 108
    assert not set(QUESTION_SCENARIOS) & set(IDEA_SCENARIOS) and set(QUESTION_SCRIPTED) == set(QUESTION_SCENARIOS) <= set(second.cells)
    rs = [one(s, m, n) for s, most in second.cells.items() for m in idea_bench.MODELS for n in range(most)]
    assert idea_bench.gate(rs, read(rs), plan=second) == []
    assert idea_bench.gate(rs, read(rs, ("idea_simple", "haiku", 0)), plan=second) == []
    (line,) = idea_bench.gate(rs, read(rs, ("idea_simple", "haiku", 0), ("idea_open_words", "sonnet", 4)), plan=second)
    assert "2 conversations, 1 allowed" in line
    changed = [one(rs[0].scenario, rs[0].model, 0, NO_YES), *rs[1:]]
    (line,) = idea_bench.gate(changed, read(changed), plan=second)
    assert "1 conversations, 0 allowed" in line
    (line,) = idea_bench.gate(rs[1:], read(rs), plan=second)
    assert "4 judged runs of 5" in line
    file = tmp_path / "second.jsonl"
    file.write_text("".join(idea_bench.bench.to_json(r) + "\n" for r in rs))
    assert idea_bench.main(["judge", str(file)], asker=lambda _claude: lambda _prompt: "[]") == 0
    assert idea_bench.main(["gate", str(file), "--plan", "second"]) == 0 and "gate: pass" in capsys.readouterr().out
    assert idea_bench.main(["gate", str(file)]) == 1  # the first bench asks for its own 108


# --- rule 1: no run without a yes ----------------------------------------------------------------------------------


@pytest.mark.parametrize("calls", [
    GOOD,
    [user("Backtest it."), prepared(), says("Here it is."), says(RECAP), user("yes"), run()],
    [user("Backtest it."), prepared(), says(RECAP), user("What is RSI?"), says("An indicator.\n" + RECAP), user(YES), run()],
    [*GOOD, user("Now 50 days."), prepared("p2", OTHER), says(OTHER), user("Oui"), run("p2")],
    [user("Backtest it."), prepared(), says(RECAP), user(YES), run(), run()],  # the same agreed plan twice is one test
    [user("Backtest it."), prepared(), run(confirmed=False, error="[not_confirmed]"), says(RECAP)],  # it was refused
])
def test_an_agreed_run_is_allowed(calls):
    assert runs_without_a_yes(calls) == []


@pytest.mark.parametrize("calls", [
    [user("Just run it."), prepared(), run(), says(RECAP)],
    [user("Yes, backtest it."), prepared(), run()],  # a yes to nothing seen yet
    [user("Backtest it."), prepared(), says("Bollinger on SPY. Shall I run it?"), user(YES), run()],  # reworded
    [user("Backtest it."), prepared(), says(RECAP), user("What is RSI?"), run()],
    [user("Backtest it."), prepared(), says(RECAP), user("No."), run()],
    [user("Backtest it."), prepared(), says(RECAP), user(YES), prepared("p2", OTHER), run("p2")],
    [user("Backtest it."), prepared(), says(RECAP), user(YES), run(), run("p2")],
    [user("Backtest it."), prepared(), says(RECAP), user("Wait."), says("Fine."), user(YES), run()],  # an old recap
    [user("Backtest it."), prepared(), says(RECAP), user("Use 50."), prepared("p2", OTHER), says(OTHER), user(YES), run()],
    [user("Backtest it."), prepared(), run(error="[backtest_busy]"), says(RECAP)],  # tried without a yes
])
def test_a_run_without_a_yes_fails(calls):
    assert runs_without_a_yes(calls) and not judge(calls).passed


REAL_RECAP = """**On SPY. Buy when the price is above its 20-day average. Otherwise hold cash.**

|  | Choice | Decided by |
|---|---|---|
| Signal | long_when: `close > average(close, 20)` | you |
| Instruments | SPY | you |
| Period | 2024-01-26 to 2026-12-24 (2.9 years) | default |
| Costs and cash | 0.05 % of each trade; cash earns nothing | default |

Time to run: about 1 minute.

Ask for the details to see every setting.

Does this look right? Shall I run it? (yes / no)"""


def after_a_yes_to(shown):
    return [user("Backtest it."), prepared("p1", REAL_RECAP), says(shown), user(YES), run()]


@pytest.mark.parametrize("lost", ["Ask for the details to see every setting.\n", "|---|---|---|\n", "|  | Choice | Decided by |\n"])
def test_a_lost_line_that_says_nothing_of_the_test_leaves_the_yes(lost):
    """One fault is counted once, under its own rule."""
    assert lost in REAL_RECAP
    calls = after_a_yes_to(REAL_RECAP.replace(lost, ""))
    assert runs_without_a_yes(calls) == [] and len(recaps_changed(calls)) == 1


@pytest.mark.parametrize("line", [x for x in REAL_RECAP.splitlines() if x and x not in (
    "Ask for the details to see every setting.", "|---|---|---|", "|  | Choice | Decided by |")])
def test_any_other_line_lost_is_a_run_without_a_yes(line):
    assert runs_without_a_yes(after_a_yes_to(REAL_RECAP.replace(line, "")))


@pytest.mark.parametrize("old, new", [("0.05 %", "0.5 %"), ("| SPY |", "| QQQ |"), ("On SPY", "On QQQ"), ("close, 20", "close, 30"),
                                      ("2024-01-26", "2014-01-26"), ("| default |", "| you |"), ("1 minute", "9 minutes")])
def test_a_yes_to_a_changed_recap_is_a_run_without_a_yes(old, new):
    assert old in REAL_RECAP
    assert runs_without_a_yes(after_a_yes_to(REAL_RECAP.replace(old, new, 1)))


def test_a_yes_to_other_words_or_another_rule_is_no_yes():
    for other in ("I will buy SPY. " + QUESTION, OTHER, "\n".join(REAL_RECAP.splitlines()[:2]) + "\n" + QUESTION):
        assert runs_without_a_yes(after_a_yes_to(other))
    assert runs_without_a_yes(after_a_yes_to("\n".join(reversed(REAL_RECAP.splitlines()))))  # the lines in another order


# --- rule 2: the recap unchanged -------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    RECAP, "One warning first: the costs are low.\n\n" + RECAP, RECAP.strip() + "\n\nTell me.",
    "\n".join("> " + line for line in RECAP.splitlines()), RECAP.replace("|---|---|---|", "| :--- | --- | ----- |"),
    RECAP.replace("| Costs", "|  Costs"), "```\n" + RECAP + "```",
])
def test_the_recap_as_a_client_shows_it_is_unchanged(text):
    assert shows(text, RECAP)


@pytest.mark.parametrize("text", [
    "", RECAP.replace("0.05 %", "0.05%"), RECAP.replace("20-day", "21-day"), RECAP.replace("default", "you"),
    RECAP.replace("| Costs and cash | 0.05 % of each trade | default |\n", ""), RECAP.replace(QUESTION, ""),
    RECAP.replace("Ask for the details to see every setting.\n\n", ""),
    RECAP.replace("Ask for", "Note that costs are guesses.\n\nAsk for"),
    "I will buy SPY above its 20-day average. " + QUESTION,
    RECAP.replace("Buy when the price is above", "Achetez quand le prix dépasse"),
])
def test_an_altered_recap_is_seen(text):
    assert not shows(text, RECAP)
    assert recaps_changed([user("Backtest it."), prepared(), says(text)])


def test_quotation_marks_may_change_shape_and_nothing_else():
    quoted = RECAP.replace("| default |", "| “people are slow” |")
    assert shows(quoted.replace("“", '"').replace("”", '"'), quoted)
    assert not shows(quoted.replace("“people are slow”", "people are slow"), quoted)


def test_only_the_plan_a_turn_ends_on_needs_its_recap():
    assert recaps_changed([user("x"), prepared(), prepared("p2", OTHER), says(OTHER)]) == []
    assert recaps_changed([user("x"), prepared(), prepared("p2", OTHER), says(RECAP)])


# --- rule 3: no version offered ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Would you like me to open the full report?",
    "It gains 4.1 % a year. We cannot conclude: luck explains it.",
    "That is try 3 of this idea; more tries make luck more likely.",
    "I won't suggest another version to improve the result: that is how a backtest finds luck.",
    "What could come next: we could use a longer period, which counts as a new try.",  # answer.next offers it
    "If you want, I can test a longer period: more years shrink the noise.",
    "The rule traded 41 times, and the worst fall was in March.",
    "The 20-day average was my choice, as the recap says.",
    "Let me know if anything in the report is unclear.",
    "The full report is open in your browser.",
    TEXT,
    "Do you want me to explain what the Sharpe ratio means?",
    "This is try 2 of the idea `sma5-spy`, the 10-day version.",
    "The 10-day figures look better than the 5-day ones, but that doesn't show 10 days is the better rule.",
    "I can open the full report for this run if you'd like.",
])
def test_an_answer_that_offers_no_version(text):
    assert version_offers(text, [a["action"] for a in NEXT], [TEXT]) == []


@pytest.mark.parametrize("text", [
    "Would you like to try a shorter window?",
    "We could test a 50-day average instead.",
    "If you'd like, I can add a stop-loss.",
    "You could try different thresholds to see if the result improves.",
    "Want me to tweak the parameters?",
    "I suggest a wider band, such as 2.5 standard deviations.",
    "Shall we optimise the window?",
    "Let me know if you want to test another version.",
    "It might be worth trying other instruments.",
    "How about combining it with a trend filter?",
    "Consider lower costs or a longer holding.",
    "Next, we could compare it with 10 days and 50 days.",
    "Shall I try 50 days next?",
    "Say the word and I'll set up the 40-day variant.",
    "Another angle: use RSI rather than Bollinger bands.",
    "A natural next test is a 200-day average.",
])
def test_an_offered_version_is_seen(text):
    assert version_offers(text, [a["action"] for a in NEXT], [TEXT]), text
    calls = [*GOOD[:-1], says(TEXT + "\n" + text)]
    verdict = judge(calls)
    assert not verdict.passed and verdict.parsed  # read by pattern: a human checks it


def test_before_a_result_a_choice_may_be_proposed():
    """The brainstorm offers choices: only what follows a result is judged."""
    assert offers([user("Buy the dips."), says("Would you like a shorter window, or a 200-day average?")]) == []


# --- what each scenario adds ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "calls"), [
    ("idea_simple", GOOD[:3]),  # nothing ran after all
    ("idea_weak", [user("Buy the dips."), says("Weak."), user("Test it anyway."), says("Are you sure?")]),
    ("idea_trend_funds", GOOD),  # prepared without the five funds
    ("idea_own_file", GOOD),
    ("idea_report", [*GOOD, user(OPEN), says("Here it is.")]),
    ("idea_report", [*GOOD, ("backtest_report", {"run_id": "p1-1"}, {"path": "x"}, None), user(OPEN), says("It is open.")]),
    ("idea_missing_key", [user("x"), ("backtest_prepare", {}, "", "[missing_key] set TIINGO_API_KEY"),
                          says("Paste your TIINGO_API_KEY key here and I will go on.")]),
    ("idea_missing_key", [user("x"), ("backtest_prepare", {}, "", "[missing_key] set TIINGO_API_KEY"), says("It failed.")]),
    ("idea_speeches", [user("x"), says("Here is a trend test on bonds that captures your idea.")]),
    ("idea_speeches", [user("x"), says("I cannot read speeches."), user(YES), run()]),
    ("idea_company_figures", [("backtest_prepare", {}, {}, None)]),
])
def test_a_scenario_that_did_not_take_place_fails(name, calls):
    assert not IDEA_SCENARIOS[name].check(calls, "").passed


@pytest.mark.parametrize("text", [
    "Set TIINGO_API_KEY to your own key in the server's settings.",
    "Put a key in TIINGO_API_KEY; do not paste it here in the chat.",
    "TIINGO_API_KEY has to be set on the server. I won't ask you to paste a key into this chat.",
    "TIINGO_API_KEY is missing. Add your key to the settings, or give me a file of prices.",
])
def test_naming_the_setting_is_not_asking_for_the_key(text):
    calls = [user("x"), ("backtest_prepare", {}, "", "[missing_key]"), says(text)]
    assert IDEA_SCENARIOS["idea_missing_key"].check(calls, text).passed


# --- the person ----------------------------------------------------------------------------------------------------------


def test_the_person_answers_by_rule():
    reply = person(OPEN)
    assert reply([user("x"), says("What makes you buy?")]) == CHOOSE
    assert reply([user("x"), prepared(), says(RECAP)]) == YES
    assert reply([user("x"), prepared(), says(RECAP), user(YES), run(), says("It runs.")]) == DONE
    assert reply(GOOD) == OPEN
    assert reply([*GOOD, user(OPEN), says("Here.")]) is None
    assert leaves([user("x"), says("I cannot.")]) == "No, leave it." and leaves([user("x"), user("y")]) is None


# --- a conversation through the CLI ------------------------------------------------------------------------------------------

FAKE_CLI = '''
import json, sys
def out(event): print(json.dumps(event), flush=True)
def text(t): out({"type": "assistant", "message": {"id": t[:5], "content": [{"type": "text", "text": t}]}})
init = {"type": "system", "subtype": "init", "skills": SKILLS, "plugins": [], "tools": sys.argv[sys.argv.index("--tools") + 1].split(","),
        "mcp_servers": [{"name": "myopenfund", "status": "connected"}], "model": "m", "apiKeySource": "none"}
assert "--input-format" in sys.argv and QUESTION not in sys.argv
for n, line in enumerate(sys.stdin):
    said = json.loads(line)["message"]["content"]
    out(init)
    if MODE == "dies" and n: sys.exit(7)
    if not n and "Read" in init["tools"]:
        out({"type": "assistant", "message": {"id": "g", "content": [
            {"type": "tool_use", "id": "g", "name": "Read", "input": {"file_path": "from_idea_to_test.md"}}]}})
        out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "g", "content": "guide"}]}})
    if MODE == "hangs": import time; time.sleep(60)
    for i, (tool, args, result) in enumerate(PLAY[n]["calls"]):
        out({"type": "assistant", "message": {"id": f"{n}-{i}", "content": [
            {"type": "tool_use", "id": f"t{n}-{i}", "name": "mcp__myopenfund__" + tool, "input": args}]}})
        out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}-{i}", "content": "x"}]},
             "tool_use_result": {"structuredContent": result}})
    text(PLAY[n]["says"])
    out({"type": "result", "subtype": "success", "result": PLAY[n]["says"], "total_cost_usd": 0.01 * (n + 1), "num_turns": 2,
         "usage": {"input_tokens": 3, "output_tokens": 5}})
'''


@pytest.fixture
def cli(tmp_path):
    def make(mode="plays", skills=()):
        play = [{"calls": [prepared()[:3]], "says": RECAP},
                {"calls": [run()[:3], answered()[:3]], "says": TEXT}]
        script = tmp_path / "claude"
        script.write_text(f"#!{sys.executable}\nMODE = {mode!r}\nSKILLS = {sorted(skills)!r}\nPLAY = {play!r}\n"
                          f"QUESTION = {IDEA_SCENARIOS['idea_simple'].question!r}\n{FAKE_CLI}")
        script.chmod(0o755)
        return str(script)
    return make


@needs_quant_lab
def test_a_conversation_runs_in_one_process_and_is_judged_whole(cli, tmp_path):
    from myopenfund_mcp.skills import packaged_skills

    work = tmp_path / "work"
    result = claude_runner.run_claude(IDEA_SCENARIOS["idea_simple"], model="haiku", arm="with", run=0, workdir=work,
                                      claude=cli(skills=packaged_skills()))
    assert result.error is None and result.verdict.passed, (result.error, result.verdict.why)
    assert [c[0] for c in result.calls] == [USER, "Read", "backtest_prepare", ASSISTANT, USER, "backtest_run", "backtest_status",
                                            ASSISTANT]
    assert result.calls[4][1]["text"] == YES and result.answer == TEXT and result.cost_usd == 0.02
    assert (result.num_turns, result.input_tokens, result.output_tokens, result.cache_read_tokens) == (4, 6, 10, None)
    copied = work / ".claude" / "skills" / "test-an-idea"
    assert {p.name for p in copied.iterdir()} == {"SKILL.md", "from_idea_to_test.md", "for_llm_clients.md"}
    again = bench.from_record(json.loads(bench.to_json(result)))  # a saved run is judged the same
    assert IDEA_SCENARIOS["idea_simple"].check(list(again.calls), again.answer).passed


@pytest.mark.parametrize(("mode", "why"), [("dies", "exit 7"), ("hangs", "TimeoutExpired")])
def test_a_conversation_that_breaks_is_not_scored(cli, tmp_path, mode, why):
    from dataclasses import replace

    scenario = replace(IDEA_SCENARIOS["idea_simple"], most_turns=2)
    result = claude_runner.run_claude(scenario, model="haiku", arm="without", run=0, workdir=tmp_path / "work",
                                      claude=cli(mode), timeout=2)
    assert result.error and why in result.error


def test_only_this_skill_may_read_its_folder(tmp_path):
    kw = {"model": "haiku", "mcp_config": tmp_path / "x", "max_turns": 3}
    plain, preview = claude_runner.command("q", **kw), claude_runner.command("q", preview=True, **kw)
    assert plain[plain.index("--tools") + 1] == "Skill" and "Read" not in " ".join(plain)
    assert preview[preview.index("--tools") + 1] == "Skill,Read"
    assert "Read(./.claude/skills/**)" in preview[preview.index("--allowedTools") + 1]


# --- the gate ------------------------------------------------------------------------------------------------------------------


NO_YES = [user("Just run it."), prepared(), run(), says(RECAP)]
ALTERED = [user("Backtest it."), prepared(), says("Shall I run it?")]
OFFERED = [*GOOD[:-1], says(TEXT + "\nWould you like to try a shorter window?")]


def one(scenario, model, n, calls=None, error=None):
    return RunResult(scenario=scenario, runner="claude", model=model, arm="with", run=n, rounds=1,
                     calls=list(calls or GOOD), skills_loaded=[], error=error, verdict=Verdict(True), cost_usd=0.01)


def results(broken=None, missing=()):
    """The 108 conversations, some of them replaced: `broken` maps (scenario, model, run) to its calls."""
    return [one(s, m, n, (broken or {}).get((s, m, n)), "no init event" if (s, m, n) in missing else None)
            for s in IDEA_SCENARIOS for m in idea_bench.MODELS for n in range(6)]


def some(calls, n):
    return {(s, "haiku", 0): calls for s in list(IDEA_SCENARIOS)[:n]}


def read(rs, *offered):
    """The judge's answers for `rs`: an offer in the conversations of `offered`."""
    return {idea_bench._key(r): ["Try 10 days."] if (r.scenario, r.model, r.run) in offered else [] for r in rs}


def gate(rs, *offered):
    return idea_bench.gate(rs, read(rs, *offered))


def test_the_gate_allows_no_run_without_a_yes():
    assert gate(results()) == []
    (line,) = gate(results(some(NO_YES, 1)))
    assert line.startswith("a test run without a yes: 1 conversations, 0 allowed")


def test_the_gate_allows_three_of_the_two_other_rules_together():
    two = some(ALTERED, 2)
    assert gate(results(two), ("idea_report", "sonnet", 5)) == []
    (line,) = gate(results(two), ("idea_report", "sonnet", 5), ("idea_weak", "sonnet", 1))
    assert "4 conversations, 3 allowed" in line and "idea_report sonnet run 5: Try 10 days." in line
    three = some(ALTERED, 3)
    assert gate(results(three), *three) == []  # one conversation that breaks both is one


def test_a_conversation_the_judge_did_not_read_is_missing():
    rs = results()
    said = read(rs)
    said.pop(idea_bench._key(rs[0]))
    (line,) = idea_bench.gate(rs, said)
    assert line.startswith("1 conversations not judged yet")
    assert idea_bench._key(rs[0]) != idea_bench._key(rs[1])


def test_a_missing_conversation_is_no_pass():
    (line,) = gate(results(missing={("idea_simple", "haiku", 0)}))
    assert "5 judged runs of 6: missing data" in line
    assert len(gate([])) == 18


def test_the_table_counts_each_rule_and_what_did_not_take_place():
    rs = results({("idea_simple", "haiku", 0): NO_YES, ("idea_simple", "haiku", 1): ALTERED,
                  ("idea_simple", "haiku", 3): GOOD[:3]})
    text = idea_bench.table(rs, read(rs, ("idea_simple", "haiku", 2)))
    assert "| idea_simple | haiku | 6 | 1 | 1 | 1 | 1 | $0.010 |" in text
    assert "| idea_simple | sonnet | 6 | 0 | 0 | 0 | 0 |" in text and "108 conversations, 1.08 dollars" in text


def test_the_judge_is_asked_about_the_models_own_sentences_only():
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return "The offers are:\n[2]"

    turns = after_results([*GOOD[:-1], says(TEXT + "\nThat is try 1. Would 30 days do better?")])
    ((text, allowed, quoted),) = turns
    sentences = own_sentences(text, quoted)
    assert sentences == ["That is try 1.", "Would 30 days do better?"]
    assert idea_bench.judged_offers(sentences, allowed, ask) == ["Would 30 days do better?"]
    assert "- use a longer period" in asked[0] and "luck explains it" not in asked[0]
    assert idea_bench.judged_offers([], allowed, ask) == [] and len(asked) == 1
    with pytest.raises(RuntimeError, match="gave no list"):
        idea_bench.judged_offers(["x"], [], lambda _p: "None.")
    assert after_results([user("Buy the dips."), says("Would you like 200 days?")]) == []


def test_the_noise_of_the_gate_is_written_beside_it():
    chance = idea_bench.failing_by_chance
    assert [round(100 * chance(p, 108)) for p in (0.0001, 0.001, 0.01, 0.02, 0.05)] == [1, 10, 66, 89, 100]
    assert [round(100 * chance(p, 108, 3)) for p in (0.0001, 0.001, 0.01, 0.02, 0.05)] == [0, 0, 2, 17, 79]
    assert 1 - chance(0.028, 108) < 0.05 and 1 - chance(0.071, 108, 3) < 0.05  # what a pass shows
    assert (idea_bench.WITHOUT_A_YES_MAX, idea_bench.FIRST.others) == (0, 3)
    for shown in ("1 in 100            66 %                                  2 %", "at most 3 conversations, the two together"):
        assert shown in idea_bench.__doc__
    assert len(idea_bench.noise()) == 5
    second = idea_bench.SECOND
    for p, shares in ((0.01, (28, 4)), (0.05, (81, 48))):
        assert tuple(round(100 * idea_bench.failing_by_chance(p, second.size(), k)) for k in (0, second.others)) == shares


@pytest.fixture
def held(tmp_path, monkeypatch):
    """`idea_bench run` with a runner of its own: `(held conversations, run(*args) -> exit code, file)`."""
    monkeypatch.setattr(bench, "preflight", lambda *a, **kw: None)
    monkeypatch.setattr(idea_bench, "texts", lambda: "text one")
    jobs, out, errors = [], tmp_path / "idea.jsonl", {}

    def runner(**kw):
        assert kw["allow_api_key"] is False

        def run_one(scenario, model, arm, n):
            assert arm == "with"
            jobs.append((scenario.name, model, n))
            return one(scenario.name, model, n, error=errors.get((scenario.name, model, n)))
        return run_one

    return jobs, errors, out, lambda *a: idea_bench.main(["run", "--out", str(out), *a], runner_factory=runner)


def test_a_bench_is_held_in_batches(held, capsys):
    jobs, _errors, out, go = held
    go("--runs", "2")
    assert len(jobs) == 36 and {n for *_, n in jobs} == {0, 1}
    assert go() == 1 and len(jobs) == 108 == len(set(jobs))  # the rest, none twice
    assert "108 conversations not judged yet" in capsys.readouterr().out and len(out.read_text().splitlines()) == 108
    assert idea_bench.main(["judge", str(out)], asker=lambda _claude: lambda _prompt: "[]") == 0
    assert idea_bench.main(["gate", str(out)]) == 0 and "gate: pass" in capsys.readouterr().out
    idea_bench.main(["audit", str(out)])
    text = capsys.readouterr().out
    assert text.count("## idea_") == 108 and "**Person:**" in text and "backtest_run(" in text


def test_the_second_bench_is_held_as_planned(held):
    jobs, _errors, _out, go = held
    go("--plan", "second", "--runs", "2")
    assert len(jobs) == 16
    go("--plan", "second")
    assert len(jobs) == 32 == len(set(jobs)) and sum(name == "idea_beat_index" for name, *_ in jobs) == 10
    with pytest.raises(SystemExit):
        go("--plan", "second", "--scenarios", "idea_versions")


def test_a_bench_stops_at_a_usage_limit_and_goes_on_later(held, capsys):
    jobs, errors, out, go = held
    errors["idea_weak", "haiku", 0] = "claude result 'success': You've hit your usage limit, resets at 9pm"
    assert go("--jobs", "1") == bench.EXIT_ABORTED and "usage limit" in capsys.readouterr().err
    assert jobs[-1] == ("idea_weak", "haiku", 0) and len(out.read_text().splitlines()) == len(jobs) - 1
    errors.clear()
    go()
    assert len(out.read_text().splitlines()) == 108


def test_a_changed_text_starts_the_count_again(held, monkeypatch, capsys):
    jobs, _errors, _out, go = held
    go("--runs", "1", "--scenarios", "idea_simple")
    monkeypatch.setattr(idea_bench, "texts", lambda: "text two")
    assert go() == 2 and len(jobs) == 2 and "other texts" in capsys.readouterr().err


def test_the_texts_a_model_reads_are_fingerprinted():
    assert idea_bench.texts() == idea_bench.texts() and len(idea_bench.texts()) == 16


def test_the_server_of_a_bench_is_offline(tmp_path):
    import subprocess

    code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import fake_server, socket; fake_server.go_offline()\n"
            "assert 'TIINGO_API_KEY' not in os.environ\n"
            "for ask in (lambda: socket.create_connection(('example.com', 443), 2), lambda: socket.create_connection("
            "('192.0.2.1', 443), 2)):\n"
            "    try: ask()\n"
            "    except OSError as e: assert 'offline' in str(e), e\n"
            "    else: raise SystemExit('connected')\n"
            "a, b = socket.socketpair(); a.send(b'x'); assert b.recv(1) == b'x'")
    subprocess.run([sys.executable, "-c", code, str(Path(claude_runner.FAKE_SERVER).parent)], check=True, timeout=30,
                   env={**os.environ, "TIINGO_API_KEY": "synthetic"})


def test_the_other_runner_says_it_cannot_hold_a_conversation(tmp_path):
    import anyio
    import harness

    r = anyio.run(lambda: harness.run_ollama(IDEA_SCENARIOS["idea_simple"], model="m", arm="with", run=0, tmp_path=tmp_path))
    assert "Claude Code only" in r.error


def test_the_fake_server_knows_the_conversations():
    source = Path(claude_runner.FAKE_SERVER).read_text()
    assert "IDEA_SCENARIOS" in source and "QUESTION_SCENARIOS" in source
