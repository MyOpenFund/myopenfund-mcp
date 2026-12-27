"""A synthetic market store in tmp_path (the real open-data-store writer and publisher), and a fake live
adapter (market-data's Tiingo adapter on an httpx mock transport). Nothing here is real data.

One owner per install: every row of the store is readable; the declarations in ``sources`` describe each
source's licence and never gate. Adversarial on purpose:
- every source a series uses is declared in the store's ``sources`` dataset (open-data-store 0.4 publishes a
  market batch only once its source is declared): the adapters ``tiingo`` and ``massive``, ``openfigi`` and
  ``sec`` for the identifiers, and the user's own file source ``my_broker`` (``USER_SOURCE``, origin file);
- instrument I2 is named only by a ``my_broker`` label (``USER_LABEL``) and priced by a ``my_broker`` series
  (``USER_TOKEN``, an opaque token): the label and the token never reach a stored row of the output (keyed by
  instrument_id only);
- I1 has a ticker and a FIGI from openfigi and a CIK from sec, and one dividend;
- ``seed_market(overlap=True)`` adds a massive series of I1 overlapping tiingo's on the last three sessions,
  at other closes: two sources on one instrument (the precedence decides);
- ``seed_market(conflict=True)`` adds a second tiingo series of I1 (``tiingo:AAZ``) with another close on
  the first session: two series of one source disagree, which no precedence resolves;
- ``seed_market(public_alias=True)``: ``my_broker`` also names I2 by ``BBB``, a public ticker the fake
  live source serves;
- ``seed_market(etf_alias="TLT")``: ``my_broker`` also names I2 (or ``alias_of``) by that ticker of the ETF
  catalogue;
- ``seed_market(two_files=True)`` adds a second file source, ``old_broker`` (``OTHER_FILE_SOURCE``), with a
  series of I2 at other closes: two file sources on one instrument, which only a precedence orders;
- ``seed_market(late=True)``, for ``as_of``: a correction of I1's first close (``CORRECTED_CLOSE``) and a
  second dividend of I1 (ex-date DAYS[3]), both known only at ``LATE`` (after END): an ``as_of`` before
  ``LATE`` sees the original close and no second dividend, one after sees both.
"""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pyarrow as pa
from open_data_store.config import StoreConfig
from open_data_store.contracts.standard.market import (
    CORPORATE_ACTIONS,
    INSTRUMENT_IDENTIFIERS,
    MARKET_CONTRACTS,
    PRICES,
)
from open_data_store.contracts.standard.sources import SOURCES
from open_data_store.publisher import approve_contract, publish_pending
from open_data_store.sources import SourceInfo, sources_table
from open_data_store.writer import write_batch

START, END = date(2025, 6, 2), date(2025, 6, 6)
NOW = datetime(2025, 6, 10, 12, 0, tzinfo=UTC)
LOADED = datetime(2025, 6, 8, 0, 0, tzinfo=UTC)
I1, I2 = "mof:" + "1" * 32, "mof:" + "2" * 32
FIGI1, CIK1 = "BBG000FAKE01", "0000000042"
USER_SOURCE, OTHER_FILE_SOURCE = "my_broker", "old_broker"
USER_LABEL, USER_TOKEN = "PRVLABELQ", "usr_tok_9f3a"
KEY = "synthetic-tiingo-key-0000"
#: prices rows per source in the store
N_TIINGO, N_USER = 5, 5
#: the declarations the fixture stores (synthetic licences)
DECLARED = (
    SourceInfo("tiingo", "synthetic adapter terms", redistribution=False),
    SourceInfo("massive", "synthetic adapter terms", redistribution=False),
    SourceInfo("openfigi", "synthetic open terms"),
    SourceInfo("sec", "synthetic public data"),
    SourceInfo(USER_SOURCE, "my own broker export, personal use", redistribution=False, origin="file"),
)
#: the XNYS sessions of the range (Monday to Friday, no holiday) and their closes (16:00 New York, EDT), written
#: out: the calendar module needs exchange_calendars, which only the [market] extra installs, and the
#: datasets tests read this store without it
DAYS = [START + timedelta(days=i) for i in range(5)]
_CLOSES = {d: datetime(d.year, d.month, d.day, 20, 0, tzinfo=UTC) for d in DAYS}


def _price(source: str, symbol: str, day: date, close: float) -> dict:
    return {"source_symbol": symbol, "open": None, "high": None, "low": None, "close": close, "volume": 10,
            "currency": "USD", "price_basis": "raw", "known_at_basis": "session_close", "valid_date": day,
            "known_at": _CLOSES[day], "known_at_kind": "published", "source_code": source, "source_doc_id": None}


def _ident(instrument: str, scheme: str, value: str, source: str) -> dict:
    return {"instrument_id": instrument, "id_scheme": scheme, "id_value": value, "valid_to": None,
            "link_reason": None, "known_at_basis": "load_time", "valid_date": date(2000, 1, 1), "known_at": LOADED,
            "known_at_kind": "collected", "source_code": source, "source_doc_id": None}


#: when the late correction and the late dividend of ``seed_market(late=True)`` became known
LATE = datetime(2025, 6, 9, 12, 0, tzinfo=UTC)
CORRECTED_CLOSE = 150.0
LATE_DIVIDEND = 5.0
#: closes of the massive series of I1 (``seed_market(overlap=True)``), on DAYS[2:]
MASSIVE_CLOSES = (500.0, 501.0, 502.0)


#: closes of the old_broker series of I2 (``seed_market(two_files=True)``)
OTHER_FILE_CLOSES = tuple(70.0 + i for i in range(len(DAYS)))


