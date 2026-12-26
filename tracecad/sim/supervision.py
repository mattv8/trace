"""Run work in processes that end on time, together with the solvers they started.

Each worker measures how long its work took. That alone decides whether the work was in time,
however late the coordinator reads it. The worker also leads a process group, and a guard thread
ends the whole group when the work overruns or the coordinator is gone.

This has two limits. While C code holds a worker's interpreter lock, its guard cannot act. The
coordinator then ends the group soon after the limit; if it is gone too, the group lives until
that code returns. And containers are not part of the group. Once its worker is killed, only the
CPU limit that the kernel keeps for its container bounds the solver of an imported model.
"""

import math
import multiprocessing
import os
import shutil
import signal
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, suppress
from dataclasses import dataclass
from multiprocessing.connection import Connection, wait
from typing import Any, Literal, Self

_START_LIMIT_S = 60.0
_GUARD_PERIOD_S = 0.05
_GUARD_GRACE_S = 2.0
_EXIT_GRACE_S = 1.0
_LOST_IDLE = object()


@dataclass(frozen=True)
class Ending:
    """How the work on one item ended: with a reply, or with the reason why there is none."""

    item: Any
    elapsed_s: float
    reply: Any = None
    failure: Literal["timeout", "error"] | None = None
    reason: str = ""


class Crew:
    """Workers for one `work` function, started on demand and kept from one batch to the next."""

    def __init__(self, work: Callable[[Any], Any], workers: int, timeout_s: float):
        if type(workers) is not int or workers < 1:
            raise ValueError("workers must be a positive whole number")
        if type(timeout_s) is bool or not (math.isfinite(timeout_s) and timeout_s > 0):
            raise ValueError("the case limit must be a positive time")
        self.work, self.workers, self.timeout_s = work, workers, timeout_s
        self._busy: list[_Worker] = []
        self._idle: list[_Worker] = []
        self._running = False
        self._closed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def run(self, items: Sequence[Any]) -> Iterator[Ending]:
        """Yield the endings of `items` as they arrive; closing the iterator ends any busy workers."""
        self._require_ready()
        return self._run(deque(items))

    def close(self) -> None:
        """End every worker and remove its temporary files."""
        self._closed = True
        for group in (self._busy, self._idle):
            while group:
                group.pop().end()

    def _require_ready(self) -> None:
        if self._closed or self._running:
            raise RuntimeError("the crew is closed" if self._closed else "the crew is already running a batch")

    def _run(self, waiting: deque[Any]) -> Iterator[Ending]:
        self._require_ready()
        self._running = True
        try:
            while waiting or self._busy:
                while waiting and len(self._busy) < self.workers:
                    worker = self._acquire()
                    self._busy.append(worker)
                    worker.assign(waiting.popleft())
                wait([worker.link for worker in self._busy],
                     max(0.0, min(worker.deadline for worker in self._busy) - time.monotonic()))
                for worker in tuple(self._busy):
                    ending = worker.advance()
                    if ending is None:
                        continue
                    self._busy.remove(worker)
                    if ending is _LOST_IDLE:
                        waiting.appendleft(worker.item)
                        worker.end()
                        continue
                    if ending.failure:
                        worker.end()
                    else:
                        worker.reused = True
                        self._idle.append(worker)
                    yield ending
                    if self._closed:
                        raise RuntimeError("the crew is closed")
        finally:
            self._running = False
            while self._busy:
                self._busy.pop().end()

    def _acquire(self) -> "_Worker":
        while self._idle:
            worker = self._idle.pop()
            if worker.is_idle():
                return worker
            worker.end()
        return _Worker(self.work, self.timeout_s)


def supervise(work: Callable[[Any], Any], items: Sequence[Any], workers: int, timeout_s: float) -> Iterator[Ending]:
    """Yield the endings as they arrive; closing the iterator ends every worker.

    The workers import `work`, which must not return None. `timeout_s` bounds the work on one
    item, without the start of its worker.
    """
    with Crew(work, workers, timeout_s) as crew, closing(crew.run(items)) as endings:
        yield from endings


