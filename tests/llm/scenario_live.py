"""A fake SEC for the scenario tests: real company-corpus catalogues over fixture companies.

`FakeLive`'s own catalogues hold one concept (`revenue`) and one metric, so a tool call naming any
other concept answers `[unknown_concept]`, which no real server does. `ScenarioLive` serves the real
catalogues and the real period summaries (company-corpus), over the rows each `FixtureCompany` holds.

Two kinds of fixture company: `annual_company` gives precomputed selection rows (annual figures only);
`filer` gives `fundamentals` rows as the producer stores them (quarters, year-to-date, restatements as
later vintages of the same key, filings with no acceptance time) and its statement positions, and
`ScenarioLive` runs company-corpus's real selection on them at each `as_of`, as the live SEC source does.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from company_corpus.live.filings import FilingRef
from source_fakes import FakeLive, entity

from myopenfund_mcp.companies.store import (
    StoreBadArgument,
    _concept_catalog,
    _metric_catalog,
    fallback_acceptance,
)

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
    #: `filing_statements` rows; set (by `filer`) = `concept_rows` is unused and the real selection runs
    #: on the `fact_rows` known at each `as_of`
    positions: tuple[dict, ...] | None = None
    #: the company's filings at SEC; None = one 10-K per annual period of `fact_rows` (`refs_from_fixtures`)
    filings: tuple[FilingRef, ...] | None = None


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


#: The natural key of the `fundamentals` dataset (open-data-store's contract): a vintage hides the older
#: ones of the same key. `annual_company` rows carry no basis nor source_code (None for all of them).
_NATURAL_KEY = ("entity_scheme", "entity_value", "original_tag", "frequency", "valid_date", "basis", "source_code")


def sec_filing(cik: str, accession: str, form: str, report_date: dt.date, filed: dt.date,
               accepted: dt.datetime | None) -> FilingRef:
    """A filing at SEC as company-corpus lists it; `accepted` None = EDGAR gave no acceptance time."""
    return FilingRef(cik=cik, accession=accession, form=form, report_date=report_date, filed=filed,
                     accepted=accepted, primary_document=f"{form.lower().replace('/', '')}.htm",
                     url=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}",
                     doc_id=f"sec-{accession}")


def known_at(ref: FilingRef) -> dt.datetime:
    """The `known_at` the producer stores for a filing's facts: its acceptance time, or the fallback
    (23:59:59 New York on the filing day) when EDGAR gave none."""
    return ref.accepted or fallback_acceptance(ref.filed)


def filed_fact(ref: FilingRef, tag: str, end: dt.date, value: int | str, *, start: dt.date | None = None,
               frequency: str = "annual", unit: str = "USD") -> dict:
    """One `fundamentals` row as the producer writes it (open-data-store's FUNDAMENTALS shape), filed in
    `ref`. A duration needs its `start`; an 'instant' has none."""
    if (frequency == "instant") != (start is None):
        raise ValueError("an instant has no start; a duration needs one")
    return {"entity_scheme": "cik", "entity_value": ref.cik, "original_tag": tag, "period_start": start,
            "frequency": frequency, "fiscal_year": None, "basis": "consolidated", "value": Decimal(value),
            "unit": unit, "extraction_method": "xbrl_filed", "confidence": None, "source_page": None,
            "filing_ref": ref.accession, "valid_date": end, "known_at": known_at(ref),
            "known_at_kind": "published", "source_code": "sec", "source_doc_id": None}


def _statement_of_tag() -> dict[str, str]:
    from company_corpus.concepts.dictionary import load_dictionary

    d = load_dictionary()
    return {tag: d.concepts[e.concept].statement for t in d.tables for e in t.entries.values()
            for tag in e.all_tags}


def filer(cik: str, name: str, ticker: str, fiscal_year_end: tuple[int, int], filings: Sequence[FilingRef],
          facts: Sequence[dict]) -> FixtureCompany:
    """A company from its filings and the facts filed in them (`filed_fact`). Each fact's tag gets its
    statement position in its filing (the dictionary concept's statement), so the selection places it
    'statement' as on a real filing."""
    by_accession = {f.accession: f for f in filings}
    statement = _statement_of_tag()
    positions = {}
    for r in facts:
        ref = by_accession[r["filing_ref"]]  # a fact names one of the company's filings
        tag = r["original_tag"]
        positions[(ref.accession, tag)] = {
            "entity_scheme": "cik", "entity_value": cik, "filing_ref": ref.accession,
            "statement": statement.get(tag, "IS"), "tag": tag.split(":", 1)[1], "tag_version": "us-gaap/2024",
            "plabel": tag, "valid_date": ref.report_date, "known_at": known_at(ref), "known_at_kind": "published",
            "source_code": "sec", "source_doc_id": None}
    return FixtureCompany(cik, name, ticker, fiscal_year_end, (), tuple(facts), tuple(positions.values()),
                          tuple(filings))


def refs_from_fixtures(companies: Sequence[FixtureCompany]) -> dict[str, list[FilingRef]]:
    """cik -> the 10-Ks the fixtures were filed in (newest first): one source of truth for the accession
    and filed date of each period, so `ScenarioLive`'s `filing_ref`s and the indexed filings agree."""
    refs: dict[str, list[FilingRef]] = {}
    for company in companies:
        if company.filings is not None:
            refs[company.cik] = sorted(company.filings, key=lambda f: (f.report_date, f.filed), reverse=True)
            continue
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
                key = tuple(r.get(k) for k in _NATURAL_KEY)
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
        facts = _known(company.fact_rows, as_of)
        if company.positions is None:
            return _known(company.concept_rows, as_of), facts
        if not facts:
            return [], []
        import pyarrow as pa
        from company_corpus.concepts.selection import run_selection
        from open_data_store.contracts.standard import FILING_STATEMENTS, FUNDAMENTALS

        selected = run_selection(pa.Table.from_pylist(facts, schema=FUNDAMENTALS.schema),
                                 pa.Table.from_pylist(_known(company.positions, as_of),
                                                      schema=FILING_STATEMENTS.schema))
        return selected, facts

    def summaries(self, cik, name, rows, vintages) -> list:
        from company_corpus.concepts.store_summaries import summaries_from_rows

        self._enter("summaries", cik)
        try:
            return summaries_from_rows(rows, company=name or cik, sector_known=False, vintages=vintages, q4_rule="ytd9")
        except ValueError as exc:
            raise StoreBadArgument(str(exc)) from None
