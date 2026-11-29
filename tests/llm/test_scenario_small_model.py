"""A small local model on the no-vault scenario: 2 companies x 2 fiscal years, quote and cite.

Question: "For Microsoft and Alphabet, what were capital expenditures in FY2023 and FY2024, and what
does each company's annual report say about financing them? Quote and cite."

The server runs in memory over a fake SEC (no network): `ScenarioLive` (real company-corpus catalogues over
fixture companies) answers `companies_resolve`, `companies_facts` and `companies_fundamentals` with
synthetic capex and revenue figures for MSFT and an Alphabet-like issuer (FY2023, FY2024), and the real
`FilingsIndexer` (FakeEmbedder, no model download) holds four synthetic 10-Ks, fetched and indexed before
the model is asked: the test measures the model and the tool descriptions. The server's instructions go to
the model as the system message, as a real client would send them.

A run passes when (a) the final answer (minus any <think> block and quoted spans) gives the FY2024 capex
value of each company, equal to the rows the tools returned (from companies_fundamentals or companies_facts
rows; formatting-tolerant: billions or millions, commas, rounding within REL_TOL), ATTRIBUTED to that
company: the value sits in a sentence or line that names that company and not the other; where a segment
names both or neither, the values must come in the same order as the names (a table's header line gives the
order for its rows); and (b) it quotes a passage (QUOTE_WORDS words in a row) of a
`companies_search_filings` hit and gives that hit's `url`. The scenario runs RUNS times; the criterion is at
least REQUIRED passes (4 of 6), the runs going through the Ollama harness (`harness.run_ollama`, arm
RUN_ARM). Runs are independent samples: temperature `harness.SAMPLING_TEMPERATURE` and a distinct seed per
run (`harness.sampling`). A run that hits an Ollama error (HTTP, timeout, malformed tool call) counts as a
FAIL with the error, not an abort.

Each run prints its line: pass or why not, then every tool call with its arguments and, when the tool
failed, its error message, then the answer (`-s` shows them on success too).

Opt-in: marker `llm`, needs a running Ollama. The model comes from MOF_MCP_IT_OLLAMA_MODEL (default
qwen3:4b). If the 4B model fails the criterion, the documented default test model is the smallest one
that passes (decision 2026-11-24): set the new default in DEFAULT_MODEL below and in the README.

    MOF_MCP_IT_OLLAMA_URL=http://127.0.0.1:11434 MOF_MCP_IT_OLLAMA_MODEL=qwen3:4b \
        pytest -m llm tests/llm/test_scenario_small_model.py -s

Everything else in this file runs by default, offline: the normaliser, the pass criterion and a scripted
session that plays a well-behaved model through the same server, so the opt-in test cannot rot.
"""
from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import time
import urllib.error

import anyio
import harness  # sibling modules: pytest puts this directory on sys.path
import llm_smoke
import pytest
from checks import (
    GOOGL,
    amounts,
    contains_amount,
    strip_think,
)
from company_corpus.live.documents import FilingDocument, find_sections
from company_corpus.live.filings import FilingRef
from fastmcp import Client
from scenario_live import (
    CAPEX_TAG,
    GOOGL_FIXTURE,
    MSFT_FIXTURE,
    FixtureCompany,
    ScenarioLive,
    refs_from_fixtures,
)
from scenarios import SCENARIOS
from scenarios.capex import (
    QUESTION,
    REFS,
    annual_report,
    fy2024_rows,
    scenario_passed,
)
from source_fakes import MSFT

from myopenfund_mcp.companies.store import StoreBadArgument
from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import build_server

DEFAULT_MODEL = "qwen3:4b"  # the smallest model that passes the criterion (to update after a run)
RUNS = 6
REQUIRED = 4
MAX_ROUNDS = harness.MAX_ROUNDS  # round limit and sampling (temperature, seed, num_ctx): harness.py
OLLAMA_URL = os.environ.get("MOF_MCP_IT_OLLAMA_URL")
#: The opt-in run's arm: without skills, the tools-and-instructions baseline the criterion was set on
#: (decision 2026-11-24); the with arm is the bench's (Task 14).
RUN_ARM = "without"

