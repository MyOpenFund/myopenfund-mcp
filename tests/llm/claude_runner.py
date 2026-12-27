"""The Claude Code runner of the skill-vs-no-skill benches: one scenario, one arm, one run -> a `RunResult`.

Claude Code loads MCP skills only interactively, not in `-p` (spec §7.3), so the with arm copies the packaged
skill folders (every folder under `SKILLS_ROOT` holding a SKILL.md) into `workdir/.claude/skills/` as local
skills, the stand-in for the server's skills; the without arm copies none. Both arms write
`workdir/.mcp.json`, which launches the scenario's fake server (`fake_server.py`, the real server over a fake
SEC, offline) over stdio with the bench's own python (`sys.executable`) and absolute paths, skills on in the
with arm and off in the without arm, and send the scenario's question as is:

    claude -p <question> --model <haiku|sonnet|opus> --output-format stream-json --verbose
        --strict-mcp-config --mcp-config workdir/.mcp.json --setting-sources project
        --tools Skill --allowedTools "mcp__myopenfund Skill" --settings <ISOLATION_SETTINGS>
        --no-session-persistence --max-turns <limit + margin> [--max-budget-usd <usd>]
                                                        (cwd = workdir, child_env(): the parent env stripped)

Isolation (Claude Code 2.1.332; review focus 5): the model sees the fake server's tools and the copied skills,
nothing else.
- `--strict-mcp-config --mcp-config`: the fake server is the only MCP server (no user, project or claude.ai
  connector servers).
- `--setting-sources project`: no user settings, hence no user skills (`~/.claude/skills`), user plugins or
  user hooks; the project is `workdir`, which holds only `.claude/skills` and `.mcp.json`.
- `--settings ISOLATION_SETTINGS`: `disableBundledSkills` removes the skills shipped with Claude Code;
  `skillOverrides` turns off the bundled skills that survive that switch (`KILL_SWITCH_SURVIVORS`);
  `enabledPlugins` turns off the built-in plugins (`BUILTIN_PLUGINS`, `<name>@builtin`), which also bring
  skills; `autoMemoryEnabled` off.
- `ISOLATION_ENV`: no CLAUDE.md (the user's global one would add instructions) and no auto-memory.
- `child_env`: the bench may itself run inside a Claude Code session, whose variables would reach the nested
  CLI: every key starting `CLAUDE` is dropped (`CLAUDECODE`, `CLAUDE_CODE_*`, `CLAUDE_EFFORT`, `CLAUDE_PID`,
  a plugin's `CLAUDE_*`...) except `CLAUDE_ENV_ALLOWED` (`CLAUDE_CODE_OAUTH_TOKEN`, the subscription's own
  credential, and `CLAUDE_CONFIG_DIR`), then `ISOLATION_ENV` is set; `ANTHROPIC_API_KEY` is dropped too unless
  `allow_api_key` (the bench's `--allow-api-key`): the runs bill the logged-in subscription, not a key left in
  the shell. The bench logs the dropped names once (`withheld_env`); the init `apiKeySource` is recorded.
- `--tools Skill`: the only built-in tool is `Skill` (no Bash, Read, Web or Agent tool to answer outside the
  server); `--allowedTools "mcp__myopenfund Skill"` lets them run without a permission prompt (`-p` denies an
  unapproved tool).
- `--no-session-persistence`: nothing written to the session history.
- `--max-turns` (accepted by 2.1.332 though `claude --help` does not list it; the stream's result then has
  subtype `error_max_turns`) = the round limit + `max_turns_margin` (`MAX_TURNS_MARGIN`, the bench's
  `--max-turns-margin`), or an explicit `max_turns` (the trigger eval's small cap): a cost cap, not the round
  rule. The margin covers what Claude Code counts as turns besides data rounds: the final answer and each
  skill load (its `Skill` call and the injected skill text). `--max-budget-usd` (listed by `--help`) only when
  `max_budget_usd` is given: a run that hits it is not scored (`error_max_budget_usd`) and counts toward the
  bench's `--max-consecutive-errors`.
The lists above are what 2.1.332 ships; another release may bring others. So the runner does not trust the
flags: it reads the stream's `init` event and raises `IsolationError` (the run is not scored) when any skill
outside the copied set, any plugin, any MCP server other than the fake one, or any tool other than `Skill` and
the fake server's tools is visible, when a copied skill is not listed (a with arm must see its skills), or when
the init event does not list its skills, plugins, tools and MCP servers. It checks whenever an init event
came, even when the CLI then exits non-zero. Built-in slash commands (`clear`, `compact`...) are not skills and
are not checked; the model cannot invoke them.

Mapping the stream to a `RunResult` (the same fields `harness.run_ollama` fills):
- `rounds`: assistant messages (by message id: one message comes as several events) holding at least one
  tool call, `Skill` included, as the Ollama harness counts `load_skill`; not the stream's `num_turns`, which
  counts the skill's injected text as a turn. `skill_rounds`: those whose every call is `Skill`; they do not
  count toward the round limit (harness.RunResult). The round limit (`harness.max_rounds`) is applied after
  the fact on data rounds (rounds - skill rounds): a run with more fails "out of rounds" with no answer and
  keeps the calls of its first `limit` data rounds, as an Ollama run cut at the limit; `rounds` then counts
  the skill rounds plus `limit`. A run stopped by `--max-turns` (`error_max_turns`) fails "out of rounds" the
  same way, scored, only when it reached the round limit (data rounds >= limit) or the cap is an explicit
  `max_turns` (the trigger eval). Stopped inside the round limit under the margin, the cap (skill loads cost
  turns), not the round rule, ended it: not scored, "max-turns cap hit inside the round limit".
- `calls`: each `mcp__myopenfund__<tool>` call as (tool, arguments, structured content when the result has it
  or the result text, the result text when it is an error or None), in order.
- `skills_loaded`: each skill name passed to the `Skill` tool that the tool answered without error.
- `answer`: the final `result` event's text.
- a CLI that cannot start, exits non-zero (but on `error_max_turns`), times out (`TIMEOUT_S`), prints no
  `init` or no successful `result` event, or whose fake server did not connect: `error` set, failed verdict,
  empty answer.
- metadata: `skill_digest` (the scenario skill's SKILL.md), and from the init event `claude_code_version`,
  `model` (as `resolved_model`) and `apiKeySource` (as `api_key_source`); from the result event `total_cost_usd`
  (`cost_usd`), `num_turns` and `usage`, one field per token class (input, cache write, cache read, output);
  `effort`, the `--effort` given (`None` = the CLI's default, which differs by model).

A conversation (a scenario with a `person`, the `test-an-idea` skill): one CLI process, whose messages go in through
`--input-format stream-json`, the next one once the last was answered; `calls` then also holds what each side said. Its
round limit is the scenario's times `most_turns`. The with arm may also `Read` the skills' folder, since this skill has
files beside its SKILL.md. Its cost is the last result event's, where the CLI adds it up; its turns and tokens are added here.

Runs are not seeded: Claude Code exposes no sampling seed, each run is an independent draw; `run` is recorded.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

# sibling module: pytest puts this directory on sys.path
from harness import Arm, RunResult, max_rounds, skill_digest
from scenarios import Call, Scenario, Verdict
from scenarios.base import ASSISTANT, USER

from myopenfund_mcp.skills import SKILLS_ROOT, packaged_skills

RUNNER = "claude"
MODELS = ("haiku", "sonnet", "opus")  # Claude Code model aliases
SERVER = "myopenfund"  # the fake server's name in .mcp.json: its tools are mcp__myopenfund__<tool>
SKILL_TOOL, READ_TOOL = "Skill", "Read"
PREVIEW_SKILL = "test-an-idea"  # served with MOF_BACKTEST_SKILL only, until its bench has passed
SAID = "said"  # the type of the lines `_converse` adds to a stream: what the person said
TIMEOUT_S = 900  # a recipe takes up to 16 tool rounds; a hung CLI must not hold the bench
#: --max-turns = round limit + this. Claude Code counts a skill load as 2 turns (the fixture: 3 tool rounds and
#: 1 skill load give num_turns 5 with the answer), so 8 covers 3 loads, the final answer and one spare.
MAX_TURNS_MARGIN = 8  # 3 skill loads x 2 turns + the final answer + 1 spare (not in the spec: a cost cap)
MAX_TURNS_SUBTYPE = "error_max_turns"
FAKE_SERVER = Path(__file__).resolve().with_name("fake_server.py")

#: Built-in plugins of Claude Code 2.1.332 (each brings skills or hooks): turned off. 2.1.333 adds
#: cc-plugin-verbs, 2.1.358 cc-plugin-flag and cc-plugin-flag-gate.
BUILTIN_PLUGINS = ("cc-plugin-agents-md", "cc-plugin-telemetry", "cc-plugin-privacy",
                   "cc-plugin-plugin-authoring", "cc-plugin-easel", "cc-plugin-verbs", "cc-plugin-flag",
                   "cc-plugin-flag-gate")
#: Bundled skills of 2.1.332 that `disableBundledSkills` leaves listed: turned off one by one.
KILL_SWITCH_SURVIVORS = ("design", "doctor")
ISOLATION_SETTINGS = {
    "disableBundledSkills": True,
    "skillOverrides": {name: "off" for name in KILL_SWITCH_SURVIVORS},
    "enabledPlugins": {f"{name}@builtin": False for name in BUILTIN_PLUGINS},
    "autoMemoryEnabled": False,
}
ISOLATION_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
#: A parent session's variables (every key starting CLAUDE) are dropped from the nested CLI's env, but these:
#: the subscription's own credential and config dir (ISOLATION_ENV is set afterwards).
CLAUDE_ENV_PREFIX = "CLAUDE"
CLAUDE_ENV_ALLOWED = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR")
API_KEY_ENV = "ANTHROPIC_API_KEY"

#: Runs the CLI: (cmd, cwd=, env=, timeout=) -> CompletedProcess with text stdout and stderr.
Execute = Callable[..., subprocess.CompletedProcess]


class IsolationError(RuntimeError):
    """The Claude Code session saw something besides the copied skills and the fake server: not scored."""


def _withheld(key: str, allow_api_key: bool) -> bool:
    if key == API_KEY_ENV:
        return not allow_api_key
    return key.startswith(CLAUDE_ENV_PREFIX) and key not in CLAUDE_ENV_ALLOWED


def child_env(environ: Mapping[str, str], *, allow_api_key: bool = False) -> dict[str, str]:
    """`environ` without a parent Claude Code session's variables (every CLAUDE* key but CLAUDE_ENV_ALLOWED)
    and the API key unless allowed, plus ISOLATION_ENV."""
    return {**{k: v for k, v in environ.items() if not _withheld(k, allow_api_key)}, **ISOLATION_ENV}


def withheld_env(environ: Mapping[str, str], *, allow_api_key: bool = False) -> list[str]:
    """The NAMES of the keys child_env drops from `environ` (never their values), sorted."""
    return sorted(k for k in environ if _withheld(k, allow_api_key))


@dataclass
class ParsedStream:
    init: dict | None = None
    rounds: int = 0
    skill_rounds: int = 0  # rounds whose every tool call is Skill
    call_rounds: list[tuple[str, dict, object, str | None, int]] = field(default_factory=list)  # Call + round
    data_round: dict[int, int] = field(default_factory=dict)  # round -> its data round (skill rounds left out)
    skills_loaded: list[str] = field(default_factory=list)
    answer: str = ""
    error: str | None = None
    subtype: str | None = None  # the result event's subtype
    cost_usd: float | None = None  # the result event's total_cost_usd
    num_turns: int | None = None
    input_tokens: int | None = None  # the result event's usage, one field per token class
    cache_write_tokens: int | None = None
    cache_read_tokens: int | None = None
    output_tokens: int | None = None

    @property
    def data_rounds(self) -> int:
        return self.rounds - self.skill_rounds

    @property
    def calls(self) -> list[Call]:
        return [(tool, args, content, error) for tool, args, content, error, _round in self.call_rounds]


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def parse_stream(lines: Iterable[str], *, transcript: bool = False) -> ParsedStream:
    """Read Claude Code's stream-json output (one JSON event per line). `transcript`: a conversation, whose calls
    also hold, in order, what the person said (`SAID` lines, written by `_converse`), each text of the model and its
    calls of built-in tools (loading a skill, reading its files)."""
    parsed = ParsedStream()
    prefix = f"mcp__{SERVER}__"
    pending: dict[str, tuple[str, dict, int]] = {}  # tool_use id -> (name, input, round)
    tool_rounds: dict[str, int] = {}  # assistant message id -> its round number
    round_tools: dict[int, set[str]] = {}  # round number -> the tools it called
    done: list[tuple[str, tuple[str, dict, int], dict, dict | None]] = []  # results in stream order
    result: dict | None = None
    results: list[dict] = []
    try:
        for line in lines:
            if not line.strip():
                continue
            event = json.loads(line)
            kind = event.get("type")
            if kind == "system" and event.get("subtype") == "init":
                parsed.init = event
            elif kind == SAID and transcript:
                done.append((None, (USER, {"text": event["text"]}, len(tool_rounds)), {}, None))
            elif kind == "assistant":
                message = event.get("message") or {}
                for block in message.get("content") or []:
                    if transcript and block.get("type") == "text":
                        done.append((None, (ASSISTANT, {"text": block.get("text") or ""}, len(tool_rounds)), {}, None))
                    if block.get("type") != "tool_use":
                        continue
                    mid = message.get("id") or block["id"]
                    if mid not in tool_rounds:
                        tool_rounds[mid] = len(tool_rounds) + 1
                    pending[block["id"]] = (block["name"], block.get("input") or {}, tool_rounds[mid])
                    round_tools.setdefault(tool_rounds[mid], set()).add(block["name"])
            elif kind == "user":
                content = (event.get("message") or {}).get("content")
                for block in content if isinstance(content, list) else []:
                    if block.get("type") == "tool_result" and block.get("tool_use_id") in pending:
                        meta = event.get("tool_use_result")
                        done.append((block["tool_use_id"], pending.pop(block["tool_use_id"]), block,
                                     meta if isinstance(meta, dict) else None))
            elif kind == "result":
                result = event
                results.append(event)
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        parsed.error = f"stream: {type(exc).__name__}: {exc}"
        return parsed
    parsed.rounds = len(tool_rounds)
    data = 0
    for round_no in sorted(round_tools):
        if round_tools[round_no] <= {SKILL_TOOL}:
            parsed.skill_rounds += 1
        else:
            data += 1
        parsed.data_round[round_no] = data
    for _id, (name, args, round_no), block, meta in done:
        if _id is None:
            parsed.call_rounds.append((name, args, None, None, round_no))
            continue
        text = _result_text(block.get("content"))
        failed = bool(block.get("is_error"))
        if name == SKILL_TOOL:
            if not failed and isinstance(args.get("skill"), str):
                parsed.skills_loaded.append(args["skill"])
                if transcript:
                    parsed.call_rounds.append((name, args, None, None, round_no))
            elif transcript and failed:
                parsed.call_rounds.append((name, args, None, text, round_no))
        elif transcript and not name.startswith(prefix):  # Read, on the skill's own files
            parsed.call_rounds.append((name, args, None, text if failed else None, round_no))
        elif name.startswith(prefix):
            structured = (meta or {}).get("structuredContent")
            content = structured if structured is not None and not failed else text
            parsed.call_rounds.append((name.removeprefix(prefix), args, content, text if failed else None, round_no))
    for name, args, round_no in pending.values():  # a call the stream never answered
        if name.startswith(prefix):
            parsed.call_rounds.append((name.removeprefix(prefix), args, None, "no tool result", round_no))
    parsed.subtype = result.get("subtype") if result else None
    if result:
        # A conversation has a result event per message: the cost adds up in them, the turns and the usage do not
        # (measured on 2.1.358).
        def added(values: Iterable[object]) -> int | None:
            given = [v for v in values if isinstance(v, int)]
            return sum(given) if given else None

        usages = [r["usage"] for r in results if isinstance(r.get("usage"), dict)]
        parsed.cost_usd, parsed.num_turns = result.get("total_cost_usd"), added(r.get("num_turns") for r in results)
        parsed.input_tokens, parsed.output_tokens, parsed.cache_write_tokens, parsed.cache_read_tokens = (
            added(u.get(k) for u in usages) for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                                                      "cache_read_input_tokens"))
    if result is None:
        parsed.error = "no result event"
    elif result.get("subtype") != "success" or result.get("is_error"):
        parsed.error = f"claude result {result.get('subtype')!r}: {result.get('result') or ''}".strip()
    else:
        parsed.answer = result.get("result") or ""
    return parsed


def check_isolation(init: dict, *, skills: Iterable[str], builtin: tuple[str, ...] = (SKILL_TOOL,)) -> None:
    """Raise IsolationError unless the session sees exactly `skills`, no plugin, the fake server and its tools, and
    no built-in tool but `builtin`."""
    if unlisted := [key for key in ("skills", "plugins", "tools", "mcp_servers") if not isinstance(init.get(key), list)]:
        raise IsolationError(f"the init event lists no {', '.join(unlisted)}: isolation cannot be checked")
    problems = []
    if foreign := sorted(set(init["skills"]) - set(skills)):
        problems.append(f"skills outside the copied set: {', '.join(foreign)}")
    if missing := sorted(set(skills) - set(init["skills"])):  # a with arm that cannot see its skills
        problems.append(f"copied skills not visible: {', '.join(missing)}")
    if plugins := [p.get("source") or p.get("name") if isinstance(p, dict) else str(p) for p in init["plugins"]]:
        problems.append(f"plugins: {', '.join(map(str, plugins))}")
    servers = {s.get("name") if isinstance(s, dict) else str(s) for s in init["mcp_servers"]}
    if others := sorted(map(str, servers - {SERVER})):
        problems.append(f"MCP servers other than {SERVER}: {', '.join(others)}")
    tools = [str(t) for t in init["tools"] if t not in builtin and not str(t).startswith(f"mcp__{SERVER}__")]
    if tools:
        problems.append(f"tools besides Skill and the fake server's: {', '.join(tools)}")
    if problems:
        raise IsolationError("Claude Code session not isolated: " + "; ".join(problems))


def copy_skills(workdir: Path, root: Path = SKILLS_ROOT, *, preview: bool = False) -> list[str]:
    """Copy every skill folder of `root` into workdir/.claude/skills/, as a server serves them: `PREVIEW_SKILL` only
    with `preview`, with the files it takes from quant-lab; their names."""
    target = workdir / ".claude" / "skills"
    target.mkdir(parents=True, exist_ok=True)
    names = []
    for folder in sorted(root.iterdir()):
        if folder.is_dir() and (folder / "SKILL.md").is_file() and (preview or folder.name != PREVIEW_SKILL):
            shutil.copytree(folder, target / folder.name, ignore=shutil.ignore_patterns("__pycache__"))
            names.append(folder.name)
            if folder.name == PREVIEW_SKILL:
                for name, content in packaged_skills(root)[folder.name].files.items():
                    (target / folder.name / name).write_bytes(content)
    return names


def write_mcp_config(workdir: Path, scenario: Scenario, *, skills: bool) -> Path:
    path = workdir / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {SERVER: {
        "type": "stdio", "command": sys.executable,
        "args": [str(FAKE_SERVER), "--scenario", scenario.name, "--skills", "on" if skills else "off"]}}}, indent=2))
    return path


def command(question: str, *, model: str, mcp_config: Path, max_turns: int, max_budget_usd: float | None = None,
            claude: str = "claude", effort: str | None = None, preview: bool = False) -> list[str]:
    cmd = [claude, "-p", question, "--model", model, "--output-format", "stream-json", "--verbose",
           "--strict-mcp-config", "--mcp-config", str(mcp_config), "--setting-sources", "project",
           "--tools", SKILL_TOOL, "--allowedTools", f"mcp__{SERVER} {SKILL_TOOL}",
           "--settings", json.dumps(ISOLATION_SETTINGS), "--no-session-persistence", "--max-turns", str(max_turns)]
    if preview:  # test-an-idea has files beside its SKILL.md: the model may read the skills' folder, nothing else
        cmd[cmd.index("--tools") + 1] = f"{SKILL_TOOL},{READ_TOOL}"
        cmd[cmd.index("--allowedTools") + 1] += f" {READ_TOOL}(./.claude/skills/**)"
    if max_budget_usd is not None:
        cmd += ["--max-budget-usd", f"{max_budget_usd:g}"]
    if effort is not None:
        cmd += ["--effort", effort]
    return cmd


def _execute(cmd: list[str], *, cwd: Path, env: dict, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, check=False)


def _converse(cmd: list[str], *, cwd: Path, env: dict, timeout: float, first: str,
              reply: Callable[[list[str]], str | None], most: int) -> subprocess.CompletedProcess:
    """Hold a conversation in one CLI process: `first`, then what `reply` says to the stream so far after each result,
    `most` messages at most. Its stdout, with a `SAID` line where each message was sent."""
    cmd = [part for i, part in enumerate(cmd) if i != cmd.index("-p") + 1]  # the question goes through stdin
    cmd += ["--input-format", "stream-json"]
    lines: list[str] = []
    with tempfile.TemporaryFile("w+", encoding="utf-8") as errors:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                text=True, encoding="utf-8")
        late = threading.Event()
        clock = threading.Timer(timeout, lambda: (late.set(), proc.kill()))
        clock.start()

        def say(text: str) -> None:
            lines.append(json.dumps({"type": SAID, "text": text}))
            proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
            proc.stdin.flush()

        try:
            said = 1
            say(first)
            for line in proc.stdout:
                lines.append(line)
                if not line.startswith("{") or json.loads(line).get("type") != "result":
                    continue
                failed = json.loads(line).get("is_error")
                text = None if failed or said >= most else reply(lines)
                if text is None:
                    proc.stdin.close()
                    break
                said += 1
                say(text)
            lines += list(proc.stdout)
        except BrokenPipeError:  # the CLI is gone: its exit code and its stream say why
            lines += list(proc.stdout)
        finally:
            clock.cancel()
            if proc.poll() is None and not proc.stdin.closed:
                proc.kill()
            proc.wait()
            proc.stdout.close()
        if late.is_set():
            raise subprocess.TimeoutExpired(cmd[0], timeout)
        errors.seek(0)
        return subprocess.CompletedProcess(cmd, proc.returncode, "\n".join(line.rstrip("\n") for line in lines),
                                           errors.read())


def run_claude(scenario: Scenario, *, model: str, arm: Arm, run: int, workdir: Path, claude: str = "claude",
               timeout: float = TIMEOUT_S, max_turns_margin: int = MAX_TURNS_MARGIN, max_turns: int | None = None,
               max_budget_usd: float | None = None, allow_api_key: bool = False, effort: str | None = None,
               execute: Execute = _execute, converse: Callable[..., subprocess.CompletedProcess] = _converse,
               ) -> RunResult:
    """One run of `scenario` in `arm` through `claude -p` in `workdir`. Raises IsolationError when the session
    saw more than the copied skills and the fake server; `execute` stands in for the CLI in tests.
    `--max-turns` is `max_turns` when given, else the round limit + `max_turns_margin`."""
    talks = scenario.person is not None
    limit = max_rounds(scenario) * scenario.most_turns
    with_skills = arm == "with"
    preview = with_skills and scenario.with_preview
    turns = max_turns if max_turns is not None else limit + max_turns_margin

    def result(verdict: Verdict, *, error: str | None = None, parsed: ParsedStream | None = None,
               answer: str = "") -> RunResult:
        parsed = parsed or ParsedStream()
        init = parsed.init or {}
        return RunResult(scenario=scenario.name, runner=RUNNER, model=model, arm=arm, run=run, verdict=verdict,
                         rounds=parsed.skill_rounds + min(parsed.data_rounds, limit), calls=parsed.calls,
                         skills_loaded=parsed.skills_loaded, error=error, answer=answer,
                         skill_rounds=parsed.skill_rounds, skill_digest=skill_digest(scenario.skill),
                         claude_code_version=init.get("claude_code_version"), resolved_model=init.get("model"),
                         api_key_source=init.get("apiKeySource"), effort=effort, cost_usd=parsed.cost_usd,
                         num_turns=parsed.num_turns, input_tokens=parsed.input_tokens,
                         cache_write_tokens=parsed.cache_write_tokens, cache_read_tokens=parsed.cache_read_tokens,
                         output_tokens=parsed.output_tokens)

    def failed(error: str, parsed: ParsedStream | None = None) -> RunResult:
        return result(Verdict(False, f"error: {error}"), error=error, parsed=parsed)

    def out_of_rounds(parsed: ParsedStream, why: str) -> RunResult:
        parsed.call_rounds = [c for c in parsed.call_rounds if parsed.data_round.get(c[4], 0) <= limit]
        return result(Verdict(False, f"out of rounds: {why}"), parsed=parsed)

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(workdir / ".claude", ignore_errors=True)  # skills of an earlier run in this workdir
    copied = copy_skills(workdir, preview=preview) if with_skills else []
    mcp_config = write_mcp_config(workdir, scenario, skills=with_skills)
    cmd = command(scenario.question, model=model, mcp_config=mcp_config, max_turns=turns,
                  max_budget_usd=max_budget_usd, claude=claude, effort=effort, preview=preview)
    env = child_env(os.environ, allow_api_key=allow_api_key)
    try:
        if talks:
            proc = converse(cmd, cwd=workdir, env=env, timeout=timeout * scenario.most_turns, first=scenario.question,
                            reply=lambda lines: scenario.person(parse_stream(lines, transcript=True).calls),
                            most=scenario.most_turns)
        else:
            proc = execute(cmd, cwd=workdir, env=env, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return failed(f"{type(exc).__name__}: {exc}")
    parsed = parse_stream((proc.stdout or "").splitlines(), transcript=talks)
    if parsed.init is not None:
        check_isolation(parsed.init, skills=copied, builtin=(SKILL_TOOL, READ_TOOL) if preview else (SKILL_TOOL,))
    stopped = parsed.subtype == MAX_TURNS_SUBTYPE
    if proc.returncode != 0 and not stopped:
        detail = parsed.error if parsed.error and parsed.init is not None else (proc.stderr or "").strip()[-500:]
        return failed(f"claude exit {proc.returncode}: {detail}", parsed)
    if parsed.init is None:
        return failed(parsed.error if parsed.error and parsed.error.startswith("stream: ") else "no init event")
    status = {s.get("name"): s.get("status") for s in parsed.init["mcp_servers"] if isinstance(s, dict)}
    if status.get(SERVER) != "connected":
        return failed(f"fake server not connected (status {status.get(SERVER)!r})", parsed)
    if stopped and max_turns is None and parsed.data_rounds < limit:
        return failed(f"max-turns cap hit inside the round limit (--max-turns {turns}: {parsed.data_rounds} data "
                      f"rounds of {limit}, {parsed.skill_rounds} skill rounds): raise --max-turns-margin", parsed)
    if stopped:
        return out_of_rounds(parsed, f"claude stopped at --max-turns {turns} ({parsed.data_rounds} data rounds, "
                                     f"{parsed.skill_rounds} skill rounds, limit {limit})")
    if parsed.error:
        return failed(parsed.error, parsed)
    if parsed.data_rounds > limit:
        return out_of_rounds(parsed, f"{parsed.data_rounds} data rounds ({parsed.skill_rounds} skill rounds "
                                     f"besides), limit {limit}")
    return result(scenario.check(parsed.calls, parsed.answer), parsed=parsed, answer=parsed.answer)
