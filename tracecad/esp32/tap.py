"""Decode the ESP32 pin-tap wire format into a validated pin trace."""

import re
from collections.abc import Mapping, Sequence

from pydantic import Field

from tracecad.engine import Record
from tracecad.evidence import Intervention, Method
from tracecad.pintrace import (
    MAX_DURATION_NS,
    MAX_EVENTS,
    MAX_INTERVENTIONS,
    MAX_RESETS,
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

_SCOPES: Mapping[int, str] = {0xF: "power-on", 0x7: "digital", 0x1: "pro-cpu", 0x2: "app-cpu", 0x3: "cpus"}
_POWER_ON_MASK = 0xF
_PRO_CPU_BIT = 0x1
_DRIVES = {"H": "high", "L": "low", "Z": "hiz", "X": "unknown"}
_PULLS = {"N": "none", "U": "up", "D": "down", "X": "unknown"}
_TIMING = {"p": "peripheral", "c": "cpu"}
_REGISTERS = {"out", "enable", "out_sel", "pin", "iomux", "rtcio", "rmt", "hold-clear"}
_DIGITAL_HOLD_PADS = frozenset((1, 3, *range(5, 12), *range(16, 20), *range(21, 24)))
_FIELD_COUNTS = {"P": 7, "W": 4, "R": 5, "U": 5, "F": 4}
MAX_UNMODELLED = 1024
# The emulator's initial block gives every pad at time zero (tools/esp32/qemu/README.md, "Patch 0007: pin tap
# (`trace-tap 1`)"), and a tap without them is refused.
ALL_PADS = 40
_MAX_TIME = MAX_DURATION_NS  # the pin trace bound, one name in tracecad.pintrace
# Pads whose reset provenance is supplied by the current emulator patch.
_RESET_PADS = frozenset((*range(20), *range(21, 24), *range(25, 28), 32, 33))


class Unmodelled(Record):
    t_ns: int
    block: str
    offset: int
    value: int


class FaultWrite(Record):
    gpio: int = Field(ge=0, le=39)
    field: str
    # The matrix signal the pad's selector named when the write was made (its `sig<n>` source), or None when unknown.
    source: str | None = None


class FaultReset(Record):
    """A reset record inside a fault pair, with the causes both CPUs reported."""

    mask: int = Field(ge=0, le=0xFFFFFFFF)
    pro_cause: str
    app_cause: str


class FaultMark(Record):
    index: int = Field(ge=0, le=7)
    t_ns: int = Field(ge=0, le=_MAX_TIME)
    events_before: int = Field(ge=0)
    events_inside: int = Field(ge=0)
    resets: list[FaultReset] = Field(default_factory=list)
    writes: list[FaultWrite] = Field(default_factory=list, max_length=64)

    @property
    def resets_inside(self) -> int:
        return len(self.resets)


class Decoded(Record):
    """A truncated tap cannot prove no unmodelled writes or zero configuration writes."""

    trace: PinTrace
    unmodelled: list[Unmodelled]
    truncated: bool
    dropped_tail: str
    faults: list[FaultMark] = Field(default_factory=list)
    # Time of the first configuring write (a W record) per requested pin, keyed by GPIO number.
    first_writes: dict[str, int] = Field(default_factory=dict)
    # Per-pin counts included in the write audit but excluded from first configuration time.
    hold_clear_writes: dict[str, int] = Field(default_factory=dict)
    # The fault-relevant records in the tap's own order, without times (the `sequence` field): each fault
    # boundary (`F<index> begin|end`), each reset with its scope and both causes (`R <mask> <PRO> <APP>`), and each
    # change of a requested sequence_pads GPIO (`P<gpio> <drive>`). Initial states are not in it.
    sequence: list[str] = Field(default_factory=list)


def _cause(code: int) -> str:
    return RESET_CAUSES.get(code, f"UNKNOWN_{code}")


def _scope(mask: int) -> str:
    return _SCOPES.get(mask, f"mask-{mask:x}")


def _error(line: int, reason: str) -> ValueError:
    return ValueError(f"line {line}: {reason}")


class TapCapacity(ValueError):
    pass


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


def _valid_register(gpio: int, register: str) -> bool:
    return register in _REGISTERS and (register != "hold-clear" or gpio in _DIGITAL_HOLD_PADS)


def decode(
    text: str, *, pins: Sequence[int], duration_ns: int, method: Method,
    backend: str = "qemu-esp32", injected: Sequence[tuple[int, str]] = (),
    interventions: Sequence[Intervention] = (), circuit: Circuit | None = None,
    sequence_pads: tuple[int, ...] | None = None,
) -> Decoded:
    """Decode complete lines; truncation prevents claims of no unmodelled or configuring writes."""
    if sequence_pads is None:
        from tracecad.circuits.registry import legacy_acceptance_profile

        sequence_pads = tuple(pulse.gpio for pulse in legacy_acceptance_profile().pulses)
    if len(injected) > MAX_RESETS:
        raise _error(1, f"more than {MAX_RESETS} injected resets")
    if len(interventions) > MAX_INTERVENTIONS:
        raise _error(1, f"more than {MAX_INTERVENTIONS} interventions")
    if any(origin == "circuit" for _, origin in injected) and circuit is None:
        raise ValueError("circuit metadata is required for circuit injection")
    if type(duration_ns) is not int or not 1 <= duration_ns <= _MAX_TIME:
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
    faults: list[FaultMark] = []
    active: FaultMark | None = None
    fault_line = 0
    seen_faults: set[int] = set()
    injections = dict(injected)
    matched: set[int] = set()
    previous = 0
    initial_block = True
    current_source: dict[int, str] = {}
    initial_gpios: set[int] = set()
    power_on_seen = False
    first_writes: dict[str, int] = {}
    hold_clear_writes: dict[str, int] = {}
    sequence: list[str] = []
    reset_pad_time: int | None = None
    reset_pads: set[int] = set()
    for line_no, line in enumerate(lines[1:], 2):
        fields = line.split(" ")
        kind = fields[0]
        if kind not in _FIELD_COUNTS:
            raise _error(line_no, "unknown record type")
        if len(fields) != _FIELD_COUNTS[kind] or any(not field for field in fields):
            raise _error(line_no, "wrong field count")
        timestamp = _number(fields[1], line_no, limit=_MAX_TIME)
        if kind not in ("P", "R") or timestamp != reset_pad_time:
            reset_pad_time = None
        if timestamp < previous:
            raise _error(line_no, "timestamp lower than previous record")
        if timestamp >= duration_ns:
            raise _error(line_no, "timestamp at or above duration")
        if active is not None:
            if kind not in ("P", "W", "R", "U", "F"):
                raise _error(line_no, "record not allowed inside fault pair")
            if timestamp != active.t_ns:
                raise _error(line_no, "fault pair timestamp differs")
        previous = timestamp
        block_end = initial_block and (kind != "P" or timestamp != 0)
        if block_end:
            initial_block = False
            # A cut-off tap may have lost its power-on record; only a complete tap can be faulted for it.
            if not truncated and (kind != "R" or timestamp != 0 or _number(fields[2], line_no, base=16) != _POWER_ON_MASK):
                raise _error(line_no, "missing power-on reset")
        if kind == "F":
            if re.fullmatch(r"[0-7]", fields[2], flags=re.ASCII) is None:
                raise _error(line_no, "invalid fault index")
            index = int(fields[2])
            if fields[3] == "begin":
                if active is not None:
                    raise _error(line_no, "fault pairs cannot nest")
                if index in seen_faults:
                    raise _error(line_no, "fault index already used")
                seen_faults.add(index)
                fault_line = line_no
                sequence.append(f"F{index} begin")
                active = FaultMark(index=index, t_ns=timestamp, events_before=len(events), events_inside=0)
            elif fields[3] == "end":
                if active is None:
                    raise _error(line_no, "fault end without begin")
                if index != active.index:
                    raise _error(line_no, "fault pair index differs")
                active.events_inside = len(events) - active.events_before
                sequence.append(f"F{index} end")
                faults.append(active)
                active = None
            else:
                raise _error(line_no, "invalid fault phase")
        elif kind == "P":
            gpio = _gpio(fields[2], line_no)
            drive = _choice(fields[3], _DRIVES, line_no, "drive")
            pull = _choice(fields[4], _PULLS, line_no, "pull")
            source = _token(fields[5], line_no)
            timed_by = _choice(fields[6], _TIMING, line_no, "timing")
            if source == "reset-pad" and (
                gpio not in _RESET_PADS or (drive, pull, timed_by) != ("hiz", "none", "cpu")
                or (not initial_block and (timestamp != reset_pad_time or gpio in reset_pads))
            ):
                raise _error(line_no, "invalid reset-pad provenance")
            if not initial_block and timestamp == reset_pad_time:
                reset_pads.add(gpio)
            if initial_block and gpio in initial_gpios:
                if gpio in pins:
                    raise _error(line_no, f"duplicate initial state for GPIO {gpio}")
                raise _error(line_no, "repeated pad in the initial block")
            if initial_block:
                initial_gpios.add(gpio)
            current_source[gpio] = source
            if gpio in pins:
                if initial_block:
                    initial[str(gpio)] = PinState(drive=drive, pull=pull)
                else:
                    if len(events) == MAX_EVENTS:
                        raise TapCapacity(str(_error(line_no, "more than 10000 events")))
                    events.append(PinEvent(t_ns=timestamp, gpio=gpio, drive=drive, pull=pull,
                                           source=source, timed_by=timed_by))
                    if gpio in sequence_pads:
                        sequence.append(f"P{gpio} {drive}")
        elif kind == "W":
            gpio = _gpio(fields[2], line_no)
            if not _valid_register(gpio, fields[3]):
                raise _error(line_no, "invalid register")
            if active is not None:
                if len(active.writes) >= 64:
                    raise _error(line_no, "more than 64 fault writes")
                active.writes.append(FaultWrite(gpio=gpio, field=fields[3], source=current_source.get(gpio)))
            if gpio in pins:
                audits[str(gpio)].register_writes += 1
                if fields[3] == "hold-clear":
                    hold_clear_writes[str(gpio)] = hold_clear_writes.get(str(gpio), 0) + 1
                else:
                    first_writes.setdefault(str(gpio), timestamp)
        elif kind == "R":
            mask = _number(fields[2], line_no, base=16)
            cause = _number(fields[3], line_no)
            app_cause = _number(fields[4], line_no)
            reset_pad_time = timestamp if mask == _POWER_ON_MASK or (mask == 0x7 and cause == app_cause) else None
            reset_pads.clear()
            if block_end and mask == _POWER_ON_MASK and timestamp == 0:
                # The power-on record starts the run; it is the origin, not a reset event.
                power_on_seen = True
                continue
            if mask == _POWER_ON_MASK and timestamp == 0:
                raise _error(line_no, "power-on reset outside the start of the run")
            if len(resets) == MAX_RESETS:
                raise TapCapacity(str(_error(line_no, f"more than {MAX_RESETS} resets")))
            sequence.append(f"R {mask:x} {_cause(cause)} {_cause(app_cause)}")
            origin = injections.get(timestamp, "firmware")
            if active is not None:
                if timestamp in injections and origin != "test":
                    raise _error(line_no, "fault reset injection must be test")
                origin = "test"
                active.resets.append(FaultReset(mask=mask, pro_cause=_cause(cause),
                                                app_cause=_cause(app_cause)))
            if timestamp in injections:
                matched.add(timestamp)
            # The PRO CPU's cause is reported only when its bit is set; otherwise the APP CPU's applies.
            reported = cause if mask & _PRO_CPU_BIT else app_cause
            resets.append(ResetEvent(t_ns=timestamp, cause=_cause(reported), scope=_scope(mask),
                                     injected_by=origin))
        else:
            block = _token(fields[2], line_no)
            offset = _number(fields[3], line_no, base=16)
            value = _number(fields[4], line_no, base=16)
            if len(unmodelled) == MAX_UNMODELLED:
                raise TapCapacity(str(_error(line_no, f"more than {MAX_UNMODELLED} unmodelled records")))
            unmodelled.append(Unmodelled(t_ns=timestamp, block=block, offset=offset, value=value))
    if active is not None and not truncated:
        raise _error(fault_line, "fault pair is not closed")
    if len(initial) != len(pins):
        raise _error(len(lines), "missing initial state")
    if initial_gpios != set(range(ALL_PADS)):
        raise _error(len(lines), f"the initial block must give all {ALL_PADS} pads")
    if not power_on_seen and not truncated:
        raise _error(len(lines), "missing power-on reset")
    if set(injections) != matched:
        raise _error(len(lines), "unmatched injected reset")
    trace = PinTrace(
        schema="trace.pin-trace/1", time_base="virtual_ns",
        producer=Producer(backend=backend, method=method), duration_ns=duration_ns,
        pins=list(pins), initial=initial, events=events, resets=resets, audits=audits,
        interventions=list(interventions), circuit=circuit,
        limitations=["tap truncated at end of run"] if truncated else [],
    )
    return Decoded(trace=trace, unmodelled=unmodelled, truncated=truncated, dropped_tail=dropped_tail,
                   faults=faults, first_writes=first_writes, hold_clear_writes=hold_clear_writes, sequence=sequence)
