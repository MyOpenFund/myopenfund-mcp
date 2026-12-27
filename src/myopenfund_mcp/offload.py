"""Blocking work of the market and macro toolsets off the event loop, within a time budget."""
from __future__ import annotations

import threading

import anyio

from .errors import TIMEOUT, tool_error


async def off_loop(fn, seconds: float, *, what: str, hint: str):
    """`fn()` in a worker thread within `seconds` (`[timeout]` after it; the thread is abandoned)."""
    try:
        with anyio.fail_after(seconds):
            return await anyio.to_thread.run_sync(fn, abandon_on_cancel=True)
    except TimeoutError:
        raise tool_error(TIMEOUT, f"{what} did not come within {seconds} s; {hint}") from None


class LiveSlots:
    """Slots for live fetches (MOF_MARKET_LIVE_CONCURRENCY, MOF_MACRO_LIVE_CONCURRENCY). A slot is taken before the worker thread is asked
    and released when the fetch itself ends, so an abandoned (timed-out) fetch keeps it: no new fetch runs
    beside one still spending the key. A fetch cancelled before its thread started never runs."""

    def __init__(self, n: int, run_off_loop):
        """``run_off_loop(fn, seconds)``: the toolset's own `off_loop`, with its words."""
        self._off_loop = run_off_loop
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
            return await self._off_loop(guarded, seconds)
        finally:
            with lock:
                if not state["started"]:  # cancelled before its thread ran: it never will
                    state["skipped"] = True
                    self._slots.release()
