"""Lab script and records of the patched ESP32 emulator, as the coupling uses them.

The script declares the chip's enable, its supply and its digital inputs. The records are the
echo of the script and the pin tap. What the emulator cannot state stays unknown, except the
reset state of a pad, which the ESP32 datasheet documents.
"""

import math
import re
from collections.abc import Iterable, Sequence

from tracecad.esp32.tap import RESET_CAUSES, TapCapacity, decode

from .history import (
    DETECTOR,
    ENABLE,
    NS,
    Doubt,
    GuestRun,
    InputEvent,
    Observation,
    PadChange,
    Reset,
    in_time,
)
from .loop import GuestFailure

# ESP-IDF v4.4.7, components/esp_system/port/soc/esp32/Kconfig.system, ESP32_BROWNOUT_DET_LVL_SEL_0 to 7.
DETECTOR_MV = (2430, 2480, 2580, 2620, 2670, 2700, 2770, 2800)
_BELOW_DETECTOR_MV, _ABOVE_DETECTOR_MV = 2330, 3300
# The flash of these modules works from 2.7 to 3.6 V: GD25Q32C datasheet, see tools/esp32/qemu/README.md, patch 0021.
_FLASH_MV = (2700, 3600)
# A CPU that runs applies a scripted line at its next instruction: up to 7 ns late at the fixed 8 ns per instruction.
_LATEST_NS = 7
_DETECTOR_ECHO = "B"
# Records of the emulator with a known meaning. Any other one is an access that no model covers.
_KNOWN_DOUBTS = {
    ("spi_flash", None): "from then on a real flash may hold something else than the emulated one, or answer in another way",
    ("rtc_cntl", "d4"): ("no reference says how the brown-out detector's own reset ends, because the supply came back "
                         "while it waited or its wait is too short"),
    ("wifi", None): "the radio lost a frame because a supply dip had switched it off",
    ("chip_pu", None): "the enable pulse may be too short to reset the chip",
    ("flash_supply", "0"): "the chip read code or data from its flash while this had no valid supply, or had only just got it",
    ("flash_supply", "1"): "the chip sent its flash a command while this had no valid supply, or had only just got it",
}
# A wrong instruction can do anything, but only until the next reset. A doubt about the flash itself outlasts every reset.
_EXECUTION_DOUBTS = {("flash_supply", "0")}

# ESP32 datasheet v5.3, appendix A.4 (IO_MUX): every output is disabled during and after a reset, with these pulls.
# Pads whose function 0 is not an input or the GPIO itself (UART0 TX, MTDO and the flash) are left to the emulator.
_RELEASED_AFTER_RESET = frozenset({0, 2, 3, 4, 5, 12, 13, 14, 16, 17, 18, 19, 21, 22, 23, 25, 26, 27, *range(32, 40)})
_PULL_AFTER_RESET = {**dict.fromkeys((0, 1, 3, 5, *range(6, 12), 14, 15), "U"), **dict.fromkeys((2, 4, 12, 13), "D")}
_PULLED_ONLY_AFTER_RESET = frozenset({13, 14})
_DRIVES = {"H": "1", "L": "0", "Z": "Z", "X": "X"}
_FROZEN_OR_ROUTED = ("hold", "rtc")

_CHIP_MASK, _DIGITAL_BIT, _RTC_BIT, _PRO_CPU_BIT, _APP_CPU_MASK = 0xF, 0x4, 0x8, 0x1, 0x2
_POWER_ON, _SOFTWARE, _SOFTWARE_CPU, _BROWN_OUT = 1, 3, 12, 15
_WATCHDOGS = frozenset({4, 7, 8, 9, 11, 13, 16})
_UNKNOWN = "unknown"
_SCOPES = {0xF: "chip", 0x7: "digital", 0x1: "pro-cpu", 0x2: "app-cpu", 0x3: "both-cpus"}
_ECHO = re.compile(r"(?:I (\d+) (\d+) ([01])|E (\d+) ([01])|V (\d+) (\d+)|B (\d+) ([01]) ([0-7]))", re.ASCII)


def held_pull(gpio: int) -> str:
    """The documented pull while the chip is held in reset."""
    return "N" if gpio in _PULLED_ONLY_AFTER_RESET else _PULL_AFTER_RESET.get(gpio, "N")


def _supply_mv(levels_below: int) -> int:
    """A voltage between the detector levels that stand for this count."""
    if levels_below == 0:
        return _BELOW_DETECTOR_MV
    if levels_below == len(DETECTOR_MV):
        return _ABOVE_DETECTOR_MV
    return sum(DETECTOR_MV[levels_below - 1:levels_below + 1]) // 2