# --- normaliser and pass criterion (pure) -------------------------------------------------------------


# --- the offline server -------------------------------------------------------------------------------


def load(ref: FilingRef, sec) -> FilingDocument:
    markdown = annual_report(ref)
    return FilingDocument(ref=ref, markdown=markdown, sections=find_sections(markdown, ref.form))


class Recording:
    """A Client stand-in that keeps every tool result (name, arguments, structured content) and every
    call (name, arguments, the tool's error message or None), for the run lines."""

    def __init__(self, client: Client):
        self.client, self.results, self.calls = client, [], []

    async def list_tools(self):
        return await self.client.list_tools()

    async def call_tool(self, name, args, **kw):
        result = await self.client.call_tool(name, args, **kw)
        content = result.structured_content
        text = "\n".join(getattr(b, "text", "") for b in result.content)
        self.results.append((name, args, content if content is not None else text))
        self.calls.append((name, args, text if result.is_error else None))
        return result


def run_line(n: int, ok: bool, why: str, calls: list[tuple[str, dict, str | None]], answer: str,
             *, system_sent: bool | None) -> str:
    """A run's report: the summary line (system=yes when the server's instructions were sent as the
    system message, no when not, ? when the run did not get that far), then one line per call with its
    arguments and tool error."""
    system = "?" if system_sent is None else "yes" if system_sent else "no"
    head = f"run {n}: {'PASS' if ok else 'FAIL'} rounds={len(calls)} system={system} "
    lines = [head + f"tools={[c[0] for c in calls]} {why}"]
    for i, (name, args, error) in enumerate(calls, 1):
        line = f"  call {i}: {name} {json.dumps(args, ensure_ascii=False, default=str)}"
        lines.append(line + (f" -> error: {error}" if error is not None else ""))
    lines.append(f"  answer: {answer!r}")
    return "\n".join(lines)


async def warm_server(tmp_path):
    """(indexer, make_client): four 10-Ks fetched and indexed already. Close the indexer when done."""
    from rag_engine.embedding import FakeEmbedder
    from test_filings_indexer import SPEC, WordTokenizer

    from myopenfund_mcp.filings.indexer import FilingsIndexer

    settings = Settings(sec_contact="someone@example.invalid", cache_dir=str(tmp_path / "cache"),
                        chunk_max_tokens=60, chunk_overlap_tokens=8)
    embedder = FakeEmbedder(SPEC)
    indexer = FilingsIndexer(settings, sec=object(), embedder_factory=lambda: embedder,
                             tokenizer_factory=WordTokenizer, document_loader=load)
    live = ScenarioLive([MSFT_FIXTURE, GOOGL_FIXTURE], refs=REFS)

    def make_client() -> Client:
        return Client(build_server(settings, companies_live=live, filings_indexer=indexer))

    async with make_client() as warm:
        fetched = (await warm.call_tool("companies_fetch_filings", {"companies": ["MSFT", "GOOGL"]})).data
        assert fetched["total"] == 4, fetched
        deadline = time.monotonic() + 60
        while any(s.state != "ready" for s in indexer.status()):
            assert time.monotonic() < deadline, "not indexed in time"
            await anyio.sleep(0.02)
    return indexer, make_client


async def run_once(make_client, chat) -> tuple[bool, str, list[tuple[str, dict, str | None]], str, bool | None]:
    """(pass, why not, calls as (tool, arguments, tool error or None), final answer, whether the server's
    instructions were sent as the system message)."""
    async with make_client() as client:
        recorder = Recording(client)
        system = client.instructions
        _calls, answer = await llm_smoke.run_session(
            recorder, chat, QUESTION, system=system, max_rounds=MAX_ROUNDS)
    ok, why = scenario_passed(recorder.results, answer)
    return ok, why, recorder.calls, answer, bool(system)


