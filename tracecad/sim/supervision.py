"""Run work in processes that end on time, together with the solvers they started.

Each worker measures how long its work took. That alone decides whether the work was in time,
however late the coordinator reads it. The worker also leads a process group, and a guard thread
ends the whole group when the work overruns or the coordinator is gone.

This has two limits. While C code holds a worker's interpreter lock, its guard cannot act. The
coordinator then ends the group soon after the limit; if it is gone too, the group lives until
that code returns. And containers are not part of the group. Once its worker is killed, only the
CPU limit that the kernel keeps for its container bounds the solver of an imported model.
"""

import multiprocessing
import os
import shutil
import signal
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from multiprocessing.connection import Connection, wait
from typing import Any, Literal

_START_LIMIT_S = 60.0
_GUARD_PERIOD_S = 0.05
_GUARD_GRACE_S = 2.0
_EXIT_GRACE_S = 1.0


@dataclass(frozen=True)
class Ending:
    """How the work on one item ended: with a reply, or with the reason why there is none."""

    item: Any
    elapsed_s: float
    reply: Any = None
    failure: Literal["timeout", "error"] | None = None
    reason: str = ""


def supervise(work: Callable[[Any], Any], items: Sequence[Any], workers: int, timeout_s: float) -> Iterator[Ending]:
    """Yield the endings as they arrive; closing the iterator ends every worker.

    The workers import `work`, which must not return None. `timeout_s` bounds the work on one
    item, without the start of its worker.
    """
    waiting, busy, idle = deque(items), [], []
    try:
        while waiting or busy:
            while waiting and len(busy) < workers:
                worker = idle.pop() if idle else _Worker(work, timeout_s)
                worker.assign(waiting.popleft())
                busy.append(worker)
            wait([worker.link for worker in busy], max(0.0, min(worker.deadline for worker in busy) - time.monotonic()))
            for worker in tuple(busy):
                ending = worker.advance()
                if ending is None:
                    continue
                if ending.failure:
                    worker.end()
                else:
                    idle.append(worker)
                busy.remove(worker)
                yield ending
    finally:
        for worker in (*busy, *idle):
            worker.end()


class _Worker:
    """The coordinator's side of a process that works on one item at a time."""

    def __init__(self, work: Callable[[Any], Any], timeout_s: float):
        context = multiprocessing.get_context("spawn")
        self.link, link = context.Pipe()
        # Nothing is ever sent here: the guard sees this end close when the coordinator ends, however it ends.
        lifeline, self._lifeline = context.Pipe(duplex=False)
        self._timeout_s = timeout_s
        self._scratch = tempfile.TemporaryDirectory(prefix="trace-matrix-", ignore_cleanup_errors=True)
        self._process = context.Process(target=_serve, args=(work, link, lifeline, self._scratch.name, timeout_s), daemon=True)
        self._process.start()
        link.close()
        lifeline.close()

    def assign(self, item: Any) -> None:
        self._item, self._assigned = item, time.monotonic()
        self.deadline = self._assigned + _START_LIMIT_S
        with suppress(OSError):  # A dead worker is reported when its link reads as closed.
            self.link.send(item)

    def advance(self) -> Ending | None:
        """Return the ending once the item is over, whichever way."""
        if self.link.poll():  # What the worker has said counts more than the time that has passed since.
            return self._read()
        if time.monotonic() < self.deadline:
            return None
        return self._failed("no answer from its worker")

    def end(self) -> None:
        """Kill everything that the worker started and remove what it left."""
        try:
            os.killpg(self._process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            self._process.kill()  # It has not made its own group yet, or nothing of the group is left.
        self._process.join()
        self.link.close()
        self._lifeline.close()
        self._scratch.cleanup()

    def _read(self) -> Ending | None:
        try:
            elapsed_s, reply = self.link.recv()
        except (EOFError, OSError):
            self._process.join(_EXIT_GRACE_S)
            code = self._process.exitcode
            how = signal.Signals(-code).name if code is not None and code < 0 else f"exit code {code}"
            return self._failed(f"its worker ended early with {how}")
        if elapsed_s > self._timeout_s:
            return Ending(self._item, elapsed_s, failure="timeout", reason=f"no result within the case limit of {self._timeout_s:g} s")
        if reply is None:  # The work has begun.
            self.deadline = time.monotonic() + self._timeout_s + _GUARD_GRACE_S
            return None
        return Ending(self._item, elapsed_s, reply)

    def _failed(self, reason: str) -> Ending:
        """End an item whose work nobody has measured, so that no limit can be said to be exceeded."""
        return Ending(self._item, time.monotonic() - self._assigned, failure="error", reason=reason)


class _Guard(threading.Thread):
    """Measure the work on each item, and end this process group when it overruns or the coordinator is gone."""

    def __init__(self, link: Connection, lifeline: Connection, scratch: str, timeout_s: float):
        super().__init__(daemon=True)
        self._link, self._lifeline, self._scratch, self._timeout_s = link, lifeline, scratch, timeout_s
        self._lock = threading.Lock()
        self._began: float | None = None

    def begin(self) -> None:
        with self._lock:
            self._tell(0.0)
            self._began = time.monotonic()

    def finish(self, reply: Any) -> None:
        with self._lock:  # Otherwise the guard could end work that this measurement finds in time.
            elapsed_s, self._began = time.monotonic() - self._began, None
            self._tell(elapsed_s, reply)

    def run(self) -> None:
        while not self._lifeline.poll(_GUARD_PERIOD_S):
            with self._lock:
                elapsed_s = 0.0 if self._began is None else time.monotonic() - self._began
                if elapsed_s > self._timeout_s:
                    self._tell(elapsed_s)
                    os.killpg(0, signal.SIGKILL)
        shutil.rmtree(self._scratch, ignore_errors=True)  # The coordinator can no longer do it.
        os.killpg(0, signal.SIGKILL)

    def _tell(self, elapsed_s: float, reply: Any = None) -> None:
        with suppress(OSError):  # Without a coordinator, `run` ends this process.
            self._link.send((elapsed_s, reply))


def _serve(work: Callable[[Any], Any], link: Connection, lifeline: Connection, scratch: str, timeout_s: float) -> None:
    """Work on the items that arrive until the coordinator ends this process or is gone."""
    os.setsid()
    os.environ["TMPDIR"] = tempfile.tempdir = scratch
    guard = _Guard(link, lifeline, scratch, timeout_s)
    guard.start()
    while True:
        try:
            item = link.recv()
        except (EOFError, OSError):
            break
        guard.begin()
        guard.finish(work(item))
    guard.join()  # It cleans up and ends this process.
