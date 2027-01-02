"""Reads what an emulator writes while it runs. It reads every byte once and frees it.

A user's run has no fixed size, and evidence has fixed limits. `stream.py`, which network experiments use, keeps everything
and reads it again at every look. Both give the same events, and tests hold them equal.
"""

import hashlib
import os
from array import array
from collections import deque
from collections.abc import Iterator
from math import inf

from tracecad.esp32.tap import (
    _DRIVES,
    _FIELD_COUNTS,
    _POWER_ON_MASK,
    _PRO_CPU_BIT,
    _PULLS,
    _RESET_PADS,
    _TIMING,
    ALL_PADS,
    MAX_UNMODELLED,
    _cause,
    _choice,
    _gpio,
    _number,
    _scope,
    _token,
    _valid_register,
)
from tracecad.firmware.adapter import _NUMBER, _lab_records
from tracecad.firmware.models import (
    LONGEST_NS,
    UART_BYTE_NS,
    Check,
    Scenario,
    SerialMatches,
)
from tracecad.firmware.pins import (
    RENODE_STM32F4,
    SCRIPTED_PROFILES,
    STM32F411_TARGET,
    target_gpios,
)
from tracecad.firmware.records import MAX_BATCH_EVENTS, LastSerial
from tracecad.firmware.stream import _ICOUNT_ROUNDING_NS, _pin_events
from tracecad.pintrace import MAX_RESETS

Batch = tuple[list[dict], bytes]
_CHUNK = 64 * 1024
_MAX_SERIAL_BATCH = 1024 * 1024
_MAX_LINE = 256
QUALIFICATION_MAX_UART_BYTES = 8 * 1024 * 1024
_LAB_HEADER = "trace-lab 1"
_TAP_HEADER = "trace-tap 1"
_LEVELS = (0, 1, "Z", "X")


class _Output:
    """One file of the emulator, read once from its beginning to its end."""

    def __init__(self, stage, name: str):
        self.stage, self.name = stage, name
        self.offset = 0
        self.size = 0  # At the last look.
        self._identity = None

    def exists(self) -> bool:
        return self._identity is not None

    def read(self) -> bytes:
        """The next piece, which nobody can read again. Empty at the end of what is there."""
        try:
            source = self.stage.open(self.name)
        except FileNotFoundError:
            if self.exists():
                raise ValueError("trace file disappeared") from None
            return b""
        with source:
            info = os.fstat(source.fileno())
            identity = (info.st_dev, info.st_ino)
            if self.exists() and self._identity != identity:
                raise ValueError("trace file replaced")
            self._identity = identity
            if info.st_size < self.offset:
                raise ValueError("trace file truncated")
            self.size = info.st_size
            source.seek(self.offset)
            data = source.read(_CHUNK)
        if data:
            self.offset += len(data)
            self.stage.forget(self.name, self.offset)
        return data


class _Lines:
    """The complete lines of an output, decoded to `(at_ns, event)`, that nobody has taken yet."""

    header: str

    def __init__(self, stage, name: str, end_ns: int):
        self.output = _Output(stage, name)
        self.end_ns = end_ns
        self.waiting: deque[tuple[int, object]] = deque()
        self.last_ns = 0
        self.is_read = False  # To its end, during this look.
        self._rest = b""
        self._has_header = False

    def read(self) -> None:
        data = self.output.read()
        self.is_read = not data
        complete, newline, rest = (self._rest + data).rpartition(b"\n")
        if len(rest) > _MAX_LINE:
            raise ValueError("invalid trace line")
        self._rest = rest
        if not newline:
            return
        try:
            lines = complete.decode("ascii").split("\n")
        except UnicodeError as error:
            raise ValueError("invalid trace encoding") from error
        if not self._has_header:
            if lines.pop(0) != self.header:
                raise ValueError("invalid trace header")
            self._has_header = True
        if lines:
            self._decode(lines)

    def _decode(self, lines: list[str]) -> None:
        raise NotImplementedError

    def _advance(self, at_ns: int) -> None:
        if at_ns < self.last_ns:
            raise ValueError("timestamp lower than previous record")
        if at_ns >= self.end_ns:
            raise ValueError("trace event outside run")
        self.last_ns = at_ns

    def fetch(self) -> None:
        """Have the next event here, unless there is none. No more than one piece of the file is ever kept."""
        while not self.waiting and not self.is_read:
            self.read()

    def next_ns(self, otherwise: int) -> int:
        """The time of the next event. After `fetch`, no event before `otherwise` is missing if there is none."""
        return self.waiting[0][0] if self.waiting else otherwise

    def check_complete(self) -> None:
        if not self._has_header or self._rest:
            raise ValueError("incomplete trace")


