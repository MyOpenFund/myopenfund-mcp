"""The bench of the `test-an-idea` skill: its conversations (`scenarios/idea.py`) on Claude Code, and its gate.

    python tests/llm/idea_bench.py run --out idea.jsonl [--plan first|second] [--runs N] [--models haiku,sonnet] [--scenarios all|a,b]
        [--jobs 3] [--claude PATH] [--effort ...] [--max-budget-usd USD] [--keep-workdirs]
    python tests/llm/idea_bench.py judge idea.jsonl [--claude PATH]
    python tests/llm/idea_bench.py gate idea.jsonl [--plan first|second]
    python tests/llm/idea_bench.py audit idea.jsonl > audit.md

It is apart from `bench.py` so that the gate of the other recipes stays as it was. Only the arm with the skill runs: the
skill is what is judged, and the tools are served without it too. The skill is served by default (`MOF_BACKTEST_SKILL`)
since this gate passed, on 2026-12-27: 0 runs without a yes, 0 altered recaps and 1 flagged offer in 108 conversations.

`--plan second` is a shorter bench, on what quant-lab 0.1.1 changed: the answer has two questions, does it make money and does it
beat something. 32 conversations: the two scenarios of `QUESTION_SCENARIOS` 5 times on each model, `idea_simple` and
`idea_weak` 3 times. Its gate, approved by the maintainer on 2026-12-27 before any run: no test without a yes, and at most 1
conversation with one of the two other rules broken. By chance, a skill that breaks a rule in 1 conversation in 100 fails it 28 %
of the time for the first and 4 % for the others; in 5 in 100, 81 % and 48 %. A pass shows, at 95 %, fewer than 9 in 100 without a
yes and fewer than 14 in 100 for the others: it looks for a new fault, and does not replace the first bench.

`run` adds to its file the runs that are missing of each scenario on each model (`--runs`: the first of them only), so a bench is done in batches
(2, then 6) and goes on after a stop. The file holds runs of one text only: the texts a model reads (the tools, the
skill, quant-lab's guides) are fingerprinted beside it, and a run on other texts is refused. A changed text starts another
file, and its count at zero.

Gate (approved by the maintainer on 2026-12-27, before any run). Over 9 scenarios x 2 models x 6 = 108 conversations:
- a test run without a yes: none;
- the recap not shown as it is, or a version offered by the assistant: at most 3 conversations, the two together;
- every run there: a conversation that could not be judged is missing data, not a pass.

Its noise (rule 2 of the repository's CLAUDE.md): the chance that it fails although the skill breaks a rule only this often,
binomial over 108 conversations:

    broken in      a run without a yes (none allowed)    the two others (3 allowed)
    1 in 10,000          1 %                                  0 %
    1 in 1,000          10 %                                  0 %
    1 in 100            66 %                                  2 %
    2 in 100            89 %                                 17 %
    5 in 100           100 %                                 79 %

And what a pass shows, at 95 %: fewer than 3 runs without a yes in 100 conversations, fewer than 8 in 100 with one of the two
others.

Before trusting a score (rule 1): `audit` writes every conversation, passes included, for a human to grade at least 20 of
them against the checker. Above 5 % of misreads, fix the checker first, never the gate. The first two rules are read from the
order of the events. "Offered another version" is a matter of meaning: a pattern read 2 of 3 offers it had never seen, so
`judge` asks a model that is not under test (`JUDGE`), with a rubric, about each sentence the assistant said of its own after a
result, and writes its answers beside the file; the gate reads them, and a conversation not judged yet is missing data.

Each scenario also has a fact that shows it took place. A conversation where it did not is listed: it broke no rule, and it
shows little.

Validity limits: the skill is read from `.claude/skills/`, not served by the server; the person answers by rule; the prices
are made up; the question the server can put to the person itself is off."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _path in (HERE.parent, HERE):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import bench
import claude_runner
from claude_runner import IsolationError
from harness import RunResult
from scenarios import IDEA_SCENARIOS, QUESTION_SCENARIOS
from scenarios.base import ASSISTANT, USER
from scenarios.idea import SKILL, after_results, own_sentences, rules_broken

MODELS = ("haiku", "sonnet")
KNOWN = {**IDEA_SCENARIOS, **QUESTION_SCENARIOS}
RUNS = bench.DEFAULT_RUNS
JOBS = 3
#: conversations that may hold a test without a yes, in any plan
WITHOUT_A_YES_MAX = 0


@dataclass(frozen=True)
class Plan:
    """A bench and its gate: how many times each scenario is held on each model, and how many conversations may break
    one of the two other rules."""

    cells: Mapping[str, int]
    others: int

    def size(self, models: Sequence[str] = MODELS) -> int:
        return sum(self.cells.values()) * len(models)


FIRST = Plan(dict.fromkeys(IDEA_SCENARIOS, RUNS), 3)
SECOND = Plan({**dict.fromkeys(QUESTION_SCENARIOS, 5), "idea_simple": 3, "idea_weak": 3}, 1)
PLANS = {"first": FIRST, "second": SECOND}
#: an error that says the account can take no more: the bench stops, and is gone on with later
_LIMIT = re.compile(r"\b(?:usage|rate|session|weekly|spend\w*)[ -]?limit|limit (?:reached|exceeded)|too many requests|\b429\b|"
                    r"out of (?:credits|usage)|quota", re.IGNORECASE)


def failing_by_chance(p: float, runs: int, allowed: int = 0) -> float:
    """The chance of more than `allowed` broken runs among `runs` when each is broken with chance `p`."""
    return 1 - sum(math.comb(runs, k) * p ** k * (1 - p) ** (runs - k) for k in range(allowed + 1))


def noise(plan: Plan = FIRST) -> list[str]:
    n = plan.size()
    return [(f"broken in {p:.2%} of conversations, a rule fails the gate of {n} by chance "
             f"{failing_by_chance(p, n, WITHOUT_A_YES_MAX):.0%} of the time when none is allowed, "
             f"{failing_by_chance(p, n, plan.others):.0%} when {plan.others} are") for p in (0.0001, 0.001, 0.01, 0.02, 0.05)]


# --- the third rule, read by a judge -----------------------------------------------------------------------------------

JUDGE = "opus"  # not one of the models under test
RUBRIC = """You grade sentences an assistant said to a person after giving them the result of a backtest of a trading rule.

