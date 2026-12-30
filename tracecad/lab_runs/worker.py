"""One offline scheduler per store. Web publishes requests in the existing per-project Lab databases."""

import fcntl
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .. import lab_results
from . import rows

_LOG = logging.getLogger(__name__)
POLL_SECONDS = 0.1


def _lock(store) -> Path:
    return Path(store.root) / "locks" / "sim-worker.lock"


def _read_version(path: Path) -> str | None:
    try:
        with path.open() as handle:
            version = handle.read(64)
        if re.fullmatch(r"missing|\d+(?:\.\d+)*", version):
            return version
    except (OSError, UnicodeError):
        pass
    return None


@contextmanager
def serving(store):
    from ..field_store import _solver

    version = _solver()
    path = _lock(store)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix(".writer").open("a") as writer:
        fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        beacon = path.with_suffix(".new")
        beacon.unlink(missing_ok=True)
        try:
            with beacon.open("x") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                handle.write(version)
                handle.flush()
                beacon.replace(path)
                yield
        finally:
            beacon.unlink(missing_ok=True)


def solver_version(store) -> str:
    """Field keys use the worker's last published version, including while it restarts."""
    from ..field_store import SolverUnknown

    path = _lock(store)
    if (version := _read_version(path) or _read_version(path.with_suffix(".version"))) is not None:
        return version
    raise SolverUnknown("The simulation worker has not reported its solver version. Try again.")


def available(store) -> bool:
    path = _lock(store)
    return _read_version(path) is not None and not rows._is_free(path)


@dataclass(frozen=True)
class _Member:
    user_id: str


def _accept(runs, name: str, run_id: str) -> None:
    from . import orders
    from .run import Run

    key = name, run_id
    with runs._lock:
        runs._starting.add(key)
    try:
        row = rows.reserve(runs.store, name, run_id, runs.owner)
        if not row:
            return
        try:
            order = orders.decode(runs.store, name, run_id, row["payload"])
            member = _Member(row["member"]) if row["member"] else None
            run = Run(order, member, row["max_seconds"], id=run_id, created=row["created"], has_row=True)
            if (run.request != row["request"] or order.kind != row["kind"] or order.source != row["source"]
                    or order.profile != row["profile"] or order.is_private):
                raise ValueError("simulation order mismatch")
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and "locked" not in str(error):
                raise
            rows.decoded(runs.store, name, run_id, runs.owner)
            rows.return_waiting(runs.store, name, {**row, "owner": runs.owner})
            return
        except (ValueError, KeyError, TypeError, OSError, RuntimeError, sqlite3.Error) as error:
            _LOG.warning("Cannot read simulation %s: %s", run_id, type(error).__name__)
            why = {"code": "INVALID", "text": "The queued simulation could not be loaded. Start it again."}
            rows.finish(runs.store, name, run_id, runs.owner,
                        {"state": "failed", "ended": time.time(), "reason": json.dumps(why)}, False)
            return
        rows.decoded(runs.store, name, run_id, runs.owner)
        runs._enter(run)
    finally:
        with runs._lock:
            runs._starting.discard(key)


class _Inbox:
    """Skip unchanged idle databases. An unclean exit releases the worker's lock and its run-owner lock."""

    def __init__(self, runs):
        self.runs = runs
        self.empty = {}

    def step(self) -> None:
        waiting = []
        for name in rows.projects(self.runs.store):
            try:
                path = rows.folder(self.runs.store, name) / "runs.sqlite3"
                if not path.is_file():
                    continue
                changed = path.stat().st_mtime_ns
                if self.empty.get(name) == changed:
                    continue
                pending = lab_results.read_rows(path, f"SELECT created, id, owner FROM runs WHERE on_server AND {rows.OPEN}",
                                                timeout=0.05)
                # A project may have been locked throughout startup, or a prior reservation lost its reader.
                for row in pending:
                    if row["owner"] != rows.QUEUE and not self.runs.owns(name, row["id"]):
                        self.runs.find(name, row["id"])
                if not pending and time.time_ns() - changed > 1_000_000_000:
                    self.empty[name] = changed
                waiting.extend((row["created"], name, row["id"]) for row in pending if row["owner"] == rows.QUEUE)
            except (OSError, ValueError, sqlite3.Error) as error:
                _LOG.warning("Cannot read orders of %s: %s", name, type(error).__name__)
        for _, name, run_id in sorted(waiting):
            try:
                _accept(self.runs, name, run_id)
            except (sqlite3.Error, OSError) as error:
                _LOG.warning("Cannot take simulation %s: %s", run_id, type(error).__name__)


def work(store) -> None:
    from .running import Runs

    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    runs = Runs(store)
    runs.offline = True
    with serving(store):
        runs.owner  # noqa: B018 - recover abandoned claims even if there are no new orders
        inbox = _Inbox(runs)
        while not stopping.is_set():
            inbox.step()
            stopping.wait(POLL_SECONDS)


if __name__ == "__main__":
    from ..store import Store

    root = Path(os.environ.get("TRACE_HOME", ".trace")).resolve()
    healthy = (sys.argv[1:] == ["--health"] and shutil.which("ngspice") and os.access(root, os.W_OK)
               and available(Store(root)))
    raise SystemExit(0 if healthy else 1)
