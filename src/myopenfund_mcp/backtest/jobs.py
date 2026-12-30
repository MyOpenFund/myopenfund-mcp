"""Backtests in the background: one process per run, followed through files.

A run outlives the call that started it, and its state is on disk (``runs/<run_id>/``), so any later server
reads it::

    plan/       the sheet and the prices of the plan, linked when the run started: the plan may be saved again since
    job.json    which plan, when, and how the run was ended when this server ended it (timeout, shutdown)
    log.txt     what the process printed; never sent to a client
    out/        quant-lab's run directory: status.json, then the results

``<root>/active/`` holds one small file per run going on, all clients together: it bounds how many run at once,
also over two servers sharing the disk. The run's process holds a lock on its file from before it starts until
it and the workers it forked are gone, so "is it still going?" has a sure answer after a restart, which a process
number alone does not give: numbers are used again.

What never reaches the process: the server's environment. It gets the few variables of ``CHILD_ENV`` (a list of
what is allowed, so a key added to the server tomorrow is not passed on either), no input, and none of the
server's output, which over stdio carries the protocol.

A run ends with everything it started: it leads a process group of its own, killed as a whole at the time limit,
at ``stop_all`` and, for a worker left behind, after a normal end. A run whose server was killed goes on; the
next server on the same folder takes over its time limit.

Without ``fcntl`` (Windows) a run started by another server cannot be told dead or stopped: it counts as going on
until its time limit."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastmcp.exceptions import ToolError

from ..errors import BACKEND_UNAVAILABLE, BACKTEST_BUSY, UNKNOWN_RUN, tool_error
from .plans import (
    DATA_DIR,
    PLAN_FILE,
    PLAN_ID,
    PLAN_ID_CHARS,
    READ_FILE,
    READ_ID,
    READ_LOCK,
    SHEET_FILE,
    Plan,
    PlanStore,
    client_base,
    file_sha256,
    folder_lock,
    link_or_copy,
    make_dir,
    plan_changed,
    real_dir,
    write_json,
)

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

log = logging.getLogger("myopenfund_mcp.backtest")

#: quant-lab's command line, in this server's own Python
COMMAND = (sys.executable, "-m", "quant_lab.cli")
#: the variables of the server that a run gets, when set: where programs, libraries, the home and temporary
#: folders are, the language, the time zone and the number of threads. No MOF_* setting, no provider key, no
#: proxy (its address may hold a password): a run reads frozen files and needs no network.
CHILD_ENV = frozenset({
    "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH",
    "PYTHONPATH", "PYTHONHOME", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE", "VIRTUAL_ENV",
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
})
#: seconds between two looks at a run
POLL_S = 0.1
#: seconds a start waits for a place before [backtest_busy]: a run says "completed" a moment before its process ends
BUSY_WAIT_S = 2.0
#: seconds the helpers of a run that ended by itself get to end too, before they are killed
LEFTOVER_GRACE_S = 1.0
#: seconds between two removals of old plans and runs
PRUNE_EVERY_S = 86_400.0
#: seconds stop_all waits for one killed run to be gone
STOP_WAIT_S = 10.0

JOB_FILE, LOG_FILE, OUT_DIR, PLAN_DIR = "job.json", "log.txt", "out", "plan"
JOB_SCHEMA = "myopenfund-mcp/backtest-job/v1"
RUN_ID = re.compile(rf"([0-9a-f]{{{PLAN_ID_CHARS}}})-([1-9][0-9]{{0,5}})")
_CLIENT = re.compile(r"[0-9a-f]{32}")
_ACTIVE = re.compile(rf"(local|[0-9a-f]{{32}})\.({RUN_ID.pattern})")

TIMED_OUT = "the test was stopped: it ran past this server's time limit of {s} s (MOF_BACKTEST_TIMEOUT_S)"
STOPPED = "the test was stopped because the server shut down (quitting the application stops it too); run the plan again"
INTERRUPTED = "the test ended without finishing (its process was killed, or the machine stopped); run the plan again"
NO_STATUS = "the test ended before it began (exit code {code}); the server's owner finds why in the run's log"


def child_env(env: Mapping[str, str]) -> dict[str, str]:
    """The environment of a run: ``CHILD_ENV`` and nothing else of ``env``."""
    kept = {name: value for name, value in env.items() if name.upper() in CHILD_ENV}
    # `python -m` would look for modules in the working folder first; also for the workers the run starts
    return {**kept, "PYTHONSAFEPATH": "1", "PYTHONUNBUFFERED": "1"}


def quant_lab_status(folder: Path) -> dict[str, Any]:
    """quant-lab's own reading of a run directory: a run whose process died reads as failed."""
    from quant_lab.backtest.jobs import observed_status

    return observed_status(folder)


