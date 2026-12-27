"""The live source: the store's method set computed from SEC (a fake one), offline."""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, date, datetime, timedelta

import pytest
import requests
from company_corpus.live.sec import SecClient, SecHttpError, SecRefused, SecUnavailable
from live_fixture import (
    AAPL,
    AAPL_E24,
    AAPL_FILINGS,
    AAPL_FORMER,
    AAPL_K23,
    AAPL_K24,
    AAPL_Q24,
    AAPL_REVENUE_FY2024,
    ARCHIVES,
    COMPANYFACTS_URL,
    MSFT,
    MSFT_K23,
    MSFT_K24,
    MSFT_Q1_OTHER_REVENUES,
    MSFT_Q3_REVENUE,
    MSFT_Q24_1,
    MSFT_Q24_3,
    MSFT_Q25,
    MSFT_REVENUE_FY2024,
    MSFT_YTD9_OTHER_REVENUES,
    MSFT_YTD9_REVENUE,
    NOFACTS,
    REV,
    SUBMISSIONS_URL,
    TICKERS_URL,
    FakeSec,
    routes,
    submissions_main,
)

from myopenfund_mcp.companies import resolve
from myopenfund_mcp.companies.live import LiveClosed, LiveDataError, LiveSource, NoFacts, Warming, _own
from myopenfund_mcp.companies.store import StoreBadArgument, StoreUnknownDataset
from myopenfund_mcp.config import Settings
from myopenfund_mcp.live.cache import DiskCache, cache_key
from myopenfund_mcp.live.sec import CachedSec

NOW = datetime(2026, 11, 25, 12, tzinfo=UTC)
TAG = f"us-gaap:{REV}"  # original_tag as stored
LATER = datetime(2026, 1, 1, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _settings(**kw) -> Settings:
    return Settings(**{"sec_call_budget_s": 5, "companies_max_concurrency": 2, **kw})


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make(clock):
    made = []

    def _make(sec=None, *, now=NOW, **kw):
        src = LiveSource(sec or FakeSec(), _settings(**kw), clock=clock, now=lambda: now)
        made.append(src)
        return src

    yield _make
    for src in made:
        src.close()


def _folder(cik: str, accn: str) -> str:
    return ARCHIVES.format(cik_int=int(cik), acc_nodash=accn.replace("-", ""))


def _annual_revenue(rows, day):
    return [
        r for r in rows if r["concept"] == "revenue" and r["frequency"] == "annual" and r["valid_date"] == day
    ]


# --- the corpus's own computation ----------------------------------------------------------------
def test_apple_fy2024_revenue_through_concept_rows_and_summaries(make):
    src = make()
    rows, vintages = src.concept_rows(AAPL, LATER)
    rev = _annual_revenue(rows, date(2024, 9, 28))
    assert len(rev) == 1 and rev[0]["value"] == AAPL_REVENUE_FY2024
    assert rev[0]["original_tag"] == TAG and rev[0]["filing_ref"] == AAPL_K24
    assert all(v["entity_value"] == AAPL for v in vintages)
    assert len([v for v in vintages if v["original_tag"] == TAG]) == 4  # re-reported FY2023 kept
    summaries = src.summaries(AAPL, "Apple Inc.", rows, vintages)
    fy = [s for s in summaries if s.period_end == date(2024, 9, 28) and s.frequency == "annual"]
    assert len(fy) == 1 and fy[0].values["revenue"]["value"] == AAPL_REVENUE_FY2024
    assert fy[0].company == "Apple Inc."
    net_margin = fy[0].derived["net_margin"]
    assert net_margin["value"] == pytest.approx(100 * 93736000000 / AAPL_REVENUE_FY2024)  # percent
    assert net_margin["sector_relevant"] is True  # not sector-sensitive (sector unknown, as in the store)


def test_recorded_positions_place_microsoft_revenue_on_its_statement(make):
    rows, _ = make().concept_rows(MSFT, LATER)
    rev = _annual_revenue(rows, date(2024, 6, 30))
    assert len(rev) == 1 and rev[0]["value"] == MSFT_REVENUE_FY2024
    assert rev[0]["location"] == "statement" and rev[0]["filing_ref"] == MSFT_K24


def test_concept_rows_as_of_before_a_filing_ignore_it(make):
    rows, vintages = make().concept_rows(AAPL, datetime(2024, 1, 1, tzinfo=UTC))
    assert _annual_revenue(rows, date(2024, 9, 28)) == []
    assert {v["filing_ref"] for v in vintages} == {AAPL_K23}


def test_q4_rule_is_the_settings(make):
    with pytest.raises(ValueError, match="q4_rule"):
        make(companies_q4_rule="guess")


def test_catalogs_are_company_corpus_copies(make):
    src = make()
    concepts = src.concept_catalog()
    assert "revenue" in {c["key"] for c in concepts}
    concepts[0]["key"] = "tampered"
    assert src.concept_catalog()[0]["key"] != "tampered"
    assert "net_margin" in {m["key"] for m in src.metric_catalog()}


# --- read --------------------------------------------------------------------------------------------
def _read(src, dataset="fundamentals", *, as_of=LATER, filters=None, **kw):
    kw = {"columns": None, "limit": None, **kw}
    flt = {"entity_scheme": "cik", "entity_value": [AAPL], **(filters or {})}
    return src.read(dataset, as_of=as_of, filters=flt, **kw)


def test_read_as_of_excludes_rows_known_later(make):
    rows = _read(make(), as_of=datetime(2024, 1, 1, tzinfo=UTC))
    assert rows and {r["filing_ref"] for r in rows} == {AAPL_K23}
    assert all(r["known_at"] <= datetime(2024, 1, 1, tzinfo=UTC) for r in rows)


def test_read_latest_per_key_unless_vintages(make):
    src = make()
    flt = {"original_tag": TAG, "valid_date": "2023-09-30"}
    latest = _read(src, filters=flt)
    assert [r["filing_ref"] for r in latest] == [AAPL_K24]  # the later vintage of the key
    every = _read(src, filters=flt, vintages=True)
    assert [r["filing_ref"] for r in every] == [AAPL_K23, AAPL_K24]  # natural key, then known_at


def test_read_sort_limit_and_columns(make):
    src = make()
    rows = _read(src)
    keys = [(r["original_tag"], r["valid_date"], r["frequency"]) for r in rows]
    assert len(rows) == 7 and keys == sorted(keys)  # 8 facts, FY2023 revenue's two vintages once
    top = _read(src, limit=2, columns=["original_tag", "value"])
    assert top == [{k: r[k] for k in ("original_tag", "value")} for r in rows[:2]]


def test_read_filings(make):
    rows = _read(make(), "filings")
    assert {r["filing_ref"] for r in rows} >= {AAPL_K24, AAPL_K23, AAPL_E24}


@pytest.mark.parametrize("dataset", ["entity_observations", "filing_statements", "nope"])
def test_read_other_datasets_is_unknown(make, dataset):
    with pytest.raises(StoreUnknownDataset):
        _read(make(), dataset)


@pytest.mark.parametrize(
    ("filters", "columns", "limit", "match"),
    [
        ({"entity_value": [AAPL], "nope": 1}, None, None, "unknown column"),
        ({"entity_value": [AAPL]}, ["nope"], None, "unknown column"),
        ({"entity_value": [AAPL], "valid_date": "soon"}, None, None, "valid_date"),
        ({"entity_value": [AAPL]}, None, -1, "limit"),
        ({"original_tag": TAG}, None, None, "entity_value"),
    ],
)
def test_read_bad_arguments(make, filters, columns, limit, match):
    sec = FakeSec()
    with pytest.raises(StoreBadArgument, match=match):
        make(sec).read("fundamentals", as_of=LATER, filters=filters, columns=columns, limit=limit)
    assert sec.calls == []  # checked before any request


def test_read_of_another_scheme_or_a_non_cik_value_fetches_nothing(make):
    sec = FakeSec()
    src = make(sec)
    assert _read(src, filters={"entity_scheme": "lei"}) == []
    assert _read(src, filters={"entity_value": "320193"}) == []
    assert sec.calls == []


def test_read_too_many_companies(make):
    flt = {"entity_value": [str(i).zfill(10) for i in range(3)]}
    with pytest.raises(StoreBadArgument, match="companies"):
        make(companies_max_companies=2).read(
            "fundamentals", as_of=LATER, filters=flt, columns=None, limit=None
        )


def test_naive_as_of_is_a_bad_argument(make):
    with pytest.raises(StoreBadArgument, match="as_of"):
        make().concept_rows(AAPL, datetime(2026, 1, 1))


# --- memo, window, warming ------------------------------------------------------------------------
def test_tables_are_memoised_for_the_companyfacts_ttl(make, clock):
    sec = FakeSec()
    src = make(sec, cache_ttl_companyfacts_h=1)
    src.concept_rows(AAPL, LATER)
    n = len(sec.calls)
    _read(src)
    assert len(sec.calls) == n
    clock.t += 3601
    src.concept_rows(AAPL, LATER)
    assert len(sec.calls) > n
    facts = COMPANYFACTS_URL.format(cik=AAPL)
    assert dict(sec.calls)[facts] == 3600  # the TTL reaches the cache as max_age_s


def test_positions_of_the_period_filings_and_their_donor_only(make):
    sec = FakeSec()
    src = make(sec, sec_ttm_lookback_m=0)  # the period's own filings only, no TTM inputs
    rows, _ = src.concept_rows(MSFT, LATER, period_from=date(2024, 9, 1), period_to=date(2024, 12, 31))
    urls = sec.urls()
    assert any(u.startswith(_folder(MSFT, MSFT_Q25)) for u in urls)  # files the period's facts: 404
    assert any(u.startswith(_folder(MSFT, MSFT_K24)) for u in urls)  # the donor it borrows from
    assert not any(u.startswith(_folder(MSFT, MSFT_K23)) for u in urls)  # beyond the donor
    q = [r for r in rows if r["concept"] == "revenue" and r["valid_date"] == date(2024, 9, 30)]
    assert q[0]["location"] == "inferred"  # the store's answer: the donor predates the period
    n = len(urls)
    src.concept_rows(MSFT, LATER, period_from=date(2024, 9, 1), period_to=date(2024, 12, 31))
    assert len(sec.calls) == n  # fetched once


def test_apple_period_walks_to_the_donor_depth(make):
    sec = FakeSec()
    make(sec, sec_ttm_lookback_m=0).concept_rows(
        AAPL, LATER, period_from=date(2024, 1, 1), period_to=date(2024, 12, 31)
    )
    urls = sec.urls()
    for accn in (AAPL_K24, AAPL_Q24, AAPL_K23):  # 2024 facts; no positions anywhere: walk back
        assert any(u.startswith(_folder(AAPL, accn)) for u in urls)
    assert not any(u.startswith(_folder(AAPL, AAPL_E24)) for u in urls)  # not a report form
    none = make(FakeSec(), sec_positions_donor_depth=0, sec_ttm_lookback_m=0)
    none.concept_rows(AAPL, LATER, period_from=date(2024, 1, 1), period_to=date(2024, 12, 31))
    assert not any(u.startswith(_folder(AAPL, AAPL_K23)) for u in none._sec.urls())


def test_default_window_is_the_lookback(make):
    sec = FakeSec()
    # facts from 2024-11-25 onwards: none
    make(sec, sec_positions_lookback_y=2, sec_ttm_lookback_m=0).concept_rows(AAPL, LATER)
    assert not any("/Archives/" in u for u in sec.urls())
    sec = FakeSec()  # R25: the TTM months also widen the lookback's start (2023-03-25 onwards)
    make(sec, sec_positions_lookback_y=2).concept_rows(AAPL, LATER)
    assert any(u.startswith(_folder(AAPL, AAPL_K24)) for u in sec.urls())


def test_positions_rounds_fetch_the_wanted_filings_and_nothing_again(make):
    """Each positions round asks SEC for the wanted filings' folders only: the facts and the
    submissions are read once, whatever the number of rounds and of later, wider calls."""
    sec = FakeSec()
    src = make(sec, sec_ttm_lookback_m=0)
    src.concept_rows(MSFT, LATER, period_from=date(2024, 9, 1), period_to=date(2024, 9, 30))
    first = sec.urls()
    assert {u.rsplit("/", 1)[0] for u in first if "/Archives/" in u} == {
        _folder(MSFT, MSFT_Q25),  # round 1: the period's filing (404)
        _folder(MSFT, MSFT_K24),  # round 2: its donor
    }
    src.concept_rows(MSFT, LATER)  # every other filing of the lookback
    urls = sec.urls()
    assert len(urls) == len(set(urls))  # nothing asked twice: no folder, no facts, no submissions
    assert urls.count(COMPANYFACTS_URL.format(cik=MSFT)) == 1
    assert sum("/submissions/" in u for u in urls) == 1


def test_slow_sec_answers_warming_then_serves(make):
    sec = FakeSec(hold="companyfacts")
    src = make(sec, sec_call_budget_s=1)
    with pytest.raises(Warming) as info:
        src.concept_rows(AAPL, LATER)
    # submissions fetched, companyfacts held: the positions are counted once the facts are read
    assert (info.value.done, info.value.total) == (1, 2)
    assert "1/2" in str(info.value)
    sec.gate.set()
    rows, _ = src.concept_rows(AAPL, LATER)
    assert _annual_revenue(rows, date(2024, 9, 28))[0]["value"] == AAPL_REVENUE_FY2024
    assert sec.urls().count(COMPANYFACTS_URL.format(cik=AAPL)) == 1  # the same build, finished


def test_a_caller_budget_shortens_the_wait_never_lengthens_it(make):
    sec = FakeSec(hold="companyfacts")
    src = make(sec, sec_call_budget_s=1)
    t0 = time.monotonic()
    with pytest.raises(Warming):
        src.concept_rows(AAPL, LATER, budget_s=0)  # the router spent the budget: progress at once
    with pytest.raises(Warming):
        src.read("fundamentals", as_of=LATER, filters={"entity_value": [AAPL]}, columns=None, limit=None,
                 budget_s=30)  # capped at MOF_SEC_CALL_BUDGET_S
    assert time.monotonic() - t0 < 5
    with pytest.raises(StoreBadArgument):
        src.concept_rows(AAPL, LATER, budget_s="soon")
    sec.gate.set()


def test_concurrent_callers_share_one_build(make):
    sec = FakeSec(hold="companyfacts")
    src = make(sec)
    results, errors = [], []

    def call():
        try:
            results.append(src.concept_rows(AAPL, LATER))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=call) for _ in range(4)]
    for t in threads:
        t.start()
    sec.gate.set()
    for t in threads:
        t.join(10)
    assert errors == [] and len(results) == 4
    assert sec.urls().count(COMPANYFACTS_URL.format(cik=AAPL)) == 1


