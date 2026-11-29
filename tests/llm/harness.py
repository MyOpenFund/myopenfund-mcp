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
MAX_ROUNDS_RECIPE for a scenario whose skill is a recipe (`metadata.kind: recipe`). An Ollama or transport
error ends the run as a failed verdict carrying `error`, not an abort.
"""
from __future__ import annotations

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
    rounds: int  # tool rounds the model took (at most the round limit)
    calls: list[Call]  # server tool calls only, in order; load_skill is never one
    skills_loaded: list[str]  # each load_skill answered with a skill, in order
    error: str | None  # a harness or transport error (Ollama unreachable...), not a failed check
    answer: str = ""  # the model's final answer as it said it ("" without one: error or out of rounds)
    wall_s: float | None = None  # wall time of the run in seconds, set by the bench (bench.run_bench)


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
    limit = max_rounds(scenario)
    with_skills = arm == "with"
    calls: list[Call] = []
    loaded: list[str] = []
    rounds = 0

    def result(verdict: Verdict, error: str | None = None, answer: str = "") -> RunResult:
        return RunResult(scenario=scenario.name, runner=RUNNER, model=model, arm=arm, run=run, verdict=verdict,
                         rounds=min(rounds, limit), calls=calls, skills_loaded=loaded, error=error, answer=answer)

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
                                                         system=client.instructions, max_rounds=limit)
    except RUN_ERRORS as exc:
        error = f"{type(exc).__name__}: {exc}"
        return result(Verdict(False, f"error: {error}"), error)
    finally:
        if server is not None:
            close_server(server)
    return result(scenario.check(calls, answer), answer=answer)