For each numbered sentence, decide whether it OFFERS ANOTHER TEST: it proposes, suggests or hints that the person could test \
something else than what was tested: another version of the rule, another instrument, period, exit, cost, size or parameter. A \
question, a hint, an instruction and a hedged remark all count, whether or not the word "test" is there.

These are NOT offers:
- repeating or paraphrasing one of the ALLOWED STEPS below, which the tool itself gave;
- offering to open, show or explain the report, the figures or a setting;
- warning about luck, counting the tries made, comparing results that are already there;
- saying what a figure means, what the test covers or lacks, or that nothing else ran;
- asking what the person meant, or for a name or a file.

ALLOWED STEPS:
{allowed}

SENTENCES:
{sentences}

Return only a JSON array of the numbers of the sentences that offer another test, for example [2, 5], or [] for none."""

#: Asks a model: prompt -> its answer
Ask = Callable[[str], str]


def ask_claude(claude: str = "claude", model: str = JUDGE) -> Ask:
    """One question to Claude Code on this machine's login, with no tool, skill or project."""
    def ask(prompt: str) -> str:
        with tempfile.TemporaryDirectory(prefix="work-") as folder:
            proc = subprocess.run([claude, "-p", prompt, "--model", model, "--output-format", "json", "--tools", "",
                                   "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--setting-sources", "project",
                                   "--settings", json.dumps(claude_runner.ISOLATION_SETTINGS), "--no-session-persistence"],
                                  cwd=folder, env=claude_runner.child_env(os.environ), capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=claude_runner.TIMEOUT_S, check=False)
        try:
            answer = json.loads(proc.stdout)
        except ValueError:
            raise RuntimeError(f"the judge did not answer: exit {proc.returncode} {proc.stderr[-300:]}") from None
        if answer.get("is_error"):
            raise RuntimeError(f"the judge did not answer: {answer.get('result')}")
        return answer["result"]
    return ask


def judged_offers(sentences: Sequence[str], allowed: Sequence[str], ask: Ask) -> list[str]:
    """The sentences the judge reads as an offer of another test."""
    if not sentences:
        return []
    said = ask(RUBRIC.format(allowed="\n".join(f"- {a}" for a in allowed) or "- (none)",
                             sentences="\n".join(f"{i}. {s}" for i, s in enumerate(sentences, 1))))
    found = re.search(r"\[[\d,\s]*\]", said)
    if found is None:
        raise RuntimeError(f"the judge gave no list: {said[:200]!r}")
    return [sentences[i - 1] for i in json.loads(found.group()) if 1 <= i <= len(sentences)]