#: What a flaky Ollama raises mid-run: HTTP errors and timeouts (OSError), malformed JSON or tool call.
RUN_ERRORS = (OSError, http.client.HTTPException, urllib.error.URLError, ValueError, KeyError, TypeError)


async def run_guarded(make_client, chat) -> tuple[bool, str, list[tuple[str, dict, str | None]], str, bool | None]:
    """run_once, but an Ollama error makes this run a FAIL carrying the error instead of aborting."""
    try:
        return await run_once(make_client, chat)
    except RUN_ERRORS as exc:
        return False, f"error: {type(exc).__name__}: {exc}", [], "", None


# --- offline tests (default suite) --------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "$44.477 billion", "44,477 million", "USD 44477 million", "44477000000", "$44,477,000,000",
    "about $44.5 billion", "44.5bn", "44,477.0 M", "capex was 44,477 (in millions)",
    "44,5 milliards", "44 477 millions", "44\u202f477 millions", "44\u00a0477,0 millions", "44,477 Md$ ou 44 477 millions",
])
def test_normaliser_reads_msft_fy2024_in_any_format(text):
    assert contains_amount(text, 44_477_000_000)


@pytest.mark.parametrize("text", [
    "$44.0 billion", "$45 billion", "44.477 million", "28,107 million", "FY2024 Q4 2024", "no figure",
    "$4.4477 billion", "44,5 millions",
])
def test_normaliser_rejects_other_values(text):
    assert not contains_amount(text, 44_477_000_000)


def test_normaliser_ignores_years_and_fiscal_labels():
    assert 2024.0 not in amounts("FY2024 and fiscal year 2024 and Q3 2024")
    assert 52_535_000_000 in amounts("Alphabet: $52.535 billion, up from $32.3 billion")


def row(cik, end, value, tag=CAPEX_TAG, frequency="annual"):
    return {"cik": cik, "original_tag": tag, "frequency": frequency, "valid_date": end, "value": value}


HIT = {"text": "We fund our capital expenditures for datacenters from cash generated by operations",
       "url": "https://www.sec.gov/Archives/edgar/data/1/a"}
GOOD_RESULTS = [
    ("companies_facts", {}, {"rows": [row(MSFT, "2024-06-30", 44_477_000_000), row(MSFT, "2023-06-30", 28_107_000_000),
                                      row(GOOGL, "2024-12-31", 52_535_000_000)]}),
    ("companies_search_filings", {}, {"hits": [HIT]}),
]
GOOD_ANSWER = ("Microsoft spent $44.5 billion in FY2024, Alphabet $52.5 billion. Microsoft: \"We fund our capital "
               "expenditures for datacenters from cash generated by operations\" (https://www.sec.gov/Archives/edgar/data/1/a).")


def test_fy2024_rows_takes_annual_capex_rows_of_2024_only():
    rows = fy2024_rows([*GOOD_RESULTS, ("companies_facts", {}, {"rows": [row(MSFT, "2024-06-30", 1, frequency="quarterly"),
                                                                       row(MSFT, "2024-06-30", 2, tag="us-gaap:Revenues")]})])
    assert rows == {MSFT: 44_477_000_000, GOOGL: 52_535_000_000}


def fundamentals_row(cik, end, value, key="capex", kind="concept", frequency="annual"):
    return {"cik": cik, "period_end": end, "frequency": frequency, "kind": kind, "key": key, "value": value}


def test_fy2024_rows_accepts_fundamentals_capex_rows():
    result = {"rows": [fundamentals_row(MSFT, "2024-06-30", 44_477_000_000), fundamentals_row(MSFT, "2023-06-30", 1),
                       fundamentals_row(GOOGL, "2024-12-31", 52_535_000_000),
                       fundamentals_row(GOOGL, "2024-12-31", 3, key="revenue"),
                       fundamentals_row(GOOGL, "2024-12-31", 4, kind="metric"),
                       fundamentals_row(GOOGL, "2024-09-30", 5, frequency="quarterly")]}
    assert fy2024_rows([("companies_fundamentals", {}, result)]) == {MSFT: 44_477_000_000, GOOGL: 52_535_000_000}


