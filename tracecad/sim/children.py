"""Processes that work for one run: they pause and end when it does, and never outlive this process.

A child reads an order as one line of JSON, then `p` to pause and `c` to go on. The end of its input tells it to end, also
when this process was killed. It answers in lines of JSON, the last of which has `end`.
"""

import json
import os
import queue
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from types import TracebackType
from typing import Any, Self

from .allowance import TICK_S, Broken, Course

_END_GRACE_S = 1.0
_READ_BYTES = 1 << 20


class Child:
    """The head of a process group of its own. Leaving the context ends the whole group."""

    def __init__(self, command: list[str], order: dict, **options) -> None:
        self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True, **options)
        self._rest = b""
        self._is_paused = False
        self._send(json.dumps({**order, "owner": os.getpid()}).encode() + b"\n")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        """End the group. A child that is asked collects its own children first. One that does not answer goes with all of them."""
        with suppress(OSError):
            self._process.stdin.close()
        deadline = time.monotonic() + _END_GRACE_S
        while (left := deadline - time.monotonic()) > 0 and self._read(left) != b"":
            pass
        self._collect()
        self._process.stdout.close()

    def follow(self, course: Course, take: Callable[[dict], None], can_pause: bool = True) -> dict:
        """Its last answer. `take` gets those before it. Either may end the run by raising.

        The answer of a child that was killed is `{"end": "killed"}`, for which the kernel has a reason: the memory.
        """
        while True:
            self._pause(not course.tick(can_pause))
            block = self._read(TICK_S)
            if block == b"":
                if (code := self._collect()) == -signal.SIGKILL:
                    return {"end": "killed"}
                raise Broken(f"A process of the simulation ended with {code}")
            *lines, self._rest = (self._rest + (block or b"")).split(b"\n")
            for answer in map(json.loads, lines):
                if "end" in answer:
                    return answer
                take(answer)

    def _collect(self) -> int:
        """Its exit code, after the end of its whole group.

        Until the child is collected, its number belongs to no other group. A solver that is paused would stay for ever.
        """
        if self._process.returncode is None:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(self._process.pid, signal.SIGKILL)
        return self._process.wait()

    def _read(self, timeout_s: float) -> bytes | None:
        """What it said, nothing at its end, or None if it was silent for so long."""
        with selectors.DefaultSelector() as ready:
            ready.register(self._process.stdout, selectors.EVENT_READ)
            return os.read(self._process.stdout.fileno(), _READ_BYTES) if ready.select(timeout_s) else None

    def _pause(self, is_wanted: bool) -> None:
        if is_wanted != self._is_paused:
            self._send(b"p" if is_wanted else b"c")
            self._is_paused = is_wanted

    def _send(self, data: bytes) -> None:
        with suppress(BrokenPipeError):  # `follow` finds out that it is gone.
            self._process.stdin.write(data)
            self._process.stdin.flush()


def meanwhile(course: Course, work: Callable[[threading.Event], Any]) -> Any:
    """What `work` returns or raises, done beside the ticks of the run. It ends early when the event is set, and nobody waits for that."""
    done: queue.SimpleQueue = queue.SimpleQueue()
    given_up = threading.Event()

    def attempt() -> None:
        try:
            done.put((work(given_up), None))
        except BaseException as error:  # noqa: BLE001 - The caller raises it.
            done.put((None, error))

    course.tick()
    threading.Thread(target=attempt, daemon=True).start()
    try:
        while True:
            with suppress(queue.Empty):
                result, error = done.get(timeout=TICK_S)
                break
            course.tick()
    finally:
        given_up.set()
    if error:
        raise error
    return result
