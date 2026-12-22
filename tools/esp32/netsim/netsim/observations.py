"""Observation writer: observations.jsonl, one checked JSON object per line, in the trace.network-observations/1 format.

Envelope rows (start, step, control, end) and the core's own rows (uart, uart-sent, mqtt, mqtt-sent, mqtt-session) have
fixed keys. Any other row belongs to the suite and goes through `record`, which checks the contract's bounds on kinds,
keys and values. A row that fails a check raises ObservationError and nothing is written. The writer refuses a row
that contains one of the run's secrets, a time that goes backwards, a row before `start` and any row after `end`.
"""

import json
import os
import re
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from netsim.peer import Message
from netsim.uart import UartLine

SCHEMA = "trace.network-observations/1"
CONTROL_ACTIONS = ("stop-broker", "start-broker")
ENVELOPE_KINDS = {
    "start": {"t_ns", "kind", "schema", "scenario", "suite_sha256", "driver_sha256"},
    "step": {"t_ns", "kind", "name"},
    "control": {"t_ns", "kind", "action", "phase", "n"},
    "end": {"t_ns", "kind", "status"},
}
CORE_KINDS = {
    "uart": {"t_ns", "kind", "class", "virtual_ms", "fields", "len"},
    "uart-sent": {"t_ns", "kind", "class", "len"},
    "mqtt": {"t_ns", "kind", "topic", "retained", "qos", "payload_len", "payload"},
    # a plain publish; its reason code is always null
    "mqtt-sent": {"t_ns", "kind", "topic", "retained", "qos", "payload_len", "reason_code"},
    "mqtt-session": {"t_ns", "kind", "event", "reason_code"},
}
SESSION_EVENTS = ("connected", "subscribed", "disconnected")
KIND = re.compile(r"[a-z][a-z0-9-]{0,31}")
KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
STEP_NAME = re.compile(r"[a-z0-9-]{1,40}")
SCENARIO_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_STRING = 128
MAX_DEPTH = 3
MAX_LINE_BYTES = 4096
# The host reader's limits on the whole file: refused here first, so a run stops instead of writing an unreadable file.
MAX_BYTES = 8 * 1024 * 1024
MAX_LINES = 20_000
INT_LIMIT = 2**63


class ObservationError(ValueError):
    """A record broke the format; nothing was written."""


def _no_view(message: Message) -> tuple[str, Any]:
    return "other", None


def _check_string(value: str) -> None:
    if len(value) > MAX_STRING or not all(0x20 <= ord(char) <= 0x7E for char in value):
        raise ObservationError("string is not printable ASCII of at most 128 characters")


def _check_value(value: Any, level: int) -> None:
    """Null, booleans, 64-bit integers, strings, and lists and objects of those at most MAX_DEPTH levels deep."""
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        if not -INT_LIMIT <= value < INT_LIMIT:
            raise ObservationError("integer outside 64 bits")
        return
    if isinstance(value, str):
        _check_string(value)
        return
    if not isinstance(value, (list, dict)) or level > MAX_DEPTH:
        raise ObservationError("value is not a row value")
    if isinstance(value, list):
        for child in value:
            _check_value(child, level + 1)
        return
    for key, child in value.items():
        if not KEY.fullmatch(key):
            raise ObservationError("key is not a field name")
        _check_value(child, level + 1)