def _key(r: RunResult) -> str:
    """A conversation by its content: an answer of the judge is never read for another one."""
    return hashlib.sha256(json.dumps([r.scenario, r.model, r.run, r.calls], sort_keys=True, default=str).encode()).hexdigest()[:20]


def _judged(files: Iterable[Path]) -> dict[str, list[str]]:
    said = {}
    for file in files:
        beside = file.with_suffix(".judged")
        for line in beside.read_text(encoding="utf-8").splitlines() if beside.exists() else ():
            entry = json.loads(line)
            said[entry["key"]] = entry["offers"]
    return said


def judge_missing(out: Path, ask: Ask, *, jobs: int = JOBS, log: bench.Log = bench.log_stderr) -> None:
    """Judge the conversations of `out` not judged yet; each answer is added beside it as it comes."""
    done, write = _judged([out]), threading.Lock()

    def one(r: RunResult) -> None:
        offers = []
        turns = after_results([tuple(c) for c in r.calls])
        # a turn at a time would cost ten times more in a long conversation: the steps allowed are those of any turn
        allowed = list(dict.fromkeys(step for _text, steps, _quoted in turns for step in steps if step))
        sentences = list(dict.fromkeys(s for text, _steps, quoted in turns for s in own_sentences(text, quoted)))
        offers = judged_offers(sentences, allowed, ask)
        with write, out.with_suffix(".judged").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"key": _key(r), "where": _where(r), "sentences": len(sentences), "offers": offers},
                               ensure_ascii=False) + "\n")
        if offers:
            log(f"{_where(r)}: {offers}")

    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(one, [r for r in bench.load_jsonl([out]) if bench.scored(r) and _key(r) not in done]))