def test_result_does_not_depend_on_what_was_built_before(make):
    period = {"period_from": date(2023, 1, 1), "period_to": date(2023, 12, 31)}
    fresh = make().concept_rows(MSFT, LATER, **period)
    src = make()
    src.concept_rows(MSFT, LATER)  # an unrelated call fetches more positions first
    after = src.concept_rows(MSFT, LATER, **period)
    assert _canon(after) == _canon(fresh)
    fy23 = _annual_revenue(after[0], date(2023, 6, 30))[0]
    # its latest vintage comes from the FY2024 10-K, outside the period: the store's answer
    assert (fy23["location"], fy23["on_statement"], fy23["filing_ref"]) == ("statement", True, MSFT_K24)


def _canon(result):
    return [sorted(map(repr, part)) for part in result]


def _all_positions(cik, as_of):
    """The store's selection: every vintage known at as_of and every filing's positions."""
    import pyarrow as pa
    import pyarrow.compute as pc
    from company_corpus.concepts.selection import run_selection
    from company_corpus.config import Config
    from company_corpus.live.issuer import issuer_tables

    t = issuer_tables(
        cik,
        FakeSec(),
        config=Config(contact=""),
        now=NOW,
        positions_from=None,
        positions_to=None,
        facts_max_age_s=None,
        submissions_max_age_s=None,
    )

    def known(table):
        return table.filter(
            pc.less_equal(table["known_at"], pa.scalar(as_of, table.schema.field("known_at").type))
        )

    facts = known(t.fundamentals)
    return run_selection(facts, known(t.filing_statements)), facts.to_pylist()


def _period(src, period_from, period_to):
    """The caller's period (the fact window of positions is wider)."""
    return (src._period_start(period_from, period_to), period_to)


def _in(period, day):
    return day >= period[0] and (period[1] is None or day <= period[1])


