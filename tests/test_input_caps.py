"""Every list input of every tool is bounded in the schema (deep review 2026-12-03, TASK-16): a client
cannot make the server validate or hold an unbounded list before the tool's own checks run."""

from __future__ import annotations

import pytest
from fakes import FakeVaultReader
from fastmcp import Client
from fastmcp.exceptions import ToolError
from test_filings_tools import FakeIndexer, _server
from test_market_tools import _factory
from test_skills_serving import _ListingOnlyStore

from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import build_server

pytestmark = pytest.mark.anyio


def _servers():
    yield _server(FakeIndexer())  # companies (live) and filings
    yield build_server(Settings(), vault_reader=FakeVaultReader(), companies_store=_ListingOnlyStore(),
                       market_adapter=_factory())  # vault, datasets, market


def _arrays(schema: dict, path: str):
    """(path, array schema) of every array in a property schema, through anyOf/oneOf."""
    if schema.get("type") == "array":
        yield path, schema
    if schema.get("type") == "object" or "additionalProperties" in schema:
        yield path + "{}", schema  # a dict input: bounded in keys, its values walked
    for key in ("anyOf", "oneOf", "allOf"):
        for i, sub in enumerate(schema.get(key, [])):
            yield from _arrays(sub, f"{path}/{key}{i}")
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            yield from _arrays(schema[key], f"{path}/{key}")


async def _array_inputs():
    found = []
    for server in _servers():
        async with Client(server) as c:
            for tool in await c.list_tools():
                for name, prop in tool.inputSchema.get("properties", {}).items():
                    found += [(f"{tool.name}.{p}", a) for p, a in _arrays(prop, name)]
    return found


async def test_every_list_input_has_a_maximum_size_and_bounded_strings():
    arrays = await _array_inputs()
    names = {p.split("/")[0] for p, _ in arrays}
    # the lists the review named, so the test cannot pass on an empty listing
    assert {"companies_facts.companies", "companies_facts.tags", "companies_fundamentals.concepts",
            "companies_fundamentals.metrics", "companies_filings.forms", "datasets_read_asof.columns",
            "companies_fetch_filings.forms", "companies_search_filings.companies", "market_prices.instruments",
            "datasets_read_asof.filters", "datasets_export_csv.filters",
            } <= names, names
    unbounded = [p for p, a in arrays if not p.endswith("{}") and "maxItems" not in a]
    unbounded += [p for p, a in arrays if p.endswith("{}") and "maxProperties" not in a]
    assert not unbounded, unbounded
    loose = [p for p, a in arrays if a.get("items", {}).get("type") == "string" and "maxLength" not in a["items"]]
    loose += [p for p, a in arrays if p.endswith("{}") and "maxLength" not in a.get("propertyNames", {})]
    assert not loose, loose


async def test_a_list_over_its_cap_is_refused_before_the_tool_runs():
    indexer = FakeIndexer()
    async with Client(_server(indexer)) as c:
        with pytest.raises(ToolError):
            await c.call_tool("companies_facts", {"companies": ["MSFT"], "tags": ["us-gaap:Revenues"] * 10_000})
        with pytest.raises(ToolError):
            await c.call_tool("companies_search_filings", {"query": "capex", "companies": ["MSFT"],
                                                           "forms": ["x" * 10_000]})
    assert indexer.calls == []


# --- server_info names the versions of the libraries that build the answers ----------------------------


async def test_server_info_lists_the_installed_library_versions():
    import importlib.metadata as md

    from myopenfund_mcp.server import LIBRARIES

    async with Client(build_server(Settings(), vault_reader=FakeVaultReader())) as c:
        info = (await c.call_tool("server_info", {})).data
    libraries = info["libraries"]
    assert set(libraries) == set(LIBRARIES)
    assert {"myopenfund-company-corpus", "myopenfund-open-data-store", "myopenfund-market-data",
            "myopenfund-rag-engine", "myopenfund-vault-query", "fastmcp"} <= set(LIBRARIES)
    for name, version in libraries.items():
        try:
            assert version == md.version(name)
        except md.PackageNotFoundError:
            assert version is None
