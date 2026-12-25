"""An imported model in its container, for a run with an allowance.

The container keeps every sample in its memory until the end and then writes one binary plot between its messages. So
there is no pause, and until the recording starts nobody knows how far it is.
"""

import math
import os
import re
import secrets
import selectors
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from ..allowance import TICK_S, Course
from . import ngspice, pipe
from .plot import Plot

_SOLVER_NUMBER_BYTES = 24  # What a number costs in the solver, which holds every vector twice for a while and a header for it.
_SOLVER_BASE_BYTES = 32 * 1024 * 1024
_LEAST_MEMORY_BYTES = 256 * 1024 * 1024
_MOST_CPU_SECONDS = 10**9  # Docker and the kernel take no arbitrary number.
_FAILED = "Isolated simulation failed or exceeded its limits"
_KILLED, _OUT_OF_TIME = 128 + signal.SIGKILL, 128 + signal.SIGXCPU
# The deck comes first, and then nothing. The end of the input means that nobody waits any more: the client of Docker ends
# with the process that started it. The shell is the first process, so its end is that of the container.
_WATCHED = """
exec 3<&0
head -c "$1" <&3 >/tmp/deck || exit 1
ngspice -n -b </tmp/deck 3<&- &
solver=$!
{ cat <&3 >/dev/null; kill -9 "$solver"; } >/dev/null 2>&1 &
exec 3<&-
wait "$solver"
exit $?
"""


def most_rows(columns: int, is_complex: bool, memory_bytes: int) -> int:
    """How many rows the solver can hold."""
    numbers = columns * (2 if is_complex else 1)
    return (_memory(memory_bytes) - _SOLVER_BASE_BYTES) // (numbers * _SOLVER_NUMBER_BYTES)


def _memory(memory_bytes: int) -> int:
    return max(memory_bytes, _LEAST_MEMORY_BYTES)


def solve(deck: str, columns: list[str], folder: Path, course: Course, take: Callable[[dict], None]) -> tuple[Plot, str]:
    """The plot of one deck in a file of this folder, and the version of the solver."""
    text = f"{deck}.control\nset filetype=binary\nrun\nwrite /dev/stdout\nquit\n.endc\n.end\n".encode("ascii")
    if len(text) > ngspice.MAX_RAW_BYTES:
        raise ValueError(_FAILED)
    name = "tracecad-ngspice-" + secrets.token_hex(16)
    memory = _memory(course.allowance.memory_bytes)
    cpu_s = math.ceil(min(course.allowance.max_seconds, _MOST_CPU_SECONDS))
    command = ngspice.isolated_command(name, cpu_s, ["--memory", str(memory), "--memory-swap", str(memory)],
                                       ("sh", "-c", _WATCHED, "sh", str(len(text))))
    output = _Output(folder / "plot", len(columns) + 1)
    try:
        code = _follow(command, text, output, course, take)
    except BaseException:
        ngspice.remove_container(command[0], name)
        raise
    if code in (_KILLED, _OUT_OF_TIME):
        raise course.ended("LIMIT" if code == _OUT_OF_TIME else "MEMORY")
    ngspice.refuse_failed(code, output.printed.found | output.errors.found, _FAILED)
    return output.plot(), output.version()


