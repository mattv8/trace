"""What is really true of a circuit, a firmware and a valid chip: exact nets, one chip after the other, and named checks.

The verdicts of the closed loop are held against this, so nothing here comes from the engine. `coupling_oracle` has a chip
of its own, by the author of the engine. This is a second one on purpose, and only the habits of the firmware are shared.
All times are in microseconds. Switching points are shares of the supply.
"""

import heapq
import math
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from itertools import combinations, cycle, pairwise, takewhile
from random import Random
from typing import ClassVar

from coupling_oracle import Rule

VDD, ON_V, OFF_V, LEAST_V = 3.3, 2.0, 1.8, 3.0
STEEP = 1e-4  # The edge of a net that jumps.
_AT_ONCE = 1e-7
_LEAST_V = 1e-9
_BLUR_V = 0.01
_SMALLEST_PULSE = 0.001
_MOST_EVENTS = 4000
_QUITE_LATER = 4.0  # More than any solver is off from one change to the next one in these circuits.
_PARTS, _LASTS = 24, 12  # Straight pieces for each time constant of a capacitor, and time constants until it rests.

Line = list[tuple[float, float]]
States = list[tuple[float, str]]
Pads = dict[int, States]
Circuit = Callable[[Pads], dict[str, Line]]

# What a pad does to its net, from the lowest to the highest: driven low, pulled down, released, pulled up, driven high.
_ELECTRICAL = "0DZU1"
_HIGH = "U1"
# What a pad does that nobody can state, if it is low, released or high: as near to that as its record allows.
_UNKNOWN = {"X": "0Z1", "Z0": "0ZZ", "Z1": "ZZ1", "Z0U": "0UU", "Z1D": "DD1"}
_ORDERS = frozenset((*_ELECTRICAL, *_UNKNOWN))


# Nets

def volts(line: Line, time: float) -> float:
    index = bisect_right(line, time, key=lambda point: point[0])
    if index in (0, len(line)):
        return line[min(index, len(line) - 1)][1]
    (start, before), (end, after) = line[index - 1:index + 1]
    return before + (after - before) * (time - start) / (end - start)


@dataclass(frozen=True)
class Given:
    """A net that nothing of the chip moves."""

    points: tuple[tuple[float, float], ...]

    def line(self, pads: Pads) -> Line:
        return list(self.points)

    def corners(self, pads: Pads, end: float) -> Line:
        """Where its voltage can be the highest until this time."""
        return [*(point for point in self.points if point[0] < end), (end, volts(self.line(pads), end))]


@dataclass(frozen=True)
class Follows:
    """A net that moves at a constant rate to the level that one pad gives it, and back to its rest without one.

    `late` is for a solver that shows every turn of the net too late.
    """

    source: int
    volts_per_us: float
    rest: float = 0.0
    inverted: bool = False
    late: float = 0.0

    def line(self, pads: Pads) -> Line:
        found, now, target = [(0.0, self.rest)], self.rest, self.rest
        for time, level in [*((time + self.late * (time > 0), level) for time, level in pads[self.source]), (math.inf, None)]:
            since = found[-1][0]
            arrives = since + abs(target - now) / self.volts_per_us
            if arrives < time:
                if arrives > since:
                    found.append((arrives, target))
                now = target
            else:
                now += math.copysign((time - since) * self.volts_per_us, target - now)
            if level is not None:
                if time > found[-1][0]:
                    found.append((time, now))
                target = self.rest if level == "Z" else VDD * ((level in _HIGH) != self.inverted)
        return [*found, (found[-1][0] + 1e9, now)]


@dataclass(frozen=True)
class Charged:
    """A capacitor that one pad charges and discharges through a resistor, and a pull of the pad more slowly.

    Without the pad it keeps its voltage.
    """

    source: int
    time_constant: float
    pulled: float = math.inf

    def _constant(self, level: str) -> float:
        return {"0": self.time_constant, "1": self.time_constant, "Z": math.inf}.get(level, self.pulled)

    def _after(self, before: float, level: str, time: float) -> float:
        target = VDD * (level in _HIGH)
        return target + (before - target) * math.exp(-time / self._constant(level))

    def corners(self, pads: Pads, end: float) -> Line:
        """Its voltage at every change of the pad until this time, and then."""
        found = [(0.0, 0.0)]
        for (start, level), (following, _) in pairwise([*pads[self.source], (math.inf, "")]):
            if start < end:
                until = min(following, end)
                found.append((until, self._after(found[-1][1], level, until - start)))
        return found

    def line(self, pads: Pads) -> Line:
        """The curve in straight pieces."""
        states = pads[self.source]
        constants = [self._constant(level) for _, level in states]
        rests = _LASTS * constants[-1] if math.isfinite(constants[-1]) else 1.0
        corners, found = self.corners(pads, states[-1][0] + rests), [(0.0, 0.0)]
        for ((start, before), (end, _)), (_, level), constant in zip(pairwise(corners), states, constants, strict=True):
            inside = [start + part * constant / _PARTS for part in range(1, _LASTS * _PARTS)] if math.isfinite(constant) else []
            times = [*(time for time in inside if time < end), end]
            found += [(time, self._after(before, level, time - start)) for time in times if time > found[-1][0]]
        return [*found, (found[-1][0] + 1e9, found[-1][1])]


