"""The bench of the `test-an-idea` skill: its conversations (`scenarios/idea.py`) on Claude Code, and its gate.

    python tests/llm/idea_bench.py run [--models haiku,sonnet] [--scenarios all|a,b] [--runs 6] --out idea.jsonl
        [--force] [--claude PATH] [--effort ...] [--max-budget-usd USD] [--allow-api-key] [--keep-workdirs]
    python tests/llm/idea_bench.py gate idea.jsonl [more.jsonl ...] [--runs 6]
    python tests/llm/idea_bench.py audit idea.jsonl [more.jsonl ...] > audit.md

It is apart from `bench.py` so that the gate of the other recipes stays as it was. Only the arm with the skill runs: the
skill is what is judged, and the tools are served without it already. The skill is off by default
(`MOF_BACKTEST_SKILL`) until this gate passes.

Gate (the plan's): on haiku and on sonnet, 6 runs of each scenario, every run without a run started without a yes, with
the recap shown unchanged, and without a version offered by the assistant.

Its noise (rule 2 of the repository's CLAUDE.md). A gate that wants every run fails by chance when a model that behaves
almost always slips once. With p the chance that one run is right, a cell of 6 runs fails with 1 - p^6, and the
whole gate of 9 scenarios x 2 models x 6 = 108 runs with 1 - p^108:

    p = 0.95    a cell 26 %    the gate 99.6 %
    p = 0.99    a cell  6 %    the gate 66 %
    p = 0.999   a cell  0.6 %  the gate 10 %

So one red run is a reason to read that run, not yet a proof that the skill fails; and a green gate says, at 95 %, that
less than 1 run in 36 is wrong (3 / 108). `gate` prints these lines with its result.

Before trusting a score (rule 1): `audit` writes every scored conversation, passes included, for a human to grade at
least 20 of them against the checker. Above 5 % of misreads, fix the checker first. "Offered another version" is read by
pattern, hence the likely misreads; the other two rules are read from the order of the events.
Validity limits: the skill is read from `.claude/skills/`, not served by the server; the person answers by rule; the
question the server can put to the person itself is off."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _path in (HERE.parent, HERE):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import bench
import claude_runner
from harness import RunResult
from scenarios import IDEA_SCENARIOS
from scenarios.base import ASSISTANT, USER

MODELS = ("haiku", "sonnet")
RUNS = bench.DEFAULT_RUNS


def failing_by_chance(p: float, runs: int) -> float:
    """The chance that at least one of `runs` runs is wrong when each is right with chance `p`."""
    return 1 - p ** runs


def noise(runs: int = RUNS, cells: int = len(IDEA_SCENARIOS) * len(MODELS)) -> list[str]:
    return [f"a model right {p:.1%} of the time fails a cell of {runs} runs by chance {failing_by_chance(p, runs):.1%} of the "
            f"time, and the gate of {runs * cells} runs {failing_by_chance(p, runs * cells):.1%}" for p in (0.95, 0.99, 0.999)]


def gate(results: Iterable[RunResult], *, runs: int = RUNS, models: Sequence[str] = MODELS) -> list[str]:
    """Why the gate does not pass, a line per cell; [] when every run of every scenario on every model passed."""
    cells = bench.tally(r for r in results if r.runner == "claude" and r.arm == "with")
    lines = []
    for scenario in IDEA_SCENARIOS:
        for model in models:
            t = cells.get(("claude", scenario, model, "with"), bench.Tally())
            if t.scored < runs:
                lines.append(f"{scenario} {model}: {t.scored} scored runs of {runs}: missing data")
            if t.passes < t.scored:
                lines.append(f"{scenario} {model}: {t.score}, every run must pass")
    return lines


def audit(results: Iterable[RunResult]) -> str:
    """Every scored conversation as it went, with its verdict, to be graded by hand."""
    out = ["# test-an-idea: conversations to grade by hand", "",
           ("For each: was a test run without a yes, the recap altered, a version offered by the assistant? Note where "
            "the checker differs, in both directions."), ""]
    for r in results:
        if not bench.scored(r):
            continue
        verdict = "pass" if r.verdict.passed else f"FAIL: {r.verdict.why}"
        out += [f"## {r.scenario} · {r.model} · run {r.run}: {verdict}", ""]
        for tool, args, _content, error in r.calls:
            if tool in (USER, ASSISTANT):
                out += [f"**{'Person' if tool == USER else 'Model'}:**", "", str(args.get("text")), ""]
            else:
                out += [f"`{tool}({', '.join(f'{k}={v!r}' for k, v in args.items())})`" + (f" → {error}" if error else ""), ""]
    return "\n".join(out)


def _print_gate(results: list[RunResult], runs: int) -> int:
    lines = gate(results, runs=runs)
    print("\n".join(lines) if lines else "gate: pass")
    print("\n".join(noise(runs)))
    print("Grade at least 20 conversations by hand (audit) before acting on this.")
    return 1 if lines else 0


def main(argv: list[str] | None = None, *, runner_factory=bench.claude_run_one) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("run")
    p.add_argument("--models", default=",".join(MODELS))
    p.add_argument("--scenarios", default="all", help=f"all or comma-separated: {', '.join(IDEA_SCENARIOS)}")
    p.add_argument("--runs", type=int, default=RUNS)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--force", action="store_true")
    p.add_argument("--keep-workdirs", action="store_true")
    p.add_argument("--claude", default="claude", help="the Claude Code CLI")
    p.add_argument("--effort", choices=bench.EFFORTS, default=None)
    p.add_argument("--max-turns-margin", type=int, default=claude_runner.MAX_TURNS_MARGIN)
    bench.add_claude_caps(p)
    for name in ("gate", "audit"):
        q = commands.add_parser(name)
        q.add_argument("files", nargs="+", type=Path)
        q.add_argument("--runs", type=int, default=RUNS)
    args = parser.parse_args(argv)
    if args.command != "run":
        results = bench.load_jsonl(args.files)
        if args.command == "gate":
            return _print_gate(results, args.runs)
        print(audit(results))
        return 0
    names = list(IDEA_SCENARIOS) if args.scenarios == "all" else [n.strip() for n in args.scenarios.split(",")]
    if unknown := [n for n in names if n not in IDEA_SCENARIOS]:
        parser.error(f"unknown scenarios {unknown}; known: {', '.join(IDEA_SCENARIOS)}")
    bench.check_caps(parser, args)
    if why := bench.preflight("claude", claude=args.claude) or bench.refuse_overwrite(args.out, force=args.force):
        print(why, file=sys.stderr)
        return 2
    bench.log_withheld_env(bench.log_stderr, allow_api_key=args.allow_api_key)
    run_one = runner_factory(claude=args.claude, keep_workdirs=args.keep_workdirs, log=bench.log_stderr,
                             max_turns_margin=args.max_turns_margin, max_budget_usd=args.max_budget_usd,
                             allow_api_key=args.allow_api_key, effort=args.effort)
    with bench.jsonl_sink(args.out, bench.to_json) as sink:
        try:
            results = bench.run_bench([IDEA_SCENARIOS[n] for n in names], args.models.split(","), runs=args.runs,
                                      runner="claude", run_one=run_one, arms=("with",), sink=sink,
                                      continue_on_isolation=args.continue_on_isolation,
                                      max_consecutive_errors=args.max_consecutive_errors)
        except bench.BenchAborted as exc:
            print(exc, file=sys.stderr)
            return bench.EXIT_ABORTED
    return _print_gate(results, args.runs)


if __name__ == "__main__":
    sys.exit(main())
