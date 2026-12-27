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


def served_skills() -> list[str]:
    """The skills the with arm of the recipe bench copies: all but the one that has its own bench."""
    return sorted(set(packaged_skills()) - {claude_runner.PREVIEW_SKILL})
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
    copied = served_skills()
    cli = FakeCli(stream_with(copied))
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="with", run=2, workdir=tmp_path, execute=cli)
    (seen,) = cli.seen
    assert seen["skills"] == copied
    assert {*copied, claude_runner.PREVIEW_SKILL} == {p.parent.name for p in SKILLS_ROOT.glob("*/SKILL.md")}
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
    monkeypatch.setattr(claude_runner, "max_rounds", lambda scenario: 1)  # 2 data rounds (+ 1 skill round)
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path,
                                      execute=FakeCli(stream_with([])))
    assert result.rounds == 2 and result.answer == "" and result.error is None
    assert not result.verdict.passed and "out of rounds" in result.verdict.why
    assert [c[0] for c in result.calls] == ["companies_fundamentals", "companies_fundamentals"]  # data round 1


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


# --- fix wave: turn cap, parent env, init lists, skill rounds, metadata ------------------------------------

def stream_ending(subtype: str, skills: list[str] | None = None) -> str:
    """The fixture's stream (init skills `skills`) with its final result event turned into `subtype`."""
    lines = stream_with(skills or []).splitlines()
    last = json.loads(lines[-1]) | {"subtype": subtype, "is_error": True, "result": None}
    return "\n".join([*lines[:-1], json.dumps(last)]) + "\n"


def test_run_claude_caps_turns_and_budget(tmp_path):
    limit = claude_runner.max_rounds(CAPEX)
    cli = FakeCli(stream_with([]))
    claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli)
    claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli,
                             max_turns_margin=2, max_budget_usd=0.5)
    claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli, max_turns=3)
    default, margin, fixed = (seen["cmd"] for seen in cli.seen)
    assert flag(default, "--max-turns") == str(limit + claude_runner.MAX_TURNS_MARGIN)
    assert "--max-budget-usd" not in default
    assert flag(margin, "--max-turns") == str(limit + 2) and flag(margin, "--max-budget-usd") == "0.5"
    assert flag(fixed, "--max-turns") == "3"


@pytest.mark.parametrize("returncode", [0, 1])
def test_a_max_turns_stop_at_the_round_limit_is_a_scored_out_of_rounds_failure(tmp_path, monkeypatch, returncode):
    monkeypatch.setattr(claude_runner, "max_rounds", lambda scenario: 2)  # the fixture's 2 data rounds
    cli = FakeCli(stream_ending("error_max_turns", sorted(served_skills())), returncode=returncode)
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="with", run=0, workdir=tmp_path, execute=cli)
    assert result.error is None and result.answer == "" and not result.verdict.passed
    assert "out of rounds" in result.verdict.why and "--max-turns" in result.verdict.why
    assert result.skills_loaded == ["company-figures"] and len(result.calls) == 3


def test_a_max_turns_stop_inside_the_round_limit_is_not_scored(tmp_path):
    """2 data rounds against capex's 8: the cap, not the round rule, stopped it (skill loads cost turns)."""
    cli = FakeCli(stream_ending("error_max_turns", sorted(served_skills())))
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="with", run=0, workdir=tmp_path, execute=cli)
    assert result.error and "max-turns cap hit inside the round limit" in result.error
    assert "--max-turns-margin" in result.error and not result.verdict.passed


def test_an_explicit_max_turns_stop_is_scored_inside_the_round_limit(tmp_path):
    """The trigger eval's cap: only the skill loaded matters, the run is scored."""
    cli = FakeCli(stream_ending("error_max_turns", sorted(served_skills())))
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="with", run=0, workdir=tmp_path, execute=cli,
                                      max_turns=4)
    assert result.error is None and "out of rounds" in result.verdict.why
    assert result.skills_loaded == ["company-figures"]


def test_the_default_margin_covers_three_skill_loads():
    # Claude Code turns: 2 per skill load (the Skill call, the injected text), 1 for the final answer
    assert claude_runner.MAX_TURNS_MARGIN >= 3 * 2 + 1


def test_a_budget_stop_is_not_scored(tmp_path):
    cli = FakeCli(stream_ending("error_max_budget_usd"), returncode=1)
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli)
    assert result.error and "error_max_budget_usd" in result.error


def test_isolation_is_checked_even_when_the_cli_exits_non_zero(tmp_path):
    cli = FakeCli(stream_with(["deep-research"]), returncode=1, stderr="boom")
    with pytest.raises(claude_runner.IsolationError, match="deep-research"):
        claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli)


PARENT_ENV = {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SSE_PORT": "1234",
              "CLAUDE_PROJECT_DIR": "/somewhere", "CLAUDE_EFFORT": "high", "CLAUDE_PID": "42",
              "CLAUDE_OBSIDIAN_SESSION_CONTEXT": "notes", "ANTHROPIC_API_KEY": "<API_KEY>",
              "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "0", "MOF_KEEP_ME": "kept",
              "CLAUDE_CODE_OAUTH_TOKEN": "<TOKEN>", "CLAUDE_CONFIG_DIR": "/config"}


@pytest.mark.parametrize("allow_api_key", [False, True])
def test_run_claude_strips_the_parent_sessions_env(tmp_path, monkeypatch, allow_api_key):
    for key, value in PARENT_ENV.items():
        monkeypatch.setenv(key, value)
    cli = FakeCli(stream_with([]))
    claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli,
                             allow_api_key=allow_api_key)
    env = cli.seen[0]["env"]
    assert env["MOF_KEEP_ME"] == "kept"
    kept = {k: v for k, v in env.items() if k.startswith("CLAUDE")}
    assert kept == {**claude_runner.ISOLATION_ENV, "CLAUDE_CODE_OAUTH_TOKEN": "<TOKEN>", "CLAUDE_CONFIG_DIR": "/config"}
    assert ("ANTHROPIC_API_KEY" in env) is allow_api_key


