"""Decode the ESP32 pin-tap wire format into a validated pin trace."""

import re
from collections.abc import Mapping, Sequence

from tracecad.engine import Record
from tracecad.evidence import Intervention, Method
from tracecad.pintrace import (
    Circuit,
    PinAudit,
    PinEvent,
    PinState,
    PinTrace,
    Producer,
    ResetEvent,
)

RESET_CAUSES: Mapping[int, str] = {
    0: "NO_MEAN", 1: "POWERON", 3: "SW", 4: "OWDT", 5: "DEEPSLEEP", 6: "SDIO",
    7: "TG0WDT_SYS", 8: "TG1WDT_SYS", 9: "RTCWDT_SYS", 10: "INTRUSION",
    11: "TGWDT_CPU", 12: "SW_CPU", 13: "RTCWDT_CPU", 14: "EXT_CPU",
    15: "BROWNOUT", 16: "RTCWDT_RTC",
}

_DRIVES = {"H": "high", "L": "low", "Z": "hiz", "X": "unknown"}
_PULLS = {"N": "none", "U": "up", "D": "down"}
_TIMING = {"p": "peripheral", "c": "cpu"}
_REGISTERS = {"out", "enable", "out_sel", "pin", "iomux", "rtcio"}
_FIELD_COUNTS = {"P": 7, "W": 4, "R": 5, "U": 5}
_MAX_EVENTS = 10000
_MAX_TIME = 60_000_000_000


class Unmodelled(Record):
    t_ns: int
    block: str
    offset: int
    value: int


class Decoded(Record):
    """A truncated tap cannot prove no unmodelled writes or zero configuration writes."""

    trace: PinTrace
    unmodelled: list[Unmodelled]
    truncated: bool
    dropped_tail: str


def _error(line: int, reason: str) -> ValueError:
    return ValueError(f"line {line}: {reason}")


def _number(text: str, line: int, *, base: int = 10, limit: int = 0xFFFFFFFF) -> int:
    pattern = r"[0-9]+" if base == 10 else r"[0-9a-fA-F]+"
    if not re.fullmatch(pattern, text, flags=re.ASCII):
        raise _error(line, "invalid decimal number" if base == 10 else "invalid hex number")
    try:
        value = int(text, base)
    except ValueError as error:
        raise _error(line, "number out of range") from error
    if value > limit:
        raise _error(line, "number out of range")
    return value


def _token(text: str, line: int) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text, flags=re.ASCII):
        raise _error(line, "invalid token")
    return text


def _choice(value: str, options: Mapping[str, str], line: int, name: str) -> str:
    if value not in options:
        raise _error(line, f"invalid {name}")
    return options[value]


def _gpio(value: str, line: int) -> int:
    number = _number(value, line)
    if number > 39:
        raise _error(line, "GPIO outside 0 to 39")
    return number


