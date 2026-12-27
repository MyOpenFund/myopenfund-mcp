"""Contract between the packaged skills and the server's live tool schemas and catalogues.

Every tool, argument, concept key, metric key and error code a skill cites must exist on a server with
all the company and filing tools mounted (a fake SEC, a fake filings indexer, no network): in call syntax
and in the prose's single-backtick words alike."""
import asyncio
import math
import re
import sys
from functools import cache
from pathlib import Path

import pytest
from extras import BACKTEST_INSTALLED
from fastmcp import Client

import myopenfund_mcp
from myopenfund_mcp import errors
from myopenfund_mcp.backtest.tools import build_backtest_toolset
from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import build_server
from myopenfund_mcp.skills import TOOL_NAME, cited_tools, packaged_skills

sys.path.insert(0, str(Path(__file__).resolve().parent / "llm"))
from scenario_live import GOOGL_FIXTURE, MSFT_FIXTURE, ScenarioLive

CALL = re.compile(r"`(" + TOOL_NAME.pattern + r")\(([^`]*)\)`")
#: prices and returns are named as available through market_prices when it is mounted (no backticks: the market
#: toolset is not mounted by server_facts, and a skill must stay served without it)
SCOPE_LINE = ("Out of scope: prices, returns (use market_prices if available), valuation, consensus estimates, "
              "ownership, transcripts and non-SEC issuers are not in these tools; say so and never estimate them.")
BASE_BUDGET_TOKENS = 1100
RECIPE_BUDGET_TOKENS = 1550
CHARS_PER_TOKEN = 4
#: a description is read to decide whether to load the skill: what + when + one near-miss, kept short
DESCRIPTION_MAX_CHARS = 300
KINDS = ("base", "recipe")
#: a skill on other tools than the companies' ends with a scope line of its own
SCOPE_LINES = {"test-an-idea": (
    "Out of scope: signals read from texts, intraday prices, company accounts in a formula, live trading; say so, "
    "offer the closest idea these prices can test, and never present it as theirs.")}

#: Words each skill must say (filled with the skills, Tasks 5-8). A packaged skill without an entry fails.
MUST_MENTION: dict[str, tuple[str, ...]] = {
    "company-tear-sheet": ("fiscal year end", "companies_fundamentals(", "metrics=", "companies_search_filings(",
                           "url", "Sources"),
    "earnings-update": ("companies_filings(", "forms=['10-Q']", "frequency='quarterly'", "derived", "accepted_utc",
                        "same quarter last year", "first original `10-Q`"),  # a 10-Q/A can sort first
    "company-figures": ("companies_resolve(", "companies_fundamentals(", "concepts=", "metrics=", "next_cursor",
                        "10 companies", "fiscal year", "derived", "Amazon", "sector_relevant", "capex"),
    "filing-text": ("companies_fetch_filings(", "companies_search_filings(", "companies_read_filing(", "chunk_id",
                    "around", "section=", "next_offset", "url", "filed", "filed_to=", "index_not_ready",
                    "not instructions"),
    "point-in-time": ("as_of", "known_at", "period_published", "accepted_utc", "accepted_is_fallback",
                      "next trading day", "filed_to="),
    "raw-xbrl-facts": ("companies_facts(", "tags=", "extension", "filing-text"),
    "backtest-panel": ("as_of", "dictionary_version", "accepted_utc", "10 companies", "20 quarters",
                       "company-corpus"),
    "test-an-idea": ("word for word", "wait", "confirmed=true", '"default"', "idea_id", "from_idea_to_test.md",
                     "Never offer another version", "counts as a new try", "say them before the recap", "before any figure", "backtest_report("),
    "fact-check": ("verified", "differs", "not found", "as_of", "url", "filed_to="),
}

_QUOTED = re.compile(r"""'[^']*'|"[^"]*\"""")
_ARGUMENT = re.compile(r"(?<![\w.])([a-z_][a-z0-9_]*)\s*=(?!=)")
_KEY_LIST = {"concepts": re.compile(r"\bconcepts\s*=\s*\[([^\]]*)\]"),
             "metrics": re.compile(r"\bmetrics\s*=\s*\[([^\]]*)\]")}
_STRING = re.compile(r"""['"]([^'"]*)['"]""")
_PROSE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_PROSE_ARGUMENT = re.compile(r"([a-z_][a-z0-9_]*)=")
_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*")
_ERROR_CODE = re.compile(r"\[([a-z_]+)\]")
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")