@pytest.mark.anyio
async def test_scenario_live_serves_capex_through_fundamentals():
    live = ScenarioLive([MSFT_FIXTURE, GOOGL_FIXTURE])
    async with Client(build_server(Settings(sec_contact="someone@example.invalid"), companies_live=live)) as client:
        data = (await client.call_tool("companies_fundamentals", {
            "companies": ["MSFT", "GOOGL"], "concepts": ["capex"], "frequency": "annual"})).data
    assert not data.get("errors"), data
    rows = [r for r in data["rows"] if r["key"] == "capex"]
    assert {(r["cik"], str(r["period_end"]), r["value"]) for r in rows} == {
        (MSFT, "2023-06-30", 28_107_000_000), (MSFT, "2024-06-30", 44_477_000_000),
        (GOOGL, "2023-12-31", 32_251_000_000), (GOOGL, "2024-12-31", 52_535_000_000)}
    assert fy2024_rows([("companies_fundamentals", {}, data)]) == {MSFT: 44_477_000_000, GOOGL: 52_535_000_000}


@pytest.mark.anyio
async def test_scenario_live_computes_metrics():
    live = ScenarioLive([MSFT_FIXTURE, GOOGL_FIXTURE])
    async with Client(build_server(Settings(sec_contact="someone@example.invalid"), companies_live=live)) as client:
        data = (await client.call_tool("companies_fundamentals", {
            "companies": ["MSFT", "GOOGL"], "metrics": ["capex_intensity"], "frequency": "annual"})).data
    assert not data.get("errors"), data
    metrics = {(r["cik"], str(r["period_end"])): r["value"] for r in data["rows"]
               if r["kind"] == "metric" and r["key"] == "capex_intensity" and not r.get("ttm")}
    assert set(metrics) == {(MSFT, "2023-06-30"), (MSFT, "2024-06-30"), (GOOGL, "2023-12-31"), (GOOGL, "2024-12-31")}
    assert metrics[(MSFT, "2024-06-30")] == pytest.approx(44_477 / 245_122 * 100, rel=1e-3)


def test_fixture_filing_refs_are_the_indexed_filings_of_the_same_period():
    refs = refs_from_fixtures([MSFT_FIXTURE, GOOGL_FIXTURE])
    assert REFS == refs
    for company in (MSFT_FIXTURE, GOOGL_FIXTURE):
        by_period = {r.report_date: r for r in refs[company.cik]}
        assert len(by_period) == 2
        for rows in (company.concept_rows, company.fact_rows):
            for r in rows:
                ref = by_period[r["valid_date"]]
                assert r["filing_ref"] == ref.accession and r["known_at"].date() == ref.filed


def _vintage_company(*, restated: bool):
    base = GOOGL_FIXTURE.fact_rows[0]
    rows = [base, {**base, "frequency": "quarterly", "value": 1}]
    if restated:
        rows.append({**base, "value": base["value"] + 1, "known_at": base["known_at"] + dt.timedelta(days=90)})
    return FixtureCompany(GOOGL_FIXTURE.cik, "Alphabet Inc.", "GOOGL", (12, 31), (), tuple(rows))


def _read(company, **kwargs):
    live = ScenarioLive([company])
    return live.read("fundamentals", as_of=None, filters={"entity_value": [company.cik], **kwargs.pop("filters", {})},
                     columns=None, limit=None, **kwargs)


def test_scenario_live_read_filters_on_every_column():
    rows = _read(_vintage_company(restated=False), filters={"frequency": ["annual"]})
    assert [r["frequency"] for r in rows] == ["annual"]


def test_scenario_live_read_hides_restated_vintages_unless_asked():
    company = _vintage_company(restated=True)
    latest = _read(company, filters={"frequency": ["annual"]})
    every = _read(company, filters={"frequency": ["annual"]}, vintages=True)
    assert [r["value"] for r in latest] == [GOOGL_FIXTURE.fact_rows[0]["value"] + 1]
    assert len(every) == 2