def decode(
    text: str, *, pins: Sequence[int], duration_ns: int, method: Method,
    backend: str = "qemu-esp32", injected: Sequence[tuple[int, str]] = (),
    interventions: Sequence[Intervention] = (), circuit: Circuit | None = None,
) -> Decoded:
    """Decode complete lines; truncation prevents claims of no unmodelled or configuring writes."""
    if any(origin == "circuit" for _, origin in injected) and circuit is None:
        raise ValueError("circuit metadata is required for circuit injection")
    if type(duration_ns) is not int or not 0 <= duration_ns <= _MAX_TIME:
        raise ValueError("line 1: duration out of range")
    if any(type(pin) is not int or not 0 <= pin <= 39 for pin in pins):
        raise ValueError("line 1: GPIO outside 0 to 39")
    if len(set(pins)) != len(pins):
        raise ValueError("line 1: duplicate GPIO")
    if any(origin not in ("test", "circuit") for _, origin in injected):
        raise ValueError("line 1: invalid injected origin")
    if len({time for time, _ in injected}) != len(injected):
        raise ValueError("line 1: duplicate injected timestamp")

    lines = text.split("\n")
    dropped_tail = lines.pop()
    truncated = bool(dropped_tail)
    if not lines or lines[0] != "trace-tap 1":
        raise _error(1, "invalid header")
    initial: dict[str, PinState] = {}
    events: list[PinEvent] = []
    audits = {str(pin): PinAudit(register_writes=0) for pin in pins}
    resets: list[ResetEvent] = []
    unmodelled: list[Unmodelled] = []
    injections = dict(injected)
    matched: set[int] = set()
    previous = 0
    initial_block = True
    initial_gpios: set[int] = set()
    for line_no, line in enumerate(lines[1:], 2):
        fields = line.split(" ")
        kind = fields[0]
        if kind not in _FIELD_COUNTS:
            raise _error(line_no, "unknown record type")
        if len(fields) != _FIELD_COUNTS[kind] or any(not field for field in fields):
            raise _error(line_no, "wrong field count")
        timestamp = _number(fields[1], line_no, limit=_MAX_TIME)
        if timestamp < previous:
            raise _error(line_no, "timestamp lower than previous record")
        if timestamp > duration_ns:
            raise _error(line_no, "timestamp above duration")
        previous = timestamp
        if kind != "P" or timestamp != 0:
            initial_block = False
        if kind == "P":
            gpio = _gpio(fields[2], line_no)
            drive = _choice(fields[3], _DRIVES, line_no, "drive")
            pull = _choice(fields[4], _PULLS, line_no, "pull")
            source = _token(fields[5], line_no)
            timed_by = _choice(fields[6], _TIMING, line_no, "timing")
            if initial_block and gpio in initial_gpios:
                if gpio in pins:
                    raise _error(line_no, f"duplicate initial state for GPIO {gpio}")
                initial_block = False
            if initial_block:
                initial_gpios.add(gpio)
            if gpio in pins:
                if initial_block:
                    initial[str(gpio)] = PinState(drive=drive, pull=pull)
                else:
                    if len(events) == _MAX_EVENTS:
                        raise _error(line_no, "more than 10000 events")
                    events.append(PinEvent(t_ns=timestamp, gpio=gpio, drive=drive, pull=pull,
                                           source=source, timed_by=timed_by))
        elif kind == "W":
            gpio = _gpio(fields[2], line_no)
            if fields[3] not in _REGISTERS:
                raise _error(line_no, "invalid register")
            if gpio in pins:
                audits[str(gpio)].register_writes += 1
        elif kind == "R":
            _number(fields[2], line_no, base=16)
            cause = _number(fields[3], line_no)
            _number(fields[4], line_no)
            origin = injections.get(timestamp, "firmware")
            if timestamp in injections:
                matched.add(timestamp)
            resets.append(ResetEvent(t_ns=timestamp, cause=RESET_CAUSES.get(cause, f"UNKNOWN_{cause}"),
                                     injected_by=origin))
        else:
            block = _token(fields[2], line_no)
            offset = _number(fields[3], line_no, base=16)
            value = _number(fields[4], line_no, base=16)
            unmodelled.append(Unmodelled(t_ns=timestamp, block=block, offset=offset, value=value))
    if len(initial) != len(pins):
        raise _error(len(lines), "missing initial state")
    if set(injections) != matched:
        raise _error(len(lines), "unmatched injected reset")
    trace = PinTrace(
        schema="trace.pin-trace/1", time_base="virtual_ns",
        producer=Producer(backend=backend, method=method), duration_ns=duration_ns,
        pins=list(pins), initial=initial, events=events, resets=resets, audits=audits,
        interventions=list(interventions), circuit=circuit,
        limitations=["tap truncated at end of run"] if truncated else [],
    )
    return Decoded(trace=trace, unmodelled=unmodelled, truncated=truncated, dropped_tail=dropped_tail)
