"""The parent of one ngspice: it takes the plot from a pipe, writes its rows to files, and pauses or ends the solver.

This runs as a script of its own, `python -I -S pipe.py`, with nothing but the standard library, so that it starts fast.
The first line of its input is an order in JSON:

    executable, deck    the solver and its deck, in the current folder
    start               the text of the time from which rows are kept, "0" for all. The deck itself records from zero
    columns             the vectors that go to the file `plot`, beside the axis. It has no header
    record_bytes        how large `record.raw` may get, a whole binary plot with all vectors. 0 for none
    patterns            regular expressions for the messages of the solver, by name
    owner               the process that waits for this one

Then `p` pauses the solver and `c` continues it. The end of the input ends both. The output has one JSON object per line:
what was reached, and at last one with `end`, which is "solver" or "disk".
"""

import errno
import json
import math
import os
import platform
import re
import selectors
import signal
import struct
import time
from contextlib import suppress

READ_BYTES = 1 << 20
PERIOD_S = 0.1
LINE_BYTES = 64 * 1024
OWN_BYTES = 64 * 1024 * 1024  # Files up to this size never count as the reason of a full disk.
NO_ROOM = {errno.ENOSPC, errno.EDQUOT}
FREE_BYTES = 1024 * 1024 * 1024
PLACE = re.compile(rb" ?Reference value :\s*([-+0-9.eE]+)[^\r\n]*\r")
# Stands for a place that was taken out. What follows is not at the start of a line, just as before.
_TAKEN = b"~\r"
_ONE_TAKEN = re.compile(rb"(?:~\r)+")
_POINTS = re.compile(rb"(?m)^(No\. Points: *)\d+ *$")
_POINTS_DIGITS = 20
_TIMESTEP_DETAIL = re.compile(
    rb'(?i)\btimestep too small\b[^\r\n]{0,512}'
)
_FAILURE_TIME = re.compile(rb'(?i)\btime\s*=\s*([+0-9.eE-]{1,32})(?=[ \t]*[,;\r\n])')
_FAILURE_NODE = re.compile(rb'(?i)\btrouble with node\s+["\']([0-9]{1,9})["\']')


def timestep_detail(text: bytes) -> dict:
    """Extract bounded public-node candidates, never solver text."""
    match = _TIMESTEP_DETAIL.search(text)
    if not match:
        return {}
    line = text[match.start():min(len(text), match.end() + 1)]
    detail = {}
    if found := _FAILURE_TIME.search(line):
        with suppress(ValueError, OverflowError):
            value = float(found[1])
            if math.isfinite(value) and 0 <= value <= 1e9:
                detail["time_s"] = value
    if found := _FAILURE_NODE.search(line):
        detail["node"] = found[1].decode("ascii")
    return detail


def spice_number(text: str, fused: bool = platform.machine() in ("arm64", "aarch64")) -> float:
    """A number as ngspice reads it: the digits gathered in a double, then scaled by a power of ten.

    That is not always `float(text)`. The compiler for ARM joins `10 * mantissa + digit` into one rounding, on x86 it
    rounds twice. This matters from 16 digits on.
    """
    sign, whole, fraction, exponent = re.fullmatch(r"([-+]?)(\d*)\.?(\d*)(?:[eE]([-+]?\d+))?", text).groups()
    mantissa = 0.0
    for digit in whole + fraction:
        mantissa = float(10 * int(mantissa) + int(digit)) if fused else 10 * mantissa + int(digit)
    value = mantissa * 10.0 ** (int(exponent or 0) - len(fraction))
    return -value if sign == "-" else value


def free_bytes(folder: str) -> int:
    disk = os.statvfs(folder)
    return disk.f_bavail * disk.f_frsize


class _Full(Exception):
    """The disk has no room for the rows that a run cannot do without."""


class _PlotLimit(Exception):
    def __init__(self, attempted_bytes: int, attempted_rows: int) -> None:
        self.attempted_bytes = attempted_bytes
        self.attempted_rows = attempted_rows


class File:
    """Writes at once and in full. A piece that did not fit leaves nothing behind."""

    def __init__(self, name: str) -> None:
        self.name, self.size = name, 0
        self._file = open(name, "wb", buffering=0)  # noqa: SIM115 - `close` ends it.

    def write(self, data) -> bool:
        view = memoryview(data)
        try:
            while view:
                view = view[self._file.write(view):]
        except OSError:
            self._file.truncate(self.size)
            self._file.seek(self.size)
            return False
        self.size += len(data)
        return True

    def correct(self, position: int, data: bytes) -> bool:
        try:
            return os.pwrite(self._file.fileno(), data, position) == len(data)
        except OSError:
            return False

    def close(self) -> None:
        self._file.close()

    def remove(self) -> None:
        self.close()
        os.unlink(self.name)


