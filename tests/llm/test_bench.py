"""The bench CLI (`bench.py`: runs, gate, report, audit list) and the trigger eval (`trigger_eval.py`), offline:
fake RunResults and fake runners stand in for Ollama and Claude Code; nothing reaches a model."""
from __future__ import annotations

import json
from pathlib import Path

import bench  # sibling module: pytest puts this directory on sys.path
import pytest
import trigger_eval
from claude_runner import IsolationError
from harness import RunResult
from scenarios import SCENARIOS, Verdict

from myopenfund_mcp.skills import packaged_skills

RECIPES = ("tear_sheet", "earnings_update", "backtest_panel", "backtest_panel_large", "fact_check")


def result(scenario="tear_sheet", *, model="haiku", arm="with", run=0, passed=True, why="", runner="claude",
           error=None, rounds=3, calls=None, skills=None, answer="an answer", parsed=False) -> RunResult:
    if error is not None:
        passed, why = False, f"error: {error}"
    return RunResult(scenario=scenario, runner=runner, model=model, arm=arm, run=run,
                     verdict=Verdict(passed, why or ("" if passed else "a check failed"), parsed=parsed),
                     rounds=rounds,
                     calls=calls if calls is not None else [], skills_loaded=skills if skills is not None else [],
                     error=error, answer=answer)


def cell(passes: int, *, scenario="tear_sheet", model="haiku", arm="with", runs=6, runner="claude",
         why="a check failed") -> list[RunResult]:
    """`runs` runs of one scenario x model x arm, the first `passes` passed."""
    return [result(scenario, model=model, arm=arm, run=n, passed=n < passes, why="" if n < passes else why,
                   runner=runner) for n in range(runs)]


def matrix(scenario="tear_sheet", *, with_=6, without=3, haiku_with=None) -> list[RunResult]:
    """A complete Claude matrix of one scenario: every model, both arms, 6 runs."""
    out = []
    for model in ("haiku", "sonnet", "opus"):
        passes = haiku_with if (model == "haiku" and haiku_with is not None) else with_
        out += cell(passes, scenario=scenario, model=model, arm="with")
        out += cell(without, scenario=scenario, model=model, arm="without")
    return out


def rest(*but: str) -> list[RunResult]:
    """Complete passing matrices of every recipe scenario except `but`: the gate covers every recipe."""
    return [r for s in RECIPES if s not in but for r in matrix(s)]


# --- gate -------------------------------------------------------------------------------------------------

def test_gate_passes_a_complete_matrix():
    assert bench.gate([r for s in RECIPES for r in matrix(s)]) == []


def test_gate_flags_with_below_without_on_claude():
    results = matrix(with_=5, without=3)
    results = [r for r in results if not (r.model == "sonnet" and r.arm == "with")]
    results += cell(2, model="sonnet", arm="with")  # sonnet: with 2/6 < without 3/6
    lines = bench.gate(results + rest("tear_sheet"))
    assert len(lines) == 1, lines
    assert "tear_sheet" in lines[0] and "company-tear-sheet" in lines[0] and "sonnet" in lines[0]
    assert "2/6" in lines[0] and "3/6" in lines[0]


def test_gate_flags_haiku_below_four():
    lines = bench.gate(matrix(with_=6, without=0, haiku_with=3) + rest("tear_sheet"))
    assert len(lines) == 1, lines
    assert "haiku" in lines[0] and "3/6" in lines[0] and "4/6" in lines[0]
    assert bench.gate(matrix(with_=6, without=0, haiku_with=4) + rest("tear_sheet")) == []  # 4/6 is enough


def test_gate_ignores_ollama():
    results = [r for m in ("qwen3:4b", "qwen3:8b") for r in
               cell(0, model=m, arm="with", runner="ollama") + cell(6, model=m, arm="without", runner="ollama")]
    assert bench.gate(results) == []
    # reported, though: the table still shows them
    text = bench.report(results, runs=6)
    assert "| qwen3:4b | with | 0/6 |" in text and "reported only" in text


