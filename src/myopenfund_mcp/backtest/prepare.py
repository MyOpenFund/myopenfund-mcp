"""From what a client asks to a plan: check the draft, find the prices, freeze them, write the sheet, make the recap.

Nothing here runs a test or writes to the count of tries. quant-lab does the work: ``connect`` freezes prices,
``brief`` completes the draft and writes the recap.

**The server builds the sheet's data blocks itself.** quant-lab replaces ``${NAME}`` in a sheet's sources with a
variable of the environment, where the keys are: a draft that names a source, a path or a config is refused, so
no text of a client is ever read there.

**One idea keeps its prices.** A new version of an idea (same ``idea_id``) uses the prices frozen for it, so only
what the person changed is a new try. Prices are read again when asked (``refresh_data``), when the version needs
an instrument or years that were not read, and when the person's own file changed.

**An instrument whose prices stop early in the store is looked up live** before a test takes it for one that left the
market, however long the list. When it is not (no key, a refusal, the person's choice), a warning names it.

**A read may be long** (a free key gives 50 instruments an hour). It runs in a thread; the call waits for it
``PREPARE_WAIT_S`` seconds, then answers with an id to follow. What was read is kept in ``reads/<id>/``, so a read
that stopped goes on where it was."""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from fastmcp.exceptions import ToolError

from ..config import Settings
from ..errors import (
    BACKEND_UNAVAILABLE,
    BACKTEST_BUSY,
    INVALID_ARGUMENT,
    LIMIT_EXCEEDED,
    TOO_MANY_INSTRUMENTS,
    tool_error,
)
from .jobs import lock_held, read_json
from .plans import (
    READ_FILE,
    READ_ID,
    READ_LOCK,
    Plan,
    PlanStore,
    data_file,
    file_sha256,
    folder_lock,
    link_or_copy,
    make_dir,
    real_dir,
    unknown_plan,
    write_json,
)

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

log = logging.getLogger("myopenfund_mcp.backtest")

#: the first day asked when the person gives no start: the longest history there is (quant-lab's calendars start
#: in 1980)
EARLIEST = date(1980, 1, 3)
#: years of prices read before the start asked: more than the longest window of a formula (1,260 sessions), so a
#: signal is ready on the first day and a longer window needs no new read. Windows inside one another may need more:
#: then it is what the formula needs, with a margin
YEARS_BEFORE = 6
LOOKBACK_MARGIN = 1.1
#: instruments up to which the answer lists where each one comes from; above, counts and the rows with a problem
COVERAGE_ROWS = 30
#: earlier ideas on the same prices named when an idea is new
IDEAS_NAMED = 5
#: instruments whose prices stop early named in a warning or a question
STOPS_NAMED = 10
#: days a store's prices may start after they are needed, or end before today, and still do without a live read
STORE_EDGE_DAYS = 10
#: sessions without a price, while others have one, after which quant-lab takes an instrument for delisted (its default)
DELISTED_AFTER = 5
#: share of missing sessions above which quant-lab looks live for what a store holds
STORE_MISSING_SHARE = 0.02
#: seconds a call waits for the prices before it answers with an id to follow
PREPARE_WAIT_S = 20.0
#: reads from the provider going on at once: on this server, and for one HTTP client. A person's file and a read from
#: the store alone ask nothing of the provider and take no place
LIVE_READS, LIVE_READS_PER_CLIENT = 4, 1
#: preparations of one HTTP client at once, a read that goes on after its call included
PREPARES_PER_CLIENT = 2
#: seconds between two tries when the provider's limit is reached
LIMIT_RETRY_S = 600.0
#: characters of the person's draft, as JSON
DRAFT_MAX_CHARS = 20_000

IDEA_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}")
ASK_ID = re.compile(r"prep-[0-9a-f]{16}")
DATA, PARTS, CHARGED = "data", "parts", "charged.json"  # parts: where quant-lab saves each instrument
#: the two halves of a day's shelf: what was read from the store alone, and what was settled with the provider at hand
#: (the store may still have given the prices)
STORED, LOOKED = "stored", "looked"
#: variables of the server whose value never leaves it, whatever an error quotes; values shorter than this are left
SECRET_NAME = re.compile(r"KEY|TOKEN|PASSWORD|PASSWD|SECRET|CREDENTIAL", re.IGNORECASE)
SECRET_MIN_CHARS = 6
_CREDENTIALS = re.compile(r"(\w[\w+.-]*://)[^\s/@]*@")
#: what a store or a provider may be asked for: a ticker, plain (BRK-B) or with its exchange (SAP GY), an ISIN, a
#: FIGI, an id such as mof:... Checked before anything is sent
TICKER = re.compile(r"[A-Za-z0-9^][A-Za-z0-9 .:^=_-]{0,63}")
#: the blocks of a sheet that ``other_settings`` may hold (the others have an argument of their own)
OTHER_BLOCKS = ("evaluation", "hypothesis", "cash", "execution", "universe")
#: fields of a sheet that say where data are read
DATA_FIELDS = frozenset({"source", "sources", "config", "path", "members"})
#: what each argument is called in ``brief.decided``
ARGUMENTS = {"start": "period.start", "end": "period.end", "instruments": "universe.static.entities",
             "benchmark": "hypothesis.benchmark"}

WARN = "First say the `warnings` to the person: they change how the recap reads. Then: "
SHOW = ("Copy `recap` to the person, every line from the first to the question that ends it, and nothing after it: it says "
        "exactly what will run. Its line \"Ask for the details to see every setting.\" is written to the person: copy it too, and give "
        "`details` when they do ask. Then wait for their answer. Call backtest_run with this plan_id and confirmed=true only after they say yes to this recap. If they change "
        "anything, call backtest_prepare again with the same idea_id.")
#: why what stops early in the store was not looked up live, as the warning says it; and the store that was enough then
STORE_ONLY = "this server reads its store only"
NO_KEY = "this server has no key to read live prices"
KEY_REFUSED = "the provider refused this server's key"
USED_UP = "today's live reads are used up on this server"
CHOSEN = "the store's prices were chosen as they are"
ENOUGH = "not needed"
ASK = "Ask the person the `questions`, then call backtest_prepare again with the same idea_id. No plan is ready yet."
READING = ("The prices are being read. Tell the person how far it is, and call backtest_status with this plan_id "
           "later: it gives the recap once they are read. Nothing runs meanwhile.")