class Rows:
    """The plot as it arrives. Its rows go to `plot`, as far as they are asked for, and in full to the record."""

    def __init__(self, start: float, columns: list[str], record_bytes: int, plot_bytes: int = 0) -> None:
        self.header, self.x, self.seen, self.kept = None, None, 0, 0
        self._start, self._columns, self._record_bytes = start, columns, record_bytes
        self._plot_bytes = plot_bytes
        self._plot, self._record = File("plot"), File("record.raw") if record_bytes else None
        self._begun, self._rest = start <= 0, b""

    @property
    def is_recorded(self) -> bool:
        return self._record is not None

    @property
    def size(self) -> int:
        return self._plot.size + (self._record.size if self._record else 0)

    def feed(self, block: bytes) -> None:
        data = self._rest + block if self._rest else block
        if self.header is None:
            head, found, data_after = data.partition(b"Binary:\n")
            if not found:
                self._rest = data
                return
            self._open(head + found)
            data = data_after
        rows = len(data) // self._row
        whole = rows * self._row
        self._rest = data[whole:]
        if not rows:
            return
        self.seen += rows
        self.x = struct.unpack_from("<d", data, whole - self._row)[0]
        first = 0 if self._begun else self._first(data, rows)
        if first < rows:
            self._begun = True
            self.kept += rows - first
            self._write(memoryview(data)[first * self._row:whole])

    def finish(self) -> bool:
        """Whether the plot is whole: the solver writes its number of rows behind the last one only at a regular end."""
        whole = self.header is not None and self._rest == str(self.seen).encode()
        self._plot.close()
        if self._record:
            if whole and not self._record.correct(self._points_at, str(self.kept).encode()):
                self.forget_record()
                return whole
            self._record.close()
        return whole

    def abort(self) -> None:
        self._plot.close()
        if self._record:
            self.forget_record()

    def forget_record(self) -> None:
        self._record.remove()
        self._record = None

    def _open(self, header: bytes) -> None:
        fields, _, listed = header.partition(b"Variables:\n")
        size = 16 if b"complex" in re.search(rb"(?m)^Flags:(.*)$", fields)[1] else 8
        names = [line.split()[1].decode("ascii").lower() for line in listed.splitlines()[:-1] if line.strip()]
        self.header, self._row = header, size * len(names)
        # An operating point has no axis, so its first vector stands there.
        self.columns = sorted({0, *(names.index(name) for name in self._columns if name in names)})
        self.names = [names[index] for index in self.columns]
        self._cells = [(index * size, (index + 1) * size) for index in self.columns]
        self._all = len(self.columns) == len(names)
        if self._record:
            # The solver leaves room for eight digits, which is not enough for every run.
            points = _POINTS.search(header)
            self._points_at = points.end(1)
            if not self._record.write(header[:points.end(1)] + b"0".ljust(_POINTS_DIGITS) + header[points.end():]):
                self.forget_record()

    def _first(self, data: bytes, rows: int) -> int:
        """The first row at or after the start, found by halving because the time only grows."""
        low, high = 0, rows
        while low < high:
            middle = (low + high) // 2
            if struct.unpack_from("<d", data, middle * self._row)[0] < self._start:
                low = middle + 1
            else:
                high = middle
        return low

    def _write(self, rows: memoryview) -> None:
        if self._record and (self._record.size + len(rows) > self._record_bytes or not self._record.write(rows)):
            self.forget_record()
        chosen = rows if self._all else self._chosen(rows)
        if self._plot_bytes and self._plot.size + len(chosen) > self._plot_bytes:
            raise _PlotLimit(self._plot.size + len(chosen), self.kept)
        while not self._plot.write(chosen):
            if not self._record:
                raise _Full
            self.forget_record()

    def _chosen(self, rows: memoryview) -> bytes:
        begin, end = self._cells[0][0], self._cells[-1][1]
        places = range(0, len(rows), self._row)
        if end - begin == sum(stop - start for start, stop in self._cells):
            return b"".join([rows[place + begin:place + end] for place in places])
        return b"".join([rows[place + start:place + stop] for place in places for start, stop in self._cells])


class Messages:
    """What the solver prints. Only the patterns that were found count, so the length of a run is no matter.

    Without the places on its way, which it prints four times a second.
    """

    def __init__(self, patterns: dict[str, str]) -> None:
        self.place, self.found = None, set()
        self.diagnostic = {}
        self._patterns = {name: re.compile(pattern.encode("latin-1")) for name, pattern in patterns.items()}
        self._rest, self._last_line = b"", b""

    def feed(self, block: bytes) -> None:
        data = self._rest + block
        # A line without an end is searched in pieces, or it could fill the memory.
        end = max(block.rfind(b"\r"), block.rfind(b"\n")) + 1
        cut = len(self._rest) + end if end else (len(data) if len(data) > LINE_BYTES else 0)
        self._rest = data[cut:]
        if cut:
            self._search(data[:cut])

    def finish(self) -> None:
        self._search(self._rest)

    def _search(self, lines: bytes) -> None:
        for reached in PLACE.finditer(lines):
            with suppress(ValueError):
                self.place = float(reached[1])
        text = _ONE_TAKEN.sub(_TAKEN, self._last_line + PLACE.sub(_TAKEN, lines))
        self.found.update(name for name, pattern in self._patterns.items() if pattern.search(text))
        if not self.diagnostic:
            self.diagnostic = timestep_detail(text)
        self._last_line = text[text.rfind(b"\n", 0, -1) + 1:][-LINE_BYTES:]


