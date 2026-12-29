"""Made-up prices for the backtest tools: a market-data that answers from memory, and a store that opens. Used by the
tests of the tools and by the scenarios of the skill bench. Needs quant-lab."""
import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pyarrow as pa
from quant_lab.pit.calendar import TradingCalendar

CAL = TradingCalendar("XNYS")
TODAY = datetime.now(UTC).date()


def lively(n, seed=7, swing=0.010, drift=0.0004):
    """A price that looks like a fund's: about 16 % of volatility, calm and nervous months, a small drift, and days that
    partly undo the one before. Always the same for a seed."""
    draw, out, before = random.Random(seed), [100.0], 0.0
    for i in range(1, n):
        nervous = 1.6 if (i // 45 + seed) % 5 == 0 else 0.85
        before = drift - 0.08 * before + draw.gauss(0, swing * nervous)
        out.append(out[-1] * (1 + before))
    return out


def closes(n, step=0.01):
    """A price that goes up for ten days, then down for ten."""
    out = [100.0]
    for i in range(1, n):
        out.append(out[-1] * (1 + (step if (i // 10) % 2 == 0 else -step)))
    return out


# --- a market-data that answers from memory ------------------------------------------------------------------

_MONEY = [("currency", pa.string()), ("source_code", pa.string()), ("known_at", pa.timestamp("us", tz="UTC"))]
_ID = [("instrument_id", pa.string()), ("input", pa.string())]


class ApiError(ValueError): ...


class MissingKeyError(ApiError): ...


class Absent(ApiError): ...


class QuotaError(RuntimeError): ...


class Market:
    """``price_history`` over names; ``calls`` lists each read, (live or store, name)."""

    def __init__(self):
        self.live, self.held = set(), set()
        self.key, self.calls, self.gate = True, [], None
        self.limit, self.step = None, 0.01
        self.days, self.shape = 300, None  # days of history; `shape(n, seed)` replaces the zigzag
        self.stopped, self.gone = {}, set()  # days since the store's last price of a name; those that stopped trading
        self.refusal = None  # what the provider answers to every live read
        self.ApiError, self.MissingKeyError, self.absent = ApiError, MissingKeyError, (Absent,)

    def price_history(self, instruments, start, end, *, profile="none", store=None, api_key=None, adapter=None):
        (name,) = instruments
        live = profile == "none"
        if live and not self.key:
            raise MissingKeyError("no Tiingo key: pass api_key= or set TIINGO_API_KEY to your own token")
        if live and self.limit is not None:
            if self.limit == 0:
                raise QuotaError("the hourly budget is spent")
            self.limit -= 1
        self.calls.append(("live" if live else "store", name))
        if live and self.refusal is not None:
            raise self.refusal
        if live and self.gate is not None:
            assert self.gate(), "the test opened no gate"
        if name not in (self.live if live else self.held):
            raise Absent(f"1 unknown instrument(s): ['{name}']")
        if not live or name in self.gone:
            end = min(end, TODAY - timedelta(days=self.stopped.get(name, 0)))
        days = CAL.sessions_in_range(max(start, TODAY - timedelta(days=self.days)), end - timedelta(days=1))
        path = (closes(len(days), self.step + len(name) / 1000) if self.shape is None
                else self.shape(len(days), sum(map(ord, name)), *((0.024, 0.003) if name == "NVDA" else ())))
        rows = [{"instrument_id": f"id:{name}", "input": name, "session_date": d, "close": c, "currency": "USD",
                 "source_code": "tiingo", "known_at": CAL.close_utc(d)}
                for d, c in zip(days, path, strict=True)]
        return SimpleNamespace(
            prices=pa.Table.from_pylist(rows, schema=pa.schema([*_ID, ("session_date", pa.date32()),
                                                                ("close", pa.float64()), *_MONEY])),
            actions=pa.schema([*_ID, ("ex_date", pa.date32()), ("kind", pa.string()), ("value", pa.float64()),
                               *_MONEY, ("amount_basis", pa.string())]).empty_table(),
            left_out=pa.schema([*_ID, ("ex_date", pa.date32()), ("action_type", pa.string()),
                                ("source_code", pa.string()), ("reason", pa.string())]).empty_table(), missing=())


class PriceStore:
    """The parts of CompaniesStore the server and the preparation read."""

    def freshness(self):
        return {"batches": 0, "last_published_at": None}

    def open(self):
        return SimpleNamespace(close=lambda: None)
