"""What a model reads matches what this deployment serves: no tool named that is not mounted, one entry
point, and each overlapping tool says when another one fits better."""
from __future__ import annotations

import pytest
from fakes import FakeVaultReader
from fastmcp import Client
from test_filings_tools import FakeIndexer, _server
from test_skills_serving import _ListingOnlyStore

from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import INSTRUCTIONS, build_server, instructions

pytestmark = pytest.mark.anyio


def test_instructions_name_only_mounted_toolsets():
    vault_only = instructions(skills_enabled=False, companies=False, filings=False, market=False,
                              macro=False)
    assert "companies_" not in vault_only and "market_" not in vault_only and "macro_" not in vault_only
    assert "server_info" in vault_only and "[code]" in vault_only
    no_filings = instructions(skills_enabled=False, companies=True, filings=False)
    assert "companies_fundamentals" in no_filings and "companies_facts" in no_filings
    assert "companies_search_filings" not in no_filings
    assert INSTRUCTIONS == instructions(skills_enabled=True, companies=True, filings=True, market=True,
                                        macro=True)


def test_a_vault_only_server_never_names_company_tools():
    server = build_server(Settings(skills_enabled=False), vault_reader=FakeVaultReader())
    assert "companies_" not in server.instructions


def test_a_server_without_filing_tools_never_names_them():
    server = build_server(Settings(skills_enabled=True), companies_store=_ListingOnlyStore())
    assert "companies_fundamentals" in server.instructions
    assert "companies_search_filings" not in server.instructions


def test_a_server_with_filing_tools_names_them():
    assert "companies_search_filings" in _server(FakeIndexer()).instructions


async def test_one_entry_point():
    """server_info is the entry point; no other tool also claims to come first."""
    async with Client(build_server(Settings(), vault_reader=FakeVaultReader())) as c:
        tools = {t.name: t for t in await c.list_tools()}
    assert "Start here" not in tools["vault_search_documents"].description


async def test_concepts_says_a_metrics_only_call_returns_every_concept():
    async with Client(_server(FakeIndexer())) as c:
        tools = {t.name: t for t in await c.list_tools()}
    concepts = tools["companies_fundamentals"].input_schema["properties"]["concepts"]["description"]
    assert "only metrics" in concepts and "at least one" in concepts


async def test_datasets_list_says_when_company_tools_fit_better():
    async with Client(build_server(Settings(), companies_store=_ListingOnlyStore())) as c:
        tools = {t.name: t for t in await c.list_tools()}
    text = tools["datasets_list"].description
    assert "companies_fundamentals" in text and "companies_facts" in text