@dataclass(frozen=True)
class Request:
    """What a call of backtest_prepare asks, once checked. ``file``: the resolved path."""

    idea_id: str
    signal: dict[str, Any]
    portfolio: dict[str, Any] | None = None
    schedule: dict[str, Any] | None = None
    other: dict[str, Any] | None = None
    brief: dict[str, Any] | None = None
    instruments: tuple[str, ...] | None = None
    benchmark: str | None = None
    file: str | None = None
    columns: dict[str, str] | None = None
    currency: str | None = None
    trust_splits: bool = False
    start: str | None = None
    end: str | None = None
    period_by: tuple[str, str] = ("person", "person")
    costs_bp: float | None = None
    accept_slow: bool = False
    store_only: bool = False

    def read(self) -> tuple[str, ...] | None:
        """The names whose prices are needed: those of the test, and what it must beat. None: all those of the file."""
        if self.instruments is None or self.benchmark is None:
            return self.instruments
        return tuple(dict.fromkeys((*self.instruments, self.benchmark)))


@dataclass(frozen=True)
class Origin:
    """What a frozen folder was read from: whether a later version of the idea can use it again. ``since`` is the
    first day asked, ``until`` the day of the read. ``unlooked``: why the store's prices were not looked up live (a
    reason above), None when they were, or when no store was read."""

    instruments: tuple[str, ...] | None
    file_sha256: str | None
    options: str
    since: str
    until: str
    unlooked: str | None = None

    @classmethod
    def of(cls, body: Any) -> Origin:
        """The origin of a stored record; ValueError for anything else."""
        try:
            names = body["instruments"]
            made = cls(None if names is None else tuple(names), body["file_sha256"], body["options"], body["since"],
                       body["until"], body.get("unlooked"))
            date.fromisoformat(made.since), date.fromisoformat(made.until)
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"not an origin ({type(exc).__name__})") from None
        return made

    def what(self) -> list[Any]:
        """What is read, whatever the day and the order of the instruments."""
        names = None if self.instruments is None else sorted(self.instruments)
        return [names, self.file_sha256, self.options, self.since]


class _Ask(Exception):
    """A question only the person can settle, met while reading."""

    def __init__(self, question: str):
        super().__init__(question)
        self.question = question


class _Stopping(Exception):
    """The server is shutting down: the read stops between two instruments."""


@contextlib.contextmanager
def coded(root: Path) -> Iterator[None]:
    """quant-lab's errors as tool errors: its code, its message, and the fix of each problem. The server's own
    folder and its provider keys are cut out, whatever the text."""
    from quant_lab.errors import QuantLabError

    try:
        yield
    except QuantLabError as exc:
        text = exc.message
        fixes = [f"{p.path}: {p.fix}" for p in getattr(exc, "problems", ()) if getattr(p, "fix", None)]
        fixes += [exc.fix] if isinstance(getattr(exc, "fix", None), str) else []
        if fixes:
            text += ". To fix it: " + "; ".join(dict.fromkeys(fixes))
        raise tool_error(exc.code, _hidden(text.replace(str(root), "<folder>"))) from None


def _hidden(text: str) -> str:
    """``text`` without the server's secrets: the values of its variables that name one or that are an address with
    credentials, and the credentials of any other address."""
    for name, value in os.environ.items():
        value = value.strip()
        if len(value) >= SECRET_MIN_CHARS and (SECRET_NAME.search(name) or _CREDENTIALS.match(value)):
            text = text.replace(value, "<redacted>")
    return _CREDENTIALS.sub(r"\1<redacted>@", text)


def _asked(plan: Plan | None) -> dict[str, Any]:
    """What a stored plan was asked with; empty for a plan that does not say it."""
    asked = plan.details.get("asked") if plan is not None and isinstance(plan.details, Mapping) else None
    try:
        Origin.of(asked["origin"])
        names = asked["instruments"]
        return dict(asked) if names is None or all(isinstance(n, str) for n in names) else {}
    except (KeyError, TypeError, ValueError):
        return {}


def to_beat(benchmark: str | None, other: Mapping[str, Any] | None) -> tuple[str | None, dict[str, Any] | None]:
    """What the idea must beat, and the other blocks without it. It is an argument, and quant-lab's guide writes it in
    the block ``hypothesis``: both are taken, as a name alone or as ``{entity: name}``."""
    rest = dict(other or {})
    block = rest.get("hypothesis")
    if isinstance(block, Mapping) and block.get("benchmark") is not None:
        given = block["benchmark"]
        given = given.get("entity") if isinstance(given, Mapping) else given
        if not isinstance(given, str):
            raise tool_error(INVALID_ARGUMENT, "benchmark is one ticker, such as SPY")
        if benchmark is not None and benchmark.strip() != given.strip():
            raise tool_error(INVALID_ARGUMENT, "benchmark and other_settings.hypothesis.benchmark name two things to beat: give "
                                               "one, in benchmark")
        benchmark = given
        rest["hypothesis"] = {k: v for k, v in block.items() if k != "benchmark"}
    if benchmark is not None:
        benchmark = benchmark.strip()
        if not benchmark or not benchmark.isprintable():
            raise tool_error(INVALID_ARGUMENT, "benchmark is one ticker, such as SPY")
    return benchmark, None if other is None else rest


def check_draft(signal, portfolio, schedule, other, brief) -> None:
    """Refuse a draft that is too long, holds a block of another argument, or names where data are read."""
    draft = {"signal": signal, "portfolio": portfolio, "schedule": schedule, "other_settings": other, "brief": brief}
    if len(json.dumps(draft, default=str)) > DRAFT_MAX_CHARS:
        raise tool_error(INVALID_ARGUMENT, f"the draft is longer than {DRAFT_MAX_CHARS} characters")
    unknown = sorted(set(other or {}) - set(OTHER_BLOCKS))
    if unknown:
        raise tool_error(INVALID_ARGUMENT, f"other_settings takes {', '.join(OTHER_BLOCKS)}, not "
                                           f"{', '.join(unknown[:5])}. Costs go in costs_bp, the period in start "
                                           "and end, the prices in instruments or file")

    def walk(node: Any, path: str) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                here = f"{path}.{key}"
                named_by_the_person = path.endswith((".define", ".decided"))
                if key in DATA_FIELDS and not named_by_the_person:
                    raise tool_error(INVALID_ARGUMENT, f"{here}: a draft does not say where data are read. Give "
                                                       "tickers in instruments, or the person's own prices in file")
                walk(value, here)
        elif isinstance(node, list | tuple):
            for value in node:
                walk(value, path)

    for block, value in draft.items():
        walk(value, block)