def _follow(command: list[str], deck: bytes, output: "_Output", course: Course, take: Callable[[dict], None]) -> int:
    """Feed the solver and read it to its end. Returns its exit code."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with selectors.DefaultSelector() as ready:
            for stream, event in ((process.stdin, selectors.EVENT_WRITE), (process.stdout, selectors.EVENT_READ),
                                  (process.stderr, selectors.EVENT_READ)):
                os.set_blocking(stream.fileno(), False)
                ready.register(stream, event)
            told = 0.0
            while ready.get_map():
                if time.monotonic() - told >= TICK_S:
                    take({"x": None, "place": output.place, "seen": 0, "kept": 0})
                    course.tick()
                    told = time.monotonic()
                for key, _ in ready.select(TICK_S):
                    if key.fileobj is process.stdin:
                        deck = deck[_write(process.stdin.fileno(), deck):]
                        is_open = bool(deck)
                    else:
                        block = os.read(key.fd, pipe.READ_BYTES)
                        is_open = bool(block)
                        if key.fileobj is process.stderr:
                            output.errors.feed(block)
                        elif not output.feed(block):
                            raise course.ended("DISK")
                    if not is_open:
                        ready.unregister(key.fileobj)
                        if key.fileobj is not process.stdin:  # Its end would end the solver.
                            key.fileobj.close()
        output.finish()
        while (code := process.poll()) is None:
            course.tick()
            time.sleep(0.01)
        return code
    finally:
        process.stdin.close()
        if process.poll() is None:
            process.kill()
            process.wait()


def _write(target: int, data: bytes) -> int:
    try:
        return os.write(target, data[:65536])
    except BrokenPipeError:  # It has ended early. Its messages say why.
        return len(data)


class _Output:
    """What a container writes: messages, one plot, and messages again. The rows go to a file."""

    def __init__(self, path: Path, most_columns: int) -> None:
        self.printed, self.errors = pipe.Messages(ngspice.PATTERNS), pipe.Messages(ngspice.PATTERNS)
        self._path, self._most_columns = path, most_columns
        self._file = pipe.File(str(path))
        self._header, self._rest, self._left, self._tail = None, b"", 0, b""

    @property
    def place(self) -> float | None:
        return max((stream.place for stream in (self.printed, self.errors) if stream.place is not None), default=None)

    def feed(self, block: bytes) -> bool:
        """False if the disk has no room for it."""
        if self._header is None:
            block = self._before(self._rest + block)
        rows, after = block[:self._left], block[self._left:]
        self._left -= len(rows)
        if rows and not self._file.write(rows):
            return False
        if after:
            self._print(after)
        return self._file.size <= pipe.OWN_BYTES or pipe.free_bytes(str(self._path.parent)) >= pipe.FREE_BYTES

    def finish(self) -> None:
        if self._header is None:
            self._print(self._rest)
        self.printed.finish()
        self.errors.finish()
        self._file.close()

    def plot(self) -> Plot:
        if self._header is None or self._left:
            raise ValueError(_FAILED)
        return Plot(str(self._path), self._names, self._is_complex, self._rows)

    def version(self) -> str:
        found = ngspice.RAW_VERSION.search(self._header) or re.search(rb"(?im)^ngspice[-\s]+(\d+(?:\.\d+)*) done\s*$", self._tail)
        if not found:
            raise ValueError(_FAILED)
        return found[1].decode("ascii")

    def _before(self, data: bytes) -> bytes:
        """Take the messages before the plot and its header, and return what follows."""
        start = re.search(rb"(?:\A|(?<=[\r\n]))Title: ", data)
        header, marker, rows = data[start.start():].partition(b"Binary:\n") if start else (b"", b"", b"")
        if marker:
            self._print(data[:start.start()])
            self._header, self._rest = header, b""
            self._open(header)
            return rows
        # Messages go on as whole lines, so that the start of a title is never cut.
        cut = start.start() if start else max(data.rfind(b"\r"), data.rfind(b"\n")) + 1
        self._print(data[:cut])
        self._rest = data[cut:]
        return b""

    def _open(self, header: bytes) -> None:
        fields, _, listed = header.partition(b"Variables:\n")
        values = dict(line.split(b":", 1) for line in fields.splitlines() if b":" in line)
        if not values.keys() >= {b"Flags", b"No. Points", b"No. Variables"}:
            raise ValueError(_FAILED)
        self._names = [line.split()[1].decode("ascii").lower() for line in listed.splitlines() if line.strip()]
        self._is_complex, self._rows = b"complex" in values[b"Flags"], int(values[b"No. Points"])
        if not 1 <= len(self._names) <= self._most_columns or int(values[b"No. Variables"]) != len(self._names) or self._rows < 1:
            raise ValueError(_FAILED)
        self._left = self._rows * len(self._names) * (16 if self._is_complex else 8)

    def _print(self, data: bytes) -> None:
        self.printed.feed(data)
        self._tail = (self._tail + data)[-pipe.LINE_BYTES:]
