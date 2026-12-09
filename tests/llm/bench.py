"""The skill-vs-no-skill bench (spec §7.3): runs every scenario x model x arm, writes a markdown report and a
JSONL of every run, and applies the gate.

    python tests/llm/bench.py --runner ollama|claude [--models qwen3:4b,qwen3:8b] [--scenarios all|a,b]
        [--runs 6] [--arms with,without] [--out bench.md] [--force] [--claude PATH] [--keep-workdirs]
        [--max-turns-margin 8] [--max-budget-usd USD] [--allow-api-key] [--effort low|medium|high|xhigh|max]
        [--continue-on-isolation] [--max-consecutive-errors 3]
    python tests/llm/bench.py report bench.jsonl [more.jsonl ...] [--runs 6] [--out bench.md] [--reduced]
    python tests/llm/bench.py gate bench.jsonl [more.jsonl ...] [--runs 6] [--reduced]
    python tests/llm/bench.py rescore bench.jsonl [more.jsonl ...] --out rescored.md [--runs 6] [--force]

Smoke run first (one paid run per arm, the workdirs kept to look at; the gate then fails on missing data):

    python tests/llm/bench.py --runner claude --scenarios capex --models haiku --runs 1 --keep-workdirs \
        --out smoke-claude.md

A run writes `--out` (markdown) and, next to it, the same name with `.jsonl`: one `RunResult` per line (answer,
calls, skills loaded, error, `wall_s`, skill digest, Claude Code version and auth; for Claude Code also the effort,
the CLI's cost estimate, turns and tokens per class; runs are keyed without the effort, so bench one effort
per JSONL and report efforts separately), appended and flushed as each
run ends, so an interrupted bench keeps its runs; an existing JSONL is overwritten only with `--force`.
`report` re-renders the markdown from JSONL files (several: e.g. an Ollama and a Claude Code bench, or a
rerun); `gate` prints the gate lines; `rescore` runs each scored answer saved in the JSONL files through its
scenario's current check, with no model call (after a checker fix), and writes the passes before and after
(`--out`) and the rescored runs next to it (.jsonl), which `report` and `gate` read like any bench. Several
JSONL files may hold the same run (runner, scenario, model, arm, run): the later one wins (a later line, or a
file given later on the command line: list a rerun after the bench it repairs), with a warning on stderr for
each replaced run.

Exit codes. A bench run and `report`: 0 when the gate passes or there is nothing to gate (Ollama results only,
reported, never gated), 1 when it fails or lacks data. `gate`: 0 when it passes, 1 when it fails, lacks data or
has no Claude Code result (no gate decision). 2: the bench cannot start (preflight, existing JSONL). 3: the
bench aborted (below), after writing the report and the JSONL of the runs it has.

- Run `n` of a cell is index 0..runs-1, as in the harnesses (Ollama seed `SEED_BASE + n`; Claude Code has no
  seed, `n` is only recorded). Within a model and a scenario the arms are interleaved (run 0 with, run 0
  without, run 1 with...), so a drift over the bench (rate limits, a slower API) hits both arms alike.
- A run that ends with a harness or transport `error`, raises `IsolationError` or crashes is **not scored**:
  listed in the report, left out of passes / N (N = scored runs). The gate flags every cell with fewer scored
  runs than requested, so missing data never reads as a pass.
- Abort (exit 3): on the first `IsolationError` (every later run would be unscored and paid for), unless
  `--continue-on-isolation`; and after `--max-consecutive-errors` (default 3, 0 = never) not-scored runs in a
  row, of any kind (a missing login, a CLI that rejects a flag...).
- Claude Code caps (claude_runner): `--max-turns` = the scenario's round limit + `--max-turns-margin`;
  `--max-budget-usd` per run when given (a run stopped by it is not scored and counts toward
  `--max-consecutive-errors`); a run stopped by `--max-turns` inside the round limit is not scored either
  (raise the margin); the parent Claude Code session's
  variables are withheld from the nested CLI, and `ANTHROPIC_API_KEY` too unless `--allow-api-key`. The
  first run's auth source (init `apiKeySource`) and Claude Code version are logged once.
- The Claude Code runner gets a fresh temp dir per run under the system temp dir, refused when that dir or an
  ancestor holds a CLAUDE.md, or when it lies in this repository or ~/code; removed after the run unless
  `--keep-workdirs`.
- A missing `MOF_MCP_IT_OLLAMA_URL` (ollama) or `claude` binary (claude) aborts before any run.

Gate (spec §7.3): for every recipe scenario (skill `metadata.kind: recipe`; `backtest_panel_large` is its own
row of `backtest-panel`), every one in `SCENARIOS` whether run or not, on Claude Code results only: with >= without (pass rates) on haiku, sonnet and opus,
haiku with >= 4/6, and `runs` scored runs in every cell. Ollama results are reported, never gated.

Reduced gate (`gate --reduced`, spec 14 §5.8): only haiku, only the with arm, only `REDUCED_SCENARIOS` (recipe or
not), each scored against its own baseline (`REDUCED_BASELINE`, the 0.4.3 bench scores; the new
`ambiguous_quarter` at 4/6), and `runs` scored runs in each of those cells. The without arm and the other
models are not looked at, run or not. A bench run of exactly those cells (the command below) shows the reduced
gate in its report, after the full gate (which fails on the cells not run), and exits on the reduced gate;
`report --reduced` adds it to a re-rendered report. Its bench run:

    python tests/llm/bench.py --runner claude --models haiku --arms with \
        --scenarios ambiguous_quarter,capex,backtest_panel,backtest_panel_large --runs 6 --out bench-reduced.md
    python tests/llm/bench.py gate --reduced bench-reduced.jsonl

Audit: every scored failed run whose verdict says it failed on a parse of the answer's wording
(`Verdict.parsed`: verdict labels, derived / bank / fallback flags, scope statement, TTM label), and every
scored failed run whose other arm passed the same run index, with its full answer, to check misreads by hand
before acting on the gate.
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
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
#: The reduced gate (spec 14 §5.8, `gate --reduced`): haiku, with skills only, these scenarios, each at least its
#: baseline (passes, runs) as a rate: the 0.4.3 bench scores, and the new ambiguous_quarter at 4/6.
REDUCED_MODELS: tuple[str, ...] = (HAIKU,)
REDUCED_ARMS: tuple[Arm, ...] = ("with",)
REDUCED_SCENARIOS: tuple[str, ...] = ("ambiguous_quarter", "capex", "backtest_panel", "backtest_panel_large")
REDUCED_BASELINE: dict[str, tuple[int, int]] = {"capex": (4, 6), "backtest_panel": (4, 6),
                                                "backtest_panel_large": (6, 6), "ambiguous_quarter": (4, 6)}
#: Scenarios whose every scored answer, passes included, is listed in the audit: the checker is a word list,
#: so a human reads them all (Ruling M3-2: the controller records the read in the ledger).
AUDIT_EVERY_ANSWER: tuple[str, ...] = ("ambiguous_quarter",)
MAX_CONSECUTIVE_ERRORS = 3  # not-scored runs in a row that abort a bench (--max-consecutive-errors; 0 = never)
EXIT_ABORTED = 3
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


#: claude --effort levels
EFFORTS = ("low", "medium", "high", "xhigh", "max")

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
    cost: list[float] = field(default_factory=list)  # scored runs that report one
    output_tokens: list[int] = field(default_factory=list)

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
        if r.cost_usd is not None:
            t.cost.append(r.cost_usd)
        if r.output_tokens is not None:
            t.output_tokens.append(r.output_tokens)
    return cells


def gate(results: list[RunResult], *, runs: int = DEFAULT_RUNS, models: Sequence[str] = GATE_MODELS,
         haiku_min: tuple[int, int] = HAIKU_MIN, arms: Sequence[Arm] = ARMS, scenarios: Sequence[str] | None = None,
         baseline: Mapping[str, tuple[int, int]] | None = None) -> list[str]:
    """Gate failure lines (spec §7.3), [] when every gated scenario passes. Claude Code results only: with none
    at all (an Ollama bench) there is nothing to gate and the result is [] (the CLI `gate` says so, exit 1).

    The defaults are the full gate. `scenarios` (default: every recipe scenario), `models` and `arms` say which
    cells must hold `runs` scored runs; with >= without is checked only when both arms are gated; haiku with
    must reach `baseline[scenario]` (default `haiku_min`) as a rate. The reduced gate passes the REDUCED_*
    constants (`reduced_gate`)."""
    runner = claude_runner.RUNNER
    cells = tally(r for r in results if r.runner == runner)
    if not cells:
        return []
    if scenarios is None:
        scenarios = recipe_scenarios()  # every recipe, run or not: a scenario left out is missing data
    baseline = baseline or {}
    lines = []
    for scenario in scenarios:
        label = f"{scenario} ({skill_of(scenario)})"
        for model in models:
            got = {arm: cells.get((runner, scenario, model, arm), Tally()) for arm in arms}
            for arm, t in got.items():
                if t.scored < runs:
                    lines.append(f"{label} {model} {arm}: {t.scored} scored runs of {runs} requested "
                                 f"({t.not_scored} not scored)")
            with_, without = got.get("with"), got.get("without")
            if with_ and without and with_.scored and without.scored and with_.rate < without.rate:
                lines.append(f"{label} {model}: with {with_.score} below without {without.score}")
        floor = baseline.get(scenario, haiku_min)
        haiku = cells.get((runner, scenario, HAIKU, "with"), Tally())
        if HAIKU in models and "with" in arms and haiku.scored and haiku.rate < Fraction(*floor):
            lines.append(f"{label} {HAIKU} with: {haiku.score} below {floor[0]}/{floor[1]}")
    return lines


def reduced_gate(results: list[RunResult], *, runs: int = DEFAULT_RUNS) -> list[str]:
    """The reduced gate (spec 14 §5.8): haiku, with skills only, REDUCED_SCENARIOS against REDUCED_BASELINE."""
    return gate(results, runs=runs, models=REDUCED_MODELS, arms=REDUCED_ARMS, scenarios=REDUCED_SCENARIOS,
                baseline=REDUCED_BASELINE)


# --- audit ------------------------------------------------------------------------------------------------

def audit(results: list[RunResult]) -> list[tuple[RunResult, list[str]]]:
    """Scored runs to check by hand, with why each is listed, ordered by scenario, model, arm, run: failed runs
    whose reason is a parse or whose other arm passed, and every scored run of AUDIT_EVERY_ANSWER."""
    by_key = {(r.runner, r.scenario, r.model, r.arm, r.run): r for r in results}
    entries = []
    for r in results:
        if not scored(r):
            continue
        reasons = []
        if r.scenario in AUDIT_EVERY_ANSWER:
            reasons.append(f"every {r.scenario} answer is read by hand, passes included")
        if r.verdict.passed:
            if reasons:
                entries.append((r, reasons))
            continue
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


def _mean_cost(values: list[float]) -> str:
    return f"{sum(values) / len(values):.4f}" if values else "—"


def _mean_int(values: list[int]) -> str:
    return f"{round(sum(values) / len(values))}" if values else "—"


def _order(values: Iterable[str], preferred: Sequence[str] = ()) -> list[str]:
    values = set(values)
    return [v for v in preferred if v in values] + sorted(values - set(preferred))


def report(results: list[RunResult], *, runs: int = DEFAULT_RUNS, models: Sequence[str] | None = None,
           arms: Sequence[str] = ARMS, command: str | None = None, jsonl: str | None = None,
           reduced: bool = False) -> str:
    """The markdown report: gate, one table per scenario (every model x arm, even one with no run), runs not
    scored, audit list. With `reduced`, the reduced gate (spec 14 §5.8) too, right after the full gate."""
    cells = tally(results)
    runners = _order((r.runner for r in results), ("claude", "ollama"))
    out = [f"# Skill bench — {', '.join(runners) or 'no runs'}", ""]
    out.append(f"- Runs requested per scenario × model × arm: {runs}. N = scored runs: a run ending with a "
               "harness, transport or isolation error is not scored (see Not scored).")
    if command:
        out.append(f"- Command: `{command}`")
    if jsonl:
        out.append(f"- Every run with its answer and calls: `{jsonl}`")
    efforts = sorted({r.effort or "CLI default" for r in results if r.runner == claude_runner.RUNNER})
    if efforts:
        out.append(f"- Effort: {', '.join(efforts)}. Cost is the CLI's list-price estimate (`total_cost_usd`), "
                   "per scored run: compare arms and models on it, not with a bill.")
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
    if reduced:
        out += ["", "## Reduced gate (spec 14 §5.8)", "",
                (f"{', '.join(REDUCED_MODELS)}, arm {', '.join(REDUCED_ARMS)} only: "
                 + ", ".join(f"{s} ≥ {REDUCED_BASELINE[s][0]}/{REDUCED_BASELINE[s][1]}" for s in REDUCED_SCENARIOS)
                 + f"; {runs} scored runs each. This is the decision for a reduced bench: the full gate above then "
                 "fails on the cells it does not run."), ""]
        lines = reduced_gate(results, runs=runs)
        out.append(f"**FAIL** ({len(lines)})" if lines else "**PASS**")
        out += [f"- {line}" for line in lines]

    out += ["", "## Results"]
    for runner in runners:
        mine = [r for r in results if r.runner == runner]
        runner_models = list(models) if models else _order((r.model for r in mine), DEFAULT_MODELS.get(runner, ()))
        for scenario in _order((r.scenario for r in mine), tuple(SCENARIOS)):
            skill = skill_of(scenario)
            kind = _kinds().get(skill) or "?"
            out += ["", f"### {scenario} — {runner} — skill `{skill}` ({kind})", "",
                    ("| model | arm | passes / N | mean rounds | tool errors | skills loaded | not scored | "
                    "mean wall s | mean cost $ | mean output tokens |"), "|---|---|---|---|---|---|---|---|---|---|"]
            reasons: list[str] = []
            for model in runner_models:
                for arm in arms:
                    t = cells.get((runner, scenario, model, arm), Tally())
                    skills = ", ".join(f"{name} ×{n}" for name, n in t.skills.most_common()) or "—"
                    out.append(f"| {model} | {arm} | {t.score} | {_mean(t.rounds)} | {t.tool_errors} | {skills} | "
                               f"{t.not_scored} | {_mean(t.wall)} | {_mean_cost(t.cost)} | "
                               f"{_mean_int(t.output_tokens)} |")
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
            ("Failed runs whose reason comes from parsing the answer, or whose other arm passed the same run, and every "
            f"answer of {', '.join(AUDIT_EVERY_ANSWER)} (passes included): read each answer and correct a misread "
            "before acting on the gate."), ""]
    if not entries:
        out.append("None.")
    for r, why_listed in entries:
        out += [f"### {r.scenario} · {r.model} · {r.arm} · run {r.run}", "",
                f"- Runner: {r.runner}; rounds {r.rounds}; skills loaded: {', '.join(r.skills_loaded) or '—'}",
                (f"- Why it failed: {cell_text(r.verdict.why)}" if not r.verdict.passed else "- Verdict: pass"),
                f"- Listed because: {'; '.join(why_listed)}", "",
                f"<details><summary>Answer ({len(r.answer)} chars)</summary>", "",
                _fenced(r.answer), "", "</details>", ""]
    return "\n".join(out).rstrip() + "\n"


# --- rescoring -------------------------------------------------------------------------------------------

#: verdicts the run itself gave, not the scenario's check: a rescore leaves them as they are
_NOT_CHECKED = "out of rounds"


def rescorable(r: RunResult) -> bool:
    """A scored run whose verdict came from its scenario's check (not an out-of-rounds stop)."""
    return scored(r) and r.scenario in SCENARIOS and not r.verdict.why.startswith(_NOT_CHECKED)


