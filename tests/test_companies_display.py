"""The server-side formatting of the companies rows: `display`, `derived_note`, `filing_url`."""
import datetime as dt
from decimal import Decimal

import pytest

from myopenfund_mcp.companies.display import derived_note, display_value, unit_currency
from myopenfund_mcp.companies.store import filing_url


@pytest.mark.parametrize(("value", "unit", "shown"), [
    # money: bn, M, then the plain amount; USD gets a $, other currencies their code
    (198_268_000_000, "USD", "$198.3bn"),
    (Decimal(391036000000), "USD", "$391.0bn"),
    (3_245_100_000_000, "USD", "$3,245.1bn"),  # huge stays in bn
    (512_340_000, "USD", "$512.3M"),
    (999_960_000, "USD", "$1.00bn"),  # would read 1,000.0 M: the larger tier
    (999_960, "USD", "$999,960"),
    (960_000_000, "USD", "$960.0M"),  # not promoted: it does not read 1,000.0 M
    (950_000_000, "USD", "$950.0M"),
    (999_949_999, "USD", "$999.9M"),
    (-999_960_000, "USD", "-$1.00bn"),
    (Decimal("-0"), "USD", "$0"),
    (-0.0, "%", "0.0%"),
    (1_234_000, "USD", "$1.23M"),
    (12_345, "USD", "$12,345"),
    (Decimal("0.5"), "USD", "$0.50"),
    (-12_300_000_000, "USD", "-$12.3bn"),
    (-4_200_000, "USD", "-$4.20M"),
    (2_515_000_000, "USD", "$2.52bn"),  # three significant digits: not $2.5bn next to $2.46bn
    (2_462_000_000, "USD", "$2.46bn"),
    (9_996_000_000, "USD", "$10.0bn"),
    (44_477_000_000, "USD", "$44.5bn"),
    (0, "USD", "$0"),
    (198_268_000_000, "EUR", "198.3bn EUR"),
    (512_340_000, "JPY", "512.3M JPY"),
    (12_345, "EUR", "12,345 EUR"),
    # per share and share counts
    (Decimal("6.13"), "USD/shares", "$6.13/share"),
    (Decimal("-0.42"), "USD/shares", "-$0.42/share"),
    (Decimal("4.56"), "EUR/shares", "4.56 EUR/share"),
    (15_204_137_000, "shares", "15.2bn shares"),
    (7_400_000, "shares", "7.40M shares"),
    (12_345, "shares", "12,345 shares"),
    # metric units (company-corpus's catalogue)
    (36.2149, "%", "36.2%"),
    (-3.04, "%", "-3.0%"),
    (0.0012, "%", "0.0012%"),  # non-zero but rounds to zero: 2 significant digits
    (1.8549, "x", "1.85x"),
    (0.004, "x", "0.004x"),
    (45.27, "days", "45.3 days"),
    # raw XBRL: pure stays a plain number, never a percentage
    (Decimal("0.21"), "pure", "0.21"),
    (Decimal("0.000012"), "pure", "0.000012"),
    # an unknown unit: the number and the unit
    (Decimal(1250), "employee", "1,250 employee"),
    (Decimal("12.5"), "sqft", "12.5 sqft"),
    (42, None, "42"),
])
def test_display_value(value, unit, shown):
    assert display_value(value, unit) == shown


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), Decimal("NaN"), True])
def test_display_value_is_null_without_a_finite_value(value):
    assert display_value(value, "USD") is None


def test_filing_url_is_the_edgar_folder():
    assert filing_url("0000789019", "0000789019-26-000106") == \
        "https://www.sec.gov/Archives/edgar/data/789019/000078901926000106"
    assert filing_url("789019", "0000950170-24-087843") == \
        "https://www.sec.gov/Archives/edgar/data/789019/000095017024087843"


@pytest.mark.parametrize(("cik", "accession"), [
    ("0000789019", None), ("0000789019", ""), ("0000789019", "derived"), ("0000789019", "000078901926000106"),
    (None, "0000789019-26-000106"), ("", "0000789019-26-000106"),
])
def test_filing_url_is_null_without_an_accession_or_a_cik(cik, accession):
    assert filing_url(cik, accession) is None


@pytest.mark.parametrize(("derived", "end", "note"), [
    (None, dt.date(2025, 6, 30), None),
    ("6M - Q1", dt.date(2025, 6, 30), "derived (not filed): Q2 = 6-month YTD - Q1"),
    ("9M - 6M", dt.date(2025, 9, 30), "derived (not filed): Q3 = 9-month YTD - 6-month YTD"),
    ("FY - 9M", dt.date(2025, 6, 30), "derived (not filed): Q4 = FY2025 - 9-month YTD"),
    ("FY - 9M", "2025-06-30", "derived (not filed): Q4 = FY2025 - 9-month YTD"),
    ("FY - 9M", None, "derived (not filed): Q4 = FY - 9-month YTD"),
    ("derived", dt.date(2025, 6, 30), "derived (not filed): quarter computed from year-to-date values"),
    ("H2 - X", dt.date(2025, 6, 30), "derived (not filed): H2 - X"),
    ("derived input", dt.date(2025, 6, 30),
     "rests on a derived quarter (computed from year-to-date values, not filed)"),
])
def test_derived_note(derived, end, note):
    assert derived_note({"derived": derived, "period_end": end, "unit": "USD"}) == note