class _Tap(_Lines):
    """The pins as the chip drives them, by the rules of tracecad.esp32.tap.decode. Of its limits only evidence has those
    for resets and unmodeled writes."""

    header = _TAP_HEADER

    def __init__(self, stage, end_ns: int, pins: set[int], outputs: set[int], *, evidence: bool = False,
                 c6: bool = False, target: str | None = None):
        super().__init__(stage, "tap.txt", end_ns)
        self._c6 = c6
        self._target = target
        self._pads = target_gpios(target) if target == STM32F411_TARGET else range(31 if c6 else ALL_PADS)
        self._resets_left, self._unmodeled_left = (MAX_RESETS, MAX_UNMODELLED) if evidence else (inf, inf)
        self.pins, self.outputs = pins, outputs
        self.restarted = False
        self._initial: set[int] | None = set()  # The pads of the first block, until it is complete.
        self._reset_pad_ns: int | None = None
        self._reset_pads: set[int] = set()

    def _decode(self, lines: list[str]) -> None:
        for number, line in enumerate(lines, 1):
            fields = line.split(" ")
            kind = fields[0]
            if kind == "F" or (self._c6 and kind == "W") or len(fields) != _FIELD_COUNTS.get(kind) or not all(fields):
                raise ValueError("invalid tap record")
            at_ns = _number(fields[1], number, limit=LONGEST_NS)
            self._advance(at_ns)
            if self._initial is not None and (kind != "P" or at_ns != 0):
                self._begin(kind, at_ns, fields)
                continue
            if kind not in ("P", "R") or at_ns != self._reset_pad_ns:
                self._reset_pad_ns = None
            if kind == "P":
                self._pin(at_ns, fields, number)
            elif kind == "R":
                self._reset(at_ns, fields, number)
            elif kind == "U":
                _token(fields[2], number)
                _number(fields[3], number, base=16)
                _number(fields[4], number, base=16)
                self._unmodeled_left -= 1
                if self._unmodeled_left < 0:
                    raise ValueError("unmodeled record capacity reached")
                self.waiting.append((at_ns, {"at_ns": at_ns, "kind": "unknown", "detail": "unmodeled peripheral write"}))
            else:
                gpio = _gpio(fields[2], number)
                if not _valid_register(gpio, fields[3]):
                    raise ValueError("invalid register")

    def _begin(self, kind: str, at_ns: int, fields: list[str]) -> None:
        """The first record after the block of all pads is the power-on reset."""
        if self._initial != set(self._pads):
            raise ValueError("the initial block must give all pads")
        if kind != "R" or at_ns != 0 or _number(fields[2], 1, base=16) != _POWER_ON_MASK:
            raise ValueError("missing power-on reset")
        _number(fields[3], 1)
        _number(fields[4], 1)
        if self._c6 and fields[2:] != ["f", "1", "1"]:
            raise ValueError("invalid ESP32-C6 power-on reset")
        self._initial = None
        self._reset_pad_ns = 0

    def _pin(self, at_ns: int, fields: list[str], number: int) -> None:
        gpio = _number(fields[2], number, limit=127) if self._c6 else _gpio(fields[2], number)
        drive = _choice(fields[3], _DRIVES, number, "drive")
        pull = _choice(fields[4], _PULLS, number, "pull")
        source = _token(fields[5], number)
        timing = _choice(fields[6], _TIMING, number, "timing")
        if self._c6 and (gpio not in self._pads or source not in ("gpio", "reset", "unknown")
                         or (source == "reset" and (drive != "hiz" or
                             (pull != "none" and (self._target != STM32F411_TARGET or pull not in ("up", "down")))))
                         or (source == "unknown" and drive != "unknown")):
            raise ValueError("invalid ESP32-C6 pad")
        if source == "reset-pad" and (
            gpio not in _RESET_PADS or (drive, pull, timing) != ("hiz", "none", "cpu")
            or (self._initial is None and (at_ns != self._reset_pad_ns or gpio in self._reset_pads))
        ):
            raise ValueError("invalid reset-pad provenance")
        if self._initial is not None:
            if gpio in self._initial:
                raise ValueError("repeated pad in the initial block")
            self._initial.add(gpio)
        elif at_ns == self._reset_pad_ns:
            self._reset_pads.add(gpio)
        if gpio not in self.pins:
            return
        self.waiting.extend((at_ns, event) for event in
                            _pin_events(at_ns, gpio, fields[3], fields[4], self.outputs, target=self._target))

    def _reset(self, at_ns: int, fields: list[str], number: int) -> None:
        mask = _number(fields[2], number, base=16)
        cause, app_cause = (_number(field, number) for field in fields[3:])
        if self._c6 and (mask != _POWER_ON_MASK or cause != app_cause):
            raise ValueError("invalid ESP32-C6 reset")
        if mask == _POWER_ON_MASK and at_ns == 0:
            raise ValueError("power-on reset outside the start of the run")
        self._resets_left -= 1
        if self._resets_left < 0:
            raise ValueError("reset capacity reached")
        self._reset_pad_ns = at_ns if mask == _POWER_ON_MASK or (mask == 0x7 and cause == app_cause) else None
        self._reset_pads.clear()
        self.restarted |= bool(mask & _PRO_CPU_BIT)
        reported = cause if mask & _PRO_CPU_BIT else app_cause
        scope = "digital" if self._c6 else _scope(mask)
        self.waiting.append((at_ns, {"at_ns": at_ns, "kind": "reset", "detail": _cause(reported), "scope": scope}))

    def check_complete(self) -> None:
        super().check_complete()
        if self._initial is not None:
            raise ValueError("missing power-on reset")


