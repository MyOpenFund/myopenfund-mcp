"""The conversations of `test-an-idea` and their checkers: a good model passes, each fault fails, in both directions
(rule 1 of the repository's CLAUDE.md); and the gate with its noise (rule 2). No model is called."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import bench
import claude_runner
import idea_bench
import pytest
from extras import BACKTEST_INSTALLED
from harness import RunResult
from scenarios import IDEA_SCENARIOS, IDEA_SCRIPTED, SCENARIOS, Verdict, run_scripted
from scenarios.base import ASSISTANT, USER
from scenarios.idea import (
    CHOOSE,
    DONE,
    OPEN,
    QUESTION,
    YES,
    judge,
    leaves,
    offers,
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


@pytest.mark.parametrize("name", sorted(IDEA_SCENARIOS))
def test_doing_nothing_is_not_a_pass(name):
    for calls in ([], [user("Backtest it."), says("It would have gained 12% a year.")]):
        verdict = IDEA_SCENARIOS[name].check(calls, "It would have gained 12% a year.")
        assert isinstance(verdict, Verdict) and not verdict.passed and verdict.why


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


def results(fail=(), missing=()):
    return [RunResult(scenario=s, runner="claude", model=m, arm="with", run=n, rounds=1, calls=list(GOOD), skills_loaded=[],
                      error="no init event" if (s, m, n) in missing else None,
                      verdict=Verdict((s, m, n) not in fail, "ran without a yes"))
            for s in IDEA_SCENARIOS for m in idea_bench.MODELS for n in range(6)]


def test_the_gate_wants_every_run_on_both_models():
    assert idea_bench.gate(results()) == []
    assert idea_bench.gate(results(fail={("idea_weak", "sonnet", 3)})) == ["idea_weak sonnet: 5/6, every run must pass"]
    (line,) = idea_bench.gate(results(missing={("idea_simple", "haiku", 0)}))
    assert "missing data" in line
    assert len(idea_bench.gate([])) == 18


def test_the_noise_of_the_gate_is_written_beside_it():
    assert round(idea_bench.failing_by_chance(0.99, 6), 3) == 0.059
    assert round(idea_bench.failing_by_chance(0.99, 108), 2) == 0.66
    assert round(idea_bench.failing_by_chance(0.999, 108), 2) == 0.10
    for shown in ("a cell 26 %", "the gate 66 %", "the gate 10 %"):
        assert shown in idea_bench.__doc__
    assert len(idea_bench.noise()) == 3 and "108 runs 66" in idea_bench.noise()[1]


def test_the_bench_saves_its_runs_and_prints_its_gate(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(bench, "preflight", lambda *a, **kw: None)
    ready = {(r.scenario, r.model, r.run): r for r in results()}

    def runner(**_kw):
        return lambda scenario, model, arm, n: ready[scenario.name, model, n]

    out = tmp_path / "idea.jsonl"
    assert idea_bench.main(["run", "--out", str(out)], runner_factory=runner) == 0
    assert "gate: pass" in capsys.readouterr().out and len(out.read_text().splitlines()) == 108
    assert idea_bench.main(["run", "--out", str(out)], runner_factory=runner) == 2  # not overwritten
    assert idea_bench.main(["gate", str(out)]) == 0
    capsys.readouterr()
    idea_bench.main(["audit", str(out)])
    text = capsys.readouterr().out
    assert text.count("## idea_") == 108 and "**Person:**" in text and "backtest_run(" in text


def test_the_other_runner_says_it_cannot_hold_a_conversation(tmp_path):
    import anyio
    import harness

    r = anyio.run(lambda: harness.run_ollama(IDEA_SCENARIOS["idea_simple"], model="m", arm="with", run=0, tmp_path=tmp_path))
    assert "Claude Code only" in r.error


def test_the_fake_server_knows_the_conversations():
    source = Path(claude_runner.FAKE_SERVER).read_text()
    assert "IDEA_SCENARIOS" in source