def quant_lab_up_to_date(folder: Path, ledger: Path) -> bool:
    """Whether a completed run would answer the same today: the ledger holds as many tries as the run counted, of its
    idea (the bar a result must clear grows with them) and in all (the answer says how many there were, and whether it
    was the first). False when either cannot be read."""
    from quant_lab.backtest.result import load_strategy_result
    from quant_lab.backtest.search import SearchLedger, family_variant_keys
    from quant_lab.errors import QuantLabError

    try:
        counts = (load_strategy_result(folder / "result.json").search or {}).get("counts")
        if not counts:
            return False
        entries = SearchLedger(ledger).entries()
        return (len(family_variant_keys(entries, counts["family"])) == counts["family_variants"]
                and len(family_variant_keys(entries, None)) == counts["ledger_variants"])
    except (QuantLabError, OSError, ValueError, KeyError) as exc:
        log.warning("backtest: the tries counted by a run could not be read (%s)", type(exc).__name__)
        return False


def lock_held(path: Path) -> bool | None:
    """Whether a live process holds the lock of an ``active`` file; None when this system cannot tell."""
    if fcntl is None:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:  # no locks on this file system
        return None
    else:
        return False
    finally:
        os.close(fd)


def _kill_group(pid: int) -> None:
    """Kill a run's process group. The caller knows that the group still has a member (its leader not yet waited
    for, or the lock held), so the number cannot have become another program's."""
    if pid > 1 and pid != os.getpgrp():
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


def read_json(path: Path) -> dict[str, Any]:
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


@dataclass
class _Job:
    """A run this server started."""

    name: str
    folder: Path
    process: subprocess.Popen
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