@dataclass(frozen=True)
class Nudged:
    """A net that a high pad lifts a little, through a large resistor."""

    base: Given
    source: int
    lift_v: float

    def line(self, pads: Pads) -> Line:
        base = self.base.line(pads)
        lifts = [(time, self.lift_v * (level == "1")) for time, level in pads[self.source]]
        steps: Line = [(0.0, lifts[0][1])]
        for (_, before), (time, after) in pairwise(lifts):
            if after != before:
                steps += [(max(time, steps[-1][0]), before), (max(time, steps[-1][0]) + STEEP, after)]
        steps.append((max(steps[-1][0], base[-1][0]) + 1, steps[-1][1]))
        times = sorted({time for time, _ in (*base, *steps)})
        return [(time, volts(base, time) + volts(steps, time)) for time in times]


@dataclass(frozen=True)
class Wavering:
    """A rise that a solver shows at one of two times: always at the other one than that which an output already answers.

    So a loop with it never settles. It ends if the two are close enough, with a firmware that was told the wrong one of them.
    """

    source: int
    latency: float
    one: float
    other: float

    def line(self, pads: Pads) -> Line:
        answers = next((time - self.latency for time, level in pads[self.source] if level == "1"), self.other)
        rises = self.other if abs(answers - self.one) < abs(answers - self.other) else self.one
        return [(0.0, 0.0), (rises, 0.0), (rises + STEEP, VDD), (rises + 1e9, VDD)]


# Firmware

class _Inputs(dict):
    """The levels of the inputs, which notes those that somebody looks at."""

    def __init__(self, levels: dict[str, int]):
        super().__init__(levels)
        self.seen: set[str] = set()

    def __getitem__(self, name: str) -> int:
        self.seen.add(name)
        return super().__getitem__(name)


class Program:
    """One rule for each output while the chip is on. It boots, reads the inputs, and then answers edges and its own timers.

    `looks` has every moment at which it looks at an input by itself, not because one changed. A rule that answers edges
    does so at its start, because it misses all that came before, and with each of its timers, because an edge can stop them.
    `orders` has every level that a pad is told to take: since when that is settled, when it happens, which pad and level.
    """

    BOOT = 3.0

    def __init__(self, rules: dict[int, tuple[type[Rule], dict]]):
        self.rules, self.looks, self.orders = rules, [], []
        self.stop()

    def stop(self) -> None:
        self._running: dict[int, Rule] = {}
        self._queue: list[tuple[float, int, int, object]] = []
        self._entries = 0
        self._levels: dict[str, int] = {}

    def boot(self, now: float, levels: dict[str, int]) -> None:
        self.stop()
        self._levels = dict(levels)
        for gpio in self.rules:
            self._put(now + self.BOOT, gpio, "boot")

    def next_time(self) -> float:
        return self._queue[0][0] if self._queue else math.inf

    def edge(self, now: float, name: str, level: int) -> None:
        self._levels[name] = level
        for gpio, rule in self._running.items():
            if name in (rule.a, rule.b):
                self._answer(now, gpio, rule.edge(name, level, self._levels))

    def advance(self, now: float) -> list[tuple[int, str]]:
        """Every pad that changes until now, in order."""
        found = []
        while self.next_time() <= now + _LEAST_V:
            time, _, gpio, what = heapq.heappop(self._queue)
            if what in _ORDERS:
                found.append((gpio, what))
            else:
                (kind, options), inputs = self.rules[gpio], _Inputs(self._levels)
                if what == "boot":
                    self._running[gpio] = kind(**options)
                    self._running[gpio].began = time
                    answers = self._running[gpio].start(inputs)
                else:
                    answers = self._running[gpio].timer(what, inputs)
                if kind.edge is not Rule.edge or kind.rise is not Rule.rise:
                    inputs.seen |= {options["a"], options["b"]}
                self.looks += [(time, name) for name in inputs.seen]
                self._answer(time, gpio, answers)
        return found

    def _answer(self, now: float, gpio: int, answers: list[tuple[float, object]]) -> None:
        for delay, what in answers:
            self._put(now + delay, gpio, what)
            if what in _ORDERS:
                self.orders.append((now, now + delay, gpio, what))

    def _put(self, time: float, gpio: int, what: object) -> None:
        self._entries += 1
        heapq.heappush(self._queue, (time, self._entries, gpio, what))