@pytest.mark.parametrize("cik", [AAPL, MSFT])
@pytest.mark.parametrize(
    ("period_from", "period_to"),
    [
        (None, None),
        (date(2023, 1, 1), date(2023, 12, 31)),
        (date(2024, 1, 1), date(2024, 12, 31)),
        (date(2024, 9, 1), date(2024, 12, 31)),
        (date(2024, 6, 1), None),
        (None, date(2023, 12, 31)),
    ],
)
@pytest.mark.parametrize("as_of", [LATER, datetime(2024, 8, 1, tzinfo=UTC)])
def test_parity_with_a_selection_on_all_positions(make, cik, period_from, period_to, as_of):
    src = make()
    rows, _ = src.concept_rows(cik, as_of, period_from=period_from, period_to=period_to)
    period = _period(src, period_from, period_to)

    def in_period(r):
        return _in(period, r["valid_date"])

    live = sorted(map(repr, filter(in_period, rows)))
    store = sorted(map(repr, filter(in_period, _all_positions(cik, as_of)[0])))
    assert live == store and (live or as_of != LATER)


def test_ttl_expiry_while_a_build_runs_waits_on_it(make, clock):
    sec = FakeSec()
    src = make(sec, cache_ttl_companyfacts_h=1)
    src.concept_rows(AAPL, LATER)
    clock.t += 3601
    sec.hold = "companyfacts"
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(src.concept_rows(AAPL, LATER))) for _ in range(3)
    ]
    for t in threads:
        t.start()
    _until(lambda: AAPL in src._jobs)
    sec.gate.set()
    for t in threads:
        t.join(10)
    assert len(results) == 3
    assert sec.urls().count(COMPANYFACTS_URL.format(cik=AAPL)) == 2  # one rebuild for all


def test_budget_elapsing_in_a_multi_company_read(make):
    sec = FakeSec(hold="companyfacts/CIK0000789019")
    src = make(sec, sec_call_budget_s=1)
    flt = {"entity_value": [AAPL, MSFT]}
    with pytest.raises(Warming) as info:
        _read(src, filters=flt)
    # Apple finished; Microsoft: submissions done, companyfacts held
    assert (info.value.done, info.value.total) == (1, 2)
    sec.gate.set()
    rows = _read(src, filters=flt)
    assert {r["entity_value"] for r in rows} == {AAPL, MSFT}


def test_as_of_none_reads_now(make):
    src = make()
    assert _read(src, as_of=None) == _read(src, as_of=NOW)
    assert src.concept_rows(AAPL, None)[0]


def test_memo_keeps_at_most_the_configured_companies(make):
    sec = FakeSec()
    src = make(sec, sec_memo_companies=1)
    src.concept_rows(AAPL, LATER)
    src.concept_rows(MSFT, LATER)
    n = len(sec.calls)
    src.concept_rows(AAPL, LATER)  # dropped for Microsoft: built again
    assert len(sec.calls) > n


# --- errors ------------------------------------------------------------------------------------------
def test_close_stops_a_running_build(make):
    sec = FakeSec(hold="companyfacts")
    src = make(sec, sec_call_budget_s=1)
    with pytest.raises(Warming):
        src.concept_rows(AAPL, LATER)
    job = src._jobs[AAPL]
    src.close()
    assert src._jobs == {}
    sec.gate.set()  # the request in flight ends; the build stops before the next one
    _until(job.future.done)
    assert isinstance(job.future.exception(), LiveClosed)
    assert not any("/Archives/" in u for u in sec.urls())
    for call in (
        lambda: src.concept_rows(AAPL, LATER),
        src.entities,
        lambda: src.latest_filing(AAPL),
        lambda: _read(src),
    ):
        with pytest.raises(LiveClosed):
            call()


def test_close_answers_live_closed_to_a_caller_waiting_on_the_build(make):
    sec = FakeSec(hold="companyfacts")
    src = make(sec)  # budget 5 s: the caller is still waiting when the source closes
    got = []

    def call():
        try:
            got.append(src.concept_rows(AAPL, LATER))
        except BaseException as exc:  # noqa: BLE001
            got.append(exc)

    thread = threading.Thread(target=call)
    thread.start()
    _until(lambda: len(sec.urls()) == 1)  # submissions read, the build is held on companyfacts
    src.close()
    sec.gate.set()
    thread.join(10)
    assert len(got) == 1 and type(got[0]) is LiveClosed
    assert str(got[0]) == "the live SEC source is closed"


def test_a_failure_whose_class_cannot_be_copied_reaches_every_caller(make):
    class Odd(SecUnavailable):
        def __init__(self, host, status):
            super().__init__(f"{host} answered {status}")

    class Failing(FakeSec):
        def get_bytes(self, url, *, max_age_s=None):
            if "companyfacts" in url:
                raise Odd("data.sec.gov", 503)
            return super().get_bytes(url, max_age_s=max_age_s)

    src = make(Failing())
    for _ in range(2):  # the caller that waited on the build, then one served the remembered failure
        with pytest.raises(Odd, match="answered 503"):
            src.concept_rows(AAPL, LATER)


def test_each_caller_gets_its_own_copy_of_a_failure_with_its_cause(make):
    sec = FakeSec()
    sec.routes[COMPANYFACTS_URL.format(cik=AAPL)] = b"{not json"
    src = make(sec)
    seen = []
    for _ in range(2):
        with pytest.raises(LiveDataError) as info:
            src.concept_rows(AAPL, LATER)
        seen.append(info.value)
    assert seen[0] is not seen[1] and str(seen[0]) == str(seen[1])
    assert all(isinstance(e.__cause__, ValueError) for e in seen)


def test_own_instances_of_errors():
    for exc in (LiveClosed(), NoFacts(NOFACTS), Warming(1, 2), LiveDataError("x"), SecRefused("r")):
        own = _own(exc)
        assert type(own) is type(exc) and str(own) == str(exc)
    assert _own(NoFacts(NOFACTS)).cik == NOFACTS
    warming = Warming(1, 2)
    assert _own(warming) is warming  # not copiable (its constructor takes the counts): itself


def test_companyfacts_404_is_no_facts_and_remembered(make):
    sec = FakeSec()
    src = make(sec)
    with pytest.raises(NoFacts) as info:
        src.concept_rows(NOFACTS, LATER)
    assert info.value.cik == NOFACTS
    n = len(sec.calls)
    with pytest.raises(NoFacts):
        _read(src, filters={"entity_value": NOFACTS})
    assert len(sec.calls) == n


def test_unknown_cik_is_no_facts(make):
    with pytest.raises(NoFacts):
        make().concept_rows("0000000007", LATER)


def test_malformed_companyfacts_is_a_data_fault_not_a_bad_argument(make, clock):
    sec = FakeSec()
    sec.routes[COMPANYFACTS_URL.format(cik=AAPL)] = b"{not json"
    src = make(sec)
    with pytest.raises(LiveDataError) as info:
        src.concept_rows(AAPL, LATER)
    assert not isinstance(info.value, ValueError)
    sec.routes[COMPANYFACTS_URL.format(cik=AAPL)] = FakeSec().routes[COMPANYFACTS_URL.format(cik=AAPL)]
    with pytest.raises(LiveDataError):  # remembered for MOF_SEC_FAILURE_TTL_S
        src.concept_rows(AAPL, LATER)
    clock.t += 61
    assert src.concept_rows(AAPL, LATER)[0]  # then fetched again


@pytest.mark.parametrize("body", [b"[]", b"null", b'{"facts": 3}'])
def test_wrong_shape_companyfacts_is_a_data_fault(make, body):
    sec = FakeSec()
    sec.routes[COMPANYFACTS_URL.format(cik=AAPL)] = body
    with pytest.raises(LiveDataError):
        make(sec).concept_rows(AAPL, LATER)


def test_a_missing_submissions_page_is_not_no_facts(make):
    sec = FakeSec()
    sub = "https://data.sec.gov/submissions/CIK0000320193.json"
    main = json.loads(sec.routes[sub])
    main["filings"]["files"] = [{"name": "CIK0000320193-submissions-001.json"}]
    sec.routes[sub] = json.dumps(main).encode()
    src = make(sec)
    with pytest.raises(LiveDataError):
        src.concept_rows(AAPL, LATER)
    with pytest.raises(LiveDataError):
        src.filings(AAPL, forms=None, period_from=None, period_to=None)


def test_no_facts_is_a_new_instance_per_caller(make):
    src = make()
    with pytest.raises(NoFacts) as first:
        src.concept_rows(NOFACTS, LATER)
    with pytest.raises(NoFacts) as second:
        src.concept_rows(NOFACTS, LATER)
    assert first.value is not second.value and second.value.cik == NOFACTS