def rescore(results: Iterable[RunResult]) -> list[RunResult]:
    """`results` with each rescorable run's verdict given again by the current check of its scenario, on the
    saved calls and answer: no model is called."""
    return [replace(r, verdict=SCENARIOS[r.scenario].check(list(r.calls), r.answer)) if rescorable(r) else r
            for r in results]


def rescore_report(before: list[RunResult], after: list[RunResult], *, runs: int = DEFAULT_RUNS,
                   source: str = "") -> str:
    """Passes per scenario x model x arm before and after a rescore, then every run whose verdict changed."""
    was, now = tally(before), tally(after)
    out = ["# Rescore of saved answers with the current checks", "",
           (f"- Source: `{source}`. No model was called: each scored run's saved calls and answer went through its "
           "scenario's current `check` (out-of-rounds runs keep their verdict)."), "",
           "| scenario | runner | model | arm | before | after |", "|---|---|---|---|---|---|"]

    def rank(values: Sequence[str], v: str) -> tuple[int, str]:
        return (list(values).index(v) if v in values else len(values), v)
    for key in sorted(now, key=lambda k: (rank(list(SCENARIOS), k[1]), k[0], rank(GATE_MODELS, k[2]),
                                          rank(ARMS, k[3]))):
        runner, scenario, model, arm = key
        b, a = was[key], now[key]
        mark = " **↑**" if a.passes > b.passes else " **↓**" if a.passes < b.passes else ""
        out.append(f"| {scenario} | {runner} | {model} | {arm} | {b.score} | {a.score}{mark} |")
    changed = [(b, a) for b, a in zip(before, after, strict=True) if b.verdict.passed != a.verdict.passed
               or b.verdict.why != a.verdict.why]
    out += ["", f"## Changed verdicts ({len(changed)})", ""]
    for b, a in changed:
        out.append(f"- {a.scenario} {a.model} {a.arm} run {a.run}: "
                   f"{'pass' if b.verdict.passed else cell_text(b.verdict.why)} → "
                   f"{'pass' if a.verdict.passed else cell_text(a.verdict.why)}")
    if any(r.runner == claude_runner.RUNNER for r in after):
        lines = gate(after, runs=runs)
        out += ["", "## Gate after the rescore (spec §7.3)", "", "**PASS**" if not lines else
                f"**FAIL** ({len(lines)})", *[f"- {line}" for line in lines]]
    return "\n".join(out) + "\n"


