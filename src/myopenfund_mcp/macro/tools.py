"""The `macro` toolset over macro-data's public API (`macro_data.search`, `read`, `live`): which series exist, their
values, the release calendar and the surprises. Nothing is computed here: the point-in-time rules, the tiers, the
refusals and what must be said with a result (`findings`) are the library's.

Where a call reads (`mode`, default MOF_MACRO_SOURCE), on the store of MOF_COMPANIES_CATALOG:

- ``store``: the store only; ``live``: the official sources only (nothing stored);
- ``auto``, series and surprises: the store when it holds the series, else live with a ``reason`` (``no_store``,
  ``not_in_store``, ``store_no_data``, ``store_unavailable``). With an explicit ``as_of`` a failing store is an
  error, never traded for a live read, which dates releases by rule (the store can date one later, never earlier);
- ``auto``, calendar: live without ``as_of`` (what comes next is what the official calendars say today), the store
  with a past one (a live calendar is only known as of now).

Tier C rows (today's values standing for history) come only with ``allow_tier_c``. A live read runs in one of
MOF_MACRO_LIVE_CONCURRENCY slots within MOF_MACRO_LIVE_TIMEOUT_S; one past its time is abandoned, not stopped, and
keeps its slot until it ends. Keys are read from this process's environment by macro-data, never an argument, and
no provider message is forwarded: a refused key and a rate limit have their own words, the log the HTTP status.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from functools import partial
from typing import Annotated, Literal

from fastmcp import FastMCP
from macro_data import live, read, search
from macro_data.adapters.base import MissingKeyError
from macro_data.standalone import UnknownSeries
from macro_data.vocab import SURPRISE_METHOD_NOTES
from pydantic import Field

from ..asof import AS_OF_DESCRIPTION, AsOf, parse_as_of
from ..auth import tier_check
from ..config import Settings
from ..errors import (
    BACKEND_UNAVAILABLE,
    INVALID_ARGUMENT,
    LIMIT_EXCEEDED,
    MACRO_BUSY,
    MACRO_KEY_MISSING,
    MACRO_LIVE_UNSUPPORTED,
    MACRO_NO_SURPRISE,
    MACRO_UNKNOWN_SERIES,
    NOT_FOUND,
    RESULT_TOO_LARGE,
    TIMEOUT,
    error_code,
    tool_error,
)
from ..offload import LiveSlots, off_loop
from ..paging import cap_result

log = logging.getLogger("myopenfund_mcp.macro")

STORE, LIVE = "store", "live"
NO_STORE, NOT_IN_STORE, STORE_NO_DATA = "no_store", "not_in_store", "store_no_data"
STORE_UNAVAILABLE = "store_unavailable"
NOW = "now"
HINT = "narrow the date range"
READS = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}
FINDS = {**READS, "openWorldHint": False}
SERIES_HELP = ("A series_id from macro_catalog (us_cpi_sa_index), or any FRED code (CPIAUCSL)")
MODE_HELP = "auto: the store when it holds it, else live; store; live. Omitted = the server's MOF_MACRO_SOURCE"
START_HELP = "First period, ISO date YYYY-MM-DD. Omitted = the latest periods; earlier_periods counts the others"
END_HELP = "Last period, ISO date YYYY-MM-DD"
DATES_NOTE = "period: what the number is about; known_at: when it became public (UTC)"
KIND_NOTE = ("known_at_kind: published (official time), estimated (dated by the release rule), collected (when we "
             "first saw it)")
METADATA_NOTE = ("values are as known at as_of; the series' description, the dating rules and the corrected dates "
                 "are read as they stand now")
RULE_NOTE = "live: release times come from the usual schedule, a store may date a release an hour or a day later"
TIER_C_NOTE = ("rows with pit_tier C are today's values standing for history: not what was known at the time, never "
               "for a test on past data")
CALENDAR_NOTE = ("only the releases of releases_covered are known here: another release is unknown, not absent. "
                 "time_basis rule: the calendar gives the day only, the hour is the usual one")
MOVED_NOTE = ("a release moved to another day can still show on its first day; unconfirmed: its time has passed and "
              "the calendar was not seen to confirm it")
BACKFILL_NOTE = ("initial_backfill: already in the first version the source gives, so public before known_at, which "
                 "dates that version")
EMPTY_NOTE = "no row: nothing of this series was known at as_of (it starts later, or its first version came later)"
LATEST_NOTE = ("latest_period, latest_known_at: the newest of the whole series as read, whatever the range; if they are "
               "old, the source read may be behind")
RANGE_NOTE = ("no row in the range asked, though the series has others (latest_period): not a sign that nothing was "
              "published")
#: macro-data's words for a failed request: the source, then the status (alone, or after its last try)
_HTTP_FAILED = re.compile(r"(\w+): (?:HTTP (\d{3})\b|gave up after \d+ attempts \(HTTP (\d{3})\))")
_SURPRISE_KEYS = ("round", "released_at", "actual", "expected", "surprise", "surprise_std", "method_version",
                  "expectation_source", "expectation_known_at", "expectation_flag")
_EVENT_KEYS = ("scheduled_at", "released_at", "event_status", "release_id", "release_name", "round", "time_basis")


def _date(value: str | None, name: str) -> dt.date | None:
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError:
        raise tool_error(INVALID_ARGUMENT, f"{name} must be an ISO date, YYYY-MM-DD") from None


def _range(start: str | None, end: str | None) -> tuple[dt.date | None, dt.date | None]:
    first, last = _date(start, "start"), _date(end, "end")
    if first and last and first > last:
        raise tool_error(INVALID_ARGUMENT, "start is after end")
    return first, last


def _unknown(series_id: str):
    return tool_error(MACRO_UNKNOWN_SERIES, f"no series {series_id!r}: find its series_id with macro_catalog, or "
                                            "pass a FRED code")


def _describe(s) -> dict:
    """What a series is (a search hit, or the catalogue entry of a live read)."""
    return {"series_id": s.series_id, "title": s.title, "area": s.area, "unit": s.unit, "frequency": s.frequency,
            "seasonal_adjustment": s.seasonal_adjustment}


def _findings(said) -> list[dict]:
    return [{"code": f.code, "detail": f.detail} for f in said]


class _Rows:
    """The rows of one answer, wherever they were read (None: the series has none of this kind)."""

    def __init__(self, about, rows: list[dict] | None, findings: list[dict]):
        self.about, self.rows, self.findings = about, rows, findings


def _live_failure(what: str, text: str):
    """The answer to a failed live read. ``text``, macro-data's message, is read here and never passed on: the
    log gets the source and the HTTP status, the caller our own words."""
    failed = _HTTP_FAILED.match(text)
    source, status = (failed[1], int(failed[2] or failed[3])) if failed else (None, None)
    log.warning("macro: live read failed (%s%s)", what, f", {source}: HTTP {status}" if failed else "")
    if status == 429:
        return tool_error(LIMIT_EXCEEDED, f"the rate limit of the live source ({source}) is reached (HTTP 429): "
                                          "try again in a minute")
    if source == "alfred" and (status == 401 or status == 400 and "variable api_key" in text.lower()):
        return tool_error(MACRO_KEY_MISSING, "FRED refused the key in this server's FRED_API_KEY: check it (free at "
                                             "fred.stlouisfed.org; it is never a tool argument)")
    return tool_error(BACKEND_UNAVAILABLE, "the live macro source cannot be read right now; try again later")


def _calendar_of(release_id: str) -> str:
    """The calendar that would list a release: bls.cpi, bls_calendar."""
    return f"{release_id.split('.')[0]}_calendar"


def _not_covered(release_id: str, covered: list[str], missing: dict[str, str]):
    """The answer for a release no calendar read lists: unknown, never an empty month."""
    own = _calendar_of(release_id)
    if own in missing:
        contact = ("; it needs MACRO_DATA_CONTACT_EMAIL in this server's environment"
                   if missing[own] == "no_contact" else "")
        return tool_error(NOT_FOUND, f"release {release_id!r} is unknown here, not absent: its calendar, {own}, was "
                                     f"not read ({missing[own]}{contact})")
    unread = "; not read: " + ", ".join(f"{c} ({why})" for c, why in missing.items()) if missing else ""
    return tool_error(NOT_FOUND, f"release {release_id!r} is unknown here, not absent: no calendar read lists it. "
                                 f"Releases covered: {', '.join(covered) or 'none'}{unread}")


def build_macro_toolset(store, settings: Settings, *, auth_enabled: bool, transport=None) -> FastMCP:
    """``store``: the CompaniesStore (its open-data-store holds the macro datasets) or None. ``transport``: an
    httpx transport for every live request (tests only)."""
    mk = FastMCP("macro", mask_error_details=True)
    auth = tier_check("read", auth_enabled=auth_enabled)

    async def from_store(fn):
        return await off_loop(lambda: store.call(fn), settings.companies_query_timeout_s,
                              what="the macro data", hint=HINT)

    slots = LiveSlots(settings.macro_live_concurrency, partial(off_loop, what="the live macro source", hint=(
        "a series with many revisions can take longer: raise MOF_MACRO_LIVE_TIMEOUT_S")))

    async def from_live(fn, series_id: str | None = None):
        """``fn()`` in a live slot, macro-data's refusals mapped to codes."""
        if not slots.take():
            raise tool_error(MACRO_BUSY, f"{settings.macro_live_concurrency} live read(s) already running "
                                         "(MOF_MACRO_LIVE_CONCURRENCY, an abandoned one included until it ends); "
                                         "try again in a moment")
        try:
            return await slots.run(fn, settings.macro_live_timeout_s)
        except live.LiveUnsupported as exc:  # macro-data's own reason: series, source and date only
            raise tool_error(MACRO_LIVE_UNSUPPORTED, str(exc)) from None
        except UnknownSeries:
            raise _unknown(series_id) from None
        except MissingKeyError:
            raise tool_error(MACRO_KEY_MISSING, "no FRED key in this server's environment: set FRED_API_KEY (free "
                                                "at fred.stlouisfed.org; it is never a tool argument)") from None
        except Exception as exc:  # a fixed message: a provider's text may quote the request
            if error_code(exc, "") == TIMEOUT:
                raise
            raise _live_failure(type(exc).__name__, str(exc)) from None

    def pick_mode(mode: str | None) -> str:
        how = mode or settings.macro_source
        if how == STORE and store is None:
            raise tool_error(INVALID_ARGUMENT, "this server has no store (MOF_COMPANIES_CATALOG unset): use mode "
                                               "auto or live")
        return how

    async def routed(how: str, pinned: bool, series_id: str, stored_fn, live_fn) -> tuple[_Rows, str, str | None]:
        """(rows, store or live, reason). ``stored_fn(s, about)`` reads the store for a series it knows."""

        def go(s):
            about = search.stored_series(s, series_id)
            if about is None:
                return NOT_IN_STORE
            with read.collect_findings() as said:
                rows, held = stored_fn(s, about)
            return _Rows(about, rows, _findings(said)) if held else STORE_NO_DATA

        reason = None
        if how != LIVE and store is None:
            reason = NO_STORE
        elif how != LIVE:
            try:
                answer = await from_store(go)
            except Exception as exc:  # the store failed: its text is never forwarded
                log.warning("macro: store read failed (%s)", type(exc).__name__)
                if how == STORE or pinned:  # with as_of, auto never trades the store for a live read
                    if error_code(exc, "") == TIMEOUT:
                        raise
                    raise tool_error(BACKEND_UNAVAILABLE, "the macro data store cannot be read right now; try "
                                                          "again later") from None
                answer = STORE_UNAVAILABLE
            if isinstance(answer, _Rows):
                return answer, STORE, None
            if how == STORE and answer == NOT_IN_STORE:
                raise _unknown(series_id)
            if how == STORE:
                raise tool_error(NOT_FOUND, f"the store lists {series_id!r} but does not hold what this call "
                                            "needs (never loaded, or without the source of its first releases)")
            reason = answer
        got = await from_live(live_fn, series_id)
        if got.status == "error":
            failed = next((f for step in got.steps for f in step.findings if f.code == "fetch_failed"), None)
            raise _live_failure("ended in error", failed.detail if failed else "")
        said = [f for step in got.steps for f in step.findings]
        return _Rows(got.entry, got.table.to_pylist(), _findings(said)), LIVE, reason

    def window(rows: list[dict], day: str, first, last) -> tuple[list[dict], int]:
        """(the rows of the range, how many earlier ones a call without start leaves out)."""
        kept = [r for r in rows if (first is None or r[day] >= first) and (last is None or r[day] <= last)]
        earlier = 0
        if first is None and len(kept) > settings.macro_default_periods:
            earlier = len(kept) - settings.macro_default_periods
            kept = kept[earlier:]
        if len(kept) > settings.macro_max_rows:
            raise tool_error(RESULT_TOO_LARGE, f"{len(kept)} rows (cap {settings.macro_max_rows}); {HINT}")
        return kept, earlier

    def head(got: _Rows, kept: list[dict], day: str, label: str, origin: str, reason: str | None,
             when: dt.datetime, pinned: bool) -> dict:
        """``day``, ``label``: the columns of a period's first day and name."""
        notes = [DATES_NOTE, LATEST_NOTE]
        if pinned:
            notes.append(METADATA_NOTE)
        if origin == LIVE:
            notes.append(RULE_NOTE)
        # tier C rows, when asked for, may have been captured after a pinned as_of: they date nothing here. Without
        # one every row counts: a live capture is stamped as it is read, after ``when``
        known = [r for r in got.rows if not pinned or r["known_at"] <= when]
        newest = max(known, key=lambda r: r[day], default=None)
        if newest and not kept:
            notes.append(RANGE_NOTE)
        return {**_describe(got.about), "source": origin, **({"reason": reason} if reason else {}),
                "as_of": when.isoformat(), "as_known": when.isoformat() if pinned else NOW,
                "latest_period": newest[label] if newest else None,
                "latest_known_at": max((r["known_at"] for r in known), default=None),
                "notes": notes, "findings": got.findings}

    def instant(as_of) -> tuple[dt.datetime, bool]:
        """(the instant read, whether the call pins a past one): a future as_of knows nothing more than now."""
        now = dt.datetime.now(dt.UTC)
        when = min(parse_as_of(as_of), now)
        return when, as_of is not None and when < now

    @mk.tool(name="catalog", auth=auth, annotations=FINDS)
    async def macro_catalog(
        query: Annotated[str, Field(max_length=100, description=(
            "What the series measures, in English words: \"euro area inflation\", \"US jobs\", \"10 year treasury\". "
            "Every word must match"))],
    ) -> dict:
        """Which macro series exist (official US and euro-area statistics, yields, nowcasts, forecasts), by what
        they measure. Gives the `series_id` the other macro tools take. `live`: readable without a store;
        `in_store`: this server's store lists it. No match does not mean the figure does not exist: any FRED code
        works in macro_series."""
        def go(s):
            return search.search_series(query, store=s)

        try:  # the catalogue alone: a user file it cannot read is not the query's fault
            search.search_series()
        except Exception as exc:  # noqa: BLE001 -- its text may quote the file
            log.warning("macro: catalogue not read (%s)", type(exc).__name__)
            raise tool_error(BACKEND_UNAVAILABLE, "this server's series catalogue cannot be read: check the file "
                                                  "MACRO_DATA_USER_CATALOG names") from None
        try:
            known = {h.series_id: h for h in search.search_series(query)}
        except ValueError as exc:  # macro-data's own words, about the caller's query only
            raise tool_error(INVALID_ARGUMENT, str(exc)) from None
        held, failed = {}, None
        if store is not None and settings.macro_source != LIVE:
            try:
                held = {h.series_id: h for h in await from_store(go)}
            except Exception as exc:  # noqa: BLE001 -- the packaged catalogue still answers
                log.warning("macro: store catalogue not read (%s)", type(exc).__name__)
                failed = error_code(exc, BACKEND_UNAVAILABLE)
        hits = [*known.values(), *(h for i, h in held.items() if i not in known)]
        rows = [{**_describe(h), "release_id": h.release_id, "surprise_methods": list(h.surprise_methods),
                 "source_codes": list(h.source_codes), "pit_tier": h.pit_tier,
                 "live": h.live, "in_store": h.series_id in held}
                for h in hits]
        result = {"source": "macro-data catalogue", "returned": len(rows), "series": rows}
        if failed:
            result["store_error"] = failed
        return cap_result(result, settings, hint="use a narrower query")

    @mk.tool(name="series", auth=auth, annotations=READS)
    async def macro_series(
        series_id: Annotated[str, Field(description=SERIES_HELP, max_length=64)],
        start: Annotated[str | None, Field(description=START_HELP, max_length=10)] = None,
        end: Annotated[str | None, Field(description=END_HELP, max_length=10)] = None,
        as_of: Annotated[AsOf, Field(description=AS_OF_DESCRIPTION)] = None,
        view: Annotated[Literal["asof", "first_release"], Field(
            description="asof: the latest value known; first_release: the first one published")] = "asof",
        allow_tier_c: Annotated[bool, Field(
            description="Also give today's values where history was not captured: not point in time")] = False,
        mode: Annotated[Literal["auto", "store", "live"] | None, Field(description=MODE_HELP)] = None,
    ) -> dict:
        """Values of one macro series, each with the time it became public. `as_of` gives the figures as they were
        known then, before later revisions. Say what `findings` reports (values withheld, corrected dates, sources
        that disagree). A live read takes 10 to 90 seconds."""
        first, last = _range(start, end)
        if allow_tier_c and view == "first_release":
            raise tool_error(INVALID_ARGUMENT, "allow_tier_c has no meaning with view first_release")
        when, pinned = instant(as_of)
        how = pick_mode(mode)

        def stored(s, about):
            if view == "asof":
                table = read.series_asof(s, about.series_id, when, allow_tier_c=allow_tier_c)
            else:
                table = read.first_release(s, about.series_id, as_of=when)
            return table.to_pylist(), read.holds(s, about.series_id, view)

        got, origin, reason = await routed(how, pinned, series_id, stored, partial(
            live.live_series, series_id, view=view, as_of=when if pinned else None, allow_tier_c=allow_tier_c,
            transport=transport))
        kept, earlier = window(got.rows, "period_start", first, last)
        result = {**head(got, kept, "period_start", "period", origin, reason, when, pinned),
                  "view": view, "returned": len(kept), "earlier_periods": earlier}
        result["notes"].append(KIND_NOTE)
        if any(r["pit_tier"] == "C" for r in kept):
            result["notes"].append(TIER_C_NOTE)
        if any(r["initial_backfill"] for r in kept):
            result["notes"].append(BACKFILL_NOTE)
        if pinned and not got.rows:
            result["notes"].append(EMPTY_NOTE)
        result["rows"] = [{
            "period": r["period"], "value": r["value"], "known_at": r["known_at"],
            "known_at_kind": read.known_at_kind_effective(r["known_at_basis"]), "pit_tier": r["pit_tier"],
            "source_code": r["source_code"],
            **({"initial_backfill": True} if r["initial_backfill"] else {}),
            **({"date_correction_id": r["date_correction_id"]} if r["date_correction_id"] else {}),
        } for r in kept]
        return cap_result(result, settings, hint=HINT)

    @mk.tool(name="calendar", auth=auth, annotations=READS)
    async def macro_calendar(
        start: Annotated[str, Field(description="First day, ISO date YYYY-MM-DD", max_length=10)],
        end: Annotated[str, Field(description="Last day (inclusive), ISO date YYYY-MM-DD", max_length=10)],
        release_id: Annotated[str | None, Field(
            description="One release only (bls.cpi, bea.gdp...: release_id in macro_catalog)", max_length=64)] = None,
        as_of: Annotated[AsOf, Field(description=AS_OF_DESCRIPTION)] = None,
        mode: Annotated[Literal["auto", "store", "live"] | None, Field(
            description="auto: the official calendars now, or the store with a past as_of; store; live")] = None,
    ) -> dict:
        """Official release dates (US CPI, jobs, GDP, personal income; euro-area inflation, GDP, unemployment,
        industry, retail) between two days. Covers only `releases_covered`; `missing` names a calendar that could
        not be read: never say that nothing else comes out."""
        first, last = _range(start, end)
        when, pinned = instant(as_of)
        how = pick_mode(mode)
        if how == LIVE and pinned:
            raise tool_error(MACRO_LIVE_UNSUPPORTED, "a live calendar says what is planned today, not what was "
                                                     "planned at as_of: use mode store, or omit as_of")
        if how == "auto":
            if pinned and store is None:
                raise tool_error(MACRO_LIVE_UNSUPPORTED, "what was planned at a past as_of is read from a store, and "
                                                         "this server has none: omit as_of for today's calendar")
            how = STORE if pinned else LIVE
        notes = [CALENDAR_NOTE]
        if how == STORE:
            def go(s):
                return (read.releases(s, first, last, release_id=release_id, as_of=when).to_pylist(),
                        read.calendar_coverage(s, as_of=when).to_pylist())
            try:
                rows, coverage = await from_store(go)
            except Exception as exc:
                if error_code(exc, "") == TIMEOUT:
                    raise
                log.warning("macro: store calendar not read (%s)", type(exc).__name__)
                raise tool_error(BACKEND_UNAVAILABLE, "the macro data store cannot be read right now; try again "
                                                      "later") from None
            missing = {}
            notes.append(MOVED_NOTE)
        else:
            got = await from_live(partial(live.live_calendar, first, last, release_id=release_id,
                                          transport=transport))
            rows, coverage, missing = got.table.to_pylist(), got.coverage.to_pylist(), got.missing
            if not coverage and (release_id is None or _calendar_of(release_id) not in missing):
                raise tool_error(BACKEND_UNAVAILABLE, "none of the official calendars can be read right now; try "
                                                      "again later")
            if missing.get("bls_calendar") == "no_contact":
                notes.append("the US jobs and CPI calendar (BLS) needs MACRO_DATA_CONTACT_EMAIL in this server's "
                             "environment")
        covered = sorted({i for c in coverage for i in c["release_ids"]})
        if release_id is not None and release_id not in covered:
            raise _not_covered(release_id, covered, missing)
        if len(rows) > settings.macro_max_rows:
            raise tool_error(RESULT_TOO_LARGE, f"{len(rows)} rows (cap {settings.macro_max_rows}); {HINT}")
        return cap_result({
            "start": first, "end": last, "source": how, "as_of": when.isoformat(),
            "as_known": when.isoformat() if pinned else NOW, "returned": len(rows),
            "releases_covered": covered,
            "calendars": [{k: c[k] for k in ("source_code", "first_day", "last_day", "captured_at")}
                          for c in coverage],
            "missing": missing, "notes": notes,
            "events": [{"day": r["valid_date"], **{k: r[k] for k in _EVENT_KEYS},
                        "reference_period": None if r["reference_period"] == "unstated" else r["reference_period"]}
                       for r in rows],
        }, settings, hint=HINT)

    @mk.tool(name="surprises", auth=auth, annotations=READS)
    async def macro_surprises(
        series_id: Annotated[str, Field(description=SERIES_HELP, max_length=64)],
        start: Annotated[str | None, Field(description=START_HELP, max_length=10)] = None,
        end: Annotated[str | None, Field(description=END_HELP, max_length=10)] = None,
        method: Annotated[Literal["naive", "nowcast", "survey"], Field(description=(
            "What was expected: naive, a forecast from the series' own past; nowcast and survey, from the store "
            "only (surprise_methods in macro_catalog)"))] = "naive",
        as_of: Annotated[AsOf, Field(description=AS_OF_DESCRIPTION)] = None,
        mode: Annotated[Literal["auto", "store", "live"] | None, Field(description=MODE_HELP)] = None,
    ) -> dict:
        """Whether a release came out above or below what was expected: the first published figure, the
        expectation known just before it, and the difference. Say what the expectation is (`notes`): it is not the
        market consensus. `actual` is measured as `measured_as` says (often a change), not the level."""
        first, last = _range(start, end)
        when, pinned = instant(as_of)
        how = pick_mode(mode)

        def stored(s, about):
            if method not in about.surprise_methods:
                return None, True  # handed back: an error raised here would read as a store failure
            rows = read.surprises(s, series_id=about.series_id, method=method, as_of=when,
                                  latest_method_version=True).to_pylist()
            return rows, read.holds(s, about.series_id, "surprises", method=method)

        def fetched():
            if method != "naive":
                raise live.LiveUnsupported(f"the {method} expectation is read through a store only")
            return live.live_surprises(series_id, as_of=when if pinned else None, transport=transport)

        got, origin, reason = await routed(how, pinned, series_id, stored, fetched)
        if got.rows is None:
            offered = ", ".join(got.about.surprise_methods) or "none"
            raise tool_error(MACRO_NO_SURPRISE, f"{got.about.series_id} has no {method} surprise (it has: "
                                                f"{offered})")
        kept, earlier = window(got.rows, "valid_date", first, last)
        result = {**head(got, kept, "valid_date", "reference_period", origin, reason, when, pinned),
                  "method": method, "measured_as": got.about.headline_transform or "level", "returned": len(kept),
                  "earlier_periods": earlier}
        result["notes"].append(f"expected: {SURPRISE_METHOD_NOTES[method]}")
        result["rows"] = [{"period": r["reference_period"], **{k: r[k] for k in _SURPRISE_KEYS}} for r in kept]
        return cap_result(result, settings, hint=HINT)

    return mk
