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
        --no-session-persistence                                     (cwd = workdir, env + ISOLATION_ENV)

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
- `--tools Skill`: the only built-in tool is `Skill` (no Bash, Read, Web or Agent tool to answer outside the
  server); `--allowedTools "mcp__myopenfund Skill"` lets them run without a permission prompt (`-p` denies an
  unapproved tool).
- `--no-session-persistence`: nothing written to the session history.
The lists above are what 2.1.332 ships; another release may bring others. So the runner does not trust the
flags: it reads the stream's `init` event and raises `IsolationError` (the run is not scored) when any skill
outside the copied set, any plugin, any MCP server other than the fake one, or any tool other than `Skill` and
the fake server's tools is visible, or when a copied skill is not listed (a with arm must see its skills). Built-in slash commands (`clear`, `compact`...) are not skills and are not
checked; the model cannot invoke them.

Mapping the stream to a `RunResult` (the same fields `harness.run_ollama` fills):
- `rounds`: assistant messages (by message id: one message comes as several events) holding at least one
  tool call, `Skill` included, as the Ollama harness counts `load_skill`; not the stream's `num_turns`, which
  counts the skill's injected text as a turn. Claude Code 2.1.332 has no documented turn limit for `-p`, so
  the round limit (`harness.max_rounds`) is applied after the fact: a run with more tool rounds fails "out of
  rounds" with no answer and keeps the calls of its first `limit` rounds, as an Ollama run cut at the limit.
- `calls`: each `mcp__myopenfund__<tool>` call as (tool, arguments, structured content when the result has it
  or the result text, the result text when it is an error or None), in order.
- `skills_loaded`: each skill name passed to the `Skill` tool that the tool answered without error.
- `answer`: the final `result` event's text.
- a CLI that cannot start, exits non-zero, times out (`TIMEOUT_S`), prints no `init` or no successful `result`
  event, or whose fake server did not connect: `error` set, failed verdict, empty answer.

Runs are not seeded: Claude Code exposes no sampling seed, each run is an independent draw; `run` is recorded.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from harness import Arm, RunResult, max_rounds  # sibling module: pytest puts this directory on sys.path
from scenarios import Call, Scenario, Verdict

from myopenfund_mcp.skills import SKILLS_ROOT

RUNNER = "claude"
MODELS = ("haiku", "sonnet", "opus")  # Claude Code model aliases
SERVER = "myopenfund"  # the fake server's name in .mcp.json: its tools are mcp__myopenfund__<tool>
SKILL_TOOL = "Skill"
TIMEOUT_S = 900  # a recipe takes up to 16 tool rounds; a hung CLI must not hold the bench
FAKE_SERVER = Path(__file__).resolve().with_name("fake_server.py")

#: Built-in plugins of Claude Code 2.1.332 (each brings skills or hooks): turned off.
BUILTIN_PLUGINS = ("cc-plugin-agents-md", "cc-plugin-telemetry", "cc-plugin-privacy",
                   "cc-plugin-plugin-authoring", "cc-plugin-easel")
#: Bundled skills of 2.1.332 that `disableBundledSkills` leaves listed: turned off one by one.
KILL_SWITCH_SURVIVORS = ("design", "doctor")
ISOLATION_SETTINGS = {
    "disableBundledSkills": True,
    "skillOverrides": {name: "off" for name in KILL_SWITCH_SURVIVORS},
    "enabledPlugins": {f"{name}@builtin": False for name in BUILTIN_PLUGINS},
    "autoMemoryEnabled": False,
}
ISOLATION_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}

#: Runs the CLI: (cmd, cwd=, env=, timeout=) -> CompletedProcess with text stdout and stderr.
Execute = Callable[..., subprocess.CompletedProcess]


class IsolationError(RuntimeError):
    """The Claude Code session saw something besides the copied skills and the fake server: not scored."""