# --- JSONL ------------------------------------------------------------------------------------------------

def to_json(r: RunResult) -> str:
    return json.dumps(asdict(r), ensure_ascii=False, default=str)


def from_record(record: dict) -> RunResult:
    record = dict(record)
    record["verdict"] = Verdict(**record["verdict"])
    record["calls"] = [tuple(call) for call in record.get("calls") or []]
    return RunResult(**record)


def run_key(r: RunResult) -> tuple[str, str, str, str, int]:
    return (r.runner, r.scenario, r.model, r.arm, r.run)


def load_jsonl(paths: Iterable[Path], *, warn: Log = log_stderr) -> list[RunResult]:
    """The runs of `paths`, one per (runner, scenario, model, arm, run): a run found again replaces the earlier
    one (the later line; across files, the file given later), each replacement warned through `warn`."""
    runs: dict[tuple[str, str, str, str, int], tuple[RunResult, str]] = {}
    for path in paths:
        for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            r = from_record(json.loads(line))
            where = f"{path}:{n}"
            if (key := run_key(r)) in runs:
                warn(f"bench.py: {where} replaces the run {' '.join(map(str, key))} of {runs[key][1]}")
            runs[key] = (r, where)
    return [r for r, _where in runs.values()]


@contextlib.contextmanager
def jsonl_sink(path: Path, serialize: Callable[[object], str]) -> Iterator[Callable[[object], None]]:
    """Open `path` afresh; yield a sink that appends one serialized item per line and flushes it."""
    with Path(path).open("w", encoding="utf-8") as f:
        def keep(item: object) -> None:
            f.write(serialize(item) + "\n")
            f.flush()
        yield keep