def test_a_failure_after_the_budget_reaches_the_next_caller(make, clock):
    class SlowThenDown(FakeSec):
        def get_bytes(self, url, *, max_age_s=None):
            if "companyfacts" in url:
                with self._lock:
                    self.calls.append((url, max_age_s))
                time.sleep(1.5)
                raise SecUnavailable("down")
            return super().get_bytes(url, max_age_s=max_age_s)

    sec = SlowThenDown()
    src = make(sec, sec_call_budget_s=1)
    with pytest.raises(Warming):
        src.concept_rows(AAPL, LATER)
    _until(lambda: not src._jobs)
    for _ in range(3):
        with pytest.raises(SecUnavailable):
            src.concept_rows(AAPL, LATER)
    facts = COMPANYFACTS_URL.format(cik=AAPL)
    assert sec.urls().count(facts) == 1  # no new build while the failure is remembered
    clock.t += 61
    with pytest.raises(Warming):
        src.concept_rows(AAPL, LATER)
    assert sec.urls().count(facts) == 2


def _until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "condition not reached"
        time.sleep(0.01)


@pytest.mark.parametrize("exc", [SecRefused("undeclared"), SecUnavailable("throttled")])
def test_sec_errors_keep_their_type(make, exc):
    class Failing(FakeSec):
        def get_bytes(self, url, *, max_age_s=None):
            raise exc

    with pytest.raises(type(exc)):
        make(Failing()).concept_rows(AAPL, LATER)
    with pytest.raises(type(exc)):
        make(Failing()).entities()


# --- resolution, filings ---------------------------------------------------------------------------
def test_entities_hold_the_tickers_then_the_former_names(make):
    sec = FakeSec()
    src = make(sec)
    idx = resolve.index(src.entities())
    assert idx[AAPL]["tickers"] == ["AAPL"] and idx[AAPL]["names"] == [{"name": "Apple Inc.", "since": None}]
    assert [h["cik"] for h in resolve.resolve(idx, "msft")] == [MSFT]
    src.concept_rows(AAPL, LATER)
    idx = resolve.index(src.entities())
    assert idx[AAPL]["names"] == [
        {"name": "APPLE COMPUTER INC", "since": date(1994, 1, 26)},
        {"name": "Apple Inc.", "since": date(2007, 1, 4)},
    ]  # no stray ticker-file name dated None
    assert idx[AAPL]["current_name"] == "Apple Inc." and idx[AAPL]["tickers"] == ["AAPL"]
    assert [h["cik"] for h in resolve.resolve(idx, "apple computer")] == [AAPL]
    assert idx[MSFT]["names"] == [{"name": "MICROSOFT CORP", "since": None}]
    assert sec.urls().count(TICKERS_URL) == 1  # the tickers file is memoised too


def test_entities_are_copies(make):
    src = make()
    rows = src.entities()
    rows[0]["name"] = "tampered"
    assert src.entities()[0]["name"] != "tampered"


def test_latest_filing_and_filings_read_the_submissions_only(make):
    sec = FakeSec()
    src = make(sec)
    assert src.latest_filing(AAPL).accession == AAPL_E24
    assert src.latest_filing(AAPL, forms=src.report_forms).accession == AAPL_E24  # an 8-K is a report form
    assert src.latest_filing(AAPL, forms=src.positions_forms).accession == AAPL_K24
    tenk = src.filings(AAPL, forms=["10-K"], period_from=None, period_to=None)
    assert [f.accession for f in tenk] == [AAPL_K24, AAPL_K23]
    dated = src.filings(AAPL, forms=None, period_from=date(2024, 1, 1), period_to=date(2024, 7, 1))
    assert [f.accession for f in dated] == [AAPL_Q24]
    assert sec.urls() == ["https://data.sec.gov/submissions/CIK0000320193.json"]
    assert src.latest_filing("0000000007") is None
    assert src.filings("0000000007", forms=None, period_from=None, period_to=None) == []


def test_the_build_reuses_the_submissions_already_read(make):
    sec = FakeSec()
    src = make(sec)
    src.latest_filing(AAPL)
    src.concept_rows(AAPL, LATER)
    sub = "https://data.sec.gov/submissions/CIK0000320193.json"
    assert sec.urls().count(sub) <= 2  # once for the listing, at most once for the build


def test_malformed_tickers_file_is_a_data_fault(make):
    sec = FakeSec()
    sec.routes[TICKERS_URL] = json.dumps([1, 2]).encode()
    with pytest.raises(LiveDataError):
        make(sec).entities()


def _summary_view(summaries, period):
    return sorted(
        repr((s.period_end, s.frequency, s.publication_date, s.values, s.derived, s.ttm))
        for s in summaries
        if s.period_end is not None and _in(period, s.period_end)
    )


@pytest.mark.parametrize(
    ("cik", "period_from", "period_to"),
    [
        (MSFT, date(2024, 7, 1), date(2024, 9, 30)),  # fiscal Q1 FY2025: its TTM reads FY2024
        (MSFT, date(2024, 9, 1), None),
        (MSFT, date(2024, 4, 1), date(2024, 6, 30)),
        (MSFT, date(2025, 1, 1), date(2025, 3, 31)),  # its TTM reads the derived Q4 FY2024
        (MSFT, None, None),
        (MSFT, None, date(2025, 3, 31)),
        (AAPL, date(2024, 9, 1), date(2024, 12, 31)),
        (AAPL, None, None),
    ],
)
@pytest.mark.parametrize("q4_rule", ["ytd9", "sum_of_quarters"])
def test_summaries_parity_with_all_positions(make, cik, period_from, period_to, q4_rule):
    src = make(companies_q4_rule=q4_rule)
    rows, vintages = src.concept_rows(cik, LATER, period_from=period_from, period_to=period_to)
    store_rows, store_vintages = _all_positions(cik, LATER)
    period = _period(src, period_from, period_to)
    live = _summary_view(src.summaries(cik, "X", rows, vintages), period)
    store = _summary_view(src.summaries(cik, "X", store_rows, store_vintages), period)
    assert live and live == store


def test_ttm_reads_the_prior_quarters_positions(make):
    """Q1 FY2025's TTM needs Q3 FY2024's revenue as the store selects it (with Q3's positions)."""
    q1 = {"period_from": date(2024, 7, 1), "period_to": date(2024, 9, 30)}

    def net_margin_ttm(src):
        rows, vintages = src.concept_rows(MSFT, LATER, **q1)
        (s,) = [
            s
            for s in src.summaries(MSFT, "X", rows, vintages)
            if s.period_end == date(2024, 9, 30) and s.frequency == "quarterly"
        ]
        return s.ttm["net_margin_ttm"]["value"]

    revenue = 65585000000 + (MSFT_REVENUE_FY2024 - MSFT_YTD9_REVENUE) + MSFT_Q3_REVENUE + 62020000000
    income = 24667000000 + (88136000000 - 66100000000) + 21939000000 + 21870000000
    assert net_margin_ttm(make()) == pytest.approx(100 * income / revenue)
    blind = net_margin_ttm(make(sec_ttm_lookback_m=0))  # Q3's positions not read: Revenues picked
    assert blind != pytest.approx(100 * income / revenue)


def _ttm(src, rows, vintages, day):
    (s,) = [
        s
        for s in src.summaries(MSFT, "X", rows, vintages)
        if s.period_end == day and s.frequency == "quarterly"
    ]
    return s.ttm


@pytest.mark.parametrize(
    ("q4_rule", "enough", "short", "blind_q4_revenue"),
    [
        # FY - Q1 - Q2 - Q3: Q1 FY2024 ends 2023-09-30, 18 months before Q3 FY2025's end and 15
        # before the period's start. 14 months do not reach it, the default 20 do.
        (
            "sum_of_quarters",
            20,
            14,
            MSFT_REVENUE_FY2024 - MSFT_Q1_OTHER_REVENUES - 62020000000 - MSFT_Q3_REVENUE,
        ),
        # FY - 9-month YTD: the YTD ends 2024-03-31, 9 months before the period's start: 6 months
        # do not reach it, 14 do. Nothing under ytd9 reads further back than 400 days (see
        # MOF_SEC_TTM_LOOKBACK_M), so no ytd9 case separates 20 from 14: only sum_of_quarters does.
        ("ytd9", 14, 6, MSFT_REVENUE_FY2024 - MSFT_YTD9_OTHER_REVENUES),
    ],
)
def test_ttm_lookback_reaches_the_derived_fourth_quarter_inputs(
    make, q4_rule, enough, short, blind_q4_revenue
):
    """Q3 FY2025's TTM reads Q4 FY2024, derived from filings whose revenue tag depends on their own
    positions: the store's value at the default lookback and at the shortest that reaches them,
    another one below it."""
    q3 = {"period_from": date(2025, 1, 1), "period_to": date(2025, 3, 31)}
    day = date(2025, 3, 31)
    income = 25824000000 + 24108000000 + 24667000000 + (88136000000 - 66100000000)
    rest = 70066000000 + 69632000000 + 65585000000
    expected = 100 * income / (rest + MSFT_REVENUE_FY2024 - MSFT_YTD9_REVENUE)  # both rules: 64.727 bn

    store_src = make(companies_q4_rule=q4_rule)
    store = _ttm(store_src, *_all_positions(MSFT, LATER), day)
    assert store["net_margin_ttm"]["value"] == pytest.approx(expected)  # the rule does derive Q4
    for kw in ({}, {"sec_ttm_lookback_m": enough}):
        src = make(companies_q4_rule=q4_rule, **kw)
        assert src._settings.sec_ttm_lookback_m == (kw.get("sec_ttm_lookback_m", 20))
        assert _ttm(src, *src.concept_rows(MSFT, LATER, **q3), day) == store
    sec = FakeSec()
    src = make(sec, companies_q4_rule=q4_rule, sec_ttm_lookback_m=short)
    blind = _ttm(src, *src.concept_rows(MSFT, LATER, **q3), day)
    assert blind != store
    assert blind["net_margin_ttm"]["value"] == pytest.approx(100 * income / (rest + blind_q4_revenue))
    unread = MSFT_Q24_1 if q4_rule == "sum_of_quarters" else MSFT_Q24_3
    assert not any(u.startswith(_folder(MSFT, unread)) for u in sec.urls())


