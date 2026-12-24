"""The electrical boundary of an emulated chip.

Waveforms on the chip's pins become the input events its firmware sees. The states its
firmware gives the pads become pin drivers and pulls for the circuit. Levels, timing and
resistances all come from the declaration.
"""

import math
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import groupby, pairwise

from .history import (
    DETECTOR,
    ENABLE,
    NS,
    Doubt,
    GuestRun,
    InputEvent,
    PadChange,
    PadLevel,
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
    """An input event, its exact time and crossing, and when a chip with other valid levels could have seen it.

    A value that the chip finds when it starts comes with the start, and since_s is when the input took it.
    """

    event: InputEvent
    time_s: float
    crossing: Crossing | None
    earliest_s: float
    latest_s: float
    since_s: float | None = None


@dataclass(frozen=True)
class Excursion:
    """Execution outside the operating range of the supply, and whether the chip switches off at its end."""

    start_s: float
    end_s: float
    extreme_v: float
    ends_off: bool


@dataclass(frozen=True)
class ChipView:
    """Everything the chip saw, with the evidence for it.

    `bands` holds every stay of an input between its guaranteed levels that a running chip could notice, and the time a
    chip may take to notice that its enable is low. `missed` holds changes so shortly after the chip switched off that the
    solver cannot tell whether they came before.
    """

    exchanges: tuple[Exchange, ...]
    missed: tuple[Exchange, ...]
    doubts: tuple[Doubt, ...]
    bands: tuple[tuple[str, Visit], ...]
    powered: tuple[tuple[float, float], ...]
    on: tuple[tuple[float, float], ...]
    outside: tuple[Excursion, ...]

    @property
    def events(self) -> tuple[InputEvent, ...]:
        return tuple(exchange.event for exchange in self.exchanges)


def matched(inputs: Iterable[InputEvent], view: ChipView) -> list[Exchange]:
    """The exchange behind every input event, in the order of the events."""
    waiting = defaultdict(list)
    for exchange in view.exchanges:
        waiting[exchange.event.track].append(exchange)
    upcoming = {track: iter(exchanges) for track, exchanges in waiting.items()}
    return [next(upcoming[event.track]) for event in inputs]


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

    def since(self, time_s: float) -> float:
        """When the value at this time began."""
        index = bisect_right(self.switches, time_s, key=lambda switch: switch.time_s)
        return self.switches[index - 1].time_s if index else -math.inf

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


def value_at(times: Sequence[float], values: Sequence[float], moment: float) -> float:
    index = min(max(bisect_right(times, moment), 1), len(times) - 1)
    start, end = times[index - 1], times[index]
    return values[index - 1] + (values[index] - values[index - 1]) * (moment - start) / (end - start)


def _above(values: Sequence[float], level: Sequence[float]) -> list[float]:
    return [value - limit for value, limit in zip(values, level, strict=True)]


def _both(one: _Track, other: _Track) -> _Track:
    """One while both are. Changes at the same time take effect together."""
    result = initial = int(one.initial and other.initial)
    switches = []
    merged = sorted((*one.switches, *other.switches), key=lambda switch: switch.time_s)
    for time_s, changed in groupby(merged, key=lambda switch: switch.time_s):
        value = int(one.at(time_s) and other.at(time_s))
        if value != result:
            result = value
            cause = next(switch for switch in changed if bool(switch.value) == bool(value))
            switches.append(replace(cause, value=value))
    return _Track(initial, switches)


def _unsure(one: _Track, other: _Track, slack_s: float, end_s: float) -> list[float]:
    """When the two are on together, or just miss each other, for less than the slack."""
    # What lasts to the end of the run could last longer.
    spells, others = ([(start, math.inf if stop == end_s else stop) for start, stop in track.intervals(end_s)]
                      for track in (one, other))
    met = [max(a, c) for a, b in spells for c, d in others if -slack_s < min(b, d) - max(a, c) < slack_s]
    return met + [stop for (_, stop), (start, _) in pairwise(_both(one, other).intervals(end_s)) if start - stop < slack_s]


def _switch(value: int, crossing: Crossing, visits: Sequence[Visit] = ()) -> _Switch:
    """A switch whose uncertainty is the stay between the guaranteed levels that contains it."""
    index = bisect_right(visits, crossing.time_s, key=lambda visit: visit.start_s)
    visit = visits[index - 1] if index else None
    if visit is None or visit.end_s < crossing.time_s:
        return _Switch(crossing.time_s, value, crossing, crossing.time_s, crossing.time_s)
    return _Switch(crossing.time_s, value, crossing, visit.start_s, visit.end_s)


def _exchange(channel: str, switch: _Switch, value: int, since_s: float | None = None) -> Exchange:
    at_ns = max(0, math.ceil(switch.time_s * NS - _ROUNDING_NS))
    return Exchange(InputEvent(at_ns, channel, value), switch.time_s, switch.crossing, switch.earliest_s, switch.latest_s, since_s)


def _stated(changes: Sequence[PadChange], level: PadLevel | None,
            spells: Sequence[tuple[int, int]]) -> list[tuple[int, str, str]]:
    """Drive and pull of one pad over time.

    A level takes the place of everything nobody can state: unknown states, and all states during a spell.
    """
    if level is None:
        return [(change.at_ns, *change.assumed(None)) for change in changes]
    found = []
    for at_ns in sorted({change.at_ns for change in changes} | {edge for spell in spells for edge in spell}):
        index = bisect_right(changes, at_ns, key=lambda change: change.at_ns)
        if any(start <= at_ns < end for start, end in spells):
            found.append((at_ns, level, "N"))
        elif index:
            found.append((at_ns, *changes[index - 1].assumed(level)))
    return found


def _states(levels: Iterable[tuple[int, str]]) -> list[dict]:
    """Coalesced levels; of several changes in one nanosecond the last one counts."""
    states = []
    for at_ns, level in dict(levels).items():
        if not states or states[-1]["level"] != level:
            states.append({"time_s": at_ns / NS, "level": level})
    return states


def undeclared_states(pins: Sequence[dict], run: GuestRun) -> list[Doubt]:
    """What the firmware does to its pads that the declaration, and with it the circuit, leaves out."""
    found: dict[str, Doubt] = {}
    for change in run.pads:
        pin = next((pin for pin in pins if pin["gpio"] == change.gpio), {})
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
    """One declared chip at one corner.

    `switching` moves the point at which an input rises or falls, by channel and direction, from the declared one to a
    share of the way from its guaranteed low level to the high one.
    """

    def __init__(self, coupling: dict, horizon_s: float, *, switching: Mapping[tuple[str, str], float] | None = None,
                 corner: dict | None = None):
        self._supply = coupling["supply"]
        self._enable = coupling.get("enable")
        self._pins = coupling["pins"]
        self._edge_s = coupling["edge_s"]
        # Two crossings can each be off by the tolerance.
        self._slack_s = 2 * coupling["tolerance_s"]
        self._horizon_s = horizon_s
        self._switching = switching or {}
        self._corner = corner or {}

    # From the circuit to the chip.

    def observe(self, waves: Waveforms) -> ChipView:
        doubts: list[Doubt] = []
        bands: list[tuple[str, Visit]] = []
        power = self._power(waves)
        enabled = self._enabled(waves, power, doubts, bands)
        on = _both(power, enabled)
        doubts += [Doubt(moment, "the chip is on or off for less time than the solver can resolve")
                   for moment in _unsure(power, enabled, self._slack_s, self._horizon_s)]
        self._check_starts(waves, on, doubts)
        tracks = {DETECTOR: self._detector(waves)} if "detector_v" in self._supply else {}
        for pin in self._pins:
            if "input" in pin:
                channel = gpio_channel(pin["gpio"])
                tracks[channel], visits = self._read(waves, waves.pins[pin["gpio"]], pin["input"], channel)
                bands += self._noticed(channel, visits, on)
        exchanges = [*self._gated(ENABLE, on, _Track(1)),
                     *(item for channel, track in tracks.items() for item in self._gated(channel, track, on))]
        doubts += self._unsure_pulses(exchanges)
        sent = self._in_time(exchanges, doubts)
        missed = [item for channel, track in tracks.items() for item in self._missed(channel, track, on)]
        return ChipView(tuple(sent), tuple(missed), tuple(sorted(doubts, key=lambda doubt: doubt.start_s)), tuple(bands),
                        tuple(power.intervals(self._horizon_s)), tuple(on.intervals(self._horizon_s)),
                        tuple(self._outside(waves, on)))

    def _in_time(self, exchanges: Iterable[Exchange], doubts: list[Doubt]) -> list[Exchange]:
        horizon_ns = round(self._horizon_s * NS)
        sent, lost = [], []
        for item in exchanges:
            (sent if item.event.at_ns < horizon_ns else lost).append(item)
        doubts += [Doubt(item.time_s, f"{item.event.channel} changes in the last nanosecond of the run, too late to be sent")
                   for item in lost if item.time_s < self._horizon_s]
        return sorted(sent, key=lambda item: (item.event.at_ns, item.event.channel))

    def _unsure_pulses(self, exchanges: Iterable[Exchange]) -> list[Doubt]:
        """Pulses so short that a small error of the solver could make or lose them."""
        tracks: dict[str, list[Exchange]] = {}
        for item in exchanges:
            tracks.setdefault(item.event.channel, []).append(item)
        return [Doubt(rise.time_s, f"{channel} changes and returns in less time than the solver can resolve")
                for channel, items in tracks.items() if channel != ENABLE
                for before, rise, fall in zip(items, items[1:], items[2:], strict=False)
                if fall.event.value == before.event.value and fall.since_s is None and fall.time_s - rise.time_s < self._slack_s]

    def _levels(self, supply: Sequence[float], thresholds: dict) -> dict[str, list[float]]:
        """The four levels at every sample, kept in order where a low supply would swap them."""
        raw = {name: [level["volts"]] * len(supply) if "volts" in level
               else [level["supply_fraction"] * value for value in supply] for name, level in thresholds.items()}
        low = raw["low"]
        high = [max(a, b) for a, b in zip(low, raw["high"], strict=True)]
        falling = [min(max(a, b), c) for a, b, c in zip(low, raw["falling"], high, strict=True)]
        rising = [min(max(a, b), c) for a, b, c in zip(falling, raw["rising"], high, strict=True)]
        return {"low": low, "high": high, "falling": falling, "rising": rising}

    def _read(self, waves: Waveforms, values: Sequence[float], thresholds: dict,
              channel: str) -> tuple[_Track, list[Visit]]:
        margins = {name: _above(values, level) for name, level in self._levels(waves.supply, thresholds).items()}
        visits = band_visits(waves.times, margins["low"], margins["high"])
        rising, falling = (self._margin(margins, channel, direction) for direction in ("rising", "falling"))
        # A rising level below the falling one is no single chip. It stands for the earliest switching of any chip.
        if any(up > down for up, down in zip(rising, falling, strict=True)):
            initial, changes = eager(waves.times, rising, falling)
        else:
            initial, changes = settled(waves.times, falling, rising)
        return _Track(initial, [_switch(change.value, change.crossing, visits) for change in changes]), visits

    def _margin(self, margins: dict[str, list[float]], channel: str, direction: str) -> list[float]:
        share = self._switching.get((channel, direction))
        if share is None:
            return margins[direction]
        return [(1 - share) * low + share * high for low, high in zip(margins["low"], margins["high"], strict=True)]

    def _noticed(self, channel: str, visits: Sequence[Visit], running: _Track) -> list[tuple[str, Visit]]:
        spells = running.intervals(self._horizon_s)
        return [(channel, visit) for visit in visits
                if any(start < visit.end_s and visit.start_s < end for start, end in spells)]

    def _power(self, waves: Waveforms) -> _Track:
        margins = ([value - self._supply[name] for value in waves.supply] for name in ("off_v", "on_v"))
        initial, changes = settled(waves.times, *margins)
        return _Track(initial, [_switch(change.value, change.crossing) for change in changes])

    def _enabled(self, waves: Waveforms, power: _Track, doubts: list[Doubt], bands: list[tuple[str, Visit]]) -> _Track:
        if self._enable is None:
            return _Track(1)
        minimum = self._enable["minimum_low_s"]
        track, visits = self._read(waves, waves.enable, self._enable["thresholds"], ENABLE)
        bands += self._noticed(ENABLE, visits, power)
        bands += [(ENABLE, Visit(switch.time_s, switch.time_s + minimum, rises=False))
                  for switch in track.switches if not switch.value and power.at(switch.time_s)]
        low = self._levels(waves.supply, self._enable["thresholds"])["low"]
        lows = [span for span in spans(waves.times, _above(low, waves.enable)) if span.start_s > waves.times[0]]
        short = [span for span in lows if span.end_s < waves.times[-1] and self._falls_short(span.end_s - span.start_s, minimum)]
        doubts += [Doubt(span.start_s, f"the enable pin is low for less than the {minimum * 1e6:g} µs that surely reset the chip",
                         ENABLE)
                   for span in short if any(power.at(moment) for moment in (span.start_s, span.end_s))]
        share = self._switching.get((ENABLE, "falling"))
        if share is None:
            return track
        return self._reacting(track, power, (1 - share) * minimum, [span.start_s for span in short])

    def _falls_short(self, lasted_s: float, needed_s: float) -> bool:
        """Whether something may have lasted less than it needs to, as far as the solver can tell."""
        return needed_s > 0 and lasted_s < needed_s + self._slack_s

    def _reacting(self, track: _Track, power: _Track, reaction_s: float, short_starts: list[float]) -> _Track:
        """A chip with power that takes this long to notice a low enable, and misses a pulse that ends before.

        The latest documented reaction takes the whole minimum low time. It misses every pulse that may fall short of it.
        """
        switches, missed = [], False
        ends = [switch.time_s for switch in track.switches[1:]] + [math.inf]
        for switch, end_s in zip(track.switches, ends, strict=False):
            if switch.value:
                if not missed:
                    switches.append(switch)
                missed = False
            elif not power.at(switch.time_s):
                switches.append(switch)
            elif switch.time_s in short_starts or end_s - switch.time_s < reaction_s:
                missed = True
            else:
                switches.append(replace(switch, time_s=switch.time_s + reaction_s))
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
            elif start > waves.times[0] and self._falls_short(switch.time_s - start, settle):
                doubts.append(Doubt(switch.time_s, "the chip starts before its supply has been valid for the "
                                                   f"{settle * 1e6:g} µs it needs"))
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
            valid = value_at(waves.times, margin, start)
            if valid < 0 if name == "high" else valid > 0:
                found.append(Doubt(start, f"GPIO{pin['gpio']} is not at its guaranteed {name} level when the chip "
                                          "starts, so the boot mode is not the emulated one"))
        return found

    def _detector(self, waves: Waveforms) -> _Track:
        """How many detector levels the supply is at or above. The detector acts on a supply below its level."""
        offset = self._corner.get("detector_offset_v", 0.0)
        levels = [level + offset for level in self._supply["detector_v"]]
        found = [(crossing, index) for index, level in enumerate(levels)
                 for crossing in crossings(waves.times, [level - value for value in waves.supply])]
        found.sort(key=lambda item: item[0].time_s)
        return _Track(sum(waves.supply[0] >= level for level in levels),
                      [_switch(index + (not below.rising), below) for below, index in found])

    def _gated(self, channel: str, track: _Track, on: _Track) -> list[Exchange]:
        """Report a value while the chip is on: at every start if it changed since, then every switch."""
        sent = track.initial if on.initial else 0
        found = [Exchange(InputEvent(0, channel, sent), 0.0, None, 0.0, 0.0)]
        starts = {switch.time_s: switch for switch in on.switches}
        for start, end in on.intervals(self._horizon_s):
            if start in starts and track.at(start) != sent:
                sent = track.at(start)
                found.append(_exchange(channel, starts[start], sent, track.since(start) if channel != ENABLE else None))
            for switch in track.switches:
                if start < switch.time_s <= end and switch.value != sent:
                    sent = switch.value
                    found.append(_exchange(channel, switch, sent))
        return found

    def _missed(self, channel: str, track: _Track, on: _Track) -> list[Exchange]:
        ends = [end for _, end in on.intervals(self._horizon_s) if end < self._horizon_s]
        return [_exchange(channel, switch, switch.value) for end in ends for switch in track.switches
                if end < switch.time_s <= end + self._slack_s]

    def _outside(self, waves: Waveforms, on: _Track) -> list[Excursion]:
        low, high = self._supply["operating_v"]
        found = []
        for sign, limit in ((-1, low), (1, high)):
            for span in spans(waves.times, [sign * (value - limit) for value in waves.supply]):
                for start, end in on.intervals(self._horizon_s):
                    first, last = max(start, span.start_s), min(end, span.end_s)
                    if first < last:
                        ends_off = last == end < self._horizon_s
                        found.append(Excursion(first, last, self._extreme(waves, first, last, sign), ends_off))
        return sorted(found, key=lambda item: item.start_s)

    @staticmethod
    def _extreme(waves: Waveforms, start: float, end: float, sign: int) -> float:
        inside = waves.supply[bisect_right(waves.times, start):bisect_right(waves.times, end)]
        ends = (value_at(waves.times, waves.supply, moment) for moment in (start, end))
        return sign * max(sign * value for value in (*inside, *ends))

    # From the chip to the circuit.

    def drivers(self, run: GuestRun, nets: dict[str, dict], unknown: Mapping[int, PadLevel] | None = None,
                spells: Sequence[tuple[int, int]] = ()) -> list[dict]:
        """Pin drivers and pulls for the bench; `nets` gives the GPIO of each its net, supply and return.

        `unknown` is the level a GPIO takes where nobody can state it, also during the given spells.
        """
        scale = self._corner.get("drive_scale", 1.0)
        outputs = []
        for pin in self._pins:
            if "output" in pin:
                ohms = {key: value * scale for key, value in pin["output"].items()}
                states = _states((at_ns, drive) for at_ns, drive, _ in self._pad(run, pin, unknown, spells))
                outputs.append(self._driver(f"chip-{gpio_channel(pin['gpio'])}", nets[str(pin["gpio"])], ohms, states))
        return outputs + self.pulls(run, nets, unknown, spells)

    def pulls(self, run: GuestRun, nets: dict[str, dict], unknown: Mapping[int, PadLevel] | None = None,
              spells: Sequence[tuple[int, int]] = ()) -> list[dict]:
        """The internal pulls alone, as weak drivers."""
        scale = self._corner.get("pull_scale", 1.0)
        found = []
        for pin in self._pins:
            states = _states((at_ns, _PULL_LEVELS.get(pull, "Z")) for at_ns, _, pull in self._pad(run, pin, unknown, spells))
            if "pull_ohm" in pin and any(state["level"] != "Z" for state in states):
                ohms = dict.fromkeys(("high_ohm", "low_ohm"), pin["pull_ohm"] * scale)
                found.append(self._driver(f"chip-{gpio_channel(pin['gpio'])}-pull", nets[str(pin["gpio"])], ohms, states))
        return found

    @staticmethod
    def _pad(run: GuestRun, pin: dict, unknown: Mapping[int, PadLevel] | None,
             spells: Sequence[tuple[int, int]]) -> list[tuple[int, str, str]]:
        changes = [change for change in run.pads if change.gpio == pin["gpio"]]
        level = (unknown or {}).get(pin["gpio"])
        # Only a pad that can drive does so when the chip is out of its range.
        return _stated(changes, level, spells if "output" in pin else ())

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