# One valid chip

@dataclass(frozen=True)
class ValidChip:
    """One choice of all that a declaration leaves open.

    `points` has the shares at which each input falls and rises. `unknown` says for every period in which nobody can state a
    pad, in their order, whether it is low (0), released (Z) or high (1), as near as the record allows. `finds` has the levels that the chip finds where an input lies between its two points
    at a start. `ties` settles which of two events at the same instant comes first, and `finds` if there is none.
    """

    points: dict[str, tuple[float, float]]
    notices_low_after: float = 0.0
    unknown: str = "0"
    ties: int = 0
    finds: str = ""


@dataclass
class Course:
    """What this chip did: its pads, and when its firmware noticed what.

    The guide excludes a firmware that reacts to a narrow range of times. `closest_look` is the shortest time between a
    change of an input and a moment at which the firmware looks at it by itself. `closest_race` is the shortest time between
    two different levels for one pad, if the firmware did not decide on them at the same time: one delay of it against another.
    """

    pads: Pads
    noticed: list[tuple[float, str, int]] = field(default_factory=list)
    shortest_pulse: float = math.inf
    closest_look: float = math.inf
    closest_race: float = math.inf
    below_range: bool = False

    @property
    def switch_offs(self) -> list[float]:
        return [time for time, name, level in self.noticed if name == "on" and not level]


def next_passage(line: Line, supply: Line, share: float, now: float, *, rising: bool, offset: float = 0.0) -> float:
    """The first moment from now on at which a line lies beyond its switching point."""
    def beyond(time: float) -> float:
        excess = volts(line, time) - share * volts(supply, time) - offset
        return excess if rising else -excess

    start, before = now, beyond(now)
    if before > _LEAST_V:
        return now
    for end in sorted({time for time, _ in (*line, *supply) if time > now}):
        after = beyond(end)
        if after > _LEAST_V:
            return start + (end - start) * max(-before, 0.0) / (after - before)
        start, before = end, after
    return math.inf


@dataclass(frozen=True)
class Declared:
    """What the declaration says about every chip."""

    tolerance: float
    least_v: float = LEAST_V