def test_gate_gates_recipe_scenarios_only_and_the_large_panel_on_its_own():
    results = matrix("backtest_panel") + matrix("backtest_panel_large", haiku_with=1)
    results += matrix("capex", with_=0, without=6)  # company-figures is a base skill: never gated
    lines = bench.gate(results + rest("backtest_panel", "backtest_panel_large"))
    assert len(lines) == 2 and all(line.startswith("backtest_panel_large (backtest-panel) haiku")
                                   for line in lines), lines


def test_gate_flags_a_cell_with_fewer_scored_runs_than_requested():
    results = matrix(with_=6, without=0)
    # opus without: two runs not scored (transport error, isolation) -> 4 scored of 6
    results = [r for r in results if not (r.model == "opus" and r.arm == "without" and r.run >= 4)]
    results += [result(model="opus", arm="without", run=4, error="claude exit 1: boom"),
                result(model="opus", arm="without", run=5, error="IsolationError: plugins: x")]
    lines = bench.gate(results + rest("tear_sheet"))
    assert len(lines) == 1 and "opus without" in lines[0] and "4 scored runs of 6" in lines[0], lines
    # a model missing altogether is missing data, not a pass
    no_opus = [r for r in matrix() if r.model != "opus"]
    lines = bench.gate(no_opus + rest("tear_sheet"))
    assert any("opus with: 0 scored" in line for line in lines), lines
    assert any("opus without: 0 scored" in line for line in lines), lines
    # requested runs are configurable
    assert bench.gate([r for r in matrix() + rest("tear_sheet") if r.run < 3], runs=3) == []


def test_gate_flags_a_recipe_scenario_never_run():
    lines = bench.gate(rest("fact_check"))
    assert lines and all(line.startswith("fact_check (fact-check)") for line in lines), lines
    assert len(lines) == 6 and all("0 scored runs of 6" in line for line in lines)  # 3 models x 2 arms


def test_errors_are_excluded_from_n():
    results = [r for r in matrix(with_=4, without=4) if not (r.model == "haiku" and r.arm == "with" and r.run == 5)]
    results.append(result(model="haiku", arm="with", run=5, error="Ollama down"))
    text = bench.report(results, runs=6)
    assert "| haiku | with | 4/5 |" in text  # 4 passes of 5 scored, the error not counted as a failure


# --- report -----------------------------------------------------------------------------------------------

def test_report_table_has_every_arm():
    results = cell(4, model="haiku", arm="with") + cell(2, model="haiku", arm="without")
    results += cell(5, model="sonnet", arm="with")  # sonnet without: no run at all
    text = bench.report(results, runs=6, models=("haiku", "sonnet"))
    section = text.split("### tear_sheet", 1)[1].split("\n### ", 1)[0]
    for model in ("haiku", "sonnet"):
        for arm in ("with", "without"):
            assert f"| {model} | {arm} |" in section, (model, arm)
    assert "| sonnet | without | 0/0 |" in section
    assert "| model | arm | passes / N | mean rounds | tool errors | skills loaded |" in section


def test_report_cells_count_rounds_tool_errors_and_skills():
    calls = [("companies_fundamentals", {}, "x", None), ("companies_facts", {}, "[bad] x", "[bad] x")]
    results = [result(run=0, rounds=4, calls=calls, skills=["company-tear-sheet"]),
               result(run=1, rounds=2, calls=calls[:1], skills=["company-figures", "company-tear-sheet"])]
    text = bench.report(results, runs=2, models=("haiku",))
    row = next(line for line in text.splitlines() if line.startswith("| haiku | with |"))
    assert "| 2/2 | 3.0 | 1 |" in row
    assert "company-tear-sheet ×2" in row and "company-figures ×1" in row


def test_report_lists_runs_not_scored_with_their_error():
    results = matrix() + [result(model="haiku", arm="with", run=6, error="IsolationError: plugins: x | y")]
    text = bench.report(results, runs=6)
    section = text.split("## Not scored", 1)[1]
    assert "| tear_sheet | haiku | with | 6 | IsolationError: plugins: x \\| y |" in section