def signal_lookback(signal: Mapping[str, Any]) -> int:
    """The sessions of prices the signal needs; quant-lab's refusal of a signal it cannot read, so before any
    price is asked for. 0 for a signal without a model: ``complete`` says what is missing."""
    from quant_lab.backtest.models.base import build_model

    model = signal.get("model")
    if isinstance(model, Mapping) and isinstance(model.get("name"), str):
        params = model.get("params") or {}
        if not isinstance(params, Mapping):
            raise tool_error(INVALID_ARGUMENT, 'signal.model.params is a mapping, such as {"long_when": "close > '
                                               'average(close, 20)"}')
        given = {k: v for k, v in params.items() if v is not None}
        return int(build_model(model["name"], str(model.get("version", "1")), given).info.lookback)
    return 0


def new_idea_id(*parts: Any) -> str:
    """The id of an idea nobody named: the same request gets the same one, so asking twice is one idea."""
    return "idea-" + hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:8]


def _first_needed(start: str | None, signal: Mapping[str, Any]) -> date:
    """The first day of prices to ask for a test that starts at ``start``."""
    if start is None:
        return EARLIEST
    needed = signal_lookback(signal) * 365.25 / 252 * LOOKBACK_MARGIN
    return max(EARLIEST, date.fromisoformat(start) - timedelta(days=math.ceil(max(365.25 * YEARS_BEFORE, needed))))


def _traded_since(read: str, day: str) -> bool:
    """Whether a session took place after the day of a read, up to ``day``."""
    from quant_lab.connect.market import CALENDAR
    from quant_lab.pit.calendar import TradingCalendar

    first = date.fromisoformat(read) + timedelta(days=1)
    return first <= date.fromisoformat(day) and bool(
        TradingCalendar(CALENDAR).sessions_in_range(first, date.fromisoformat(day)))


def _today() -> date:
    return datetime.now(UTC).date()


class _Read:
    """A read this server is doing. ``users``: the calls that wait for it or use its prices, and its thread."""

    def __init__(self, store: PlanStore, folder: Path, request: Request, origin: Origin, fresh: bool):
        self.store, self.folder, self.request, self.origin, self.fresh = store, folder, request, origin, fresh
        self.accept_slow = request.accept_slow  # by any of its calls: the same client's
        self.finished, self.ended = threading.Event(), threading.Event()
        self.left: dict[str, Request] = {}  # the calls that stopped waiting, by the id they were given
        self.done, self.total, self.note = 0, 0, None
        self.error: Exception | None = None
        self.live = self.holds_a_call = self.planned = False
        self.users = 2
        self.shelf: Path | None = None  # today's instruments already read for this client, the half in use
        self.shelved: set[str] = set()
        # a read asked to be fresh takes nothing read before it was asked, also when it goes on after a stop
        self.fresh_since = 0.0
        if fresh:
            asked = read_json(folder / READ_FILE).get("fresh_since")
            self.fresh_since = asked if isinstance(asked, float) and asked > 0 else time.time()

    def write(self, state: str) -> None:
        write_json(self.folder / READ_FILE, {
            "read_id": self.folder.name, "idea_id": self.request.idea_id, "origin": asdict(self.origin),
            "state": state, "done": self.done, "total": self.total, "note": self.note, "fresh_since": self.fresh_since})


