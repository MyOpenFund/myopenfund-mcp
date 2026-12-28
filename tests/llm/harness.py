"""The Ollama runner of the skill-vs-no-skill benches: one scenario, one arm, one sampled run -> a `RunResult`.

Both arms send the scenario's question with the server's own instructions as the system message (the server
leaves the skills sentence out when skills are off) and drive the model through the in-memory client
(`llm_smoke.run_session`) over `make_server`.

- with: the server serves its skills; the harness lists them through the Skills extension and offers the model
  one more tool, `load_skill(name)`, whose description is the catalogue (`name: description` per skill). The
  harness answers it with the skill's SKILL.md text (host-like progressive disclosure, spec §3 approach A): it
  never reaches the server and is not a recorded `Call`; each skill loaded is in `skills_loaded`.
- without: the server runs with skills off; no skill tool, no skill:// resources.

Sampling as the small-model test: temperature 0.7, seed 1000 + run, num_ctx 16384; MAX_ROUNDS tool rounds,
MAX_ROUNDS_RECIPE for a scenario whose skill is a recipe (`metadata.kind: recipe`). A round whose every call
is `load_skill` (in either arm: in the without arm the server answers it with an error) does not count toward
that limit, for at most MAX_SKILL_ROUNDS such rounds (then they count): the with arm loses no data round to
loading a skill. `RunResult.rounds` counts them, `skill_rounds` says how many. An Ollama or transport error
ends the run as a failed verdict carrying `error`, not an abort.
"""
from __future__ import annotations

import hashlib
import http.client
import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import anyio
import llm_smoke  # sibling module: pytest puts this directory on sys.path
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension
from scenarios import Call, Scenario, Verdict, close_server, make_server

from myopenfund_mcp.skills import packaged_skills

RUNNER = "ollama"
MAX_ROUNDS = 8
MAX_ROUNDS_RECIPE = 16  # a recipe produces a whole deliverable: more tool rounds than one figure question
# Sampling: the runs must be independent draws, not one deterministic run repeated.
SAMPLING_TEMPERATURE = 0.7  # a typical chat temperature: enough variance between runs, still usable
SEED_BASE = 1000  # run n uses seed SEED_BASE + n: different draws, reproducible on a re-run
# Context: ~5-6k tokens of tool definitions plus tool results exceed Ollama's default window, which
# would truncate the prompt silently. 16384 fits; on the Mac OLLAMA_CONTEXT_LENGTH can raise the default.
NUM_CTX = 16384
LOAD_SKILL = "load_skill"
MAX_SKILL_ROUNDS = 3  # skill-only rounds left out of the round limit (not in the spec: a guard on a loop)

#: What a flaky Ollama raises mid-run: HTTP errors and timeouts (OSError, URLError), malformed JSON or tool call.
RUN_ERRORS = (OSError, http.client.HTTPException, ValueError, KeyError, TypeError)

Arm = Literal["with", "without"]


@dataclass
class RunResult:
    scenario: str
    runner: str
    model: str
    arm: Literal["with", "without"]
    run: int
    verdict: Verdict
    rounds: int  # tool rounds the model took: skill rounds plus data rounds, these at most the round limit
    calls: list[Call]  # server tool calls only, in order; load_skill is never one
    skills_loaded: list[str]  # each load_skill answered with a skill, in order
    error: str | None  # a harness or transport error (Ollama unreachable...), not a failed check
    answer: str = ""  # the model's final answer as it said it ("" without one: error or out of rounds)
    wall_s: float | None = None  # wall time of the run in seconds, set by the bench (bench.run_bench)
    # Rounds whose every tool call loads a skill (`load_skill`, Claude Code's `Skill`): they do not count
    # toward the round limit, so the with arm loses no data round to loading (data rounds = rounds - this).
    skill_rounds: int = 0
    skill_digest: str | None = None  # sha256 of the scenario skill's packaged SKILL.md: which text was benched
    # Claude Code runs only, from the stream's init event (None elsewhere and in a JSONL from before them):
    claude_code_version: str | None = None
    resolved_model: str | None = None  # the model the alias resolved to
    api_key_source: str | None = None  # how the CLI authenticated ("none" = the logged-in subscription)
    # Claude Code runs only, from the stream's result event (None when the CLI does not report it): what a
    # run cost, so arms and models compare on cost per task as well as on passes.
    effort: str | None = None  # the --effort passed to claude; None = the CLI's default (not recorded by it)
    cost_usd: float | None = None  # total_cost_usd: the CLI's list-price estimate, not what a subscription bills
    num_turns: int | None = None  # the CLI's own turn count (a skill load counts as turns)
    input_tokens: int | None = None  # uncached input
    cache_write_tokens: int | None = None
    cache_read_tokens: int | None = None
    output_tokens: int | None = None  # thinking included


def skill_digest(name: str) -> str | None:
    """sha256 (hex) of the packaged SKILL.md of skill `name`; None for no such skill."""
    skill = packaged_skills().get(name)
    return hashlib.sha256(skill.files["SKILL.md"]).hexdigest() if skill else None


def sampling(run: int) -> dict:
    """Ollama options of run `run`: independent, reproducible draws."""
    return {"temperature": SAMPLING_TEMPERATURE, "seed": SEED_BASE + run, "num_ctx": NUM_CTX}


def max_rounds(scenario: Scenario) -> int:
    skill = packaged_skills().get(scenario.skill)
    metadata = skill.frontmatter.root.get("metadata") if skill else None
    kind = metadata.get("kind") if isinstance(metadata, dict) else None
    return MAX_ROUNDS_RECIPE if kind == "recipe" else MAX_ROUNDS