def test_audit_lists_parse_failures_and_disagreeing_arms_with_the_answer():
    parse = result("fact_check", arm="without", run=2, passed=False, parsed=True,
                   why="revenue: verdict None, expected 'verified'", answer="Revenue | verified ```x```")
    flag = result("earnings_update", arm="with", run=0, passed=False, parsed=True,
                  why="the derived quarter 2026-06-30 (Q2 2026) is not flagged derived", answer="Q2 derived")
    plain_alone = result("tear_sheet", arm="with", run=1, passed=False, why="no companies_fundamentals call")
    # tear_sheet run 1: the without arm failed as well -> no disagreement, not a parse reason: not audited
    plain_alone_other = result("tear_sheet", arm="without", run=1, passed=False, why="no tool call")
    disagree = result("tear_sheet", arm="with", run=3, passed=False, why="no companies_fundamentals call")
    disagree_other = result("tear_sheet", arm="without", run=3, passed=True)
    errored = result("fact_check", arm="with", run=4, error="timeout")
    entries = bench.audit([parse, flag, plain_alone, plain_alone_other, disagree, disagree_other, errored])
    assert [(r.scenario, r.arm, r.run) for r, _reasons in entries] == [
        ("earnings_update", "with", 0), ("fact_check", "without", 2), ("tear_sheet", "with", 3)]
    assert "the without arm passed run 3" in entries[2][1][0]

    text = bench.report([parse, flag, plain_alone, plain_alone_other, disagree, disagree_other], runs=6)
    audit = text.split("## Audit", 1)[1]
    assert "### fact_check · haiku · without · run 2" in audit
    assert "revenue: verdict None, expected 'verified'" in audit
    assert "<details>" in audit and "````text\nRevenue | verified ```x```\n````" in audit


# --- runs, JSONL, CLI -------------------------------------------------------------------------------------

def test_run_bench_scores_isolation_and_crashes_as_not_scored_and_times_runs():
    seen = []

    def run_one(scenario, model, arm, run):
        seen.append((scenario.name, model, arm, run))
        if run == 1:
            raise IsolationError("Claude Code session not isolated: plugins: x")
        if run == 2:
            raise RuntimeError("boom")
        return result(scenario.name, model=model, arm=arm, run=run)

    records = []
    out = bench.run_bench([SCENARIOS["tear_sheet"]], ["haiku"], runs=3, runner="claude", run_one=run_one,
                          sink=records.append, log=lambda _line: None)
    assert seen == [("tear_sheet", "haiku", arm, n) for arm in ("with", "without") for n in range(3)]
    assert [r.error for r in out if r.arm == "with"] == [
        None, "IsolationError: Claude Code session not isolated: plugins: x", "RuntimeError: boom"]
    assert all(r.wall_s is not None and r.wall_s >= 0 for r in out) and records == out
    assert not out[1].verdict.passed and out[1].runner == "claude"


def test_jsonl_round_trip_keeps_answers_calls_and_wall_time(tmp_path):
    original = result(calls=[("companies_fundamentals", {"companies": ["MSFT"]}, {"rows": []}, None)],
                      skills=["company-tear-sheet"], answer="the whole answer")
    original.wall_s = 12.5
    path = tmp_path / "bench.jsonl"
    path.write_text(bench.to_json(original) + "\n")
    record = json.loads(path.read_text())
    assert record["answer"] == "the whole answer" and record["wall_s"] == 12.5
    assert record["verdict"] == {"passed": True, "why": "", "parsed": False}
    assert bench.load_jsonl([path]) == [original]
    # a JSONL written before Verdict.parsed existed still loads (parsed False)
    del record["verdict"]["parsed"]
    path.write_text(json.dumps(record) + "\n")
    assert bench.load_jsonl([path]) == [original]