class JobPool:
    """The processes of every client's runs. One per server, closed with it (``stop_all``)."""

    def __init__(self, root: str | Path, *, concurrency: int = 1, timeout_s: float = 3600,
                 keep_days: int = 0, command: Sequence[str] = COMMAND, env: Mapping[str, str] | None = None):
        self.root = Path(root).resolve()
        self.concurrency = concurrency
        self.timeout_s = timeout_s
        self.keep_days = keep_days
        self._pruned = -PRUNE_EVERY_S
        self.command = tuple(command)
        self._env = env
        self._jobs: dict[str, _Job] = {}
        self._followed: set[str] = set()  # runs of a server that is gone, whose time limit is kept here
        self._closed = threading.Event()
        if real_dir(self.root, self.active):
            with self.guard():
                self.going_on()

    @property
    def active(self) -> Path:
        return self.root / "active"

    @contextlib.contextmanager
    def guard(self) -> Iterator[None]:
        """Held from counting the runs to starting one: two calls cannot take the same place."""
        with folder_lock(make_dir(self.root, self.active)):
            yield

    def is_live(self, name: str) -> bool:
        if name in self._jobs:
            return True
        path = self.active / name
        held = lock_held(path)
        return time.time() < _deadline(read_json(path)) if held is None else held

    def going_on(self) -> list[str]:
        """The runs going on; the files of dead ones are removed. The guard is held."""
        live = []
        for path in sorted(self.active.iterdir()):
            if _ACTIVE.fullmatch(path.name) is None:
                continue
            if not self.is_live(path.name):
                path.unlink(missing_ok=True)
                continue
            live.append(path.name)
            if path.name not in self._jobs and path.name not in self._followed and fcntl is not None:
                self._followed.add(path.name)
                threading.Thread(target=self._follow, args=(path.name,), daemon=True,
                                 name="backtest-follow").start()
        return live

    def prune_if_due(self) -> None:
        """``prune``, once a day at most."""
        if self.keep_days and time.monotonic() - self._pruned >= PRUNE_EVERY_S:
            self._pruned = time.monotonic()
            with _suppress_os_errors("removing old plans and runs"):
                self.prune()

    def prune(self) -> None:
        """Remove the runs, then the plans and the stopped reads, not used for ``keep_days`` days (0: none), every
        client's. A run going on and its plan stay, a plan stays as long as one of its runs, and the count of tries
        always stays. No run starts meanwhile."""
        if not self.keep_days or not real_dir(self.root, self.root):
            return
        before = time.time() - self.keep_days * 86_400
        clients = self.root / "clients"
        stores = [PlanStore(self.root, None)]
        for folder in clients.iterdir() if real_dir(self.root, clients) else ():
            if _CLIENT.fullmatch(folder.name):
                stores.append(PlanStore.of_key(self.root, folder.name))
        with self.guard():
            live = set(self.going_on())
            for store in stores:
                used = set()
                for run in _folders(self.root, store.runs, RUN_ID):
                    if f"{store.key}.{run.name}" in live or not _older(run / JOB_FILE, before):
                        used.add(run.name.rpartition("-")[0])
                    else:
                        shutil.rmtree(run, ignore_errors=True)
                if real_dir(self.root, store.plans):
                    with folder_lock(store.plans):
                        for plan in _folders(self.root, store.plans, PLAN_ID):
                            if plan.name not in used and _older(plan / PLAN_FILE, before):
                                shutil.rmtree(plan, ignore_errors=True)
                for read in _folders(self.root, store.reads, READ_ID):
                    if not lock_held(read / READ_LOCK) and _older(read / READ_FILE, before):
                        shutil.rmtree(read, ignore_errors=True)
                if real_dir(self.root, store.asks):
                    for ask in store.asks.iterdir():
                        if _older(ask, before):
                            ask.unlink(missing_ok=True)
                store.drop_unused_prices()

    def check_open(self) -> None:
        if self._closed.is_set():
            raise tool_error(BACKTEST_BUSY, "the server is shutting down: call again once it is back")

    def launch(self, name: str, arguments: Sequence[str], folder: Path, job: dict[str, Any]) -> None:
        """Start a run in its new, empty ``folder``. The guard is held and a place is free."""
        active = self.active / name
        fd = os.open(active, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            inherited: tuple[int, ...] = ()
            if fcntl is not None:
                with contextlib.suppress(OSError):  # a file system without locks: as on Windows
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    inherited = (fd,)
            write_json(folder / JOB_FILE, job)
            entry = {"deadline": time.time() + self.timeout_s, "timeout_s": self.timeout_s}
            _write_fd(fd, entry)
            new_group: dict[str, Any] = {"start_new_session": True, "pass_fds": inherited}
            if sys.platform == "win32":
                new_group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
            with (folder / LOG_FILE).open("wb") as out:
                process = subprocess.Popen([*self.command, *arguments], stdin=subprocess.DEVNULL, stdout=out,
                                           stderr=subprocess.STDOUT, cwd=folder,
                                           env=child_env(os.environ if self._env is None else self._env),
                                           **new_group)
        except BaseException:
            active.unlink(missing_ok=True)
            raise
        else:
            with _suppress_os_errors("writing the process number of a run"):  # it runs: it must be followed
                _write_fd(fd, {**entry, "pid": process.pid})
        finally:
            os.close(fd)  # the run's own copy keeps the lock
        one = _Job(name, folder, process)
        self._jobs[name] = one
        one.thread = threading.Thread(target=self._watch, args=(one,), daemon=True, name="backtest-watch")
        one.thread.start()

    def stop_all(self) -> None:
        """Stop every run this server started, with its workers, and start no other. The runs another server
        started, or one that is gone, are left to it or to their time limit."""
        self._closed.set()
        with _suppress_os_errors("waiting for a start in progress"):
            if real_dir(self.root, self.active):
                with self.guard():  # a start in progress ends first, so its run is stopped too
                    pass
        jobs = list(self._jobs.values())
        for job in jobs:
            job.stop.set()
        for job in jobs:
            job.thread.join(STOP_WAIT_S)
            if job.thread.is_alive():
                log.warning("backtest run %s did not stop in time", job.folder.name)

    close = stop_all  # what the server calls on the things it owns

    # --- threads ------------------------------------------------------------------------------------------

    def _watch(self, job: _Job) -> None:
        """Follow one run of this server to its end: time limit, shutdown, leftovers, how it ended."""
        limit = time.monotonic() + self.timeout_s
        reason = "exit"
        while not _exited(job.process):
            if job.stop.is_set() or time.monotonic() >= limit:
                reason = "stopped" if job.stop.is_set() else "timeout"
                # written first: from the kill on, no reader may take the run for one that died by itself
                self._note_end(job.folder, reason, None)
                self._kill(job)
                break
            job.stop.wait(POLL_S)
        if reason == "exit":
            self._leftovers(job)
        with contextlib.suppress(subprocess.TimeoutExpired):
            job.process.wait(STOP_WAIT_S)
        self._note_end(job.folder, reason, job.process.returncode)
        with _suppress_os_errors("removing the mark of a run"):
            (self.active / job.name).unlink(missing_ok=True)
        self._jobs.pop(job.name, None)
        log.info("backtest run %s ended: %s, exit code %s", job.folder.name, reason, job.process.returncode)

    def _leftovers(self, job: _Job) -> None:
        """Kill what a run that ended by itself left in its group. The leader is not waited for yet, so the
        group's number is still its own."""
        if sys.platform == "win32":
            return
        until = time.monotonic() + LEFTOVER_GRACE_S
        while lock_held(self.active / job.name) and time.monotonic() < until and not job.stop.is_set():
            time.sleep(POLL_S / 4)
        if job.process.returncode is None or lock_held(self.active / job.name):
            _kill_group(job.process.pid)

    @staticmethod
    def _kill(job: _Job) -> None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(job.process.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        elif job.process.returncode is None:
            _kill_group(job.process.pid)

    def _follow(self, name: str) -> None:
        """Keep the time limit of a run whose server may be gone. Both servers may see the limit pass: they do
        the same thing."""
        path = self.active / name
        key, run_id = _ACTIVE.fullmatch(name).group(1, 2)
        folder = client_base(self.root, key) / "runs" / run_id
        while not self._closed.wait(POLL_S * 5):
            if not lock_held(path):
                break
            entry = read_json(path)
            if time.time() >= _deadline(entry):
                self._note_end(folder, "timeout", None)
                pid = entry.get("pid")
                if type(pid) is int and lock_held(path):
                    _kill_group(pid)
        self._followed.discard(name)

    @staticmethod
    def _note_end(folder: Path, reason: str, exit_code: int | None) -> None:
        with _suppress_os_errors("writing how a run ended"):
            job = read_json(folder / JOB_FILE)
            if job:
                write_json(folder / JOB_FILE, {**job, "ended": {"reason": reason, "exit_code": exit_code}})


def _exited(process: subprocess.Popen) -> bool:
    """Whether the process has ended, without collecting it where the system allows: until it is collected its
    number, which names its group, is not given to another."""
    if process.returncode is None and hasattr(os, "waitid"):
        with contextlib.suppress(ChildProcessError):
            return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    return process.poll() is not None


@contextlib.contextmanager
def _suppress_os_errors(what: str) -> Iterator[None]:
    """A thread that follows a run never dies of a full or missing disk; the class only is logged."""
    try:
        yield
    except OSError as exc:
        log.warning("backtest: %s failed (%s)", what, type(exc).__name__)


def _write_fd(fd: int, body: dict[str, Any]) -> None:
    """Rewrite an ``active`` file in place: replacing it would leave its lock on the old file."""
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, json.dumps(body).encode("utf-8"))


def _folders(root: Path, parent: Path, name: re.Pattern[str]) -> list[Path]:
    """The folders of ``parent`` with such a name, links left out."""
    if not real_dir(root, parent):
        return []
    return [entry for entry in parent.iterdir() if name.fullmatch(entry.name) and real_dir(root, entry)]


def _older(file: Path, before: float) -> bool:
    """Whether a folder was last used before an instant; one without its file, by its own date."""
    for path in (file, file.parent):
        with contextlib.suppress(OSError):
            return path.stat().st_mtime < before
    return False


def _deadline(entry: Mapping[str, Any]) -> float:
    """The time limit of an ``active`` file; 0 (passed) when it is unreadable."""
    value = entry.get("deadline")
    return float(value) if isinstance(value, int | float) else 0.0


def unknown_run() -> ToolError:
    return tool_error(UNKNOWN_RUN, "no run with this run_id: use the run_id backtest_run returned")


class JobRunner:
    """One client's runs: ``store`` is its tree, so another client's run is unknown here. Light: the tools make
    one per call, on the server's one ``pool``. The methods read and write files: call them in a worker thread."""

    def __init__(self, store: PlanStore, pool: JobPool,
                 *, read_status: Callable[[Path], Mapping[str, Any]] = quant_lab_status,
                 up_to_date: Callable[[Path, Path], bool] = quant_lab_up_to_date):
        self.store = store
        self.pool = pool
        self._read_status = read_status
        self._up_to_date = up_to_date

    def start(self, plan: Plan) -> str:
        """Start the plan and return its ``run_id``. A plan already running from the same sheet is that run; one
        already completed too, as long as no other test was tried since: its result would be the same. Run again
        otherwise, which adds no try. ``[backtest_busy]`` when every place is taken."""
        shown = plan
        plan = self.store.get(plan.plan_id)  # this client's own, its files checked
        if plan.files != shown.files:  # another ``brief`` or label was saved under the same id meanwhile
            raise plan_changed()
        sheet = file_sha256(plan.sheet)
        patience = time.monotonic() + BUSY_WAIT_S
        while True:
            with self.pool.guard():
                self.pool.check_open()
                numbers = self._numbers(plan.plan_id)
                for number in reversed(numbers):
                    run_id = f"{plan.plan_id}-{number}"
                    if read_json(self.store.runs / run_id / JOB_FILE).get("sheet_sha256") != sheet:
                        continue
                    state = self.status(run_id)["state"]
                    if state == "running" or (state == "completed"
                                              and self._up_to_date(self.out_dir(run_id), self.store.ledger)):
                        return run_id
                if len(self.pool.going_on()) < self.pool.concurrency:
                    return self._launch(plan, sheet, f"{plan.plan_id}-{max(numbers, default=0) + 1}")
            if time.monotonic() >= patience:
                raise tool_error(BACKTEST_BUSY, f"this server runs {self.pool.concurrency} backtest(s) at a time "
                                                "and none is free: wait for the current one to end, then call "
                                                "again")
            time.sleep(POLL_S)

    def status(self, run_id: str) -> dict[str, Any]:
        """How the run is going. ``state``: running, completed or failed; ``reason`` of a failure: failed (the
        test's own error), timeout, stopped (server shutdown) or interrupted (its process died)."""
        folder = self._folder(run_id)
        live = self.pool.is_live(f"{self.store.key}.{run_id}")  # before the files: they are final once it is not
        job = read_json(folder / JOB_FILE)
        ended = job.get("ended") or {}
        engine = self._engine(folder / OUT_DIR)
        state, reason, error = "running", None, None
        if engine.get("state") == "completed":  # its results are written, whatever ended the process
            state = "completed"
        elif ended.get("reason") in ("timeout", "stopped"):
            state, reason = "failed", ended["reason"]
            error = STOPPED if reason == "stopped" else TIMED_OUT.format(s=f"{job.get('timeout_s', 0):g}")
        elif engine.get("state") == "failed":
            state = "failed"
            reason, error = (("interrupted", INTERRUPTED) if "written_state" in engine
                             else ("failed", engine.get("error")))
        elif not live:
            state, reason, error = "failed", "interrupted", INTERRUPTED
            if not engine and ended.get("exit_code") is not None:
                reason, error = "failed", NO_STATUS.format(code=ended["exit_code"])
        return {"run_id": run_id, "plan_id": run_id.rpartition("-")[0], "state": state,
                "phase": engine.get("phase", "starting"), "done": engine.get("done", 0),
                "total": engine.get("total", 0), "reason": reason, "error": error,
                "started_at": job.get("started_at")}

    def runs_of(self, plan_id: str) -> list[str]:
        """The runs of a plan of this client, oldest first."""
        return [f"{plan_id}-{number}" for number in self._numbers(plan_id)]

    def out_dir(self, run_id: str) -> Path:
        """quant-lab's run directory of this client's run (the short answer and the report read it)."""
        return self._folder(run_id) / OUT_DIR

    def stop_all(self) -> None:
        """Stop the server's runs, every client's: for its shutdown (``JobPool.stop_all``)."""
        self.pool.stop_all()

    def _folder(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or RUN_ID.fullmatch(run_id) is None:
            raise unknown_run()
        folder = self.store.runs / run_id
        if not real_dir(self.store.root, folder):
            raise unknown_run()
        return folder

    def _numbers(self, plan_id: str) -> list[int]:
        if not real_dir(self.store.root, self.store.runs):
            return []
        found = (RUN_ID.fullmatch(entry.name) for entry in self.store.runs.iterdir())
        return sorted(int(m.group(2)) for m in found if m and m.group(1) == plan_id)

    def _engine(self, out: Path) -> Mapping[str, Any]:
        """quant-lab's status, empty while there is none (a run just started, or that never began)."""
        if not (out / "status.json").exists():
            return {}
        try:
            return self._read_status(out)
        except ImportError:
            raise
        except Exception as exc:  # noqa: BLE001 -- an unreadable status is no status; the class only is logged
            log.warning("backtest: the status of a run could not be read (%s)", type(exc).__name__)
            return {}

    def _own_plan(self, plan: Plan, folder: Path) -> Path:
        """The sheet and the prices agreed to, in the run's own folder; its sheet. Checked once there: what runs is
        what was shown, whatever happens to the plan meanwhile."""
        try:
            for name, digest in plan.files.items():
                target = folder / PLAN_DIR / Path(name).relative_to(DATA_DIR)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                link_or_copy(plan.folder / name, target)
                if file_sha256(target) != digest:
                    raise plan_changed()
        except OSError as exc:
            log.warning("backtest: the files of a plan could not be read (%s)", type(exc).__name__)
            raise plan_changed() from None
        return folder / PLAN_DIR / SHEET_FILE

    def _launch(self, plan: Plan, sheet: str, run_id: str) -> str:
        folder = make_dir(self.store.root, self.store.runs) / run_id
        folder.mkdir(mode=0o700)
        job = {"schema": JOB_SCHEMA, "run_id": run_id, "plan_id": plan.plan_id, "sheet_sha256": sheet,
               "started_at": datetime.now(UTC).isoformat(), "timeout_s": self.pool.timeout_s}
        try:
            sheet_file = self._own_plan(plan, folder)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        arguments = ["backtest", "run", str(sheet_file), "--out", str(folder / OUT_DIR),
                     "--ledger", str(self.store.ledger), "--degraded-ok"]
        try:
            self.pool.launch(f"{self.store.key}.{run_id}", arguments, folder, job)
        except OSError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            log.error("backtest: a run could not be started (%s)", type(exc).__name__)
            raise tool_error(BACKEND_UNAVAILABLE, "the test could not be started on this server") from None
        log.info("backtest run %s started", run_id)
        return run_id