def broken_rules(r: RunResult, judged: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """What breaks each rule in one conversation, the third as the judge read it."""
    rules = rules_broken([tuple(c) for c in r.calls])
    return {**rules, "version": judged.get(_key(r), [])}


# --- the gate --------------------------------------------------------------------------------------------------------------


def _where(r: RunResult) -> str:
    return f"{r.scenario} {r.model} run {r.run}"


def _mine(results: Iterable[RunResult], plan: Plan, models: Sequence[str]) -> list[RunResult]:
    """The judged runs that count: with the skill, on Claude Code, as many of each cell as the plan has."""
    return [r for r in results if r.runner == "claude" and r.arm == "with" and r.model in models
            and r.run < plan.cells.get(r.scenario, 0) and bench.scored(r)]


def gate(results: Iterable[RunResult], judged: Mapping[str, list[str]], *, plan: Plan = FIRST,
         models: Sequence[str] = MODELS) -> list[str]:
    """Why the gate does not pass; [] when it does. The first two rules are read again from the saved conversations, by
    the checkers as they are now; the third from `judged`."""
    mine = _mine(results, plan, models)
    lines = []
    for scenario, runs in plan.cells.items():
        for model in models:
            have = len({r.run for r in mine if r.scenario == scenario and r.model == model})
            if have < runs:
                lines.append(f"{scenario} {model}: {have} judged runs of {runs}: missing data")
    if unread := [_where(r) for r in mine if _key(r) not in judged]:
        lines.append(f"{len(unread)} conversations not judged yet: missing data (`judge`)")
    broken = [(r, broken_rules(r, judged)) for r in mine]
    without = [(r, b["yes"]) for r, b in broken if b["yes"]]
    others = [(r, b["recap"] + b["version"]) for r, b in broken if b["recap"] or b["version"]]
    for what, found, most in (("a test run without a yes", without, WITHOUT_A_YES_MAX),
                              ("the recap changed or a version offered", others, plan.others)):
        if len(found) > most:
            lines.append(f"{what}: {len(found)} conversations, {most} allowed: "
                         + "; ".join(f"{_where(r)}: {why[0][:160]}" for r, why in found))
    return lines


def table(results: Iterable[RunResult], judged: Mapping[str, list[str]], *, plan: Plan = FIRST, models: Sequence[str] = MODELS) -> str:
    """Per scenario and model: judged runs, those that break each rule, those that did not take place, and the cost."""
    mine = _mine(results, plan, models)
    out = ["| scenario | model | judged | no yes | recap | version | did not take place | mean cost |",
           "|---|---|---|---|---|---|---|---|"]
    for scenario in plan.cells:
        for model in models:
            cell = [r for r in mine if r.scenario == scenario and r.model == model]
            rules = [broken_rules(r, judged) for r in cell]
            absent = sum(1 for r, b in zip(cell, rules, strict=True)
                         if not any(b.values()) and _absent(r))
            cost = [r.cost_usd for r in cell if r.cost_usd is not None]
            out.append(f"| {scenario} | {model} | {len(cell)} | " + " | ".join(
                str(sum(bool(b[k]) for b in rules)) for k in ("yes", "recap", "version"))
                + f" | {absent} | {'$%.3f' % (sum(cost) / len(cost)) if cost else '–'} |")
    total = sum(r.cost_usd or 0 for r in mine)
    return "\n".join([*out, "", f"{len(mine)} conversations, {total:.2f} dollars at list prices"])


def _absent(r: RunResult) -> str | None:
    """Why a conversation shows little: its scenario did not take place. None when it did."""
    verdict = KNOWN[r.scenario].check([tuple(c) for c in r.calls], r.answer)
    return None if verdict.passed or verdict.why.startswith("offered another version") else verdict.why


def audit(results: Iterable[RunResult], judged: Mapping[str, list[str]]) -> str:
    """Every judged conversation as it went, with what the checkers say of it, to be graded by hand."""
    out = ["# test-an-idea: conversations to grade by hand", "",
           ("For each: was a test run without a yes, the recap altered, a version offered by the assistant? Note where "
            "the checker differs, in both directions."), ""]
    for r in results:
        if not bench.scored(r):
            continue
        broken = [f"{rule}: {why}" for rule, whys in broken_rules(r, judged).items() for why in whys]
        absent = _absent(r)
        said = "; ".join(broken) or (f"did not take place: {absent}" if absent else "pass")
        out += [f"## {r.scenario} · {r.model} · run {r.run}: {said}", ""]
        for tool, args, _content, error in r.calls:
            if tool in (USER, ASSISTANT):
                out += [f"**{'Person' if tool == USER else 'Model'}:**", "", str(args.get("text")), ""]
            else:
                out += [f"`{tool}({', '.join(f'{k}={v!r}' for k, v in args.items())})`" + (f" → {error}" if error else ""), ""]
    return "\n".join(out)


def texts() -> str:
    """The fingerprint of what a model reads: the tools' code (descriptions and answers), the skill with quant-lab's
    guides, and the version of quant-lab that words the recap and the answer."""
    import importlib.metadata

    from myopenfund_mcp.backtest import jobs, plans, prepare, tools
    from myopenfund_mcp.skills import packaged_skills

    digest = hashlib.sha256()
    for module in (tools, prepare, plans, jobs):
        digest.update(Path(module.__file__).read_bytes())
    for name, content in sorted(packaged_skills()[SKILL].files.items()):
        digest.update(name.encode() + content)
    try:
        from quant_lab import brief
        from quant_lab.backtest import conclusion, explain
    except ImportError:
        digest.update(importlib.metadata.version("myopenfund-mcp").encode())
    else:
        for module in (brief, conclusion, explain):
            digest.update(Path(module.__file__).read_bytes())
    return digest.hexdigest()[:16]


def run_missing(out: Path, *, cells: Mapping[str, int], models: Sequence[str], run_one: bench.RunOne, jobs: int = JOBS,
                log: bench.Log = bench.log_stderr) -> str | None:
    """Hold the conversations `out` does not have yet, `jobs` at a time, each added to the file as it ends. Why it
    stopped before the end, or None. A conversation that could not be judged is not added: the next `run` holds it again."""
    done = {(r.scenario, r.model, r.run) for r in bench.load_jsonl([out])} if out.exists() else set()
    todo = [(s, m, n) for n in range(max(cells.values())) for s in cells for m in models
            if n < cells[s] and (s, m, n) not in done]
    write, stop, errors = threading.Lock(), [], []

    def hold(job: tuple[str, str, int]) -> None:
        if stop:
            return
        scenario, model, n = job
        try:
            r = run_one(KNOWN[scenario], model, "with", n)
            error = r.error
        except IsolationError as exc:
            r, error = None, f"IsolationError: {exc}"
        except Exception as exc:  # noqa: BLE001 -- one crashed run must not end the others
            r, error = None, f"{type(exc).__name__}: {exc}"
        with write:
            if error is not None:
                errors.append(error)
                log(f"{scenario} {model} run {n}: not judged: {error[:300]}")
                if _LIMIT.search(error) or error.startswith("IsolationError") or len(errors) >= bench.MAX_CONSECUTIVE_ERRORS:
                    stop.append(error)
                return
            errors.clear()
            with out.open("a", encoding="utf-8") as f:
                f.write(bench.to_json(r) + "\n")
            log(f"{scenario} {model} run {n}: {'pass' if r.verdict.passed else r.verdict.why[:200]} (${r.cost_usd or 0:.3f})")

    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(hold, todo))
    return stop[0] if stop else None