@dataclass
class ParsedStream:
    init: dict | None = None
    rounds: int = 0
    call_rounds: list[tuple[str, dict, object, str | None, int]] = field(default_factory=list)  # Call + round
    skills_loaded: list[str] = field(default_factory=list)
    answer: str = ""
    error: str | None = None

    @property
    def calls(self) -> list[Call]:
        return [(tool, args, content, error) for tool, args, content, error, _round in self.call_rounds]


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def parse_stream(lines: Iterable[str]) -> ParsedStream:
    """Read Claude Code's stream-json output (one JSON event per line)."""
    parsed = ParsedStream()
    prefix = f"mcp__{SERVER}__"
    pending: dict[str, tuple[str, dict, int]] = {}  # tool_use id -> (name, input, round)
    tool_rounds: dict[str, int] = {}  # assistant message id -> its round number
    done: list[tuple[str, tuple[str, dict, int], dict, dict | None]] = []  # results in stream order
    result: dict | None = None
    try:
        for line in lines:
            if not line.strip():
                continue
            event = json.loads(line)
            kind = event.get("type")
            if kind == "system" and event.get("subtype") == "init":
                parsed.init = event
            elif kind == "assistant":
                message = event.get("message") or {}
                for block in message.get("content") or []:
                    if block.get("type") != "tool_use":
                        continue
                    mid = message.get("id") or block["id"]
                    if mid not in tool_rounds:
                        tool_rounds[mid] = len(tool_rounds) + 1
                    pending[block["id"]] = (block["name"], block.get("input") or {}, tool_rounds[mid])
            elif kind == "user":
                content = (event.get("message") or {}).get("content")
                for block in content if isinstance(content, list) else []:
                    if block.get("type") == "tool_result" and block.get("tool_use_id") in pending:
                        meta = event.get("tool_use_result")
                        done.append((block["tool_use_id"], pending.pop(block["tool_use_id"]), block,
                                     meta if isinstance(meta, dict) else None))
            elif kind == "result":
                result = event
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        parsed.error = f"stream: {type(exc).__name__}: {exc}"
        return parsed
    parsed.rounds = len(tool_rounds)
    for _id, (name, args, round_no), block, meta in done:
        text = _result_text(block.get("content"))
        failed = bool(block.get("is_error"))
        if name == SKILL_TOOL:
            if not failed and isinstance(args.get("skill"), str):
                parsed.skills_loaded.append(args["skill"])
        elif name.startswith(prefix):
            structured = (meta or {}).get("structuredContent")
            content = structured if structured is not None and not failed else text
            parsed.call_rounds.append((name.removeprefix(prefix), args, content, text if failed else None, round_no))
    for name, args, round_no in pending.values():  # a call the stream never answered
        if name.startswith(prefix):
            parsed.call_rounds.append((name.removeprefix(prefix), args, None, "no tool result", round_no))
    if result is None:
        parsed.error = "no result event"
    elif result.get("subtype") != "success" or result.get("is_error"):
        parsed.error = f"claude result {result.get('subtype')!r}: {result.get('result') or ''}".strip()
    else:
        parsed.answer = result.get("result") or ""
    return parsed


def check_isolation(init: dict, *, skills: Iterable[str]) -> None:
    """Raise IsolationError unless the session sees exactly `skills`, no plugin, the fake server and its tools."""
    if not isinstance(init.get("skills"), list) or not isinstance(init.get("plugins"), list):
        raise IsolationError("the init event lists no skills or plugins: isolation cannot be checked")
    problems = []
    if foreign := sorted(set(init["skills"]) - set(skills)):
        problems.append(f"skills outside the copied set: {', '.join(foreign)}")
    if missing := sorted(set(skills) - set(init["skills"])):  # a with arm that cannot see its skills
        problems.append(f"copied skills not visible: {', '.join(missing)}")
    if plugins := [p.get("source") or p.get("name") if isinstance(p, dict) else str(p) for p in init["plugins"]]:
        problems.append(f"plugins: {', '.join(map(str, plugins))}")
    servers = {s.get("name") if isinstance(s, dict) else str(s) for s in init.get("mcp_servers") or []}
    if others := sorted(map(str, servers - {SERVER})):
        problems.append(f"MCP servers other than {SERVER}: {', '.join(others)}")
    tools = [t for t in init.get("tools") or [] if t != SKILL_TOOL and not t.startswith(f"mcp__{SERVER}__")]
    if tools:
        problems.append(f"tools besides Skill and the fake server's: {', '.join(tools)}")
    if problems:
        raise IsolationError("Claude Code session not isolated: " + "; ".join(problems))