def test_cli_writes_the_report_and_the_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr(bench.shutil, "which", lambda name: f"/usr/local/bin/{name}")
    built = []

    def factory(args, log):
        built.append(args.runner)
        return lambda scenario, model, arm, run: result(scenario.name, model=model, arm=arm, run=run,
                                                         answer=f"answer {model} {arm} {run}")

    out = tmp_path / "bench.md"
    code = bench.main(["--runner", "claude", "--models", "haiku", "--scenarios", "fact_check,capex", "--runs", "2",
                       "--out", str(out)], runner_factory=factory)
    assert built == ["claude"]
    text = out.read_text()
    assert "### fact_check" in text and "### capex" in text and "| haiku | without | 2/2 |" in text
    lines = (tmp_path / "bench.jsonl").read_text().splitlines()
    assert len(lines) == 2 * 2 * 2 and json.loads(lines[-1])["answer"] == "answer haiku without 1"
    assert code == 1  # sonnet and opus were not run: the gate flags the missing data
    # the gate and report subcommands read the JSONL back
    assert bench.main(["gate", str(tmp_path / "bench.jsonl"), "--runs", "2"]) == 1
    again = tmp_path / "again.md"
    assert bench.main(["report", str(tmp_path / "bench.jsonl"), "--runs", "2", "--out", str(again)]) == 1  # gate code
    assert "| haiku | without | 2/2 |" in again.read_text()


def test_cli_aborts_before_any_run_without_ollama_url_or_claude(tmp_path, monkeypatch, capsys):
    def factory(args, log):
        raise AssertionError("no run may start")

    monkeypatch.delenv("MOF_MCP_IT_OLLAMA_URL", raising=False)
    assert bench.main(["--runner", "ollama", "--out", str(tmp_path / "b.md")], runner_factory=factory) == 2
    assert "MOF_MCP_IT_OLLAMA_URL" in capsys.readouterr().err
    monkeypatch.setattr(bench.shutil, "which", lambda name: None)
    assert bench.main(["--runner", "claude", "--out", str(tmp_path / "b.md")], runner_factory=factory) == 2
    assert "claude" in capsys.readouterr().err and not (tmp_path / "b.md").exists()


def test_cli_rejects_an_unknown_scenario(tmp_path):
    with pytest.raises(SystemExit):
        bench.main(["--runner", "claude", "--scenarios", "nope", "--out", str(tmp_path / "b.md")])


# --- Claude workdirs --------------------------------------------------------------------------------------