def refuse_overwrite(jsonl: Path, *, force: bool) -> str | None:
    """Why `jsonl` may not be written (it holds an earlier run's results and no --force), or None."""
    if Path(jsonl).exists() and not force:
        return f"{jsonl} exists (an earlier run's results): pass --force to overwrite it, or another --out"
    return None


# --- runs -------------------------------------------------------------------------------------------------

def not_scored(scenario: Scenario, *, runner: str, model: str, arm: Arm, run: int, error: str) -> RunResult:
    return RunResult(scenario=scenario.name, runner=runner, model=model, arm=arm, run=run,
                     verdict=Verdict(False, f"error: {error}"), rounds=0, calls=[], skills_loaded=[], error=error)


class BenchAborted(RuntimeError):
    """The bench stopped early (an isolation failure, too many errors in a row); `results` are the runs done."""

    def __init__(self, reason: str, results: list):
        super().__init__(reason)
        self.results = results


class AbortRule:
    """When to stop a bench: the first isolation failure (unless `continue_on_isolation`), or
    `max_consecutive_errors` not-scored runs in a row (0 = never)."""

    def __init__(self, *, continue_on_isolation: bool = False, max_consecutive_errors: int = MAX_CONSECUTIVE_ERRORS):
        self.continue_on_isolation, self.max_errors = continue_on_isolation, max_consecutive_errors
        self.in_a_row = 0

    def reason(self, error: str | None) -> str | None:
        """Why to stop after a run ending with `error` (None: scored), or None to go on."""
        if error is None:
            self.in_a_row = 0
            return None
        self.in_a_row += 1
        if error.startswith("IsolationError") and not self.continue_on_isolation:
            return ("aborted on an isolation failure (pass --continue-on-isolation to go on): "
                    f"{error}")
        if self.max_errors and self.in_a_row >= self.max_errors:
            return f"aborted: {self.in_a_row} runs in a row not scored (--max-consecutive-errors), last: {error}"
        return None


