"""The backtest folder: one folder per plan, one tree per client.

::

    <MOF_BACKTEST_DIR>/
      local/                    over stdio: the local user
      clients/<hash of the id>/ over HTTP: one tree per client, never named after what a client sent
        reads/<read_id>/        prices being read, until a plan holds them (prepare.py)
        asks/<id>.json          the answer to a call that did not wait for its read (prepare.py)
        parts/                  the instruments read today, for the next list (prepare.py)
        prices/<sha256>         the files of the plans, each stored once (hard links)
        plans/<plan_id>/        plan.json, data/ (the frozen prices, and the sheet that names them)
        runs/<run_id>/          one folder per run (jobs.py)
        ledger/                 the count of tries of this client
      active/                   the runs going on, all clients together (jobs.py)

A plan is what the person was shown: the sheet and the prices it runs on, both frozen. ``plan_id`` is a hash of
the two, so another sheet or other prices are another plan; what the sheet's hash leaves out on purpose (label,
description, ``brief``) is covered by the file hashes of ``plan.json``, checked at every read.

A client reads its own tree only. An id is looked up in that tree and nowhere else, and an id that is malformed,
unknown or another client's gets the same words: the answer never tells that a plan exists. No path below the
root goes through a symbolic link."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken

from ..config import Settings
from ..errors import FILE_NOT_ALLOWED, INVALID_ARGUMENT, NOT_FOUND, PLAN_CHANGED, UNKNOWN_PLAN, tool_error

try:
    import fcntl
except ImportError:  # Windows: writers of one process only are serialised
    fcntl = None

PLAN_FILE = "plan.json"
SHEET_FILE = "sheet.yaml"
DATA_DIR = "data"
PLAN_SCHEMA = "myopenfund-mcp/backtest-plan/v1"
#: a plan id is this many characters of a sha256
PLAN_ID_CHARS = 16
PLAN_ID = re.compile(rf"[0-9a-f]{{{PLAN_ID_CHARS}}}")
READ_ID = re.compile(r"read-[0-9a-f]{16}")
READ_FILE, READ_LOCK = "read.json", ".reading"
#: the file whose lock serialises the writers of a folder
LOCK_FILE = ".lock"
#: over HTTP, the sub-folder of the data folder that every client reads
SHARED = "shared"
PRICE_FILES = frozenset({".csv", ".parquet"})
#: folders are the server's alone: they hold a person's ideas and, over HTTP, several clients'
DIR_MODE = 0o700


def plan_id_of(sheet_hash: str, frozen_sha256: str) -> str:
    """The first 16 hex digits of sha256(sheet hash + frozen sha256)."""
    return hashlib.sha256((sheet_hash + frozen_sha256).encode("utf-8")).hexdigest()[:PLAN_ID_CHARS]


def client_key(client: str | None) -> str:
    """The folder name of a client: ``local`` over stdio (None), else a hash of its id. An id may be ``..`` or
    differ from another by case only, which is one folder on some systems; a hash is neither."""
    if client is None:
        return "local"
    if not client:
        raise ValueError("an HTTP client has a non-empty id")
    return hashlib.sha256(client.encode("utf-8")).hexdigest()[:32]


def client_base(root: Path, key: str) -> Path:
    """The tree of the client whose ``client_key`` is ``key``."""
    return root / "local" if key == "local" else root / "clients" / key


def real_dir(root: Path, path: Path) -> bool:
    """Whether ``path`` is a folder below ``root`` reached without a symbolic link (``root`` itself may be one:
    that is the owner's choice)."""
    here = root
    for part in path.relative_to(root).parts:
        here = here / part
        try:
            if not stat.S_ISDIR(here.lstat().st_mode):
                return False
        except OSError:
            return False
    return True


def make_dir(root: Path, path: Path) -> Path:
    """Create ``path`` below ``root``, private to the server; refuse one reached through a link."""
    root.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    here = root
    for part in path.relative_to(root).parts:
        here = here / part
        here.mkdir(mode=DIR_MODE, exist_ok=True)
    if not real_dir(root, path):
        raise OSError("a folder of MOF_BACKTEST_DIR is a symbolic link")
    return path


def writable_root(path: str | Path) -> Path:
    """The backtest folder, created, and written to once: OSError when it cannot keep a plan, a run or a try."""
    root = Path(path).resolve()
    make_dir(root, root)
    with tempfile.NamedTemporaryFile(dir=root, prefix=".new-"):
        return root


def write_json(path: Path, body: Mapping[str, Any]) -> None:
    """Write ``path`` whole or not at all: a reader never sees half a file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(body, f, ensure_ascii=False, sort_keys=True, indent=2)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


_THREADS = threading.RLock()  # again by the same thread: pruning holds the runs' lock, then the plans'


@contextmanager
def folder_lock(folder: Path) -> Iterator[None]:
    """One writer of ``folder`` at a time, over the threads of this server and the servers sharing the disk
    (Claude Desktop may start two). Held for short steps only, never while a backtest runs."""
    with _THREADS:
        fd = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def file_sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def link_or_copy(source: Path, target: Path) -> None:
    """``target`` with the content of ``source``: the same file when the disk allows it. Neither is written to
    afterwards: files here are replaced, never changed in place."""
    try:
        os.link(source, target, follow_symlinks=False)
    except (OSError, NotImplementedError):
        shutil.copyfile(source, target, follow_symlinks=False)


def _files(folder: Path, prefix: str = "") -> Iterator[tuple[str, Path]]:
    """Every file below ``folder`` as (posix path relative to it, path); a link, a pipe or a device is a
    ValueError: what it holds is not in the folder."""
    with os.scandir(folder) as entries:
        for entry in sorted(entries, key=lambda e: e.name):
            if entry.is_dir(follow_symlinks=False):
                yield from _files(Path(entry.path), f"{prefix}{entry.name}/")
            elif entry.is_file(follow_symlinks=False):
                yield prefix + entry.name, Path(entry.path)
            else:
                raise ValueError(f"{prefix}{entry.name} is not a plain file")


def _hashes(folder: Path) -> dict[str, str]:
    """The sha256 of the sheet and of every data file of a plan's folder."""
    if not real_dir(folder, folder / DATA_DIR):
        raise ValueError("not a plan's folder")
    return {f"{DATA_DIR}/{name}": file_sha256(path) for name, path in _files(folder / DATA_DIR)}


@dataclass(frozen=True)
class Plan:
    """A plan as stored. ``details``: what the tools keep with it (the recap, the coverage), JSON values."""

    plan_id: str
    idea_id: str
    sheet_hash: str
    frozen_sha256: str
    created_at: str
    folder: Path
    files: Mapping[str, str] = field(repr=False)
    details: Mapping[str, Any] = field(repr=False)

    @property
    def sheet(self) -> Path:
        """Beside the prices: a sheet names its files relative to its own folder."""
        return self.data / SHEET_FILE

    @property
    def files_hash(self) -> str:
        """What the plan holds, in one value: the sheet with its label and ``brief``, and the prices."""
        return hashlib.sha256(json.dumps(dict(self.files), sort_keys=True).encode("utf-8")).hexdigest()

    @property
    def data(self) -> Path:
        """The folder quant-lab froze the prices in, with the sheet."""
        return self.folder / DATA_DIR


def plan_changed() -> ToolError:
    return tool_error(PLAN_CHANGED, "this plan is not the one that was shown: prepare the backtest again and show "
                                    "the new recap")


def unknown_plan() -> ToolError:
    return tool_error(UNKNOWN_PLAN, "no plan with this plan_id: prepare the backtest again and use the plan_id "
                                    "it returns")


class PlanStore:
    """The plans of one client: None is the local user (stdio), else the HTTP client's id."""

    def __init__(self, root: str | Path, client: str | None):
        self.root = Path(root).resolve()
        self.client = client
        self.key = client_key(client)
        self.base = client_base(self.root, self.key)

    @classmethod
    def of_key(cls, root: Path, key: str) -> PlanStore:
        """The tree of an HTTP client known by its folder only, for the server's own upkeep."""
        store = cls(root, None)
        store.key, store.base = key, client_base(store.root, key)
        return store

    @property
    def runs(self) -> Path:
        return self.base / "runs"

    @property
    def ledger(self) -> Path:
        """The folder quant-lab counts this client's tries in."""
        return self.base / "ledger"

    @property
    def prices(self) -> Path:
        return self.base / "prices"

    @property
    def reads(self) -> Path:
        return self.base / "reads"

    @property
    def asks(self) -> Path:
        return self.base / "asks"

    @property
    def plans(self) -> Path:
        return self.base / "plans"

    def save(self, sheet_text: str, sheet_hash: str, frozen: str | Path, frozen_sha256: str, *, idea_id: str,
             details: Mapping[str, Any] | None = None) -> Plan:
        """Copy the sheet and the folder ``frozen`` into a plan. The same content is the same plan, returned as
        it is; the same ``plan_id`` with another label, ``brief`` or ``details``, or with damaged files, is
        written again. ``frozen`` may be an earlier plan's ``data``: the sheet there is left out."""
        plan_id = plan_id_of(sheet_hash, frozen_sha256)
        plans = make_dir(self.root, self.plans)
        new = Path(tempfile.mkdtemp(dir=plans, prefix=".new-"))
        try:
            (new / DATA_DIR).mkdir(mode=DIR_MODE)
            (new / DATA_DIR / SHEET_FILE).write_text(sheet_text, encoding="utf-8", newline="\n")
            for name, path in _files(Path(frozen)):
                if name == SHEET_FILE:
                    continue
                target = new / DATA_DIR / name
                target.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
                self._place(path, target)
            body = {"schema": PLAN_SCHEMA, "plan_id": plan_id, "idea_id": idea_id, "sheet_hash": sheet_hash,
                    "frozen_sha256": frozen_sha256, "created_at": datetime.now(UTC).isoformat(),
                    "files": _hashes(new), "details": json.loads(json.dumps(dict(details or {})))}
            write_json(new / PLAN_FILE, body)
            with folder_lock(plans):
                try:
                    there = self.get(plan_id)
                except ToolError:
                    there = None
                if there is None or (there.files, there.idea_id, there.details) != (
                        body["files"], idea_id, body["details"]):
                    self._put(new, plans / plan_id)
                    there = self.get(plan_id)
                self.touch(there)
                return there
        finally:
            shutil.rmtree(new, ignore_errors=True)

    @staticmethod
    def touch(plan: Plan) -> None:
        """Mark a plan as used now: the newest of its idea, and not to be removed for its age."""
        with suppress(OSError):
            os.utime(plan.folder / PLAN_FILE)

    def _place(self, source: Path, target: Path) -> None:
        """Put a file in a plan, stored once whatever the number of plans that hold it. A stored file that no longer
        has its content is replaced, so one damaged plan does not damage the next."""
        folder = make_dir(self.root, self.prices)
        with folder_lock(folder):
            stored = folder / file_sha256(source)
            if not stored.is_file() or stored.is_symlink() or file_sha256(stored) != stored.name:
                new = folder / f".new-{stored.name}"
                shutil.copyfile(source, new, follow_symlinks=False)  # never a link to a file others may change
                os.replace(new, stored)
            link_or_copy(stored, target)
            if stored.stat().st_nlink == 1:  # the disk has no links: the plan holds its own copy
                stored.unlink()

    def drop_unused_prices(self) -> None:
        """Remove the stored files that no plan holds any more."""
        if real_dir(self.root, self.prices):
            with folder_lock(self.prices):
                for file in self.prices.iterdir():
                    if file.name != LOCK_FILE and file.lstat().st_nlink == 1:
                        file.unlink()

    @staticmethod
    def _put(new: Path, target: Path) -> None:
        """Move ``new`` to ``target``, whatever is there removed; the plans' lock is held."""
        old = Path(tempfile.mkdtemp(dir=target.parent, prefix=".old-"))
        try:
            if os.path.lexists(target):
                os.rename(target, old / "plan")
            os.rename(new, target)
        finally:
            shutil.rmtree(old, ignore_errors=True)

    def get(self, plan_id: str) -> Plan:
        """The plan, its files checked: ``[unknown_plan]`` or ``[plan_changed]``."""
        if not isinstance(plan_id, str) or PLAN_ID.fullmatch(plan_id) is None:
            raise unknown_plan()
        folder = self.plans / plan_id
        if not real_dir(self.root, folder):
            raise unknown_plan()
        plan = self._read(folder)
        if plan is None:
            raise plan_changed()
        try:
            same = _hashes(folder) == plan.files
        except (OSError, ValueError):
            same = False
        if not same:
            raise plan_changed()
        return plan

    def history(self) -> list[Plan]:
        """This client's plans, last used first, as their ``plan.json`` says: the files are not checked (``get``)."""
        if not real_dir(self.root, self.plans):
            return []
        found = []
        for entry in self.plans.iterdir():
            if PLAN_ID.fullmatch(entry.name) and real_dir(self.root, entry):
                plan = self._read(entry)
                if plan is not None:
                    with suppress(OSError):  # removed meanwhile
                        found.append(((entry / PLAN_FILE).stat().st_mtime_ns, plan))
        return [plan for _, plan in sorted(found, key=lambda f: f[0], reverse=True)]

    def latest(self, idea_id: str) -> Plan | None:
        """The newest plan of an idea whose files are as saved; None for a new idea, or when all are damaged. The
        id is only compared, never made into a path."""
        for plan in self.history():
            if plan.idea_id == idea_id:
                with suppress(ToolError):
                    return self.get(plan.plan_id)
        return None

    @staticmethod
    def _read(folder: Path) -> Plan | None:
        """``plan.json`` as a Plan, None when it is not the one written for this folder."""
        try:
            if not stat.S_ISREG((folder / PLAN_FILE).lstat().st_mode):
                return None
            body = json.loads((folder / PLAN_FILE).read_text(encoding="utf-8"))
            if body["schema"] != PLAN_SCHEMA or not folder.name == body["plan_id"] == plan_id_of(
                    body["sheet_hash"], body["frozen_sha256"]):
                return None
            return Plan(plan_id=body["plan_id"], idea_id=body["idea_id"], sheet_hash=body["sheet_hash"],
                        frozen_sha256=body["frozen_sha256"], created_at=body["created_at"], folder=folder,
                        files=body["files"], details=body["details"])
        except (OSError, ValueError, KeyError, TypeError):
            return None


def store_for(settings: Settings, token: AccessToken | None) -> PlanStore:
    """The caller's own plans. Over HTTP a call without a client is refused, never given the local tree."""
    if settings.transport == "http":
        if token is None or not token.client_id:
            raise unknown_plan()
        return PlanStore(settings.backtest_path(), token.client_id)
    return PlanStore(settings.backtest_path(), None)


def data_file(path: str, settings: Settings, client: str | None = None) -> Path:
    """The person's price file, resolved. A relative path is read from ``MOF_BACKTEST_DATA_DIR``.

    Over HTTP ``client`` reads two folders of it: the one named exactly after its id, and ``shared``. Links are
    followed first, and a file of the backtest folder is never read (it may lie inside: it holds every client's
    plans). A file that is missing, forbidden or not a price file gets the same words, so a client cannot look for
    files."""
    if settings.transport == "http":
        return _client_file(path, settings, client)
    folder = settings.backtest_data_dir
    refused = tool_error(NOT_FOUND, "no such file on this server's machine. If the person gave a name alone, pass that name "
                                 "alone; if they gave a path, ask them for the full path of the CSV or Parquet file")
    try:
        asked = Path(path).expanduser()
        if not asked.is_absolute():
            if folder is None:
                raise tool_error(INVALID_ARGUMENT, "give the full path of the file, starting at the root of the "
                                                   "disk")
            asked = Path(folder) / asked
        found = asked.resolve(strict=True)
        if not found.is_file():  # a folder, a pipe or a device
            raise refused
    except (OSError, ValueError, RuntimeError):  # missing, unreadable, a NUL in the name, a loop, no home
        raise refused from None
    return found


def _client_file(path: str, settings: Settings, client: str | None) -> Path:
    if settings.backtest_data_dir is None:
        raise tool_error(FILE_NOT_ALLOWED, "this server reads no price file: its owner has not set "
                                           "MOF_BACKTEST_DATA_DIR")
    data = Path(settings.backtest_data_dir)
    try:
        there = {entry.name for entry in data.iterdir()}
        # compared with the names on the disk: a disk that ignores case would give Alice the folder of alice, and
        # `..` is a client id too
        folders = [data / name for name in ((client,) if client != SHARED else ()) + (SHARED,) if name in there]
        own = Path(settings.backtest_path()).resolve()
        for asked in [folder / path for folder in folders] + [data / path]:
            with suppress(OSError, RuntimeError):
                found = asked.resolve(strict=True)
                if (any(found.is_relative_to(folder.resolve()) for folder in folders) and found.is_file()
                        and found.suffix.lower() in PRICE_FILES and not found.is_relative_to(own)):
                    return found
    except (OSError, ValueError):  # no such folder, a NUL in the name
        pass
    raise tool_error(FILE_NOT_ALLOWED, "no such price file for you on this server: pass its name alone, for a CSV or "
                                       "Parquet file of your own folder, or shared/ and its name")
