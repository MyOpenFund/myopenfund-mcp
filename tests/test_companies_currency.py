"""companies_fundamentals when a company changes the currency it reports in (company-corpus 0.7.0):
each period in the currency it was first published in, the filer's own restated figures on request."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from fastmcp import Client
from live_fixture import (
    COMPANYFACTS_URL,
    REV,
    SUBMISSIONS_URL,
    TICKERS_URL,
    FakeSec,
    companyfacts,
    point,
    routes,
    submissions_main,
    tickers_file,
)

from myopenfund_mcp.companies.live import LiveSource
from myopenfund_mcp.config import Settings
from myopenfund_mcp.server import build_server

pytestmark = pytest.mark.anyio

EURCO = "0000000077"
F21, F22, F23 = "0000000077-22-000001", "0000000077-23-000001", "0000000077-24-000001"
FILINGS = [  # newest first; the FY2023 20-F is the first in USD and restates FY2022
    (F23, "2024-03-01T12:00:00.000Z", "20-F", "2024-03-01", "2023-12-31"),
    (F22, "2023-03-01T12:00:00.000Z", "20-F", "2023-03-01", "2022-12-31"),
    (F21, "2022-03-01T12:00:00.000Z", "20-F", "2022-03-01", "2021-12-31"),
]
FILED = {F21: "2022-03-01", F22: "2023-03-01", F23: "2024-03-01"}


def _flow(val, year, accn):
    return point(val, f"{year}-12-31", start=f"{year}-01-01", accn=accn, form="20-F", filed=FILED[accn], fy=year)


def _balance(val, year, accn):
    return point(val, f"{year}-12-31", accn=accn, form="20-F", filed=FILED[accn], fy=year)


def _facts() -> dict:
    return companyfacts(EURCO, "EURCO NV", {
        REV: {"EUR": [_flow(900_000_000, 2021, F21), _flow(1_000_000_000, 2022, F22)],
              "USD": [_flow(1_100_000_000, 2022, F23), _flow(1_300_000_000, 2023, F23)]},
        "NetIncomeLoss": {"EUR": [_flow(90_000_000, 2021, F21), _flow(100_000_000, 2022, F22)],
                          "USD": [_flow(121_000_000, 2022, F23), _flow(130_000_000, 2023, F23)]},
        # given for FY2022 in USD only: a value the EUR series cannot show
        "OperatingIncomeLoss": {"USD": [_flow(200_000_000, 2022, F23), _flow(220_000_000, 2023, F23)]},
        "Assets": {"EUR": [_balance(5_000_000_000, 2022, F22)],
                   "USD": [_balance(5_500_000_000, 2022, F23), _balance(6_000_000_000, 2023, F23)]},
    })


@pytest.fixture
def ask():
    listed = {**tickers_file(), "77": {"cik_str": int(EURCO), "ticker": "EURC", "title": "EURCO NV"}}
    served = {**routes(), TICKERS_URL: json.dumps(listed).encode(),
              SUBMISSIONS_URL.format(cik=EURCO): json.dumps(submissions_main(
                  EURCO, name="EURCO NV", tickers=("EURC",), filings=FILINGS)).encode(),
              COMPANYFACTS_URL.format(cik=EURCO): json.dumps(_facts()).encode()}
    settings = Settings(companies_source="sec", sec_contact="test@example.invalid", sec_call_budget_s=20)
    live = LiveSource(FakeSec(served), settings, now=lambda: datetime(2026, 11, 25, tzinfo=UTC))

    async def call(**args):
        async with Client(build_server(settings, companies_live=live)) as c:
            return (await c.call_tool("companies_fundamentals", {
                "companies": [EURCO], "period_from": "2021-01-01", "period_to": "2023-12-31", **args})).data

    yield call
    live.close()


def _values(res, key, kind):
    return {r["period_end"][:4]: (r["value"], r["currency"]) for r in res["rows"] if (r["key"], r["kind"]) == (key, kind)}


async def test_each_period_is_in_the_currency_it_was_first_published_in(ask):
    res = await ask(metrics="all", frequency="annual")
    assert _values(res, "revenue", "concept") == {
        "2021": (900_000_000, "EUR"), "2022": (1_000_000_000, "EUR"), "2023": (1_300_000_000, "USD")}
    assert _values(res, "assets", "concept") == {"2022": (5_000_000_000, "EUR"), "2023": (6_000_000_000, "USD")}
    margins = _values(res, "net_margin", "metric")  # a ratio has no currency in its unit: the row says it
    assert {y: c for y, (_, c) in margins.items()} == {"2021": "EUR", "2022": "EUR", "2023": "USD"}
    assert margins["2022"][0] == pytest.approx(10.0)
    assert res["dictionary_version"] == "3.0.0"


async def test_restated_rows_come_only_when_asked_and_apart(ask):
    plain = await ask(metrics="all", frequency="annual")
    assert {r["kind"] for r in plain["rows"]} == {"concept", "metric"}
    # without the argument the answer says they exist
    assert plain["restated_periods"] == [{
        "cik": EURCO, "name": "EURCO NV", "period_end": "2022-12-31", "frequency": "annual", "currency": "EUR",
        "restated_currency": "USD"}]
    res = await ask(metrics="all", frequency="annual", include_restated=True)
    assert [r for r in res["rows"] if not r["kind"].startswith("restated_")] == plain["rows"]
    assert _values(res, "revenue", "restated_concept") == {"2022": (1_100_000_000, "USD")}
    assert _values(res, "assets", "restated_concept") == {"2022": (5_500_000_000, "USD")}
    assert _values(res, "net_margin", "restated_metric") == {"2022": (pytest.approx(11.0), "USD")}
    for r in res["rows"]:
        if r["kind"].startswith("restated_"):  # the filing that restated, not the first one
            assert r["filing_url"].endswith(F23.replace("-", ""))
        if r["kind"] == "restated_concept":
            assert (r["period_accession"], r["period_published"]) == (F23, "2024-03-01")
        if (r["kind"], r["period_end"]) == ("metric", "2022-12-31"):
            assert r["filing_url"].endswith(F22.replace("-", ""))


async def test_restated_rows_follow_the_filters(ask):
    res = await ask(concepts=["revenue"], metrics=["net_margin"], include_restated=True)
    assert {(r["key"], r["kind"]) for r in res["rows"]} == {
        ("revenue", "concept"), ("net_margin", "metric"), ("revenue", "restated_concept"),
        ("net_margin", "restated_metric")}
    res = await ask(concepts=["revenue"], include_restated=True, period_from="2023-01-01")
    assert [r["kind"] for r in res["rows"]] == ["concept"] and res["restated_periods"] == []


async def test_a_restatement_is_unknown_before_it_was_filed(ask):
    res = await ask(concepts=["revenue"], include_restated=True, as_of="2023-06-30")
    assert _values(res, "revenue", "concept") == {"2021": (900_000_000, "EUR"), "2022": (1_000_000_000, "EUR")}
    assert {r["kind"] for r in res["rows"]} == {"concept"}
    assert res["restated_periods"] == res["currency_dropped"] == []


async def test_a_concept_filed_only_in_another_currency_is_named(ask):
    res = await ask(concepts=["operating_income"], frequency="annual")
    assert _values(res, "operating_income", "concept") == {"2023": (220_000_000, "USD")}
    assert res["currency_dropped"] == [{
        "cik": EURCO, "name": "EURCO NV", "period_end": "2022-12-31", "frequency": "annual", "currency": "EUR",
        "concepts": ["operating_income"]}]
    # the filter applies to it too: nothing asked for is missing here
    assert (await ask(concepts=["revenue"], frequency="annual"))["currency_dropped"] == []


async def test_a_row_without_money_has_no_currency_and_one_currency_nothing_to_say(ask):
    res = await ask(companies=["AAPL"], metrics="all", include_restated=True, period_to="2024-12-31")
    assert res["restated_periods"] == res["currency_dropped"] == []
    assert res["rows"] and {r["currency"] for r in res["rows"]} == {"USD"}