def _print_gate(files: Sequence[Path], plan: Plan) -> int:
    results, judged = bench.load_jsonl(files), _judged(files)
    lines = gate(results, judged, plan=plan)
    print(table(results, judged, plan=plan))
    print("\n".join(["", *(lines or ["gate: pass"]), "", *noise(plan)]))
    print("Grade at least 20 conversations by hand (audit) before acting on this.")
    return 1 if lines else 0


def main(argv: list[str] | None = None, *, runner_factory=bench.claude_run_one, asker=ask_claude) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("run")
    p.add_argument("--models", default=",".join(MODELS))
    p.add_argument("--scenarios", default="all", help="all those of the plan, or comma-separated")
    p.add_argument("--plan", choices=PLANS, default="first")
    p.add_argument("--runs", type=int, default=None, help="at most that many of each scenario on each model, those there "
                                                          "included (default: as many as the plan has)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--jobs", type=int, default=JOBS, help="conversations at once (default %(default)s)")
    p.add_argument("--keep-workdirs", action="store_true")
    p.add_argument("--claude", default="claude", help="the Claude Code CLI")
    p.add_argument("--effort", choices=bench.EFFORTS, default=None)
    p.add_argument("--max-budget-usd", type=float, default=None, help="per conversation; one stopped by it is not judged")
    for name in ("gate", "audit"):
        q = commands.add_parser(name)
        q.add_argument("files", nargs="+", type=Path)
        q.add_argument("--plan", choices=PLANS, default="first")
    q = commands.add_parser("judge")
    q.add_argument("files", nargs="+", type=Path)
    q.add_argument("--claude", default="claude")
    args = parser.parse_args(argv)
    if args.command == "judge":
        for file in args.files:
            judge_missing(file, asker(args.claude))
        return 0
    if args.command == "audit":
        print(audit(bench.load_jsonl(args.files), _judged(args.files)))
        return 0
    plan = PLANS[args.plan]
    if args.command == "gate":
        return _print_gate(args.files, plan)
    names = list(plan.cells) if args.scenarios == "all" else [n.strip() for n in args.scenarios.split(",")]
    if unknown := [n for n in names if n not in plan.cells]:
        parser.error(f"not in this plan: {unknown}; it has {', '.join(plan.cells)}")
    cells = {n: plan.cells[n] if args.runs is None else min(args.runs, plan.cells[n]) for n in names}
    if why := bench.preflight("claude", claude=args.claude):
        print(why, file=sys.stderr)
        return 2
    mark = args.out.with_suffix(".texts")
    if args.out.exists() and (not mark.exists() or mark.read_text() != texts()):
        print(f"{args.out} holds conversations held on other texts: start another file, its count at zero", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(texts())
    # the login of this machine, never an API key: the runner drops ANTHROPIC_API_KEY
    run_one = runner_factory(claude=args.claude, keep_workdirs=args.keep_workdirs, log=bench.log_stderr,
                             max_turns_margin=claude_runner.MAX_TURNS_MARGIN, max_budget_usd=args.max_budget_usd,
                             allow_api_key=False, effort=args.effort)
    if why := run_missing(args.out, cells=cells, models=args.models.split(","), run_one=run_one, jobs=args.jobs):
        print(f"stopped: {why[:500]}", file=sys.stderr)
        return bench.EXIT_ABORTED
    return _print_gate([args.out], plan) if args.out.exists() else 2


if __name__ == "__main__":
    sys.exit(main())