def test_derived_note_of_an_ambiguous_quarter_lists_its_candidates():
    row = {"derived": "ambiguous", "period_end": dt.date(2024, 9, 30), "unit": "USD", "value": None,
           "candidates": [{"value": Decimal(1200000000), "formula": "9M - 6M"},
                          {"value": Decimal(-35000000), "formula": "FY - 9M"}]}
    assert derived_note(row) == ("disputed, no value: 2 candidates ($1.20bn = 9M - 6M; -$35.0M = FY - 9M); "
                                 "none is confirmed by the filings: give each; see candidates")


def test_derived_note_tells_close_candidates_apart_with_their_inputs():
    """Two FY - 9M candidates, 3.60 and 3.95 bn: one decimal would show $3.6bn and $4.0bn (the
    bench's ambiguous quarter); the note gives enough decimals and the 9-month input of each."""
    fy = {"frequency": "annual", "valid_date": dt.date(2025, 12, 31), "filing_ref": "0001930001-26-000043"}
    row = {"derived": "ambiguous", "period_end": dt.date(2025, 12, 31), "unit": "USD", "value": None,
           "candidates": [
               {"value": 3_600_000_000, "formula": "FY - 9M", "inputs": [fy, {
                   "frequency": "ytd9", "valid_date": dt.date(2025, 9, 27), "filing_ref": "0001930001-25-000041"}]},
               {"value": 3_950_000_000, "formula": "FY - 9M", "inputs": [fy, {
                   "frequency": "ytd9", "valid_date": "2025-09-30", "filing_ref": "0001930001-25-000042"}]}]}
    assert derived_note(row) == (
        "disputed, no value: 2 candidates ($3.60bn = FY - 9M with the 9-month YTD to 2025-09-27 from "
        "0001930001-25-000041; $3.95bn = FY - 9M with the 9-month YTD to 2025-09-30 from 0001930001-25-000042); "
        "none is confirmed by the filings: give each; see candidates")
    assert derived_note({**row, "candidates": []}) == "disputed, no value: see candidates"


def test_derived_note_of_a_metric_on_an_ambiguous_quarter_names_it():
    row = {"derived": "ambiguous input", "period_end": dt.date(2024, 12, 31), "unit": "%", "value": None,
           "ambiguous_inputs": [{"concept": "capex", "period_end": dt.date(2024, 9, 30)},
                                {"concept": "revenue", "period_end": "2024-06-30"}]}
    assert derived_note(row) == ("no value: rests on a disputed quarter (capex 2024-09-30, revenue 2024-06-30); "
                                 "see ambiguous_inputs")
    assert derived_note({**row, "ambiguous_inputs": None}) == \
        "no value: rests on a disputed quarter; see ambiguous_inputs"


def test_a_metric_takes_the_latest_filing_of_its_period():
    from myopenfund_mcp.companies.tools import _latest_filings, _metric_filing

    end, t1, t2 = dt.date(2024, 12, 31), dt.datetime(2025, 2, 1, tzinfo=dt.UTC), dt.datetime(2025, 3, 1, tzinfo=dt.UTC)

    def row(freq, accn, known):
        return {"valid_date": end, "frequency": freq, "filing_ref": accn, "known_at": known}

    rows = [row("annual", "0000000001-25-000001", t1), row("instant", "0000000001-25-000002", t2),
            row("annual", None, t2),  # no accession: never picked
            row("quarterly", "0000000001-25-000009", dt.datetime(2026, 1, 1, tzinfo=dt.UTC))]
    latest = _latest_filings(rows)
    assert _metric_filing(latest, {"period_end": end, "frequency": "annual"}) == "0000000001-25-000002"
    # another frequency's rows do not count; a tie on known_at goes to the larger accession
    tie = _latest_filings([row("annual", "0000000001-25-000003", t1), row("annual", "0000000001-25-000004", t1)])
    assert _metric_filing(tie, {"period_end": end, "frequency": "annual"}) == "0000000001-25-000004"
    # rows without known_at count only when none of the period has one
    bare = _latest_filings([row("annual", "0000000001-25-000005", None)])
    assert _metric_filing(bare, {"period_end": end, "frequency": "annual"}) == "0000000001-25-000005"
    mixed = _latest_filings([row("annual", "0000000001-25-000007", None), row("annual", "0000000001-25-000006", t1)])
    assert _metric_filing(mixed, {"period_end": end, "frequency": "annual"}) == "0000000001-25-000006"
    assert _metric_filing(latest, {"period_end": dt.date(2023, 12, 31), "frequency": "annual"}) is None


@pytest.mark.parametrize("unit, currency", [("EUR", "EUR"), ("EUR/shares", "EUR"), ("shares", None), ("%", None),
                                            ("pure", None), ("", None), (None, None)])
def test_unit_currency(unit, currency):
    assert unit_currency(unit) == currency


def test_a_ratio_never_links_to_the_other_currencys_filing():
    from myopenfund_mcp.companies.tools import _latest_filings_in, _metric_filing

    end, old, new = dt.date(2022, 12, 31), "0000000001-23-000001", "0000000001-24-000001"

    def row(freq, unit, accn, day=end):
        return {"valid_date": day, "frequency": freq, "unit": unit, "filing_ref": accn,
                "known_at": dt.datetime(int("20" + accn[11:13]), 3, 1, tzinfo=dt.UTC)}

    # the EUR year has no balance in EUR: neither the USD balance nor the share count dates its ratios
    rows = [row("annual", "EUR", old), row("instant", "USD", new), row("annual", "shares", new)]
    metric = {"period_end": end, "frequency": "annual"}
    assert _metric_filing(_latest_filings_in(rows, "EUR"), metric) == old
    assert _metric_filing(_latest_filings_in(rows, "USD"), metric) == new
    assert _metric_filing(_latest_filings_in(rows[2:], "EUR"), metric) == new  # nothing else: better than no link
