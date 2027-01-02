"""Bounded live collection and conservative validation of emulator traces."""

import os

from tracecad.esp32.tap import TapCapacity, decode
from tracecad.firmware.adapter import _lab_records
from tracecad.firmware.execution import OUTPUTS, RunFolder
from tracecad.firmware.models import Check, Scenario
from tracecad.firmware.pins import format_pin, is_port_named_target

_MAX_BYTES = 8 * 1024 * 1024
_CHUNK = 64 * 1024
_ICOUNT_ROUNDING_NS = 7
_POWER_ON_MASK = 0xF
_PRO_CPU_BIT = 1
_LEVEL = {"H": 1, "L": 0, "Z": "Z", "X": "X"}


def _pin_events(at_ns: int, gpio: int, drive: str, pull: str, outputs: set[int] | frozenset[int],
                target: str | None = None) -> list[dict]:
    events = [{"at_ns": at_ns, "kind": "gpio", "gpio": gpio, "level": _LEVEL[drive]}]
    if gpio in outputs and drive == "Z" and pull in ("U", "D", "X"):
        name = format_pin(target, gpio) if is_port_named_target(target or "") else f"GPIO{gpio}"
        events.append({"at_ns": at_ns, "kind": "unknown",
                       "detail": f"unmodeled pull on undriven output {name}",
                       "gpio": gpio, "reason": "undriven_pull", "pull": pull})
    return events


