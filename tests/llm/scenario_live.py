"""A fake SEC for the scenario tests: real company-corpus catalogues over fixture companies.

`FakeLive`'s own catalogues hold one concept (`revenue`) and one metric, so a tool call naming any
other concept answers `[unknown_concept]`, which no real server does. `ScenarioLive` serves the real
catalogues and the real period summaries (company-corpus), over the rows each `FixtureCompany` holds.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from company_corpus.live.filings import FilingRef
from source_fakes import FakeLive, entity

from myopenfund_mcp.companies.store import StoreBadArgument, _concept_catalog, _metric_catalog

CAPEX_TAG = "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"
REVENUE_TAG = "us-gaap:Revenues"


@dataclass(frozen=True)
class FixtureCompany:
    """One issuer: its selection rows (`concept_rows`, the shape of `source_fakes.concept_row`) and the
    `fundamentals` vintages they came from (`fact_rows`, the shape of `source_fakes.fact`)."""

    cik: str
    name: str
    ticker: str
    fiscal_year_end: tuple[int, int]  # (month, day)
    concept_rows: tuple[dict, ...]
    fact_rows: tuple[dict, ...]


def annual_company(cik: str, name: str, ticker: str, fiscal_year_end: tuple[int, int],
                   annual: Mapping[dt.date, Mapping[str, int]], filed: Mapping[dt.date, dt.date]) -> FixtureCompany:
    """A company from its annual figures: `annual[period end] = {"capex": ..., "revenue": ...}`; `filed[period end]`
    is the day its 10-K was accepted."""
    tags = {"capex": CAPEX_TAG, "revenue": REVENUE_TAG}
    selected, facts = [], []
    for end, values in annual.items():
        known = dt.datetime.combine(filed[end], dt.time(21, 0), tzinfo=dt.UTC)
        accession = f"{int(cik):010d}-{filed[end].year % 100:02d}-000001"
        for concept, value in values.items():
            selected.append({
                "entity_scheme": "cik", "entity_value": cik, "valid_date": end, "frequency": "annual",
                "concept": concept, "value": Decimal(value), "unit": "USD", "original_tag": tags[concept],
                "filing_ref": accession, "source_doc_id": None, "known_at": known, "location": "statement",
                "on_statement": True, "conflict": False, "dictionary_version": "2.1.0",
            })
            facts.append({
                "entity_scheme": "cik", "entity_value": cik, "original_tag": tags[concept],
                "frequency": "annual", "valid_date": end, "value": value, "unit": "USD",
                "filing_ref": accession, "known_at": known, "batch_id": "b1",
            })
    return FixtureCompany(cik, name, ticker, fiscal_year_end, tuple(selected), tuple(facts))


MSFT_FIXTURE = annual_company(
    "0000789019", "MICROSOFT CORP", "MSFT", (6, 30),
    {dt.date(2023, 6, 30): {"capex": 28_107_000_000, "revenue": 211_915_000_000},
     dt.date(2024, 6, 30): {"capex": 44_477_000_000, "revenue": 245_122_000_000}},
    {dt.date(2023, 6, 30): dt.date(2023, 7, 27), dt.date(2024, 6, 30): dt.date(2024, 7, 30)})
GOOGL_FIXTURE = annual_company(
    "0001652044", "Alphabet Inc.", "GOOGL", (12, 31),
    {dt.date(2023, 12, 31): {"capex": 32_251_000_000, "revenue": 307_394_000_000},
     dt.date(2024, 12, 31): {"capex": 52_535_000_000, "revenue": 350_018_000_000}},
    {dt.date(2023, 12, 31): dt.date(2024, 1, 30), dt.date(2024, 12, 31): dt.date(2025, 2, 4)})


#: The natural key of the `fundamentals` dataset: a vintage hides the older ones of the same key.
_NATURAL_KEY = ("entity_scheme", "entity_value", "original_tag", "frequency", "valid_date")


def refs_from_fixtures(companies: Sequence[FixtureCompany]) -> dict[str, list[FilingRef]]:
    """cik -> the 10-Ks the fixtures were filed in (newest first): one source of truth for the accession
    and filed date of each period, so `ScenarioLive`'s `filing_ref`s and the indexed filings agree."""
    refs: dict[str, list[FilingRef]] = {}
    for company in companies:
        periods = {r["valid_date"]: (r["filing_ref"], r["known_at"].date()) for r in company.fact_rows}
        refs[company.cik] = [
            FilingRef(cik=company.cik, accession=accession, form="10-K", report_date=end, filed=filed,
                      accepted=None, primary_document="annual.htm",
                      url=f"https://www.sec.gov/Archives/edgar/data/{int(company.cik)}/{accession.replace('-', '')}",
                      doc_id=f"sec-{accession}")
            for end, (accession, filed) in sorted(periods.items(), reverse=True)]
    return refs


def _known(rows, as_of):
    return [dict(r) for r in rows if as_of is None or r["known_at"] <= as_of]


class ScenarioLive(FakeLive):
    """`FakeLive` over fixture companies, with company-corpus's real concept and metric catalogues and summaries."""

    def __init__(self, companies: Sequence[FixtureCompany], *, refs: Mapping[str, list[FilingRef]] | None = None):
        super().__init__(refs=refs if refs is not None else {})
        self.companies = {c.cik: c for c in companies}

    def entities(self) -> list[dict]:
        self._enter("entities")
        return [entity(c.cik, c.name, c.ticker) for c in self.companies.values()] + [dict(r) for r in self.known]

    def concept_catalog(self) -> list[dict]:
        return [dict(c) for c in _concept_catalog()]

    def metric_catalog(self) -> list[dict]:
        return [dict(m) for m in _metric_catalog()]

    def read(self, dataset, *, as_of, filters, columns, limit, vintages=False, budget_s=None) -> list[dict]:
        cik = filters["entity_value"][0]
        self._enter(f"read:{dataset}", cik)
        self.budgets.append(budget_s)
        company = self.companies.get(cik)
        if dataset != "fundamentals" or company is None:
            return []
        rows = _known(company.fact_rows, as_of)
        if not vintages:  # the newest vintage per natural key, as the real source's read
            newest: dict[tuple, dict] = {}
            for r in rows:
                key = tuple(r[k] for k in _NATURAL_KEY)
                if key not in newest or r["known_at"] > newest[key]["known_at"]:
                    newest[key] = r
            rows = list(newest.values())
        rows = [r for r in rows if all(r.get(k) in v for k, v in filters.items() if k in r)]
        return rows if limit is None else rows[:limit]

    def concept_rows(self, cik, as_of, *, period_from=None, period_to=None, budget_s=None):
        self._enter("concept_rows", cik)
        self.periods.append((period_from, period_to))
        self.budgets.append(budget_s)
        company = self.companies.get(cik)
        if company is None:
            return [], []
        return _known(company.concept_rows, as_of), _known(company.fact_rows, as_of)

    def summaries(self, cik, name, rows, vintages) -> list:
        from company_corpus.concepts.store_summaries import summaries_from_rows

        self._enter("summaries", cik)
        try:
            return summaries_from_rows(rows, company=name or cik, sector_known=False, vintages=vintages, q4_rule="ytd9")
        except ValueError as exc:
            raise StoreBadArgument(str(exc)) from None