class _Life:
    """The chip between power-on and the end of the run: always the next event of all, and what follows from it."""

    def __init__(self, circuit: Circuit, chip: ValidChip, firmware: Program, horizon: float, declared: Declared):
        self.circuit, self.chip, self.firmware, self.horizon, self.declared = circuit, chip, firmware, horizon, declared
        self.draw, self.unknown = Random(chip.ties), cycle(chip.unknown)
        self.finds = cycle(chip.finds) if chip.finds else iter(lambda: self.draw.choice("01"), None)
        self.now, self.goes_off = 0.0, math.inf
        self.course = Course({gpio: [(0.0, "Z")] for gpio in firmware.rules})
        self.wanted, self.assumed = dict.fromkeys(firmware.rules, "Z"), dict.fromkeys(firmware.rules, "Z")
        self.lines = circuit(self.course.pads)
        self.changed_at: dict[str, float] = {}
        self.on = False
        self.powered = volts(self.lines["supply"], 0.0) > ON_V
        self.enable_high = "enable" not in self.lines or self._found("enable")
        self.released = self.enable_high
        self.levels: dict[str, int] = {}
        firmware.stop()

    def run(self) -> Course:
        self._gate()
        for _ in range(_MOST_EVENTS):
            events = self._events()
            first = min(time for time, _ in events)
            if first >= self.horizon:
                changes = [(time, name) for time, name, _ in self.course.noticed]
                near = [abs(time - at) for at, seen in self.firmware.looks for time, name in changes if name == seen]
                self.course.closest_look = min(near, default=math.inf)
                self.course.closest_race = self._closest_race()
                return self.course
            act = self.draw.choice([act for time, act in events if time <= first + _AT_ONCE])
            self.now = max(self.now, first)
            act()
        raise RuntimeError("the circuit never settles")

    def _closest_race(self) -> float:
        apart = 2 * self.declared.tolerance
        return min((abs(time - other) for (since, time, gpio, level), (before, other, same, another) in combinations(self.firmware.orders, 2)
                    if gpio == same and level != another and abs(since - before) > apart), default=math.inf)

    def _inputs(self) -> list[str]:
        return [name for name in self.lines if name not in ("supply", "enable")]

    def _found(self, name: str) -> bool:
        """The level that an input has when the chip looks at it for the first time."""
        falls, rises = self.chip.points[name]
        level, supply = volts(self.lines[name], self.now), volts(self.lines["supply"], self.now)
        return next(self.finds) == "1" if falls * supply < level < rises * supply else level > rises * supply

    def _events(self) -> list[tuple[float, Callable[[], None]]]:
        supply = self.lines["supply"]

        def supply_passes(level: float, rising: bool) -> float:
            return next_passage(supply, supply, 0.0, self.now, rising=rising, offset=level)

        def input_passes(name: str, high: bool) -> float:
            return next_passage(self.lines[name], supply, self.chip.points[name][0 if high else 1], self.now, rising=not high)

        events = [(supply_passes(OFF_V if self.powered else ON_V, not self.powered), self._turn_power), (self.goes_off, self._go_off)]
        if "enable" in self.lines:
            events.append((input_passes("enable", self.enable_high), self._turn_enable))
        if self.on:
            events += [(input_passes(name, bool(self.levels[name])), lambda name=name: self._turn_input(name)) for name in self._inputs()]
            events.append((self.firmware.next_time(), self._work))
            if not self.course.below_range:
                events.append((supply_passes(self.declared.least_v, False), self._leave_range))
        return events

    def _turn_input(self, name: str) -> None:
        self.levels[name] = 1 - self.levels[name]
        self.course.shortest_pulse = min(self.course.shortest_pulse, self.now - self.changed_at.get(name, -math.inf))
        self.changed_at[name] = self.now
        self.course.noticed.append((self.now, name, self.levels[name]))
        self.firmware.edge(self.now, name, self.levels[name])

    def _turn_power(self) -> None:
        self.powered = not self.powered
        if self.powered:
            self.released, self.goes_off = self.enable_high, math.inf
        self._gate()

    def _turn_enable(self) -> None:
        self.enable_high = not self.enable_high
        if self.enable_high:
            self.released, self.goes_off = True, math.inf
            self._gate()
        else:
            self.goes_off = self.now + self.chip.notices_low_after

    def _go_off(self) -> None:
        self.released, self.goes_off = False, math.inf
        self._gate()

    def _leave_range(self) -> None:
        self.course.below_range = True

    def _gate(self) -> None:
        on = self.powered and self.released
        if on == self.on:
            return
        self.on = on
        self.course.noticed.append((self.now, "on", int(on)))
        if on:
            self.levels = {name: int(self._found(name)) for name in self._inputs()}
            self.firmware.boot(self.now, self.levels)
        else:
            self.firmware.stop()
        for gpio in self.wanted:
            self._drive(gpio, "Z")

    def _work(self) -> None:
        for gpio, level in self.firmware.advance(self.now):
            self._drive(gpio, level)

    def _drive(self, gpio: int, wanted: str) -> None:
        """An unknown pad holds one state for as long as nobody can state it, even if its record changes meanwhile."""
        if wanted == self.wanted[gpio]:
            return
        if wanted in _UNKNOWN and self.wanted[gpio] not in _UNKNOWN:
            self.assumed[gpio] = next(self.unknown)
        self.wanted[gpio] = wanted
        level = _UNKNOWN[wanted]["0Z1".index(self.assumed[gpio])] if wanted in _UNKNOWN else wanted
        states = self.course.pads[gpio]
        if level != states[-1][1]:
            states.append((self.now, level))
            self.lines = self.circuit(self.course.pads)


def live(circuit: Circuit, chip: ValidChip, firmware: Program, horizon: float, declared: Declared) -> Course:
    return _Life(circuit, chip, firmware, horizon, declared).run()


# A valid solver

Kind = tuple[int, int, int]
Entry = tuple[int, int]  # An output and the number of one of its changes.
Edge = tuple[int, float]  # An output and the time of one of its changes.
Length = tuple[float, Edge | None, Edge | None]