def _text_result(text: str, *, error: bool = False) -> SimpleNamespace:
    """A tool result as `run_session` reads it (text content, no structured content)."""
    return SimpleNamespace(structured_content=None, content=[SimpleNamespace(text=text)], is_error=error)


def load_skill_tool(catalogue: dict[str, str]) -> SimpleNamespace:
    """The harness-side tool definition, as `llm_smoke.ollama_tools` reads one: the catalogue in its description."""
    listing = "\n".join(f"- {name}: {description}" for name, description in catalogue.items())
    return SimpleNamespace(name=LOAD_SKILL, description=(
        "Load a skill: step-by-step instructions for answering one kind of question with these tools. "
        "When a skill fits the question, load it first and follow it. Skills:\n" + listing),
        input_schema={"type": "object", "required": ["name"], "properties": {"name": {
            "type": "string", "enum": list(catalogue), "description": "The skill's name, as listed."}}})


class Session:
    """The client `run_session` drives: the server's tools (plus `load_skill` in the with arm), every server
    call recorded as a `Call`."""

    def __init__(self, client: Client, skills: dict | None):
        self.client, self.skills = client, skills  # skills: name -> MCPSkill entry, None in the without arm
        self.calls: list[Call] = []
        self.skills_loaded: list[str] = []

    async def list_tools(self):
        tools = list(await self.client.list_tools())
        if self.skills is None:
            return tools
        catalogue = {name: str(s.frontmatter.root.get("description") or "") for name, s in self.skills.items()}
        return [load_skill_tool(catalogue), *tools]

    async def call_tool(self, name: str, arguments: dict, **_kw):
        if self.skills is not None and name == LOAD_SKILL:
            return await self._load_skill(arguments.get("name"))
        result = await self.client.call_tool(name, arguments, raise_on_error=False)
        text = "\n".join(getattr(b, "text", "") for b in result.content)
        content = result.structured_content if result.structured_content is not None else text
        self.calls.append((name, arguments, content, text if result.is_error else None))
        return result

    async def _load_skill(self, name: object):
        if not isinstance(name, str) or name not in self.skills:
            return _text_result(f"[not_found] unknown skill {name!r}; valid names: {', '.join(self.skills)}",
                                error=True)
        skill = await self.client.read_skill(self.skills[name].uri)
        self.skills_loaded.append(name)
        return _text_result(skill.files["SKILL.md"].decode("utf-8"))


async def run_ollama(scenario: Scenario, *, model: str, arm: Arm, run: int, tmp_path: Path,
                     chat: llm_smoke.Chat | None = None) -> RunResult:
    """One run of `scenario` in `arm`. `chat` defaults to Ollama at MOF_MCP_IT_OLLAMA_URL with `sampling(run)`;
    tests pass a scripted one."""
    if scenario.person is not None:
        why = "a conversation runs on Claude Code only"
        return RunResult(scenario=scenario.name, runner=RUNNER, model=model, arm=arm, run=run,
                         verdict=Verdict(False, f"error: {why}"), rounds=0, calls=[], skills_loaded=[], error=why)
    limit = max_rounds(scenario)
    with_skills = arm == "with"
    calls: list[Call] = []
    loaded: list[str] = []
    rounds = skill_rounds = 0

    def result(verdict: Verdict, error: str | None = None, answer: str = "") -> RunResult:
        return RunResult(scenario=scenario.name, runner=RUNNER, model=model, arm=arm, run=run, verdict=verdict,
                         rounds=skill_rounds + min(rounds - skill_rounds, limit), calls=calls, skills_loaded=loaded,
                         error=error, answer=answer, skill_rounds=skill_rounds,
                         skill_digest=skill_digest(scenario.skill))

    if chat is None:
        url = os.environ.get("MOF_MCP_IT_OLLAMA_URL")
        if not url:
            return result(Verdict(False, "error: MOF_MCP_IT_OLLAMA_URL is not set"), "MOF_MCP_IT_OLLAMA_URL is not set")
        chat = llm_smoke.ollama_chat(url, model, options=sampling(run))
    model_chat = chat

    def counted(messages: list[dict], tools: list[dict]) -> dict:
        nonlocal rounds
        reply = model_chat(messages, tools)
        rounds += bool(reply.get("tool_calls"))
        return reply

    def skill_only(tool_calls: list[dict]) -> bool:
        nonlocal skill_rounds
        only = all((tc.get("function") or {}).get("name") == LOAD_SKILL for tc in tool_calls)
        skill_rounds += only
        return only

    server = None
    try:
        server = await anyio.to_thread.run_sync(
            lambda: make_server(scenario, skills=with_skills, tmp_path=tmp_path))
        extensions = [SkillsClientExtension()] if with_skills else []
        async with Client(server, extensions=extensions) as client:
            skills = {s.frontmatter.root["name"]: s for s in await client.list_skills()} if with_skills else None
            session = Session(client, skills)
            calls, loaded = session.calls, session.skills_loaded
            _names, answer = await llm_smoke.run_session(session, counted, scenario.question,
                                                         system=client.instructions, max_rounds=limit,
                                                         uncounted=skill_only, max_uncounted=MAX_SKILL_ROUNDS)
    except RUN_ERRORS as exc:
        error = f"{type(exc).__name__}: {exc}"
        return result(Verdict(False, f"error: {error}"), error)
    finally:
        if server is not None:
            close_server(server)
    return result(scenario.check(calls, answer), answer=answer)
