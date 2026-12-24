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
from itertools import combinations, cycle, pairwise
from random import Random
from typing import ClassVar

from coupling_oracle import Rule

VDD, ON_V, OFF_V = 3.3, 2.0, 1.8
STEEP = 1e-4  # The edge of a net that jumps.
_AT_ONCE = 1e-7
_LEAST_V = 1e-9
_BLUR_V = 0.01
_SMALLEST_PULSE = 0.001
_MOST_EVENTS = 4000
_PARTS, _LASTS = 24, 12  # Straight pieces for each time constant of a capacitor, and time constants until it rests.

Line = list[tuple[float, float]]
States = list[tuple[float, str]]
Pads = dict[int, States]
Circuit = Callable[[Pads], dict[str, Line]]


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
                target = self.rest if level == "Z" else VDD * ((level == "1") != self.inverted)
        return [*found, (found[-1][0] + 1e9, now)]


@dataclass(frozen=True)
class Charged:
    """A capacitor that one pad charges and discharges through a resistor. Without the pad it keeps its voltage."""

    source: int
    time_constant: float

    def _after(self, before: float, level: str, time: float) -> float:
        target = before if level == "Z" else VDD * (level == "1")
        return target + (before - target) * math.exp(-time / self.time_constant)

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
        corners, found = self.corners(pads, states[-1][0] + _LASTS * self.time_constant), [(0.0, 0.0)]
        for ((start, before), (end, _)), (_, level) in zip(pairwise(corners), states, strict=True):
            inside = [start + part * self.time_constant / _PARTS for part in range(1, _LASTS * _PARTS)]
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
            if what in ("0", "1", "X"):
                found.append((gpio, what))
            else:
                (kind, options), inputs = self.rules[gpio], _Inputs(self._levels)
                if what == "boot":
                    self._running[gpio] = kind(**options)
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
            if what in ("0", "1", "X"):
                self.orders.append((now, now + delay, gpio, what))

    def _put(self, time: float, gpio: int, what: object) -> None:
        self._entries += 1
        heapq.heappush(self._queue, (time, self._entries, gpio, what))


# One valid chip

