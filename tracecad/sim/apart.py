"""The evaluation of a long run, or a long digital bench, in a process of its own: `python -m tracecad.sim.apart`.

`children` describes how the owner talks to it. It ends itself when it needs more memory than it was given.
"""

import json
import os
import resource
import sys
import threading
import time
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

_WATCH_S = _TELL_S = 0.1


class _Owner:
    """The process that waits for this one."""

    def __init__(self) -> None:
        self._answers = os.dup(1)
        os.dup2(2, 1)  # What a library prints must not mix with the answers.
        self._lock = threading.Lock()
        self._may_work = threading.Event()
        self._may_work.set()
        self._told = 0.0
        self.order = json.loads(sys.stdin.buffer.readline())
        threading.Thread(target=self._listen, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()

    def tell(self, **answer) -> None:
        line = memoryview(json.dumps(answer).encode() + b"\n")
        with self._lock:
            while line:
                line = line[os.write(self._answers, line):]

    def reach(self, time_s: float) -> None:
        """Say where a digital bench is, and wait there while it is paused."""
        if time.monotonic() - self._told >= _TELL_S:
            self._told = time.monotonic()
            self.tell(x=time_s)
        self._may_work.wait()

    def keep_to_memory(self) -> None:
        rss = _resident_bytes()
        if rss > self.order["memory_bytes"]:
            self.tell(end="memory", rss_bytes=rss)
            os._exit(0)

    def _listen(self) -> None:
        while command := sys.stdin.buffer.read(1):
            if command == b"p":
                self._may_work.clear()
            else:
                self._may_work.set()
        os._exit(0)

    def _watch(self) -> None:
        while os.getppid() == self.order["owner"]:
            self.keep_to_memory()
            time.sleep(_WATCH_S)
        os._exit(0)


def _resident_bytes() -> int:
    """What this process holds. Pages of files do not count on Linux, because the kernel can drop them."""
    if sys.platform != "linux":
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    status = Path("/proc/self/status").read_text()
    return int(status.partition("RssAnon:")[2].split()[0]) * 1024


def _come_first_when_memory_runs_out() -> None:
    """The kernel then ends this process and not the server."""
    with suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000")


def main() -> None:
    _come_first_when_memory_runs_out()
    owner = _Owner()
    # This takes a while, and the owner waits until its order is read.
    from . import evaluation
    from .backends import recording  # noqa: F401  Its numpy has to count in the look at the memory below.

    owner.keep_to_memory()
    try:
        if "plot" in owner.order:
            verdict = evaluation.judge_plot(owner.order, lambda: False)
        else:
            verdict = evaluation.judge_digital(owner.order, owner.reach)
        owner.tell(end="verdict", verdict=asdict(verdict))
    except ValueError as error:
        owner.tell(end="refused", reason=str(error))
    except MemoryError:
        rss = None
        with suppress(OSError, ValueError):
            rss = _resident_bytes()
        owner.tell(end="memory", allocation_failed=True, **({"rss_bytes": rss} if rss is not None else {}))
    os._exit(0)  # The other threads wait for the owner, and the interpreter would wait for them.


if __name__ == "__main__":
    main()