class Preparer:
    """The plans being prepared, every client's. One per server, closed with it."""

    def __init__(self, settings: Settings, companies_store=None, adapter=None):
        self.settings = settings
        self._prices = companies_store if hasattr(companies_store, "open") else None
        self._adapter = adapter
        self._shared = settings.transport == "http"
        self._reads: dict[tuple[str, str], _Read] = {}
        self._calls: Counter[str] = Counter()  # by client: preparations, and reads whose call is over
        self._lock = threading.Lock()
        self._closing = threading.Event()

    def close(self) -> None:
        self._closing.set()

    # --- the call -----------------------------------------------------------------------------------------

    def prepare(self, store: PlanStore, request: Request, *, refresh: bool = False) -> dict[str, Any]:
        """The plan, or the questions left, or the id of a read that goes on."""
        with self._lock:
            if self._shared and self._calls[store.key] >= PREPARES_PER_CLIENT:
                raise tool_error(BACKTEST_BUSY, f"{PREPARES_PER_CLIENT} preparations of yours are going on: wait for one to "
                                                "end (backtest_status), then call again")
            self._calls[store.key] += 1
        handed_over = False
        try:
            with coded(store.root):
                signal_lookback(request.signal)
            request, folder, origin = self._settle(store, request, refresh)
            if folder is not None:
                result = self._finish(store, request, folder, origin)
                if result["plan_id"] and folder.parent.parent == store.reads:
                    shutil.rmtree(folder.parent, ignore_errors=True)  # the plan holds the prices now
                return result
            read = self._start(store, request, origin, refresh)
            read.finished.wait(PREPARE_WAIT_S)
            # it had asked just before this call joined it
            if isinstance(read.error, _Ask) and (request.accept_slow or request.store_only):
                read.ended.wait(PREPARE_WAIT_S)
                self._leave(read, planned=False)
                read = self._start(store, request, origin, refresh)
                read.finished.wait(PREPARE_WAIT_S)
            with self._lock:
                if not read.finished.is_set():
                    ask_id = self._ask_id(read, request)
                    read.left[ask_id] = request
                    read.users -= 1
                    if not read.holds_a_call:
                        read.holds_a_call = handed_over = True
                    self._write_ask(read, ask_id, request, {})
                    return self._reading(ask_id, request.idea_id, read.done, read.total, read.note)
            result = None
            try:
                if isinstance(read.error, _Ask):
                    return self._questions(request, [read.error.question])
                if read.error is not None:
                    raise read.error
                result = self._finish(store, request, read.folder / DATA, read.origin, fresh=refresh)
                return result
            finally:
                self._leave(read, planned=bool(result and result["plan_id"]))
        finally:
            if not handed_over:
                with self._lock:
                    self._calls[store.key] -= 1

    @staticmethod
    def _ask_id(read: _Read, request: Request) -> str:
        """The id a call follows its read with: the same call gets the same one, another call its own."""
        body = json.dumps([read.folder.name, asdict(request)], sort_keys=True, default=str)
        return "prep-" + hashlib.sha256(body.encode()).hexdigest()[:16]

    @staticmethod
    def _write_ask(read: _Read, ask_id: str, request: Request, answer: Mapping[str, Any]) -> None:
        with contextlib.suppress(OSError):
            folder = make_dir(read.store.root, read.store.asks)
            write_json(folder / f"{ask_id}.json", {"idea_id": request.idea_id, "read": read.folder.name, **answer})

    def _leave(self, read: _Read, *, planned: bool) -> None:
        """A call, or the thread, is done with a read. The last one removes its folder once a plan holds the
        prices."""
        with self._lock:
            read.planned = read.planned or planned
            read.users -= 1
            last = read.users == 0
        if last and read.planned:
            shutil.rmtree(read.folder, ignore_errors=True)

    def _settle(self, store: PlanStore, request: Request, refresh: bool) -> tuple[Request, Path | None, Origin]:
        """The request with what an earlier version of the idea gives, and the frozen prices to use again."""
        # what was asked is read from the newest plan even when its prices are damaged: they are then read again,
        # never replaced in silence by those of an older plan
        newest = next((p for p in store.history() if p.idea_id == request.idea_id), None)
        asked = _asked(newest)
        earlier = store.latest(request.idea_id) if asked else None
        if earlier is not None and earlier.plan_id != newest.plan_id:
            earlier = None
        if request.file is not None:
            path = data_file(request.file, self.settings, store.client)
            origin = Origin(request.read(), file_sha256(path), self._options(request), EARLIEST.isoformat(),
                            _today().isoformat())
            request = replace(request, file=str(path))
        elif asked and (request.instruments is None or asked["origin"]["file_sha256"] is not None):
            origin = Origin.of(asked["origin"])
            if request.instruments is None:
                names = asked.get("instruments")
                request = replace(request, instruments=None if names is None else tuple(names))
            if origin.file_sha256 is not None:
                # never the provider's prices in place of the person's own, for a name both may know
                if refresh:
                    raise tool_error(INVALID_ARGUMENT, "this idea is tested on the person's file: give file to read "
                                                       "it again")
                if earlier is None:
                    raise tool_error(INVALID_ARGUMENT, "the prices kept from the person's file are damaged: give file "
                                                       "to read it again")
                if not self._holds(origin, earlier.data, request, replace(origin, instruments=request.read())):
                    raise tool_error(INVALID_ARGUMENT, "this idea is tested on the person's file, which does not hold "
                                                       "all these instruments: give file, or another idea_id to "
                                                       "use market prices")
                origin = replace(origin, instruments=request.read())
            else:
                self._check_tickers(request)
                # the day of the read, if there is one
                origin = replace(origin, instruments=request.read(), until=_today().isoformat())
        elif request.instruments:
            self._check_tickers(request)
            origin = Origin(request.read(), None, "", "", _today().isoformat())
        else:
            raise tool_error(INVALID_ARGUMENT, "say on what: instruments (tickers) or file (the person's prices)")
        self._check_count(len(request.instruments or ()))
        if asked:
            kept = [(value, by) if value is not None else (asked.get(what), asked.get(f"{what}_by", "person"))
                    for what, value, by in zip(("start", "end"), (request.start, request.end), request.period_by,
                                               strict=True)]
            request = replace(request, start=kept[0][0], end=kept[1][0], period_by=(kept[0][1], kept[1][1]))
        if origin.file_sha256 is None:
            origin = replace(origin, since=_first_needed(request.start, request.signal).isoformat())
        if refresh:
            return request, None, origin
        if earlier is not None and self._holds(Origin.of(asked["origin"]), earlier.data, request, origin):
            store.touch(earlier)  # in use: not to be removed for its age
            return request, earlier.data, Origin.of(asked["origin"])
        for body, folder in self._saved(store, request.idea_id):
            if body["state"] == "done" and self._holds(body["origin"], folder / DATA, request, origin):
                return request, folder / DATA, body["origin"]
        return request, None, origin

    @staticmethod
    def _check_tickers(request: Request) -> None:
        unlike = [n for n in request.read() or () if TICKER.fullmatch(n) is None]
        if unlike:
            raise tool_error(INVALID_ARGUMENT, f"{unlike[0][:40]!r} is not a ticker: give one such as SPY or BRK-B, "
                                               "or the person's own prices in file")

    def _check_count(self, n: int) -> None:
        most = self.settings.backtest_instruments_limit()
        if n > most:
            raise tool_error(TOO_MANY_INSTRUMENTS, f"{n} instruments: this server tests {most} at most in one backtest "
                                                   "(MOF_BACKTEST_MAX_INSTRUMENTS). Shorten the list")

    @staticmethod
    def _options(request: Request) -> str:
        return json.dumps([request.columns, request.currency, request.trust_splits], sort_keys=True)

    @staticmethod
    def _holds(have: Origin, folder: Path, request: Request, want: Origin) -> bool:
        """Whether frozen prices answer a request: the same file read the same way, or at least the instruments and
        the years asked."""
        from quant_lab.connect import load_frozen
        from quant_lab.errors import QuantLabError

        if (have.file_sha256, have.options) != (want.file_sha256, want.options):
            return False
        if have.since > want.since:
            return False
        if request.end and _traded_since(have.until, min(request.end, _today().isoformat())):
            return False
        try:
            coverage = load_frozen(folder).coverage
        except QuantLabError:  # damaged: read again
            return False
        found = {c.asked for c in coverage if c.found}
        # the store was enough for a version that ended before its prices: this one ends later
        if have.unlooked == ENOUGH and _stopped(
                [c for c in coverage if c.asked in (want.instruments or ())], request, date.fromisoformat(have.until)):
            return False
        return set(want.instruments or ()) <= found if want.instruments is not None else bool(found)

    @staticmethod
    def _saved(store: PlanStore, idea_id: str) -> list[tuple[dict[str, Any], Path]]:
        """The reads kept for an idea, newest first; one whose record is damaged is left aside."""
        reads = store.reads
        found = []
        for folder in reads.iterdir() if real_dir(store.root, reads) else ():
            if READ_ID.fullmatch(folder.name) and real_dir(store.root, folder):
                file = folder / READ_FILE
                body = read_json(file)
                with contextlib.suppress(OSError, ValueError):
                    if body.get("idea_id") == idea_id:
                        body = {"state": body.get("state"), "origin": Origin.of(body.get("origin"))}
                        found.append((file.stat().st_mtime_ns, body, folder))
        return [(body, folder) for _, body, folder in sorted(found, key=lambda f: f[0], reverse=True)]

    # --- reading ------------------------------------------------------------------------------------------

    def _start(self, store: PlanStore, request: Request, origin: Origin, refresh: bool) -> _Read:
        """The read of these prices: the one going on, one that stopped (what it has is kept), or a new one."""
        if self._closing.is_set():
            raise tool_error(BACKTEST_BUSY, "the server is shutting down: call again once it is back")
        stopped = next((folder.name for body, folder in self._saved(store, request.idea_id)
                        if body["state"] != "done" and body["origin"].what() == origin.what()), None)
        stamp = datetime.now(UTC).isoformat() if refresh else ""
        name = stopped or "read-" + hashlib.sha256(
            json.dumps([request.idea_id, origin.what(), origin.until, stamp]).encode()).hexdigest()[:16]
        with self._lock:
            over = self._reads.get((store.key, name))
        if over is not None and over.finished.is_set() and over.error is not None and not isinstance(over.error, _Ask):
            over.ended.wait(PREPARE_WAIT_S)  # it failed and is being put away: this call reads again, not its error
        with self._lock:
            going = self._reads.get((store.key, name))
            if going is not None:
                going.users += 1
                going.accept_slow = going.accept_slow or request.accept_slow
                return going
            folder = make_dir(store.root, store.reads / name)
            lock = _take_lock(folder / READ_LOCK)
            if lock is False:
                raise tool_error(BACKTEST_BUSY, "these prices are being read by another server on the same folder: "
                                                "call again in a few minutes")
            read = self._reads[(store.key, name)] = _Read(store, folder, request, origin, refresh)
        threading.Thread(target=self._run, args=(read, lock), daemon=True, name="backtest-read").start()
        return read

    def _run(self, read: _Read, lock: int | None) -> None:
        """The thread of one read: the prices, then the plan when its caller no longer waits."""
        try:
            try:
                read.write("reading")
                self._freeze(read)
                read.write("done")  # before anyone goes on: the next call must find these prices, not read again
            except _Ask as exc:
                read.error = exc
            except _Stopping:
                read.error = tool_error(BACKTEST_BUSY, "the server is shutting down: call again once it is back")
            except ToolError as exc:
                read.error = exc
            except Exception as exc:  # noqa: BLE001 -- the class only: a text may hold a path or a host
                log.error("backtest: reading prices failed (%s)", type(exc).__name__)
                read.error = tool_error(BACKEND_UNAVAILABLE, "the prices could not be read on this server")
            with self._lock:
                read.finished.set()
                left = dict(read.left)
            if read.error is not None:
                with contextlib.suppress(OSError):
                    read.write("failed")
            for ask_id, request in left.items():
                self._write_ask(read, ask_id, request, self._answer(read, request))
        finally:
            with self._lock:
                self._reads.pop((read.store.key, read.folder.name), None)
                if read.holds_a_call:
                    self._calls[read.store.key] -= 1
            if lock is not None:
                os.close(lock)
            read.ended.set()
            self._leave(read, planned=False)

    def _answer(self, read: _Read, request: Request) -> dict[str, Any]:
        """What a call that stopped waiting would have been told."""
        if isinstance(read.error, _Ask):
            return {"result": self._questions(request, [read.error.question])}
        if read.error is not None:
            return {"error": str(read.error)}
        try:
            result = self._finish(read.store, request, read.folder / DATA, read.origin, fresh=read.fresh)
        except ToolError as exc:
            return {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 -- the class only, as above
            log.error("backtest: preparing a plan failed (%s)", type(exc).__name__)
            return {"error": f"[{BACKEND_UNAVAILABLE}] the plan could not be prepared on this server"}
        read.planned = read.planned or bool(result["plan_id"])
        return {"result": result}

    def _freeze(self, read: _Read) -> None:
        from quant_lab import connect
        from quant_lab.errors import QuantLabError

        request, out = read.request, read.folder / DATA
        if read.origin.file_sha256 is not None:
            def freeze(names: tuple[str, ...] | None) -> None:
                connect.freeze_file(request.file, out, columns=request.columns, trust_splits=request.trust_splits,
                                    instruments=None if names is None else list(names),
                                    **({"currency": request.currency} if request.currency else {}))

            with coded(read.store.root):
                try:
                    freeze(request.read())
                except QuantLabError:
                    if request.read() == request.instruments:
                        raise
                    freeze(request.instruments)  # a file of one instrument has no room for what to beat: asked in _finish
            return
        until = time.monotonic() + self.settings.backtest_read_max_h * 3600
        while True:
            with self._own_store() as prices, coded(read.store.root):
                try:
                    self._freeze_market(read, connect, prices)
                    return
                except QuantLabError as exc:
                    if exc.code != "provider_limit" or not read.accept_slow or time.monotonic() > until:
                        raise
            read.note = "the provider's limit is reached: the read goes on by itself when it allows more"
            read.write("reading")
            if self._closing.wait(LIMIT_RETRY_S):
                raise _Stopping

    @contextlib.contextmanager
    def _own_store(self) -> Iterator[Any]:
        """The prices' store, opened for one read; None when the server has none or reads live only."""
        if self._prices is None or self.settings.market_source == "live":
            yield None
            return
        try:
            opened = self._prices.open()
        except Exception as exc:  # noqa: BLE001 -- its text may hold the catalogue's address
            log.warning("backtest: the store could not be opened (%s)", type(exc).__name__)
            raise tool_error(BACKEND_UNAVAILABLE, "the store of prices cannot be opened") from None
        try:
            yield opened
        finally:
            with contextlib.suppress(Exception):
                opened.close()

    def _freeze_market(self, read: _Read, connect, prices) -> None:
        """The store first. When it holds every instrument over the years needed, nothing is read live. One whose prices
        stop early there is looked up live, or its store's prices are kept with the reason (``Origin.unlooked``)."""
        from quant_lab.errors import QuantLabError

        request, out = read.request, read.folder / DATA
        names, warn = list(read.origin.instruments), self.settings.backtest_live_warn
        since, today = date.fromisoformat(read.origin.since), date.fromisoformat(read.origin.until)

        def freeze(mode: str):
            read.done, read.total = 0, len(names)
            self._open_shelf(read, STORED if mode == "store" else LOOKED)
            return connect.freeze_market(names, since, today, out, mode=mode, store=prices, adapter=self._adapter,
                                         progress=lambda done, total: self._progress(read, done, total))

        def keep_store(why: str) -> None:
            """The answer is what ``freeze("store")`` wrote."""
            read.origin = replace(read.origin, unlooked=why)

        read.origin = replace(read.origin, unlooked=None)
        if self.settings.market_source == "store":
            freeze("store")
            return keep_store(STORE_ONLY)
        live, stopped = names, []
        if prices is not None:
            found = {c.asked: c for c in freeze("store").coverage}
            if request.store_only:
                return keep_store(CHOSEN)
            lacking = [n for n in names if not found[n].found]
            early = _stopped(list(found.values()), request, today)
            short = [n for n in names if n not in lacking and (found[n] in early or not self._starts(found[n], request))]
            # a later start is said in the recap and assumes nothing: a long list keeps the store's
            if not lacking and not early and (not short or len(names) > warn):
                return keep_store(ENOUGH)
            stopped = [] if lacking else early  # the store could do, with a warning
            if stopped and not self._has_key():
                return keep_store(NO_KEY)
            # quant-lab goes live for what the store does not hold over all the years asked
            live = [n for n in names if n in lacking or n in short or not self._whole(found[n], since)]
        ready = self._open_shelf(read, LOOKED)
        live = [n for n in live if n not in ready]
        if len(live) > warn and not read.accept_slow:
            # without a start, the years asked go back to EARLIEST: few stores do
            far = 0 if request.start or prices is None else sum(
                n not in lacking and n not in short and not self._reaches(found[n], since) for n in live)
            raise _Ask(_slow_question(connect.live_estimate(len(live)), len(live), stopped, far))
        self._take_live_place(read)
        try:
            self._charge(read, live)
        except ToolError:
            if not stopped:
                raise
            return keep_store(USED_UP)
        try:
            freeze("live" if prices is None else "auto")
        except QuantLabError as exc:
            if exc.code != "bad_key" or not stopped:
                raise
            freeze("store")
            return keep_store(KEY_REFUSED)
        return None

    def _has_key(self) -> bool:
        """Whether quant-lab can read live: it asks market-data's own default provider."""
        from market_data.api import DEFAULT_LIVE_SOURCE

        from ..market.tools import KEY_ENVS

        return self._adapter is not None or bool(os.environ.get(KEY_ENVS[DEFAULT_LIVE_SOURCE], "").strip())

    @staticmethod
    def _open_shelf(read: _Read, half: str) -> set[str]:
        """Give a read what this client read today over the same years, one instrument at a time as quant-lab saves
        them, so that a list with one more asks for that one only, and a read that stopped goes on. The names taken. A
        read asked to be fresh takes only what was read since. Another day's shelf is removed: its prices end too early."""
        shelves = make_dir(read.store.root, read.store.base / "parts")
        for old in shelves.iterdir():
            if not old.name.startswith(read.origin.until):
                shutil.rmtree(old, ignore_errors=True)
        read.shelf = make_dir(read.store.root, shelves / f"{read.origin.until}_{read.origin.since}" / half)
        parts, names = read.folder / DATA / PARTS, set()
        parts.mkdir(mode=0o700, parents=True, exist_ok=True)
        for file in read.shelf.iterdir():
            with contextlib.suppress(OSError):
                if file.stat().st_mtime < read.fresh_since:
                    continue
                if not (parts / file.name).exists():
                    link_or_copy(file, parts / file.name)
                row = read_json(file).get("row") if file.suffix == ".json" else None
                if isinstance(row, Mapping):
                    names.add(row.get("asked"))
        return names

    @staticmethod
    def _shelve(read: _Read) -> None:
        """Keep what was just read for the client's other lists of the day."""
        parts = read.folder / DATA / PARTS
        with contextlib.suppress(OSError):
            for file in sorted(parts.iterdir(), key=lambda f: f.suffix, reverse=True):  # the prices, then their record
                if file.suffix in (".parquet", ".json") and file.name not in read.shelved:
                    new = read.shelf / f".new-{file.name}"
                    new.unlink(missing_ok=True)
                    link_or_copy(file, new)
                    os.replace(new, read.shelf / file.name)
                    read.shelved.add(file.name)

    def _take_live_place(self, read: _Read) -> None:
        with self._lock:
            if read.live:  # after a pause at the provider's limit
                return
            live = [r.store.key for r in self._reads.values() if r.live]
            if self._shared and live.count(read.store.key) >= LIVE_READS_PER_CLIENT:
                raise tool_error(BACKTEST_BUSY, "prices are already being read live for you: wait for them "
                                                "(backtest_status), then call again")
            if len(live) >= LIVE_READS:
                raise tool_error(BACKTEST_BUSY, "this server is already reading live prices for other backtests: call "
                                                "again in a few minutes")
            read.live = True

    def _charge(self, read: _Read, names: list[str]) -> None:
        """Count the instruments an HTTP client has read live today, before asking for them. A read that goes on
        where it stopped does not count them again."""
        if not self._shared:
            return
        most, base = self.settings.backtest_live_per_day, read.store.base
        with folder_lock(base):
            before = read_json(read.folder / CHARGED).get("names")
            before = before if isinstance(before, list) else []
            new = [n for n in names if n not in before]
            today = _today().isoformat()
            day = read_json(base / "live.json")
            used = day.get("count") if day.get("day") == today else 0
            used = used if isinstance(used, int) else most  # a damaged count gives nothing more today
            if used + len(new) > most:
                raise tool_error(LIMIT_EXCEEDED, f"{len(new)} instruments to read live and {max(most - used, 0)} left for you "
                                                 f"today, of {most} a day on this server (MOF_BACKTEST_LIVE_PER_DAY): shorten the "
                                                 "list, go on tomorrow, or use the person's own prices in file")
            write_json(base / "live.json", {"day": today, "count": used + len(new)})
            write_json(read.folder / CHARGED, {"names": [*before, *new]})

    @staticmethod
    def _whole(row, since: date) -> bool:
        return Preparer._reaches(row, since) and row.missing_sessions <= STORE_MISSING_SHARE * row.sessions

    @staticmethod
    def _reaches(row, since: date) -> bool:
        return row.found and row.first <= since + timedelta(days=STORE_EDGE_DAYS)

    @staticmethod
    def _starts(row, request: Request) -> bool:
        """Whether an instrument's prices start early enough for the start asked."""
        edge = timedelta(days=STORE_EDGE_DAYS)
        before = timedelta(days=math.ceil(signal_lookback(request.signal) * 365.25 / 252))
        return request.start is None or row.first <= date.fromisoformat(request.start) - before + edge

    def _progress(self, read: _Read, done: int, total: int) -> None:
        if self._closing.is_set():
            raise _Stopping
        self._shelve(read)
        read.done, read.total, read.note = done, total, None
        read.write("reading")

    # --- the answers --------------------------------------------------------------------------------------

    @staticmethod
    def _questions(request: Request, questions: list[str],
                   coverage: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return {"state": "questions", "plan_id": None, "idea_id": request.idea_id, "questions": questions,
                **(coverage or {}), "do_next": ASK}

    @staticmethod
    def _reading(ask_id: str, idea_id: str, done: int, total: int, note: str | None) -> dict[str, Any]:
        return {"state": "reading_prices", "plan_id": ask_id, "idea_id": idea_id, "read": done, "of": total,
                "note": note, "questions": [], "do_next": READING}

    def status(self, store: PlanStore, ask_id: str) -> dict[str, Any]:
        """How the read a call waited for is going, then what backtest_prepare would have answered."""
        if ASK_ID.fullmatch(ask_id) is None or not real_dir(store.root, store.asks):
            raise unknown_plan()
        ask = read_json(store.asks / f"{ask_id}.json")
        idea_id, name = ask.get("idea_id"), ask.get("read")
        if not isinstance(idea_id, str) or not isinstance(name, str) or READ_ID.fullmatch(name) is None:
            raise unknown_plan()
        if isinstance(ask.get("result"), dict):
            return ask["result"]
        again = "Call backtest_prepare again with the same arguments: what was read is kept."
        if isinstance(ask.get("error"), str):
            return {"state": "failed", "plan_id": None, "idea_id": idea_id, "error": ask["error"],
                    "do_next": f"Tell the person the error. {again}"}
        with self._lock:
            going = self._reads.get((store.key, name))
            if going is not None:
                return self._reading(ask_id, idea_id, going.done, going.total, going.note)
        folder = store.reads / name
        if real_dir(store.root, folder) and lock_held(folder / READ_LOCK):  # by another server on the same folder
            body = read_json(folder / READ_FILE)
            return self._reading(ask_id, idea_id, body.get("done", 0), body.get("total", 0), body.get("note"))
        if read_json(store.asks / f"{ask_id}.json") != ask:  # answered while this looked elsewhere
            return self.status(store, ask_id)
        return {"state": "stopped", "plan_id": None, "idea_id": idea_id, "do_next": again}

    def _finish(self, store: PlanStore, request: Request, data: Path, origin: Origin, *,
                fresh: bool = False) -> dict[str, Any]:
        """The plan and its recap from frozen prices, or the question a missing instrument raises."""
        from quant_lab import brief
        from quant_lab.connect import load_frozen

        with coded(store.root):
            frozen = load_frozen(data)
            rows = {c.asked: c for c in frozen.coverage}
            beat = request.benchmark
            names = list(request.instruments) if request.instruments is not None else [n for n in rows if n != beat]
            self._check_count(len(names))
            missing = [n for n in names if n not in rows or not rows[n].found]
            alone = beat is not None and beat not in names and (beat not in rows or not rows[beat].found)
            if missing or not names or alone:
                ask = _missing_questions(missing, len(names), rows, origin) if missing or not names else []
                ask += [_nothing_to_beat(beat, rows, origin)] if alone else []
                return self._questions(request, ask, _coverage([
                    {"asked": n, "found": n in rows and rows[n].found, "note": rows[n].note if n in rows else None}
                    for n in dict.fromkeys([*names, *([beat] if beat else [])])]))
            draft = self._draft(request, frozen, list(dict.fromkeys(rows[n].entity for n in names)),
                                None if beat is None else rows[beat].entity)
            make_dir(store.root, store.base)
            history = store.history()
            with tempfile.TemporaryDirectory(dir=store.base, prefix=".draft-") as tmp:
                for name in ("prices.parquet", "freeze.json"):
                    link_or_copy(data / name, Path(tmp) / name)
                own = load_frozen(tmp)
                sheet = brief.complete(draft, own, idea_id=request.idea_id)
                said = brief.recap(sheet, own, ledger=store.ledger, usual_ledger=True)
                written = brief.write_sheet(sheet, own)
                text = written.read_text(encoding="utf-8")
                written.unlink()
                plan = store.save(text, said.sheet_hash, tmp, said.frozen_sha256, idea_id=request.idea_id, details={
                    "asked": {"instruments": None if request.instruments is None else names, "benchmark": beat,
                              "start": request.start, "start_by": request.period_by[0],
                              "end": request.end, "end_by": request.period_by[1], "file": request.file and Path(request.file).name,
                              "origin": asdict(origin)}})
        warnings = _unlooked_warnings([rows[n] for n in dict.fromkeys([*names, *([beat] if beat else [])])], request, origin)
        warnings += _history_warnings(history, plan, fresh)
        if said.minutes * 60 > self.settings.backtest_timeout_s:
            warnings.append(f"This test may take longer than this server allows "
                            f"({self.settings.backtest_timeout_s} s): a shorter period would fit")
        told = said.to_dict()
        return {"state": "ready", "plan_id": plan.plan_id, "idea_id": request.idea_id, "warnings": warnings,
                "recap": said.to_markdown(),
                "details": [f"{r['what']}: {r['choice']} ({r['by']})" for r in told["details"]],
                **_coverage(told["data"]), "try_number": said.try_number, "new_try": said.new_try,
                "minutes": round(said.minutes, 1), "questions": [], "do_next": (WARN if warnings else "") + SHOW}

    @staticmethod
    def _draft(request: Request, frozen, entities: list[str], beat: str | None = None) -> dict[str, Any]:
        """The draft quant-lab completes. It refuses a mark of ``brief.decided`` on nothing the draft sets."""
        given = {"signal": request.signal, "portfolio": request.portfolio, "schedule": request.schedule,
                 **(request.other or {})}
        draft: dict[str, Any] = {k: json.loads(json.dumps(v)) for k, v in given.items() if v is not None}
        said = dict(request.brief or {})
        marks = said.pop("decided", None) or {}
        if not isinstance(marks, Mapping):
            raise tool_error(INVALID_ARGUMENT, 'brief.decided is a mapping, such as {"start": "default"}')
        costs = [f"instruments.{name}.cost_bp" for name in frozen.instruments]
        by = {}
        for what, value, who in zip(("start", "end"), (request.start, request.end), request.period_by, strict=True):
            if value is not None:
                draft.setdefault("period", {})[what] = value
                by[f"period.{what}"] = who
        if request.costs_bp is not None:
            draft["instruments"] = {name: {"cost_bp": request.costs_bp} for name in frozen.instruments}
        if beat is not None:
            draft["hypothesis"] = {**(draft.get("hypothesis") or {}), "benchmark": beat}
        # said whenever there is something to beat: quant-lab would otherwise leave it out of what is bought
        if beat is not None or entities != list(frozen.entities):
            draft.setdefault("universe", {}).setdefault("static", {})["entities"] = entities
        for path, who in marks.items():
            by |= dict.fromkeys(costs if path == "costs_bp" else [ARGUMENTS.get(path, str(path))], who)
        draft["brief"] = {**said, "decided": by}
        return draft


def _coverage(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Where each instrument comes from. A long list gives its counts and the rows with something to say."""
    counts = {"asked": len(rows), "found": sum(bool(r["found"]) for r in rows)}
    if len(rows) > COVERAGE_ROWS:
        rows = [r for r in rows if not r["found"] or r.get("note") or r.get("missing_sessions")][:COVERAGE_ROWS]
    return {"coverage": rows, "coverage_counts": counts}


def _history_warnings(history: list[Plan], plan: Plan, fresh: bool) -> list[str]:
    """What the client's earlier plans (newest first) say about this one: prices read again, or an idea that may be
    a new version of one it knows."""
    said = []
    before = next((p for p in history if p.idea_id == plan.idea_id), None)
    asked = plan.details["asked"]
    if before is not None:
        same = before.frozen_sha256 == plan.frozen_sha256
        file = asked["origin"]["file_sha256"]
        if fresh and same:
            said.append("The prices were read again and did not change")
        elif fresh:
            said.append("The prices were read again and are not the same: this counts as a new try, even with the same "
                        "rule")
        elif file and not same and (was := _asked(before)) and file != was["origin"]["file_sha256"]:
            said.append("The person's file changed since the last version, so it was read again: this counts as a new "
                        "try, even with the same rule")
    else:  # a new idea, named or not
        def on(details: Mapping[str, Any]) -> tuple:
            return details.get("file"), sorted(details["instruments"] or ())

        ideas = list(dict.fromkeys(p.idea_id for p in history if (was := _asked(p)) and on(was) == on(asked)))
        if ideas:
            said.append(f"Earlier ideas on the same prices: {', '.join(ideas[:IDEAS_NAMED])}. If this is a new version of "
                        "one of them, call again with its idea_id: the versions of an idea are counted together")
    return said


def _stopped(rows: list[Any], request: Request, today: date) -> list[Any]:
    """The instruments whose prices stop early: well before the end asked, or, closer to it, long enough before the
    others' for a test to take them for delisted."""
    from quant_lab.connect.market import CALENDAR
    from quant_lab.pit.calendar import TradingCalendar

    rows = [row for row in rows if row.found]
    needed = min(date.fromisoformat(request.end), today) if request.end else today
    ends, calendar = min(needed, max((row.last for row in rows), default=needed)), TradingCalendar(CALENDAR)
    return [row for row in rows if row.last < needed - timedelta(days=STORE_EDGE_DAYS)
            or calendar.sessions_strictly_between(row.last, ends) >= DELISTED_AFTER]


def _stops(rows: list[Any]) -> str:
    """Each instrument with its last price."""
    more = f" and {len(rows) - STOPS_NAMED} more" if len(rows) > STOPS_NAMED else ""
    return ", ".join(f"{row.asked} ({row.last})" for row in rows[:STOPS_NAMED]) + more


def _unlooked_warnings(rows: list[Any], request: Request, origin: Origin) -> list[str]:
    """The instruments whose prices stop early in the store, when they were not looked up live."""
    early = [] if origin.unlooked is None else _stopped(rows, request, date.fromisoformat(origin.until))
    if not early:
        return []
    return [(f"Prices that stop early in the store and were not looked up live ({origin.unlooked}): {_stops(early)}. The "
             "test ends there, or takes the instrument for one that left the market and closes it at an assumed loss: if it "
             "still trades, the result can be wrong")]


def _slow_question(estimate, n: int, stopped: list[Any], far: int) -> str:
    """``far``: how many of the ``n`` are read only because no start was given."""
    beyond = (f" {estimate.beyond_month} of them go beyond what a free key gives in a month." if estimate.beyond_month
              else "")
    why = (f", {far} of them only because their history in the store starts after {EARLIEST.year}: giving a start date avoids "
           f"it where the store goes back {YEARS_BEFORE} years before that date" if far else "")
    return (f"{n} instruments would be read live{why}. With a free key {estimate.fits_now} fit now and the rest takes about "
            f"{estimate.minutes} minutes in all; a paid key is faster.{beyond} Go on (accept_slow=true), or shorten "
            "the list?" + (f" Or test on the store's prices as they are (store_only=true): those of {_stops(stopped)} stop early, "
                           "and the test may take them for instruments that left the market." if stopped else ""))


def _missing_questions(missing: list[str], asked: int, rows: Mapping[str, Any], origin: Origin) -> list[str]:
    if not missing:
        return ["The data hold no instrument. On what should the idea be tested?"]
    why = "; ".join(f"{n}: {rows[n].note or 'no reason given'}" if n in rows else f"{n}: not read"
                    for n in missing[:10])
    more = f" and {len(missing) - 10} more" if len(missing) > 10 else ""
    left = f"go on without {'it' if len(missing) == 1 else 'them'}, " if len(missing) < asked else ""
    add = "correct the file" if origin.file_sha256 else "add a key or a store that has the prices"
    return [f"No prices for {why}{more}. Choose: {left}test the closest instrument that has prices, {add}, or stop?"]


def _nothing_to_beat(name: str, rows: Mapping[str, Any], origin: Origin) -> str:
    why = "the file does not hold it" if origin.file_sha256 else "not read"
    why = (rows[name].note or "no reason given") if name in rows else why
    add = "add its prices to the file, in a column instrument" if origin.file_sha256 else "add a key or a store that has the prices"
    return (f"No prices for {name}, which the idea must beat: {why}. Choose: {add}, compare with something else that has "
            "prices, ask only whether the idea makes money, or stop?")


def _take_lock(path: Path) -> int | None | bool:
    """The lock of a read, held while it goes on; False when another server holds it, None without locks."""
    if fcntl is None:
        return None
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return False
    except OSError:
        os.close(fd)
        return None
    return fd
