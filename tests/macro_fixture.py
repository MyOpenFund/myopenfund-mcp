"""Synthetic macro data: a fake FRED (and calendars) on an httpx transport, and a store filled through macro-data's
own path. Nothing here is real data. Adversarial on purpose:
- UNRATE has five years of months, each published on the 5th of the next month; ``REVISED`` is revised a year later;
- its first version, of ``FIRST_VERSION``, already carries the months published before it;
- the store holds a euro-area series from the ECB only, without the Eurostat flash that gives its first releases;
- the store also holds a euro-area series known only as tier C (today's values standing for history);
- its calendar was read once, on ``CAPTURED``: one release of March 2025 is past its time, never seen as released.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from datetime import UTC, date, datetime

import httpx

KEY = "synthetic-fred-key-0000"
SERIES, FRED_CODE, TIER_C_SERIES = "us_unemployment_rate", "UNRATE", "ea_hicp_core_yoy"
ECB_ONLY_SERIES = "ea_hicp_yoy"
FIRST_VERSION = date(2020, 8, 5)  # FRED's first version, with the months before it
MONTHS = [date(2020 + i // 12, i % 12 + 1, 1) for i in range(60)]  # 2020-01 .. 2024-12
REVISED, REVISED_ON, REVISED_TO = date(2023, 5, 1), date(2024, 6, 20), 9.9
CAPTURED = datetime(2025, 2, 1, tzinfo=UTC)
PAST_DAY, NEXT_DAY = date(2025, 3, 7), date(2099, 1, 9)


def value(month: date) -> float:
    i = MONTHS.index(month)
    return round(4 + math.sin(i / 5) + (i * 7 % 5) / 10, 1)


def published(month: date) -> date:
    return max((month + dt.timedelta(days=32)).replace(day=5), FIRST_VERSION)


def _observations() -> list[dict]:
    out = []
    for m in MONTHS:
        end = (REVISED_ON - dt.timedelta(days=1)).isoformat() if m == REVISED else "9999-12-31"
        out.append({"realtime_start": published(m).isoformat(), "realtime_end": end, "date": m.isoformat(),
                    "value": str(value(m))})
        if m == REVISED:
            out.append({"realtime_start": REVISED_ON.isoformat(), "realtime_end": "9999-12-31",
                        "date": m.isoformat(), "value": str(REVISED_TO)})
    return out


def _ics(day: date, title: str) -> bytes:
    d = day.strftime("%Y%m%d")
    return (f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:{d}T083000\r\n"
            f"SUMMARY:{title}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n").encode()


def transport(seen: list | None = None, *, down: bool = False, calendars_down: bool = False,
              fred: tuple[int, str] | None = None):
    """``fred``: the (HTTP status, error message) FRED gives to every request."""
    def answer(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(req)
        path = req.url.path
        if fred and "stlouisfed.org" in req.url.host:
            return httpx.Response(fred[0], json={"error_message": fred[1]}, headers={"Retry-After": "0"})
        if "bls.gov" in req.url.host and not calendars_down:
            return httpx.Response(200, content=_ics(NEXT_DAY, "Consumer Price Index"))
        if "bea.gov" in req.url.host and not calendars_down:
            return httpx.Response(200, content=_ics(NEXT_DAY, "GDP (Advance Estimate)\\, 4th Quarter 2098"))
        if "/eurostat/api/dissemination/" in path and not down:  # today's values only: tier C
            return httpx.Response(200, content=b"TIME_PERIOD,OBS_VALUE\n2024-11,2.7\n2024-12,2.7\n")
        if "stlouisfed.org" not in req.url.host or down:
            return httpx.Response(404, json={"error_message": f"refused for {KEY}"})
        if path.endswith("/series/vintagedates"):
            days = sorted({o["realtime_start"] for o in _observations()})
            return httpx.Response(200, json={"count": len(days), "vintage_dates": days})
        if path.endswith("/series/observations"):
            obs = _observations()
            return httpx.Response(200, json={"count": len(obs), "offset": 0, "limit": 100000, "observations": obs})
        if req.url.params["series_id"] != FRED_CODE:
            return httpx.Response(400, json={"error_message": "Bad Request.  The series does not exist."})
        return httpx.Response(200, content=json.dumps({"seriess": [{
            "id": FRED_CODE, "title": "Unemployment Rate", "frequency": "Monthly", "frequency_short": "M",
            "units": "Percent", "units_short": "%", "seasonal_adjustment": "Seasonally Adjusted",
            "seasonal_adjustment_short": "SA", "observation_start": "2020-01-01", "observation_end": "2024-12-01",
            "realtime_start": "2025-01-05", "realtime_end": "2025-01-05", "last_updated": "2025-01-05 07:31:02-06",
            "popularity": 1}]}).encode())

    return httpx.MockTransport(answer)


def seed_macro(home):
    """A StoreConfig: UNRATE through `pull --write`, its naive surprises, a tier-C series, a calendar."""
    import pyarrow as pa
    from macro_data.catalog import load_catalog
    from macro_data.contracts import MACRO_FETCH_LOG, MACRO_OBSERVATIONS, MACRO_RELEASES, MACRO_SURPRISES
    from macro_data.pipeline import publish
    from macro_data.standalone import init_local, pull
    from macro_data.surprises import NAIVE_V2, compute_surprises
    from open_data_store.publisher import publish_pending
    from open_data_store.reader import Store
    from open_data_store.sources import published_sources

    profile = init_local(home)
    cfg = profile.store_config
    assert pull(FRED_CODE, profile=profile, write=True, transport=transport()).status == "ok"
    with Store.open(cfg) as s:
        surprises = compute_surprises(s, load_catalog(), series_ids=[SERIES], methods=(NAIVE_V2,)).table
    assert surprises.num_rows
    base = {"known_at_kind": "collected", "rule_version": 1, "source_doc_id": None}
    tier_c = [{**base, "valid_date": m, "known_at": CAPTURED, "known_at_basis": "backfill_fetch",
               "source_code": "eurostat", "series_id": TIER_C_SERIES, "period": m.isoformat()[:7], "frequency": "M",
               "provider_key": next(x.provider_key for x in load_catalog().entries[TIER_C_SERIES].segments
                                    if x.source_code == "eurostat"),
               "value": 2.0, "status": "ok", "pit_tier": "C", "vintage_label": None, "curve_id": None,
               "tenor_months": None, "fetch_id": "f", "observed_at": None, "initial_backfill": True,
               "known_at_provider": None, "date_correction_id": None} for m in MONTHS[-3:]]
    entry = load_catalog().entries[ECB_ONLY_SERIES]
    ecb = [{**tier_c[0], "valid_date": m, "known_at": datetime(2025, 1, 20 + i, tzinfo=UTC), "pit_tier": "A",
            "known_at_kind": "published", "known_at_basis": "release_rule", "source_code": "ecb_rtd",
            "series_id": ECB_ONLY_SERIES, "period": m.isoformat()[:7], "initial_backfill": False,
            "provider_key": next(x.provider_key for x in entry.segments if x.source_code == "ecb_rtd")}
           for i, m in enumerate(MONTHS[-3:])]
    events = [{**base, "valid_date": d, "known_at": CAPTURED, "known_at_basis": "fetch_time",
               "source_code": "bls_calendar", "release_id": "bls.employment_situation",
               "release_name": "Employment Situation", "reference_period": "unstated", "round": "single",
               "scheduled_at": datetime(d.year, d.month, d.day, 13, 30, tzinfo=UTC), "released_at": None}
              for d in (PAST_DAY, NEXT_DAY)]
    fetch = {**base, "valid_date": CAPTURED.date(), "known_at": CAPTURED, "known_at_basis": "fetch_time",
             "source_code": "bls_calendar", "fetch_id": "c", "provider_key": None, "request": "{}", "status": "ok",
             "payload_bytes": 1, "archive_ref": None, "payload_sha256": None}
    tables = {c: pa.Table.from_pylist(rows, schema=c.schema) for c, rows in (
        (MACRO_OBSERVATIONS, [*tier_c, *ecb]), (MACRO_RELEASES, events), (MACRO_FETCH_LOG, [fetch]))}
    with Store.open(cfg) as s:
        known = published_sources(s)
    step = publish({**tables, MACRO_SURPRISES: surprises}, landing=cfg.landing, run_id="t", write=True,
                   published_sources=known)
    assert step.status == "ok", step
    assert publish_pending(cfg).exit_code == 0
    return cfg
