"""The Claude Code runner (`claude_runner.run_claude`) and its stdio fake server, offline: no `claude` binary.

The stream parser reads a hand-written stream-json fixture shaped like Claude Code 2.1.332's output; the
runner is driven with a stand-in for the CLI process; only `fake_server.py` is really spawned.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import claude_runner  # sibling module: pytest puts this directory on sys.path
import pytest
from fastmcp import Client
from fastmcp.client.transports import PythonStdioTransport
from fastmcp.skills import SkillsClientExtension
from scenarios import SCENARIOS

from myopenfund_mcp.skills import SKILLS_ROOT, packaged_skills

FIXTURE = Path(__file__).parent / "fixtures" / "claude_stream.jsonl"
CAPEX = SCENARIOS["capex"]
ROWS = {"as_of": "2026-01-01T00:00:00+00:00", "returned": 1, "total": 1, "next_cursor": None,
        "rows": [{"cik": "0000789019", "name": "MICROSOFT CORP", "period_end": "2024-06-30", "frequency": "annual",
                  "key": "capex", "value": 44477000000, "unit": "USD", "filing_ref": "0000789019-24-000001"}]}
ERROR = "[unknown_concept] unknown ['capital_expenditure']; valid: capex, cash, cfo"


def events() -> list[dict]:
    return [json.loads(line) for line in FIXTURE.read_text().splitlines()]


def init_event(**changes) -> dict:
    return {**events()[0], **changes}


def test_parse_stream_json_extracts_calls_skills_and_answer():
    parsed = claude_runner.parse_stream(FIXTURE.read_text().splitlines())
    assert parsed.init["skills"] == ["company-figures", "point-in-time"]
    # three assistant messages carry tool calls (one split over two events); the final text one does not
    assert parsed.rounds == 3
    assert parsed.skills_loaded == ["company-figures"]
    assert parsed.calls == [
        ("companies_fundamentals", {"companies": ["MSFT"], "concepts": ["capex"], "frequency": "annual"}, ROWS, None),
        ("companies_fundamentals", {"companies": ["MSFT"], "concepts": ["capital_expenditure"],
                                    "frequency": "annual"}, ERROR, ERROR),
        ("companies_resolve", {"query": "Alphabet"},
         json.dumps({"query": "Alphabet", "candidates": [{"cik": "0001652044", "name": "Alphabet Inc.",
                                                          "ticker": "GOOGL"}]}), None),
    ]
    assert [c[4] for c in parsed.call_rounds] == [2, 2, 3]
    assert parsed.answer == "Microsoft's FY2024 capital expenditures were $44.5 billion."
    assert parsed.error is None


def test_parse_stream_reports_a_failed_or_missing_result():
    lines = FIXTURE.read_text().splitlines()
    failed = json.loads(lines[-1]) | {"subtype": "error_max_turns", "is_error": True, "result": None}
    parsed = claude_runner.parse_stream([*lines[:-1], json.dumps(failed)])
    assert parsed.answer == "" and "error_max_turns" in parsed.error
    truncated = claude_runner.parse_stream(lines[:-1])
    assert truncated.answer == "" and "no result event" in truncated.error
    assert claude_runner.parse_stream(["not json", *lines]).error.startswith("stream: ")


def test_isolation_accepts_the_copied_skills_and_the_fake_server():
    claude_runner.check_isolation(init_event(), skills={"company-figures", "point-in-time"})
    claude_runner.check_isolation(init_event(skills=[], slash_commands=["clear"]), skills=set())


@pytest.mark.parametrize(("changes", "named"), [
    ({"skills": ["company-figures", "point-in-time", "deep-research"]}, "deep-research"),
    ({"plugins": [{"name": "cc-plugin-easel", "path": "builtin", "source": "cc-plugin-easel@builtin"}]},
     "cc-plugin-easel@builtin"),
    ({"mcp_servers": [{"name": "myopenfund", "status": "connected"}, {"name": "other", "status": "connected"}]},
     "other"),
    ({"tools": ["Skill", "Bash", "mcp__myopenfund__server_info"]}, "Bash"),
    ({"tools": ["Skill", "mcp__other__search"]}, "mcp__other__search"),
    ({"skills": ["company-figures"]}, "copied skills not visible: point-in-time"),
    ({"skills": []}, "copied skills not visible: company-figures, point-in-time"),
])
def test_isolation_refuses_foreign_skills(changes, named):
    with pytest.raises(claude_runner.IsolationError, match=named):
        claude_runner.check_isolation(init_event(**changes), skills={"company-figures", "point-in-time"})


def test_isolation_refuses_any_skill_in_the_without_arm_and_an_init_without_the_lists():
    with pytest.raises(claude_runner.IsolationError, match="company-figures"):
        claude_runner.check_isolation(init_event(), skills=set())
    bare = {k: v for k, v in init_event().items() if k not in ("skills", "plugins")}
    with pytest.raises(claude_runner.IsolationError, match="skills"):
        claude_runner.check_isolation(bare, skills={"company-figures", "point-in-time"})


class FakeCli:
    """Stands in for the `claude` process: records each invocation, answers with a stream (or raises)."""

    def __init__(self, stream: str = "", returncode: int = 0, stderr: str = "", raises: Exception | None = None):
        self.stream, self.returncode, self.stderr, self.raises = stream, returncode, stderr, raises
        self.seen: list[dict] = []

    def __call__(self, cmd, *, cwd, env, timeout):
        workdir = Path(cwd)
        self.seen.append({"cmd": cmd, "cwd": workdir, "env": env, "timeout": timeout,
                          "mcp": json.loads((workdir / ".mcp.json").read_text()),
                          "skills": sorted(p.name for p in (workdir / ".claude" / "skills").iterdir())
                          if (workdir / ".claude" / "skills").is_dir() else []})
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(cmd, self.returncode, self.stream, self.stderr)


def stream_with(skills: list[str]) -> str:
    lines = FIXTURE.read_text().splitlines()
    return "\n".join([json.dumps(init_event(skills=skills)), *lines[1:]]) + "\n"


def flag(cmd: list[str], name: str) -> str:
    return cmd[cmd.index(name) + 1]


def test_run_claude_with_arm_copies_every_skill_and_launches_the_fake_server(tmp_path):
    copied = sorted(packaged_skills())
    cli = FakeCli(stream_with(copied))
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="with", run=2, workdir=tmp_path, execute=cli)
    (seen,) = cli.seen
    assert seen["skills"] == copied == sorted(p.parent.name for p in SKILLS_ROOT.glob("*/SKILL.md"))
    assert (tmp_path / ".claude" / "skills" / "company-figures" / "SKILL.md").read_bytes() == (
        SKILLS_ROOT / "company-figures" / "SKILL.md").read_bytes()
    server = seen["mcp"]["mcpServers"][claude_runner.SERVER]
    assert server["command"] == sys.executable
    assert server["args"] == [str(Path(claude_runner.__file__).with_name("fake_server.py").resolve()),
                              "--scenario", "capex", "--skills", "on"]
    assert Path(server["args"][0]).is_absolute() and Path(server["args"][0]).is_file()
    cmd = seen["cmd"]
    assert cmd[:3] == ["claude", "-p", CAPEX.question]
    assert flag(cmd, "--model") == "haiku" and flag(cmd, "--output-format") == "stream-json"
    assert "--verbose" in cmd and "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert flag(cmd, "--mcp-config") == str(tmp_path / ".mcp.json")
    assert flag(cmd, "--setting-sources") == "project" and flag(cmd, "--tools") == "Skill"
    assert flag(cmd, "--allowedTools") == f"mcp__{claude_runner.SERVER} Skill"
    settings = json.loads(flag(cmd, "--settings"))
    assert settings["disableBundledSkills"] is True
    assert all(v is False for v in settings["enabledPlugins"].values())
    assert seen["cwd"] == tmp_path and seen["env"]["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert result.runner == "claude" and result.model == "haiku" and result.arm == "with" and result.run == 2
    assert result.scenario == "capex" and result.error is None and result.rounds == 3
    assert result.skills_loaded == ["company-figures"] and len(result.calls) == 3
    assert result.answer == "Microsoft's FY2024 capital expenditures were $44.5 billion."
    assert result.verdict == CAPEX.check(result.calls, result.answer)


def test_run_claude_without_arm_copies_nothing_and_turns_server_skills_off(tmp_path):
    (tmp_path / ".claude" / "skills" / "stale").mkdir(parents=True)  # left over from an earlier run
    cli = FakeCli(stream_with([]))
    result = claude_runner.run_claude(CAPEX, model="sonnet", arm="without", run=0, workdir=tmp_path, execute=cli)
    (seen,) = cli.seen
    assert seen["skills"] == []
    assert seen["mcp"]["mcpServers"][claude_runner.SERVER]["args"][-2:] == ["--skills", "off"]
    assert result.error is None and result.arm == "without"


def test_run_claude_refuses_to_score_a_run_that_saw_foreign_skills(tmp_path):
    cli = FakeCli(stream_with(["company-figures", "deep-research"]))
    with pytest.raises(claude_runner.IsolationError, match="deep-research"):
        claude_runner.run_claude(CAPEX, model="haiku", arm="with", run=0, workdir=tmp_path, execute=cli)


@pytest.mark.parametrize(("cli", "why"), [
    (FakeCli(raises=subprocess.TimeoutExpired(["claude"], 5)), "TimeoutExpired"),
    (FakeCli(raises=FileNotFoundError("claude")), "FileNotFoundError"),
    (FakeCli(returncode=1, stderr="boom"), "exit 1: boom"),
    (FakeCli(stream=""), "no init event"),
])
def test_run_claude_turns_a_cli_failure_into_a_failed_verdict(tmp_path, cli, why):
    result = claude_runner.run_claude(CAPEX, model="opus", arm="without", run=0, workdir=tmp_path, execute=cli)
    assert why in result.error and not result.verdict.passed and result.verdict.why.startswith("error: ")
    assert result.answer == ""


def test_run_claude_fails_a_run_past_the_round_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_runner, "max_rounds", lambda scenario: 2)
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path,
                                      execute=FakeCli(stream_with([])))
    assert result.rounds == 2 and result.answer == "" and result.error is None
    assert not result.verdict.passed and "out of rounds" in result.verdict.why
    assert [c[0] for c in result.calls] == ["companies_fundamentals", "companies_fundamentals"]  # rounds 1-2 only


def test_run_claude_says_when_the_fake_server_did_not_connect(tmp_path):
    lines = FIXTURE.read_text().splitlines()
    init = init_event(skills=[], mcp_servers=[{"name": claude_runner.SERVER, "status": "failed"}])
    cli = FakeCli("\n".join([json.dumps(init), *lines[1:]]))
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli)
    assert "not connected" in result.error and not result.verdict.passed


@pytest.mark.anyio
async def test_fake_server_lists_tools_over_stdio():
    script = Path(claude_runner.__file__).with_name("fake_server.py")
    transport = PythonStdioTransport(script, args=["--scenario", "capex", "--skills", "on"],
                                     python_cmd=sys.executable)
    async with Client(transport, extensions=[SkillsClientExtension()]) as client:
        tools = {t.name for t in await client.list_tools()}
        skills = {s.frontmatter.name for s in await client.list_skills()}
    assert {"companies_fundamentals", "companies_search_filings", "server_info"} <= tools
    assert "company-figures" in skills
