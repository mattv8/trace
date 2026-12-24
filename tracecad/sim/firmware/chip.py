"""The electrical boundary of an emulated chip.

Waveforms on the chip's pins become the input events its firmware sees. The states its
firmware gives the pads become pin drivers and pulls for the circuit. Levels, timing and
resistances all come from the declaration.
"""

import math
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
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
    unknown_periods,
)
from .levels import Change as Turn
from .levels import (
    Crossing,
    Visit,
    band_visits,
    crossings,
    eager,
    settled,
    spans,
)
from .variants import NOMINAL, Change, Fact, Found, Pair, Switching, Variant, listed

# Floating-point slack, so that a crossing at a whole nanosecond is not sent one later.
_ROUNDING_NS = 1e-3
_CURRENT_EDGE_S = 1e-6
_PULL_LEVELS = {"U": "1", "D": "0"}
_SUPPLY = "supply"


@dataclass(frozen=True)
class Waveforms:
    """Solver samples of the pins the coupling watches, against the chip's ground.

    They last one tolerance longer than the run, because an event just after its end could as well come just before it.
    A net that turns around by less than error_v may only show the solver's error.
    """

    times: Sequence[float]
    supply: Sequence[float]
    enable: Sequence[float] | None
    pins: dict[int, Sequence[float]]
    error_v: float = 0.0


@dataclass(frozen=True)
class Exchange:
    """An input event, its exact time and crossing, and when a chip with other valid levels could have seen it.

    A value that the chip finds when it starts comes with the start.
    """

    event: InputEvent
    time_s: float
    crossing: Crossing | None
    earliest_s: float
    latest_s: float


@dataclass(frozen=True)
class Excursion:
    """Execution outside a range of the supply, and whether the chip switches off before that ends."""

    start_s: float
    end_s: float
    extreme_v: float
    ends_off: bool


@dataclass(frozen=True)
class ChipView:
    """Everything the chip saw, when it was on, and what about that a valid chip or the solver's error can change.

    `longest_on` are the same on-times, each as long as the solver's error allows.
    """

    exchanges: tuple[Exchange, ...]
    doubts: tuple[Doubt, ...]
    uncertain: frozenset[Fact]
    on: tuple[tuple[float, float], ...]
    longest_on: tuple[tuple[float, float], ...]
    waves: Waveforms
    horizon_s: float

    @property
    def events(self) -> tuple[InputEvent, ...]:
        return tuple(exchange.event for exchange in self.exchanges)

    def outside(self, low_v: float, high_v: float) -> list[Excursion]:
        """Every time the chip may run with its supply outside of this range."""
        times, supply, found = self.waves.times, self.waves.supply, []
        for sign, limit in ((-1, low_v), (1, high_v)):
            for span in spans(times, [sign * (value - limit) for value in supply]):
                for (_, off_s), (start, end) in zip(self.on, self.longest_on, strict=True):
                    first, last = max(start, span.start_s), min(end, span.end_s)
                    if first < last:
                        extreme = max(sign * value for value in values_between(times, supply, first, last))
                        # The supply may recover because the chip has switched off, sooner than the solver can tell.
                        found.append(Excursion(first, last, sign * extreme, ends_off=off_s <= last and off_s < self.horizon_s))
        return sorted(found, key=lambda item: item.start_s)


def matched(inputs: Iterable[InputEvent], view: ChipView) -> list[Exchange]:
    """The exchange behind every input event, in the order of the events."""
    waiting = defaultdict(list)
    for exchange in view.exchanges:
        waiting[exchange.event.track].append(exchange)
    upcoming = {track: iter(exchanges) for track, exchanges in waiting.items()}
    return [next(upcoming[event.track]) for event in inputs]


@dataclass(frozen=True)
class _Switch:
    """A new value of a track, the waveform that causes it, and when a chip with other valid levels switches.

    If variants try these times, only its own one counts in the loop it belongs to. A value that was set while the chip was
    off, for its next start, is no change to it.
    """

    time_s: float
    value: int
    crossing: Crossing
    source: str
    earliest_s: float
    latest_s: float
    tried: bool = False
    was_set: bool = False

    @property
    def from_s(self) -> float:
        return self.time_s if self.tried else self.earliest_s

    @property
    def to_s(self) -> float:
        return self.time_s if self.tried else self.latest_s


_Seen = tuple[Change, _Switch]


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
        edges = [(0.0, self.initial), *((switch.time_s, switch.value) for switch in self.switches if switch.time_s < end_s), (end_s, 0)]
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