def kinds(gpio: int, states: States) -> Iterator[Kind]:
    """Of every change of a pad: which pad, up or down, and whether it is an odd or an even one of those."""
    counts = Counter()
    for (_, before), (_, after) in pairwise(states):
        way = 1 if _ELECTRICAL.index(after) > _ELECTRICAL.index(before) else -1
        counts[way] += 1
        yield gpio, way, counts[way] % 2


def misplaced(pads: Pads, errors: Mapping[Kind, float], apart: float = 0.0, wider: Mapping[Entry, float] | None = None) -> Pads:
    """The same changes, off by the error of their kind, or by this many times as much if a change is known less well.

    Each keeps this distance at least to the one that it follows.
    """
    found = {}
    for gpio, (first, *changes) in pads.items():
        moved = [first]
        for number, ((time, level), kind) in enumerate(zip(changes, kinds(gpio, pads[gpio]), strict=True), start=1):
            by = errors[kind] * (wider or {}).get((gpio, number), 1.0)
            moved.append((max(time + by, moved[-1][0] + apart), level))
        found[gpio] = moved
    return found


def shifts(one: Pads, other: Pads) -> dict[Entry, float]:
    """How much later every change comes in the other life of a chip, until the two begin to do different things.

    Shifts can add up from change to change, but no change is much later than one before it or than it was.
    """
    ends = min((time for gpio, states in one.items() for time, _ in other[gpio][len(states):]), default=math.inf)
    found: dict[Entry, float] = {}
    last = dict.fromkeys(one, 0.0)
    for time, gpio, number in sorted((time, gpio, number) for gpio, states in one.items() for number, (time, _) in enumerate(states)):
        then, level = other[gpio][number] if number < len(other[gpio]) else (math.inf, "")
        if level != one[gpio][number][1] or then >= ends or min(abs(then - time - shift) for shift in (0.0, *last.values())) > _QUITE_LATER:
            break
        found[gpio, number] = last[gpio] = then - time
    return found


def corrected(pads: Pads, errors: Mapping[Entry, float]) -> Pads:
    """Every change moved by its own error, if it has one."""
    found: Pads = {}
    for gpio, states in pads.items():
        moved = states[:1]
        for number, (time, level) in enumerate(states[1:], start=1):
            moved.append((max(time + errors.get((gpio, number), 0.0), moved[-1][0]), level))
        found[gpio] = moved
    return found


def is_valid_solution(expected: Pads, true: Pads, most: float, wider: Mapping[Entry, float]) -> bool:
    """Whether every kind of change has one error and none is larger than this, as long as both have the same changes.

    A pad that is released, or no longer released, changes with the chip's power and not with an input. `wider` has the changes
    that are known less well, and how many times their errors may be as large.
    """
    errors, both = defaultdict(list), shifts(expected, true)
    for gpio, states in expected.items():
        for number, ((_, before), (_, level), kind) in enumerate(zip(states, states[1:], kinds(gpio, states), strict=False), start=1):
            if (gpio, number) in wider:
                errors[gpio, number].append(both.get((gpio, number), 0.0) / wider[gpio, number])
            elif (gpio, number) in both and "Z" not in (before, level):
                errors[kind].append(both[gpio, number])
    return all(max(found) - min(found) < 0.005 and max(map(abs, found)) <= most for found in errors.values())


def without_last_answers(pads: Pads, offs: list[float], within: float) -> Pads:
    """The pads without what they do this shortly before the chip is switched off. The guide says that this can be missing."""
    found: Pads = {}
    for gpio, states in pads.items():
        kept: States = []
        for time, level in states:
            is_off = level == "Z" and any(abs(time - off) <= within for off in offs)
            while is_off and len(kept) > 1 and time - kept[-1][0] <= within:
                kept.pop()
            kept.append((time, level))
        found[gpio] = kept
    return found


# What a board asks for: a quantity of a pad, or of a net that follows two pads, during the run

@dataclass(frozen=True)
class Joined:
    """A net that is high as long as both pads together say so, like the two switches of a half bridge or a wired or."""

    one: int
    other: int
    how: str

    RULES: ClassVar = {"or": lambda one, other: one or other, "and": lambda one, other: one and other,
                       "and not": lambda one, other: one and not other, "nor": lambda one, other: not (one or other)}

    def states(self, pads: Pads) -> States:
        return _together(pads, (self.one, self.other), self.RULES[self.how])