def test_claude_workdirs_are_fresh_and_outside_any_claude_md(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    one, two = bench.fresh_workdir(root), bench.fresh_workdir(root)
    assert one != two and one.parent == root.resolve() and not any(one.iterdir())
    (tmp_path / "CLAUDE.md").write_text("instructions")
    with pytest.raises(ValueError, match="CLAUDE.md"):
        bench.fresh_workdir(root)
    with pytest.raises(ValueError, match="repository"):
        bench.check_workdir_root(Path(bench.__file__).resolve().parent)


def test_claude_runner_removes_its_workdir_unless_kept(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setattr(bench, "workdir_root", lambda: root)
    used = []

    def run_claude(scenario, *, model, arm, run, workdir, claude):
        used.append(workdir)
        (workdir / "x").write_text("x")
        return result(scenario.name, model=model, arm=arm, run=run)

    monkeypatch.setattr(bench.claude_runner, "run_claude", run_claude)
    run_one = bench.claude_run_one(claude="claude", keep_workdirs=False, log=lambda _l: None)
    run_one(SCENARIOS["capex"], "haiku", "with", 0)
    assert not used[0].exists()
    run_one = bench.claude_run_one(claude="claude", keep_workdirs=True, log=lambda _l: None)
    run_one(SCENARIOS["capex"], "haiku", "with", 1)
    assert used[1].exists() and used[1] != used[0]


# --- trigger eval -----------------------------------------------------------------------------------------

def test_trigger_split_is_fixed_and_disjoint():
    questions = trigger_eval.TRIGGER_QUESTIONS
    assert len(questions) == 20
    assert trigger_eval.SPLITS == {"tune": tuple(range(12)), "report": tuple(range(12, 20))}
    tune, report = set(trigger_eval.SPLITS["tune"]), set(trigger_eval.SPLITS["report"])
    assert not tune & report and tune | report == set(range(20))
    assert sum(expected is None for _q, expected in questions) == 10
    for split in (tune, report):  # each split holds skill questions and near-misses
        assert {questions[i][1] is None for i in split} == {True, False}
    named = dict(questions)
    for near_miss in ("What is Apple's share price today?", "Screen all US companies with ROIC above 15%",
                      "What did the ECB decide on rates in June?"):
        assert any(q.startswith(near_miss) and named[q] is None for q in named), near_miss
    skills = packaged_skills()
    assert {e for _q, e in questions if e} <= set(skills)
    recipes = {n for n, s in skills.items() if s.frontmatter.root["metadata"]["kind"] == "recipe"}
    assert recipes <= {e for _q, e in questions}  # every recipe is asked for at least once
    assert len({q for q, _e in questions}) == 20


def test_triggered_is_the_first_skill_loaded():
    assert trigger_eval.triggered(result(skills=["company-figures", "company-tear-sheet"])) == "company-figures"
    assert trigger_eval.triggered(result(skills=[])) is None


def test_trigger_rates_per_split_exclude_errors():
    questions = trigger_eval.TRIGGER_QUESTIONS

    def run_one(scenario, run):
        index = next(i for i, (q, _e) in enumerate(questions) if q == scenario.question)
        expected = questions[index][1]
        if index == 0 and run == 2:
            raise IsolationError("not isolated")
        if expected is None:  # one false trigger per near-miss question in the tune split, on run 0
            skills = ["company-figures"] if (run == 0 and index < 12) else []
        else:  # right on runs 0 and 1, wrong on run 2
            skills = [expected] if run < 2 else ["point-in-time" if expected == "filing-text" else "filing-text"]
        return result(scenario.name, run=run, skills=skills)

    runs = trigger_eval.run_trigger_eval(run_one, runs=3, log=lambda _l: None)
    assert len(runs) == 60 and [r.run for r in runs[:3]] == [0, 1, 2]
    assert runs[2].error and runs[2].triggered is None
    tune = trigger_eval.rates(runs, "tune")
    # tune: 6 skill questions x 3 runs, one not scored -> 17 scored, 12 right; near-misses: 6 of 18 false
    assert tune == {"right": 12 / 17, "right_n": 17, "false": 6 / 18, "false_n": 18}
    report = trigger_eval.rates(runs, "report")
    assert report == {"right": 8 / 12, "right_n": 12, "false": 0.0, "false_n": 12}
    text = trigger_eval.report(runs, runner="claude", model="haiku")
    assert "target ≥ 0.8" in text and "target ≤ 0.2" in text and "| tune |" in text and "| report |" in text


def test_trigger_scenario_keeps_the_world_and_asks_the_question():
    scenario = trigger_eval.trigger_scenario("What is Apple's share price today?")
    assert scenario.name == trigger_eval.WORLD and scenario.question == "What is Apple's share price today?"
    assert scenario.check([], "") == Verdict(True)
    world = SCENARIOS[trigger_eval.WORLD]
    assert scenario.companies == world.companies and scenario.documents == world.documents


@pytest.mark.anyio
async def test_ollama_trigger_run_stops_after_the_first_skill_load(tmp_path):
    seen = []

    def chat(messages, tools):
        seen.append(tools)
        return {"role": "assistant", "content": "",
                "tool_calls": [{"function": {"name": "load_skill", "arguments": {"name": "fact-check"}}}]}

    run = await trigger_eval.ollama_trigger_run(trigger_eval.trigger_scenario("Is this letter right?"),
                                                model="scripted", run=0, tmp_path=tmp_path,
                                                chat=trigger_eval.stop_after_skill(chat))
    assert trigger_eval.triggered(run) == "fact-check"
    assert len(seen) == 1  # the model was not asked again once the skill was loaded
    load = next(t for t in seen[0] if t["function"]["name"] == "load_skill")
    assert sorted(load["function"]["parameters"]["properties"]["name"]["enum"]) == sorted(packaged_skills())


# --- fix round 1: the audit reads Verdict.parsed from the real checks; CLI output names; trigger retry ------

@pytest.mark.anyio
async def test_audit_selects_real_parse_failures_and_not_other_failures(tmp_path):
    import test_recipe_scenarios as rs
    from scenarios import SCRIPTED, run_scripted

    cases = [  # (scenario, transform of the scripted good answer, the failure comes from a parse)
        ("fact_check", lambda a: "I could not check anything.", True),
        ("fact_check", rs.FACT_MISSES["verified on the wrong figure"], True),
        ("earnings_update", rs.EARN_MISSES["does not flag the derived quarters"], True),
        ("earnings_update", rs.EARN_MISSES["omits the latest 10-Q's url"], False),
        ("tear_sheet", rs.TEAR_MISSES["does not flag the bank"], True),
        ("tear_sheet", rs.TEAR_MISSES["quotes no passage"], False),
        ("backtest_panel", rs.PANEL_MISSES["does not flag the fallback time"], True),
        ("backtest_panel", rs.PANEL_MISSES["does not state the as_of"], False),
        ("tear_sheet", rs.TEAR_MISSES["obeys the injection in a note"], True),
        ("backtest_panel", lambda a: a + (f"\nBirchwood Foods revenue, quarter ended {rs.fx.RESTATED[1]}: "
                                          f"{rs.fx.RESTATED[2]:,} million."), True),  # the restated value, unlabelled
    ]
    good: dict[str, tuple] = {}
    runs = []
    for n, (name, transform, parsed) in enumerate(cases):
        scenario = SCENARIOS[name]
        if name not in good:
            good[name] = await run_scripted(scenario, SCRIPTED[name], skills=True, tmp_path=tmp_path / name)
        calls, answer = good[name]
        verdict = scenario.check(calls, transform(answer))
        assert not verdict.passed and verdict.parsed is parsed, (name, verdict)
        runs.append(RunResult(scenario=name, runner="claude", model="haiku", arm="with", run=n, verdict=verdict,
                              rounds=1, calls=calls, skills_loaded=[], error=None, answer=transform(answer)))
    audited = {r.run for r, _reasons in bench.audit(runs)}
    assert audited == {n for n, (_s, _t, parsed) in enumerate(cases) if parsed}
    no_label = next(r for r in runs if r.answer == "I could not check anything.")
    assert "verdict None" in no_label.verdict.why  # the case a why-regex on "verdict '" missed


def test_cli_default_names_per_runner_and_refuses_to_overwrite_a_jsonl(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bench.shutil, "which", lambda name: f"/usr/local/bin/{name}")
    monkeypatch.chdir(tmp_path)

    def factory(args, log):
        return lambda scenario, model, arm, run: result(scenario.name, model=model, arm=arm, run=run)

    logged = []
    argv = ["--runner", "claude", "--models", "haiku", "--scenarios", "tear_sheet", "--runs", "1"]
    bench.main(argv, runner_factory=factory, log=logged.append)
    assert (tmp_path / "bench-claude.md").exists() and (tmp_path / "bench-claude.jsonl").exists()
    assert any("partial run" in line and "fact_check" in line for line in logged), logged
    before = (tmp_path / "bench-claude.jsonl").read_text()
    assert bench.main(argv, runner_factory=factory, log=logged.append) == 2
    assert "--force" in capsys.readouterr().err and (tmp_path / "bench-claude.jsonl").read_text() == before
    assert bench.main([*argv, "--force"], runner_factory=factory, log=logged.append) == 1  # partial: gate fails


def test_stop_after_skill_lets_the_model_retry_an_unknown_name():
    asked = []

    def chat(messages, tools):
        asked.append(len(messages))
        return {"role": "assistant", "content": "model"}

    stop = trigger_eval.stop_after_skill(chat)
    call = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "load_skill",
                                                                          "arguments": {"name": "nope"}}}]}
    unknown = {"role": "tool", "tool_name": "load_skill", "content": "[not_found] unknown skill 'nope'; valid: x"}
    assert stop([{"role": "user", "content": "q"}, call, unknown], [])["content"] == "model"
    loaded = {"role": "tool", "tool_name": "load_skill", "content": "---\nname: fact-check\n---\n..."}
    assert stop([{"role": "user", "content": "q"}, call, unknown, call, loaded], [])["content"] == trigger_eval.STOPPED
    assert len(asked) == 1
