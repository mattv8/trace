"""UART peer: the driver's end of the emulator's serial socket.

A reader thread splits the stream into lines and classifies each one as it arrives, so the text is never kept. The
two ROM markers that every ESP32 prints are recognised here; every other line goes to the suite's classifier. The main
thread drains classified lines.
"""

import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_PENDING = 65536
# The ROM reset banner starts a boot episode; the other boot lines do not.
BOOT_PREFIXES = (b"rst:0x", b"ets ", b"boot:0x")
CLASS_BOOT = "boot"
Classifier = Callable[[bytes], tuple[str, dict[str, Any]]]


class UartReadError(OSError):
    """The serial socket failed while it was being read: a failure of the run, not the end of the emulator's output."""


@dataclass(frozen=True)
class UartLine:
    cls: str
    virtual_ms: int | None
    fields: dict[str, Any]
    length: int
    received_at: float


def classify_line(raw: bytes, classify: Classifier) -> tuple[str, int | None, dict[str, Any]]:
    """Class, the optional virtual time, and the fields of one line. The text is not kept.

    The two ROM markers are the core's own. A classifier may return a whole-millisecond time under "virtual_ms"; it is
    taken out of the fields and kept as the row's time. A classifier that raises, or returns no valid pair, makes the
    line class "other"."""
    text = raw.strip()
    if text.startswith(BOOT_PREFIXES):
        marker = "reset-banner" if text.startswith(b"rst:0x") else "boot-banner"
        return CLASS_BOOT, None, {"marker": marker}
    try:
        cls, returned = classify(raw)
        fields = dict(returned)
        virtual_ms = fields.pop("virtual_ms", None)
    except Exception:  # noqa: BLE001 - the firmware's output is untrusted; any failure is class other
        return "other", None, {}
    if not isinstance(cls, str):
        return "other", None, {}
    if not isinstance(virtual_ms, int) or isinstance(virtual_ms, bool):
        virtual_ms = None
    return cls, virtual_ms, fields


class UartLink:
    def __init__(self, sock: socket.socket, classify: Classifier, *, arrival_lock=None):
        self._sock = sock
        self._classify = classify
        self._lock = arrival_lock if arrival_lock is not None else threading.RLock()
        self._lines: list[UartLine] = []
        self._drained = 0
        self._ended = False
        self._failed = False
        self._ended_at: float | None = None
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    @classmethod
    def connect(cls, path: Path, classify: Classifier, *, timeout_s: float, arrival_lock=None) -> "UartLink":
        deadline = time.monotonic() + timeout_s
        while True:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.connect(str(path))
                return cls(sock, classify, arrival_lock=arrival_lock)
            except (FileNotFoundError, ConnectionRefusedError):
                sock.close()
                if time.monotonic() >= deadline:
                    raise TimeoutError("UART socket did not appear") from None
                time.sleep(0.2)

    def send(self, data: bytes) -> None:
        self._sock.sendall(data)

    def drain(self) -> list[UartLine]:
        with self._lock:
            new = self._lines[self._drained:]
            self._drained = len(self._lines)
            return new

    @property
    def ended(self) -> bool:
        """The reader has finished: the socket reached its end of file, or it failed (see failed)."""
        with self._lock:
            return self._ended

    @property
    def failed(self) -> bool:
        """The socket failed while it was read. The end of file is not a failure; a read error is."""
        with self._lock:
            return self._failed

    @property
    def ended_at(self) -> float | None:
        with self._lock:
            return self._ended_at

    def close(self) -> None:
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()

    def _read(self) -> None:
        """Reader loop. A line longer than MAX_PENDING is dropped whole, including the part
        that arrives after the buffer overflowed, so its tail is never classified alone."""
        pending = b""
        discarding = False
        while True:
            try:
                chunk = self._sock.recv(65536)
            except OSError:
                with self._lock:
                    self._failed = True
                    self._ended_at = time.monotonic()
                    self._ended = True
                break
            if not chunk:
                with self._lock:
                    self._ended_at = time.monotonic()
                    self._ended = True
                break  # the end of file: the emulator closed its serial socket
            pending += chunk
            pos = 0
            while (end := pending.find(b"\n", pos)) != -1:
                raw = pending[pos:end]
                pos = end + 1
                if discarding:
                    discarding = False
                elif raw.strip() and len(raw) <= MAX_PENDING:
                    cls, virtual_ms, fields = classify_line(raw, self._classify)
                    # The stamp is taken under the lock the line is appended under, so no drain sees a later line
                    # with an earlier stamp than its own cutoff.
                    with self._lock:
                        self._lines.append(UartLine(cls, virtual_ms, fields, len(raw), time.monotonic()))
            pending = pending[pos:]
            if len(pending) > MAX_PENDING:
                pending = b""
                discarding = True
