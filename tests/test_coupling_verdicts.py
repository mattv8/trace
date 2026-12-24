"""Can a user trust the word `pass`? Random circuits, firmware and checks, held against exact valid chips.

Every case draws a circuit, a firmware and one check whose limit lies close to the times that occur. The engine gives its
verdict on the circuit as a solver with a small error shows it. Then valid chips live through the true circuit, one by one
and exactly. A closed verdict is wrong if the check has another status for one of them.

Each input of a valid chip switches somewhere in its guaranteed range, separately for each direction and always at the same
point. The chip takes its own time to notice a low enable, and in every period in which nobody can state a pad, that pad has
a level of its own. The error of a valid solver depends on the output that changes, on the direction, and on whether it is an
odd or an even change. It is at most the error that the report names, which is the tolerance or what finer steps show.

An inconclusive result is never wrong. The campaign counts those, too, because an engine that never decides is of no use.
Set TRACE_VERDICT_CASES for more cases of each family than the default.
"""

import math
import os
import shutil
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import cache
from itertools import product
from random import Random

import pytest
from coupling_checks import (
    STEEP,
    VDD,
    AtEnd,
    Charged,
    Check,
    Circuit,
    Course,
    Declared,
    Differ,
    FirstRise,
    Follows,
    Given,
    HighAtEnd,
    Highest,
    Joined,
    LastFall,
    LongestHigh,
    Nudged,
    Overlap,
    Pads,
    Program,
    Rises,
    ShortestHigh,
    ShortestPeriod,
    ValidChip,
    holds_for_every_solver,
    is_valid_solution,
    live,
    misplaced,
    without_last_answers,
)
from coupling_fixtures import ExactCircuit, ScriptedGuest, coupling, rc_design
from coupling_oracle import (
    Apart,
    Beat,
    Chip,
    Count,
    Firmware,
    First,
    Follower,
    Inverse,
    Look,
    Pulse,
    Rule,
    Toggle,
    Truth,
    World,
)

from tracecad.sim.firmware.corner import Setup
from tracecad.sim.firmware.couple import couple, couple_corners
from tracecad.sim.firmware.history import PadChange

CASES = int(os.environ.get("TRACE_VERDICT_CASES", "10"))
US, TOLERANCE, HORIZON, FINER = 1e-6, 1.0, 500.0, 4.0
EXTREMES, BETWEEN, CANDIDATES, SOLVERS = 30, 8, 40, 24
ROUNDING = 0.02  # Both sides count in nanoseconds, and an answer to an answer rounds more than once.
A, B, C = "gpio34", "gpio35", "gpio36"
WIDE, NARROW, EXACT = (0.25, 0.75), (0.4, 0.6), (0.5, 0.5)
STEADY = Given(((0.0, VDD), (HORIZON + 10, VDD)))
ACCEPTED = {"longest_s": 1e-3, "reason": "campaign"}

Nets = dict[str, Given | Follows | Nudged | Charged]


# Firmware

class Copy(Rule):
    """The level of input a, a little later."""

    def start(self, levels):
        return [(0.0, str(levels[self.a]))]

    def edge(self, channel, value, levels):
        return [(self.latency, str(value))] if channel == self.a else []


class Once(Rule):
    """High a fixed time after the start."""

    def start(self, levels):
        return [(0.0, "0"), (self.time, "1")]


class While(Rule):
    """High from the first rise of input a until the first rise of input b."""

    def start(self, levels):
        self.heard = {self.a: False, self.b: False}
        return [(0.0, "0")]

    def rise(self, channel):
        first, self.heard[channel] = not self.heard[channel], True
        return [(self.latency, "1" if channel == self.a else "0")] if first else []


class Window(Rule):
    """High if input a rises between two times."""

    is_open = False

    def start(self, levels):
        return [(0.0, "0"), (self.time, True), (self.time + self.count, False)]

    def timer(self, tag, levels):
        self.is_open = tag
        return []

    def rise(self, channel):
        return [(self.latency, "1")] if channel == self.a and self.is_open else []


class Doubtful(Rule):
    """Nobody can state the pad for some time after the start. Then it is low, and high some time after that."""

    def start(self, levels):
        return [(0.0, "X"), (self.time / 2, "X"), (self.time, "0"), (self.time + self.latency, "1")]


class DoubtfulTwice(Rule):
    """Two separate times at which nobody can state the pad."""

    def start(self, levels):
        return [(0.0, "X"), (self.time, "0"), (2 * self.time + self.latency, "X"), (3 * self.time + self.latency, "0")]


# One case

@dataclass(frozen=True)
class Case:
    """A circuit, a firmware and a check.

    The check asks for a quantity of a watched output, one of these in `only` if there are any, or for one of both outputs
    if it `compares` them. A solver shows the nets in `coarse` a little off, and those in `finer` once its steps are shorter.
    `misled` has nets as a loop sees them that stops too early. `also` has switching points inside a range that the guide
    speaks of, and `finds` what chips can find at their starts where an input lies between its two points.
    """

    nets: Nets
    bands: dict[str, tuple[float, float]]
    rules: dict[int, tuple[type[Rule], dict]]
    supply: Given = STEADY
    enable: Given | None = None
    minimum_low: float = 0.0
    watched: tuple[int, ...] = (18, 19)
    only: tuple[type, ...] = ()
    compares: bool = False
    rounds: int = 256
    solver_errs: float = 0.3
    finds: tuple[str, ...] = ("",)
    also: tuple[dict[str, tuple[float, float]], ...] = ()
    misled: Nets = field(default_factory=dict)
    coarse: Nets = field(default_factory=dict)
    finer: Nets = field(default_factory=dict)
    check: Check | None = None
    chips_disagree: bool = False

    @property
    def outside(self) -> Nets:
        return {**self.nets, **({"enable": self.enable} if self.enable else {})}

    def circuit(self, *views: Nets) -> Circuit:
        """The true nets, or some of them as somebody sees them."""
        nets = {"supply": self.supply, **self.outside}
        for view in views:
            nets |= view
        return lambda pads: {name: net.line(pads) for name, net in nets.items()}

    def course(self, chip: ValidChip, *views: Nets) -> Course:
        """What the chip does, also right after the end of the run: that may come before it."""
        return live(self.circuit(*views), chip, Program(self.rules), HORIZON + TOLERANCE, Declared(self.bands, TOLERANCE))


def is_covered(course: Course) -> bool:
    """Whether the guide speaks of such a chip: no pulse too short to matter, and no firmware that a narrow range of times decides."""
    return course.shortest_pulse >= 2 * TOLERANCE and min(course.closest_look, course.closest_race) > 2 * TOLERANCE


def steps(draw: Random, moments, start: float = 0.0, width: float | None = None) -> Given:
    """A net that goes from one rail to the other around each of these times."""
    points, level = [(0.0, start)], start
    for moment in sorted(moments):
        wide = draw.choice([STEEP, STEEP, 0.4, 5.0, 25.0, 80.0]) if width is None else width
        begin = max(moment - wide / 2, points[-1][0] + 0.01)
        points += [(begin, level), (begin + wide, VDD - level)]
        level = VDD - level
    return Given((*points, (max(HORIZON, points[-1][0]) + 10, level)))