@pytest.mark.parametrize("q4_rule", ["ytd9", "sum_of_quarters"])
@pytest.mark.parametrize("by_now", [False, True])
def test_no_period_start_reads_the_ttm_inputs_before_the_lookback(make, q4_rule, by_now):
    """R25: without period_from the period starts MOF_SEC_POSITIONS_LOOKBACK_Y years before
    period_to (or now), here 2024-09-30. Its first summary, Q1 FY2025, reads in its TTM Q3 FY2024
    (and the derived Q4's inputs), dated before that start: their positions are read too."""
    end = date(2025, 9, 30)
    now = datetime(2025, 9, 30, 12, tzinfo=UTC) if by_now else NOW
    period_to = None if by_now else end
    period = (date(2024, 9, 30), period_to)
    store_rows, store_vintages = _all_positions(MSFT, LATER)

    def views(**kw):
        src = make(now=now, companies_q4_rule=q4_rule, sec_positions_lookback_y=1, **kw)
        assert src._period_start(None, period_to) == period[0]
        rows, vintages = src.concept_rows(MSFT, LATER, period_to=period_to)
        live = _summary_view(src.summaries(MSFT, "X", rows, vintages), period)
        store = _summary_view(src.summaries(MSFT, "X", store_rows, store_vintages), period)
        q1 = _ttm(src, store_rows, store_vintages, date(2024, 9, 30))
        return live, store, q1

    live, store, q1 = views()
    assert q1["net_margin_ttm"]["value"] and len(store) == 3  # Q1, Q2 and Q3 FY2025, with a TTM
    assert live == store
    live, store, _ = views(sec_ttm_lookback_m=0)  # the lookback's start alone does not give it
    assert live != store


# --- a positions fetch that hits a transport failure fails the build -------------------------------
class _PositionsDown(FakeSec):
    """SEC answers everything but the files of one filing's folder, while ``down`` is set."""

    def __init__(self, folder: str):
        super().__init__()
        self.folder, self.down = folder, True

    def get_bytes(self, url, *, max_age_s=None):
        if self.down and url.startswith(self.folder):
            with self._lock:
                self.calls.append((url, max_age_s))
            raise SecUnavailable("503 after the retries")
        return super().get_bytes(url, max_age_s=max_age_s)


_MSFT_PERIOD = {"period_from": date(2024, 9, 1), "period_to": date(2024, 12, 31)}


def test_a_positions_transport_failure_fails_the_build_and_is_not_memoised(make):
    sec = _PositionsDown(_folder(MSFT, MSFT_K24))  # the donor's positions are unreachable
    src = make(sec, sec_ttm_lookback_m=0)
    with pytest.raises(SecUnavailable):
        src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    entry = src._entries[MSFT]  # the tables are kept, the failed filing is not marked fetched
    assert MSFT_K24 not in entry.fetched and entry.statements is None


def test_the_positions_failure_is_remembered_for_the_failure_ttl(make, clock):
    sec = _PositionsDown(_folder(MSFT, MSFT_K24))
    src = make(sec, sec_ttm_lookback_m=0)
    with pytest.raises(SecUnavailable):
        src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    n = len(sec.calls)
    clock.t += 30
    for _ in range(2):
        with pytest.raises(SecUnavailable):  # at once, no new request
            src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    assert len(sec.calls) == n


def test_after_the_failure_ttl_the_build_is_redone_and_complete(make, clock):
    sec = _PositionsDown(_folder(MSFT, MSFT_K24))
    src = make(sec, sec_ttm_lookback_m=0)
    with pytest.raises(SecUnavailable):
        src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    sec.down = False
    clock.t += 61
    result = src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    healthy = make(FakeSec(), sec_ttm_lookback_m=0).concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    assert _canon(result) == _canon(healthy)  # the full result, the donor's positions read
    assert src._entries[MSFT].statements is not None and MSFT_K24 in src._entries[MSFT].fetched


def test_a_filing_without_positions_files_stays_blind(make):
    sec = FakeSec()  # the period's own filing (MSFT_Q25) has no FilingSummary: 404
    rows, _ = make(sec, sec_ttm_lookback_m=0).concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    assert any(u.startswith(_folder(MSFT, MSFT_Q25)) for u in sec.urls())
    q = [r for r in rows if r["concept"] == "revenue" and r["valid_date"] == date(2024, 9, 30)]
    assert q[0]["location"] == "inferred"


class _PositionsHttpError(FakeSec):
    """SEC answers ``status`` (a SecHttpError: not a 404, a 429, a 5xx nor the undeclared-tool page) for
    the files of one filing's folder."""

    def __init__(self, folder: str, status: int):
        super().__init__()
        self.folder, self.status = folder, status

    def get_bytes(self, url, *, max_age_s=None):
        if url.startswith(self.folder):
            with self._lock:
                self.calls.append((url, max_age_s))
            raise SecHttpError(self.status, f"{self.status} for this file")
        return super().get_bytes(url, max_age_s=max_age_s)


def test_a_filing_whose_positions_are_gone_410_stays_blind_not_the_build(make, caplog):
    """410 = this file is gone, like a 404: the only HTTP error that concerns that filing alone."""
    sec = _PositionsHttpError(_folder(MSFT, MSFT_Q25), 410)
    rows, _ = make(sec, sec_ttm_lookback_m=0).concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    q = [r for r in rows if r["concept"] == "revenue" and r["valid_date"] == date(2024, 9, 30)]
    assert q[0]["location"] == "inferred"
    assert "SecHttpError" in caplog.text


@pytest.mark.parametrize("status", [400, 401, 403])
def test_any_other_http_error_on_a_filings_positions_fails_the_build(make, caplog, status):
    """This test pinned the opposite for a 403 (that filing left blind), on the assumption that a 403
    without the undeclared-tool text concerns one file. SEC's rate-limit page is such a 403: it refuses
    every request, and a filing left blind by it can get another tag, so a wrong figure, as an answer."""
    sec = _PositionsHttpError(_folder(MSFT, MSFT_K24), status)
    src = make(sec, sec_ttm_lookback_m=0)
    with pytest.raises(SecHttpError):
        src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    entry = src._entries[MSFT]  # the tables are kept, the refused filing is not marked fetched
    assert MSFT_K24 not in entry.fetched and entry.statements is None
    # the log says which filing and which status: one that always answers 403 can be found
    (line,) = [r.getMessage() for r in caplog.records if "positions" in r.getMessage()]
    assert MSFT_K24 in line and f"HTTP {status}" in line and "://" not in line and "sec.gov" not in line


#: What SEC answers a client above its request rate, with HTTP 403 (extract of the page of 2026-12-21).
#: The words company-corpus takes for a refusal ("undeclared automated tool") are not in it.
SEC_RATE_PAGE = b"""<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
<title>SEC.gov | Request Rate Threshold Exceeded</title>
</head>
<body>
<div id="header">U.S. Securities and Exchange Commission</div>
<div id="content">
<h1>Automated access to our sites must comply with SEC.gov's Privacy and Security Policy.</h1>
<p>Please visit <a href="https://www.sec.gov/developer" target="_blank">www.sec.gov/developer</a> for more developer resources and Fair Access guidelines.</p>
</div>
</body>
</html>"""