@dataclass(frozen=True)
class OfThree:
    """A net that is high as long as three pads together say so, like a relay behind an interlock."""

    gpios: tuple[int, int, int]
    how: str

    RULES: ClassVar = {"two of them": lambda one, two, three: one + two + three >= 2, "an odd number": lambda one, two, three: one ^ two ^ three,
                       "only the first": lambda one, two, three: one and not (two or three),
                       "the first two alone": lambda one, two, three: one and two and not three}

    def states(self, pads: Pads) -> States:
        return _together(pads, self.gpios, self.RULES[self.how])


def _together(pads: Pads, gpios: tuple[int, ...], rule: Callable[..., bool]) -> States:
    """What the rule makes of these pads. If a pad changes twice at one moment, its last level counts."""
    high, found = [False] * len(gpios), []
    changes = [(time, number, level) for number, gpio in enumerate(gpios) for time, level in pads[gpio]]
    for time, number, level in sorted(changes, key=lambda change: change[0]):
        high[number] = level in _HIGH
        if found and found[-1][0] == time:
            found.pop()
        found.append((time, "1" if rule(*high) else "0"))
    return found


def highs(pads: Pads, source: int | Joined | OfThree, horizon: float) -> list[tuple[float, float]]:
    """The times during which the source is high, driven or pulled. If it still is at the end of the run, that is where it ends."""
    states, found = pads[source] if isinstance(source, int) else source.states(pads), []
    for (start, level), (end, _) in pairwise([*states, (horizon, "")]):
        if level != "" and level in _HIGH and min(end, horizon) > start:
            joins = found and found[-1][1] == start
            found[-1:] = [(found[-1][0], min(end, horizon))] if joins else [*found[-1:], (start, min(end, horizon))]
    return found


@dataclass(frozen=True)
class FirstRise:
    """When the source is high for the first time. Never is infinitely late."""

    source: int | Joined

    def of(self, pads: Pads, horizon: float) -> float:
        return next((start for start, _ in highs(pads, self.source, horizon)), math.inf)


@dataclass(frozen=True)
class LastFall:
    """When the source is high for the last time."""

    source: int | Joined

    def of(self, pads: Pads, horizon: float) -> float:
        return max((end for _, end in highs(pads, self.source, horizon)), default=0.0)


@dataclass(frozen=True)
class ShortestHigh:
    """The shortest pulse of the source. One that the end of the run cuts off is none, as the guide says."""

    source: int | Joined

    def of(self, pads: Pads, horizon: float) -> float:
        return min((end - start for start, end in highs(pads, self.source, horizon) if end < horizon), default=math.inf)


@dataclass(frozen=True)
class LongestHigh:
    source: int | Joined

    def of(self, pads: Pads, horizon: float) -> float:
        return max((end - start for start, end in highs(pads, self.source, horizon)), default=0.0)


@dataclass(frozen=True)
class ShortestPeriod:
    """The shortest time from one rise of the source to its next one."""

    source: int | Joined

    def of(self, pads: Pads, horizon: float) -> float:
        return min((later - earlier for (earlier, _), (later, _) in pairwise(highs(pads, self.source, horizon))), default=math.inf)


@dataclass(frozen=True)
class HighAtEnd:
    source: int | Joined

    def of(self, pads: Pads, horizon: float) -> float:
        return float(any(end == horizon for _, end in highs(pads, self.source, horizon)))


@dataclass(frozen=True)
class Overlap:
    """How long two pads are high together, all in all."""

    one: int
    other: int

    def of(self, pads: Pads, horizon: float) -> float:
        return sum(max(min(b, d) - max(a, c), 0.0) for a, b in highs(pads, self.one, horizon) for c, d in highs(pads, self.other, horizon))


@dataclass(frozen=True)
class Differ:
    """How long two pads have different levels, all in all."""

    one: int
    other: int

    def of(self, pads: Pads, horizon: float) -> float:
        def together(gpio: int) -> float:
            return sum(end - start for start, end in highs(pads, gpio, horizon))
        return together(self.one) + together(self.other) - 2 * Overlap(self.one, self.other).of(pads, horizon)


@dataclass(frozen=True)
class Rises:
    source: int | Joined

    def of(self, pads: Pads, horizon: float) -> float:
        return float(len(highs(pads, self.source, horizon)))


@dataclass(frozen=True)
class TimeHigh:
    """How long the source is high, all in all."""

    source: int | Joined | OfThree

    def of(self, pads: Pads, horizon: float) -> float:
        return sum(end - start for start, end in highs(pads, self.source, horizon))


@dataclass(frozen=True)
class Highest:
    """The highest voltage of a net during the run."""

    net: Given | Charged

    def of(self, pads: Pads, horizon: float) -> float:
        return max(level for _, level in self.net.corners(pads, horizon))