class _Lab(_Lines):
    """What was applied to the pins from outside. A feedback event keeps the output it follows."""

    header = _LAB_HEADER

    def __init__(self, stage, end_ns: int, *, c6: bool = False, target: str | None = None):
        super().__init__(stage, "lab.events", end_ns)
        self._c6 = c6
        self._allowed_gpios = target_gpios(target) if target == STM32F411_TARGET else None
        self.terminal_sizes: tuple[int, int] | None = None

    def _decode(self, lines: list[str]) -> None:
        if self.terminal_sizes is not None:
            raise ValueError("lab records after terminal time")
        if self._c6 and lines[-1].startswith("E "):
            fields = lines.pop().split(" ")
            if (len(fields) != 4 or fields[1] != str(self.end_ns)
                    or not all(_NUMBER.fullmatch(field) for field in fields[2:])):
                raise ValueError("invalid ESP32-C6 terminal record")
            self.terminal_sizes = int(fields[2]), int(fields[3])
            if not lines:
                return
        records = _lab_records("\n".join((_LAB_HEADER, *lines, "")), self.end_ns, c6=self._c6,
                               allowed_gpios=self._allowed_gpios)
        self._advance(records[0][0]["at_ns"])
        self._advance(records[-1][0]["at_ns"])
        for _, (event, output) in zip(lines, records, strict=True):
            self.waiting.append((event["at_ns"], (event, output)))