def values_between(times: Sequence[float], values: Sequence[float], first: float, last: float) -> list[float]:
    """Every sample between two moments, and the values at them."""
    inside = values[bisect_right(times, first):bisect_right(times, last)]
    return [value_at(times, values, first), *inside, value_at(times, values, last)]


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


def _switch(change: Turn, source: str, visits: Sequence[Visit] = (), tried: Collection[Visit] = ()) -> _Switch:
    """A switch with the stay between the guaranteed levels that contains it."""
    crossing = change.crossing
    index = bisect_right(visits, crossing.time_s, key=lambda visit: visit.start_s)
    if change.was_set or not index or visits[index - 1].end_s < crossing.time_s:
        return _Switch(crossing.time_s, change.value, crossing, source, crossing.time_s, crossing.time_s, was_set=change.was_set)
    visit = visits[index - 1]
    return _Switch(crossing.time_s, change.value, crossing, source, visit.start_s, visit.end_s, visit in tried)


def _whole_ns(time_s: float) -> int:
    return max(0, math.ceil(time_s * NS - _ROUNDING_NS))


def _exchange(channel: str, switch: _Switch, value: int) -> Exchange:
    return Exchange(InputEvent(_whole_ns(switch.time_s), channel, value), switch.time_s, switch.crossing, switch.earliest_s, switch.latest_s)


def _stated(changes: Sequence[PadChange], levels: Mapping[int, PadLevel]) -> list[tuple[int, str, str]]:
    """Drive and pull of one pad over time, with these levels in its unknown periods. Without one it is released."""
    return [(change.at_ns, *change.assumed(levels.get(number)))
            for change, number in zip(changes, unknown_periods(changes), strict=True)]