def seed_market(tmp_path, *, overlap: bool = False, conflict: bool = False,
                public_alias: bool = False, two_files: bool = False, late: bool = False,
                etf_alias: str | None = None, alias_of: str = I2) -> StoreConfig:
    cfg = StoreConfig(data_root=tmp_path / "store", catalog=str(tmp_path / "meta.ducklake"))
    for contract in (*MARKET_CONTRACTS, SOURCES):
        approve_contract(cfg, contract, "test")
    declared = list(DECLARED)
    if two_files:
        declared.append(SourceInfo(OTHER_FILE_SOURCE, "an older export", origin="file"))
    prices = [_price("tiingo", "AAA", d, 100.0 + i) for i, d in enumerate(DAYS)]
    prices += [_price(USER_SOURCE, USER_TOKEN, d, 20.0 + i) for i, d in enumerate(DAYS)]
    if two_files:
        prices += [_price(OTHER_FILE_SOURCE, "OLD2", d, c) for d, c in zip(DAYS, OTHER_FILE_CLOSES, strict=True)]
    if overlap:
        prices += [_price("massive", "AAA", d, c) for d, c in zip(DAYS[2:], MASSIVE_CLOSES, strict=True)]
    if conflict:
        prices.append(_price("tiingo", "AAZ", DAYS[0], 999.0))
    dividend = {"source_symbol": "AAA", "action_type": "cash_dividend_regular", "action_seq": 0,
                "source_action_type": "divCash", "announce_date": None, "record_date": None, "pay_date": None,
                "amount": 1.0, "currency": "USD", "amount_basis": None, "per_share_basis": None,
                "ratio_old": None, "ratio_new": None, "spinoff_symbol": None, "known_at_basis": "ex_date_assumed",
                "valid_date": DAYS[2], "known_at": _CLOSES[DAYS[1]], "known_at_kind": "published",
                "source_code": "tiingo", "source_doc_id": None}
    ids = [
        _ident(I1, "source_symbol", "tiingo:AAA", "tiingo"),
        _ident(I1, "ticker", "AAA", "openfigi"),
        _ident(I1, "composite_figi", FIGI1, "openfigi"),
        _ident(I1, "cik", CIK1, "sec"),
        _ident(I2, "source_symbol", f"{USER_SOURCE}:{USER_TOKEN}", USER_SOURCE),
        _ident(I2, "ticker", USER_LABEL, USER_SOURCE),
    ]
    if overlap:
        ids.append(_ident(I1, "source_symbol", "massive:AAA", "massive"))
    if conflict:
        ids.append(_ident(I1, "source_symbol", "tiingo:AAZ", "tiingo"))
    if public_alias:
        ids.append(_ident(I2, "ticker", "BBB", USER_SOURCE))
    if etf_alias:
        ids.append(_ident(alias_of, "ticker", etf_alias, USER_SOURCE))
    if two_files:
        ids.append(_ident(I2, "source_symbol", f"{OTHER_FILE_SOURCE}:OLD2", OTHER_FILE_SOURCE))
    write_batch(SOURCES, sources_table(declared, known_at=LOADED), landing_root=cfg.landing, run_id="t",
                producer="test")
    for contract, rows in ((PRICES, prices), (CORPORATE_ACTIONS, [dividend]), (INSTRUMENT_IDENTIFIERS, ids)):
        write_batch(contract, pa.Table.from_pylist(rows, schema=contract.schema), landing_root=cfg.landing,
                    run_id="t", producer="test")
    report = publish_pending(cfg)
    assert report.exit_code == 0, report
    if late:  # a later vintage: its own batch, published after the first
        correction = {**_price("tiingo", "AAA", DAYS[0], CORRECTED_CLOSE), "known_at": LATE}
        late_dividend = {**dividend, "action_seq": 0, "amount": LATE_DIVIDEND, "valid_date": DAYS[3],
                         "known_at": LATE}
        for contract, rows in ((PRICES, [correction]), (CORPORATE_ACTIONS, [late_dividend])):
            write_batch(contract, pa.Table.from_pylist(rows, schema=contract.schema), landing_root=cfg.landing,
                        run_id="t2", producer="test")
        report = publish_pending(cfg)
        assert report.exit_code == 0, report
    return cfg


# --- the fake live source ---------------------------------------------------------------------------
def _bar(day: str, close: float) -> dict:
    return {"date": f"{day}T00:00:00.000Z", "open": close, "high": close + 1, "low": close - 1, "close": close,
            "volume": 1000, "adjClose": close, "divCash": 0.0, "splitFactor": 1.0}


#: what the fake Tiingo knows: AAA and BBB (another ticker), nothing else
PAYLOADS = {
    "AAA": [_bar(d.isoformat(), 300.0 + i) for i, d in enumerate(DAYS)],
    "BBB": [_bar(d.isoformat(), 40.0 + i) for i, d in enumerate(DAYS)],
}


def fake_tiingo(requests: list | None = None, **adapter):
    """market-data's TiingoAdapter on a mock transport: no network, no quota file (``adapter``: other
    TiingoAdapter arguments, e.g. a state directory, ``per_hour``, ``sleep``)."""
    import httpx
    from market_data.adapters.tiingo import TiingoAdapter

    def answer(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        ticker = request.url.path.split("/")[3]
        if ticker not in PAYLOADS:
            return httpx.Response(404, json={"detail": "Error: Ticker not found"})
        return httpx.Response(200, content=json.dumps(PAYLOADS[ticker]).encode())

    kw = {"state_dir": None, "min_spacing_s": 0, "sleep": lambda s: None, "now": lambda: NOW, **adapter}
    return TiingoAdapter(KEY, transport=httpx.MockTransport(answer), **kw)