def auth_line(r: RunResult) -> str | None:
    """The auth and version line of a Claude Code run, None when the run has none."""
    if r.api_key_source is None and r.claude_code_version is None:
        return None
    return (f"Claude Code {r.claude_code_version or '?'}: apiKeySource {r.api_key_source or '?'}, "
            f"model {r.model} -> {r.resolved_model or '?'}")


def run_bench(scenarios: Sequence[Scenario], models: Sequence[str], *, runs: int, runner: str, run_one: RunOne,
              arms: Sequence[Arm] = ARMS, sink: Callable[[RunResult], None] | None = None,
              log: Log = log_stderr, continue_on_isolation: bool = False,
              max_consecutive_errors: int = MAX_CONSECUTIVE_ERRORS) -> list[RunResult]:
    """Every model x scenario x run x arm (model outermost: one model loaded at a time on Ollama; arms
    interleaved run by run). An IsolationError or any crash of one run is recorded as a run not scored; the
    bench then raises BenchAborted (carrying the runs done, each already sunk) on an IsolationError unless
    `continue_on_isolation`, or after `max_consecutive_errors` not-scored runs in a row."""
    results: list[RunResult] = []
    rule = AbortRule(continue_on_isolation=continue_on_isolation, max_consecutive_errors=max_consecutive_errors)
    auth_logged = False
    total, done = len(models) * len(scenarios) * len(arms) * runs, 0
    for model in models:
        for scenario in scenarios:
            for run in range(runs):
                for arm in arms:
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
                    if not auth_logged and (line := auth_line(r)):
                        log(line)
                        auth_logged = True
                    state = "error" if r.error else ("pass" if r.verdict.passed else "fail")
                    log(f"[{done}/{total}] {scenario.name} {model} {arm} run {run}: {state} ({r.wall_s:.0f} s)"
                        + (f" — {r.error or r.verdict.why}" if state != "pass" else ""))
                    if reason := rule.reason(r.error):
                        log(reason)
                        raise BenchAborted(reason, results)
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


