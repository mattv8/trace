"""The electrical boundary of an emulated chip.

Waveforms on the chip's pins become the input events its firmware sees. The states its
firmware gives the pads become pin drivers and pulls for the circuit. Levels, timing and
resistances all come from the declaration.
"""

import math
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise

from .history import (
    DETECTOR,
    ENABLE,
    NS,
    Assumed,
    Doubt,
    GuestRun,
    InputEvent,
    PadChange,
    gpio_channel,
)
from .levels import Crossing, Visit, band_visits, crossings, eager, settled, spans

# Floating-point slack, so that a crossing at a whole nanosecond is not sent one later.
_ROUNDING_NS = 1e-3
_CURRENT_EDGE_S = 1e-6
_PULL_LEVELS = {"U": "1", "D": "0"}


@dataclass(frozen=True)
class Waveforms:
    """Solver samples of the pins the coupling watches, against the chip's ground."""

    times: Sequence[float]
    supply: Sequence[float]
    enable: Sequence[float] | None
    pins: dict[int, Sequence[float]]


@dataclass(frozen=True)
class Exchange:
    """An input event, its exact time and crossing, and when a chip with other valid levels could have seen it."""

    event: InputEvent
    time_s: float
    crossing: Crossing | None
    earliest_s: float
    latest_s: float


@dataclass(frozen=True)
class Excursion:
    """Execution outside the operating range of the supply."""

    start_s: float
    end_s: float
    extreme_v: float


@dataclass(frozen=True)
class ChipView:
    """Everything the chip saw, with the evidence for it."""

    exchanges: tuple[Exchange, ...]
    doubts: tuple[Doubt, ...]
    on: tuple[tuple[float, float], ...]
    outside: tuple[Excursion, ...]

    @property
    def events(self) -> tuple[InputEvent, ...]:
        return tuple(exchange.event for exchange in self.exchanges)


@dataclass(frozen=True)
class _Switch:
    time_s: float
    value: int
    crossing: Crossing
    earliest_s: float
    latest_s: float


@dataclass(frozen=True)
class _Track:
    """A logic value over time."""

    initial: int
    switches: list[_Switch] = field(default_factory=list)

    def at(self, time_s: float) -> int:
        index = bisect_right(self.switches, time_s, key=lambda switch: switch.time_s)
        return self.switches[index - 1].value if index else self.initial

    def intervals(self, end_s: float) -> list[tuple[float, float]]:
        """The times at which the value is not zero."""
        edges = [(0.0, self.initial), *((switch.time_s, switch.value) for switch in self.switches), (end_s, 0)]
        found = []
        for (start, value), (stop, _) in pairwise(edges):
            if value and found and found[-1][1] == start:
                found[-1] = (found[-1][0], stop)
            elif value:
                found.append((start, stop))
        return found


def _value_at(times: Sequence[float], values: Sequence[float], moment: float) -> float:
    index = min(max(bisect_right(times, moment), 1), len(times) - 1)
    start, end = times[index - 1], times[index]
    return values[index - 1] + (values[index] - values[index - 1]) * (moment - start) / (end - start)


def _above(values: Sequence[float], level: Sequence[float]) -> list[float]:
    return [value - limit for value, limit in zip(values, level, strict=True)]


def _both(one: _Track, other: _Track) -> _Track:
    values = [one.initial, other.initial]
    result = initial = int(all(values))
    switches = []
    merged = [(switch, 0) for switch in one.switches] + [(switch, 1) for switch in other.switches]
    for switch, side in sorted(merged, key=lambda item: item[0].time_s):
        values[side] = switch.value
        if int(all(values)) != result:
            result = int(all(values))
            switches.append(replace(switch, value=result))
    return _Track(initial, switches)


def _switch(value: int, crossing: Crossing, visits: Sequence[Visit] = ()) -> _Switch:
    """A switch whose uncertainty is the stay between the guaranteed levels that contains it."""
    index = bisect_right(visits, crossing.time_s, key=lambda visit: visit.start_s)
    visit = visits[index - 1] if index else None
    if visit is None or visit.end_s < crossing.time_s:
        return _Switch(crossing.time_s, value, crossing, crossing.time_s, crossing.time_s)
    return _Switch(crossing.time_s, value, crossing, visit.start_s, visit.end_s)


