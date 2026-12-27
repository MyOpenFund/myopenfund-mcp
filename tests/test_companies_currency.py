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
        "Liabilities": {"USD": [_balance(2_000_000_000, 2022, F23), _balance(2_100_000_000, 2023, F23)]},
        # a share count has no currency, and the USD filing gives the EUR years' again
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"shares": [
            _flow(10_000_000, 2022, F22), _flow(10_000_000, 2022, F23), _flow(11_000_000, 2023, F23)]},
    })


#: semiannual in EUR, then quarters in USD: the half-year and the (comparative) quarter that end on
#: 2022-06-30 are published in two currencies
H1, FY, Q2, FY2 = "0000000088-22-000001", "0000000088-23-000001", "0000000088-23-000002", "0000000088-24-000001"
MIXCO = "0000000088"
MIX_FILINGS = [
    (FY2, "2024-03-01T12:00:00.000Z", "10-K", "2024-03-01", "2023-12-31"),
    (Q2, "2023-08-10T12:00:00.000Z", "10-Q", "2023-08-10", "2023-06-30"),
    (FY, "2023-03-01T12:00:00.000Z", "10-K", "2023-03-01", "2022-12-31"),
    (H1, "2022-08-10T12:00:00.000Z", "10-Q", "2022-08-10", "2022-06-30"),
]


def _mix(val, start, end, accn):
    form, filed = next((f[2], f[3]) for f in MIX_FILINGS if f[0] == accn)
    return point(val, end, start=start, accn=accn, form=form, filed=filed, fy=int(end[:4]))


def _mix_facts() -> dict:
    def flows(scale):
        return {"EUR": [_mix(500 * scale, "2022-01-01", "2022-06-30", H1), _mix(1000 * scale, "2022-01-01", "2022-12-31", FY)],
                "USD": [_mix(280 * scale, "2022-04-01", "2022-06-30", Q2), _mix(290 * scale, "2023-01-01", "2023-03-31", Q2),
                        _mix(300 * scale, "2023-04-01", "2023-06-30", Q2), _mix(1300 * scale, "2023-01-01", "2023-12-31", FY2)]}
    return companyfacts(MIXCO, "MIXCO NV", {
        REV: flows(1_000_000), "NetIncomeLoss": flows(100_000),
        "Assets": {"EUR": [_mix(5_000_000_000, None, "2022-06-30", H1)],
                   "USD": [_mix(5_400_000_000, None, "2022-06-30", Q2), _mix(6_000_000_000, None, "2023-12-31", FY2)]},
        "Liabilities": {"USD": [_mix(2_400_000_000, None, "2022-06-30", Q2)]},
    })


#: an IFRS filer whose only capex line is the broad one (intangibles and investment property included)
IFRSCO, IFRS_K = "0000000099", "0000000099-24-000001"
BROAD = "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets"


def _ifrs_facts() -> dict:
    def flow(val):
        return {"label": "x", "units": {"USD": [_flow(val, 2023, F23) | {"accn": IFRS_K}]}}

    out = companyfacts(IFRSCO, "IFRSCO PLC", {})
    out["facts"] = {"ifrs-full": {BROAD: flow(300_000_000), "CashFlowsFromUsedInOperatingActivities": flow(500_000_000)}}
    return out


@pytest.fixture
def ask():
    listed = {**tickers_file(), "77": {"cik_str": int(EURCO), "ticker": "EURC", "title": "EURCO NV"},
              "88": {"cik_str": int(MIXCO), "ticker": "MIXC", "title": "MIXCO NV"},
              "99": {"cik_str": int(IFRSCO), "ticker": "IFRC", "title": "IFRSCO PLC"}}
    served = {**routes(), TICKERS_URL: json.dumps(listed).encode(),
              SUBMISSIONS_URL.format(cik=EURCO): json.dumps(submissions_main(
                  EURCO, name="EURCO NV", tickers=("EURC",), filings=FILINGS)).encode(),
              COMPANYFACTS_URL.format(cik=EURCO): json.dumps(_facts()).encode(),
              SUBMISSIONS_URL.format(cik=MIXCO): json.dumps(submissions_main(
                  MIXCO, name="MIXCO NV", tickers=("MIXC",), filings=MIX_FILINGS)).encode(),
              COMPANYFACTS_URL.format(cik=MIXCO): json.dumps(_mix_facts()).encode(),
              SUBMISSIONS_URL.format(cik=IFRSCO): json.dumps(submissions_main(
                  IFRSCO, name="IFRSCO PLC", tickers=("IFRC",), filings=[(IFRS_K, *FILINGS[0][1:])])).encode(),
              COMPANYFACTS_URL.format(cik=IFRSCO): json.dumps(_ifrs_facts()).encode()}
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
    assert res["dictionary_version"] == "3.1.0"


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