@dataclass(frozen=True)
class ValidChip:
    """One choice of all that a declaration leaves open.

    `points` has the shares at which each input falls and rises. `unknown` has the levels that unknown pads hold, in the
    order in which they become unknown. `finds` has the levels that the chip finds where an input lies between its two points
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
    """What the declaration says about every chip.

    `bands` has the guaranteed low and high level of each input. The guide counts an edge as certain if it passes them
    within the tolerance: every chip then sees it in the middle.
    """

    bands: dict[str, tuple[float, float]]
    tolerance: float
    least_v: float = 3.0


class _Life:
    """The chip between power-on and the end of the run: always the next event of all, and what follows from it."""

    def __init__(self, circuit: Circuit, chip: ValidChip, firmware: Program, horizon: float, declared: Declared):
        self.circuit, self.chip, self.firmware, self.horizon, self.declared = circuit, chip, firmware, horizon, declared
        self.draw, self.unknown = Random(chip.ties), cycle(chip.unknown)
        self.finds = cycle(chip.finds) if chip.finds else iter(lambda: self.draw.choice("01"), None)
        self.now, self.goes_off = 0.0, math.inf
        self.course = Course({gpio: [(0.0, "Z")] for gpio in firmware.rules})
        self.wanted = dict.fromkeys(firmware.rules, "Z")
        self.lines = circuit(self.course.pads)
        self.changed_at: dict[str, float] = {}
        self.passing: dict[str, float] = {}
        self.ends: dict[str, float] = {}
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
            # An edge that counts as certain ends before the input can turn again.
            since = max(self.now, self.ends.get(name, 0.0))

            def passes(share: float) -> float:
                return next_passage(self.lines[name], supply, share, since, rising=not high)

            low, top = self.declared.bands[name]
            first, last = sorted((passes(low), passes(top)))
            certain = last - first <= self.declared.tolerance
            self.passing[name] = last if certain else 0.0
            return passes((low + top) / 2 if certain else self.chip.points[name][0 if high else 1])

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
        self.ends[name] = self.passing[name]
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
        self.ends["enable"] = self.passing["enable"]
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
        """An unknown pad holds one level for as long as it is unknown."""
        if wanted == self.wanted[gpio]:
            return
        self.wanted[gpio] = wanted
        level = next(self.unknown) if wanted == "X" else wanted
        states = self.course.pads[gpio]
        if level != states[-1][1]:
            states.append((self.now, level))
            self.lines = self.circuit(self.course.pads)


def live(circuit: Circuit, chip: ValidChip, firmware: Program, horizon: float, declared: Declared) -> Course:
    return _Life(circuit, chip, firmware, horizon, declared).run()


# A valid solver

Kind = tuple[int, int, int]


def kinds(gpio: int, states: States) -> Iterator[Kind]:
    """Of every change of a pad: which pad, up or down, and whether it is an odd or an even one of those."""
    heights, counts = {"0": 0, "Z": 1, "1": 2}, Counter()
    for (_, before), (_, after) in pairwise(states):
        way = 1 if heights[after] > heights[before] else -1
        counts[way] += 1
        yield gpio, way, counts[way] % 2


def misplaced(pads: Pads, errors: Mapping[Kind, float], apart: float = 0.0) -> Pads:
    """The same changes, off by the error of their kind. Each keeps this distance at least to the one that it follows."""
    found = {}
    for gpio, (first, *changes) in pads.items():
        moved = [first]
        for (time, level), kind in zip(changes, kinds(gpio, pads[gpio]), strict=True):
            moved.append((max(time + errors[kind], moved[-1][0] + apart), level))
        found[gpio] = moved
    return found


def is_valid_solution(shown: Pads, true: Pads, most: float) -> bool:
    """Whether every kind of change has one error and none is larger than this, as long as both have the same changes.

    A pad that is released, or no longer released, changes with the chip's power and not with an input.
    """
    errors = defaultdict(list)
    for gpio, states in true.items():
        for (_, before), (time, level), (seen, same), kind in zip(states, states[1:], shown[gpio][1:], kinds(gpio, states), strict=False):
            if level != same:
                break
            if "Z" not in (before, level):
                errors[kind].append(seen - time)
    return all(max(found) - min(found) < 0.005 and max(map(abs, found)) <= most for found in errors.values())


def without_last_answers(pads: Pads, within: float) -> Pads:
    """The pads without what they do this shortly before the chip is switched off. The guide says that this can be missing."""
    found: Pads = {}
    for gpio, states in pads.items():
        kept: States = []
        for time, level in states:
            while level == "Z" and len(kept) > 1 and time - kept[-1][0] <= within:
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
        changes = sorted((time, number, level == "1") for number, gpio in enumerate((self.one, self.other)) for time, level in pads[gpio])
        high, found = [False, False], []
        for time, number, level in changes:
            high[number] = level
            if found and found[-1][0] == time:
                found.pop()
            found.append((time, "1" if self.RULES[self.how](*high) else "0"))
        return found


def highs(pads: Pads, source: int | Joined, horizon: float) -> list[tuple[float, float]]:
    """The times during which the source is high. If it is still high at the end of the run, that is where it ends."""
    states, found = pads[source] if isinstance(source, int) else source.states(pads), []
    for (start, level), (end, _) in pairwise([*states, (horizon, "")]):
        if level == "1" and min(end, horizon) > start:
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
    source: int | Joined

    def of(self, pads: Pads, horizon: float) -> float:
        return min((end - start for start, end in highs(pads, self.source, horizon)), default=math.inf)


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
class Highest:
    """The highest voltage of a net during the run."""

    net: Given | Charged

    def of(self, pads: Pads, horizon: float) -> float:
        return max(level for _, level in self.net.corners(pads, horizon))


@dataclass(frozen=True)
class AtEnd:
    """The voltage of a net at the end of the run."""

    net: Given | Charged

    def of(self, pads: Pads, horizon: float) -> float:
        return self.net.corners(pads, horizon)[-1][1]


Quantity = FirstRise | LastFall | ShortestHigh | LongestHigh | ShortestPeriod | HighAtEnd | Overlap | Differ | Rises | Highest | AtEnd


@dataclass(frozen=True)
class Check:
    """A quantity of at most, or at least, this limit. A deadline after the end of the run is open if nothing came yet."""

    quantity: Quantity
    limit: float
    at_most: bool

    def margin(self, pads: Pads, horizon: float) -> float:
        distance = self.limit - self.quantity.of(pads, horizon)
        return distance if self.at_most else -distance

    def status(self, pads: Pads, horizon: float) -> str:
        found = self.quantity.of(pads, horizon)
        if isinstance(self.quantity, FirstRise) and math.isinf(found) and self.limit > horizon:
            return "unknown"
        return "pass" if (found <= self.limit if self.at_most else found >= self.limit) else "fail"

    def surely(self, pads: Pads, horizon: float, slack: float) -> str | None:
        """The status, unless it depends on every change being this little earlier or later, or on a few millivolts."""
        draw = Random(0)
        shifts = [lambda: 0.0, lambda: slack, lambda: -slack, *[lambda: draw.uniform(-slack, slack)] * 10]
        blur = _BLUR_V if isinstance(self.quantity, Highest | AtEnd) else 0.0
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
    by every bit of the output's number. So every two kinds move against each other at least once. A pulse that would vanish
    is also tried at its smallest length. Then every kind of change moves alone, earlier and later, and the larger effects of
    all of them add up.
    """
    every = sorted({kind for gpio, states in pads.items() for kind in kinds(gpio, states)})
    numbers = {gpio: number for number, gpio in enumerate(sorted(pads))}
    halves = [lambda kind: 1, lambda kind: kind[1], lambda kind: 1 if kind[2] else -1]
    halves += [lambda kind, bit=bit: 1 if numbers[kind[0]] >> bit & 1 else -1 for bit in range((len(pads) - 1).bit_length())]
    together = [{kind: side * half(kind) for kind in every} for half in halves for side in (-most, most)]
    said, margin = check.status(pads, horizon), check.margin(pads, horizon)
    if any(check.status(misplaced(pads, errors, apart), horizon) != said for errors in together for apart in (0.0, _SMALLEST_PULSE)):
        return False
    if math.isinf(margin):
        return True

    def effect(kind: Kind) -> float:
        alone = ({**dict.fromkeys(every, 0.0), kind: error} for error in (-most, most))
        return max(abs(check.margin(misplaced(pads, errors), horizon) - margin) for errors in alone)

    return sum(map(effect, every)) < abs(margin)


def _in_order(states: States, shift: Callable[[], float]) -> States:
    """Every change moved on its own, but none before the one that it follows."""
    found: States = []
    for time, level in states:
        moved = time + shift() if time > 0 else time
        found.append((max(moved, found[-1][0]) if found else max(moved, 0.0), level))
    return found