def flash_doubts(inputs: Sequence[InputEvent], observation: Observation) -> list[Doubt]:
    """Every time the chip runs with a supply outside the range of its flash, as the circuit shows it.

    The emulator hears of the supply only through the levels of the detector, and only while the chip is on. If it does not
    hear of it, it cannot report a command that may have changed the flash, and the doubt says so.
    """
    low, high = (mv / 1000 for mv in _FLASH_MV)
    found = []
    for spell in observation.view.outside(low, high):
        seen = [event.value for event in inputs if event.channel == DETECTOR and event.at_ns <= math.ceil(spell.start_s * NS)]
        told = bool(seen) and spell.extreme_v < low and _supply_mv(seen[-1]) < _FLASH_MV[0]
        text = f"the chip runs with a supply outside the {low:g} to {high:g} V of its flash"
        unnoticed = "" if told else ", and the emulator does not hear of it, so a command to the flash would go unnoticed"
        found.append(Doubt(spell.start_s, text + unnoticed, execution=True))
    return found


def _line(event: InputEvent) -> tuple[str, int, tuple[int, ...]] | None:
    """Kind, time and arguments of the script line of an input event."""
    if event.channel == ENABLE:
        # The chip is on unless the script says otherwise.
        return None if event.at_ns == 0 and event.value else ("E", event.at_ns, (event.value,))
    if event.channel == DETECTOR:
        return "V", event.at_ns, (_supply_mv(event.value),)
    return "I", event.at_ns, (int(event.channel.removeprefix("gpio")), event.value)


def _switches_off(event: InputEvent) -> bool:
    return event.channel == ENABLE and not event.value


def _lines(inputs: Iterable[InputEvent]) -> list[tuple[str, int, tuple[int, ...]]]:
    """The script's lines. Those of one nanosecond apply in order, so a chip switches off first."""
    ordered = sorted(inputs, key=lambda event: (event.at_ns, not _switches_off(event)))
    switched = [event.at_ns for event in ordered if event.channel == ENABLE]
    if len(set(switched)) < len(switched):
        raise GuestFailure("the chip switches on and off within one nanosecond")
    return [line for line in map(_line, ordered) if line]


def lab_script(inputs: Iterable[InputEvent]) -> str:
    """The emulator's script of an input history."""
    return "".join(f"{kind} {at_ns} {' '.join(map(str, arguments))}\n" for kind, at_ns, arguments in _lines(inputs))


def reset_tie_doubts(observation: Observation) -> list[Doubt]:
    """The lab script cannot deliver a pre-reset crossing on the reset's own tick."""
    doubts = []
    for triple, placement in observation.view._placed_triples.items():
        reset = next((i for i, change in enumerate(triple.changes) if change.channel == ENABLE), None)
        if reset is None:
            continue
        tied = [i for i, rank in enumerate(placement.order.ticks) if i != reset and rank == placement.order.ticks[reset]]
        if any(i not in placement.order.after_reset for i in tied):
            doubts.append(Doubt(placement.times_s[reset], "the ESP32 script switches off first at a tied tick, "
                                "so it cannot witness a crossing before reset on that tick"))
    return doubts


def _echoes(text: str, end_ns: int) -> list[tuple[str, int, tuple[int, ...]]]:
    lines = text.split("\n")
    if lines[0] != "trace-lab 1" or lines[-1]:
        raise GuestFailure("incomplete event stream of the emulator")
    found, previous = [], 0
    for line in lines[1:-1]:
        match = _ECHO.fullmatch(line)
        at_ns, *arguments = (int(value) for value in match.groups() if value is not None) if match else (-1,)
        if not previous <= at_ns < end_ns:
            raise GuestFailure(f"invalid event of the emulator: {line[:80]!r}")
        previous = at_ns
        found.append((line[0], at_ns, tuple(arguments)))
    return found


def _check_applied(echoes: Sequence[tuple], inputs: Sequence[InputEvent]) -> None:
    """The emulator applies exactly the lines of the script, in their order and on time."""
    script = _lines(inputs)
    applied = [echo for echo in echoes if echo[0] != _DETECTOR_ECHO]
    for (kind, requested_ns, wanted), (found, at_ns, arguments) in zip(script, applied, strict=False):
        if (kind, wanted) != (found, arguments):
            raise GuestFailure(f"the emulator applied an unexpected {found} line at {at_ns} ns, before or instead of the "
                               f"{kind} line of {requested_ns} ns")
        if not 0 <= at_ns - requested_ns <= _LATEST_NS:
            raise GuestFailure(f"the emulator applied the {kind} line of {requested_ns} ns late, at {at_ns} ns")
    if len(applied) > len(script):
        kind, at_ns, _ = applied[len(script)]
        raise GuestFailure(f"the emulator applied an unexpected {kind} line at {at_ns} ns")
    if len(applied) < len(script):
        raise GuestFailure(f"the emulator did not apply a line of {script[len(applied)][1]} ns")


