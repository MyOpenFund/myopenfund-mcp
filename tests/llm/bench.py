"""The skill-vs-no-skill bench (spec §7.3): runs every scenario x model x arm, writes a markdown report and a
JSONL of every run, and applies the gate.

    python tests/llm/bench.py --runner ollama|claude [--models qwen3:4b,qwen3:8b] [--scenarios all|a,b]
        [--runs 6] [--arms with,without] [--out bench.md] [--claude PATH] [--keep-workdirs]
    python tests/llm/bench.py report bench.jsonl [more.jsonl ...] [--runs 6] [--out bench.md]
    python tests/llm/bench.py gate bench.jsonl [more.jsonl ...] [--runs 6]

A run writes `--out` (markdown) and, next to it, the same name with `.jsonl`: one `RunResult` per line (answer,
calls, skills loaded, error, `wall_s`), appended as each run ends, so an interrupted bench keeps its runs.
`report` re-renders the markdown from JSONL files (several: e.g. an Ollama and a Claude Code bench, or a
rerun); `gate` prints the gate lines. Both exit 1 when the gate fails or lacks data, 0 when it passes.

- Run `n` of a cell is index 0..runs-1, as in the harnesses (Ollama seed `SEED_BASE + n`; Claude Code has no
  seed, `n` is only recorded).
- A run that ends with a harness or transport `error`, raises `IsolationError` or crashes is **not scored**:
  listed in the report, left out of passes / N (N = scored runs). The gate flags every cell with fewer scored
  runs than requested, so missing data never reads as a pass.
- The Claude Code runner gets a fresh temp dir per run under the system temp dir, refused when that dir or an
  ancestor holds a CLAUDE.md, or when it lies in this repository or ~/code; removed after the run unless
  `--keep-workdirs`.
- A missing `MOF_MCP_IT_OLLAMA_URL` (ollama) or `claude` binary (claude) aborts before any run.

Gate (spec §7.3): for every recipe scenario (skill `metadata.kind: recipe`; `backtest_panel_large` is its own
row of `backtest-panel`), every one in `SCENARIOS` whether run or not, on Claude Code results only: with >= without (pass rates) on haiku, sonnet and opus,
haiku with >= 4/6, and `runs` scored runs in every cell. Ollama results are reported, never gated.

Audit: every scored failed run whose verdict says it failed on a parse of the answer's wording
(`Verdict.parsed`: verdict labels, derived / bank / fallback flags, scope statement, TTM label), and every
scored failed run whose other arm passed the same run index, with its full answer, to check misreads by hand
before acting on the gate.
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _path in (HERE.parent, HERE):  # tests/ (test_filings_indexer, fakes), tests/llm/ (scenarios, checks)
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import anyio
import claude_runner
import harness
from claude_runner import IsolationError
from harness import Arm, RunResult
from scenarios import SCENARIOS, Scenario, Verdict

from myopenfund_mcp.skills import packaged_skills

REPO = HERE.parents[1]
ARMS: tuple[Arm, ...] = ("with", "without")
DEFAULT_RUNS = 6  # spec §7.2: 6 runs per arm per model (configurable: --runs)
DEFAULT_MODELS = {"ollama": ("qwen3:4b", "qwen3:8b"), "claude": claude_runner.MODELS}
GATE_MODELS = claude_runner.MODELS  # with >= without on each of them
HAIKU = "haiku"
HAIKU_MIN = (4, 6)  # haiku with skill >= 4/6, as a rate (4/6 of the scored runs)
#: File names Claude Code reads as instructions from a project folder or its ancestors.
CLAUDE_MD_NAMES = ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md")

#: One run: (scenario, model, arm, run index) -> RunResult.
RunOne = Callable[[Scenario, str, Arm, int], RunResult]
Log = Callable[[str], None]


def log_stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


@functools.cache
def _kinds() -> dict[str, str | None]:
    kinds = {}
    for name, skill in packaged_skills().items():
        metadata = skill.frontmatter.root.get("metadata")
        kinds[name] = metadata.get("kind") if isinstance(metadata, dict) else None
    return kinds


def skill_of(scenario: str) -> str:
    return SCENARIOS[scenario].skill if scenario in SCENARIOS else "?"


def is_recipe(scenario: str) -> bool:
    return scenario in SCENARIOS and _kinds().get(SCENARIOS[scenario].skill) == "recipe"


def recipe_scenarios() -> list[str]:
    return [name for name in SCENARIOS if is_recipe(name)]


def scored(r: RunResult) -> bool:
    return r.error is None


# --- tallies and gate -------------------------------------------------------------------------------------

@dataclass
class Tally:
    passes: int = 0
    scored: int = 0
    not_scored: int = 0
    rounds: list[int] = field(default_factory=list)
    tool_errors: int = 0
    skills: Counter = field(default_factory=Counter)
    wall: list[float] = field(default_factory=list)

    @property
    def rate(self) -> Fraction:
        return Fraction(self.passes, self.scored) if self.scored else Fraction(0)

    @property
    def score(self) -> str:
        return f"{self.passes}/{self.scored}"


def tally(results: Iterable[RunResult]) -> dict[tuple[str, str, str, str], Tally]:
    """(runner, scenario, model, arm) -> its Tally."""
    cells: dict[tuple[str, str, str, str], Tally] = {}
    for r in results:
        t = cells.setdefault((r.runner, r.scenario, r.model, r.arm), Tally())
        if r.wall_s is not None:
            t.wall.append(r.wall_s)
        if not scored(r):
            t.not_scored += 1
            continue
        t.scored += 1
        t.passes += bool(r.verdict.passed)
        t.rounds.append(r.rounds)
        t.tool_errors += sum(1 for call in r.calls if call[3])
        t.skills.update(r.skills_loaded)
    return cells


def gate(results: list[RunResult], *, runs: int = DEFAULT_RUNS, models: Sequence[str] = GATE_MODELS,
         haiku_min: tuple[int, int] = HAIKU_MIN) -> list[str]:
    """Gate failure lines (spec §7.3), [] when every recipe scenario passes. Claude Code results only: with none
    at all (an Ollama bench) there is nothing to gate and the result is [] (the CLI `gate` says so, exit 1)."""
    runner = claude_runner.RUNNER
    cells = tally(r for r in results if r.runner == runner)
    if not cells:
        return []
    scenarios = recipe_scenarios()  # every recipe, run or not: a scenario left out is missing data
    lines = []
    for scenario in scenarios:
        label = f"{scenario} ({skill_of(scenario)})"
        for model in models:
            got = {arm: cells.get((runner, scenario, model, arm), Tally()) for arm in ARMS}
            for arm, t in got.items():
                if t.scored < runs:
                    lines.append(f"{label} {model} {arm}: {t.scored} scored runs of {runs} requested "
                                 f"({t.not_scored} not scored)")
            with_, without = got["with"], got["without"]
            if with_.scored and without.scored and with_.rate < without.rate:
                lines.append(f"{label} {model}: with {with_.score} below without {without.score}")
        haiku = cells.get((runner, scenario, HAIKU, "with"), Tally())
        if HAIKU in models and haiku.scored and haiku.rate < Fraction(*haiku_min):
            lines.append(f"{label} {HAIKU} with: {haiku.score} below {haiku_min[0]}/{haiku_min[1]}")
    return lines


# --- audit ------------------------------------------------------------------------------------------------

def audit(results: list[RunResult]) -> list[tuple[RunResult, list[str]]]:
    """Scored failed runs to check by hand, with why each is listed, ordered by scenario, model, arm, run."""
    by_key = {(r.runner, r.scenario, r.model, r.arm, r.run): r for r in results}
    entries = []
    for r in results:
        if not scored(r) or r.verdict.passed:
            continue
        reasons = []
        if r.verdict.parsed:
            reasons.append("the reason comes from parsing a verdict, flag or scope statement")
        other_arm = "without" if r.arm == "with" else "with"
        other = by_key.get((r.runner, r.scenario, r.model, other_arm, r.run))
        if other is not None and scored(other) and other.verdict.passed:
            reasons.append(f"the {other_arm} arm passed run {r.run}")
        if reasons:
            entries.append((r, reasons))
    entries.sort(key=lambda e: (e[0].runner, e[0].scenario, e[0].model, e[0].arm, e[0].run))
    return entries


# --- report -----------------------------------------------------------------------------------------------

def cell_text(text: object) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _fenced(text: str, info: str = "text") -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{info}\n{text}\n{fence}"


def _mean(values: list[float]) -> str:
    return f"{sum(values) / len(values):.1f}" if values else "—"


def _order(values: Iterable[str], preferred: Sequence[str] = ()) -> list[str]:
    values = set(values)
    return [v for v in preferred if v in values] + sorted(values - set(preferred))


def report(results: list[RunResult], *, runs: int = DEFAULT_RUNS, models: Sequence[str] | None = None,
           arms: Sequence[str] = ARMS, command: str | None = None, jsonl: str | None = None) -> str:
    """The markdown report: gate, one table per scenario (every model x arm, even one with no run), runs not
    scored, audit list."""
    cells = tally(results)
    runners = _order((r.runner for r in results), ("claude", "ollama"))
    out = [f"# Skill bench — {', '.join(runners) or 'no runs'}", ""]
    out.append(f"- Runs requested per scenario × model × arm: {runs}. N = scored runs: a run ending with a "
               "harness, transport or isolation error is not scored (see Not scored).")
    if command:
        out.append(f"- Command: `{command}`")
    if jsonl:
        out.append(f"- Every run with its answer and calls: `{jsonl}`")
    out += ["", "## Gate (spec §7.3)", "",
            (f"Recipe scenarios, Claude Code only: with ≥ without on {', '.join(GATE_MODELS)}; {HAIKU} with ≥ "
            f"{HAIKU_MIN[0]}/{HAIKU_MIN[1]}; {runs} scored runs in every cell. Ollama results are reported only. "
            "Check the Audit list before acting on it."), ""]
    if any(r.runner == claude_runner.RUNNER for r in results):
        lines = gate(results, runs=runs)
        out.append(f"**FAIL** ({len(lines)})" if lines else "**PASS**")
        out += [f"- {line}" for line in lines]
    else:
        out.append("No Claude Code results: nothing gated (Ollama results are reported only).")

    out += ["", "## Results"]
    for runner in runners:
        mine = [r for r in results if r.runner == runner]
        runner_models = list(models) if models else _order((r.model for r in mine), DEFAULT_MODELS.get(runner, ()))
        for scenario in _order((r.scenario for r in mine), tuple(SCENARIOS)):
            skill = skill_of(scenario)
            kind = _kinds().get(skill) or "?"
            out += ["", f"### {scenario} — {runner} — skill `{skill}` ({kind})", "",
                    ("| model | arm | passes / N | mean rounds | tool errors | skills loaded | not scored | "
                    "mean wall s |"), "|---|---|---|---|---|---|---|---|"]
            reasons: list[str] = []
            for model in runner_models:
                for arm in arms:
                    t = cells.get((runner, scenario, model, arm), Tally())
                    skills = ", ".join(f"{name} ×{n}" for name, n in t.skills.most_common()) or "—"
                    out.append(f"| {model} | {arm} | {t.score} | {_mean(t.rounds)} | {t.tool_errors} | {skills} | "
                               f"{t.not_scored} | {_mean(t.wall)} |")
                    whys = Counter(r.verdict.why for r in mine if r.scenario == scenario and r.model == model
                                   and r.arm == arm and scored(r) and not r.verdict.passed)
                    reasons += [f"- {model} {arm} ×{n}: {cell_text(why)}" for why, n in whys.most_common()]
            if reasons:
                out += ["", "Failure reasons:", "", *reasons]

    unscored = sorted((r for r in results if not scored(r)),
                      key=lambda r: (r.runner, r.scenario, r.model, r.arm, r.run))
    out += ["", "## Not scored", ""]
    if unscored:
        out += ["| scenario | model | arm | run | error |", "|---|---|---|---|---|"]
        out += [f"| {r.scenario} | {r.model} | {r.arm} | {r.run} | {cell_text(r.error)} |" for r in unscored]
    else:
        out.append("None.")

    entries = audit(results)
    out += ["", "## Audit", "",
            ("Failed runs whose reason comes from parsing the answer, or whose other arm passed the same run: read "
            "each answer and correct a misread before acting on the gate."), ""]
    if not entries:
        out.append("None.")
    for r, why_listed in entries:
        out += [f"### {r.scenario} · {r.model} · {r.arm} · run {r.run}", "",
                f"- Runner: {r.runner}; rounds {r.rounds}; skills loaded: {', '.join(r.skills_loaded) or '—'}",
                f"- Why it failed: {cell_text(r.verdict.why)}",
                f"- Listed because: {'; '.join(why_listed)}", "",
                f"<details><summary>Answer ({len(r.answer)} chars)</summary>", "",
                _fenced(r.answer), "", "</details>", ""]
    return "\n".join(out).rstrip() + "\n"


# --- JSONL ------------------------------------------------------------------------------------------------

def to_json(r: RunResult) -> str:
    return json.dumps(asdict(r), ensure_ascii=False, default=str)


def from_record(record: dict) -> RunResult:
    record = dict(record)
    record["verdict"] = Verdict(**record["verdict"])
    record["calls"] = [tuple(call) for call in record.get("calls") or []]
    return RunResult(**record)


def load_jsonl(paths: Iterable[Path]) -> list[RunResult]:
    return [from_record(json.loads(line)) for path in paths
            for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


# --- runs -------------------------------------------------------------------------------------------------

def not_scored(scenario: Scenario, *, runner: str, model: str, arm: Arm, run: int, error: str) -> RunResult:
    return RunResult(scenario=scenario.name, runner=runner, model=model, arm=arm, run=run,
                     verdict=Verdict(False, f"error: {error}"), rounds=0, calls=[], skills_loaded=[], error=error)


def run_bench(scenarios: Sequence[Scenario], models: Sequence[str], *, runs: int, runner: str, run_one: RunOne,
              arms: Sequence[Arm] = ARMS, sink: Callable[[RunResult], None] | None = None,
              log: Log = log_stderr) -> list[RunResult]:
    """Every model x scenario x arm x run (model outermost: one model loaded at a time on Ollama). An
    IsolationError or any crash of one run is recorded as a run not scored, and the bench goes on."""
    results = []
    total, done = len(models) * len(scenarios) * len(arms) * runs, 0
    for model in models:
        for scenario in scenarios:
            for arm in arms:
                for run in range(runs):
                    start = time.monotonic()
                    try:
                        r = run_one(scenario, model, arm, run)
                    except IsolationError as exc:
                        r = not_scored(scenario, runner=runner, model=model, arm=arm, run=run,
                                       error=f"IsolationError: {exc}")
                    except Exception as exc:  # noqa: BLE001 - one crashed run must not end a bench of hours
                        r = not_scored(scenario, runner=runner, model=model, arm=arm, run=run,
                                       error=f"{type(exc).__name__}: {exc}")
                    r.wall_s = round(time.monotonic() - start, 3)
                    results.append(r)
                    if sink is not None:
                        sink(r)
                    done += 1
                    state = "error" if r.error else ("pass" if r.verdict.passed else "fail")
                    log(f"[{done}/{total}] {scenario.name} {model} {arm} run {run}: {state} ({r.wall_s:.0f} s)"
                        + (f" — {r.error or r.verdict.why}" if state != "pass" else ""))
    return results


def ollama_run_one() -> RunOne:
    def run_one(scenario: Scenario, model: str, arm: Arm, run: int) -> RunResult:
        with tempfile.TemporaryDirectory(prefix="mof-bench-") as tmp:
            return anyio.run(functools.partial(harness.run_ollama, scenario, model=model, arm=arm, run=run,
                                               tmp_path=Path(tmp)))
    return run_one


def workdir_root() -> Path:
    return Path(tempfile.gettempdir())


def check_workdir_root(root: Path) -> None:
    """Refuse a root Claude Code would read instructions from: in this repository or ~/code, or a CLAUDE.md
    in it or an ancestor."""
    root = Path(root).resolve()
    for forbidden, what in ((REPO, "this repository"), (Path.home() / "code", "~/code")):
        if root.is_relative_to(forbidden.resolve()):
            raise ValueError(f"workdir root {root} is inside {what}: Claude Code would read its CLAUDE.md files")
    for folder in (root, *root.parents):
        for name in CLAUDE_MD_NAMES:
            if (folder / name).exists():
                raise ValueError(f"workdir root {root}: {folder / name} would reach the session (CLAUDE.md)")


def fresh_workdir(root: Path | None = None) -> Path:
    """A new empty temp dir for one Claude Code run, under `root` (default: the system temp dir)."""
    root = Path(root if root is not None else workdir_root()).resolve()
    check_workdir_root(root)
    return Path(tempfile.mkdtemp(prefix="mof-bench-", dir=root))


def claude_run_one(*, claude: str, keep_workdirs: bool, log: Log) -> RunOne:
    def run_one(scenario: Scenario, model: str, arm: Arm, run: int) -> RunResult:
        workdir = fresh_workdir()
        try:
            return claude_runner.run_claude(scenario, model=model, arm=arm, run=run, workdir=workdir, claude=claude)
        finally:
            if keep_workdirs:
                log(f"kept workdir {workdir}")
            else:
                shutil.rmtree(workdir, ignore_errors=True)
    return run_one


def make_run_one(args: argparse.Namespace, log: Log) -> RunOne:
    if args.runner == "ollama":
        return ollama_run_one()
    return claude_run_one(claude=args.claude, keep_workdirs=args.keep_workdirs, log=log)


def preflight(runner: str, *, claude: str = "claude") -> str | None:
    """Why the bench cannot start, or None."""
    if runner == "ollama" and not os.environ.get("MOF_MCP_IT_OLLAMA_URL"):
        return "MOF_MCP_IT_OLLAMA_URL is not set: point it at the Ollama server (e.g. http://127.0.0.1:11434)"
    if runner == "claude":
        if shutil.which(claude) is None:
            return f"the Claude Code CLI {claude!r} is not found: install it or pass --claude PATH"
        try:
            check_workdir_root(workdir_root())
        except ValueError as exc:
            return str(exc)
    return None


# --- CLI --------------------------------------------------------------------------------------------------

def _csv(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _run_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bench.py", description="Skill-vs-no-skill bench (spec §7.3).")
    p.add_argument("--runner", required=True, choices=("ollama", "claude"))
    p.add_argument("--models", help="comma-separated (default: qwen3:4b,qwen3:8b on ollama, haiku,sonnet,opus "
                                    "on claude)")
    p.add_argument("--scenarios", default="all", help=f"all or comma-separated: {', '.join(SCENARIOS)}")
    p.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    p.add_argument("--arms", default="with,without")
    p.add_argument("--out", help="markdown report (default bench-<runner>.md); the JSONL goes next to it (.jsonl)")
    p.add_argument("--force", action="store_true", help="overwrite an existing JSONL of the same name")
    p.add_argument("--claude", default="claude", help="the Claude Code CLI (claude runner)")
    p.add_argument("--keep-workdirs", action="store_true", help="keep each Claude Code run's temp dir")
    return p


def _read_parser(command: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=f"bench.py {command}")
    p.add_argument("jsonl", nargs="+", type=Path)
    p.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    if command == "report":
        p.add_argument("--out", type=Path, help="markdown report (default: stdout)")
    return p


def _gate_code(results: list[RunResult], runs: int) -> int:
    if not any(r.runner == claude_runner.RUNNER for r in results):
        return 0 if results else 1
    return 1 if gate(results, runs=runs) else 0


def main(argv: list[str] | None = None, *, runner_factory: Callable[[argparse.Namespace, Log], RunOne] = make_run_one,
         log: Log = log_stderr) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("gate", "report"):
        command = argv.pop(0)
        args = _read_parser(command).parse_args(argv)
        results = load_jsonl(args.jsonl)
        if command == "gate":
            if not any(r.runner == claude_runner.RUNNER for r in results):
                print("No Claude Code results: nothing gated (Ollama results are reported only).")
                return 1  # no gate decision
            lines = gate(results, runs=args.runs)
            print("\n".join(lines) if lines else "PASS")
            return 1 if lines else 0
        text = report(results, runs=args.runs, jsonl=", ".join(map(str, args.jsonl)))
        if args.out:
            args.out.write_text(text, encoding="utf-8")
        else:
            print(text, end="")
        return _gate_code(results, args.runs)

    parser = _run_parser()
    args = parser.parse_args(argv)
    names = list(SCENARIOS) if args.scenarios == "all" else _csv(args.scenarios)
    if unknown := [n for n in names if n not in SCENARIOS]:
        parser.error(f"unknown scenarios {unknown}; known: {', '.join(SCENARIOS)}")
    arms = _csv(args.arms)
    if bad := [a for a in arms if a not in ARMS]:
        parser.error(f"unknown arms {bad}; known: {', '.join(ARMS)}")
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    models = _csv(args.models) if args.models else list(DEFAULT_MODELS[args.runner])
    if problem := preflight(args.runner, claude=args.claude):
        print(f"bench.py: {problem}", file=sys.stderr)
        return 2

    out = Path(args.out or f"bench-{args.runner}.md")
    jsonl = out.with_suffix(".jsonl")
    if jsonl.exists() and not args.force:
        print(f"bench.py: {jsonl} exists (an earlier bench's runs): pass --force to overwrite it, or another --out",
              file=sys.stderr)
        return 2
    if partial := [n for n in recipe_scenarios() if n not in names]:
        log(f"partial run (--scenarios): the gate will flag the recipe scenarios not run ({', '.join(partial)}); "
            "fine for a smoke run, rerun them all before any gate decision")
    out.parent.mkdir(parents=True, exist_ok=True)
    run_one = runner_factory(args, log)
    results: list[RunResult] = []
    command = "python tests/llm/bench.py " + " ".join(argv)
    with jsonl.open("w", encoding="utf-8") as sink:
        def keep(r: RunResult) -> None:
            sink.write(to_json(r) + "\n")
            sink.flush()

        try:
            results = run_bench([SCENARIOS[n] for n in names], models, runs=args.runs, runner=args.runner,
                                run_one=run_one, arms=arms, sink=keep, log=log)
        except KeyboardInterrupt:
            results = load_jsonl([jsonl]) if jsonl.exists() else []
            out.write_text(report(results, runs=args.runs, models=models, arms=arms,
                                  command=command + "  (interrupted)", jsonl=jsonl.name), encoding="utf-8")
            raise
    out.write_text(report(results, runs=args.runs, models=models, arms=arms, command=command, jsonl=jsonl.name),
                   encoding="utf-8")
    log(f"wrote {out} and {jsonl}")
    return _gate_code(results, args.runs)


if __name__ == "__main__":
    sys.exit(main())