def _held(states: Sequence[tuple[int, str, str]], level: PadLevel, spells: Sequence[tuple[int, int]]) -> list[tuple[int, str, str]]:
    """The same pad at one level during these spells."""
    found = []
    for at_ns in sorted({at_ns for at_ns, _, _ in states} | {edge for spell in spells for edge in spell}):
        index = bisect_right(states, at_ns, key=lambda state: state[0])
        if any(start <= at_ns < end for start, end in spells):
            found.append((at_ns, level, "N"))
        elif index:
            found.append((at_ns, *states[index - 1][1:]))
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
    """One declared chip at one corner, that settles what is not certain the way a variant says."""

    def __init__(self, coupling: dict, horizon_s: float, variant: Variant = NOMINAL, corner: dict | None = None):
        self._supply = coupling["supply"]
        self._enable = coupling.get("enable")
        self._pins = coupling["pins"]
        self._edge_s = coupling["edge_s"]
        self._tolerance_s = coupling["tolerance_s"]
        # Two crossings can each be off by the tolerance. A finer solver orders them better.
        self._slack_s = 2 * self._tolerance_s / (coupling["step_ratio"] if variant.refined else 1)
        self._horizon_s = horizon_s
        self._variant = variant
        self._corner = corner or {}

    # From the circuit to the chip.

    def observe(self, waves: Waveforms) -> ChipView:
        doubts: list[Doubt] = []
        uncertain: set[Fact] = set()
        power = self._power(waves)
        enabled = self._enabled(waves, power, doubts, uncertain)
        on = _both(power, enabled)
        doubts += [Doubt(moment, "the chip is on or off for less time than the solver can resolve")
                   for moment in _unsure(power, enabled, self._slack_s, self._horizon_s)]
        self._check_starts(waves, on, doubts)
        tracks = {ENABLE: on, **({DETECTOR: self._detector(waves)} if "detector_v" in self._supply else {})}
        for pin in self._pins:
            if "input" in pin:
                channel, values = gpio_channel(pin["gpio"]), waves.pins[pin["gpio"]]
                tracks[channel] = self._read(waves, values, pin["input"], channel, on, doubts, uncertain)
        seen = self._seen(tracks)
        doubts += self._too_short(tracks, seen) + self._too_late(seen) + self._crowded(seen)
        for group in self._close(seen):
            if len(group) == 2:
                pair = Pair(*sorted(change for change, _ in group), at_s=group[0][1].time_s)
                uncertain.add(pair)
                self._put_in_order(pair, tracks)
            else:
                doubts.append(self._disordered(group))
        exchanges = [item for channel, track in tracks.items() for item in self._gated(channel, track, on)]
        return ChipView(tuple(sorted(exchanges, key=lambda item: (item.event.at_ns, item.event.channel))),
                        tuple(sorted(doubts, key=lambda doubt: doubt.start_s)), frozenset(uncertain),
                        tuple(on.intervals(self._horizon_s)), tuple(self._longest(on)), waves, self._horizon_s)

    def _levels(self, supply: Sequence[float], thresholds: dict) -> dict[str, list[float]]:
        """The four levels at every sample, kept in order where a low supply would swap them."""
        raw = {name: [level["volts"]] * len(supply) if "volts" in level
               else [level["supply_fraction"] * value for value in supply] for name, level in thresholds.items()}
        low = raw["low"]
        high = [max(a, b) for a, b in zip(low, raw["high"], strict=True)]
        falling = [min(max(a, b), c) for a, b, c in zip(low, raw["falling"], high, strict=True)]
        rising = [min(max(a, b), c) for a, b, c in zip(falling, raw["rising"], high, strict=True)]
        return {"low": low, "high": high, "falling": falling, "rising": rising}

    def _read(self, waves: Waveforms, values: Sequence[float], thresholds: dict, channel: str, running: _Track,
              doubts: list[Doubt], uncertain: set[Fact]) -> _Track:
        """When an input switches, and what about that is open while the chip is running."""
        margins = {name: _above(values, level) for name, level in self._levels(waves.supply, thresholds).items()}
        rising, falling = (self._margin(margins, Switching(channel, direction)) for direction in ("rising", "falling"))
        starts, stays = self._starts(running), self._stays(waves, rising, falling)
        between = {Found(channel, number): from_s for number, (start_s, from_s) in enumerate(starts)
                   if any(self._contains(stay, start_s) for stay in stays)}
        uncertain.update(between)
        found = [(from_s, level) for fact, from_s in between.items() if (level := self._variant.settled.get(fact)) is not None]
        # A rising level below the falling one is no single chip. It stands for the earliest switching of any chip.
        if any(up > down for up, down in zip(rising, falling, strict=True)):
            initial, changes = eager(waves.times, rising, falling, found)
        else:
            initial, changes = settled(waves.times, falling, rising, found)
        spells = [(start - self._slack_s, end + self._slack_s) for start, end in running.intervals(self._horizon_s)]
        tried = set()
        visits = band_visits(waves.times, margins["low"], margins["high"], waves.error_v)
        for visit in visits:
            noticed = any(start < visit.end_s and visit.start_s < end for start, end in spells)
            if noticed and visit.turns:
                doubts.append(Doubt(visit.start_s, f"{channel} turns around between its guaranteed levels, so nobody can say how "
                                                   "often it switches"))
            elif noticed and visit.end_s - visit.start_s > self._tolerance_s:
                # Whether a chip that starts in this stay finds either level depends on both of its switching points.
                either = any(self._contains(visit, start_s) for start_s, _ in starts)
                uncertain |= {Switching(channel, direction) for direction in (("falling", "rising") if either else visit.directions)}
                tried.add(visit)
        return _Track(initial, [_switch(change, channel, visits, tried) for change in changes])

    def _starts(self, running: _Track) -> list[tuple[float, float]]:
        """Every start, and a time from which what an input does already counts for it, because the solver may be off."""
        found, off_s = [], 0.0
        for start, end in running.intervals(self._horizon_s):
            found.append((start, max(start - self._slack_s, (off_s + start) / 2)))
            off_s = end
        return found

    def _contains(self, visit: Visit, moment: float) -> bool:
        return visit.start_s - self._slack_s < moment < visit.end_s + self._slack_s

    def _stays(self, waves: Waveforms, rising: Sequence[float], falling: Sequence[float]) -> list[Visit]:
        """When a net lies between the switching points of this chip, or closer to one than the solver can tell.

        If it only passes them, the chip starts either before or after that change, and the two are a pair.
        """
        above_lower = [max(up, down) + waves.error_v for up, down in zip(rising, falling, strict=True)]
        above_upper = [min(up, down) - waves.error_v for up, down in zip(rising, falling, strict=True)]
        return [visit for visit in band_visits(waves.times, above_lower, above_upper, waves.error_v)
                if visit.end_s - visit.start_s > self._tolerance_s]

    def _margin(self, margins: dict[str, list[float]], fact: Switching) -> list[float]:
        share = self._variant.settled.get(fact)
        if share is None:
            return margins[fact.direction]
        return [(1 - share) * low + share * high for low, high in zip(margins["low"], margins["high"], strict=True)]

    def _power(self, waves: Waveforms) -> _Track:
        margins = ([value - self._supply[name] for value in waves.supply] for name in ("off_v", "on_v"))
        initial, changes = settled(waves.times, *margins)
        return _Track(initial, [_switch(change, _SUPPLY) for change in changes])

    def _enabled(self, waves: Waveforms, power: _Track, doubts: list[Doubt], uncertain: set[Fact]) -> _Track:
        """When the chip obeys its enable. With power it may take the whole minimum low time to switch off."""
        if self._enable is None:
            return _Track(1)
        thresholds, minimum = self._enable["thresholds"], self._enable["minimum_low_s"]
        track = self._read(waves, waves.enable, thresholds, ENABLE, power, doubts, uncertain)
        for span in spans(waves.times, _above(self._levels(waves.supply, thresholds)["low"], waves.enable)):
            whole = waves.times[0] < span.start_s and span.end_s < waves.times[-1]
            if whole and self._falls_short(span.end_s - span.start_s, minimum) and (power.at(span.start_s) or power.at(span.end_s)):
                doubts.append(Doubt(span.start_s, f"the enable pin is low for less than the {minimum * 1e6:g} µs that surely "
                                                  "reset the chip"))
        reacts = Switching(ENABLE, "falling")
        delay_s = (1 - self._variant.settled.get(reacts, 1.0)) * minimum
        for index, switch in enumerate(track.switches):
            if not switch.value and power.at(switch.time_s):
                if minimum > self._tolerance_s:
                    uncertain.add(reacts)
                track.switches[index] = replace(switch, time_s=switch.time_s + delay_s, latest_s=switch.latest_s + minimum)
        return track

    def _falls_short(self, lasted_s: float, needed_s: float) -> bool:
        """Whether something may have lasted less than it needs to, as far as the solver can tell."""
        return needed_s > 0 and lasted_s < needed_s + self._slack_s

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
            around = values_between(waves.times, margin, start - self._slack_s, start + self._slack_s)
            if min(around) < 0 if name == "high" else max(around) > 0:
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
                      [_switch(Turn(index + (not below.rising), below), _SUPPLY) for below, index in found])

    # What the solver cannot tell.

    def _longest(self, on: _Track) -> Iterator[tuple[float, float]]:
        """The on-times as they can be if the enable starts or ends them. The supply does that at a certain voltage."""
        by_enable = {switch.time_s for switch in on.switches if switch.source == ENABLE}
        for start, end in on.intervals(self._horizon_s):
            yield start - self._slack_s * (start in by_enable), end + self._slack_s * (end in by_enable)

    def _seen(self, tracks: dict[str, _Track]) -> list[_Seen]:
        """Every change, in time order, that a valid chip or the solver's error can bring into an on-time."""
        starts, ends = ({switch.time_s: moment(switch) for switch in tracks[ENABLE].switches}
                        for moment in (lambda switch: switch.earliest_s, lambda switch: switch.latest_s))
        spells = [(starts.get(start, start), ends.get(end, end)) for start, end in tracks[ENABLE].intervals(self._horizon_s)]
        found = [(Change(channel, number), switch) for channel, track in tracks.items() for number, switch in enumerate(track.switches)
                 if channel == ENABLE or not switch.was_set and any(
                     start - self._slack_s <= switch.latest_s and switch.earliest_s <= end + self._slack_s for start, end in spells)]
        return sorted(found, key=lambda item: (item[1].time_s, item[0]))

    def _too_short(self, tracks: dict[str, _Track], seen: Iterable[_Seen]) -> list[Doubt]:
        """Pulses so short that a small error of the solver could make or lose them."""
        found = []
        for change, rise in seen:
            track, number = tracks[change.channel], change.number
            before = track.switches[number - 1].value if number else track.initial
            fall = track.switches[number + 1] if number + 1 < len(track.switches) else None
            ends = fall and fall.value == before and not fall.was_set
            if change.channel != ENABLE and ends and fall.from_s - rise.to_s < self._slack_s:
                found.append(Doubt(rise.time_s, f"{change.channel} changes and returns in less time than the solver can resolve"))
        return found

    def _too_late(self, seen: Iterable[_Seen]) -> list[Doubt]:
        return [Doubt(switch.time_s, f"{change.channel} changes so close to the end of the run that the chip may or may not see it")
                for change, switch in seen
                if switch.from_s - self._tolerance_s <= self._horizon_s <= switch.to_s + self._tolerance_s]

    def _close(self, seen: Iterable[_Seen]) -> list[list[_Seen]]:
        """Changes that follow each other within the solver's error and do not all come from one waveform."""
        groups: list[list[_Seen]] = []
        latest_s = -math.inf
        for change, switch in seen:
            if switch.from_s - latest_s > self._slack_s:
                groups.append([])
            groups[-1].append((change, switch))
            latest_s = max(latest_s, switch.to_s)
        return [group for group in groups if len({switch.source for _, switch in group}) > 1]

    def _crowded(self, seen: Sequence[_Seen]) -> list[Doubt]:
        """Ranges in which an input may switch, or the chip may start, that hold more than one other change.

        A chip between the extremes then sees an order that neither extreme shows. One that switches off in between only
        misses the end of what the latest one does.
        """
        found = []
        for change, switch in seen:
            if switch.tried and (change.channel != ENABLE or switch.value):
                inside = [(other, its) for other, its in seen if its.source != switch.source
                          and its.earliest_s < switch.latest_s + self._slack_s and switch.earliest_s < its.latest_s + self._slack_s]
                if len(inside) > 1:
                    found.append(self._disordered([(change, switch), *inside]))
        return found

    @staticmethod
    def _disordered(group: Sequence[_Seen]) -> Doubt:
        return Doubt(min(switch.earliest_s for _, switch in group), f"{listed(change.channel for change, _ in group)} change at "
                     "nearly the same time, and more than two changes can come in more orders than anybody tries")

    def _put_in_order(self, pair: Pair, tracks: dict[str, _Track]) -> None:
        """Move one of two close changes to where the variant wants it. The chip's own start or end stays."""
        first = self._variant.settled.get(pair)
        if first is None:
            return
        fixed = next((change for change in pair.outcomes if change.channel == ENABLE), pair.other(first))
        moved = pair.other(fixed)
        switches, anchor = tracks[moved.channel].switches, tracks[fixed.channel].switches[fixed.number]
        time_s = switches[moved.number].time_s
        if moved == first:
            # What the chip notices just before it switches off, it may have had all of the solver's error to answer.
            lead_ns = self._slack_s * NS if fixed.channel == ENABLE and not anchor.value else 1
            time_s = min(time_s, (_whole_ns(anchor.time_s) - lead_ns) / NS)
        else:
            time_s = max(time_s, (_whole_ns(anchor.time_s) + 1) / NS)
        switches[moved.number] = replace(switches[moved.number], time_s=time_s)

    def _gated(self, channel: str, track: _Track, on: _Track) -> list[Exchange]:
        """Report a value while the chip is on: at every start if it changed since, then every switch."""
        sent = track.initial if on.initial else 0
        found = [Exchange(InputEvent(0, channel, sent), 0.0, None, 0.0, 0.0)]
        starts = {switch.time_s: switch for switch in on.switches}
        for start, end in on.intervals(self._horizon_s):
            if start in starts and track.at(start) != sent:
                sent = track.at(start)
                found.append(_exchange(channel, starts[start], sent))
            for switch in track.switches:
                if start < switch.time_s <= end and switch.value != sent:
                    sent = switch.value
                    found.append(_exchange(channel, switch, sent))
        return [item for item in found if item.event.at_ns < round(self._horizon_s * NS)]

    # From the chip to the circuit.

    def drivers(self, run: GuestRun, nets: dict[str, dict]) -> list[dict]:
        """Pin drivers and pulls for the bench; `nets` gives the GPIO of each its net, supply and return."""
        scale = self._corner.get("drive_scale", 1.0)
        outputs = []
        for pin in self._pins:
            if "output" in pin:
                ohms = {key: value * scale for key, value in pin["output"].items()}
                states = _states((at_ns, drive) for at_ns, drive, _ in self._pad(run, pin))
                outputs.append(self._driver(f"chip-{gpio_channel(pin['gpio'])}", nets[str(pin["gpio"])], ohms, states))
        return outputs + self.pulls(run, nets)

    def pulls(self, run: GuestRun, nets: dict[str, dict]) -> list[dict]:
        """The internal pulls alone, as weak drivers."""
        scale = self._corner.get("pull_scale", 1.0)
        found = []
        for pin in self._pins:
            states = _states((at_ns, _PULL_LEVELS.get(pull, "Z")) for at_ns, _, pull in self._pad(run, pin))
            if "pull_ohm" in pin and any(state["level"] != "Z" for state in states):
                ohms = dict.fromkeys(("high_ohm", "low_ohm"), pin["pull_ohm"] * scale)
                found.append(self._driver(f"chip-{gpio_channel(pin['gpio'])}-pull", nets[str(pin["gpio"])], ohms, states))
        return found

    def _pad(self, run: GuestRun, pin: dict) -> list[tuple[int, str, str]]:
        """The states of a pad, with the variant's level where nobody can state them."""
        changes = [change for change in run.pads if change.gpio == pin["gpio"]]
        levels = {period.number: level for period, level in self._variant.pads.items() if period.gpio == pin["gpio"]}
        states = _stated(changes, levels)
        # Only a pad that can drive does so when the chip is out of its range.
        return _held(states, self._variant.held, self._variant.spells) if self._variant.held and "output" in pin else states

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