class _BlockingSession(requests.Session):
    """The HTTP session under the real SecClient: the fixture's files, then SEC_RATE_PAGE for every
    request after the first ``allowed`` ones (None: never)."""

    def __init__(self, allowed: int | None):
        super().__init__()
        self.allowed, self.asked, self.refused = allowed, 0, 0
        self.served = routes()

    def get(self, url, **kwargs):
        self.asked += 1
        answer = requests.Response()
        answer.url = url
        if self.allowed is not None and self.asked > self.allowed:
            self.refused += 1
            answer.status_code, answer._content = 403, SEC_RATE_PAGE
        elif url in self.served:
            answer.status_code, answer._content = 200, self.served[url]
        else:
            answer.status_code, answer._content = 404, b"not found"
        return answer


def _client_sec(session, folder) -> CachedSec:
    """The real client and disk cache over ``session``."""
    client = SecClient("reviewer@example.invalid", max_rps=10, session=session)
    return CachedSec(client, DiskCache(folder, max_bytes=10**9))


@pytest.mark.parametrize("allowed", [3, 9])  # the first filing's files refused half-way; a later filing's
def test_secs_rate_page_in_the_middle_of_a_build_never_gives_another_figure(make, clock, tmp_path, allowed):
    """The filing it hit was left without positions and marked as read: revenue of the quarter to
    2024-03-31 came from another tag ($61.0bn for $61.9bn), without an error, and stayed so for up to 24
    hours after the block."""
    period = {"period_from": date(2024, 3, 1), "period_to": date(2024, 10, 1)}
    as_of = datetime(2025, 6, 30, tzinfo=UTC)
    session = _BlockingSession(allowed)
    src = make(_client_sec(session, tmp_path / "cache"))
    for _ in range(2):  # the second one at once, from the remembered failure
        with pytest.raises(SecHttpError):
            src.concept_rows(MSFT, as_of, **period)
        assert (session.asked, session.refused) == (allowed + 1, 1)  # SEC is not asked again after a refusal
    session.allowed = None  # the block ends
    clock.t += 61
    rows, vintages = src.concept_rows(MSFT, as_of, **period)
    healthy = make(FakeSec()).concept_rows(MSFT, as_of, **period)
    assert _canon((rows, vintages)) == _canon(healthy)
    quarter = [r for r in rows if r["concept"] == "revenue" and r["valid_date"] == date(2024, 3, 31)
               and r["frequency"] == "quarterly"]
    assert [r["value"] for r in quarter] == [MSFT_Q3_REVENUE]


@pytest.mark.anyio
async def test_secs_rate_page_is_a_coded_error_of_the_tool(make, tmp_path):
    from fastmcp.exceptions import ToolError

    live = make(_client_sec(_BlockingSession(3), tmp_path / "cache"))
    args = {"companies": [MSFT], "concepts": ["revenue"], "frequency": "quarterly",
            "period_from": "2024-03-01", "period_to": "2024-10-01", "as_of": "2025-06-30"}
    with pytest.raises(ToolError, match=r"^\[backend_unavailable\] the SEC data cannot be read right now"):
        await _fundamentals(_settings(companies_source="sec", sec_contact="test@example.invalid"), args,
                            companies_live=live)


class _BadBodySession(_BlockingSession):
    """The fixture's files, but HTTP 200 with ``body`` for the files of one folder, while it is set."""

    def __init__(self, folder: str, suffix: str, body: bytes | None):
        super().__init__(None)
        self.folder, self.suffix, self.body = folder, suffix, body

    def get(self, url, **kwargs):
        if self.body is not None and url.startswith(self.folder) and url.endswith(self.suffix):
            self.asked += 1
            answer = requests.Response()
            answer.url, answer.status_code, answer._content = url, 200, self.body
            return answer
        return super().get(url, **kwargs)


@pytest.mark.parametrize("suffix, body", [("index.json", SEC_RATE_PAGE), ("FilingSummary.xml", SEC_RATE_PAGE),
                                          ("FilingSummary.xml", b"")])
def test_a_200_answer_that_is_not_the_file_fails_the_build_and_leaves_the_disk_cache(
        make, clock, tmp_path, caplog, suffix, body):
    """A page served with HTTP 200 in place of a positions file (company-corpus's SecNotAFile) is SEC being
    down, not a filing without positions. Filing files are cached for ever: the page is dropped from the
    disk cache, or the filing would fail at every later build."""
    session = _BadBodySession(_folder(MSFT, MSFT_K24), suffix, body)
    src = make(_client_sec(session, tmp_path / "cache"), sec_ttm_lookback_m=0)
    with pytest.raises(SecUnavailable) as err:
        src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    entry = src._entries[MSFT]
    assert MSFT_K24 not in entry.fetched and entry.statements is None
    (line,) = [r.getMessage() for r in caplog.records if "positions" in r.getMessage()]
    assert MSFT_K24 in line and "SecNotAFile" in line and "://" not in line and "sec.gov" not in line
    assert src._sec.cache.get(cache_key(err.value.url), None) is None
    session.body = None  # SEC serves the file again
    clock.t += 61
    healthy = make(FakeSec(), sec_ttm_lookback_m=0).concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    assert _canon(src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)) == _canon(healthy)


def test_a_cache_that_cannot_forget_the_page_does_not_hide_secs_error(make, tmp_path, caplog, monkeypatch):
    def broken(key):
        raise RuntimeError("disk")

    sec = _client_sec(_BadBodySession(_folder(MSFT, MSFT_K24), "index.json", SEC_RATE_PAGE), tmp_path / "cache")
    monkeypatch.setattr(sec.cache, "drop", broken)
    with pytest.raises(SecUnavailable):
        make(sec, sec_ttm_lookback_m=0).concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    assert "could not be dropped from the cache (RuntimeError)" in caplog.text


def test_a_page_cached_by_an_earlier_version_is_dropped(make, clock, tmp_path):
    """0.5.0 kept such a page on disk and read the filing as one without positions."""
    sec = _client_sec(_BadBodySession(_folder(MSFT, MSFT_K24), "FilingSummary.xml", None), tmp_path / "cache")
    url = _folder(MSFT, MSFT_K24) + "/FilingSummary.xml"
    sec.cache.put(cache_key(url), SEC_RATE_PAGE)
    src = make(sec, sec_ttm_lookback_m=0)
    with pytest.raises(SecUnavailable):
        src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    clock.t += 61
    healthy = make(FakeSec(), sec_ttm_lookback_m=0).concept_rows(MSFT, LATER, **_MSFT_PERIOD)
    assert _canon(src.concept_rows(MSFT, LATER, **_MSFT_PERIOD)) == _canon(healthy)


def test_sec_http_error_is_coded_with_the_live_message():
    from myopenfund_mcp.companies.common import LIVE_BACKEND_MESSAGE, coded

    err = coded(SecHttpError(401, "401 for https://www.sec.gov/x"))
    assert str(err) == f"[backend_unavailable] {LIVE_BACKEND_MESSAGE}"


# --- derived quarters through the tool, store and live alike -------------------------------------
async def _fundamentals(settings, args, **sources):
    from fastmcp import Client

    from myopenfund_mcp.server import build_server

    async with Client(build_server(settings, **sources)) as c:
        return (await c.call_tool("companies_fundamentals", args)).data


@pytest.mark.anyio
async def test_store_and_live_same_derived_rows(make):
    """companies_fundamentals derives the same quarters from the live selection as from the store's
    (every vintage, every filing's positions): Microsoft's Q4 FY2024 = FY - 9M, its 10-K the
    period's first publication."""
    from source_fakes import FakeStore

    live = make()

    class SelectionStore(FakeStore):
        def concept_rows(self, cik, as_of):
            self._enter("concept_rows", cik)
            return _all_positions(cik, as_of)

        def summaries(self, cik, name, rows, vintages):
            self._enter("summaries", cik)
            return live.summaries(cik, name, rows, vintages)

        def concept_catalog(self):
            return live.concept_catalog()

        def metric_catalog(self):
            return live.metric_catalog()

    store = SelectionStore((MSFT,))
    args = {"companies": [MSFT], "frequency": "quarterly", "metrics": "all",
            "period_from": "2023-07-01", "period_to": "2025-03-31", "as_of": LATER.isoformat()}
    by_store = await _fundamentals(Settings(companies_source="store", companies_catalog="x"), args,
                                   companies_store=store)
    by_live = await _fundamentals(_settings(companies_source="sec", sec_contact="test@example.invalid"),
                                  args, companies_live=live)

    def view(res):
        return [{k: v for k, v in r.items() if k not in ("source", "reason", "sec_fetched_at")} for r in res["rows"]]

    assert {r["source"] for r in by_store["rows"]} == {"store"} and "concept_rows" in store.calls
    assert {r["source"] for r in by_live["rows"]} == {"sec_live"}
    assert view(by_store) == view(by_live)
    derived = [r for r in view(by_live) if r["kind"] == "concept" and r["derived"]]
    q4 = [r for r in derived if r["key"] == "revenue" and r["period_end"] == "2024-06-30"]
    assert len(q4) == 1 and q4[0]["derived"] == "FY - 9M"
    assert q4[0]["value"] == MSFT_REVENUE_FY2024 - MSFT_YTD9_REVENUE
    assert q4[0]["period_accession"] == MSFT_K24 and q4[0]["period_published"] == "2024-07-30"
    assert "semiannual" not in {r["frequency"] for r in by_live["rows"]}