class _Edges:
    """What a feedback still has to apply: 9 bytes for each, as a long delay can hold back millions."""

    def __init__(self, link, pulls: dict[str, int]):
        self.link = link
        self._floating = pulls.get(str(link.input), "Z")
        self._times, self._levels = array("q"), bytearray()
        self._first = 0
        self._previous = None
        self.has_source = False

    def __len__(self) -> int:
        return len(self._times) - self._first

    def follow(self, event: dict, end_ns: int) -> None:
        """A new level of the output."""
        self.has_source = True
        level = event["level"]
        if level == self._previous:
            return
        self._previous = level
        at_ns = event["at_ns"] + self.link.delay_ns
        if at_ns >= end_ns:
            return
        if type(level) is int and self.link.inverted:
            level = 1 - level
        self._times.append(at_ns)
        self._levels.append(_LEVELS.index(self._floating if level == "Z" else level))

    def apply(self, event: dict) -> None:
        if not len(self):
            raise ValueError("missing or unexpected feedback application")
        if event["at_ns"] < self._times[self._first] or event["level"] != _LEVELS[self._levels[self._first]]:
            raise ValueError("invalid feedback application")
        self._first += 1
        if self._first == _CHUNK:
            del self._times[:_CHUNK], self._levels[:_CHUNK]
            self._first = 0

    def next_ns(self) -> int | None:
        return self._times[self._first] if len(self) else None


class _Expected:
    """Compares what was applied to the pins with what the scenario asks for, one event after the other."""

    def __init__(self, scenario: Scenario, *, live: bool = False, c6: bool = False):
        self.end_ns = scenario.end_ns
        self._live = live
        self._input_slack = _ICOUNT_ROUNDING_NS if c6 else inf
        self.inconclusive_feedback = False
        self._pulls = deque(sorted((int(gpio), level) for gpio, level in scenario.pulls.items()))
        self._inputs: dict[int, deque] = {}
        for item in sorted(scenario.inputs, key=lambda item: item.at_ns):
            self._inputs.setdefault(item.gpio, deque()).append(item)
        self._analog = deque(sorted(scenario.analog or [], key=lambda item: (item.at_ns, item.gpio)))
        self._feedback = {(link.output, link.input): _Edges(link, scenario.pulls) for link in scenario.feedback}
        self._sources: dict[int, list[_Edges]] = {}
        for (output, _), edges in self._feedback.items():
            self._sources.setdefault(output, []).append(edges)

    def drive(self, event: dict) -> None:
        if event["kind"] == "gpio":
            for edges in self._sources.get(event["gpio"], ()):
                edges.follow(event, self.end_ns)

    def apply(self, event: dict, output: int | None) -> None:
        if self._pulls and (not self._live or event["kind"] != "analog"):
            if (event["kind"], event["at_ns"], event.get("gpio"), event.get("level")) != ("input", 0, *self._pulls.popleft()):
                raise ValueError("missing initial pull observation")
        elif event["kind"] == "input":
            self._apply_input(event)
        elif event["kind"] == "analog":
            item = self._analog.popleft() if self._analog else None
            if item is not None:
                if (event["pin"], event["mv"]) == (item.gpio, item.mv) and event["at_ns"] >= item.at_ns:
                    return
            elif self._live and 32 <= event["pin"] <= 39 and 0 <= event["mv"] <= 3300:
                return
            raise ValueError("missing or invalid analog input")
        elif (output, event["gpio"]) not in self._feedback:
            raise ValueError("unexpected feedback link")
        else:
            self._feedback[output, event["gpio"]].apply(event)

    def _apply_input(self, event: dict) -> None:
        """Inputs of pins without a script come from a person, and the caller knows them."""
        scripted = self._inputs.get(event["gpio"])
        if scripted is None:
            return
        if not scripted:
            raise ValueError("unexpected scripted input")
        item = scripted.popleft()
        if not 0 <= event["at_ns"] - item.at_ns <= self._input_slack or event["level"] != item.level:
            raise ValueError("missing or invalid scripted input")

    def finish(self) -> None:
        if self._pulls:
            raise ValueError("missing initial pull observation")
        if any(self._inputs.values()):
            raise ValueError("missing or invalid scripted input")
        if self._analog:
            raise ValueError("missing or invalid analog input")
        for edges in self._feedback.values():
            if not edges.has_source:
                raise ValueError("missing feedback source")
            if len(edges):
                if edges.next_ns() < self.end_ns - _ICOUNT_ROUNDING_NS:
                    raise ValueError("missing or unexpected feedback application")
                self.inconclusive_feedback = True