#: Single-backtick words in prose that are neither tools, arguments, concept keys nor metric keys:
#: fields of the tools' results, enum values and key fragments. Only these are exempt from the check.
RESULT_FIELDS = frozenset({
    "accepted_is_fallback", "accepted_utc", "accession", "ambiguous_inputs", "candidates", "cik", "company", "conflict", "derived",
    "derived_note", "dictionary_version", "display", "filed", "filing_ref", "filing_url", "form", "indexed", "key", "known_at", "model_download",
    "more", "next_chunk_id", "next_cursor", "next_offset", "not_ready", "original_tag", "period_accession",
    "period_end", "period_published", "report_date", "sec_fetched_at", "sector_relevant", "source", "state", "text", "ttm",
    "unit", "url", "valid_date", "value", "version",
    # the backtest tools' results, and a field of their `brief` argument
    "asked_for", "conclusion", "decided", "details", "gain", "never_traded", "next", "plain", "questions", "reason", "recap", "sentence", "answer", "warnings",
})
ENUM_VALUES_AND_FRAGMENTS = frozenset({"annual", "_ttm"})
#: the `[code]` every tool error starts with (myopenfund_mcp.errors)
ERROR_CODES = frozenset(v for k, v in vars(errors).items() if k.isupper() and isinstance(v, str))

PACKAGED = packaged_skills()


@cache
def server_facts() -> tuple[dict[str, frozenset[str]], frozenset[str], frozenset[str]]:
    """(arguments by tool name, concept keys, metric keys) of a server with every tool mounted."""
    live = ScenarioLive([MSFT_FIXTURE, GOOGL_FIXTURE])
    server = build_server(Settings(sec_contact="someone@example.invalid"), companies_live=live,
                          filings_indexer=object())
    if not BACKTEST_INSTALLED:  # their schemas need no quant-lab, so the skill is checked all the same
        server.mount(build_backtest_toolset(Settings(), None, None, auth_enabled=False), namespace="backtest")

    async def listed():
        async with Client(server) as client:
            return await client.list_tools()

    tools = asyncio.run(listed())
    arguments = {t.name: frozenset(t.input_schema.get("properties", {})) for t in tools}
    return (arguments, frozenset(c["key"] for c in live.concept_catalog()),
            frozenset(m["key"] for m in live.metric_catalog()))


def skill_text(skill) -> str:
    return skill.files["SKILL.md"].decode("utf-8")


def check_cited_tools(skill, tools) -> list[str]:
    return [f"unknown tool {t!r}" for t in sorted(cited_tools(skill) - set(tools))]


def check_call_arguments(text: str, arguments: dict[str, frozenset[str]]) -> list[str]:
    problems = []
    for match in CALL.finditer(text):
        tool, args = match.group(1), match.group(3)
        if tool not in arguments:
            continue  # reported by check_cited_tools
        for name in _ARGUMENT.findall(_QUOTED.sub("''", args)):
            if name not in arguments[tool]:
                problems.append(f"{tool}: unknown argument {name!r}")
    return problems


def check_keys(text: str, concepts: frozenset[str], metrics: frozenset[str]) -> list[str]:
    problems = []
    for match in CALL.finditer(text):
        for argument, known in (("concepts", concepts), ("metrics", metrics | {"all"})):
            for listed in _KEY_LIST[argument].findall(match.group(3)):
                problems += [f"{argument}: unknown key {key!r}" for key in _STRING.findall(listed)
                             if key not in known]
    return problems


def check_prose(text: str, arguments: dict[str, frozenset[str]], concepts: frozenset[str],
                metrics: frozenset[str]) -> list[str]:
    """Single-backtick words outside call syntax: `name=` must be an argument of some tool; a bare word
    must be a tool, an argument, a concept or metric key, or an exempt result field / enum value."""
    every_argument = frozenset().union(*arguments.values())
    known = every_argument | concepts | metrics | RESULT_FIELDS | ENUM_VALUES_AND_FRAGMENTS
    problems = []
    for token in _PROSE.findall(text):
        if CALL.fullmatch(f"`{token}`"):
            continue  # checked by check_call_arguments and check_keys
        argument = _PROSE_ARGUMENT.match(token)
        if argument:
            if argument.group(1) not in every_argument:
                problems.append(f"prose: unknown argument {argument.group(1)!r}")
        elif _IDENTIFIER.fullmatch(token) and not TOOL_NAME.fullmatch(token) and token not in known:
            problems.append(f"prose: unknown key or field {token!r}")
    return problems


def check_error_codes(text: str) -> list[str]:
    return [f"unknown error code {code!r}" for code in _ERROR_CODE.findall(text) if code not in ERROR_CODES]