def _latest(entries: Sequence[tuple[int, str]], at_ns: int) -> str:
    return [value for moment, value in entries if moment <= at_ns][-1]


class _Pad:
    """One pad's states, with the documented reset state where the emulator cannot state its own."""

    def __init__(self, gpio: int):
        self._gpio = gpio
        self.changes: list[PadChange] = []
        self._pull_documented = True
        self._drive = self._pull = "X"
        self._source = ""
        self._released()

    def _released(self) -> None:
        """No write could have enabled the output since the last reset."""
        self._writes: dict[str, list[int]] = {"enable": [], "out_sel": [], "out": []}
        self._maybe_enabled_ns: int | None = None
        self._pulls_since: list[tuple[int, str]] = []

    def reset(self, mask: int) -> None:
        if mask & _DIGITAL_BIT:
            self._settle("X", "")
            self._released()
        if mask & _RTC_BIT:
            self._pull_documented = True

    def write(self, at_ns: int, register: str) -> None:
        if register in ("rtcio", "iomux"):
            self._pull_documented = False
        if register in self._writes:
            self._writes[register].append(at_ns)
        if register in ("enable", "out_sel") and self._maybe_enabled_ns is None and self._disabled_since_reset():
            self._maybe_enabled_ns, self._pulls_since = at_ns, [(at_ns, self._pull)]

    def _disabled_since_reset(self) -> bool:
        return self._drive == "X" and self._source in ("iomux0", "gpio") and self._gpio in _RELEASED_AFTER_RESET

    def state(self, at_ns: int, drive: str, pull: str, source: str) -> None:
        if pull == "X" and self._pull_documented and source not in _FROZEN_OR_ROUTED:
            pull = _PULL_AFTER_RESET.get(self._gpio, "N")
        # Until the pad has a function, only its pull can be known. A later state decides about the drive.
        undecided = self._maybe_enabled_ns is not None and (drive, source) == ("X", "iomux0")
        if undecided:
            self._pulls_since.append((at_ns, pull))
        else:
            self._settle(drive, source)
        self._drive, self._pull, self._source = drive, pull, source
        if not undecided:
            never_enabled = self._disabled_since_reset() and not (self._writes["enable"] or self._writes["out_sel"])
            self._append(at_ns, "Z" if never_enabled else drive, pull)

    def _settle(self, drive: str, source: str) -> None:
        """Decide the time since the output may have been enabled, from the first state the emulator is sure of."""
        started_ns, self._maybe_enabled_ns = self._maybe_enabled_ns, None
        if started_ns is None:
            return
        drives = self._drives_since(started_ns, drive, source)
        for at_ns in sorted({moment for moment, _ in (*drives, *self._pulls_since)}):
            self._append(at_ns, _latest(drives, at_ns), _latest(self._pulls_since, at_ns))

    def _drives_since(self, started_ns: int, drive: str, source: str) -> list[tuple[int, str]]:
        enables, selections = self._writes["enable"], self._writes["out_sel"]
        if drive == "Z" and len(enables) <= 1 and len(selections) <= 1:
            # One write to each register that leaves the pad released cannot have driven it in between.
            return [(started_ns, "Z")]
        latched = selections and source == "gpio" and drive in ("0", "1") and not any(
            moment > selections[-1] for moment in self._writes["out"])
        if not latched:
            return [(started_ns, "X")]
        # Since the output was selected, the pad can only have been released or at the level it was latched to.
        selected_ns = max(started_ns, selections[-1])
        return [*([(started_ns, "X")] if selected_ns > started_ns else []), (selected_ns, f"Z{drive}")]

    def _append(self, at_ns: int, drive: str, pull: str) -> None:
        change = PadChange(at_ns, self._gpio, drive, pull)
        if self.changes and self.changes[-1].at_ns == at_ns:
            self.changes.pop()
        if not self.changes or self.changes[-1].state != change.state:
            self.changes.append(change)

    def finish(self) -> list[PadChange]:
        self._settle("X", "")
        return self.changes