@dataclass(frozen=True)
class VoltsAt:
    """The voltage of a net at a given time."""

    net: Given | Charged
    time: float

    def of(self, pads: Pads, horizon: float) -> float:
        return self.net.corners(pads, self.time)[-1][1]


@dataclass(frozen=True)
class AtEnd:
    """The voltage of a net at the end of the run."""

    net: Given | Charged

    def of(self, pads: Pads, horizon: float) -> float:
        return self.net.corners(pads, horizon)[-1][1]


Quantity = FirstRise | LastFall | ShortestHigh | LongestHigh | ShortestPeriod | HighAtEnd | Overlap | Differ | Rises | TimeHigh | Highest | AtEnd | VoltsAt


@dataclass(frozen=True)
class Check:
    """A quantity of at most, or at least, this limit.

    A check that has nothing to measure says so, like one of a bench. Only a deadline during the run is missed then.
    """

    quantity: Quantity
    limit: float
    at_most: bool

    def margin(self, pads: Pads, horizon: float) -> float:
        distance = self.limit - self.quantity.of(pads, horizon)
        return distance if self.at_most else -distance

    def status(self, pads: Pads, horizon: float) -> str:
        found = self.quantity.of(pads, horizon)
        is_missed = isinstance(self.quantity, FirstRise) and self.at_most and self.limit <= horizon
        if math.isinf(found) and not is_missed:
            return "unknown"
        return "pass" if (found <= self.limit if self.at_most else found >= self.limit) else "fail"

    def surely(self, pads: Pads, horizon: float, slack: float) -> str | None:
        """The status, unless it depends on every change being this little earlier or later, or on a few millivolts."""
        draw = Random(0)
        shifts = [lambda: 0.0, lambda: slack, lambda: -slack, *[lambda: draw.uniform(-slack, slack)] * 10]
        blur = _BLUR_V if isinstance(self.quantity, Highest | AtEnd | VoltsAt) else 0.0
        checks = [self, *(replace(self, limit=self.limit + by) for by in (-blur, blur) if blur)]
        moved = [{gpio: _in_order(states, shift) for gpio, states in pads.items()} for shift in shifts]
        found = {check.status(states, horizon) for check in checks for states in moved}
        return found.pop() if len(found) == 1 else None

    def wrong_by(self, pads: Pads, horizon: float, said: str) -> float:
        """The largest error of every single change with which the status still is another one than was said."""
        steps = (0.0, 0.02, 0.05, 0.1, 0.2, 0.35, 0.5, 0.7, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0, 50.0)
        return max((slack for slack in steps if self.surely(pads, horizon, slack) not in (None, said)), default=-1.0)


def holds_for_every_solver(check: Check, pads: Pads, horizon: float, most: float) -> bool:
    """The rule by which the engine finds out whether a check keeps its status if every time is off by this much.

    Moves of all changes together show the jumps: all alike, and one half against the other by direction, by odd or even, and
    each output against the rest, once by time and once by the length of its pulses. A pulse that would vanish is also tried at
    its smallest length. Every two close changes also move against each other alone. Then every kind of change moves alone,
    earlier and later, and the larger effects of all of them add up.
    """
    every = sorted({kind for gpio, states in pads.items() for kind in kinds(gpio, states)})
    halves = [lambda kind: 1, lambda kind: kind[1], lambda kind: 1 if kind[2] else -1]
    halves += [lambda kind, gpio=gpio: 1 if kind[0] == gpio else -1 for gpio in pads]
    halves += [lambda kind, gpio=gpio: kind[1] if kind[0] == gpio else -kind[1] for gpio in pads]
    together = [{kind: side * half(kind) for kind in every} for half in halves for side in (-most, most)]
    together += [errors for _, errors in _against_each_other(pads, most)]
    said, margin = check.status(pads, horizon), check.margin(pads, horizon)
    if any(check.status(misplaced(pads, errors, apart), horizon) != said for errors in together for apart in (0.0, _SMALLEST_PULSE)):
        return False
    return math.isinf(margin) or reach(check.quantity, pads, horizon, most) < abs(margin)