class Observer:
    """Writes observations.jsonl. `view_message` gives an mqtt row its topic label and payload value."""

    def __init__(self, path: Path, *, forbidden: Iterable[str] = (), view_message: Callable[[Message], tuple[str, Any]] = _no_view,
                 clock: Callable[[], float] = time.monotonic):
        self._origin = clock()
        self._last_ns = 0
        self._view = view_message
        self._forbidden = tuple(value for value in forbidden if len(value) >= 4)
        self._started = False
        self._ended = False
        self._lines = 0
        self._bytes = 0
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        self._file = os.fdopen(fd, "w", encoding="utf-8")

    def close(self) -> None:
        self._file.close()

    def start(self, scenario: str, suite_sha256: str, driver_sha256: str) -> None:
        if self._started:
            raise ObservationError("start was written already")
        if not SCENARIO_ID.fullmatch(scenario):
            raise ObservationError("scenario id is malformed")
        if not DIGEST.fullmatch(suite_sha256) or not DIGEST.fullmatch(driver_sha256):
            raise ObservationError("digest is malformed")
        self._write("start", 0, schema=SCHEMA, scenario=scenario, suite_sha256=suite_sha256,
                    driver_sha256=driver_sha256)
        self._started = True

    def step(self, name: str, *, at: float) -> None:
        if not STEP_NAME.fullmatch(name):
            raise ObservationError("step name is malformed")
        self._write("step", self._ns(at), name=name)

    def uart(self, line: UartLine) -> None:
        self._write("uart", self._ns(line.received_at), **{
            "class": line.cls, "virtual_ms": line.virtual_ms, "fields": dict(line.fields), "len": line.length,
        })

    def uart_sent(self, cls: str, length: int, *, at: float) -> None:
        self._write("uart-sent", self._ns(at), **{"class": cls, "len": length})

    def mqtt(self, message: Message) -> None:
        label, value = self._view(message)
        self._write("mqtt", self._ns(message.received_at), topic=label, retained=message.retain, qos=message.qos,
                    payload_len=len(message.payload), payload=value)

    def mqtt_sent(self, message: Message, *, at: float) -> None:
        """A plain publish, stamped at the client's submit. Its row carries no acknowledgement code: the key is null."""
        label, _ = self._view(message)
        self._write("mqtt-sent", self._ns(at), topic=label, retained=message.retain, qos=message.qos,
                    payload_len=len(message.payload), reason_code=None)

    def mqtt_session(self, event: str, reason_code: int | None, at: float) -> None:
        if event not in SESSION_EVENTS:
            raise ObservationError("unknown session event")
        self._write("mqtt-session", self._ns(at), event=event, reason_code=reason_code)

    def control(self, action: str, phase: str, n: int, *, at: float) -> None:
        if action not in CONTROL_ACTIONS:
            raise ObservationError("control action is not in the closed list")
        if phase not in ("requested", "done"):
            raise ObservationError("unknown control phase")
        self._write("control", self._ns(at), action=action, phase=phase, n=n)

    def record(self, kind: str, /, *, at: float, **fields: Any) -> None:
        """A row of the suite's own kind. The kind and keys are checked against the format; the values are checked
        against the value rules. What the row means is the suite's business."""
        if not KIND.fullmatch(kind) or kind in ENVELOPE_KINDS or kind in CORE_KINDS:
            raise ObservationError("row kind is reserved or malformed")
        if "t_ns" in fields or "kind" in fields:
            raise ObservationError("row key is reserved")
        for key, value in fields.items():
            if not KEY.fullmatch(key):
                raise ObservationError("row key is malformed")
            _check_value(value, 1)
        self._write(kind, self._ns(at), **fields)

    def end_complete(self, *, at: float) -> None:
        self._write("end", self._ns(at), status="complete")
        self._ended = True

    def _ns(self, at: float) -> int:
        return int((at - self._origin) * 1e9)

    def _write(self, kind: str, at_ns: int, **fields: Any) -> None:
        if self._ended:
            raise ObservationError("a row follows end")
        if not self._started and kind != "start":
            raise ObservationError("start is not the first row")
        if self._started and kind == "start":
            raise ObservationError("start is written twice")
        # No timestamp is altered. A record that would go backwards is an ordering bug: the run fails loudly
        # rather than writing a time that did not happen.
        if at_ns < self._last_ns:
            raise ObservationError("t_ns would decrease: records are out of order")
        self._last_ns = at_ns
        record = {"t_ns": at_ns, "kind": kind, **fields}
        expected = ENVELOPE_KINDS.get(kind) or CORE_KINDS.get(kind)
        if expected is not None and set(record) != expected:
            raise ObservationError(f"fields do not match kind {kind}")
        for value in record.values():
            _check_value(value, 1)
        line = json.dumps(record, separators=(",", ":"), sort_keys=True, ensure_ascii=True)
        if len(line.encode("ascii")) > MAX_LINE_BYTES:
            raise ObservationError("row is longer than 4096 bytes")
        if any(value in line for value in self._forbidden):
            raise ObservationError("record contains a run secret")
        size = len(line.encode("ascii")) + 1
        if self._lines + 1 > MAX_LINES or self._bytes + size > MAX_BYTES:
            raise ObservationError("the observation file reached the host reader's limit")
        self._lines += 1
        self._bytes += size
        self._file.write(line + "\n")
        self._file.flush()