def test_scenario_live_summaries_map_value_error_to_bad_argument():
    live = ScenarioLive([GOOGL_FIXTURE])
    with pytest.raises(StoreBadArgument):
        live.summaries(GOOGL_FIXTURE.cik, None, list(GOOGL_FIXTURE.concept_rows), [])  # vintages without the rows


def test_criterion_passes_a_good_answer():
    assert scenario_passed(GOOD_RESULTS, GOOD_ANSWER) == (True, "")


@pytest.mark.parametrize(("results", "answer", "needle"), [
    (GOOD_RESULTS[1:], GOOD_ANSWER, "no FY2024 capex row"),  # neither companies_facts nor companies_fundamentals
    (GOOD_RESULTS, GOOD_ANSWER.replace("$52.5 billion", "$50 billion"), "Alphabet"),
    (GOOD_RESULTS, GOOD_ANSWER.replace("$44.5 billion", "$28.1 billion"), "Microsoft"),
    (GOOD_RESULTS, GOOD_ANSWER.replace("(https://www.sec.gov/Archives/edgar/data/1/a)", ""), "quoted passage"),
    (GOOD_RESULTS, GOOD_ANSWER.replace("capital expenditures for datacenters from cash", "capex on datacenters out of cash"), "quoted passage"),
    (GOOD_RESULTS, GOOD_ANSWER.replace("/data/1/a", "/data/9/z"), "quoted passage"),  # a url nobody returned
])
def test_criterion_fails(results, answer, needle):
    ok, why = scenario_passed(results, answer)
    assert not ok and needle in why


QUOTE_TAIL = (' Microsoft: "We fund our capital expenditures for datacenters from cash generated by operations" '
              "(https://www.sec.gov/Archives/edgar/data/1/a).")


@pytest.mark.parametrize("answer", [
    "Microsoft FY2024 capex: $44.5 billion; Alphabet FY2024: $52.5 billion." + QUOTE_TAIL,
    "Microsoft FY2024 capex: $44.5 billion.\nAlphabet FY2024 capex: $52.5 billion." + QUOTE_TAIL,
    "Alphabet spent $52.5 billion and Microsoft $44.5 billion in FY2024." + QUOTE_TAIL.replace("Microsoft:", "Alphabet:"),
    "| Microsoft | 44,477 | 28,107 |\n| Alphabet | 52,535 | 32,251 |\n" + QUOTE_TAIL,  # row table, in millions
    "| | Microsoft | Alphabet |\n| FY2024 | 44,477 | 52,535 |\n| FY2023 | 28,107 | 32,251 |\n" + QUOTE_TAIL,
    "<think>Microsoft $44.5 billion, Alphabet $52.5 billion</think> Microsoft $44.5 billion, Alphabet $52.5 billion." + QUOTE_TAIL,
    "### Microsoft (MSFT)\n- **FY2024**: $44.477 billion\n- FY2023: $28.107 billion\n\n### Alphabet (GOOGL)\n- **FY2024**: $52.535 billion\n" + QUOTE_TAIL,
    "**Microsoft**\n- FY2024 capex: $44.5 billion\n**Alphabet**\n- FY2024 capex: $52.5 billion\n" + QUOTE_TAIL,
    "1. Microsoft:\n   - FY2024 capex: $44,477 million\n2. Alphabet:\n   - FY2024 capex: $52,535 million\n" + QUOTE_TAIL,
    "Microsoft's capex were $28.1 billion in FY2023. They rose to $44.5 billion in FY2024. Alphabet's capex "
    "were $32.3 billion in FY2023. They rose to $52.5 billion in FY2024." + QUOTE_TAIL,
    "Microsoft: 44,5 milliards de dollars en FY2024. Alphabet: 52 535 millions en FY2024." + QUOTE_TAIL,
], ids=["one-line", "lines", "reversed-names", "row-table", "column-table", "with-think", "heading-bullets",
        "bold-heading", "numbered-heading", "anaphora", "french-numbers"])