# --- freshness (review I3): filing lists kept MOF_CACHE_TTL_SUBMISSIONS_H, tables follow them ---------
AAPL_SUB = SUBMISSIONS_URL.format(cik=AAPL)
AAPL_FACTS = COMPANYFACTS_URL.format(cik=AAPL)
NEW_Q = "0000320193-26-000077"  # a 10-Q SEC lists after the first build; companyfacts has no fact of it


class Now:
    """A wall clock the test moves (the live source's ``now``)."""

    def __init__(self, at=NOW):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def fresh(clock):
    made = []

    def _make(sec, now, **kw):
        src = LiveSource(sec, _settings(**kw), clock=clock, now=now)
        made.append(src)
        return src

    yield _make
    for src in made:
        src.close()


def _list_new_quarter(sec, accepted: datetime) -> None:
    """SEC's submissions now list ``NEW_Q``, accepted at ``accepted``."""
    stamp = accepted.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    filings = [(NEW_Q, stamp, "10-Q", accepted.date().isoformat(), "2026-09-26"), *AAPL_FILINGS]
    sec.routes[AAPL_SUB] = json.dumps(
        submissions_main(AAPL, name="Apple Inc.", tickers=("AAPL",), former=AAPL_FORMER, filings=filings)
    ).encode()


def test_the_filing_list_is_read_again_after_the_submissions_ttl(fresh, clock):
    sec, now = FakeSec(), Now()
    src = fresh(sec, now)
    src.filings(AAPL, forms=None, period_from=None, period_to=None)
    clock.t += 3599
    _list_new_quarter(sec, NOW - timedelta(days=30))
    assert NEW_Q not in [r.accession for r in src.filings(AAPL, forms=None, period_from=None, period_to=None)]
    assert sec.urls().count(AAPL_SUB) == 1
    clock.t += 2
    assert src.filings(AAPL, forms=None, period_from=None, period_to=None)[0].accession == NEW_Q
    assert sec.calls[-1] == (AAPL_SUB, 3600)  # the TTL reaches the disk cache as max_age_s


def test_a_new_filing_rebuilds_the_tables_with_companyfacts_from_sec(fresh, clock):
    sec, now = FakeSec(), Now()
    src = fresh(sec, now)  # companyfacts TTL: 24 h (default)
    src.concept_rows(AAPL, LATER)
    assert sec.urls().count(AAPL_FACTS) == 1
    _list_new_quarter(sec, NOW - timedelta(days=30))
    clock.t += 3601
    now.at = NOW + timedelta(hours=1)
    rows, fetched = src.concept_rows_dated(AAPL, LATER)
    assert rows
    assert sec.urls().count(AAPL_FACTS) == 2
    assert [m for u, m in sec.calls if u == AAPL_FACTS] == [86400, 0]  # the rebuild bypasses the disk cache
    assert fetched == NOW + timedelta(hours=1)
    n = len(sec.calls)
    src.concept_rows(AAPL, LATER)  # rebuilt: memoised again
    assert len(sec.calls) == n


def test_no_new_filing_rechecks_the_list_only(fresh, clock):
    sec, now = FakeSec(), Now()
    src = fresh(sec, now)
    src.concept_rows(AAPL, LATER)
    n = len(sec.calls)
    clock.t += 3601
    now.at = NOW + timedelta(hours=1)
    _, fetched = src.concept_rows_dated(AAPL, LATER)
    assert sec.urls()[n:] == [AAPL_SUB]  # the filing list, no companyfacts
    assert fetched == NOW  # the tables' files were fetched at the first build
    _, listed_at = src.filings_dated(AAPL, forms=None, period_from=None, period_to=None)
    assert listed_at == NOW + timedelta(hours=1)
    m = len(sec.calls)
    src.concept_rows(AAPL, LATER)
    assert len(sec.calls) == m  # checked: kept another MOF_CACHE_TTL_SUBMISSIONS_H


def test_a_report_filing_without_facts_yet_is_rechecked_until_the_facts_ttl(fresh, clock):
    sec, now = FakeSec(), Now()
    _list_new_quarter(sec, NOW - timedelta(hours=2))  # filed, companyfacts not updated yet
    src = fresh(sec, now)
    src.concept_rows(AAPL, LATER)
    clock.t += 3601
    now.at = NOW + timedelta(hours=1)
    src.concept_rows(AAPL, LATER)
    assert [m for u, m in sec.calls if u == AAPL_FACTS] == [86400, 0]  # lag: companyfacts asked again
    clock.t += 3601
    now.at = NOW + timedelta(hours=23)  # accepted 25 h ago: older than the companyfacts TTL
    src.concept_rows(AAPL, LATER)
    assert [m for u, m in sec.calls if u == AAPL_FACTS] == [86400, 0]  # no longer rechecked


def test_read_dated_and_the_as_of_semantics_are_unchanged(fresh, clock):
    sec, now = FakeSec(), Now()
    src = fresh(sec, now)
    flt = {"entity_scheme": "cik", "entity_value": [AAPL]}
    old = datetime(2024, 1, 1, tzinfo=UTC)
    rows, fetched = src.read_dated("fundamentals", as_of=old, filters=flt, columns=None, limit=None)
    assert fetched == NOW
    assert rows == _read(src, as_of=old) and {r["filing_ref"] for r in rows} == {AAPL_K23}
    assert src.read_dated("fundamentals", as_of=old, filters={**flt, "entity_scheme": ["lei"]},
                          columns=None, limit=None) == ([], None)


def test_sec_fetched_at_is_the_disk_cache_write_time(tmp_path, clock):
    from myopenfund_mcp.live.cache import DiskCache
    from myopenfund_mcp.live.sec import CachedSec

    cache = DiskCache(tmp_path, max_bytes=10**8)
    first = LiveSource(CachedSec(FakeSec(), cache), _settings(), clock=clock, now=Now())
    first.concept_rows(AAPL, LATER)
    first.close()
    written = datetime(2026, 11, 25, 11, 30, tzinfo=UTC)
    for f in (tmp_path / "http").rglob("*"):
        if f.is_file():
            os.utime(f, (written.timestamp(), written.timestamp()))
    # a later process: its memo is empty, the disk cache answers (bodies younger than the TTLs)
    second = LiveSource(CachedSec(FakeSec(), cache), _settings(cache_ttl_submissions_h=8760,
                        cache_ttl_companyfacts_h=8760), clock=clock, now=Now())
    try:
        _, fetched = second.concept_rows_dated(AAPL, LATER)
        assert fetched == written
        assert second.filings_dated(AAPL, forms=None, period_from=None, period_to=None)[1] == written
    finally:
        second.close()


def test_the_tables_rest_on_the_filing_list_the_router_reads(fresh, clock):
    """A newer filing list (the router's store check reads it through filings()) is the one the
    tables are checked against at the next call: the router never sees a filing the live answer lacks."""
    sec, now = FakeSec(), Now()
    src = fresh(sec, now)
    src.concept_rows(AAPL, LATER)
    clock.t += 1800
    src.filings(AAPL, forms=None, period_from=None, period_to=None)  # memo hit: no new list
    clock.t += 1801  # the first list expired; the tables were checked against it
    _list_new_quarter(sec, NOW - timedelta(days=30))
    assert src.filings(AAPL, forms=None, period_from=None, period_to=None)[0].accession == NEW_Q
    n = sec.urls().count(AAPL_FACTS)
    src.concept_rows(AAPL, LATER)
    assert sec.urls().count(AAPL_FACTS) == n + 1  # the router's list showed NEW_Q: rebuilt


