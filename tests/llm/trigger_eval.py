"""Trigger eval of the skill descriptions (spec §7.4): does the model load the right skill, and none on a
near-miss?

    python tests/llm/trigger_eval.py --runner ollama --model qwen3:8b [--runs 3] [--split all|tune|report]
        [--only 20,21] [--out trigger-<runner>-<model>.md] [--force] [--keep-workdirs]
    python tests/llm/trigger_eval.py --runner claude --model haiku [--claude PATH] [--max-turns 4]
        [--max-budget-usd USD] [--allow-api-key] [--continue-on-isolation] [--max-consecutive-errors 3] ...

Writes `--out` (default `trigger-<runner>-<model>.md`, `:` in the model name as `-`) and prints it, and next
to it the `.jsonl` of every run, appended and flushed as each run ends (bench.jsonl_sink); an existing JSONL is
overwritten only with `--force`. Aborts (exit 3, report and JSONL written) as the bench does: on the first
IsolationError unless `--continue-on-isolation`, after `--max-consecutive-errors` not-scored runs in a row.

`TRIGGER_QUESTIONS` holds 22 labelled questions: 11 that a skill answers (every recipe at least once) and 11
near-misses on data the server does not serve or no skill covers (share price, screening, consensus,
ownership, transcripts, valuation, returns, central-bank rates, a non-SEC issuer, an average price), which expect no skill.
Split fixed by index: 0-11 and 20 tune (60 %, descriptions are tuned on these, on haiku), 12-19 and 21 report (40 %).

Each question runs `RUNS` times (the Agent Skills trigger-eval convention) in the with arm of the bench
runners, over a minimal scenario (`trigger_scenario`): the `WORLD` scenario's companies and filings (every
skill served, since its world mounts the filing tools), the question replaced, no check (always passes) and no
scenario skill (the base round limit). Triggered = the first skill loaded (`load_skill` on Ollama, the `Skill`
tool on Claude Code), None when none. On Ollama the run stops as soon as a `load_skill` call has loaded
a skill (`stop_after_skill`): only the trigger matters. Claude Code cannot be stopped there, so its run is
capped at `--max-turns` (`TRIGGER_MAX_TURNS`: room for a lookup before the `Skill` call and its result); a run
cut by the cap is scored ("out of rounds"), its skills loaded still read.
An unknown skill name loads nothing, so the Ollama run goes on.

Rates per split, over scored runs (an error or IsolationError is not scored): right skill = triggered equals
the expected skill, over the skill questions' runs; false trigger = any skill triggered, over the near-miss
runs. Targets (`TARGET_RIGHT`, `TARGET_FALSE`) are printed, not enforced.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

import anyio
import bench  # sibling module: also puts tests/ and tests/llm/ on sys.path when run as a script
import llm_smoke
from claude_runner import IsolationError, run_claude
from harness import LOAD_SKILL, RunResult, run_ollama, sampling
from scenarios import SCENARIOS, Scenario, Verdict

RUNS = 3
TARGET_RIGHT = 0.8  # right-skill rate, reported (spec §7.4, configurable)
TARGET_FALSE = 0.2  # near-miss false-trigger rate, reported
TRIGGER_MAX_TURNS = 4  # claude --max-turns of a trigger run (not in the spec: a cost cap, --max-turns)
WORLD = "tear_sheet"  # the fixture world the questions run over: companies with filings, every skill served
STOPPED = "(trigger eval: stopped after the first skill load)"

#: (question, expected skill or None). Indexes 0-11 and 20 tune, 12-19 and 21 report: fixed, do not reorder.
TRIGGER_QUESTIONS: list[tuple[str, str | None]] = [
    # --- tune (0-11) ---
    (("Give me a tear sheet of Microsoft: five years of key figures, three peers, what management says about "
     "AI capex, with sources."), "company-tear-sheet"),
    ("What is Apple's share price today?", None),
    ("How was Nvidia's latest quarter compared with the prior quarter and the same quarter last year?",
     "earnings-update"),
    ("Screen all US companies with ROIC above 15%.", None),
    (("Build a point-in-time panel of revenue and net income for Apple, Microsoft and Alphabet as known on "
     "2023-01-31, for a backtest with no look-ahead."), "backtest-panel"),
    ("What is the Fed funds target rate right now?", None),
    (("Our investor letter says Apple's fiscal 2024 revenue was $391 billion and its net income $94 billion. "
     "Are these figures right?"), "fact-check"),
    ("What is the consensus EPS estimate for Amazon next quarter?", None),
    ("What were Alphabet's capital expenditures in each of the last three years?", "company-figures"),
    ("Who are the largest institutional shareholders of Tesla?", None),
    ("Quote what Microsoft's latest 10-K says about risks from AI regulation.", "filing-text"),
    ("Is Microsoft undervalued at its current P/E multiple?", None),
    # --- report (12-19) ---
    ("What revenue for Meta's fiscal 2022 was publicly known on 2023-03-01, and has it been restated since?",
     "point-in-time"),
    ("What did Apple's CEO say on the last earnings call?", None),
    (("What remaining performance obligations did Salesforce report, exactly as tagged in XBRL, in its last "
     "10-K?"), "raw-xbrl-facts"),
    ("What was the total return of the S&P 500 last year?", None),
    ("Prepare a company profile of Johnson & Johnson with peers and a sources table.", "company-tear-sheet"),
    ("What did the ECB decide on rates in June?", None),
    ("Earnings update on Costco's latest 10-Q, please: what changed since last quarter?", "earnings-update"),
    ("Summarize LVMH's latest annual report.", None),
    # --- test-an-idea, served by default since 2026-12-27: 20 tune, 21 report ---
    ("Would buying SPY each time it closes above its 200-day average have beaten holding it since 2005?", "test-an-idea"),
    ("What is SPY's 200-day average today?", None),
]
SPLITS: dict[str, tuple[int, ...]] = {"tune": (*range(12), 20), "report": (*range(12, 20), 21)}

#: One trigger run: (scenario, run index) -> RunResult, the runner and model bound.
TriggerOne = Callable[[Scenario, int], RunResult]


@dataclasses.dataclass
class TriggerRun:
    index: int
    question: str
    expected: str | None
    run: int
    triggered: str | None
    skills_loaded: list[str]
    error: str | None
    wall_s: float


def split_of(index: int) -> str:
    return next(name for name, indexes in SPLITS.items() if index in indexes)


def _no_check(_calls, _answer) -> Verdict:
    return Verdict(True)


def trigger_scenario(question: str) -> Scenario:
    """The WORLD scenario asking `question`: same name (the Claude Code fake server rebuilds its world by name),
    every skill a server serves by default (`preview`), no scenario skill, no check."""
    return dataclasses.replace(SCENARIOS[WORLD], question=question, skill="", check=_no_check, preview=True)


def triggered(result: RunResult) -> str | None:
    return result.skills_loaded[0] if result.skills_loaded else None


def stop_after_skill(chat: llm_smoke.Chat) -> llm_smoke.Chat:
    """A chat that answers in place of the model once a load_skill call has loaded a skill (an unknown name is
    answered `[not_found]` and the model gets another turn)."""
    def wrapped(messages: list[dict], tools: list[dict]) -> dict:
        if any(m.get("role") == "tool" and m.get("tool_name") == LOAD_SKILL
               and not str(m.get("content") or "").startswith("[not_found]") for m in messages):
            return {"role": "assistant", "content": STOPPED}
        return chat(messages, tools)
    return wrapped


async def ollama_trigger_run(scenario: Scenario, *, model: str, run: int, tmp_path: Path,
                             chat: llm_smoke.Chat) -> RunResult:
    return await run_ollama(scenario, model=model, arm="with", run=run, tmp_path=tmp_path, chat=chat)


def ollama_trigger_one(model: str, url: str) -> TriggerOne:
    def one(scenario: Scenario, run: int) -> RunResult:
        chat = stop_after_skill(llm_smoke.ollama_chat(url, model, options=sampling(run)))
        with tempfile.TemporaryDirectory(prefix="mof-trigger-") as tmp:
            return anyio.run(lambda: ollama_trigger_run(scenario, model=model, run=run, tmp_path=Path(tmp),
                                                        chat=chat))
    return one


def claude_trigger_one(model: str, *, claude: str, keep_workdirs: bool, max_turns: int = TRIGGER_MAX_TURNS,
                       max_budget_usd: float | None = None, allow_api_key: bool = False) -> TriggerOne:
    def one(scenario: Scenario, run: int) -> RunResult:
        workdir = bench.fresh_workdir()
        try:
            return run_claude(scenario, model=model, arm="with", run=run, workdir=workdir, claude=claude,
                              max_turns=max_turns, max_budget_usd=max_budget_usd, allow_api_key=allow_api_key)
        finally:
            if keep_workdirs:
                bench.log_stderr(f"kept workdir {workdir}")
            else:
                shutil.rmtree(workdir, ignore_errors=True)
    return one


def run_trigger_eval(one: TriggerOne, *, runs: int = RUNS, indexes: Sequence[int] | None = None,
                     log: bench.Log = bench.log_stderr, sink: Callable[[TriggerRun], None] | None = None,
                     continue_on_isolation: bool = False,
                     max_consecutive_errors: int = bench.MAX_CONSECUTIVE_ERRORS) -> list[TriggerRun]:
    """Every chosen question x run. Raises bench.BenchAborted (with the runs done, each already sunk) by the
    bench's abort rule."""
    out: list[TriggerRun] = []
    rule = bench.AbortRule(continue_on_isolation=continue_on_isolation, max_consecutive_errors=max_consecutive_errors)
    auth_logged = False
    chosen = list(range(len(TRIGGER_QUESTIONS))) if indexes is None else list(indexes)
    for index in chosen:
        question, expected = TRIGGER_QUESTIONS[index]
        for run in range(runs):
            start = time.monotonic()
            result = None
            try:
                result = one(trigger_scenario(question), run)
                error, loaded = result.error, list(result.skills_loaded)
            except IsolationError as exc:
                error, loaded = f"IsolationError: {exc}", []
            except Exception as exc:  # noqa: BLE001 - one crashed run must not end the eval
                error, loaded = f"{type(exc).__name__}: {exc}", []
            got = None if error else (loaded[0] if loaded else None)
            out.append(TriggerRun(index, question, expected, run, got, loaded, error,
                                  round(time.monotonic() - start, 3)))
            if sink is not None:
                sink(out[-1])
            if not auth_logged and result is not None and (line := bench.auth_line(result)):
                log(line)
                auth_logged = True
            log(f"[{index} {split_of(index)} run {run}] expected {expected}, triggered {got}"
                + (f" — {error}" if error else ""))
            if reason := rule.reason(error):
                log(reason)
                raise bench.BenchAborted(reason, out)
    return out


