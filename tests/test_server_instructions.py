"""The server's instructions route standard items to companies_fundamentals, raw tags to companies_facts."""
from __future__ import annotations

import pytest
from fastmcp import Client
from test_filings_tools import FakeIndexer, _server

from myopenfund_mcp.server import INSTRUCTIONS, instructions

pytestmark = pytest.mark.anyio


def test_instructions_route_standard_items_to_fundamentals():
    assert "companies_fundamentals" in INSTRUCTIONS and "companies_facts" in INSTRUCTIONS
    assert INSTRUCTIONS.index("companies_fundamentals") < INSTRUCTIONS.index("companies_facts")
    assert "raw XBRL tags" in INSTRUCTIONS


async def test_filings_descriptions_name_fundamentals_first():
    async with Client(_server(FakeIndexer())) as c:
        tools = {t.name: t for t in await c.list_tools()}
    for name in ("companies_fetch_filings", "companies_search_filings"):
        text = tools[name].description
        assert text.index("companies_fundamentals") < text.index("companies_facts"), (name, text)


def test_the_backtest_sentence_comes_with_its_tools_only():
    assert "backtest_" not in INSTRUCTIONS
    text = instructions(skills_enabled=True, backtest=True)
    assert text.index("backtest_prepare") < text.index("yes") < text.index("backtest_run")