def claude_run_one(*, claude: str, keep_workdirs: bool, log: Log,
                   max_turns_margin: int = claude_runner.MAX_TURNS_MARGIN, max_budget_usd: float | None = None,
                   allow_api_key: bool = False, effort: str | None = None) -> RunOne:
    def run_one(scenario: Scenario, model: str, arm: Arm, run: int) -> RunResult:
        workdir = fresh_workdir()
        try:
            return claude_runner.run_claude(scenario, model=model, arm=arm, run=run, workdir=workdir, claude=claude,
                                            max_turns_margin=max_turns_margin, max_budget_usd=max_budget_usd,
                                            allow_api_key=allow_api_key, effort=effort)
        finally:
            if keep_workdirs:
                log(f"kept workdir {workdir}")
            else:
                shutil.rmtree(workdir, ignore_errors=True)
    return run_one


def make_run_one(args: argparse.Namespace, log: Log) -> RunOne:
    if args.runner == "ollama":
        return ollama_run_one()
    return claude_run_one(claude=args.claude, keep_workdirs=args.keep_workdirs, log=log,
                          max_turns_margin=args.max_turns_margin, max_budget_usd=args.max_budget_usd,
                          allow_api_key=args.allow_api_key, effort=args.effort)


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
    add_claude_caps(p)
    p.add_argument("--max-turns-margin", type=int, default=claude_runner.MAX_TURNS_MARGIN,
                   help="claude --max-turns = the round limit + this (default %(default)s)")
    p.add_argument("--effort", choices=EFFORTS, default=None,
                   help="claude --effort for every run (default: the CLI's, which differs by model); recorded per run")
    return p