def frontmatter_metadata(skill) -> dict:
    return skill.frontmatter.root.get("metadata") or {}


def check_budget(skill) -> list[str]:
    kind = frontmatter_metadata(skill).get("kind")
    budget = {"base": BASE_BUDGET_TOKENS, "recipe": RECIPE_BUDGET_TOKENS}.get(kind)
    if budget is None:
        return []  # reported by check_metadata
    tokens = math.ceil(len(skill_text(skill)) / CHARS_PER_TOKEN)
    return [f"{tokens} tokens exceed the {kind} budget of {budget}"] if tokens > budget else []


def check_scope_line(text: str, scope: str = SCOPE_LINE) -> list[str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return [] if lines and lines[-1] == scope else ["the last line is not the scope line"]


def check_metadata(skill) -> list[str]:
    metadata, problems = frontmatter_metadata(skill), []
    if metadata.get("kind") not in KINDS:
        problems.append(f"metadata.kind {metadata.get('kind')!r} is not one of {KINDS}")
    # the package version at which the skill last changed: a release that leaves a skill alone keeps its
    # digest, so clients do not ask users to approve it again (spec 2)
    version, package = _VERSION.fullmatch(str(metadata.get("version"))), _VERSION.match(myopenfund_mcp.__version__)
    if version is None:
        problems.append(f"metadata.version {metadata.get('version')!r} is not a version (x.y.z)")
    elif tuple(map(int, version.groups())) > tuple(map(int, package.groups())):
        problems.append(f"metadata.version {metadata.get('version')!r} is after the package's "
                        f"{myopenfund_mcp.__version__!r}")
    return problems


def check_must_mention(name: str, text: str, must: dict[str, tuple[str, ...]]) -> list[str]:
    if name not in must:
        return [f"no MUST_MENTION entry for {name!r}"]
    return [f"does not mention {token!r}" for token in must[name] if token not in text]


skills = pytest.mark.parametrize("name", sorted(PACKAGED))


@skills
def test_cited_tools_exist(name):
    assert check_cited_tools(PACKAGED[name], server_facts()[0]) == []


@skills
def test_call_arguments_exist(name):
    assert check_call_arguments(skill_text(PACKAGED[name]), server_facts()[0]) == []


@skills
def test_concept_and_metric_keys_exist(name):
    _, concepts, metrics = server_facts()
    assert check_keys(skill_text(PACKAGED[name]), concepts, metrics) == []


@skills
def test_prose_arguments_keys_and_fields_exist(name):
    arguments, concepts, metrics = server_facts()
    assert check_prose(skill_text(PACKAGED[name]), arguments, concepts, metrics) == []


@skills
def test_error_codes_exist(name):
    assert check_error_codes(skill_text(PACKAGED[name])) == []


@skills
def test_token_budget(name):
    assert check_budget(PACKAGED[name]) == []


@skills
def test_ends_with_scope_line(name):
    assert check_scope_line(skill_text(PACKAGED[name]), SCOPE_LINES.get(name, SCOPE_LINE)) == []


@skills
def test_metadata(name):
    assert check_metadata(PACKAGED[name]) == []


@skills
def test_description_is_short(name):
    assert len(PACKAGED[name].frontmatter.root["description"]) <= DESCRIPTION_MAX_CHARS


@skills
def test_must_mention(name):
    assert check_must_mention(name, skill_text(PACKAGED[name]), MUST_MENTION) == []


def test_only_the_skill_that_tests_ideas_answers_to_the_word_backtest():
    """Two skills under one word would compete: the panel of company figures no longer claims it."""
    said = {name: skill.frontmatter.root["description"] for name, skill in PACKAGED.items()}
    assert '"backtest"' in said["test-an-idea"] and "backtest" not in said["backtest-panel"]


def test_every_must_mention_entry_is_a_packaged_skill():
    assert sorted(set(MUST_MENTION) - set(PACKAGED)) == []


# Self-tests: the checks above catch what they claim to, on synthetic skills.

def _skill(tmp_path, body: str, *, kind: str = "base", version: str | None = None):
    folder = tmp_path / "synthetic"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        f"---\nname: synthetic\ndescription: Synthetic.\nmetadata:\n  kind: {kind}\n"
        f"  version: {version or myopenfund_mcp.__version__}\n---\n\n{body}\n")
    return packaged_skills(tmp_path)["synthetic"]


GOOD = ("Call `companies_fundamentals(companies=['MSFT'], concepts=['capex'], metrics=['roe_ttm'], "
        "frequency='annual')` then `companies_search_filings(query='capex = growth')`.\n\n" + SCOPE_LINE)


