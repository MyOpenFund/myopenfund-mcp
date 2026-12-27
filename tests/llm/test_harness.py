"""The Ollama harness (`harness.run_ollama`), offline: a scripted chat plays the model, no Ollama.

Both arms send the server's own instructions as the system message. The with arm adds the harness-side
`load_skill(name)` tool, answered from the skill's SKILL.md and never sent to the server; the without arm
runs the server with skills off and offers no skill tool.
"""
from __future__ import annotations

import json
import urllib.error

import harness  # sibling module: pytest puts this directory on sys.path
import pytest
from extras import (  # tests/, put on sys.path by its conftest
    BACKTEST_INSTALLED,
    MACRO_INSTALLED,
    MARKET_INSTALLED,
)
from fastmcp import Client
from fastmcp.server.middleware import Middleware
from scenarios import SCENARIOS

from myopenfund_mcp.server import instructions
from myopenfund_mcp.skills import packaged_skills

CAPEX = SCENARIOS["capex"]
FIGURES_ARGS = {"companies": ["MSFT", "GOOGL"], "concepts": ["capex"], "frequency": "annual"}


def tool_call(name: str, arguments: dict) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]}


class Script:
    """A chat that answers with the given replies in turn and keeps every (messages, tools) it was sent."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def __call__(self, messages, tools):
        self.seen.append(([dict(m) for m in messages], tools))
        reply = self.replies.pop(0)
        return reply(messages) if callable(reply) else reply


def names(tools: list[dict]) -> list[str]:
    return [t["function"]["name"] for t in tools]


def tool_messages(messages: list[dict]) -> list[dict]:
    return [m for m in messages if m["role"] == "tool"]


@pytest.fixture
def spy(monkeypatch):
    """The servers the harness built ({"skills": ..., "server": ..., "tools": [names the server ran]})."""
    built = []

    class Seen(Middleware):
        def __init__(self, record):
            self.record = record

        async def on_call_tool(self, context, call_next):
            self.record["tools"].append(context.message.name)
            return await call_next(context)

    real = harness.make_server

    def make_server(scenario, *, skills, tmp_path):
        server = real(scenario, skills=skills, tmp_path=tmp_path)
        record = {"skills": skills, "server": server, "tools": []}
        server.add_middleware(Seen(record))
        built.append(record)
        return server

    monkeypatch.setattr(harness, "make_server", make_server)
    return built


@pytest.mark.anyio
async def test_with_arm_offers_load_skill_and_records_it(tmp_path, spy):
    skill_md = (packaged_skills()["company-figures"].files["SKILL.md"]).decode()
    chat = Script(tool_call("load_skill", {"name": "company-figures"}),
                  tool_call("load_skill", {"name": "no-such-skill"}),
                  tool_call("companies_fundamentals", FIGURES_ARGS),
                  {"role": "assistant", "content": "done"})
    result = await harness.run_ollama(CAPEX, model="scripted", arm="with", run=3, tmp_path=tmp_path, chat=chat)

    messages, tools = chat.seen[0]
    assert messages[0] == {"role": "system", "content": instructions(skills_enabled=True, market=MARKET_INSTALLED, macro=MACRO_INSTALLED,
                                        backtest=BACKTEST_INSTALLED)}
    assert messages[1] == {"role": "user", "content": CAPEX.question}
    assert names(tools)[0] == "load_skill" and "companies_fundamentals" in names(tools)
    load = tools[0]["function"]
    for name, skill in packaged_skills().items():
        if name in ("company-figures", "earnings-update"):
            assert f"{name}: {skill.description}" in load["description"]
    assert load["parameters"]["required"] == ["name"]
    assert "company-figures" in load["parameters"]["properties"]["name"]["enum"]

    final = chat.seen[-1][0]
    loaded, unknown, figures = tool_messages(final)
    assert loaded == {"role": "tool", "tool_name": "load_skill", "content": skill_md}
    assert unknown["content"].startswith("[not_found]") and "company-figures" in unknown["content"]
    assert json.loads(figures["content"])["rows"]

    assert (result.scenario, result.runner, result.model, result.arm, result.run) == (
        "capex", "ollama", "scripted", "with", 3)
    assert result.skills_loaded == ["company-figures"]  # the unknown name loaded nothing
    assert [c[0] for c in result.calls] == ["companies_fundamentals"] and result.calls[0][3] is None
    assert result.rounds == 3 and result.error is None
    assert not result.verdict.passed and result.answer == "done"  # "done" quotes nothing
    assert spy[0]["skills"] is True


@pytest.mark.anyio
async def test_without_arm_has_no_skill_tool_and_no_skill_resources(tmp_path, spy):
    chat = Script(tool_call("load_skill", {"name": "company-figures"}), {"role": "assistant", "content": "done"})
    result = await harness.run_ollama(CAPEX, model="scripted", arm="without", run=1, tmp_path=tmp_path, chat=chat)

    messages, tools = chat.seen[0]
    assert messages[0] == {"role": "system", "content": instructions(skills_enabled=False, market=MARKET_INSTALLED, macro=MACRO_INSTALLED,
                                        backtest=BACKTEST_INSTALLED)}
    assert "load_skill" not in names(tools) and "companies_fundamentals" in names(tools)
    assert spy[0]["skills"] is False
    async with Client(spy[0]["server"]) as client:
        uris = [str(r.uri) for r in await client.list_resources()]
    assert not any(u.startswith("skill://") for u in uris), uris
    # a model naming load_skill anyway reaches the server, which has no such tool: a recorded tool error
    assert result.skills_loaded == [] and [c[0] for c in result.calls] == ["load_skill"]
    assert result.calls[0][3] and spy[0]["tools"] == ["load_skill"]
    assert result.arm == "without" and result.rounds == 1 and result.error is None


@pytest.mark.anyio
async def test_load_skill_is_not_sent_to_the_server(tmp_path, spy):
    chat = Script(tool_call("load_skill", {"name": "company-figures"}),
                  tool_call("companies_fundamentals", FIGURES_ARGS),
                  {"role": "assistant", "content": "done"})
    result = await harness.run_ollama(CAPEX, model="scripted", arm="with", run=1, tmp_path=tmp_path, chat=chat)
    assert spy[0]["tools"] == ["companies_fundamentals"]
    assert "load_skill" not in [c[0] for c in result.calls]
    assert result.skills_loaded == ["company-figures"]


@pytest.mark.anyio
async def test_a_good_scripted_model_passes_through_the_harness(tmp_path):
    def answer(messages):
        hits = json.loads(tool_messages(messages)[-1]["content"])["hits"]
        best = next(h for h in hits if "capital expenditures" in h["text"])
        return {"role": "assistant", "content": (
            "Microsoft FY2024: $44.477 billion (FY2023 $28.107 billion). Alphabet FY2024: 52,535 million "
            f"(FY2023 $32.251 billion). \"{' '.join(best['text'].split()[:12])}\" {best['url']}")}

    chat = Script(tool_call("load_skill", {"name": "company-figures"}),
                  tool_call("companies_fundamentals", FIGURES_ARGS),
                  tool_call("companies_search_filings", {"query": "financing capital expenditures",
                                                         "companies": ["MSFT", "GOOGL"], "limit": 8}),
                  answer)
    result = await harness.run_ollama(CAPEX, model="scripted", arm="with", run=1, tmp_path=tmp_path, chat=chat)
    assert result.verdict.passed, result.verdict.why
    assert result.rounds == 3 and result.error is None
    assert result.answer.startswith("Microsoft FY2024: $44.477 billion")


@pytest.mark.anyio
@pytest.mark.parametrize("error", [urllib.error.URLError("refused"), TimeoutError("timed out"), KeyError("message")])
async def test_an_ollama_error_is_the_runs_error_not_an_abort(tmp_path, error):
    def chat(messages, tools):
        raise error

    result = await harness.run_ollama(CAPEX, model="scripted", arm="with", run=1, tmp_path=tmp_path, chat=chat)
    assert result.error and result.error.startswith(type(error).__name__)
    assert not result.verdict.passed and result.verdict.why.startswith("error: ")
    assert result.calls == [] and result.rounds == 0 and result.answer == ""


@pytest.mark.anyio
async def test_still_calling_tools_after_max_rounds_gives_no_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "MAX_ROUNDS", 2)
    chat = Script(*[tool_call("companies_resolve", {"query": "Microsoft"})] * 3)
    result = await harness.run_ollama(CAPEX, model="scripted", arm="without", run=1, tmp_path=tmp_path, chat=chat)
    assert len(chat.seen) == 3 and result.rounds == 2 and len(result.calls) == 2
    assert not result.verdict.passed and result.error is None and result.answer == ""


def test_recipes_get_more_rounds():
    assert (harness.MAX_ROUNDS, harness.MAX_ROUNDS_RECIPE) == (8, 16)
    assert harness.max_rounds(SCENARIOS["earnings_update"]) == 16
    assert harness.max_rounds(SCENARIOS["capex"]) == 8


def test_sampling_options_per_run():
    assert harness.sampling(5) == {"temperature": 0.7, "seed": 1005, "num_ctx": 16384}


@pytest.mark.anyio
async def test_skill_only_rounds_do_not_count_toward_the_round_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "MAX_ROUNDS", 2)
    chat = Script(tool_call("load_skill", {"name": "company-figures"}),
                  tool_call("companies_resolve", {"query": "Microsoft"}),
                  tool_call("companies_resolve", {"query": "Alphabet"}),
                  {"role": "assistant", "content": "done"})
    result = await harness.run_ollama(CAPEX, model="scripted", arm="with", run=1, tmp_path=tmp_path, chat=chat)
    assert result.answer == "done" and result.rounds == 3 and result.skill_rounds == 1
    assert len(result.calls) == 2 and result.skills_loaded == ["company-figures"]
    assert result.skill_digest == harness.skill_digest("company-figures") is not None


@pytest.mark.anyio
async def test_skill_rounds_beyond_their_cap_count_as_data_rounds(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "MAX_ROUNDS", 1)
    monkeypatch.setattr(harness, "MAX_SKILL_ROUNDS", 2)
    load = tool_call("load_skill", {"name": "company-figures"})
    chat = Script(load, load, load, load)  # 2 free skill rounds, the third counts, the fourth is past the limit
    result = await harness.run_ollama(CAPEX, model="scripted", arm="with", run=1, tmp_path=tmp_path, chat=chat)
    assert len(chat.seen) == 4 and result.answer == "" and result.skill_rounds == 2 and result.rounds == 3