def ramp(begin: float, wide: float) -> Given:
    return Given(((0.0, 0.0), (begin, 0.0), (begin + wide, VDD), (HORIZON + 200, VDD)))


def beside(draw: Random, moment: float) -> float:
    """A time that is hard to tell from another one."""
    return moment + draw.choice([0.0, draw.uniform(-0.9, 0.9), draw.uniform(-2.5, 2.5), draw.uniform(-2.5, 2.5), draw.uniform(-20, 20)])


def a_little(draw: Random) -> float:
    return draw.choice([draw.uniform(0.05, 0.9), draw.uniform(0.9, 2.5), draw.uniform(2.5, 8.0)])


def options(draw: Random, a: str = A, b: str = B) -> dict:
    return {"a": a, "b": b, "latency": draw.choice([0.2, 1.0, 5.0, 20.0]), "time": draw.uniform(8, 70), "count": draw.randint(1, 3)}


def rule(draw: Random, kinds, a: str = A, b: str = B) -> tuple[type[Rule], dict]:
    return draw.choice(kinds), options(draw, *((b, a) if draw.random() < 0.3 else (a, b)))


# Families of circuits

def slow_edges(draw: Random) -> Case:
    """Inputs that need up to a hundred microseconds from one level to the other."""
    moments = [draw.uniform(40, 470) for _ in range(draw.randint(1, 3))]
    slow = steps(draw, moments, draw.choice([0.0, VDD]), draw.choice([5.0, 20.0, 60.0, 100.0]))
    other = steps(draw, [draw.uniform(40, 480) for _ in range(draw.randint(0, 2))])
    return Case({A: slow, B: other}, {A: WIDE, B: draw.choice([NARROW, WIDE, EXACT])},
                {18: rule(draw, (Copy, Copy, Pulse, Toggle, Count, While, Inverse)), 19: rule(draw, (Copy, Once, Beat, While, Pulse))})


def pulses(draw: Random) -> Case:
    """Steep pulses on both inputs, one often inside another."""
    begin, long, period = draw.uniform(20, 60), draw.uniform(30, 80), draw.uniform(100, 180)
    inside = sorted(draw.uniform(4, long - 4) for _ in range(2))
    if inside[1] - inside[0] < 3:
        inside = [4.0, long - 4]
    outer, inner = ([begin + number * period + part for number in range(draw.randint(1, 2)) for part in parts] for parts in ((0.0, long), inside))
    latency = draw.choice([1.0, 5.0, 20.0])
    copies = {gpio: (Copy, {"a": name, "b": name, "latency": latency, "time": 0.0, "count": 1}) for gpio, name in ((18, A), (19, B))}
    return Case({A: steps(draw, outer, width=STEEP), B: steps(draw, inner, width=STEEP)}, {A: EXACT, B: EXACT}, copies,
                compares=draw.random() < 0.6, solver_errs=1.0)


def slow_and_fast(draw: Random) -> Case:
    """A check compares what follows from a slow input with what follows from a fast one."""
    moment, later = draw.uniform(60, 300), draw.uniform(320, 480)
    slow = steps(draw, [moment, later][:draw.randint(1, 2)], width=draw.choice([3.0, 8.0, 25.0, 80.0]))
    fast = steps(draw, [moment + draw.uniform(-40, 40), later][:draw.randint(1, 2)], width=draw.choice([STEEP, 0.8, 1.6, 2.4]))
    kinds = (Copy, Copy, Pulse, Inverse)
    return Case({A: slow, B: fast}, {A: draw.choice([WIDE, NARROW]), B: draw.choice([WIDE, NARROW, EXACT])},
                {18: (draw.choice(kinds), options(draw, A, A)), 19: (draw.choice(kinds), options(draw, B, B))}, compares=True)


def coinciding(draw: Random) -> Case:
    """Two inputs that change at nearly the same time, steep or slow."""
    moments = [draw.uniform(40, 450) for _ in range(draw.randint(1, 3))]
    return Case({A: steps(draw, moments), B: steps(draw, [beside(draw, moment) for moment in moments])},
                {A: draw.choice([WIDE, NARROW, EXACT]), B: draw.choice([WIDE, NARROW, EXACT])},
                {18: rule(draw, (First, While, Apart, Toggle, Look, Count)), 19: rule(draw, (Copy, First, Apart, Pulse, Once))})


def three_inputs(draw: Random) -> Case:
    """Three inputs whose slow edges overlap in part."""
    middle, names = draw.uniform(80, 400), (A, B, C)
    moments = {name: [middle + draw.uniform(-25, 25), *([draw.uniform(420, 480)] * draw.randint(0, 1))] for name in names}
    return Case({name: steps(draw, moments[name], width=draw.choice([STEEP, 5.0, 20.0, 60.0])) for name in names},
                {name: draw.choice([WIDE, NARROW, EXACT]) for name in names},
                {18: rule(draw, (First, While, Copy, Count, Toggle), *draw.sample(names, 2)),
                 19: rule(draw, (First, While, Copy, Pulse, Apart), *draw.sample(names, 2))})


def moved_pairs(draw: Random) -> Case:
    """Where one input switches decides when an answer comes back, and that answer meets a third input."""
    begin, wide = draw.uniform(40, 150), draw.uniform(4, 80)
    latency, rate, band = draw.choice([1.0, 5.0, 20.0]), draw.choice([0.1, 0.5, 3.0]), draw.choice([NARROW, EXACT])
    share = draw.choice([0.25, 0.5, 0.75, draw.uniform(0.25, 0.75)])
    meets = begin + wide * share + latency + VDD * draw.choice(band) / rate
    answer = {"a": A, "b": B, "latency": latency, "time": draw.uniform(8, 70), "count": 1}
    return Case({A: ramp(begin, wide), B: Follows(18, rate), C: steps(draw, [beside(draw, meets)], width=draw.choice([STEEP, STEEP, 5.0]))},
                {A: WIDE, B: band, C: draw.choice([NARROW, EXACT])},
                {18: (draw.choice([Copy, Copy, Count, Pulse]), answer), 19: rule(draw, (First, While, Apart, Look, Count), B, C)})


def met_in_the_middle(draw: Random) -> Case:
    """Only a chip at the declared level sees two inputs close together, because only its first edge falls into a window."""
    begin, wide, earlier = draw.uniform(40, 120), draw.choice([20.0, 40.0, 80.0]), draw.uniform(5, 15)
    middle, half, other = begin + wide / 2, draw.uniform(2.5, wide / 4 - 1.5), begin + wide + draw.uniform(40, 100)
    window = (Window, {"a": A, "b": A, "latency": 1.0, "time": middle - half - Program.BOOT, "count": 2 * half})
    meets = steps(draw, [other - earlier + draw.uniform(-1.2, 1.2)], width=STEEP)
    return Case({A: ramp(begin, wide), B: Nudged(ramp(other - 20, 40.0), 18, VDD / 40 * earlier), C: meets}, {A: WIDE, B: EXACT, C: EXACT},
                {18: window, 19: rule(draw, (First, First, While), B, C)}, watched=(19,), solver_errs=1.0)