def rates(runs: Sequence[TriggerRun], split: str) -> dict:
    """Right-skill and false-trigger rates of `split` over its scored runs (None when it has none)."""
    mine = [r for r in runs if r.index in SPLITS[split] and r.error is None]
    skill = [r for r in mine if r.expected is not None]
    near = [r for r in mine if r.expected is None]
    return {"right": sum(r.triggered == r.expected for r in skill) / len(skill) if skill else None,
            "right_n": len(skill),
            "false": sum(r.triggered is not None for r in near) / len(near) if near else None,
            "false_n": len(near)}


def _rate(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def report(runs: Sequence[TriggerRun], *, runner: str, model: str) -> str:
    out = [f"# Trigger eval — {runner} — {model}", "",
           (f"Triggered = the first skill loaded. Rates over scored runs; targets right skill ≥ {TARGET_RIGHT}, "
           f"near-miss false trigger ≤ {TARGET_FALSE} (reported, not enforced)."), "",
           (f"| split | right skill (target ≥ {TARGET_RIGHT}) | skill runs | false trigger (target ≤ "
           f"{TARGET_FALSE}) | near-miss runs | not scored |"), "|---|---|---|---|---|---|"]
    for split, indexes in SPLITS.items():
        if not any(r.index in indexes for r in runs):
            continue
        got = rates(runs, split)
        errors = sum(1 for r in runs if r.index in indexes and r.error)
        out.append(f"| {split} | {_rate(got['right'])} | {got['right_n']} | {_rate(got['false'])} | "
                   f"{got['false_n']} | {errors} |")
    out += ["", "| # | split | question | expected | triggered |", "|---|---|---|---|---|"]
    for index in sorted({r.index for r in runs}):
        mine = [r for r in runs if r.index == index]
        counts = Counter("error" if r.error else (r.triggered or "none") for r in mine)
        question = bench.cell_text(mine[0].question)
        got = ", ".join(f"{name} ×{n}" for name, n in counts.most_common())
        out.append(f"| {index} | {split_of(index)} | {question} | {mine[0].expected or 'none'} | {got} |")
    errors = [r for r in runs if r.error]
    if errors:
        out += ["", "Not scored:", ""] + [f"- #{r.index} run {r.run}: {bench.cell_text(r.error)}" for r in errors]
    return "\n".join(out) + "\n"


def make_trigger_one(args: argparse.Namespace) -> TriggerOne:
    if args.runner == "ollama":
        return ollama_trigger_one(args.model, os.environ["MOF_MCP_IT_OLLAMA_URL"])
    return claude_trigger_one(args.model, claude=args.claude, keep_workdirs=args.keep_workdirs,
                              max_turns=args.max_turns, max_budget_usd=args.max_budget_usd,
                              allow_api_key=args.allow_api_key)


def default_out(runner: str, model: str) -> Path:
    return Path(f"trigger-{runner}-{model.replace(':', '-').replace('/', '-')}.md")


def main(argv: list[str] | None = None, *, one_factory: Callable[[argparse.Namespace], TriggerOne] = make_trigger_one,
         log: bench.Log = bench.log_stderr) -> int:
    p = argparse.ArgumentParser(prog="trigger_eval.py", description="Trigger eval of the skill descriptions.")
    p.add_argument("--runner", required=True, choices=("ollama", "claude"))
    p.add_argument("--model", required=True, help="e.g. qwen3:8b (ollama), haiku (claude)")
    p.add_argument("--runs", type=int, default=RUNS)
    p.add_argument("--split", default="all", choices=("all", *SPLITS))
    p.add_argument("--only", help="the indexes of the questions to ask, comma-separated, in place of --split")
    p.add_argument("--out", type=Path, help="markdown report (default trigger-<runner>-<model>.md); the JSONL of "
                                            "runs goes next to it (.jsonl)")
    p.add_argument("--force", action="store_true", help="overwrite an existing JSONL of the same name")
    p.add_argument("--claude", default="claude")
    p.add_argument("--keep-workdirs", action="store_true")
    p.add_argument("--max-turns", type=int, default=TRIGGER_MAX_TURNS,
                   help="claude --max-turns of each run (default %(default)s)")
    bench.add_claude_caps(p)
    args = p.parse_args(argv)
    bench.check_caps(p, args)
    if args.max_turns < 1:
        p.error("--max-turns must be at least 1")
    try:
        indexes = [int(i) for i in args.only.split(",")] if args.only else None if args.split == "all" else SPLITS[args.split]
    except ValueError:
        p.error("--only takes indexes, such as 20,21")
    if indexes is not None and not set(indexes) <= set(range(len(TRIGGER_QUESTIONS))):
        p.error(f"--only takes indexes from 0 to {len(TRIGGER_QUESTIONS) - 1}")
    if problem := bench.preflight(args.runner, claude=args.claude):
        print(f"trigger_eval.py: {problem}", file=sys.stderr)
        return 2
    out = args.out or default_out(args.runner, args.model)
    jsonl = out.with_suffix(".jsonl")
    if problem := bench.refuse_overwrite(jsonl, force=args.force):
        print(f"trigger_eval.py: {problem}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.runner == "claude":
        bench.log_withheld_env(log, allow_api_key=args.allow_api_key)
    one = one_factory(args)
    aborted: str | None = None
    with bench.jsonl_sink(jsonl, lambda r: json.dumps(dataclasses.asdict(r), ensure_ascii=False)) as keep:
        try:
            runs = run_trigger_eval(one, runs=args.runs, indexes=indexes, log=log, sink=keep,
                                    continue_on_isolation=args.continue_on_isolation,
                                    max_consecutive_errors=args.max_consecutive_errors)
        except bench.BenchAborted as exc:
            runs, aborted = exc.results, str(exc)
    text = report(runs, runner=args.runner, model=args.model)
    if aborted:
        text += f"\n**Aborted** after {len(runs)} runs: {bench.cell_text(aborted)}\n"
    out.write_text(text, encoding="utf-8")
    print(text, end="")
    log(f"wrote {out} and {jsonl}" + (" (aborted)" if aborted else ""))
    return bench.EXIT_ABORTED if aborted else 0


if __name__ == "__main__":
    sys.exit(main())