class _Run:
    """The solver of one order, from its start to its end."""

    def __init__(self, order: dict) -> None:
        self._owner = order["owner"]
        self._messages = Messages(order["patterns"])
        self._rows = Rows(spice_number(order["start"]), order["columns"], order["record_bytes"], order.get("plot_bytes", 0))
        plot, plot_in = os.pipe()
        printed, printed_in = os.pipe()
        os.set_inheritable(plot_in, True)
        self._solver = os.posix_spawn(
            order["executable"], [order["executable"], "-n", "-b", "-r", f"/dev/fd/{plot_in}", order["deck"]], os.environ,
            file_actions=[(os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                          (os.POSIX_SPAWN_DUP2, printed_in, 1), (os.POSIX_SPAWN_DUP2, printed_in, 2)],
            # Python ignores these two. The solver would go on after a failed write.
            setsigdef=[signal.SIGPIPE, signal.SIGXFSZ])
        os.close(plot_in)
        os.close(printed_in)
        self._takers = {plot: self._rows.feed, printed: self._messages.feed}

    def follow(self) -> None:
        try:
            self._read_all()
        except _Full:
            self._end_solver()
            self._rows.abort()
            _tell(end="disk")
            return
        except _PlotLimit as limit:
            self._end_solver()
            self._rows.abort()
            _tell(**{**self._reached(), "kept": limit.attempted_rows}, end="plot_limit", plot_bytes=limit.attempted_bytes)
            return
        self._messages.finish()
        code = os.waitstatus_to_exitcode(os.waitpid(self._solver, 0)[1])
        whole = self._rows.finish()
        _tell(**self._reached(), end="solver", exit=code, whole=whole, header=(self._rows.header or b"").decode("latin-1"),
              names=self._rows.names if self._rows.header else [], recorded=self._rows.is_recorded,
              found=sorted(self._messages.found), diagnostic=self._messages.diagnostic)

    def _read_all(self) -> None:
        told = 0.0
        with selectors.DefaultSelector() as ready:
            for source in (0, *self._takers):
                ready.register(source, selectors.EVENT_READ)
            while self._takers:
                for key, _ in ready.select(PERIOD_S):
                    block = os.read(key.fd, READ_BYTES)
                    if key.fd == 0:
                        self._obey(block)
                    elif block:
                        self._takers[key.fd](block)
                    else:
                        ready.unregister(key.fd)
                        os.close(key.fd)
                        del self._takers[key.fd]
                if time.monotonic() - told >= PERIOD_S:
                    self._obey(b"" if os.getppid() != self._owner else None)
                    self._keep_disk_free()
                    _tell(**self._reached())
                    told = time.monotonic()

    def _obey(self, commands: bytes | None) -> None:
        """An empty command is the end of the input: the run was ended, or its owner is gone."""
        if commands == b"":
            self._end_solver()
            os._exit(0)
        for command in commands or b"":
            os.kill(self._solver, {ord("p"): signal.SIGSTOP, ord("c"): signal.SIGCONT}[command])

    def _end_solver(self) -> None:
        os.kill(self._solver, signal.SIGKILL)
        os.waitpid(self._solver, 0)

    def _keep_disk_free(self) -> None:
        while self._rows.size > OWN_BYTES and free_bytes(".") < FREE_BYTES:
            if not self._rows.is_recorded:
                raise _Full
            self._rows.forget_record()

    def _reached(self) -> dict:
        return {"x": self._rows.x, "place": self._messages.place, "seen": self._rows.seen, "kept": self._rows.kept}


def _tell(**report) -> None:
    line = memoryview(json.dumps(report).encode() + b"\n")
    try:
        while line:
            line = line[os.write(1, line):]
    except OSError:
        os.killpg(0, signal.SIGKILL)  # Nobody listens any more.


def main() -> None:
    line = b""
    while not line.endswith(b"\n"):
        piece = os.read(0, 1)
        if not piece:
            return
        line += piece
    try:
        run = _Run(json.loads(line))
    except OSError as error:
        if error.errno not in NO_ROOM:
            raise
        _tell(end="disk")
        return
    run.follow()


if __name__ == "__main__":
    main()