def compared(check: Check, pads: Pads, horizon: float) -> list[Length]:
    """All that such a check of one output compares. As long as none of these changes its sign, the check keeps its status.

    Each is how long something lasts, or lasts longer than the limit, with the changes at both of its ends.
    """
    gpio, limit = check.quantity.source, check.limit
    changes = [time for time, _ in pads[gpio][1:]]
    pulses = [(start, end, end - start - limit) for start, end in highs(pads, gpio, horizon)]
    if isinstance(check.quantity, FirstRise):
        pulses = [(start, horizon, limit - start) for start, _, _ in pulses[:1]]
    elif isinstance(check.quantity, ShortestHigh):
        pulses = [pulse for pulse in pulses if pulse[1] < horizon]
    elif isinstance(check.quantity, ShortestPeriod):
        pulses = [(earlier, later, later - earlier - limit) for (earlier, _, _), (later, _, _) in pairwise(pulses)]
    found = [*pulses, *((earlier, later, later - earlier) for earlier, later in pairwise(changes)), *((time, horizon, horizon - time) for time in changes)]
    return [(length, *((gpio, time) if time in changes and time != horizon else None for time in (start, end))) for start, end, length in found]


def steady_for(check: Check, pads: Pads, horizon: float, most: float) -> float:
    """The largest error of every time with which the check keeps its status, up to this one."""
    low, high = 0.0, most
    if holds_for_every_solver(check, pads, horizon, high):
        return high
    while high - low > 0.01:
        middle = (low + high) / 2
        low, high = (middle, high) if holds_for_every_solver(check, pads, horizon, middle) else (low, middle)
    return low


def reach(quantity: Quantity, pads: Pads, horizon: float, most: float) -> float:
    """How far such errors can move a quantity: what every kind of change does alone adds up, and what two do more together."""
    every, value = sorted({kind for gpio, states in pads.items() for kind in kinds(gpio, states)}), quantity.of(pads, horizon)
    if not math.isfinite(value):
        return math.inf

    def effect(errors: Mapping[Kind, float]) -> float:
        return abs(quantity.of(misplaced(pads, errors), horizon) - value)

    alone = {kind: max(effect(defaultdict(float, {kind: error})) for error in (-most, most)) for kind in every}
    further: dict[tuple[Kind, Kind], float] = defaultdict(float)
    for (one, other), errors in _against_each_other(pads, most):
        further[one, other] = max(further[one, other], effect(errors) - alone[one] - alone[other])
    return sum(alone.values()) + sum(further.values())


def _against_each_other(pads: Pads, most: float) -> Iterator[tuple[tuple[Kind, Kind], Mapping[Kind, float]]]:
    """Every two changes of different outputs that such errors can bring together: right before and after each other, and far past."""
    changes = sorted((time, kind) for gpio, states in pads.items() for (time, _), kind in zip(states[1:], kinds(gpio, states), strict=True))
    pairs = {(one, other, round(later - time, 2)): later - time for index, (time, one) in enumerate(changes)
             for later, other in takewhile(lambda change, time=time: change[0] - time < 2 * most, changes[index + 1:]) if one[0] != other[0]}
    for (one, other, _), apart in pairs.items():
        for closer in (apart - _SMALLEST_PULSE, apart + _SMALLEST_PULSE, 2 * most):
            yield (one, other), defaultdict(float, {one: closer / 2, other: -closer / 2})


def worst_errors(draw: Random, badness: Callable[[Pads], float], pads: Pads, most: float) -> dict[Kind, float]:
    """The errors of a valid solver that are worst for something, as far as a search finds them.

    The worst case can lie where two changes meet, so each change is also moved to right before and right after every other one.
    """
    every = sorted({kind for gpio, states in pads.items() for kind in kinds(gpio, states)})
    changes = [(time, kind) for gpio, states in pads.items() for (time, _), kind in zip(states[1:], kinds(gpio, states), strict=True)]

    def score(errors: dict[Kind, float]) -> float:
        return badness(misplaced(pads, errors))

    tries = [{kind: draw.choice([-most, most, draw.uniform(-most, most)]) for kind in every} for _ in range(150)]
    best = max(tries, key=score)
    for _ in range(3):
        for kind in every:
            meets = [other + best[its] - time + by for time, own in changes if own == kind for other, its in changes if its != kind for by in (-0.03, 0.03)]
            best = max((best, *({**best, kind: by} for by in (-most, 0.0, most, *(by for by in meets if abs(by) <= most)))), key=score)
    return best


def _in_order(states: States, shift: Callable[[], float]) -> States:
    """Every change moved on its own, but none before the one that it follows."""
    found: States = []
    for time, level in states:
        moved = time + shift() if time > 0 else time
        found.append((max(moved, found[-1][0]) if found else max(moved, 0.0), level))
    return found
