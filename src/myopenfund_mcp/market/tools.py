"""The `market` toolset: `market_prices`, daily prices (raw or total return) through market-data's Python API
(`market_data.api.prices`, the one code path of the tool and a notebook: market-data spec §10). Nothing is
computed here.

Where a call reads (`mode`, default MOF_MARKET_SOURCE), per input, as the companies tools route (MCP
chantier 3 Q9):

- ``store``: the store only (market-data's ``server`` profile on the store of MOF_COMPANIES_CATALOG);
  never a live fetch.
- ``live``: a live fetch only (market-data's ``none`` profile: in memory, nothing stored); never the store.
- ``auto``: the store when it is configured and holds the input over the range (at least one row), else a
  live fetch, with a ``reason``: ``no_store``, ``not_in_store`` (nothing in the store names it),
  ``store_no_data`` (no row in the range) or ``store_unavailable`` (the store failed or ran out of time).

One owner per install: every row of the store is served, whatever its source (the user's own file sources
included); the store's ``sources`` dataset describes each source's licence and never gates. The store is
read in one market-data call for all the inputs (and one more, raw, for a total return: it gives each
session's provider). When several sources price one session, market-data's ``effective_precedence`` picks:
the codes of MOF_MARKET_PRECEDENCE first (passed as configured), then the file sources, then the adapters
of MOF_MARKET_ADAPTERS, then the rest; ``source`` reads one source only. A ``source`` or a
MOF_MARKET_PRECEDENCE code the store neither declares nor holds is ``[unknown_source]``, and two file
sources on one instrument that MOF_MARKET_PRECEDENCE leaves unordered are ``[ambiguous_source]``: refused
in ``auto`` too (the configuration or the argument is the caller's to fix; no fallback to a live fetch).

A live fetch never reads the store. An input only the store resolves by its form (a ``mof:`` instrument
id, a ``source:symbol`` string, a CIK) is refused with ``[market_unknown_instrument]`` before any provider
request; any other name goes to the provider as typed.

Every row carries ``source`` (store or live), ``reason`` when ``auto`` went live, and ``source_code`` (the
provider of that price). Stored rows carry ``instrument_id`` only, never a label, an opaque series token
or a source symbol (spec §9.3); live rows also carry ``input`` (the caller's own words). The ``inputs``
list says where each input was read and its ``instrument_id``, the one its rows carry (rows join to inputs on
it; two inputs naming one instrument share it, its rows come once): for a stored input, market-data's own
resolution (the mapping as it stands now, as for the rows; null if it cannot be resolved again and tied
to its rows); for a live one, the id of its fetched series (``live:<source>:<symbol>``, market-data's
in-memory identity, not a store id).

Point in time (``as_of``, omitted = now; a future one reads as now): the store is read as known then
(market-data's ``as_of``: prices, corrections and corporate actions known by that instant), while market-data
reads the instrument mapping, and the order of the sources neither ``source`` nor MOF_MARKET_PRECEDENCE fixes,
as they stand now. A live source serves what it knows today (its corrections and corporate actions included):
a live fetch is never given a past ``as_of`` (it would only drop the in-memory rows), and its inputs are marked
``as_known: now``. With an explicit ``as_of``, ``auto`` never trades the store for a live fetch (an input the
store cannot answer as of then is refused, as in ``store``; a store failure too): it fetches live only when no
store is configured. With an explicit ``as_of``, a session after its date was not known then: ``end`` after it
is refused, in every mode; a live fetch also refuses an ``end`` on that date (a live row does not say when its
close became known). The result echoes the instant used (``as_of``), says per input how its rows are known
(``as_known``: the as_of instant, or ``now``), and adds a ``note`` when an explicit ``as_of`` meets what is
read as of now.

A live fetch reads its key from this process's environment (TIINGO_API_KEY, MASSIVE_API_KEY): a key is
never a tool argument and never echoed.

Bounds: at most MOF_MARKET_MAX_INSTRUMENTS inputs and MOF_MARKET_MAX_ROWS rows per call, and the server's
result cap; larger requests are refused, never cut. Store reads run in a worker thread within
MOF_COMPANIES_QUERY_TIMEOUT_S, live fetches within MOF_MARKET_LIVE_TIMEOUT_S. At most
MOF_MARKET_LIVE_CONCURRENCY live fetches run at once (they spend the key's quota): one more is answered
``[market_busy]`` at once, never queued. A live fetch never sleeps beyond its time budget: a wait the
adapter asks for (Tiingo's hourly budget, Massive's 5 requests a minute, a ``Retry-After``) that would end
after it is ``[limit_exceeded]`` with the wait, at once. A fetch past its time budget all the same (a slow
answer) is abandoned, not stopped (a worker thread cannot be): it may still finish and spend its quota, and
it keeps its slot until it ends.

A live Massive fetch that reaches the sessions from 2026-12-07 on is refused with ``[invalid_argument]`` before
any request while the installed market-data is older than 0.3.0: Massive has stamped the bars of those sessions
on the evening before since then, and an older market-data dates them by that evening, so each session carries
the close of the next one (`_massive_misdates`). Stored rows are read as they are.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from functools import partial
from typing import Annotated, Literal

import anyio
import market_data
from fastmcp import FastMCP
from market_data import api
from market_data.adapters import massive, tiingo
from open_data_store.contracts.standard.market import INSTRUMENT_IDENTIFIERS
from pydantic import Field

from ..asof import AS_OF_DESCRIPTION, AsOf, parse_as_of
from ..auth import tier_check
from ..config import Settings
from ..errors import (
    AMBIGUOUS_SOURCE,
    BACKEND_UNAVAILABLE,
    INVALID_ARGUMENT,
    LIMIT_EXCEEDED,
    MARKET_AMBIGUOUS_INSTRUMENT,
    MARKET_BUSY,
    MARKET_KEY_MISSING,
    MARKET_NO_DATA,
    MARKET_UNKNOWN_INSTRUMENT,
    RESULT_TOO_LARGE,
    TIMEOUT,
    TOO_MANY_INSTRUMENTS,
    UNKNOWN_SOURCE,
    tool_error,
)
from ..inputs import MAX_INSTRUMENTS
from ..paging import cap_result

log = logging.getLogger("myopenfund_mcp.market")

STORE, LIVE = "store", "live"
NO_STORE, NOT_IN_STORE, STORE_NO_DATA = "no_store", "not_in_store", "store_no_data"
STORE_UNAVAILABLE = "store_unavailable"
#: the environment variable holding each live source's key (market-data's adapters)
KEY_ENVS = {tiingo.SOURCE_CODE: tiingo.API_KEY_ENV, massive.SOURCE_CODE: massive.API_KEY_ENV}
_KEY_ERRORS = (tiingo.TiingoKeyError, massive.MassiveKeyError)
_QUOTA_ERRORS = (tiingo.TiingoQuotaError,)
#: the first session whose daily bar Massive stamps on the evening before (21:00 New York time, 23/5 trading),
#: and the market-data release that dates such a bar right: before it, one session early
MASSIVE_NEW_STAMPS = dt.date(2026, 12, 7)
MASSIVE_DATES_FIXED_IN = (0, 3, 0)
MAX_INSTRUMENT_CHARS = 64
_SOURCE_CODE = re.compile(r"[a-z][a-z0-9_]{0,62}")  # open-data-store's source-code rule
_CIK = re.compile(r"[0-9]+")
#: the adapters' own text when a retry would wait longer than ``max_wait_s`` (numbers only)
_ADAPTER_WAIT = re.compile(r"asked to wait ([0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?) s, beyond max_wait_s")
_LISTED = 20  # inputs quoted in a message
ANNOTATIONS = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}
SIZE_HINT = "narrow the date range or ask for fewer instruments"
BACKEND_MESSAGE = "the market data store cannot be read right now; try again later"
LIVE_MESSAGE = "the live market data source cannot be read right now; try again later"
INSTRUMENTS_DESCRIPTION = ("Tickers (store and live), plain or qualified by their exchange (\"SAP GY\"); ISINs, "
                           "FIGIs, CIKs and mof: instrument ids resolve through the store only. A ticker names who "
                           "held it over the requested range (a delisted company included). On "
                           "[market_ambiguous_instrument] ask the user which listed candidate they mean, never "
                           "pick one. At most the server maximum per call, each at most "
                           f"{MAX_INSTRUMENT_CHARS} characters")
#: the candidates an ambiguous input lists in the error text, at most this many characters
MAX_AMBIGUITY_CHARS = 4000
MODE_DESCRIPTION = ("auto: the store when it holds the instrument over the range, else a live fetch; store: never "
                    "live; live: never the store. Omitted = the server's MOF_MARKET_SOURCE")
SOURCE_DESCRIPTION = ("A source code to read from alone (e.g. tiingo, massive, or one of your own file sources: "
                      "datasets_read_asof on `sources` lists them); live fetches take tiingo (default) or massive. "
                      "Omitted = every source, in the server's precedence")

AS_OF_HELP = AS_OF_DESCRIPTION + ("; stored prices and corporate actions as known then (auto then never fetches "
                                  "live); live rows are as known now; end must not be after it")
#: why auto with an explicit as_of does not fetch live what the store cannot answer
PINNED_HINT = (" as known at as_of; with as_of, auto never falls back to a live fetch (a live source serves "
               "today's data): pass mode live to accept it")
#: the per-input ``as_known`` of rows read as they stand at call time (live, or no as_of given)
NOW = "now"

#: ``(source_code, budget) -> Adapter``: the live adapter of a fetch (tests inject one); ``budget`` is the
#: fetch's `_Budget` (its ``sleep`` and ``max_wait_s`` keep every wait inside the call's time budget)
AdapterFactory = Callable[[str, "_Budget"], object]


def _labels(instruments: list[str], settings: Settings) -> list[str]:
    labels = list(dict.fromkeys(i.strip() for i in instruments))
    if not labels or not all(labels):
        raise tool_error(INVALID_ARGUMENT, "pass at least one instrument; none may be blank")
    if len(labels) > settings.market_max_instruments:
        raise tool_error(TOO_MANY_INSTRUMENTS, f"{len(labels)} instruments; at most "
                                               f"{settings.market_max_instruments} per call")
    return labels


def _date(value: str, name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError:
        raise tool_error(INVALID_ARGUMENT, f"{name} must be an ISO date, YYYY-MM-DD") from None


def _listed(labels) -> list[str]:
    return list(labels)[:_LISTED]


async def _off_loop(fn, seconds: float):
    """`fn()` in a worker thread within `seconds` (`[timeout]` after it; the thread is abandoned)."""
    try:
        with anyio.fail_after(seconds):
            return await anyio.to_thread.run_sync(fn, abandon_on_cancel=True)
    except TimeoutError:
        raise tool_error(TIMEOUT, f"the market data did not come within {seconds} s; {SIZE_HINT}") from None


# --- the store (market-data's server profile) ---------------------------------------------------------
#: market-data's own input resolver and mapping read (private helpers of its server profile, unchanged from
#: 0.1.1 to 0.2.0; its API exports no resolver): the stored inputs' ``instrument_id`` in ``inputs``. Absent
#: or failing: that input's ``instrument_id`` is null, the call answers all the same.
_resolver = getattr(api, "_resolve_inputs", None)
_read_mapping = getattr(api, "_read", None)


def _resolve(s, labels: list[str], start: dt.date, end: dt.date) -> dict[str, str | None]:
    """input -> instrument_id as market-data's server profile resolves it: the mapping read as it stands now
    (a read failure is raised: the store call it runs in handles it as any other read), the requested range
    first (who held the label then), then today. An input the resolver refuses (unknown or ambiguous since the
    price read) is None and the others are retried without it; any other resolver failure: all None."""
    now = dt.datetime.now(dt.UTC)
    mapping = _read_mapping(s, INSTRUMENT_IDENTIFIERS, now)
    on = (end, start, now.date())
    out: dict[str, str | None] = dict.fromkeys(labels)
    rest = list(labels)
    for _ in labels:  # each retry drops at least one input
        try:
            out.update(_resolver(rest, mapping, on))
            break
        except Exception as exc:  # noqa: BLE001 -- an id is a convenience: never a new failure of the call
            refused = set(getattr(exc, "inputs", None) or ()) & set(rest)
            log.warning("market: instrument_id not resolved for %d input(s) (%s)",
                        len(refused) or len(rest), type(exc).__name__)
            rest = [label for label in rest if label not in refused]
            if not refused or not rest:
                break
    return out


def _input_ids(s, labels: list[str], start: dt.date, end: dt.date, table, *,
               rows_for_each: bool) -> dict[str, str | None]:
    """input -> the instrument_id its stored rows carry (``table``: the rows market-data returned for
    ``labels``). One input and one instrument in the rows: that instrument, no second read. Else the inputs are
    resolved again as market-data did (`_resolve`) and checked against the rows: more row instruments that no
    resolved input names than inputs left unresolved means the mapping changed between the two reads (every id
    None); an input whose instrument has no row while each input must have one (``rows_for_each``: auto, or
    ``source``) is None. Raises only a failure of the mapping read (`_store_answers` turns it into null ids)."""
    if not labels:
        return {}
    in_rows = set(table["instrument_id"].to_pylist()) if table is not None else set()
    if len(labels) == 1 and len(in_rows) == 1:
        return {labels[0]: next(iter(in_rows))}
    if _resolver is None or _read_mapping is None:
        return dict.fromkeys(labels)
    ids = _resolve(s, labels, start, end)
    # each row instrument belongs to an input: one no resolved input names is an unresolved input's at most
    if len(in_rows - set(ids.values())) > sum(i is None for i in ids.values()):
        log.warning("market: the instrument mapping changed during the call; instrument_id left null")
        return dict.fromkeys(labels)
    if rows_for_each:
        ids = {label: (i if i in in_rows else None) for label, i in ids.items()}
    return ids


_KINDS = ((api.UnknownInstrumentError, "unknown"), (api.NoDataError, "no_data"))
_REASONS = {"unknown": NOT_IN_STORE, "no_data": STORE_NO_DATA, "unavailable": STORE_UNAVAILABLE}


def _store_answers(store, labels, start, end, source, adjust, precedence, how, as_of=None) -> dict:
    """One store call: ``{"table", "raw", "failed": {input: kind}, "ids": {input: instrument_id}, "refusal"}``
    (``ids``: the inputs answered by the store, `_input_ids`, in the same store call).

    All the inputs are read in one market-data call (one more, raw, for a total return: each session's
    provider). An error naming some inputs (unknown, no data from ``source``) sets them aside and the others
    are read again; an unknown source code, two unordered file sources, an ambiguous input or a conflict
    refuse the call (the caller's or the configuration's to fix, whatever the mode); a conflict names only the
    inputs whose own read hits it (each probed alone). In ``auto``, when fewer
    instruments come back than inputs remain (two inputs naming one instrument, or one without a row in the
    range), each remaining input is read alone to know which has no row: the server profile keys its rows
    by instrument_id only."""

    def go(s):
        kw = {"source": source, "profile": "server", "store": s, "precedence": precedence, "as_of": as_of}

        def clashing(inputs: list[str]) -> list[str]:
            """The inputs whose own read hits the conflict (each read alone): a clean one is never blamed."""
            out = []
            for label in inputs:
                try:
                    api.prices([label], start, end, adjust=adjust, **kw)
                except api.ApiError as exc:
                    if type(exc) is api.ApiError:  # the conflict itself, not an error of another kind
                        out.append(label)
            return out
        pending, failed = list(labels), {}
        table = raw = None
        while pending:
            try:
                table = api.prices(pending, start, end, adjust=adjust, **kw)
                raw = api.prices(pending, start, end, adjust="raw", **kw) if adjust == "total_return" else None
                break
            except api.AmbiguousInstrumentError as exc:  # handed back: a ValueError would read as a bad argument
                return {"refusal": ("ambiguous", list(exc.inputs), _candidates_text(exc))}
            except api.UnknownSourceError as exc:
                return {"refusal": ("unknown_source", list(exc.codes))}
            except api.AmbiguousSourceError as exc:
                return {"refusal": ("ambiguous_source", list(exc.codes))}
            except api.ApiError as exc:
                kind = next((name for cls, name in _KINDS if isinstance(exc, cls)), None)
                if kind is None:  # several sources, or series, disagree on one session
                    return {"refusal": ("conflict", clashing(pending) or pending)}
                named = set(getattr(exc, "inputs", ()) or ())
                hit = [label for label in pending if label in named] or pending
                failed.update(dict.fromkeys(hit, kind))
                pending = [label for label in pending if label not in hit]
        if table is not None and how != STORE:
            ids = (raw if raw is not None else table)["instrument_id"].to_pylist()
            if len(set(ids)) < len(pending):
                for label in pending:
                    one = api.prices([label], start, end, adjust="raw", **kw)
                    if not one.num_rows:
                        failed[label] = "no_data"
        answers = done["answers"] = {"table": table, "raw": raw, "failed": failed, "refusal": None,
                                     "ids": dict.fromkeys(label for label in labels if label not in failed)}
        if table is not None:  # a failed mapping read is raised, so the store handles it as any other read
            answers["ids"] = _input_ids(s, list(answers["ids"]), start, end, raw if raw is not None else table,
                                        rows_for_each=how != STORE or source is not None)
        return answers

    done: dict = {}
    try:
        return store.call(go)
    except Exception as exc:
        if "answers" not in done:  # the prices read failed: as before
            raise
        log.warning("market: instrument mapping read failed (%s)", type(exc).__name__)
        return done["answers"]  # the prices as read, their inputs' ids null


def _store_rows(table, raw) -> list[dict]:
    if table is None:
        return []
    rows = table.to_pylist()
    if raw is not None:  # total return: the provider of each session's price
        provider = {(r["instrument_id"], r["session_date"]): r["source_code"] for r in raw.to_pylist()}
        for r in rows:
            r["source_code"] = provider.get((r["instrument_id"], r["session_date"]))
    return [{**r, "source": STORE} for r in rows]


def _candidates_text(exc) -> str:
    """Each ambiguous input's candidates, one line each (market-data's own wording), bounded."""
    candidates = getattr(exc, "candidates", None) or {}
    lines = [f"{label}: {c.describe()}" for label in exc.inputs for c in candidates.get(label, ())]
    text = "\n".join(lines)
    return text if len(text) <= MAX_AMBIGUITY_CHARS else text[:MAX_AMBIGUITY_CHARS].rsplit("\n", 1)[0] + "\n..."


def _store_refusal(kind: str, labels: list[str], source: str | None, detail: str = "", *, suffix: str = ""):
    """The error of a store-mode (or no-live-fallback) call for `labels` that the store cannot answer
    (``suffix``: appended to the unknown and no-data answers)."""
    if kind in ("unknown", NOT_IN_STORE):
        return tool_error(MARKET_UNKNOWN_INSTRUMENT,
                          f"{len(labels)} instrument(s) nothing in the store names: {_listed(labels)}{suffix}")
    if kind in ("no_data", STORE_NO_DATA):
        return tool_error(MARKET_NO_DATA, f"no stored price for {_listed(labels)} in the range"
                                          + (f" from {source}" if source else "") + suffix)
    if kind == "unknown_source":  # `labels`: the codes
        where = "source" if source else "MOF_MARKET_PRECEDENCE"
        return tool_error(UNKNOWN_SOURCE, f"{_listed(labels)} ({where}): no such source in this store (neither "
                                          "declared nor holding a series of the requested instruments); "
                                          "datasets_read_asof on `sources` lists the declared ones")
    if kind == "ambiguous_source":  # `labels`: the codes
        return tool_error(AMBIGUOUS_SOURCE, f"file sources {_listed(labels)} both hold series of a requested "
                                            "instrument: order them in MOF_MARKET_PRECEDENCE, or pass source to "
                                            "read one")
    if kind == "ambiguous":
        listed = f":\n{detail}\n" if detail else ": "
        return tool_error(MARKET_AMBIGUOUS_INSTRUMENT, f"{_listed(labels)} name several instruments{listed}ask the "
                                                       "user which one they mean (never pick one), then pass its "
                                                       "qualified ticker (\"ABC LN\"), ISIN, FIGI or instrument id")
    if kind == "conflict":  # the server's own words: the caller's inputs only, and the argument it has
        return tool_error(INVALID_ARGUMENT, f"several sources (or two series of one source) give {_listed(labels)} "
                                            "different prices on one session: pass source to read one source")
    return tool_error(BACKEND_UNAVAILABLE, BACKEND_MESSAGE)  # store_unavailable


def _route(answers: dict, labels: list[str], how: str, source: str | None, *, pinned: bool = False):
    """``(routes, store_rows)``: each input the store cannot answer goes live in ``auto`` (with its reason)
    or fails the call in ``store``, and in ``auto`` with an explicit as_of (``pinned``: a live source has no
    past vintage, so the store's answer stands)."""
    if answers.get("refusal"):
        kind, hit, *detail = answers["refusal"]
        raise _store_refusal(kind, hit, source, *detail)
    routes = {label: _REASONS[answers["failed"][label]] for label in labels if label in answers["failed"]}
    if (how == STORE or pinned) and routes:
        reason = next(iter(routes.values()))
        raise _store_refusal(reason, [k for k, v in routes.items() if v == reason], source,
                             suffix=PINNED_HINT if pinned and how != STORE else "")
    return routes, _store_rows(answers["table"], answers["raw"])


# --- live (market-data's none profile) ----------------------------------------------------------------
class _OverBudget(Exception):
    """A wait the adapter asked for would end after the call's time budget (`_Budget.sleep`)."""


class _Budget:
    """The time budget of one live fetch (MOF_MARKET_LIVE_TIMEOUT_S from the call's start). Its ``sleep`` is
    the adapter's: a wait that fits is slept, a longer one is refused at once (recorded in ``over``, then
    ``_OverBudget``, which the adapter wraps in its own error). ``max_wait_s``: the adapter's cap on a retry
    wait, the time left (at most the adapter's own default)."""

    def __init__(self, seconds: float, *, default_max_wait_s: float):
        self.seconds = seconds
        self._deadline = time.monotonic() + seconds
        self._default = default_max_wait_s
        self.over: float | None = None

    def left(self) -> float:
        return self._deadline - time.monotonic()

    @property
    def max_wait_s(self) -> float:
        return max(min(self.left(), self._default), 0.001)

    def sleep(self, seconds: float) -> None:
        if seconds > self.left():
            self.over = seconds
            raise _OverBudget
        time.sleep(seconds)


def _live_adapter(code: str, budget: _Budget):
    """The live adapter of ``code`` keyed from this process's environment (the caller's own key over stdio),
    its waits bounded by ``budget``."""
    if not os.environ.get(KEY_ENVS[code], "").strip():
        raise api.MissingKeyError(f"no {code} key")  # the message is not forwarded (`_live_error`)
    cls = tiingo.TiingoAdapter if code == tiingo.SOURCE_CODE else massive.MassiveAdapter
    return cls.from_env(sleep=budget.sleep, max_wait_s=budget.max_wait_s)


class _OutsidePlan(Exception):
    def __init__(self, days: int, oldest: dt.date):
        super().__init__(days, oldest)
        self.days, self.oldest = days, oldest


def _massive_misdates(end: dt.date) -> bool:
    """Whether the installed market-data would date live Massive bars of a range up to ``end`` one session early
    (a version that cannot be read counts as one that does)."""
    release = re.match(r"(\d+)\.(\d+)\.(\d+)", market_data.__version__)
    fixed = release is not None and tuple(map(int, release.groups())) >= MASSIVE_DATES_FIXED_IN
    return end >= MASSIVE_NEW_STAMPS and not fixed


def _fetch_live(labels, start, end, code, adjust, factory: AdapterFactory, budget: _Budget):
    adapter = factory(code, budget)
    try:
        days = getattr(adapter, "max_history_days", None)  # Massive's plan window: refused before any request
        if isinstance(days, int) and not isinstance(days, bool):
            oldest = dt.datetime.now(dt.UTC).date() - dt.timedelta(days=days)
            if start < oldest:
                raise _OutsidePlan(days, oldest)
        return api.prices(labels, start, end, source=code, adjust=adjust, profile="none", adapter=adapter)
    finally:
        if hasattr(adapter, "close"):
            adapter.close()


class _LiveSlots:
    """MOF_MARKET_LIVE_CONCURRENCY slots for live fetches. A slot is taken before the worker thread is asked
    and released when the fetch itself ends, so an abandoned (timed-out) fetch keeps it: no new fetch runs
    beside one still spending the key. A fetch cancelled before its thread started never runs."""

    def __init__(self, n: int):
        self._slots = threading.BoundedSemaphore(n)

    def take(self) -> bool:
        return self._slots.acquire(blocking=False)

    async def run(self, fn, seconds: float):
        """``fn()`` off the event loop within ``seconds``, in a slot taken by :meth:`take`."""
        lock, state = threading.Lock(), {"started": False, "skipped": False}

        def guarded():
            with lock:
                if state["skipped"]:
                    return None
                state["started"] = True
            try:
                return fn()
            finally:
                self._slots.release()

        try:
            return await _off_loop(guarded, seconds)
        finally:
            with lock:
                if not state["started"]:  # cancelled before its thread ran: it never will
                    state["skipped"] = True
                    self._slots.release()


def _wait_error(code: str, seconds: float, budget: _Budget):
    return tool_error(LIMIT_EXCEEDED, f"{code} asks to wait about {round(seconds)} s before its next request "
                                      f"(its request budget), beyond this call's {budget.seconds:g} s "
                                      "(MOF_MARKET_LIVE_TIMEOUT_S): try again later, or ask for fewer "
                                      "instruments")


def _live_error(exc: BaseException, code: str, budget: _Budget):
    env = KEY_ENVS.get(code, "the source's key variable")
    if budget.over is not None:  # a wait refused by `_Budget.sleep`, whatever the adapter wrapped it in
        return _wait_error(code, budget.over, budget)
    if isinstance(exc, _OutsidePlan):
        return tool_error(INVALID_ARGUMENT, f"{code}'s plan serves the last {exc.days} days only (from "
                                            f"{exc.oldest.isoformat()}): start on or after it, or use source "
                                            "tiingo (the deep free history)")
    if isinstance(exc, api.MissingKeyError):
        return tool_error(MARKET_KEY_MISSING, f"no {code} API key in this server's environment: set {env} "
                                              "(your own key; it is never a tool argument)")
    if isinstance(exc, massive.MassiveKeyError) and str(exc).startswith("Massive answered HTTP 403"):
        return tool_error(LIMIT_EXCEEDED, f"{code} refused the request (HTTP 403): it is outside the plan of "
                                          f"this server's key (its history window, or a session not published "
                                          f"yet); a refused key is HTTP 401 (check {env})")
    if isinstance(exc, _KEY_ERRORS):
        return tool_error(MARKET_KEY_MISSING, f"{code} refused the API key in {env}: check it")
    if isinstance(exc, api.UnknownInstrumentError):
        return tool_error(MARKET_UNKNOWN_INSTRUMENT, f"{code} knows no such symbol: {_listed(exc.inputs)}")
    if isinstance(exc, api.NoDataError):
        return tool_error(MARKET_NO_DATA, str(exc))  # names the caller's inputs and the range only
    if isinstance(exc, api.AmbiguousInstrumentError):
        return tool_error(MARKET_AMBIGUOUS_INSTRUMENT, str(exc))
    if isinstance(exc, _QUOTA_ERRORS):
        return tool_error(LIMIT_EXCEEDED, f"the request cap of this server's {code} key is reached; try later")
    wait = _ADAPTER_WAIT.search(str(exc)) if isinstance(exc, (tiingo.TiingoError, massive.MassiveError)) else None
    if wait is not None:  # a Retry-After beyond the time left (the adapter's max_wait_s)
        return _wait_error(code, float(wait.group(1)), budget)
    log.warning("market: live fetch failed (%s)", type(exc).__name__)  # the class only
    return tool_error(BACKEND_UNAVAILABLE, LIVE_MESSAGE)


def _live_rows(table, code: str) -> list[dict]:
    return [{**r, "source_code": r.get("source_code", code), "source": LIVE} for r in table.to_pylist()]


def _store_only(labels: list[str]) -> list[str]:
    """Inputs only the store resolves, by their form: an instrument id (``mof:``) or a ``source:symbol``."""
    return [label for label in labels if ":" in label]


def build_market_toolset(store, settings: Settings, *, auth_enabled: bool,
                         adapter_factory: AdapterFactory | None = None) -> FastMCP:
    """``store``: the CompaniesStore (its open-data-store holds the market datasets) or None.
    ``adapter_factory``: tests only. Reads no source registry: source codes are checked per call, against
    the store's declarations (market-data)."""
    factory = adapter_factory or _live_adapter
    slots = _LiveSlots(settings.market_live_concurrency)
    mk = FastMCP("market", mask_error_details=True)
    read = tier_check("read", auth_enabled=auth_enabled)

    @mk.tool(name="prices", auth=read, annotations=ANNOTATIONS)
    async def market_prices(
        instruments: Annotated[list[Annotated[str, Field(max_length=MAX_INSTRUMENT_CHARS)]],
                               Field(description=INSTRUMENTS_DESCRIPTION, max_length=MAX_INSTRUMENTS)],
        start: Annotated[str, Field(description="First session, ISO date YYYY-MM-DD", max_length=10)],
        end: Annotated[str, Field(description="Last session (inclusive), ISO date YYYY-MM-DD", max_length=10)],
        source: Annotated[str | None, Field(description=SOURCE_DESCRIPTION, max_length=63)] = None,
        adjust: Annotated[Literal["raw", "total_return"], Field(
            description="raw: closes, volumes, currency; total_return: an index based 1.0 on the first "
                        "session of the range with a price (dividends reinvested, splits applied)")] = "raw",
        mode: Annotated[Literal["auto", "store", "live"] | None, Field(description=MODE_DESCRIPTION)] = None,
        as_of: Annotated[AsOf, Field(description=AS_OF_HELP)] = None,
    ) -> dict:
        """Daily prices of a few instruments over a date range, raw or as a total-return index, from the
        store or fetched live (see `mode`). Every row says where it comes from (`source`: store or live,
        `reason` when auto fetched live) and its provider (`source_code`). Stored rows are keyed by
        instrument_id only; live rows also carry the `input` they answer. `inputs` gives each input's
        `instrument_id` (join rows on it). `as_of` reads the store as known then; `inputs` says per input
        `as_known` (live: now). Refused, never cut, above the server's instrument, row and size caps."""
        labels = _labels(instruments, settings)
        first, last = _date(start, "start"), _date(end, "end")
        if first > last:
            raise tool_error(INVALID_ARGUMENT, "start is after end")
        when = min(parse_as_of(as_of), dt.datetime.now(dt.UTC))  # a later instant knows nothing more than now
        if as_of is not None and last > when.date():
            raise tool_error(INVALID_ARGUMENT, f"end {last.isoformat()} is after as_of ({when.isoformat()}): a "
                                               "later session was not known then; end on or before as_of's date")
        if source is not None and not _SOURCE_CODE.fullmatch(source):
            raise tool_error(INVALID_ARGUMENT, "source must be a source code: a-z 0-9 _, starting with a letter")
        how = mode or settings.market_source
        if how == STORE and store is None:
            raise tool_error(INVALID_ARGUMENT, "this server has no market store (MOF_COMPANIES_CATALOG unset): "
                                               "use mode auto or live")
        live_code = source or api.DEFAULT_LIVE_SOURCE
        live_possible = live_code in api.LIVE_SOURCES
        if how == LIVE and not live_possible:
            raise tool_error(INVALID_ARGUMENT, f"live fetches take source {' or '.join(api.LIVE_SOURCES)} "
                                               f"(default {api.DEFAULT_LIVE_SOURCE})")

        routes: dict[str, str | None] = {}  # input -> live reason (None: mode live); absent: the store
        rows: list[dict] = []
        ids: dict[str, str | None] = {}  # input -> the instrument_id its rows carry
        if how == LIVE:
            routes = dict.fromkeys(labels)
        elif store is None:
            routes = dict.fromkeys(labels, NO_STORE)
        else:
            order = None if source else (settings.market_precedence or None)
            fn = partial(_store_answers, store, labels, first, last, source, adjust, order, how, when)
            try:
                answers = await _off_loop(fn, settings.companies_query_timeout_s)
            except Exception as exc:  # noqa: BLE001 -- the store failed: its text is never forwarded
                log.warning("market: store read failed (%s)", type(exc).__name__)
                if how == STORE or as_of is not None:  # with as_of, auto never trades the store for today's data
                    raise (exc if _is_timeout(exc) else _store_refusal(STORE_UNAVAILABLE, labels, source)) from None
                answers = {"table": None, "raw": None, "failed": dict.fromkeys(labels, "unavailable"),
                           "ids": {}, "refusal": None}
            routes, rows = _route(answers, labels, how, source, pinned=as_of is not None)
            ids.update(answers.get("ids") or {})

        if routes:
            live_labels = list(routes)
            if not live_possible:  # auto with a provider no live source is: the store's answer stands
                reason = next(iter(routes.values()))
                if reason == NO_STORE:
                    raise tool_error(INVALID_ARGUMENT, f"this server has no market store, and live fetches take "
                                                       f"source {' or '.join(api.LIVE_SOURCES)}")
                raise _store_refusal(reason, [k for k, v in routes.items() if v == reason], source)
            ciks = [label for label in live_labels if _CIK.fullmatch(label)]
            if ciks:
                raise tool_error(MARKET_UNKNOWN_INSTRUMENT,
                                 f"{_listed(ciks)}: a CIK names an instrument through the store's identifiers "
                                 "only; live sources take tickers")
            if as_of is not None and last >= when.date():  # its close may come after the as_of instant
                raise tool_error(INVALID_ARGUMENT, f"{_listed(live_labels)} would be fetched live, which cannot "
                                                   f"tell whether the session of {last.isoformat()} was known at "
                                                   "as_of: end before as_of's date")
            only_store = _store_only(live_labels)
            if only_store:
                raise tool_error(MARKET_UNKNOWN_INSTRUMENT,
                                 f"{_listed(only_store)}: an instrument id or a source:symbol names an instrument "
                                 "through the store only; live sources take tickers")
            if live_code == massive.SOURCE_CODE and _massive_misdates(last):
                since, fixed_in = MASSIVE_NEW_STAMPS.isoformat(), ".".join(map(str, MASSIVE_DATES_FIXED_IN))
                raise tool_error(INVALID_ARGUMENT,
                                 f"live massive prices are refused from the session of {since} on: this server's "
                                 f"market-data {market_data.__version__} dates them one session early (fixed in "
                                 f"{fixed_in}). Use source tiingo, or end before {since}")
            budget = _Budget(settings.market_live_timeout_s,
                             default_max_wait_s=(tiingo if live_code == tiingo.SOURCE_CODE
                                                 else massive).DEFAULT_MAX_WAIT_S)
            fetch = partial(_fetch_live, live_labels, first, last, live_code, adjust, factory, budget)
            if not slots.take():
                raise tool_error(MARKET_BUSY, f"{settings.market_live_concurrency} live fetch(es) already running "
                                              "(MOF_MARKET_LIVE_CONCURRENCY, an abandoned one included until it "
                                              "ends); try again in a moment")
            try:
                table = await slots.run(fetch, settings.market_live_timeout_s)
            except Exception as exc:  # noqa: BLE001 -- mapped to a code; a fixed message for the unexpected
                raise (exc if _is_timeout(exc) else _live_error(exc, live_code, budget)) from None
            by_input: dict[str, list[dict]] = {}
            for row in _live_rows(table, live_code):
                by_input.setdefault(row["input"], []).append(row)
                ids[row["input"]] = row["instrument_id"]  # market-data's in-memory id of the fetched series
            for label in live_labels:
                reason = routes[label]
                rows += [{**r, **({"reason": reason} if reason else {})} for r in by_input.get(label, [])]

        if len(rows) > settings.market_max_rows:
            raise tool_error(RESULT_TOO_LARGE, f"{len(rows)} rows (cap {settings.market_max_rows}); {SIZE_HINT}")
        known = when.isoformat() if as_of is not None else NOW
        inputs = [{"input": label, "instrument_id": ids.get(label), "source": LIVE if label in routes else STORE,
                   **({"reason": routes[label]} if routes.get(label) else {}),
                   "as_known": NOW if label in routes else known} for label in labels]
        result = {"mode": how, "adjust": adjust, "start": first.isoformat(), "end": last.isoformat(),
                  "as_of": when.isoformat(), "returned": len(rows), "inputs": inputs, "rows": rows}
        if as_of is not None:
            note = _as_of_note(list(routes), stored=len(routes) < len(labels), source=source,
                               precedence=bool(settings.market_precedence), same_day=last == when.date())
            if note:
                result["note"] = note
        return cap_result(result, settings, hint=SIZE_HINT)

    return mk


def _as_of_note(live: list[str], *, stored: bool, source: str | None, precedence: bool, same_day: bool) -> str:
    """What an explicit as_of does not cover: live inputs (as known now), and what market-data reads as of now
    for a store read (the instrument mapping; the order of the sources a ``source`` or MOF_MARKET_PRECEDENCE
    does not fix: market-data ranks them from the declarations as they stand now)."""
    parts = []
    if live:
        parts.append(f"live rows ({', '.join(_listed(live))}) are as known now: the source's current data, with "
                     "today's corrections and corporate actions, whatever as_of")
    if stored:
        now_read = "the instrument mapping"
        if source is None:
            now_read += (" and the order of the sources outside MOF_MARKET_PRECEDENCE" if precedence
                         else " and the source order (MOF_MARKET_PRECEDENCE unset)")
        parts.append(f"stored rows are as known at as_of, but {now_read} are read as they stand now")
        if same_day:
            parts.append("a session on as_of's date is listed only if its close was known by as_of")
    return "; ".join(parts)


def _is_timeout(exc: BaseException) -> bool:
    return str(exc).startswith(f"[{TIMEOUT}]")