def add_claude_caps(p: argparse.ArgumentParser) -> None:
    """The cost and abort options the bench and the trigger eval share."""
    p.add_argument("--max-budget-usd", type=float, default=None,
                   help="claude --max-budget-usd per run (default: none); a run stopped by it is not scored")
    p.add_argument("--allow-api-key", action="store_true",
                   help="pass ANTHROPIC_API_KEY to the nested claude (default: dropped, the login is used)")
    p.add_argument("--continue-on-isolation", action="store_true",
                   help="record an isolation failure as not scored and go on (default: abort, exit 3)")
    p.add_argument("--max-consecutive-errors", type=int, default=MAX_CONSECUTIVE_ERRORS,
                   help="abort after this many not-scored runs in a row (default %(default)s, 0 = never)")


def log_withheld_env(log: Log, *, allow_api_key: bool) -> None:
    """Log once the names (never the values) of the env keys the nested claude will not get."""
    names = claude_runner.withheld_env(os.environ, allow_api_key=allow_api_key)
    log(f"withheld from the nested claude: {', '.join(names) or 'nothing'}")


def check_caps(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.max_budget_usd is not None and args.max_budget_usd <= 0:
        parser.error("--max-budget-usd must be positive")
    if args.max_consecutive_errors < 0:
        parser.error("--max-consecutive-errors must be 0 (never) or more")
    if getattr(args, "max_turns_margin", 0) < 0:
        parser.error("--max-turns-margin must be 0 or more")
    if getattr(args, "effort", None) and getattr(args, "runner", None) == "ollama":
        parser.error("--effort applies to the claude runner only")


def _read_parser(command: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=f"bench.py {command}")
    p.add_argument("jsonl", nargs="+", type=Path)
    p.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    if command == "rescore":
        p.add_argument("--out", type=Path, required=True,
                       help="markdown before/after table; the rescored runs go next to it (.jsonl)")
        p.add_argument("--force", action="store_true", help="overwrite an existing rescored JSONL")
    if command in ("gate", "report"):
        p.add_argument("--reduced", action="store_true",
                       help=f"haiku, with arm, {','.join(REDUCED_SCENARIOS)} against their baselines (spec 14 §5.8)")
    if command == "report":
        p.add_argument("--out", type=Path, help="markdown report (default: stdout)")
    return p


def _gate_code(results: list[RunResult], runs: int, *, reduced: bool = False) -> int:
    if not any(r.runner == claude_runner.RUNNER for r in results):
        return 0 if results else 1
    return 1 if (reduced_gate if reduced else gate)(results, runs=runs) else 0


def is_reduced_run(names: Sequence[str], models: Sequence[str], arms: Sequence[str]) -> bool:
    """A bench run of exactly the reduced gate's cells: it is judged (report, exit code) by the reduced gate."""
    return (set(names) == set(REDUCED_SCENARIOS) and set(models) == set(REDUCED_MODELS)
            and set(arms) == set(REDUCED_ARMS))


def main(argv: list[str] | None = None, *, runner_factory: Callable[[argparse.Namespace, Log], RunOne] = make_run_one,
         log: Log = log_stderr) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("gate", "report", "rescore"):
        command = argv.pop(0)
        args = _read_parser(command).parse_args(argv)
        results = load_jsonl(args.jsonl)
        if command == "rescore":
            jsonl = args.out.with_suffix(".jsonl")
            if problem := refuse_overwrite(jsonl, force=args.force):
                print(f"bench.py: {problem}", file=sys.stderr)
                return 2
            after = rescore(results)
            args.out.write_text(rescore_report(results, after, runs=args.runs,
                                               source=", ".join(map(str, args.jsonl))), encoding="utf-8")
            jsonl.write_text("".join(to_json(r) + "\n" for r in after), encoding="utf-8")
            log(f"wrote {args.out} and {jsonl}")
            return _gate_code(after, args.runs)
        if command == "gate":
            if not any(r.runner == claude_runner.RUNNER for r in results):
                print("No Claude Code results: nothing gated (Ollama results are reported only).")
                return 1  # no gate decision
            lines = (reduced_gate if args.reduced else gate)(results, runs=args.runs)
            print("\n".join(lines) if lines else "PASS")
            return 1 if lines else 0
        text = report(results, runs=args.runs, jsonl=", ".join(map(str, args.jsonl)), reduced=args.reduced)
        if args.out:
            args.out.write_text(text, encoding="utf-8")
        else:
            print(text, end="")
        return _gate_code(results, args.runs, reduced=args.reduced)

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
    check_caps(parser, args)
    models = _csv(args.models) if args.models else list(DEFAULT_MODELS[args.runner])
    if problem := preflight(args.runner, claude=args.claude):
        print(f"bench.py: {problem}", file=sys.stderr)
        return 2

    out = Path(args.out or f"bench-{args.runner}.md")
    jsonl = out.with_suffix(".jsonl")
    if problem := refuse_overwrite(jsonl, force=args.force):
        print(f"bench.py: {problem}", file=sys.stderr)
        return 2
    reduced = is_reduced_run(names, models, arms)
    if reduced:
        log("reduced run (spec 14 §5.8): the reduced gate decides the exit code; the report shows both gates")
    elif partial := [n for n in recipe_scenarios() if n not in names]:
        log(f"partial run (--scenarios): the gate will flag the recipe scenarios not run ({', '.join(partial)}); "
            "fine for a smoke run, rerun them all before any gate decision")
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.runner == claude_runner.RUNNER:
        log_withheld_env(log, allow_api_key=args.allow_api_key)
    run_one = runner_factory(args, log)
    results: list[RunResult] = []
    command = "python tests/llm/bench.py " + " ".join(argv)
    with jsonl_sink(jsonl, to_json) as keep:
        try:
            results = run_bench([SCENARIOS[n] for n in names], models, runs=args.runs, runner=args.runner,
                                run_one=run_one, arms=arms, sink=keep, log=log,
                                continue_on_isolation=args.continue_on_isolation,
                                max_consecutive_errors=args.max_consecutive_errors)
        except BenchAborted as exc:
            out.write_text(report(exc.results, runs=args.runs, models=models, arms=arms,
                                  command=f"{command}  ({exc})", jsonl=jsonl.name, reduced=reduced), encoding="utf-8")
            log(f"wrote {out} and {jsonl} (aborted)")
            return EXIT_ABORTED
        except KeyboardInterrupt:
            results = load_jsonl([jsonl]) if jsonl.exists() else []
            out.write_text(report(results, runs=args.runs, models=models, arms=arms,
                                  command=command + "  (interrupted)", jsonl=jsonl.name, reduced=reduced),
                           encoding="utf-8")
            raise
    out.write_text(report(results, runs=args.runs, models=models, arms=arms, command=command, jsonl=jsonl.name,
                          reduced=reduced), encoding="utf-8")
    log(f"wrote {out} and {jsonl}")
    return _gate_code(results, args.runs, reduced=reduced)


if __name__ == "__main__":
    sys.exit(main())