def copy_skills(workdir: Path, root: Path = SKILLS_ROOT) -> list[str]:
    """Copy every skill folder of `root` into workdir/.claude/skills/; their names."""
    target = workdir / ".claude" / "skills"
    target.mkdir(parents=True, exist_ok=True)
    names = []
    for folder in sorted(root.iterdir()):
        if folder.is_dir() and (folder / "SKILL.md").is_file():
            shutil.copytree(folder, target / folder.name, ignore=shutil.ignore_patterns("__pycache__"))
            names.append(folder.name)
    return names


def write_mcp_config(workdir: Path, scenario: Scenario, *, skills: bool) -> Path:
    path = workdir / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {SERVER: {
        "type": "stdio", "command": sys.executable,
        "args": [str(FAKE_SERVER), "--scenario", scenario.name, "--skills", "on" if skills else "off"]}}}, indent=2))
    return path


def command(question: str, *, model: str, mcp_config: Path, claude: str = "claude") -> list[str]:
    return [claude, "-p", question, "--model", model, "--output-format", "stream-json", "--verbose",
            "--strict-mcp-config", "--mcp-config", str(mcp_config), "--setting-sources", "project",
            "--tools", SKILL_TOOL, "--allowedTools", f"mcp__{SERVER} {SKILL_TOOL}",
            "--settings", json.dumps(ISOLATION_SETTINGS), "--no-session-persistence"]


def _execute(cmd: list[str], *, cwd: Path, env: dict, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, check=False)


def run_claude(scenario: Scenario, *, model: str, arm: Arm, run: int, workdir: Path, claude: str = "claude",
               timeout: float = TIMEOUT_S, execute: Execute = _execute) -> RunResult:
    """One run of `scenario` in `arm` through `claude -p` in `workdir`. Raises IsolationError when the session
    saw more than the copied skills and the fake server; `execute` stands in for the CLI in tests."""
    limit = max_rounds(scenario)
    with_skills = arm == "with"

    def result(verdict: Verdict, *, error: str | None = None, parsed: ParsedStream | None = None,
               answer: str = "") -> RunResult:
        parsed = parsed or ParsedStream()
        return RunResult(scenario=scenario.name, runner=RUNNER, model=model, arm=arm, run=run, verdict=verdict,
                         rounds=min(parsed.rounds, limit), calls=parsed.calls, skills_loaded=parsed.skills_loaded,
                         error=error, answer=answer)

    def failed(error: str, parsed: ParsedStream | None = None) -> RunResult:
        return result(Verdict(False, f"error: {error}"), error=error, parsed=parsed)

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(workdir / ".claude", ignore_errors=True)  # skills of an earlier run in this workdir
    copied = copy_skills(workdir) if with_skills else []
    mcp_config = write_mcp_config(workdir, scenario, skills=with_skills)
    cmd = command(scenario.question, model=model, mcp_config=mcp_config, claude=claude)
    try:
        proc = execute(cmd, cwd=workdir, env={**os.environ, **ISOLATION_ENV}, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return failed(f"{type(exc).__name__}: {exc}")
    if proc.returncode != 0:
        return failed(f"claude exit {proc.returncode}: {(proc.stderr or '').strip()[-500:]}")
    parsed = parse_stream((proc.stdout or "").splitlines())
    if parsed.init is None:
        return failed(parsed.error if parsed.error and parsed.error.startswith("stream: ") else "no init event")
    check_isolation(parsed.init, skills=copied)
    status = {s.get("name"): s.get("status") for s in parsed.init.get("mcp_servers") or [] if isinstance(s, dict)}
    if status.get(SERVER) != "connected":
        return failed(f"fake server not connected (status {status.get(SERVER)!r})", parsed)
    if parsed.error:
        return failed(parsed.error, parsed)
    if parsed.rounds > limit:
        parsed.call_rounds = [c for c in parsed.call_rounds if c[4] <= limit]
        return result(Verdict(False, f"out of rounds: {parsed.rounds} tool rounds, limit {limit}"), parsed=parsed)
    return result(scenario.check(parsed.calls, parsed.answer), parsed=parsed, answer=parsed.answer)