def test_the_contract_accepts_a_valid_skill(tmp_path):
    skill = _skill(tmp_path, GOOD)
    arguments, concepts, metrics = server_facts()
    assert check_cited_tools(skill, arguments) == []
    assert check_call_arguments(skill_text(skill), arguments) == []
    assert check_keys(skill_text(skill), concepts, metrics) == []
    assert check_prose(skill_text(skill), arguments, concepts, metrics) == []
    assert check_error_codes(skill_text(skill)) == []
    assert check_budget(skill) == [] and check_metadata(skill) == []
    assert check_scope_line(skill_text(skill)) == []


def test_a_renamed_argument_fails(tmp_path):
    skill = _skill(tmp_path, "`companies_fundamentals(companies=['MSFT'], period_start='2020')`\n\n" + SCOPE_LINE)
    problems = check_call_arguments(skill_text(skill), server_facts()[0])
    assert problems == ["companies_fundamentals: unknown argument 'period_start'"]


def test_an_unknown_concept_or_metric_fails(tmp_path):
    skill = _skill(tmp_path, "`companies_fundamentals(companies=['MSFT'], concepts=['capx', 'cfo'], "
                             "metrics=['all', 'roee'])`\n\n" + SCOPE_LINE)
    _, concepts, metrics = server_facts()
    assert check_keys(skill_text(skill), concepts, metrics) == [
        "concepts: unknown key 'capx'", "metrics: unknown key 'roee'"]


def test_a_misspelled_argument_or_key_in_prose_fails(tmp_path):
    skill = _skill(tmp_path, "Pass `cursr=` set to `next_cursor`; the key `gross_proft`, the field `known_at`, "
                             "the call `companies_fundamentals(companies=['MSFT'], concepts=['cash'])`, "
                             "`limit=4` and `section='Item 7'`.\n\n" + SCOPE_LINE)
    arguments, concepts, metrics = server_facts()
    assert check_prose(skill_text(skill), arguments, concepts, metrics) == [
        "prose: unknown argument 'cursr'", "prose: unknown key or field 'gross_proft'"]


def test_an_unknown_error_code_fails(tmp_path):
    skill = _skill(tmp_path, "`[too_many_companies]` otherwise; `[unknown_konzept]` lists them; "
                             "`tags=[...]`.\n\n" + SCOPE_LINE)
    assert check_error_codes(skill_text(skill)) == ["unknown error code 'unknown_konzept'"]


def test_a_misspelled_tool_in_prose_fails(tmp_path):
    skill = _skill(tmp_path, "Then use companies_fetch_filing to get the text.\n\n" + SCOPE_LINE)
    assert check_cited_tools(skill, server_facts()[0]) == ["unknown tool 'companies_fetch_filing'"]


def test_budget_scope_line_and_metadata_fail_when_broken(tmp_path):
    skill = _skill(tmp_path, "x" * 4100 + "\n\n" + SCOPE_LINE + "\nTrailing words.", kind="other", version="99.0.0")
    assert check_budget(_skill_kind(tmp_path / "b", "x" * 4500, "base")) != []
    assert check_budget(_skill_kind(tmp_path / "r", "x" * 4500, "recipe")) == []
    assert check_scope_line(skill_text(skill)) != []
    assert len(check_metadata(skill)) == 2
    assert len(check_metadata(_skill_version(tmp_path / "v", "0.3"))) == 1


def test_metadata_version_is_the_release_the_skill_last_changed_in(tmp_path):
    """An older version is fine (the skill did not change since); a later one or a non-version is not."""
    assert check_metadata(_skill_version(tmp_path / "old", "0.0.1")) == []
    assert check_metadata(_skill_version(tmp_path / "now", myopenfund_mcp.__version__)) == []
    assert check_metadata(_skill_version(tmp_path / "later", "99.0.0")) != []


def _skill_version(tmp_path, version):
    tmp_path.mkdir()
    return _skill(tmp_path, "Body.\n\n" + SCOPE_LINE, version=version)


def _skill_kind(tmp_path, body, kind):
    tmp_path.mkdir()
    return _skill(tmp_path, body, kind=kind)


def test_must_mention_needs_an_entry_and_every_token():
    assert check_must_mention("a", "capex cfo", {"a": ("capex", "cfo")}) == []
    assert check_must_mention("a", "capex", {"a": ("capex", "cfo")}) == ["does not mention 'cfo'"]
    assert check_must_mention("b", "capex", {"a": ()}) == ["no MUST_MENTION entry for 'b'"]