class _Worker:
    """The coordinator's side of a process that works on one item at a time."""

    def __init__(self, work: Callable[[Any], Any], timeout_s: float):
        context = multiprocessing.get_context("spawn")
        self.link, link = context.Pipe()
        # Nothing is ever sent here: the guard sees this end close when the coordinator ends, however it ends.
        lifeline, self._lifeline = context.Pipe(duplex=False)
        self.reused = False
        self._timeout_s = timeout_s
        self._begun = False
        self._ended = False
        self._scratch = tempfile.TemporaryDirectory(prefix="trace-matrix-", ignore_cleanup_errors=True)
        self._process = context.Process(target=_serve, args=(work, link, lifeline, self._scratch.name, timeout_s), daemon=True)
        try:
            self._process.start()
        except BaseException:
            for handle in (self.link, link, lifeline, self._lifeline):
                handle.close()
            self._scratch.cleanup()
            raise
        link.close()
        lifeline.close()

    def is_idle(self) -> bool:
        return not self._ended and self._process.is_alive() and not self.link.poll()

    def assign(self, item: Any) -> None:
        self.item, self._assigned = item, time.monotonic()
        self._begun = False
        self.deadline = self._assigned + _START_LIMIT_S
        with suppress(OSError):  # A dead worker is reported when its link reads as closed.
            self.link.send(item)

    def advance(self) -> Ending | object | None:
        """Return the ending once the item is over, whichever way."""
        while self.link.poll():  # What the worker has said counts more than the time that has passed since.
            ending = self._read()
            if ending is not None:
                return ending
        if time.monotonic() < self.deadline:
            return None
        return self._failed("no answer from its worker")

    def end(self) -> None:
        """Kill everything that the worker started and remove what it left."""
        if self._ended:
            return
        self._ended = True
        try:
            os.killpg(self._process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            self._process.kill()  # It has not made its own group yet, or nothing of the group is left.
        self._process.join()
        self.link.close()
        self._lifeline.close()
        self._scratch.cleanup()

    def _read(self) -> Ending | object | None:
        try:
            elapsed_s, reply = self.link.recv()
        except (EOFError, OSError):
            if self.reused and not self._begun:
                return _LOST_IDLE
            self._process.join(_EXIT_GRACE_S)
            code = self._process.exitcode
            how = signal.Signals(-code).name if code is not None and code < 0 else f"exit code {code}"
            return self._failed(f"its worker ended early with {how}")
        if elapsed_s > self._timeout_s:
            return Ending(self.item, elapsed_s, failure="timeout",
                          reason=f"no result within the case limit of {self._timeout_s:g} s")
        if reply is None:  # The work has begun.
            self._begun = True
            self.deadline = time.monotonic() + self._timeout_s + _GUARD_GRACE_S
            return None
        return Ending(self.item, elapsed_s, reply)

    def _failed(self, reason: str) -> Ending:
        """End an item whose work nobody has measured, so that no limit can be said to be exceeded."""
        return Ending(self.item, time.monotonic() - self._assigned, failure="error", reason=reason)


class _Guard(threading.Thread):
    """Measure the work on each item, and end this process group when it overruns or the coordinator is gone."""

    def __init__(self, link: Connection, lifeline: Connection, scratch: str, timeout_s: float):
        super().__init__(daemon=True)
        self._link, self._lifeline, self._scratch, self._timeout_s = link, lifeline, scratch, timeout_s
        self._lock = threading.Lock()
        self._began: float | None = None

    def measure(self, work: Callable[[Any], Any], item: Any) -> None:
        self._tell(0.0)
        began = self._began = time.monotonic()
        reply = work(item)
        elapsed_s, self._began = time.monotonic() - began, None  # Before anything else, so that no later pause counts.
        self._tell(elapsed_s, reply)

    def run(self) -> None:
        while not self._lifeline.poll(_GUARD_PERIOD_S):
            now, began = time.monotonic(), self._began
            # The extra period is for work that has ended in time but not yet cleared its mark.
            if began is not None and now - began > self._timeout_s + _GUARD_PERIOD_S:
                self._tell(now - began)
                os.killpg(0, signal.SIGKILL)
        for _ in range(20):  # A running solver may still touch TMPDIR until the group is killed.
            shutil.rmtree(self._scratch, ignore_errors=True)
            if not os.path.exists(self._scratch):
                break
            time.sleep(0.005)
        os.killpg(0, signal.SIGKILL)

    def _tell(self, elapsed_s: float, reply: Any = None) -> None:
        with self._lock, suppress(OSError):  # Without a coordinator, `run` ends this process.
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
        guard.measure(work, item)
    guard.join()  # It cleans up and ends this process.