class Stream:
    def __init__(self, folder: RunFolder, scenario: Scenario, pins: set[int], *,
                 output_pins: set[int] | frozenset[int] = frozenset()):
        self.folder = folder
        self.scenario = scenario
        self.pins = set(pins)
        checked_outputs = {check.gpio for check in scenario.checks if isinstance(check, Check)}
        self._outputs = output_pins | checked_outputs | {link.output for link in scenario.feedback}
        self._data = {name: bytearray() for name in OUTPUTS}
        self._identities = {}
        self._emitted = {"tap": 0, "lab": 0, "uart": 0}
        self._last_time = 0
        self._restarted = False
        self._finished_events = None
        self._polled_sizes = None
        self.inconclusive_feedback = False
        self.overflowed = False

    @property
    def restarted(self) -> bool:
        return self._restarted

    @property
    def serial(self) -> bytes:
        return bytes(self._data["uart.log"])

    def sizes(self) -> dict[str, int]:
        return {name: len(data) for name, data in self._data.items()}

    def _read(self):
        for name, data in self._data.items():
            try:
                with self.folder.open(name) as source:
                    info = os.fstat(source.fileno())
                    identity = (info.st_dev, info.st_ino)
                    if name in self._identities and self._identities[name] != identity:
                        raise ValueError("trace file replaced")
                    self._identities[name] = identity
                    offset = len(data)
                    if info.st_size < offset or info.st_size > _MAX_BYTES:
                        raise ValueError("trace file truncated or too large")
                    source.seek(offset)
                    chunk = source.read(min(_CHUNK, _MAX_BYTES + 1 - offset))
                    data.extend(chunk)
            except FileNotFoundError:
                if name in self._identities:
                    raise ValueError("trace file disappeared") from None

    def _tap(self, final, partial=False):
        raw = bytes(self._data["tap.txt"])
        if not final:
            raw = raw[:raw.rfind(b"\n") + 1]
        text = raw.decode("ascii")
        decoded = decode(text + ("partial" if partial else ""), pins=sorted(self.pins), duration_ns=self.scenario.end_ns,
                         method="emulated-peripheral")
        if decoded.truncated and not partial:
            raise ValueError("incomplete tap")
        events = []
        resets = iter(decoded.trace.resets)
        initial = True
        for line in text.splitlines()[1:]:
            fields = line.split(" ")
            kind, time = fields[0], int(fields[1])
            if time >= self.scenario.end_ns:
                raise ValueError("tap event outside run")
            if initial and (kind != "P" or time != 0):
                initial = False
                if kind == "R" and time == 0 and int(fields[2], 16) == _POWER_ON_MASK:
                    continue
            if kind == "P" and int(fields[2]) in self.pins:
                gpio = int(fields[2])
                events.extend(_pin_events(time, gpio, fields[3], fields[4], self._outputs))
            elif kind == "R":
                reset = next(resets)
                events.append({"at_ns": time, "kind": "reset",
                               "detail": reset.cause, "scope": reset.scope})
            elif kind == "U":
                events.append({"at_ns": time, "kind": "unknown", "detail": "unmodeled peripheral write"})
        return events

    def _lab(self, final):
        return [event for event, _ in self._lab_parsed(final)]

    def _lab_parsed(self, final):
        raw = bytes(self._data["lab.events"])
        if not final:
            raw = raw[:raw.rfind(b"\n") + 1]
        return _lab_records(raw.decode("ascii"), self.scenario.end_ns)

    def _validate(self, tap, lab, feedback):
        pulls = sorted(map(int, self.scenario.pulls))
        for index, gpio in enumerate(pulls):
            if (index >= len(lab) or lab[index]["kind"] != "input"
                    or lab[index]["at_ns"] != 0 or lab[index]["gpio"] != gpio
                    or lab[index]["level"] != self.scenario.pulls[str(gpio)]):
                raise ValueError("missing initial pull observation")
        remaining = lab[len(pulls):]
        for item in sorted(self.scenario.inputs, key=lambda value: (value.at_ns, value.gpio)):
            match = next((e for e in remaining if e["kind"] == "input" and e["gpio"] == item.gpio), None)
            if match is None or match["at_ns"] < item.at_ns or match["level"] != item.level:
                raise ValueError("missing or invalid scripted input")
            remaining.remove(match)
        if any(event["kind"] == "input" and event["gpio"] in {item.gpio for item in self.scenario.inputs}
               for event in remaining):
            raise ValueError("unexpected scripted input")

        analog = [event for event in remaining if event["kind"] == "analog"]
        expected_analog = sorted(self.scenario.analog or [], key=lambda value: (value.at_ns, value.gpio))
        if len(analog) != len(expected_analog) or any(
            event["pin"] != item.gpio or event["mv"] != item.mv or event["at_ns"] < item.at_ns
            for event, item in zip(analog, expected_analog)
        ):
            raise ValueError("missing or invalid analog input")

        inconclusive_feedback = False
        for link in self.scenario.feedback:
            observed = [event for event, source in feedback
                        if source == link.output and event["gpio"] == link.input]
            source = [event for event in tap if event["kind"] == "gpio" and event["gpio"] == link.output]
            if not source:
                raise ValueError("missing feedback source")
            expected = []
            previous = object()
            for event in source:
                value = event["level"]
                if value == previous:
                    continue
                previous = value
                if event["at_ns"] + link.delay_ns >= self.scenario.end_ns:
                    continue
                if type(value) is int and link.inverted:
                    value = 1 - value
                if value == "Z":
                    value = self.scenario.pulls.get(str(link.input), "Z")
                expected.append((event["at_ns"] + link.delay_ns, str(value)))
            if len(observed) > len(expected):
                raise ValueError("missing or unexpected feedback application")
            if any(record["at_ns"] < time or str(record["level"]) != value
                   for record, (time, value) in zip(observed, expected)):
                raise ValueError("invalid feedback application")
            missing = expected[len(observed):]
            if any(time < self.scenario.end_ns - _ICOUNT_ROUNDING_NS for time, _ in missing):
                raise ValueError("missing or unexpected feedback application")
            inconclusive_feedback |= bool(missing)
        if len(feedback) != sum(e["kind"] == "feedback" for e in lab):
            raise ValueError("invalid feedback records")
        if any(not any(source == link.output and event["gpio"] == link.input
                       for link in self.scenario.feedback) for event, source in feedback):
            raise ValueError("unexpected feedback link")
        self.inconclusive_feedback = inconclusive_feedback

    def poll(self) -> list[dict]:
        if self._finished_events is None:
            self._read()
        sizes = self.sizes()
        if sizes == self._polled_sizes:
            return []
        previous_sizes = self._polled_sizes
        self._polled_sizes = sizes
        result = []
        for name, filename, parser in (("tap", "tap.txt", self._tap), ("lab", "lab.events", self._lab)):
            if previous_sizes is not None and previous_sizes[filename] == sizes[filename]:
                continue
            try:
                events = parser(False)
            except TapCapacity:
                self.overflowed = True
                continue
            except (ValueError, UnicodeError):
                continue
            if name == "lab":
                events = [event for event in events if event.get("gpio", event.get("pin")) in self.pins]
            if len(events) < self._emitted[name]:
                raise ValueError("trace events lost")
            result.extend(events[self._emitted[name]:])
            self._emitted[name] = len(events)
        self._last_time = max(self._last_time, *(event["at_ns"] for event in result), 0)
        count = len(self._data["uart.log"])
        if count > self._emitted["uart"]:
            result.append({"at_ns": self._last_time,
                           "kind": "uart", "detail": f"{count - self._emitted['uart']} bytes (untimed)"})
            self._emitted["uart"] = count
        return result

    def finish(self, partial: bool = False) -> list[dict]:
        if self._finished_events is not None:
            return list(self._finished_events)
        while True:
            sizes = tuple(len(data) for data in self._data.values())
            self._read()
            if sizes == tuple(len(data) for data in self._data.values()):
                break
        if any(name not in self._identities for name in self._data):
            raise ValueError("missing trace file")
        for name in self._data:
            with self.folder.open(name) as source:
                info = os.fstat(source.fileno())
                if ((info.st_dev, info.st_ino) != self._identities[name]
                        or info.st_size != len(self._data[name])):
                    raise ValueError("trace file changed")
                for offset in range(0, info.st_size, _CHUNK):
                    if source.read(_CHUNK) != self._data[name][offset:offset + _CHUNK]:
                        raise ValueError("trace file changed")
        try:
            tap = self._tap(not partial, partial=partial)
            records = self._lab_parsed(not partial)
        except UnicodeError as error:
            raise ValueError("invalid trace encoding") from error
        lab = [event for event, _ in records]
        feedback = [(event, source) for event, source in records if event["kind"] == "feedback"]
        self._validate(tap, lab, feedback)
        raw = bytes(self._data["tap.txt"])
        if partial:
            raw = raw[:raw.rfind(b"\n") + 1]
        for line in raw.decode("ascii").splitlines()[1:]:
            if not line.startswith("R "):
                continue
            _, timestamp, raw_mask, _, _ = line.split(" ")
            mask = int(raw_mask, 16)
            if mask & _PRO_CPU_BIT and (int(timestamp) != 0 or mask != _POWER_ON_MASK):
                self._restarted = True
                break
        events = sorted(tap + [event for event in lab if event.get("gpio", event.get("pin")) in self.pins],
                        key=lambda event: event["at_ns"])
        if self._data["uart.log"]:
            events.append({"at_ns": max((event["at_ns"] for event in events), default=0),
                           "kind": "uart", "detail": f'{len(self._data["uart.log"])} bytes (untimed)'})
        self._finished_events = list(events)
        return events