def test_attribution_accepts_each_value_with_its_company(answer):
    assert scenario_passed(GOOD_RESULTS, answer) == (True, "")


@pytest.mark.parametrize(("answer", "needle"), [
    ("Microsoft FY2024 capex: $52.5 billion; Alphabet FY2024: $44.5 billion." + QUOTE_TAIL, "Microsoft"),  # swapped
    ("Microsoft FY2024 capex: $52.5 billion.\nAlphabet FY2024 capex: $44.5 billion." + QUOTE_TAIL, "Microsoft"),
    ("Alphabet spent $44.5 billion and Microsoft $52.5 billion in FY2024." + QUOTE_TAIL, "Microsoft"),
    ("| Microsoft | 52,535 | 28,107 |\n| Alphabet | 44,477 | 32,251 |\n" + QUOTE_TAIL, "Microsoft"),
    ("| | Microsoft | Alphabet |\n| FY2024 | 52,535 | 44,477 |\n" + QUOTE_TAIL, "Microsoft"),
    ("Microsoft and Alphabet spent $44.5 billion." + QUOTE_TAIL, "Alphabet"),  # one value, two names: ambiguous
    ("The two spent $44.5 billion and $52.5 billion." + QUOTE_TAIL, "Microsoft"),  # no names, no header
    # pasting the passages (figures only inside quotes, or unnamed prose) is not an answer
    ('"Cash used was $44,477 million" and "Cash used was $52,535 million" ' + QUOTE_TAIL, "Microsoft"),
    ("<think>Microsoft $44.5 billion, Alphabet $52.5 billion</think> I cannot tell." + QUOTE_TAIL, "Microsoft"),
    ("### Microsoft (MSFT)\n- **FY2024**: $52.535 billion\n\n### Alphabet (GOOGL)\n- **FY2024**: $44.477 billion\n" + QUOTE_TAIL, "Microsoft"),
    ("Microsoft's capex rose to $52.5 billion in FY2024. Alphabet's capex rose to $44.5 billion." + QUOTE_TAIL, "Microsoft"),
    # a two-name header ends the carry: the figures that follow are read by header order
    ("Microsoft:\n| | Microsoft | Alphabet |\n| FY2024 | 52,535 | 44,477 |\n" + QUOTE_TAIL, "Microsoft"),
])
def test_attribution_rejects_misattributed_or_unattributed_values(answer, needle):
    ok, why = scenario_passed(GOOD_RESULTS, answer)
    assert not ok and "attributed" in why and needle in why


def test_strip_think_removes_closed_and_unclosed_blocks():
    assert strip_think("<think>a</think> b") == "b" and strip_think("c <think>never closed") == "c"


@pytest.mark.anyio
@pytest.mark.parametrize("error", [
    urllib.error.HTTPError("http://x", 500, "boom", None, None), TimeoutError("timed out"),
    urllib.error.URLError("refused"), http.client.IncompleteRead(b"partial"), ValueError("bad json"), KeyError("function"),
])
async def test_a_failing_chat_makes_the_run_a_fail_not_an_abort(tmp_path, error):
    indexer, make_client = await warm_server(tmp_path)

    def chat(messages, tools):
        raise error

    try:
        ok, why, calls, answer, _sent = await run_guarded(make_client, chat)
    finally:
        indexer.close()
    assert not ok and why.startswith("error: ") and calls == [] and answer == ""


@pytest.mark.anyio
async def test_malformed_tool_call_arguments_make_the_run_a_fail(tmp_path):
    indexer, make_client = await warm_server(tmp_path)

    def chat(messages, tools):
        return {"role": "assistant", "content": "", "tool_calls": [{"function": {
            "name": "companies_facts", "arguments": "{not json"}}]}

    try:
        ok, why, _calls, _answer, _sent = await run_guarded(make_client, chat)
    finally:
        indexer.close()
    assert not ok and why.startswith("error: ")


FIGURE_ROUTES = [
    ("companies_facts", {"companies": ["MSFT", "GOOGL"], "tags": [CAPEX_TAG]}),
    ("companies_fundamentals", {"companies": ["MSFT", "GOOGL"], "concepts": ["capex"], "frequency": "annual"}),
]