def answered_in_between(draw: Random) -> Case:
    """Only chips between the extremes answer: more than a quarter of all, so at least one of the eight that are sampled.

    The sample shows whether chips answer in between, but not every time at which they do.
    """
    begin, wide = draw.uniform(40, 200), draw.choice([80.0, 160.0])
    span = wide / 2
    long = span * draw.uniform(0.26, 0.32)
    opens = draw.choice([0.0, span / 2]) + draw.uniform(2.5, span / 2 - long - 2.5)
    window = {"a": A, "b": A, "latency": 1.0, "time": begin + wide / 4 + opens - Program.BOOT, "count": long}
    inside = 0.25 + (opens + long / 2) / wide
    return Case({A: ramp(begin, wide), B: steps(draw, [draw.uniform(40, 450)])}, {A: WIDE, B: EXACT},
                {18: (Window, window), 19: rule(draw, (Copy, Once, Pulse), B, B)},
                watched=(18,), only=(HighAtEnd, Rises), solver_errs=0.0, also=({A: (inside, inside), B: EXACT},))


def nudged_before(draw: Random) -> Case:
    """The firmware moves an input a little that has yet to change. Sometimes the budget ends before the loop has seen it."""
    begin, wide, earlier = draw.uniform(60, 200), draw.choice([10.0, 40.0, 100.0]), a_little(draw)
    crossing = begin + wide / 2
    mover = {"a": B, "b": A, "latency": draw.choice([0.2, 1.0, 5.0]), "time": draw.uniform(5, crossing + 5), "count": 1}
    return Case({A: Nudged(ramp(begin, wide), 19, VDD / wide * earlier), B: steps(draw, [draw.uniform(20, crossing)], width=STEEP)},
                {A: draw.choice([EXACT, EXACT, NARROW]), B: EXACT},
                {18: rule(draw, (Copy, Copy, Pulse, While, First, Count)), 19: (draw.choice([Once, Copy]), mover)},
                watched=(18,), rounds=draw.choice([256, 256, 256, 2, 3, 5]), solver_errs=0.1, misled={A: ramp(begin, wide)})


def feedback(draw: Random) -> Case:
    """What the firmware drives comes back to it."""
    returns = Follows(18, draw.uniform(0.05, 2.0), draw.choice([0.0, VDD]), draw.random() < 0.3)
    other = draw.choice([Follows(19, draw.uniform(0.05, 1.0)), steps(draw, [draw.uniform(40, 480), draw.uniform(40, 480)])])
    answer = {"a": A, "b": B, "latency": draw.choice([5.0, 20.0, 40.0]), "time": draw.uniform(20, 70), "count": 1}
    return Case({A: returns, B: other}, {A: draw.choice([NARROW, WIDE, EXACT]), B: draw.choice([WIDE, NARROW, EXACT])},
                {18: (draw.choice([Inverse, Inverse, Count, Pulse, Once]), answer), 19: rule(draw, (Copy, Toggle, Count, Apart, While))})


def late_feedback(draw: Random) -> Case:
    """The solver shows every turn of such a net too late. The errors add up, but its finer steps show most of that."""
    case, late = feedback(draw), draw.uniform(0.1, 0.9)
    turning = {name: net for name, net in case.nets.items() if isinstance(net, Follows)}
    return replace(case, solver_errs=0.0, coarse={name: replace(net, late=late) for name, net in turning.items()},
                   finer={name: replace(net, late=late / FINER) for name, net in turning.items()})


def power_and_enable(draw: Random) -> Case:
    """The chip starts, stops and starts again, and inputs change around those moments."""
    first, fall, back = draw.uniform(20, 50), draw.uniform(150, 260), draw.uniform(300, 380)
    enable = steps(draw, draw.choice([[first], [first, fall], [first, fall, back]]), width=draw.choice([STEEP, 0.4, 5.0, 30.0]))
    supply = STEADY
    if draw.random() < 0.4:  # The supply comes first and goes last.
        supply = steps(draw, draw.choice([[8.0], [8.0, HORIZON - draw.uniform(-3, 60)]]), width=draw.choice([STEEP, 5.0]))
    moments = [beside(draw, draw.choice([first, fall, back, draw.uniform(60, 480)])) for _ in range(draw.randint(1, 3))]
    return Case({A: steps(draw, moments), B: steps(draw, [draw.uniform(60, 480)])},
                {A: draw.choice([WIDE, NARROW, EXACT]), B: NARROW, "enable": draw.choice([NARROW, WIDE])},
                {18: rule(draw, (Copy, Once, Pulse, Beat, Toggle, Count)), 19: rule(draw, (Once, Beat, Copy, While))},
                supply=supply, enable=enable, minimum_low=draw.choice([0.0, 5.0, 40.0]))


def short_lows(draw: Random) -> Case:
    """The enable goes low for about as long as a chip may need to notice it."""
    longest, first, low = draw.choice([5.0, 20.0, 60.0]), draw.uniform(10, 40), draw.uniform(120, 300)
    back = low + max(longest * draw.choice([0.5, 0.9, 1.1, 2.0, draw.uniform(0.3, 1.5)]), 3.0)
    slow = steps(draw, [draw.uniform(60, 450) for _ in range(draw.randint(0, 2))])
    return Case({A: slow, B: steps(draw, [beside(draw, draw.choice([low, back]))])},
                {A: draw.choice([WIDE, NARROW]), B: draw.choice([EXACT, NARROW]), "enable": draw.choice([NARROW, EXACT])},
                {18: rule(draw, (Copy, Once, Pulse, Beat)), 19: rule(draw, (Once, Beat, Copy, While, Count))},
                enable=steps(draw, [first, low, back], width=draw.choice([STEEP, STEEP, 1.0])), minimum_low=longest)


def unsettled_starts(draw: Random) -> Case:
    """An input lies between its levels when the chip starts, first or again: a divider, a slow edge or a filter holds it there."""
    start, band = draw.uniform(70, 140), draw.choice([WIDE, WIDE, NARROW])
    share, shape = draw.uniform(band[0] + 0.02, band[1] - 0.02), draw.choice(("divider", "slow edge", "filter"))
    if shape == "divider":
        ends = start + draw.uniform(10, 60)
        points, level = [(0.0, share * VDD), (ends, share * VDD)], draw.choice([0.0, VDD])
        points.append((ends + STEEP, level))
    elif shape == "slow edge":
        wide, up = draw.uniform(30, start / share), draw.random() < 0.5
        points = [(0.0, 0.0), (start - share * wide, 0.0), (start + (1 - share) * wide, VDD)]
        points, level = points if up else [(time, VDD - volts) for time, volts in points], VDD if up else 0.0
    else:
        slow = (start - 8.0) / -math.log(1 - share)
        points, level = [(0.0, 0.0), *((8.0 + slow * part / 6, VDD * (1 - math.exp(-part / 6))) for part in range(40))], VDD
    while points[-1][0] < 420:  # What the chip sees after that depends on what it found.
        begins, level = points[-1][0] + draw.uniform(10, 80), VDD - level
        points += [(begins, points[-1][1]), (begins + draw.choice([STEEP, STEEP, 20.0, 60.0, 100.0]), level)]
    starts = [start] if draw.random() < 0.6 else [draw.uniform(12, 25), start - draw.uniform(12, 30), start]
    other = steps(draw, [draw.uniform(60, 480) for _ in range(draw.randint(0, 2))])
    return Case({A: Given((*points, (points[-1][0] + HORIZON, level))), B: other}, {A: band, B: draw.choice([EXACT, NARROW]), "enable": EXACT},
                {18: rule(draw, (Count, Count, Copy, Toggle, While, First, Pulse, Inverse)), 19: rule(draw, (Copy, Toggle, Count, While, Once))},
                enable=steps(draw, starts, width=STEEP), minimum_low=draw.choice([0.0, 5.0]), solver_errs=0.0, finds=("0", "1", "01", "10"))