class _Resets:
    """Name what caused every reset, from the records around it."""

    def __init__(self, echoes: Sequence[tuple]):
        self._disabled = {at_ns for kind, at_ns, arguments in echoes if kind == "E" and not arguments[0]}
        self._powered_on: set[int] = set()
        self._detector = [(at_ns, arguments[0]) for kind, at_ns, arguments in echoes if kind == _DETECTOR_ECHO]
        self._second_core_started = self._in_fault = False
        self.found: list[Reset] = []
        self.doubts: list[Doubt] = []

    def fault(self, phase: str) -> None:
        self._in_fault = phase == "begin"

    def add(self, at_ns: int, mask: int, pro_cause: int, app_cause: int) -> None:
        """Take a reset record. The one at time zero is the start of the run and resets nothing."""
        cause = pro_cause if mask != _APP_CPU_MASK else app_cause
        origin = self._origin(at_ns, mask, cause)
        name, scope = RESET_CAUSES.get(cause, f"UNKNOWN_{cause}"), _SCOPES.get(mask, f"mask-{mask:x}")
        known = all(code in RESET_CAUSES for bit, code in ((_PRO_CPU_BIT, pro_cause), (_APP_CPU_MASK, app_cause)) if mask & bit)
        # Power-on resets both CPUs, so one that only one of them names is none.
        known &= mask != _CHIP_MASK or (pro_cause == _POWER_ON) == (app_cause == _POWER_ON)
        if origin == _UNKNOWN or not known or mask not in _SCOPES:
            self.doubts.append(Doubt(at_ns / NS, f"nobody can say what caused a reset: {name}, {scope}"))
        if (mask, cause) == (_CHIP_MASK, _POWER_ON):
            self._powered_on.add(at_ns)
        if at_ns == 0:
            return
        if mask & _PRO_CPU_BIT:
            self._second_core_started = False
        elif mask == _APP_CPU_MASK:
            self._second_core_started = True
        self.found.append(Reset(at_ns, origin, name, scope))

    def check(self) -> None:
        """The script implies a reset at the start of the run and whenever it switches the chip off."""
        if missing := {0, *self._disabled} - self._powered_on:
            raise GuestFailure(f"the emulator has no power-on reset at {min(missing)} ns, where the script implies one")

    def _origin(self, at_ns: int, mask: int, cause: int) -> str:
        if self._in_fault:
            return "scheduled fault"
        if mask == _CHIP_MASK and cause == _POWER_ON:
            return "enable" if at_ns in self._disabled else "power-on"
        if cause == _BROWN_OUT:
            return "brown-out detector"
        if cause in _WATCHDOGS:
            return "watchdog"
        if mask == _APP_CPU_MASK and cause == _SOFTWARE_CPU and not self._second_core_started:
            return "second core start"
        if cause in (_SOFTWARE, _SOFTWARE_CPU):
            low = [value for time, value in self._detector if time <= at_ns]
            return "software during brown-out" if low and low[-1] else "software"
        return _UNKNOWN


def _tap_lines(text: str, pins: frozenset[int], end_ns: int) -> list[list[str]]:
    """The records of a tap that the strict decoder accepts in full."""
    try:
        decoded = decode(text, pins=sorted(pins), duration_ns=end_ns, method="emulated-peripheral")
    except TapCapacity as error:
        raise GuestFailure(f"the pin tap holds too many records: {error}") from error
    except ValueError as error:
        raise GuestFailure(f"invalid pin tap: {error}") from error
    if decoded.truncated:
        raise GuestFailure("incomplete pin tap")
    return [line.split(" ") for line in text.splitlines()[1:]]


def _unmodelled(fields: Sequence[str]) -> Doubt:
    at_ns, block, offset, value = int(fields[1]), *fields[2:]
    known = _KNOWN_DOUBTS.get((block, offset)) or _KNOWN_DOUBTS.get((block, None))
    unknown = f"the emulator does not model an access of {block} at offset {offset} (value {value})"
    return Doubt(at_ns / NS, known or unknown, execution=(block, offset) in _EXECUTION_DOUBTS)


def decode_run(tap: str, lab: str, inputs: Sequence[InputEvent], pins: frozenset[int], end_ns: int) -> GuestRun:
    echoes = _echoes(lab, end_ns)
    _check_applied(echoes, inputs)
    pads = {gpio: _Pad(gpio) for gpio in sorted(pins)}
    resets = _Resets(echoes)
    doubts: list[Doubt] = []
    for fields in _tap_lines(tap, pins, end_ns):
        kind, at_ns = fields[0], int(fields[1])
        if kind == "P" and int(fields[2]) in pads:
            pads[int(fields[2])].state(at_ns, _DRIVES[fields[3]], fields[4], fields[5])
        elif kind == "W" and int(fields[2]) in pads:
            pads[int(fields[2])].write(at_ns, fields[3])
        elif kind == "R":
            mask = int(fields[2], 16)
            resets.add(at_ns, mask, int(fields[3]), int(fields[4]))
            for pad in pads.values():
                pad.reset(mask)
        elif kind == "F":
            resets.fault(fields[3])
        elif kind == "U":
            doubts.append(_unmodelled(fields))
    resets.check()
    changes = in_time(change for pad in pads.values() for change in pad.finish())
    return GuestRun(tuple(changes), tuple(resets.found), (*doubts, *resets.doubts))
