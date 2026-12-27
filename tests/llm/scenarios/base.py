"""The scenario model of the skill-vs-no-skill benches.

A `Scenario` is one question with its fixture world (companies and filings) and a content check. The
harnesses (Ollama, Claude Code) send the same `question` in both arms and differ only in `make_server(...,
skills=...)`; the check reads what the model did (`calls`) and said (`answer`), never which arm it was.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from company_corpus.live.documents import FilingDocument, find_sections
from company_corpus.live.filings import FilingRef
from fastmcp import Client, FastMCP
from scenario_live import FixtureCompany, ScenarioLive, refs_from_fixtures

from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import build_server

#: One tool call: (tool, arguments, structured result or the result text, the tool's error message or None).
Call = tuple[str, dict, object, str | None]
#: Entries of a conversation's transcript beside its tool calls: `(USER | ASSISTANT, {"text": ...}, None, None)`.
USER, ASSISTANT = "user says", "assistant says"


@dataclass
class Verdict:
    passed: bool
    why: str = ""
    parsed: bool = False  # the failure comes from parsing the answer's wording (labels, flags, scope):
    #                       a misread is possible, so the bench lists the run for a manual audit


@dataclass(frozen=True)
class Scenario:
    name: str
    skill: str  # the skill this scenario is meant to exercise
    question: str  # sent as is in both arms
    companies: tuple[FixtureCompany, ...]
    documents: Mapping[str, str]  # filing doc_id (as `refs_from_fixtures` gives it) -> markdown
    check: Callable[[list[Call], str], Verdict]
    #: a conversation: what the person answers to the transcript so far (None: they leave), at most `most_turns` times
    person: Callable[[list[Call]], str | None] | None = None
    most_turns: int = 1
    #: builds the server instead of `make_server`'s fake SEC: `(skills, folder) -> server`
    server: Callable[[bool, Path], FastMCP] | None = None
    preview: bool = False  # test-an-idea is among the skills too, as a server serves them by default

    @property
    def with_preview(self) -> bool:
        return self.preview or self.person is not None


#: A scripted good model: drives a `RecordingClient` through a scenario's tools and returns its final answer.
Script = Callable[["RecordingClient"], Awaitable[str]]


class RecordingClient:
    """A Client stand-in that records every tool call as a `Call`."""

    def __init__(self, client: Client):
        self.client, self.calls = client, []

    async def call_tool(self, name: str, arguments: dict | None = None) -> object:
        """Call the tool, record it, return its structured content (or text when it has none)."""
        arguments = arguments or {}
        result = await self.client.call_tool(name, arguments, raise_on_error=False)
        text = "\n".join(getattr(b, "text", "") for b in result.content)
        content = result.structured_content if result.structured_content is not None else text
        self.calls.append((name, arguments, content, text if result.is_error else None))
        return content

    def say(self, text: str) -> None:
        """What the scripted model tells the person."""
        self.calls.append((ASSISTANT, {"text": text}, None, None))

    def hear(self, text: str) -> None:
        self.calls.append((USER, {"text": text}, None, None))

    async def call_paged(self, name: str, arguments: dict) -> dict:
        """Call again with `cursor=next_cursor` until it is null, as the skills say: the first page with
        every page's rows (each page is its own recorded call)."""
        first = await self.call_tool(name, arguments)
        page, rows = first, list(first.get("rows") or [])
        while page.get("next_cursor"):
            page = await self.call_tool(name, {**arguments, "cursor": page["next_cursor"]})
            rows += page.get("rows") or []
        return {**first, "rows": rows, "next_cursor": None}


def make_server(scenario: Scenario, *, skills: bool, tmp_path: Path) -> FastMCP:
    """The real server over the scenario's fake SEC, its documents already fetched and indexed (FakeEmbedder,
    no model download, no network), with `skills_enabled=skills`. The caller closes the indexer with
    `close_server(server)` once the server has run."""
    if scenario.server is not None:
        return scenario.server(skills, tmp_path)
    from rag_engine.embedding import FakeEmbedder
    from test_filings_indexer import SPEC, WordTokenizer

    from myopenfund_mcp.filings.indexer import FilingsIndexer

    settings = Settings(sec_contact="someone@example.invalid", cache_dir=str(tmp_path / "cache"),
                        chunk_max_tokens=60, chunk_overlap_tokens=8, skills_enabled=skills,
                        backtest_dir=str(tmp_path / "backtests"), backtest_open=False,
                        backtest_skill=scenario.with_preview)
    refs = refs_from_fixtures(scenario.companies)

    def load(ref: FilingRef, sec) -> FilingDocument:
        markdown = scenario.documents[ref.doc_id]
        return FilingDocument(ref=ref, markdown=markdown, sections=find_sections(markdown, ref.form))

    embedder = FakeEmbedder(SPEC)
    indexer = FilingsIndexer(settings, sec=object(), embedder_factory=lambda: embedder,
                             tokenizer_factory=WordTokenizer, document_loader=load)
    indexer.enqueue([ref for company_refs in refs.values() for ref in company_refs],
                    names={c.cik: c.name for c in scenario.companies},
                    tickers={c.cik: [c.ticker] for c in scenario.companies})
    deadline = time.monotonic() + 60
    while any(s.state != "ready" for s in indexer.status()):
        if time.monotonic() > deadline:
            indexer.close()
            raise TimeoutError(f"scenario {scenario.name}: filings not indexed in time")
        time.sleep(0.02)
    try:
        server = build_server(settings, companies_live=ScenarioLive(scenario.companies, refs=refs),
                              filings_indexer=indexer)
    except BaseException:
        indexer.close()
        raise
    server._scenario_indexer = indexer  # type: ignore[attr-defined]
    return server


def close_server(server: FastMCP) -> None:
    close = getattr(server, "_scenario_close", None)
    if close is not None:
        close()
    else:
        server._scenario_indexer.close()  # type: ignore[attr-defined]


async def run_scripted(scenario: Scenario, script: Script, *, skills: bool, tmp_path: Path) -> tuple[list[Call], str]:
    """Play `script` through a real client on `make_server`: (calls, final answer)."""
    server = make_server(scenario, skills=skills, tmp_path=tmp_path)
    try:
        async with Client(server) as client:
            recorder = RecordingClient(client)
            answer = await script(recorder)
        return recorder.calls, answer
    finally:
        close_server(server)