async def test_a_share_count_has_no_currency_and_does_not_date_a_ratio(ask):
    """The EUR year's share count comes from the later USD filing; its ratios still link to the EUR one."""
    res = await ask(metrics=["net_margin", "roa"], frequency="annual", period_from="2022-01-01", period_to="2022-12-31")
    (shares,) = [r for r in res["rows"] if r["key"] == "wavg_shares_diluted"]
    assert shares["currency"] is None and shares["filing_ref"] == F23
    metrics = [r for r in res["rows"] if r["kind"] == "metric"]
    assert {r["key"] for r in metrics} == {"net_margin", "roa"}
    assert {r["filing_url"][-18:] for r in metrics} == {F22.replace("-", "")}


async def test_balances_on_a_date_two_currencies_share_follow_the_period_asked_for(ask):
    half = await ask(companies=[MIXCO], metrics=["net_margin"], frequency="semiannual", period_from="2022-01-01")
    assert {r["currency"] for r in half["rows"]} == {"EUR"}
    assert _values(half, "assets", "concept") == {"2022": (5_000_000_000, "EUR")}
    assert [d["concepts"] for d in half["currency_dropped"]] == [["liabilities"]]
    (margin,) = [r for r in half["rows"] if r["kind"] == "metric"]
    assert margin["filing_url"].endswith(H1.replace("-", ""))
    quarter = await ask(companies=[MIXCO], concepts=["assets"], frequency="quarterly", period_to="2022-12-31")
    assert _values(quarter, "assets", "concept") == {"2022": (5_400_000_000, "USD")}


async def test_balance_sheet_values_alone_name_what_is_restated_and_dropped(ask):
    res = await ask(frequency="instant", include_restated=True)
    assert _values(res, "assets", "restated_concept") == {"2022": (5_500_000_000, "USD")}
    assert [(p["period_end"], p["restated_currency"]) for p in res["restated_periods"]] == [("2022-12-31", "USD")]
    # balances only: the dropped operating income is not a balance-sheet value
    assert [(d["period_end"], d["concepts"]) for d in res["currency_dropped"]] == [("2022-12-31", ["liabilities"])]


async def test_one_currency_nothing_to_say(ask):
    res = await ask(companies=["AAPL"], metrics="all", include_restated=True, period_to="2024-12-31")
    assert res["restated_periods"] == res["currency_dropped"] == []
    assert res["rows"] and {r["currency"] for r in res["rows"]} == {"USD"}


async def test_a_capex_from_a_broader_line_says_so_with_the_ratios_on_it(ask):
    """company-corpus fills an IFRS capex from a line that also holds intangibles: without the mark it would
    read as an ordinary capex."""
    res = await ask(companies=[IFRSCO], metrics="all", frequency="annual")
    marked = {r["key"] for r in res["rows"] if r.get("broad_definition")}
    (capex,) = [r for r in res["rows"] if r["key"] == "capex"]
    assert capex["value"] == 300_000_000 and capex["broad_definition"] is True
    assert "capex" in marked and any(r["kind"] == "metric" for r in res["rows"] if r["key"] in marked)
    assert capex["display"] == "$300.0M (broad definition)"  # skills copy it as is into tables
    assert {r["key"] for r in res["rows"] if (r["display"] or "").endswith("(broad definition)")} == marked
    # absent, not false, on every other row
    assert [r["key"] for r in res["rows"] if "broad_definition" in r and r["key"] not in marked] == []
    plain = {r["key"] for r in res["rows"] if "broad_definition" not in r}
    assert "cfo" in plain and "free_cash_flow" in marked