@pytest.mark.anyio
@pytest.mark.parametrize(("route", "route_args"), FIGURE_ROUTES, ids=[r[0] for r in FIGURE_ROUTES])
async def test_scripted_good_model_passes_on_the_offline_server(tmp_path, route, route_args):
    """Plays a well-behaved model against the real tools, whichever figures route it takes: the fixtures,
    the tools and the criterion agree."""
    indexer, make_client = await warm_server(tmp_path)
    try:
        async with make_client() as client:
            figures = (await client.call_tool(route, route_args)).data
        assert not figures.get("errors"), figures
        assert {r["cik"] for r in figures["rows"]} == {MSFT, GOOGL}
        urls = []

        class Chat:
            def __init__(self):
                self.step = 0

            def __call__(self, messages, tools):
                self.step += 1
                if self.step == 1:
                    return {"role": "assistant", "content": "", "tool_calls": [{"function": {
                        "name": route, "arguments": route_args}}]}
                if self.step == 2:
                    return {"role": "assistant", "content": "", "tool_calls": [{"function": {
                        "name": "companies_search_filings", "arguments": {
                            "query": "financing capital expenditures", "companies": ["MSFT", "GOOGL"], "limit": 8}}}]}
                tool_text = [m["content"] for m in messages if m["role"] == "tool"]
                assert len(tool_text) == 2
                hits = json.loads(tool_text[1])["hits"]
                urls.extend(h["url"] for h in hits)
                best = next(h for h in hits if "capital expenditures" in h["text"])
                words = best["text"].split()[:12]
                return {"role": "assistant", "content": (
                    "Microsoft FY2024: $44.477 billion (FY2023 $28.107 billion). Alphabet FY2024: 52,535 million "
                    f"(FY2023 $32.251 billion). \"{' '.join(words)}\" {best['url']}")}

        ok, why, calls, answer, _sent = await run_once(make_client, Chat())
    finally:
        indexer.close()
    assert ok, (why, calls, answer)
    assert [c[0] for c in calls] == [route, "companies_search_filings"] and urls


@pytest.mark.anyio
async def test_run_session_sends_instructions_as_system_message(tmp_path):
    from myopenfund_mcp.server import INSTRUCTIONS

    indexer, make_client = await warm_server(tmp_path)
    seen = []

    def chat(messages, tools):
        seen.append(list(messages))
        return {"role": "assistant", "content": "done"}

    try:
        await run_once(make_client, chat)
    finally:
        indexer.close()
    assert seen[0][0] == {"role": "system", "content": INSTRUCTIONS}
    assert seen[0][1]["role"] == "user"


@pytest.mark.anyio
async def test_run_once_reports_whether_the_server_sent_instructions(tmp_path):
    class NoInstructions:
        """A client over the same server whose instructions are empty."""

        def __init__(self, inner):
            self.inner = inner

        async def __aenter__(self):
            self.client = await self.inner.__aenter__()
            return self

        async def __aexit__(self, *exc):
            return await self.inner.__aexit__(*exc)

        instructions = None

        def __getattr__(self, name):
            return getattr(self.client, name)

    seen = []

    def chat(messages, tools):
        seen.append(list(messages))
        return {"role": "assistant", "content": "done"}

    indexer, make_client = await warm_server(tmp_path)
    try:
        *_, sent_with = await run_once(make_client, chat)
        *_, sent_without = await run_once(lambda: NoInstructions(make_client()), chat)
    finally:
        indexer.close()
    assert (sent_with, sent_without) == (True, False)
    assert seen[0][0]["role"] == "system" and seen[1][0]["role"] == "user"
    assert "system=no" in run_line(1, False, "", [], "", system_sent=sent_without)


@pytest.mark.anyio
async def test_run_session_without_system_starts_with_the_question():
    class Client_:
        async def list_tools(self):
            return []

    seen = []

    def chat(messages, tools):
        seen.append(list(messages))
        return {"role": "assistant", "content": "x"}

    await llm_smoke.run_session(Client_(), chat, "q", system=None, max_rounds=1)
    assert seen[0] == [{"role": "user", "content": "q"}]