def last_moments(draw: Random) -> Case:
    """Inputs and answers that come right before or right after the end of the run."""
    moment, wide = HORIZON + draw.uniform(-30, 4), draw.choice([STEEP, 2.0, 10.0, 30.0])
    return Case({A: steps(draw, [draw.uniform(40, 300), moment], width=wide), B: steps(draw, [beside(draw, moment - 10)])},
                {A: draw.choice([WIDE, NARROW, EXACT]), B: draw.choice([NARROW, EXACT])},
                {18: rule(draw, (Copy, Copy, Pulse, Toggle, Inverse, While)), 19: rule(draw, (Copy, Pulse, Beat, Count))}, solver_errs=0.5)


def dented(draw: Random) -> Case:
    """A slow input turns around between its levels, by a few millivolts or by a lot. A chip may switch there, and back."""
    begin, wide, top = draw.uniform(40, 250), draw.choice([40.0, 80.0, 150.0]), VDD * draw.uniform(0.35, 0.65)
    depth = draw.choice([draw.uniform(0.002, 0.03), draw.uniform(0.03, 0.1), draw.uniform(0.1, 0.4)])
    turn, inside = begin + wide * top / VDD, (top - depth / 2) / VDD
    back = turn + draw.uniform(8, 40)
    net = Given(((0.0, 0.0), (begin, 0.0), (turn, top), (back, top - depth), (back + wide * (VDD - top + depth) / VDD, VDD), (HORIZON + 200, VDD)))
    return Case({A: net, B: steps(draw, [draw.uniform(40, 450)])}, {A: WIDE, B: EXACT},
                {18: rule(draw, (Count, Toggle, Pulse, Copy), A, A), 19: rule(draw, (Copy, Once, Pulse))},
                watched=(18,), solver_errs=0.0, also=({A: (inside, inside), B: EXACT},))


def unknown_pads(draw: Random) -> Case:
    """A pad that nobody can state for a while lifts an input a little, so that it switches a little earlier."""
    begin, wide, earlier = draw.uniform(20, 60), draw.choice([10.0, 40.0, 100.0]), a_little(draw)
    unknown = (Doubtful, {"a": A, "b": B, "latency": 1000.0, "time": draw.uniform(60, 200), "count": 1})
    other = steps(draw, [beside(draw, begin + wide / 2 + draw.choice([0.0, 30.0]))])
    return Case({A: Nudged(ramp(begin, wide), 19, VDD / wide * earlier), B: other},
                {A: draw.choice([EXACT, EXACT, NARROW]), B: draw.choice([EXACT, NARROW])},
                {18: rule(draw, (Copy, Copy, Pulse, While, First, Count)), 19: unknown}, watched=draw.choice([(18,), (18,), (18, 19)]))


def leftover_charge(draw: Random) -> Case:
    """An unknown pad charges a slow net that never reaches the input's level then, but reaches it earlier afterwards."""
    doubtful = (Doubtful, {"a": A, "b": B, "latency": draw.uniform(10, 150), "time": draw.uniform(5, 60), "count": 1})
    other = steps(draw, [draw.uniform(40, 450) for _ in range(draw.randint(0, 2))])
    return Case({A: other, B: Follows(19, draw.choice([0.005, 0.02, 0.06]))}, {A: NARROW, B: draw.choice([EXACT, EXACT, NARROW])},
                {18: rule(draw, (Copy, Pulse, While, First, Toggle), B, A), 19: doubtful}, watched=draw.choice([(18,), (18,), (18, 19)]))


def two_unknown_pads(draw: Random) -> Case:
    """Both outputs are unknown at times, and a check sees them directly."""
    def doubtful() -> tuple[type[Rule], dict]:
        return draw.choice([Doubtful, DoubtfulTwice]), {**options(draw), "latency": draw.uniform(5, 60), "time": draw.uniform(10, 90)}

    return Case({A: steps(draw, [draw.uniform(40, 450)]), B: Follows(18, draw.choice([0.0005, 0.002]))}, {A: NARROW, B: EXACT},
                {18: doubtful(), 19: doubtful()}, compares=draw.random() < 0.6)


def unknown_until_an_edge(draw: Random) -> Case:
    """One pad becomes known right when the other one changes."""
    moment = draw.uniform(10, 120)
    apart = draw.choice([0.0, 0.0, 0.001, -0.001, draw.uniform(-0.9, 0.9), draw.uniform(-3, 3)])
    doubtful = {"a": A, "b": B, "latency": draw.choice([moment, draw.uniform(5, 100)]), "time": moment + apart, "count": 1}
    return Case({A: steps(draw, [draw.uniform(40, 450)]), B: steps(draw, [])}, {A: NARROW, B: EXACT},
                {18: (draw.choice([Once, Beat]), {**doubtful, "time": moment}), 19: (draw.choice([Doubtful, DoubtfulTwice]), doubtful)},
                compares=draw.random() < 0.7, solver_errs=0.0)


FAMILIES = (pulses, slow_edges, slow_and_fast, coinciding, three_inputs, moved_pairs, met_in_the_middle, answered_in_between,
            nudged_before, feedback, late_feedback, power_and_enable, unsettled_starts, short_lows, last_moments, dented,
            unknown_pads, leftover_charge, two_unknown_pads, unknown_until_an_edge)


# The solver

class Errors(defaultdict):
    """One error for every kind of change, never more than this and often just as much."""

    def __init__(self, draw: Random, most: float):
        super().__init__(lambda: draw.choice([-most, most, draw.uniform(-most, most)]))