def _states(changes: Iterable[PadChange], level_of) -> list[dict]:
    """Coalesced levels; of several changes in one nanosecond the last one counts."""
    latest = {change.at_ns: level_of(change) for change in changes}
    states = []
    for at_ns, level in latest.items():
        if not states or states[-1]["level"] != level:
            states.append({"time_s": at_ns / NS, "level": level})
    return states


def undeclared_states(pins: Sequence[dict], run: GuestRun) -> list[Doubt]:
    """What the firmware does to its pads that the declaration, and with it the circuit, leaves out."""
    found: dict[str, Doubt] = {}
    for change in run.pads:
        pin = next(pin for pin in pins if pin["gpio"] == change.gpio)
        if change.drive != "Z":
            missing = None if "output" in pin else (
                f"{'may drive' if change.unknown else 'drives'}, but is declared as an input")
        elif change.pull == "N" or "pull_ohm" in pin:
            missing = None
        else:
            missing = f"{'may have' if change.pull == 'X' else 'has'} an internal pull, but its declaration gives no pull_ohm"
        if missing:
            text = f"GPIO{change.gpio} {missing}"
            found.setdefault(text, Doubt(change.at_ns / NS, text))
    return list(found.values())


class ChipBoundary:
    """One declared chip at one corner, reading undefined input levels in one of the three ways."""

    def __init__(self, coupling: dict, horizon_s: float, *, reading: str = "declared", corner: dict | None = None):
        self._supply = coupling["supply"]
        self._enable = coupling.get("enable")
        self._pins = coupling["pins"]
        self._edge_s = coupling["edge_s"]
        self._horizon_s = horizon_s
        self._reading = reading
        self._corner = corner or {}

    # From the circuit to the chip.

    def observe(self, waves: Waveforms) -> ChipView:
        doubts: list[Doubt] = []
        power = self._power(waves)
        on = _both(power, self._enabled(waves, power, doubts))
        self._check_starts(waves, on, doubts)
        exchanges = self._gated(ENABLE, on, _Track(1))
        if "detector_v" in self._supply:
            exchanges += self._gated(DETECTOR, self._detector(waves), on)
        for pin in self._pins:
            if "input" not in pin:
                continue
            values, name = waves.pins[pin["gpio"]], f"GPIO{pin['gpio']}"
            track, visits = self._read(waves, values, pin["input"])
            doubts += self._undecided(visits, on, name)
            exchanges += self._gated(gpio_channel(pin["gpio"]), track, on)
        sent = [item for item in exchanges if item.event.at_ns < round(self._horizon_s * NS)]
        sent.sort(key=lambda item: (item.event.at_ns, item.event.channel))
        return ChipView(tuple(sent), tuple(sorted(doubts, key=lambda doubt: doubt.start_s)),
                        tuple(on.intervals(self._horizon_s)), tuple(self._outside(waves, on)))

    def _levels(self, supply: Sequence[float], thresholds: dict) -> dict[str, list[float]]:
        """The four levels at every sample, kept in order where a low supply would swap them."""
        raw = {name: [level["volts"]] * len(supply) if "volts" in level
               else [level["supply_fraction"] * value for value in supply] for name, level in thresholds.items()}
        low = raw["low"]
        high = [max(a, b) for a, b in zip(low, raw["high"], strict=True)]
        falling = [min(max(a, b), c) for a, b, c in zip(low, raw["falling"], high, strict=True)]
        rising = [min(max(a, b), c) for a, b, c in zip(falling, raw["rising"], high, strict=True)]
        return {"low": low, "high": high, "falling": falling, "rising": rising}

    def _read(self, waves: Waveforms, values: Sequence[float], thresholds: dict) -> tuple[_Track, list[Visit]]:
        margins = {name: _above(values, level) for name, level in self._levels(waves.supply, thresholds).items()}
        visits = band_visits(waves.times, margins["low"], margins["high"])
        machine = eager if self._reading == "early" else settled
        names = ("falling", "rising") if self._reading == "declared" else ("low", "high")
        initial, changes = machine(waves.times, *(margins[name] for name in names))
        return _Track(initial, [_switch(change.value, change.crossing, visits) for change in changes]), visits

    def _undecided(self, visits: Sequence[Visit], on: _Track, name: str) -> list[Doubt]:
        """Stays between the guaranteed levels that do not lead from one to the other."""
        running = on.intervals(self._horizon_s)
        return [Doubt(visit.start_s, f"{name} is between its guaranteed low and high levels without reaching the "
                                     "other one", visit.end_s, covered=True)
                for visit in visits if visit.kind != "transition"
                and any(start < visit.end_s and visit.start_s < end for start, end in running)]

    def _power(self, waves: Waveforms) -> _Track:
        margins = ([value - self._supply[name] for value in waves.supply] for name in ("off_v", "on_v"))
        initial, changes = settled(waves.times, *margins)
        return _Track(initial, [_switch(change.value, change.crossing) for change in changes])

    def _enabled(self, waves: Waveforms, power: _Track, doubts: list[Doubt]) -> _Track:
        if self._enable is None:
            return _Track(1)
        track, visits = self._read(waves, waves.enable, self._enable["thresholds"])
        doubts += self._undecided(visits, power, "the enable pin")
        low = self._levels(waves.supply, self._enable["thresholds"])["low"]
        minimum = self._enable["minimum_low_s"]
        lows = [span for span in spans(waves.times, _above(low, waves.enable)) if span.start_s > waves.times[0]]
        short = [span for span in lows if span.end_s < waves.times[-1] and span.end_s - span.start_s < minimum]
        doubts += [Doubt(span.start_s, f"the enable pin is low for {(span.end_s - span.start_s) * 1e6:.3g} µs, shorter "
                                       f"than the {minimum * 1e6:g} µs that surely reset the chip", span.end_s, covered=True)
                   for span in short if any(power.at(moment) for moment in (span.start_s, span.end_s))]
        if self._reading != "late":
            return track
        return self._latest_reset(track, [span.start_s for span in short])

    def _latest_reset(self, track: _Track, short_starts: list[float]) -> _Track:
        """The latest documented reaction: a reset only after the whole minimum low time."""
        switches, ignored = [], False
        for switch in track.switches:
            if switch.value:
                if not ignored:
                    switches.append(switch)
                ignored = False
            elif switch.time_s in short_starts:
                ignored = True
            else:
                switches.append(replace(switch, time_s=switch.time_s + self._enable["minimum_low_s"]))
        return _Track(track.initial, switches)

    def _check_starts(self, waves: Waveforms, on: _Track, doubts: list[Doubt]) -> None:
        minimum = self._supply["operating_v"][0]
        valid = spans(waves.times, [value - minimum for value in waves.supply])
        for switch in on.switches:
            if not switch.value:
                continue
            start = next((span.start_s for span in valid if span.start_s <= switch.time_s <= span.end_s), None)
            settle = self._supply["settle_s"]
            if start is None:
                doubts.append(Doubt(switch.time_s, f"the chip starts while its supply is below {minimum:g} V"))
            elif start > waves.times[0] and switch.time_s - start < settle:
                doubts.append(Doubt(switch.time_s, f"the chip starts {(switch.time_s - start) * 1e6:.3g} µs after its "
                                                   f"supply became valid; it needs {settle * 1e6:g} µs"))
        starts = [start for start, _ in on.intervals(self._horizon_s)]
        for pin in self._pins:
            if "strap" in pin:
                doubts += self._check_strap(waves, pin, starts)

    def _check_strap(self, waves: Waveforms, pin: dict, starts: Sequence[float]) -> list[Doubt]:
        levels = self._levels(waves.supply, pin["input"])
        name = "high" if pin["strap"] == "1" else "low"
        margin = _above(waves.pins[pin["gpio"]], levels[name])
        found = []
        for start in starts:
            valid = _value_at(waves.times, margin, start)
            if valid < 0 if name == "high" else valid > 0:
                found.append(Doubt(start, f"GPIO{pin['gpio']} is not at its guaranteed {name} level when the chip "
                                          "starts, so the boot mode is not the emulated one"))
        return found

    def _detector(self, waves: Waveforms) -> _Track:
        offset = self._corner.get("detector_offset_v", 0.0)
        levels = [level + offset for level in self._supply["detector_v"]]
        found = [(crossing, index) for index, level in enumerate(levels)
                 for crossing in crossings(waves.times, [value - level for value in waves.supply])]
        found.sort(key=lambda item: item[0].time_s)
        return _Track(sum(waves.supply[0] > level for level in levels),
                      [_switch(index + crossing.rising, crossing) for crossing, index in found])

    def _gated(self, channel: str, track: _Track, on: _Track) -> list[Exchange]:
        """Report a value while the chip is on: at every start if it changed since, then every switch."""
        def exchange(switch: _Switch, value: int) -> Exchange:
            at_ns = max(0, math.ceil(switch.time_s * NS - _ROUNDING_NS))
            return Exchange(InputEvent(at_ns, channel, value), switch.time_s, switch.crossing, switch.earliest_s,
                            switch.latest_s)

        sent = track.initial if on.initial else 0
        found = [Exchange(InputEvent(0, channel, sent), 0.0, None, 0.0, 0.0)]
        starts = {switch.time_s: switch for switch in on.switches}
        for start, end in on.intervals(self._horizon_s):
            if start in starts and track.at(start) != sent:
                sent = track.at(start)
                found.append(exchange(starts[start], sent))
            for switch in track.switches:
                if start < switch.time_s <= end and switch.value != sent:
                    sent = switch.value
                    found.append(exchange(switch, sent))
        return found

    def _outside(self, waves: Waveforms, on: _Track) -> list[Excursion]:
        low, high = self._supply["operating_v"]
        found = []
        for sign, limit in ((-1, low), (1, high)):
            for span in spans(waves.times, [sign * (value - limit) for value in waves.supply]):
                for start, end in on.intervals(self._horizon_s):
                    first, last = max(start, span.start_s), min(end, span.end_s)
                    if first < last:
                        found.append(Excursion(first, last, self._extreme(waves, first, last, sign)))
        return sorted(found, key=lambda item: item.start_s)

    @staticmethod
    def _extreme(waves: Waveforms, start: float, end: float, sign: int) -> float:
        inside = waves.supply[bisect_right(waves.times, start):bisect_right(waves.times, end)]
        ends = (_value_at(waves.times, waves.supply, moment) for moment in (start, end))
        return sign * max(sign * value for value in (*inside, *ends))

    # From the chip to the circuit.

    def drivers(self, run: GuestRun, nets: dict[str, dict], assume: Assumed = "Z") -> list[dict]:
        """Pin drivers and pulls for the bench; `nets` gives the GPIO of each its net, supply and return."""
        scale = self._corner.get("drive_scale", 1.0)
        outputs = []
        for pin in self._pins:
            if "output" in pin:
                ohms = {key: value * scale for key, value in pin["output"].items()}
                states = _states(self._changes(run, pin), lambda change: change.assumed(assume)[0])
                outputs.append(self._driver(f"chip-{gpio_channel(pin['gpio'])}", nets[str(pin["gpio"])], ohms, states))
        return outputs + self.pulls(run, nets, assume)

    def pulls(self, run: GuestRun, nets: dict[str, dict], assume: Assumed = "Z") -> list[dict]:
        """The internal pulls alone, as weak drivers."""
        scale = self._corner.get("pull_scale", 1.0)
        found = []
        for pin in self._pins:
            states = _states(self._changes(run, pin), lambda change: _PULL_LEVELS.get(change.assumed(assume)[1], "Z"))
            if "pull_ohm" in pin and any(state["level"] != "Z" for state in states):
                ohms = dict.fromkeys(("high_ohm", "low_ohm"), pin["pull_ohm"] * scale)
                found.append(self._driver(f"chip-{gpio_channel(pin['gpio'])}-pull", nets[str(pin["gpio"])], ohms, states))
        return found

    @staticmethod
    def _changes(run: GuestRun, pin: dict) -> list[PadChange]:
        return [change for change in run.pads if change.gpio == pin["gpio"]]

    def _driver(self, name: str, nets: dict, ohms: dict, states: list[dict]) -> dict:
        gap = min((later["time_s"] - earlier["time_s"] for earlier, later in pairwise(states)), default=math.inf)
        return {"id": name, **nets, **ohms, "edge_s": min(self._edge_s, gap / 2), "states": states}

    def current(self, inputs: Sequence[InputEvent]) -> dict | None:
        """The chip's own supply current as a load profile, from the times it is on."""
        current = self._supply.get("current")
        if current is None:
            return None
        amperes = {0: current["off_a"], 1: current["on_a"]}
        events = [event for event in inputs if event.channel == ENABLE] or [InputEvent(0, ENABLE, 0)]
        points = [[0.0, amperes[events[0].value]]]
        for event, following in pairwise([*events[1:], InputEvent(round(self._horizon_s * NS), ENABLE, 0)]):
            start, limit = event.at_ns / NS, following.at_ns / NS
            points.append([start, points[-1][1]])
            points.append([start + min(_CURRENT_EDGE_S, (limit - start) / 2), amperes[event.value]])
        points.append([self._horizon_s, points[-1][1]])
        return {"kind": "pwl", "value": points[0][1], "knee_v": current["knee_v"], "points": points}