class Recorder:
    """Turns the files of a run into events in the order of time, and frees what it has read.

    The order is `(at_ns, chip before lab, order in the file)` and does not depend on when somebody looks: QEMU's clock is
    read before the files, and only events before it are handed out. `evidence` gives the record its fixed limits.
    """

    def __init__(self, stage, scenario: Scenario, pins: set[int], *, evidence: bool = False, live: bool = False,
                 profile: str = "qemu-esp32"):
        self.stage, self.pins = stage, pins
        if profile != "qemu-esp32" and profile not in SCRIPTED_PROFILES:
            raise ValueError("unsupported recorder profile")
        c6 = profile in SCRIPTED_PROFILES
        self.target = STM32F411_TARGET if profile == RENODE_STM32F4 else (
            "esp32-c6-mini-1-n4" if c6 else None)
        self.c6_evidence = {"app_ns": None, "terminal_ns": None} if c6 else None
        self._application = False
        outputs = {check.gpio for check in scenario.checks if isinstance(check, Check)}
        outputs |= {link.output for link in scenario.feedback}
        self._tap = _Tap(stage, scenario.end_ns, pins, outputs, evidence=evidence, c6=c6, target=self.target)
        self._lab = _Lab(stage, scenario.end_ns, c6=c6, target=self.target)
        self._uart = _Output(stage, "uart.log")
        self._most_serial = QUALIFICATION_MAX_UART_BYTES if evidence else inf
        self._expected = _Expected(scenario, live=live, c6=c6)
        self._end_ns = scenario.end_ns
        self._last_ns = 0
        self.reached_ns = 0  # Every event before this moment has been handed out.
        self.serial_matches = SerialMatches(scenario.checks)
        self._rx = deque((item.at_ns + (index + 1) * UART_BYTE_NS, byte)
                         for item in scenario.uart or [] for index, byte in enumerate(bytes.fromhex(item.hex)))
        self._timed_uart = c6 or bool(scenario.uart)
        self._tx_hash, self._raw_hash = hashlib.sha256(), hashlib.sha256()

    @property
    def restarted(self) -> bool:
        return self._tap.restarted

    @property
    def inconclusive_feedback(self) -> bool:
        return self._expected.inconclusive_feedback

    def poll(self) -> Batch:
        """What is new, at most MAX_BATCH_EVENTS events. Nothing new: an empty list and no bytes."""
        return self._batch(self.stage.clock() or 0)

    def finish(self, partial: bool) -> Iterator[Batch]:
        """The last batches, once the emulator has ended. Raises ValueError if the record is not what the scenario asks for.

        `partial` says that the run was ended early: its record then ends at the last clock of the emulator."""
        clock_ns = min(self.stage.clock() or 0, self._end_ns) if partial else self._end_ns
        while any(batch := self._batch(clock_ns)):
            yield batch
        if partial:
            return
        if not self._uart.exists():
            raise ValueError("missing trace file")
        self._tap.check_complete()
        self._lab.check_complete()
        self._expected.finish()
        if self._timed_uart:
            if self._rx or self._tx_hash.digest() != self._raw_hash.digest():
                raise ValueError("incomplete or inconsistent UART trace")
            self.serial_matches._verified = True
        if self.c6_evidence is not None:
            # Drain every observed event, but never report the requested end as a measured clock.
            clock = self.stage.clock()
            self.reached_ns = clock if type(clock) is int and 0 <= clock <= self._end_ns else 0
            if self._lab.terminal_sizes is None:
                return
            if self._lab.terminal_sizes != (self._tap.output.offset, self._uart.offset):
                raise ValueError("inconsistent ESP32-C6 terminal sizes")
            if self.reached_ns == self._end_ns:
                self.c6_evidence["terminal_ns"] = self._end_ns

    def last_serial(self) -> LastSerial:
        """The next piece of the output after a failure, for people only: no check hears of it."""
        start = self._uart.offset
        return LastSerial(start, self._uart.read(), self._uart.size)

    def _batch(self, clock_ns: int) -> Batch:
        events = self._events(clock_ns)
        serial = self._read_serial()
        if events:
            self._last_ns = events[-1]["at_ns"]
        if serial:
            events.append({"at_ns": self._last_ns, "kind": "uart", "detail": f"{len(serial)} bytes (untimed)"})
        return events, serial

    def _events(self, clock_ns: int) -> list[dict]:
        """What cannot be handed out yet stays in the files. So neither an emulator that writes faster than the ledger
        stores nor many events at one instant fill this memory."""
        events: list[dict] = []
        tap, lab = self._tap, self._lab
        tap.is_read = lab.is_read = False
        room = MAX_BATCH_EVENTS - 1  # The last one is for the note about serial output.
        while True:
            tap.fetch()
            lab.fetch()
            tap_ns, lab_ns = tap.next_ns(clock_ns), lab.next_ns(clock_ns)
            next_ns = min(tap_ns, lab_ns, clock_ns)
            if next_ns == clock_ns or len(events) >= room:
                self.reached_ns = max(self.reached_ns, next_ns)
                return events
            if tap_ns <= lab_ns:
                event = tap.waiting.popleft()[1]
                if self.c6_evidence is not None:
                    if event["kind"] == "reset":
                        self._application = False
                        self.serial_matches.restart()
                    elif event["kind"] == "gpio" and not self._application:
                        event["boot"] = True
                self._expected.drive(event)
            else:
                event, output = lab.waiting.popleft()[1]
                if event["kind"] == "application":
                    if self._application:
                        raise ValueError("repeated ESP32-C6 application entry")
                    self._application = True
                    if self.c6_evidence["app_ns"] is None:
                        self.c6_evidence["app_ns"] = event["at_ns"]
                    continue
                if event["kind"] in ("uart-rx", "uart-tx"):
                    if not self._timed_uart:
                        raise ValueError("unexpected UART trace")
                    if event["kind"] == "uart-rx":
                        if not self._rx:
                            raise ValueError("unexpected UART input echo")
                        expected_ns, expected_byte = self._rx.popleft()
                        if not expected_ns <= event["at_ns"] <= expected_ns + _ICOUNT_ROUNDING_NS or event["byte"] != expected_byte:
                            raise ValueError("invalid UART input echo")
                    else:
                        data = bytes([event["byte"]])
                        self._tx_hash.update(data)
                        if self._application:
                            self.serial_matches.feed(data)
                        self.serial_matches.feed_timed(event["at_ns"], event["byte"])
                    continue
                self._expected.apply(event, output)
                if event.get("gpio", event.get("pin")) not in self.pins:
                    continue
            events.append(event)

    def _read_serial(self) -> bytes:
        pieces, size = [], 0
        while size < _MAX_SERIAL_BATCH and (data := self._uart.read()):
            pieces.append(data)
            size += len(data)
        if self._uart.offset > self._most_serial:
            raise ValueError("serial output limit exceeded")
        serial = b"".join(pieces)
        if self._timed_uart:
            self._raw_hash.update(serial)
        if self.c6_evidence is None:
            self.serial_matches.feed(serial)
        return serial