def as_solved(draw: Random, case: Case) -> Case:
    """The case as a valid solver shows it: one error for the odd rises of a net, one for its even falls, and so on.

    Its finer steps, as a rule, leave a smaller error.
    """
    finer = draw.choice([1.0, 1 / FINER, 1 / FINER])

    def moved(net: Given | Nudged, errors: Errors, share: float) -> Given | Nudged:
        if isinstance(net, Nudged):
            return replace(net, base=moved(net.base, errors, share))
        first, *edges, last = net.points
        found = [first]
        for number, ((begin, before), (end, after)) in enumerate(zip(edges[::2], edges[1::2], strict=True)):
            by = max(share * errors[after > before, number // 2 % 2], found[-1][0] + 0.01 - begin)
            found += [(begin + by, before), (end + by, after)]
        return Given((*found, (max(last[0], found[-1][0] + 1), last[1])))

    fixed = {name: (net, Errors(draw, 0.95 * TOLERANCE)) for name, net in case.outside.items() if isinstance(net, Given | Nudged)}
    return replace(case, coarse={name: moved(net, errors, 1.0) for name, (net, errors) in fixed.items()},
                   finer={name: moved(net, errors, finer) for name, (net, errors) in fixed.items()})


# Valid chips

def middle(case: Case) -> ValidChip:
    """The declared chip."""
    return ValidChip({name: ((low + high) / 2,) * 2 for name, (low, high) in case.bands.items()})


def extremes(case: Case, draw: Random) -> list[ValidChip]:
    """The declared chip and those whose every choice lies at an end of its range, as many of all combinations as fit."""
    ends = [[(low, low), (low, high), (high, high)] if low < high else [(low, high)] for low, high in case.bands.values()]
    corners = [dict(zip(case.bands, points, strict=True)) for points in product(*ends)]
    notices = [0.0, case.minimum_low] if case.minimum_low else [0.0]
    periods = sum({Doubtful: 1, DoubtfulTwice: 2}.get(kind, 0) for kind, _ in case.rules.values())
    unknown = ["".join(levels) or "0" for levels in product("01", repeat=periods)]

    def chips(points: list[dict]) -> list[ValidChip]:
        return [ValidChip(points, after, levels, draw.randrange(10**6), finds)
                for points, after, levels, finds in product(points, notices, unknown, case.finds)]

    first, others = chips([middle(case).points, *case.also]), chips(corners)
    draw.shuffle(others)
    return [*first, *others][:EXTREMES]


def between(case: Case, draw: Random) -> Iterator[ValidChip]:
    for _ in range(BETWEEN):
        points = {name: tuple(sorted((draw.uniform(*band), draw.uniform(*band)))) for name, band in case.bands.items()}
        yield ValidChip(points, draw.uniform(0, case.minimum_low), "".join(draw.choices("01", k=4)), draw.randrange(10**6))


# Checks

def drawn_check(draw: Random, case: Case, chips: list[Pads]) -> Check:
    """A limit close to what one of these chips does."""
    pads, source, both = draw.choice(chips), draw.choice(case.watched), []
    charged = [Highest(Charged(source, draw.uniform(3, 60)))]
    if len(case.watched) > 1 and (case.compares or draw.random() < 0.15):
        source, charged = Joined(*draw.sample(case.watched, 2), draw.choice(list(Joined.RULES))), []
        both = [Overlap(*case.watched), Differ(*case.watched)] * 2
    quantities = [FirstRise(source), FirstRise(source), LastFall(source), ShortestHigh(source), LongestHigh(source), ShortestPeriod(source),
                  HighAtEnd(source), Rises(source), *charged, *both]
    quantity = draw.choice([item for item in quantities if not case.only or isinstance(item, case.only)])
    found, side = quantity.of(pads, HORIZON), draw.choice([-1, 1])
    if isinstance(quantity, HighAtEnd):
        return Check(quantity, 0.5, at_most=True)
    if isinstance(quantity, Rises):
        return Check(quantity, max(found + side * 0.5, 0.5), at_most=True)
    if isinstance(quantity, Highest):
        return Check(quantity, max(found + side * draw.uniform(0.011, 0.3), 0.01), at_most=True)
    if math.isinf(found) or draw.random() < 0.08:
        return Check(quantity, HORIZON + draw.uniform(0.05, 3.0), at_most=True)
    away = draw.choice([draw.uniform(0.05, 0.9), draw.uniform(0.05, 0.9), draw.uniform(0.9, 3.0), draw.uniform(3.0, 30.0)])
    return Check(quantity, max(found + side * away, 0.05), at_most=True)


def dissenters(check: Check, chips: list[Pads]) -> int:
    """How many of these chips have another status than most of them."""
    return len(chips) - Counter(check.status(pads, HORIZON) for pads in chips).most_common(1)[0][1]


@cache
def drawn(family: Callable[[Random], Case], number: int) -> Case:
    """A case whose check, as a rule, has another status for a few valid chips or solvers. Such a case has no closed verdict."""
    draw = Random(f"{family.__name__}/{number}")
    case = family(draw)
    if draw.random() < case.solver_errs:
        case = as_solved(draw, case)
    at_first_sight = case.course(middle(case), case.coarse, case.misled).pads
    pads = [course.pads for chip in extremes(case, draw) if is_covered(course := case.course(chip))] or [at_first_sight]
    checks = [drawn_check(draw, case, pads) for _ in range(CANDIDATES)]
    solved = [misplaced(at_first_sight, Errors(draw, TOLERANCE - ROUNDING)) for _ in range(SOLVERS)]
    tempting = [*pads, at_first_sight] if draw.random() < 0.7 else [at_first_sight, *solved]

    def disagree(check: Check, pads: list[Pads]) -> bool:
        return len({check.surely(item, HORIZON, ROUNDING) for item in pads} - {None}) > 1

    disputed = sorted((check for check in checks if dissenters(check, tempting)), key=lambda check: dissenters(check, tempting))
    check = next((check for check in disputed if disagree(check, tempting)), checks[0]) if draw.random() < 0.8 else checks[0]
    if (check.status(at_first_sight, HORIZON) == "fail") == (draw.random() < 0.75):  # Mostly one that seems to pass.
        check = replace(check, at_most=False)
    return replace(case, check=check, chips_disagree=disagree(check, pads))


# The engine

def declaration(case: Case) -> dict:
    def thresholds(name: str) -> dict:
        low, high = case.bands[name]
        return {key: {"supply_fraction": share} for key, share in
                (("low", low), ("falling", (low + high) / 2), ("rising", (low + high) / 2), ("high", high))}

    pins = [{"gpio": int(name.removeprefix("gpio")), "pad": name, "input": thresholds(name)} for name in case.nets]
    pins += [{"gpio": gpio, "pad": f"out{gpio}", "output": {"high_ohm": 30.0, "low_ohm": 20.0}, "unknown": ACCEPTED} for gpio in case.rules]
    enable = {"enable": {"pad": "8", "minimum_low_s": case.minimum_low * US, "thresholds": thresholds("enable")}} if case.enable else {}
    return coupling(pins=pins, tolerance_s=TOLERANCE * US, shortest_pulse_s=2 * TOLERANCE * US, step_ratio=FINER, **enable,
                    budget={"rounds": case.rounds},
                    supply={"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6], "settle_s": 0.0, "below_range": ACCEPTED})


def answered(firmware: Program, inputs) -> list[PadChange]:
    """The firmware's answer to a whole history of what the chip saw, up to a tolerance after the end of the run."""
    pads, levels, on = [], {}, False
    firmware.stop()

    def run_to(end_ns: float) -> None:
        while on and (time := firmware.next_time()) * 1000 < end_ns:
            pads.extend(PadChange(round(time * 1000), gpio, level, "N") for gpio, level in firmware.advance(time))

    for event in inputs:
        run_to(event.at_ns)
        if event.channel in levels and levels[event.channel] == event.value:
            continue
        if event.channel.startswith("gpio"):
            levels[event.channel] = event.value
            if on:
                firmware.edge(event.at_ns / 1000, event.channel, event.value)
        elif event.channel == "enable" and bool(event.value) != on:
            on = bool(event.value)
            if on:
                firmware.boot(event.at_ns / 1000, levels)
            else:
                firmware.stop()
                pads += [PadChange(event.at_ns, gpio, "Z", "N") for gpio in firmware.rules]
    run_to((HORIZON + TOLERANCE) * 1000)
    return pads


def verdict(case: Case) -> dict:
    """What a user reads: the corner's record, with the status of the check."""
    def pads_of(drives) -> Pads:
        return {gpio: [(time / US, level) for time, level in states] for gpio, states in drives.items()}

    def shown(view: Nets) -> Callable[[dict], dict]:
        return lambda drives: {int(name.removeprefix("gpio")) if name.startswith("gpio") else name: [(time * US, level) for time, level in line]
                               for name, line in case.circuit(view)(pads_of(drives)).items()}

    def checks(drives) -> list[dict]:
        pads, check = pads_of(drives), {"id": "check"}
        if math.isfinite(margin := case.check.margin(pads, HORIZON)):
            check |= {"value": case.check.quantity.of(pads, HORIZON), "margin": margin}
        return [{**check, "status": case.check.status(pads, HORIZON)}]

    chip = declaration(case)
    setup = Setup(chip, ScriptedGuest(chip, lambda inputs: answered(Program(case.rules), inputs)), lambda variant: ExactCircuit(
        chip, HORIZON * US, shown(case.finer if variant.refined else case.coarse), variant, checks=checks))
    (corner,) = couple_corners({"nominal": setup}, HORIZON * US)["corners"]
    return corner


# The judge

@dataclass(frozen=True)
class Wrong:
    """A closed verdict says one thing of a check, and a valid chip does another.

    Either the circuit shows that by itself, or the solver has these errors in the times of the outputs. `at_switch_off` is
    true if it takes an answer right before the chip is switched off, which the guide says can be missing.
    """

    case: str
    check: Check
    said: str
    really: str
    by_us: float
    errors: dict | None
    chip: ValidChip
    at_switch_off: bool = False

    def __str__(self) -> str:
        errors = f", solver off by { {kind: round(error, 2) for kind, error in self.errors.items()} }" if self.errors else ""
        return f"{self.case}: said {self.said}, is {self.really} by {self.by_us} us: {self.check} for {self.chip}{errors}"


@dataclass
class Tally:
    """`wrong` has every passed check that one of the chips at the extremes does not pass, and `changed` those that did not
    pass but have another status for such a chip.

    The guide leaves two things open, so they are only counted: `between` has chips inside their ranges, of which the engine
    tries a sample, and `at_switch_off` has answers right before the chip is switched off. `agreeing` and `disagreeing` count
    the verdicts by what the chips do.
    """

    agreeing: Counter = field(default_factory=Counter)
    disagreeing: Counter = field(default_factory=Counter)
    wrong: list[Wrong] = field(default_factory=list)
    changed: list[Wrong] = field(default_factory=list)
    between: list[Wrong] = field(default_factory=list)
    at_switch_off: list[Wrong] = field(default_factory=list)
    unsaid: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        found = {"wrong": self.wrong, "changed": self.changed, "between": self.between, "at a switch-off": self.at_switch_off}
        counts = ", ".join(f"{len(items)} {name}" for name, items in found.items())
        lines = [f"chips disagree {dict(self.disagreeing)}, agree {dict(self.agreeing)}: {counts}, {len(self.unsaid)} unsaid"]
        lines += [f"  {name} {item}" for name, items in found.items() for item in sorted(items, key=lambda item: -item.by_us)[:12]]
        return "\n".join(lines)


def contradictions(name: str, case: Case, corner: dict, chips: Iterable[ValidChip], draw: Random) -> Iterator[Wrong]:
    """Every chip, and every valid solver that shows it, for which the check has another status than the verdict says."""
    check, said = case.check, corner["checks"][0]["status"]
    if said == "unknown":
        return
    known_to = corner["estimates"].get("known_to_s", TOLERANCE * US) / US
    judged: set[str] = set()

    def judge(chip: ValidChip, pads: Pads, errors: Errors | None = None) -> Iterator[Wrong]:
        if check.status(pads, HORIZON) != said and (really := check.surely(pads, HORIZON, ROUNDING)) not in (None, said):
            otherwise = check.surely(without_last_answers(pads, 2 * TOLERANCE), HORIZON, ROUNDING)
            yield Wrong(name, check, said, really, check.wrong_by(pads, HORIZON, said), errors, chip, at_switch_off=otherwise in (None, said))

    for chip in chips:
        true, shown = case.course(chip), case.course(chip, case.coarse)
        if str((true.pads, shown.pads)) in judged:
            continue
        judged.add(str((true.pads, shown.pads)))
        if is_covered(true) and is_valid_solution(shown.pads, true.pads, known_to):
            yield from judge(chip, true.pads)
        if is_covered(shown):
            for errors in (Errors(draw, known_to - ROUNDING) for _ in range(SOLVERS)):
                yield from judge(chip, misplaced(shown.pads, errors), errors)


def judge(tally: Tally, name: str, case: Case, corner: dict, draw: Random) -> None:
    """Hold one verdict against valid chips."""
    (tally.disagreeing if case.chips_disagree else tally.agreeing)[corner["status"]] += 1
    if corner["status"] != "closed":
        return
    chips = extremes(case, draw)
    if not corner["assumes"] and any(case.course(chip).below_range for chip in chips):
        tally.unsaid.append(name)
    if found := max(contradictions(name, case, corner, chips, draw), key=lambda item: (not item.at_switch_off, item.by_us), default=None):
        (tally.at_switch_off if found.at_switch_off else tally.wrong if found.said == "pass" else tally.changed).append(found)
    elif sampled := next(contradictions(name, case, corner, between(case, draw), draw), None):
        (tally.at_switch_off if sampled.at_switch_off else tally.between).append(sampled)


@pytest.mark.parametrize("family", FAMILIES, ids=lambda family: family.__name__)
def test_no_valid_chip_contradicts_a_verdict(family):
    tally = Tally()
    for number in range(CASES):
        case = drawn(family, number)
        judge(tally, f"{family.__name__}/{number}", case, verdict(case), Random(number))
    print(family.__name__, tally)
    assert not tally.wrong and not tally.changed, str(tally)
    assert not tally.unsaid


def test_two_chips_that_were_written_apart_do_the_same():
    """The chip of this judge against the one of the engine's author, wherever no event ties with another one."""
    compared = 0
    for family, number in product((slow_edges, slow_and_fast, three_inputs, feedback, power_and_enable, short_lows), range(4)):
        case = drawn(family, number)
        nets = {name: Follower(net.source, net.volts_per_us, net.rest, net.inverted) if isinstance(net, Follows) else list(net.points)
                for name, net in case.nets.items()}
        world = World(HORIZON, list(case.supply.points), list(case.enable.points) if case.enable else None, nets, case.bands, case.minimum_low)
        for chip in [middle(case), *between(case, Random(number))][:4]:
            every_point_counts = Declared(case.bands, tolerance=-1.0)
            mine = [live(case.circuit(), replace(chip, ties=ties), Program(case.rules), HORIZON, every_point_counts).pads for ties in (0, 1)]
            theirs = [Truth(world, Chip(chip.points, seed, chip.notices_low_after), Firmware(case.rules)).pads for seed in (0, 1)]
            if mine[0] == mine[1] and theirs[0] == theirs[1]:
                compared += 1
                for gpio, states in mine[0].items():
                    assert [level for _, level in states] == [level for _, level in theirs[0][gpio]]
                    assert [time for time, _ in states] == pytest.approx([time for time, _ in theirs[0][gpio]], abs=1e-5)
    assert compared > 80


def test_the_rule_for_margins_finds_every_check_that_a_valid_solver_turns():
    """The rule itself, without the engine: what it lets pass, none of many random valid solvers turns."""
    draw, most, turned, missed = Random(0), TOLERANCE - ROUNDING, 0, []
    for family, number in product(FAMILIES, range(CASES)):
        case = drawn(family, number)
        pads, check = case.course(middle(case), case.coarse).pads, case.check
        found = {check.surely(misplaced(pads, Errors(draw, most)), HORIZON, ROUNDING) for _ in range(4 * SOLVERS)}
        other = found - {None, check.status(pads, HORIZON)}
        turned += bool(other)
        if other and holds_for_every_solver(check, pads, HORIZON, most):
            missed.append(f"{family.__name__}/{number}")
    assert turned > len(FAMILIES) * CASES / 4
    assert not missed


# Wrong verdicts that this campaign has found, each small enough to work out by hand

OPTIONS = {"a": A, "b": A, "latency": 0.0, "time": 0.0, "count": 1}
LATE = ValidChip({A: (0.25, 0.75)})


def script(*changes: tuple[float, str]) -> type[Rule]:
    """A firmware that does the same in every run: pairs of a time after its start and a level."""
    return type("Script", (Rule,), {"start": lambda self, levels: list(changes)})


def test_a_pad_has_a_level_of_its_own_in_every_unknown_period():
    """GPIO18 is high from 3 to 100 us. GPIO19 is unknown from 20 to 60 and from 150 to 190 us, and else low.

    They differ for 97 us if GPIO19 is low both times, and for 57 + 40 = 97 us if it is high both times. If it is low first
    and high later, they differ for 97 + 40 = 137 us.
    """
    known, unknown = script((0.0, "1"), (97.0, "0")), script((0.0, "0"), (17.0, "X"), (57.0, "0"), (147.0, "X"), (187.0, "0"))
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, {18: (known, OPTIONS), 19: (unknown, OPTIONS)},
                check=Check(Differ(18, 19), 120.0, at_most=True))
    differ = [case.check.quantity.of(case.course(ValidChip({A: EXACT}, unknown=levels)).pads, HORIZON) for levels in ("00", "11", "01")]
    assert differ == pytest.approx([97.0, 97.0, 137.0])
    assert verdict(case)["status"] == "inconclusive"


def test_a_late_chip_may_miss_the_end_of_the_run():
    """The late chip answers at 465.3 + 30 + 5 = 500.3 us, after the end. The solver is 0.9 us early and shows 499.4 us."""
    case = Case({A: ramp(465.3, 40.0)}, {A: WIDE}, {18: (Copy, {**OPTIONS, "latency": 5.0})}, coarse={A: ramp(464.4, 40.0)},
                finer={A: ramp(465.3 - 0.9 / FINER, 40.0)}, check=Check(HighAtEnd(18), 0.5, at_most=False))
    assert case.check.status(case.course(middle(case)).pads, HORIZON) == "pass"
    assert case.check.status(case.course(LATE).pads, HORIZON) == "fail"
    assert verdict(case)["status"] == "inconclusive"


def test_small_moves_in_a_feedback_add_up():
    """The net needs 1.8 us to the level of the usual chip, and 2.7 us to that of the late one, after each of three edges."""
    case = Case({A: Follows(18, 1.65 / 1.8)}, {A: WIDE}, {18: (Inverse, {**OPTIONS, "latency": 150.0})},
                check=Check(LastFall(18), 460.0, at_most=True))
    assert LastFall(18).of(case.course(middle(case)).pads, HORIZON) == pytest.approx(3 + 3 * 151.8)
    assert LastFall(18).of(case.course(LATE).pads, HORIZON) == pytest.approx(3 + 3 * 152.7)
    assert verdict(case)["status"] == "inconclusive"


def two_inputs(true, shown, rules: dict, check: Check) -> Case:
    """Steep edges at these times on both inputs, as they are and as the solver shows them. Its finer steps leave a quarter."""
    def nets(all_edges) -> Nets:
        return {name: steps(Random(0), edges, width=STEEP) for name, edges in zip((A, B), all_edges, strict=True)}

    finer = [[time + (seen - time) / FINER for time, seen in zip(*edges, strict=True)] for edges in zip(true, shown, strict=True)]
    return Case(nets(true), {A: EXACT, B: EXACT}, rules, check=check, coarse=nets(shown), finer=nets(finer))


def seen_as(case: Case, view: Nets) -> float:
    return case.check.quantity.of(case.course(middle(case), view).pads, HORIZON)


COPIES = {18: (Copy, {**OPTIONS, "latency": 5.0}), 19: (Copy, {**OPTIONS, "a": B, "b": B, "latency": 5.0})}


def test_the_time_between_two_rises_has_a_margin():
    """GPIO18 rises 100 us apart. The first rise is shown 0.9 us late and the second one as early, so 98.2 us apart."""
    case = two_inputs(((100, 150, 200, 250), ()), ((100.9, 150, 199.1, 250), ()), COPIES, Check(ShortestPeriod(18), 99.7, at_most=True))
    assert [seen_as(case, view) for view in ({}, case.coarse, case.finer)] == pytest.approx([100.0, 98.2, 99.55], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def test_a_pulse_inside_another_has_a_margin_on_both_sides():
    """The outputs differ for 20 us before and 30 us after the inner pulse, and seem to for 18.2 and 28.2 us."""
    case = two_inputs(((100, 200), (120, 170)), ((100.9, 199.1), (119.1, 170.9)), COPIES, Check(Differ(18, 19), 49.5, at_most=True))
    assert [seen_as(case, view) for view in ({}, case.coarse, case.finer)] == pytest.approx([50.0, 46.4, 49.1], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def test_a_short_pulse_does_not_escape_by_vanishing():
    """GPIO18 is high between the two inputs, for 0.4 us, and seems to be for 0.9 us."""
    rules = {18: (While, {**OPTIONS, "b": B, "latency": 5.0})}
    case = two_inputs(((100.25,), (100.65,)), ((100.0,), (100.9,)), rules, Check(ShortestHigh(18), 0.5, at_most=False))
    assert [seen_as(case, view) for view in ({}, case.coarse, case.finer)] == pytest.approx([0.4, 0.9, 0.525], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


@pytest.mark.parametrize("changes", [((0.0, "0"), (100.0, "X"), (150.0, "0")), ((0.0, "X"), (50.0, "0"))], ids=["later", "from the start"])
def test_a_pulse_that_nobody_can_state_has_a_margin(changes):
    """If the unknown pad is high, that is a pulse of 50 us. Its two edges are known to 1 us each, and 50.5 us are allowed."""
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, {18: (script(*changes), OPTIONS)}, check=Check(LongestHigh(18), 50.5, at_most=True))
    assert case.check.quantity.of(case.course(ValidChip({A: EXACT}, unknown="1")).pads, HORIZON) == pytest.approx(50.0)
    assert verdict(case)["status"] == "inconclusive"


def test_an_unknown_pad_and_the_solver_add_up():
    """GPIO19 is unknown for 200 us. If it is high, GPIO34 rises at 149.4 instead of 150 us, and GPIO18 20 us later.

    GPIO18 is high for 330.6 us then, up to the end. Its rise is known to 1 us, so 331.3 us are not enough.
    """
    unknown = (script((0.0, "X"), (200.0, "0")), OPTIONS)
    case = Case({A: Nudged(ramp(100.0, 100.0), 19, 0.006 * VDD)}, {A: EXACT}, {18: (Copy, {**OPTIONS, "latency": 20.0}), 19: unknown},
                check=Check(LongestHigh(18), 331.3, at_most=True))
    high = [case.check.quantity.of(case.course(ValidChip({A: EXACT}, unknown=level)).pads, HORIZON) for level in "01"]
    assert high == pytest.approx([330.0, 330.6], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def test_an_effect_that_has_only_one_side_counts():
    """GPIO19 is unknown until GPIO18 rises at 43 us, and high from 83 us on. Both are high together for 417 us.

    If GPIO19 was high before, 1 us at each of the three edges makes up to 3 us more. Moved later, GPIO18 changes nothing.
    """
    unknown = script((0.0, "X"), (40.0, "0"), (80.0, "1"))
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, {18: (script((0.0, "0"), (40.0, "1")), OPTIONS), 19: (unknown, OPTIONS)},
                check=Check(Overlap(18, 19), 419.5, at_most=True))
    pads = case.course(ValidChip({A: EXACT}, unknown="1")).pads
    assert case.check.quantity.of(pads, HORIZON) == pytest.approx(417.0)
    worst = misplaced(pads, defaultdict(float, {(18, 1, 1): -1.0, (19, -1, 1): 1.0, (19, 1, 0): -1.0}))
    assert case.check.quantity.of(worst, HORIZON) == pytest.approx(420.0)
    assert verdict(case)["status"] == "inconclusive"


def test_a_chip_can_find_either_level_at_its_start():
    """The chip starts at 100 us with GPIO34 at 40 %. The net goes up at 150, down at 200 and slowly up again from 300 to 400 us.

    GPIO18 follows the first rise that the chip sees, by 5 us. If the chip found a low level, that is the first one. If it
    found a high one, that is the slow one, at 325 us if it rises at 25 %, and at 375 us if it rises at 75 %. A chip that falls
    at 25 % and rises at 75 % can find either level at 40 %.
    """
    points = ((0.0, 0.4), (150.0, 0.4), (150.1, 1.0), (200.0, 1.0), (200.1, 0.0), (300.0, 0.0), (400.0, 1.0), (HORIZON + 200, 1.0))
    case = Case({A: Given(tuple((time, share * VDD) for time, share in points))}, {A: WIDE, "enable": EXACT},
                {18: (Count, {**OPTIONS, "latency": 5.0})}, enable=steps(Random(0), [100.0], width=STEEP),
                check=Check(FirstRise(18), 350.0, at_most=True))
    chips = [ValidChip({A: (0.25, rises), "enable": EXACT}, finds=finds) for rises, finds in ((0.25, "0"), (0.75, "0"), (0.75, "1"))]
    assert [case.check.quantity.of(case.course(chip).pads, HORIZON) for chip in chips] == pytest.approx([330.0, 155.1, 380.0], abs=0.1)
    assert verdict(case)["status"] == "inconclusive"


def test_two_outputs_can_meet_halfway():
    """GPIO18 rises at 100 us and GPIO19 at 101.5 us, so GPIO19 is never high alone. It is if one is late and the other early."""
    rules = {18: (script((0.0, "0"), (97.0, "1")), OPTIONS), 19: (script((0.0, "0"), (98.5, "1")), OPTIONS)}
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, rules, check=Check(Rises(Joined(19, 18, "and not")), 0.5, at_most=True))
    pads = case.course(middle(case)).pads
    met = misplaced(pads, defaultdict(float, {(18, 1, 1): 1.0, (19, 1, 1): -1.0}))
    assert [case.check.status(item, HORIZON) for item in (pads, met)] == ["pass", "fail"]
    assert verdict(case)["status"] == "inconclusive"


# The real solver

def on_a_bench(draw: Random) -> tuple[Case, dict]:
    """A pad charges a capacitor and a source of its own rises, both close to the end of the run: a case, and its design."""
    begin, time_constant, farad = HORIZON - draw.uniform(-1, 4), draw.choice([0.3, 5.0, 40.0]), 1e-9
    late = Given(((0.0, 0.0), (begin, 0.0), (begin + draw.choice([0.5, 2.0, 10.0]), VDD), (HORIZON + 20, VDD)))
    sense = Charged(18, time_constant)
    after = HORIZON - Program.BOOT - draw.choice([draw.uniform(0.1, 2.0), draw.uniform(2, 60)])
    case = Case({A: sense}, {A: EXACT}, {18: (Once, {**OPTIONS, "time": after})})

    name, net = draw.choice([("late", late), ("late", late), ("sense", sense)])
    kind, metric = draw.choice([(Highest, "max"), (AtEnd, "last")])
    pads = case.course(middle(case)).pads
    limit = draw.choice([(kind(net).of(pads, HORIZON) + kind(net).of(pads, HORIZON + TOLERANCE)) / 2, draw.uniform(0.1, 3.2)])
    case = replace(case, check=Check(kind(net), limit, at_most=draw.random() < 0.3))

    design = rc_design(f"{time_constant * US / farad - 30:.0f}", "1nF", duration_s=HORIZON * US, step_s=US, sources=[
        {"id": "supply", "net": "3V3", "kind": "dc", "value": VDD},
        {"id": "late", "net": "LATE", "kind": "pwl", "value": 0.0, "points": [[time * US, level] for time, level in late.points]},
    ], probes=[{"id": "sense", "kind": "voltage", "net": "SENSE"}, {"id": "late", "kind": "voltage", "net": "LATE"}], assertions=[
        {"id": "check", "requirement": "r", "probe": name, "metric": metric, "maximum" if case.check.at_most else "minimum": limit}])
    design["components"].append({"ref": "R2", "value": "10k", "pins": {"1": "LATE", "2": "GND"}})
    spec = design["simulation_spec"]
    spec["bindings"]["R2"] = spec["bindings"]["R1"]
    spec["requirements"] = {"r": "The net has, or has not, this voltage during the run"}
    return case, design


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_nothing_after_the_end_of_the_run_reaches_a_check():
    tally = Tally()
    for number in range(max(CASES // 4, 3)):
        case, design = on_a_bench(Random(f"bench/{number}"))
        pads = {"gpio18": "30", "gpio34": "9"}
        chip = declaration(case)
        for pin in chip["pins"]:
            pin["pad"] = pads[f"gpio{pin['gpio']}"]
        design["simulation_spec"]["couplings"] = [chip]
        guest = ScriptedGuest(chip, lambda inputs, case=case: answered(Program(case.rules), inputs))
        (corner,) = couple(design, guest)["corners"]
        judge(tally, f"bench/{number}", case, corner, Random(number))
    print("bench", tally)
    assert not tally.wrong and not tally.changed, str(tally)