def test_run_line_records_whether_instructions_were_sent():
    assert "system=yes" in run_line(1, True, "", [], "a", system_sent=True)
    assert "system=?" in run_line(1, False, "error", [], "", system_sent=None)
    assert "system=no" in run_line(1, True, "", [], "a", system_sent=False)


@pytest.mark.anyio
async def test_recording_keeps_each_calls_arguments_and_tool_error(tmp_path):
    indexer, make_client = await warm_server(tmp_path)
    try:
        async with make_client() as client:
            recorder = Recording(client)
            await recorder.call_tool("companies_resolve", {"query": "Microsoft"}, raise_on_error=False)
            await recorder.call_tool("companies_facts", {"companies": ["NOPE-XYZ"]}, raise_on_error=False)
    finally:
        indexer.close()
    (ok_name, ok_args, ok_error), (bad_name, bad_args, bad_error) = recorder.calls
    assert (ok_name, ok_args, ok_error) == ("companies_resolve", {"query": "Microsoft"}, None)
    assert (bad_name, bad_args) == ("companies_facts", {"companies": ["NOPE-XYZ"]})
    assert bad_error and bad_error.startswith("[")  # the tool's own message, stable [code] first


def test_run_line_shows_each_calls_arguments_and_error():
    calls = [("companies_resolve", {"query": "Microsoft"}, None),
             ("companies_fundamentals", {"companies": ["MSFT"], "items": ["capex"]}, "[invalid_argument] bad item")]
    line = run_line(2, False, "no FY2024 capex row", calls, "the answer", system_sent=True)
    assert line.splitlines()[0] == ("run 2: FAIL rounds=2 system=yes "
                                    "tools=['companies_resolve', 'companies_fundamentals'] no FY2024 capex row")
    assert '  call 1: companies_resolve {"query": "Microsoft"}' in line.splitlines()
    assert ('  call 2: companies_fundamentals {"companies": ["MSFT"], "items": ["capex"]} '
            "-> error: [invalid_argument] bad item") in line.splitlines()
    assert line.splitlines()[-1] == "  answer: 'the answer'"


# --- the opt-in scenario ------------------------------------------------------------------------------


@pytest.mark.llm
@pytest.mark.anyio
@pytest.mark.skipif(not OLLAMA_URL, reason="MOF_MCP_IT_OLLAMA_URL not set")
async def test_small_model_scenario(tmp_path):
    """The capex scenario through the Ollama harness (`harness.run_ollama`), arm RUN_ARM, RUNS sampled runs."""
    model = os.environ.get("MOF_MCP_IT_OLLAMA_MODEL") or DEFAULT_MODEL
    passes, report = 0, []
    for n in range(1, RUNS + 1):
        ollama = llm_smoke.ollama_chat(OLLAMA_URL, model, options=harness.sampling(n))
        last: list[dict] = []

        def chat(messages, tools, ollama=ollama, last=last):
            reply = ollama(messages, tools)
            last[:] = [reply]
            return reply

        result = await harness.run_ollama(SCENARIOS["capex"], model=model, arm=RUN_ARM, run=n,
                                          tmp_path=tmp_path / f"run{n}", chat=chat)
        ok = result.verdict.passed
        passes += ok
        calls = [(name, args, error) for name, args, _result, error in result.calls]
        answer = "" if result.error or not last or last[0].get("tool_calls") else last[0].get("content") or ""
        # the harness always sends the server's instructions: system=? only when the run ended on an error
        report.append(run_line(n, ok, result.verdict.why, calls, answer,
                               system_sent=None if result.error else True))
        print(report[-1])
    print(f"{model}: {passes}/{RUNS} (criterion >= {REQUIRED})")
    assert passes >= REQUIRED, f"{model}: {passes}/{RUNS} < {REQUIRED}\n" + "\n".join(report)