def test_a_recheck_through_a_kept_list_expires_with_that_list(fresh, clock):
    sec, now = FakeSec(), Now()
    src = fresh(sec, now)
    src.concept_rows(AAPL, LATER)  # tables and list read at t0
    clock.t += 3601
    src.filings(AAPL, forms=None, period_from=None, period_to=None)  # list read again at t1
    clock.t += 1800
    src.concept_rows(AAPL, LATER)  # checked against the t1 list (kept): no request
    clock.t += 1801  # the t1 list expired
    _list_new_quarter(sec, NOW - timedelta(days=30))
    n = sec.urls().count(AAPL_FACTS)
    src.concept_rows(AAPL, LATER)
    assert sec.urls().count(AAPL_FACTS) == n + 1


class _FailingSec(FakeSec):
    """A FakeSec whose ``fail`` (a URL substring -> exception) answers instead of the body."""

    def __init__(self):
        super().__init__()
        self.fail: dict[str, Exception] = {}

    def get_bytes(self, url, *, max_age_s=None):
        for part, exc in self.fail.items():
            if part in url:
                with self._lock:
                    self.calls.append((url, max_age_s))
                raise exc
        return super().get_bytes(url, max_age_s=max_age_s)


def test_an_sec_failure_on_the_recheck_keeps_the_tables_until_the_failure_ttl(fresh, clock):
    sec, now = _FailingSec(), Now()
    src = fresh(sec, now)
    src.concept_rows(AAPL, LATER)
    clock.t += 3601
    sec.fail["/submissions/"] = SecUnavailable("down")
    rows, fetched = src.concept_rows_dated(AAPL, LATER)  # served from the tables, dated
    assert rows[0] and fetched == NOW
    n = len(sec.calls)
    src.concept_rows(AAPL, LATER)
    assert len(sec.calls) == n  # not asked again before MOF_SEC_FAILURE_TTL_S
    clock.t += 61
    del sec.fail["/submissions/"]
    _list_new_quarter(sec, NOW - timedelta(days=30))
    src.concept_rows(AAPL, LATER)
    assert sec.urls().count(AAPL_FACTS) == 2  # rechecked after the failure TTL: rebuilt


def test_a_new_8k_alone_does_not_refetch_companyfacts(fresh, clock):
    sec, now = FakeSec(), Now()
    src = fresh(sec, now)
    src.concept_rows(AAPL, LATER)
    stamp = (NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    filings = [("0000320193-26-000088", stamp, "8-K", "2026-11-25", ""), *AAPL_FILINGS]
    sec.routes[AAPL_SUB] = json.dumps(
        submissions_main(AAPL, name="Apple Inc.", tickers=("AAPL",), former=AAPL_FORMER, filings=filings)
    ).encode()
    clock.t += 3601
    src.concept_rows(AAPL, LATER)
    assert sec.urls().count(AAPL_FACTS) == 1


def _cached(tmp_path):
    from myopenfund_mcp.live.cache import DiskCache
    from myopenfund_mcp.live.sec import CachedSec

    cache = DiskCache(tmp_path, max_bytes=10**8)
    return cache, FakeSec(), (lambda fake: CachedSec(fake, cache))


def _age(cache, url: str, written: datetime) -> None:
    from myopenfund_mcp.live.cache import cache_key

    key = cache_key(url)
    path = cache.root / "http" / key[:2] / key
    os.utime(path, (written.timestamp(), written.timestamp()))


def test_a_first_build_refetches_companyfacts_older_than_a_listed_filing(tmp_path, clock):
    """Restart, eviction or warm: the companyfacts on disk predates a filing the fresh list shows."""
    cache, sec, cached = _cached(tmp_path)
    real_now = datetime.now(UTC)
    first = LiveSource(cached(sec), _settings(), clock=clock, now=lambda: real_now)
    first.concept_rows(AAPL, LATER)
    first.close()
    _age(cache, AAPL_FACTS, real_now - timedelta(hours=2))  # companyfacts read 2 h ago
    _list_new_quarter(sec, real_now - timedelta(hours=1))  # a 10-Q since; the list is read again
    _age(cache, AAPL_SUB, real_now - timedelta(hours=3))  # expired on disk: SEC answers
    second = LiveSource(cached(sec), _settings(), clock=clock, now=lambda: real_now)
    try:
        n = len(sec.calls)
        _, fetched = second.concept_rows_dated(AAPL, LATER)
        assert [m for u, m in sec.calls[n:] if u == AAPL_FACTS] == [0]  # disk hit, then from SEC
        assert fetched >= real_now - timedelta(seconds=5)  # the refetched companyfacts dates them
    finally:
        second.close()


def test_a_first_build_refetches_companyfacts_that_lag_a_recent_filing(tmp_path, clock):
    """A new process: the companyfacts on disk was read after the newest 10-Q was accepted but before
    SEC added its facts (companyfacts lags the filing list); the first build asks SEC again."""
    cache, sec, cached = _cached(tmp_path)
    real_now = datetime.now(UTC)
    _list_new_quarter(sec, real_now - timedelta(minutes=125))  # 10-Q accepted at 16:05
    first = LiveSource(cached(sec), _settings(), clock=clock, now=lambda: real_now)
    first.concept_rows(AAPL, LATER)
    first.close()
    _age(cache, AAPL_FACTS, real_now - timedelta(hours=2))  # companyfacts read at 16:10, without its facts
    _age(cache, AAPL_SUB, real_now - timedelta(hours=3))  # expired on disk: SEC answers
    second = LiveSource(cached(sec), _settings(), clock=clock, now=lambda: real_now)  # 18:10
    try:
        n = len(sec.calls)
        _, fetched = second.concept_rows_dated(AAPL, LATER)
        assert [m for u, m in sec.calls[n:] if u == AAPL_FACTS] == [0]  # disk hit, then from SEC
        assert fetched >= real_now - timedelta(seconds=5)  # the refetched companyfacts dates them
    finally:
        second.close()


def test_a_failed_first_build_refetch_is_retried_after_the_failure_ttl(tmp_path, clock):
    """The first build stores the tables read from disk, then the companyfacts refetch fails: the next
    call after MOF_SEC_FAILURE_TTL_S asks SEC again rather than serving the old tables for an hour."""
    from myopenfund_mcp.live.cache import DiskCache
    from myopenfund_mcp.live.sec import CachedSec

    cache, sec = DiskCache(tmp_path, max_bytes=10**8), _FailingSec()
    real_now = datetime.now(UTC)
    first = LiveSource(CachedSec(sec, cache), _settings(), clock=clock, now=lambda: real_now)
    first.concept_rows(AAPL, LATER)
    first.close()
    _age(cache, AAPL_FACTS, real_now - timedelta(hours=2))  # companyfacts read 2 h ago
    _list_new_quarter(sec, real_now - timedelta(hours=1))  # a 10-Q since; the list is read again
    _age(cache, AAPL_SUB, real_now - timedelta(hours=3))  # expired on disk: SEC answers
    second = LiveSource(CachedSec(sec, cache), _settings(), clock=clock, now=lambda: real_now)
    try:
        sec.fail[AAPL_FACTS] = SecUnavailable("down")
        with pytest.raises(SecUnavailable):
            second.concept_rows_dated(AAPL, LATER)
        clock.t += 61  # past MOF_SEC_FAILURE_TTL_S, well before the hourly recheck
        del sec.fail[AAPL_FACTS]
        n = len(sec.calls)
        _, fetched = second.concept_rows_dated(AAPL, LATER)
        assert [m for u, m in sec.calls[n:] if u == AAPL_FACTS] == [0]  # asked SEC again
        assert fetched >= real_now - timedelta(seconds=5)  # not the 2 h old tables
    finally:
        second.close()


def test_a_filing_list_from_the_disk_cache_expires_with_its_age(tmp_path, clock):
    cache, sec, cached = _cached(tmp_path)
    real_now = datetime.now(UTC)
    src = LiveSource(cached(sec), _settings(), clock=clock, now=lambda: real_now)
    try:
        src.filings(AAPL, forms=None, period_from=None, period_to=None)
        _age(cache, AAPL_SUB, real_now - timedelta(minutes=50))
        src2 = LiveSource(cached(sec), _settings(), clock=clock, now=lambda: real_now)
        src2.filings(AAPL, forms=None, period_from=None, period_to=None)  # a 50-minute-old disk hit
        stamp = src2._archives[AAPL][0]  # the memo's stamp: set back by the body's age
        clock.t += 599
        assert src2._fresh(stamp, 3600)
        clock.t += 2  # 60 min since SEC sent it, 10 since it was read
        assert not src2._fresh(stamp, 3600)
        src2.close()
    finally:
        src.close()