def test_withheld_env_names_the_dropped_keys_only():
    names = claude_runner.withheld_env(PARENT_ENV)
    assert names == sorted(["ANTHROPIC_API_KEY", "CLAUDECODE", "CLAUDE_CODE_DISABLE_CLAUDE_MDS",
                            "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_EFFORT",
                            "CLAUDE_OBSIDIAN_SESSION_CONTEXT", "CLAUDE_PID", "CLAUDE_PROJECT_DIR"])
    assert "ANTHROPIC_API_KEY" not in claude_runner.withheld_env(PARENT_ENV, allow_api_key=True)


@pytest.mark.parametrize("changes", [{"tools": None}, {"tools": "Skill"}, {"mcp_servers": None},
                                     {"mcp_servers": {"name": "myopenfund"}}])
def test_isolation_refuses_an_init_whose_tools_or_servers_are_not_lists(changes):
    init = {k: v for k, v in init_event(**changes).items() if v is not None}
    with pytest.raises(claude_runner.IsolationError, match="isolation cannot be checked"):
        claude_runner.check_isolation(init, skills={"company-figures", "point-in-time"})


def test_skill_only_rounds_do_not_count_toward_the_round_limit(tmp_path, monkeypatch):
    parsed = claude_runner.parse_stream(FIXTURE.read_text().splitlines())
    assert parsed.rounds == 3 and parsed.skill_rounds == 1  # msg_1 only loads company-figures
    monkeypatch.setattr(claude_runner, "max_rounds", lambda scenario: 2)  # 2 data rounds: within the limit
    within = claude_runner.run_claude(CAPEX, model="haiku", arm="with", run=0, workdir=tmp_path,
                                      execute=FakeCli(stream_with(sorted(served_skills()))))
    assert within.rounds == 3 and within.skill_rounds == 1 and within.answer
    assert "out of rounds" not in within.verdict.why
    monkeypatch.setattr(claude_runner, "max_rounds", lambda scenario: 1)
    cut = claude_runner.run_claude(CAPEX, model="haiku", arm="with", run=0, workdir=tmp_path,
                                   execute=FakeCli(stream_with(sorted(served_skills()))))
    assert "out of rounds" in cut.verdict.why and cut.rounds == 2 and cut.skill_rounds == 1
    assert [c[0] for c in cut.calls] == ["companies_fundamentals", "companies_fundamentals"]  # data round 1


def test_run_claude_records_the_session_metadata(tmp_path):
    import hashlib

    result = claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path,
                                      execute=FakeCli(stream_with([])))
    assert result.claude_code_version == "2.1.332" and result.resolved_model == "claude-haiku-model"
    assert result.api_key_source == "none"
    assert result.skill_digest == hashlib.sha256((SKILLS_ROOT / "company-figures" / "SKILL.md").read_bytes()).hexdigest()


def test_fake_server_cleans_up_its_temp_dir_on_sigterm(tmp_path):
    import os
    import signal
    import time

    script = Path(claude_runner.__file__).with_name("fake_server.py")
    proc = subprocess.Popen([sys.executable, str(script), "--scenario", "capex", "--skills", "off"],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={**os.environ, "TMPDIR": str(tmp_path)})
    try:
        deadline = time.monotonic() + 60
        while not list(tmp_path.glob("myopenfund-*/cache")) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert list(tmp_path.glob("myopenfund-*")), "the fake server made no temp dir"
        time.sleep(3)  # let it reach server.run (its stdin reader thread must not hold the exit)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 0
    finally:
        proc.kill()
    assert not list(tmp_path.glob("myopenfund-*"))


USAGE = {"input_tokens": 120, "cache_creation_input_tokens": 3000, "cache_read_input_tokens": 9000,
         "output_tokens": 450}


def stream_with_usage(**result_changes) -> str:
    lines = stream_with([]).splitlines()
    last = json.loads(lines[-1]) | result_changes
    return "\n".join([*lines[:-1], json.dumps(last)]) + "\n"


def test_parse_stream_reads_cost_turns_and_token_classes_apart():
    parsed = claude_runner.parse_stream(stream_with_usage(usage=USAGE, total_cost_usd=0.0123).splitlines())
    assert parsed.cost_usd == 0.0123 and parsed.num_turns == 5
    assert (parsed.input_tokens, parsed.cache_write_tokens, parsed.cache_read_tokens, parsed.output_tokens) == (
        120, 3000, 9000, 450)


def test_parse_stream_without_usage_leaves_tokens_unknown():
    parsed = claude_runner.parse_stream(FIXTURE.read_text().splitlines())
    assert parsed.output_tokens is None and parsed.cost_usd == 0.004


def test_run_claude_passes_and_records_effort_and_cost(tmp_path):
    cli = FakeCli(stream_with_usage(usage=USAGE))
    claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli)
    result = claude_runner.run_claude(CAPEX, model="haiku", arm="without", run=0, workdir=tmp_path, execute=cli,
                                      effort="low")
    default, low = (seen["cmd"] for seen in cli.seen)
    assert "--effort" not in default and flag(low, "--effort") == "low"
    assert result.effort == "low" and result.output_tokens == 450 and result.cost_usd == 0.004
    assert result.num_turns == 5 and result.cache_read_tokens == 9000
