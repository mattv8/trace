"""Can a user trust the word `pass`? Random circuits, firmware and checks, held against exact valid chips.

Every case draws a circuit, a firmware and one check whose limit lies close to the times that occur. The engine gives its
verdict on the circuit as a solver with a small error shows it. Then valid chips live through the true circuit, one by one
and exactly. A closed verdict is wrong if the check has another status for one of them.

Each input of a valid chip switches somewhere in its guaranteed range, separately for each direction and always at the same
point. The chip takes its own time to notice a low enable, and in every period in which nobody can state a pad, that pad has
a level of its own. A valid solver shows every change of an output off by what finer steps show for this change, and by up to
the tolerance on top. This rest depends on the output, on the direction, and on whether it is an odd or an even change.

An inconclusive result is never wrong. The campaign counts those, too, because an engine that never decides is of no use.
Set TRACE_VERDICT_CASES for more cases of each family than the default.
"""

import math
import os
import shutil
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cache, partial
from itertools import pairwise, product
from random import Random

import pytest
from coupling_checks import (
    LEAST_V,
    OFF_V,
    ON_V,
    STEEP,
    VDD,
    AtEnd,
    Charged,
    Check,
    Circuit,
    Course,
    Declared,
    Differ,
    Entry,
    FirstRise,
    Follows,
    Given,
    HighAtEnd,
    Highest,
    Joined,
    Kind,
    LastFall,
    LongestHigh,
    Nudged,
    OfThree,
    Overlap,
    Pads,
    Program,
    Quantity,
    Rises,
    ShortestHigh,
    ShortestPeriod,
    TimeHigh,
    ValidChip,
    VoltsAt,
    Wavering,
    compared,
    corrected,
    highs,
    holds_for_every_solver,
    is_valid_solution,
    live,
    misplaced,
    reach,
    shifts,
    steady_for,
    without_last_answers,
    worst_errors,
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

CASES = int(os.environ.get("TRACE_VERDICT_CASES", "4"))
US, TOLERANCE, HORIZON, FINER = 1e-6, 1.0, 500.0, 4.0
MOST_KNOWN = 5.0  # A verdict needs times that are known better than this: four tolerances, or a hundredth of the run if that is more.
AFTER = 2 * MOST_KNOWN  # The loop, the firmware and valid chips go on after the end. What they do then may truly come before it.
EXTREMES, BETWEEN, CANDIDATES, SOLVERS, CIRCUITS = 30, 8, 40, 24, 6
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


class Pulls(Rule):
    """An open or weak output: one state while input a is low and another one while it is high, as a rule one of them a pull."""

    PAIRS = ("Z1", "0U", "U0", "DU", "UD", "1D", "D1", "ZU", "DZ")

    def start(self, levels):
        self.pair = self.PAIRS[self.count]
        return [(0.0, self.pair[levels[self.a]])]

    def edge(self, channel, value, levels):
        return [(self.latency, self.pair[value])] if channel == self.a else []


class PullsLater(Rule):
    """The same two states, but the second one comes a fixed time after the start."""

    def start(self, levels):
        first, second = Pulls.PAIRS[self.count]
        return [(0.0, first), (self.time, second)]


class PartlyKnown(Rule):
    """Two periods in which the record leaves two states open, for example released or high. It can change in the middle."""

    RECORDS = (("Z", "Z1", "Z1"), ("U", "Z0U", "Z0U"), ("D", "Z1D", "Z1D"), ("0", "Z1", "X"), ("Z", "X", "Z1"), ("0", "Z0", "Z1"))

    def start(self, levels):
        known, first, second = self.RECORDS[self.count % len(self.RECORDS)]
        middle = second if self.count >= len(self.RECORDS) else first
        again = 2 * self.time + self.latency
        return [(0.0, known), (self.latency, first), (self.latency + self.time / 2, middle), (self.latency + self.time, known),
                (again, second), (again + self.time, known)]


class Polls(Rule):
    """Looks at input a once, and answers at a fixed time. The answer takes a few nanoseconds longer if the input was low."""

    def start(self, levels):
        return [(0.0, "0"), (self.time, "look")]

    def timer(self, tag, levels):
        return [(self.latency + (0.0 if levels[self.a] else self.count), "1")]


class BootsApart(Rule):
    """High some time after the start, but only if that came before a certain time, or only if it came after it.

    The boot of an emulated chip can go another way if it starts a few nanoseconds earlier.
    """

    began = 0.0

    def start(self, levels):
        changes = (self.began < self.time) == (self.count == 1)
        return [(0.0, "0"), *([(self.latency, "1")] if changes else [])]


def script(*changes: tuple[float, str]) -> type[Rule]:
    """A firmware that does the same in every run: pairs of a time after its start and a level."""
    return type("Script", (Rule,), {"start": lambda self, levels: list(changes)})


# One case

@dataclass(frozen=True)
class Case:
    """A circuit, a firmware and a check.

    The check asks for a quantity of a watched output, one of these in `only` if there are any, or for one of both outputs
    if it `compares` them. A solver shows the nets in `coarse` a little off, and those in `finer` once its steps are shorter.
    `misled` has nets as a loop sees them that stops too early. `also` has switching points inside a range that the guide
    speaks of, and `finds` what chips can find at their starts where an input lies between its two points. `node` is a net to
    measure volts at. In this share of the cases, `on_the_edge`, the limit has room for the error of one chip but not of all.
    The solver's voltages can be off by `error_v`, and a voltage that a check asks for by `value_off`, of which finer steps show
    their share. If nothing in a case is close to anything else, it is `clear` and has to get a closed verdict. A check can be
    `timed`: it says itself which errors of the times it stands, by the largest one or by all the lengths that it compares.
    The engine then does not solve the circuit again with other times. `worst` has errors of a valid solver that turn the check.
    The two switching points of the declared chip lie apart by `hysteresis`, a share of the range between the guaranteed levels.
    The finer solver's own loop can waver in the nets of `wavers`, or else the nominal one, and end while its firmware was told
    something else.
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
    node: Charged | None = None
    on_the_edge: float = 0.2
    rounds: int = 256
    solver_errs: float = 0.3
    error_v: float = 0.0
    hysteresis: float = 0.0
    value_off: float = 0.0
    clear: bool = False
    finds: tuple[str, ...] = ("",)
    also: tuple[dict[str, tuple[float, float]], ...] = ()
    misled: Nets = field(default_factory=dict)
    coarse: Nets = field(default_factory=dict)
    finer: Nets = field(default_factory=dict)
    wavers: Nets = field(default_factory=dict)
    finer_wavers: bool = True
    check: Check | None = None
    timed: str = ""
    worst: dict[Kind, float] | None = None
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

    def course(self, chip: ValidChip, *views: Nets, errors: Mapping[Kind, float] | None = None) -> Course:
        """What the chip does. With errors, the circuit takes every change of an output that much later."""
        nets = self.circuit(*views)
        circuit = (lambda pads: nets(misplaced(pads, errors))) if errors else nets
        return live(circuit, chip, Program(self.rules), HORIZON + AFTER, Declared(TOLERANCE))


def shown_errors(case: Case, unknown: str = "0") -> dict[Entry, float]:
    """How far the changes of the usual chip are off, as far as finer steps show it. With n times as many, one nth is left.

    With other levels on its unknown pads it has other changes, so these have to be the same in what is compared.
    """
    if not case.coarse:
        return {}
    chip = replace(middle(case), unknown=unknown)
    coarse, finer = (case.course(chip, view).pads for view in (case.coarse, case.finer))
    return {entry: by * FINER / (FINER - 1) for entry, by in shifts(coarse, finer).items()}


def is_covered(course: Course, error: float = TOLERANCE) -> bool:
    """Whether the guide speaks of such a chip: no pulse too short to matter, and no firmware that a narrow range of times decides."""
    return course.shortest_pulse >= 2 * TOLERANCE and min(course.closest_look, course.closest_race) > 2 * error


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


def close_outcomes(draw: Random) -> Case:
    """Where an input switches hardly moves the answer: by less than a tenth of the tolerance."""
    begin, wide, share = draw.uniform(40, 150), draw.choice([20.0, 40.0, 80.0]), draw.choice([0.35, 0.42, 0.58, 0.65])
    poll = {"a": A, "b": A, "latency": draw.uniform(30, 120), "time": begin + wide * share - Program.BOOT, "count": draw.uniform(0.05, 0.4)}
    return Case({A: ramp(begin, wide), B: steps(draw, [draw.uniform(40, 450)])}, {A: WIDE, B: EXACT},
                {18: (Polls, poll), 19: rule(draw, (Copy, Once, Pulse), B, B)}, watched=(18,), on_the_edge=1.0, solver_errs=0.0)


def quick_edges(draw: Random) -> Case:
    """Inputs that need less than the tolerance between their levels. A chip can still see them early or late, also in a feedback."""
    quick = steps(draw, [draw.uniform(40, 300), draw.uniform(320, 470)][:draw.randint(1, 2)], width=draw.uniform(0.4, 1.9))
    other = draw.choice([Follows(18, 0.5 * VDD / draw.uniform(0.2, 0.95)), Follows(19, 0.5 * VDD / draw.uniform(0.2, 0.95)), steps(draw, [draw.uniform(40, 470)], width=1.5)])
    return Case({A: quick, B: other}, {A: WIDE, B: WIDE}, {18: rule(draw, (Copy, Copy, Pulse, While, Inverse, Toggle)), 19: rule(draw, (Copy, Pulse, Inverse, Count))},
                on_the_edge=0.9, solver_errs=0.0)


def pulled_outputs(draw: Random) -> Case:
    """An output that only pulls its net, or lets go of it, and a check on the net."""
    weak = {**options(draw, B, B), "count": draw.randrange(len(Pulls.PAIRS))}
    slow = Charged(18, draw.choice([0.3, 2.0]), draw.choice([3.0, 10.0, 40.0]))
    return Case({A: slow, B: steps(draw, [draw.uniform(40, 450) for _ in range(draw.randint(1, 3))])}, {A: draw.choice([EXACT, NARROW]), B: EXACT},
                {18: (draw.choice([Pulls, Pulls, PullsLater]), weak), 19: rule(draw, (Copy, Once, Count), A, B)},
                node=slow, on_the_edge=0.5, solver_errs=0.2)


def partly_known_pads(draw: Random) -> Case:
    """The record of a pad leaves two states open in two periods, and a check compares them with each other."""
    long, between = draw.uniform(15, 80), draw.uniform(5, 60)
    partly = {"a": A, "b": A, "latency": between, "time": long, "count": draw.randrange(2 * len(PartlyKnown.RECORDS))}
    again = Program.BOOT + 2 * long + between
    other = script((0.0, "1"), (between + long + draw.uniform(-3, between + long), "0")) if draw.random() < 0.6 else Once
    once = {**options(draw), "time": draw.choice([again, draw.uniform(8, 200)])}
    return Case({A: steps(draw, [draw.uniform(40, 450)]), B: Follows(18, draw.choice([0.002, 0.05]))}, {A: NARROW, B: EXACT},
                {18: (PartlyKnown, partly), 19: (other, once)}, compares=draw.random() < 0.8, solver_errs=0.0)


@dataclass(frozen=True)
class Chain:
    """GPIO34 moves GPIO18, and that moves GPIO35 a microsecond later. A solver shows both inputs a little off, and that adds up.

    Both need `wide` and `rise` from rail to rail. `off` has the two errors, and `seen` is the share of them that is left with
    finer steps. Quick edges have a wide range between their levels, so that valid chips see them earlier or later.
    """

    moment: float
    wide: float
    latency: float
    rise: float
    off: tuple[float, float]
    seen: float
    quick: bool

    @classmethod
    def drawn(cls, draw: Random) -> "Chain":
        quick, both, way = draw.random() < 0.5, draw.random() < 0.6, draw.choice([1, 1, 1, -1])
        wide, rise = (draw.uniform(1.2, 1.9), draw.uniform(1.2, 1.9)) if quick else (STEEP, draw.choice([0.5, 4.0, 40.0]))
        off = way * draw.uniform(0.5, 0.95), way * draw.uniform(0.5, 0.95) * both
        return cls(draw.uniform(40, 250), wide, draw.choice([1.0, 5.0, 20.0]), rise, off, 0.2 if both else 1.0, quick)

    @property
    def bands(self) -> dict[str, tuple[float, float]]:
        return dict.fromkeys((A, B), WIDE if self.quick else EXACT)

    @property
    def copies(self) -> tuple[type[Rule], dict]:
        return Copy, {"a": A, "b": A, "latency": self.latency, "time": 0.0, "count": 1}

    @property
    def arrives(self) -> float:
        """When the usual chip sees GPIO35 rise, as the solver shows it."""
        return self.moment + self.latency + 1.0 + self.rise / 2 + sum(self.off)

    def nets(self, share: float) -> Nets:
        """With this share of the errors: none are the true nets."""
        begin = self.moment - self.wide / 2 + share * self.off[0]
        return {A: ramp(begin, self.wide), B: Follows(18, VDD / self.rise, late=1.0 + share * self.off[1])}


def chained_errors(draw: Random) -> Case:
    """A third input changes close to the end of a chain. The errors decide which of the two comes first."""
    chain = Chain.drawn(draw)
    way = math.copysign(1.0, sum(chain.off))
    against = -way * draw.uniform(0.3, 0.95)
    apart = draw.uniform(0.7, 1.3) * abs(sum(chain.off) - against) + draw.uniform(0, 0.9) * chain.quick
    meets = chain.arrives - way * apart

    def nets(share: float) -> Nets:
        return {**chain.nets(share), C: ramp(meets + (share - 1) * against, STEEP)}

    return Case(nets(0), {**chain.bands, C: EXACT}, {18: chain.copies, 19: rule(draw, (First, First, While, Apart, Count, Toggle), B, C)},
                watched=(19,), solver_errs=0.0, coarse=nets(1), finer=nets(chain.seen))


def late_answers(draw: Random) -> Case:
    """The answer to the end of a chain comes right after the end of the run, or right before it."""
    chain = Chain.drawn(draw)
    answer = {"a": B, "b": B, "latency": HORIZON + draw.uniform(-1.0, 4.0) - chain.arrives, "time": 0.0, "count": 1}
    return Case(chain.nets(0), chain.bands, {18: chain.copies, 19: (draw.choice([Copy, Count]), answer)}, watched=(19,), solver_errs=0.0,
                coarse=chain.nets(1), finer=chain.nets(chain.seen))


def opposite_errors(draw: Random) -> Case:
    """Two outputs change close together, one of them at the end of a chain. Their errors differ, and a check compares the two."""
    chain, latency = Chain.drawn(draw), draw.choice([0.2, 5.0])
    way, against = math.copysign(1.0, sum(chain.off)), draw.choice([-1, -1, 1]) * draw.uniform(0.3, 0.95)
    begins = chain.moment - draw.uniform(10, 30)
    answers = chain.arrives + latency - way * draw.uniform(0.0, 1.0 + abs(sum(chain.off) - way * against)) - begins

    def nets(share: float) -> Nets:
        return {**chain.nets(share), C: ramp(begins + (share - 1) * way * against, STEEP)}

    return Case(nets(0), {**chain.bands, C: EXACT},
                {18: chain.copies, 19: (Copy, {"a": B, "b": B, "latency": latency, "time": 0.0, "count": 1}),
                 21: (draw.choice([Copy, Inverse]), {"a": C, "b": C, "latency": answers, "time": 0.0, "count": 1})},
                watched=(19, 21), compares=True, on_the_edge=1.0, solver_errs=0.0, coarse=nets(1), finer=nets(chain.seen))


def not_there_yet(draw: Random) -> Case:
    """A check asks for the voltage of a net at a fixed time, and the change that moves it seems to come right after that."""
    chain = Chain.drawn(draw)
    answer = {"a": B, "b": B, "latency": draw.choice([0.2, 5.0]), "time": draw.uniform(8, 70), "count": 1}
    return Case(chain.nets(0), chain.bands, {18: chain.copies, 19: (draw.choice([Copy, Copy, Inverse, Pulse]), answer)}, watched=(19,),
                node=Charged(19, draw.choice([0.3, 2.0])), on_the_edge=1.0, solver_errs=0.0, coarse=chain.nets(1), finer=chain.nets(chain.seen))


def values_off(draw: Random) -> Case:
    """Finer steps show that a voltage is off by itself, and that the change that moves it comes earlier or later, too."""
    return replace(not_there_yet(draw), node=Charged(19, draw.choice([2.0, 10.0, 40.0])), only=(VoltsAt, AtEnd, Highest),
                   value_off=draw.choice([-1, 1]) * draw.uniform(0.02, 0.4))


def errors_add_up(draw: Random) -> Case:
    """An output that answers itself comes later and later, and another one changes at a fixed time, close to a late change of it."""
    off, times = {}, []
    while abs(off.get((18, len(times) - 1), MOST_KNOWN)) > 0.9 * MOST_KNOWN:
        itself = Inverse, {"a": A, "b": A, "latency": draw.uniform(10, 40), "time": 0.0, "count": 1}
        turns, late = Follows(18, draw.uniform(0.3, 2.0)), draw.uniform(0.05, 0.4)
        case = Case({A: turns, B: steps(draw, [])}, {A: draw.choice([EXACT, NARROW]), B: EXACT}, {18: itself}, coarse={A: replace(turns, late=late)},
                    finer={A: replace(turns, late=late / FINER)}, compares=True, on_the_edge=1.0, solver_errs=0.0)
        times, off = [time for time, _ in case.course(middle(case), case.coarse).pads[18]], shown_errors(case)
    number = draw.randrange(3, len(times))
    moment = times[number] + off[18, number] * draw.uniform(-0.2, 1.2)
    fixed = script((0.0, first := draw.choice("01")), (max(moment - Program.BOOT, 1.0), "10"[int(first)]))
    return replace(case, rules={18: itself, 19: (fixed, {"a": B, "b": B, "latency": 0.0, "time": 0.0, "count": 1})})


def near_levels(draw: Random) -> Case:
    """The pulse of an output takes a net to about a level of an input, and some nets stay there. The solver is off at its ends."""
    band, long, begin = draw.choice([EXACT, EXACT, NARROW, WIDE]), draw.uniform(8, 60), draw.uniform(40, 250)
    way, left = draw.choice([-1, 1]), draw.choice([0.2, 1.0, 1.0, 1.0])
    first, last = way * draw.uniform(0.3, 0.95), -way * draw.uniform(0.3, 0.95)
    share = band[draw.random() < 0.2]  # Of the way to the other rail.
    needed = long - draw.uniform(-0.5, 1.5) * (first - last)  # Long enough in truth, but not as shown, or the other way round.
    charged, rate = Charged(18, -needed / math.log(1 - share)), share * VDD / needed
    net, drives = draw.choice([(Follows(18, rate), Copy), (Follows(18, rate, VDD, inverted=True), Copy), (charged, Copy), (charged, Pulls), (charged, Pulls)])

    def nets(errors: float) -> Nets:
        return {A: steps(draw, [begin + errors * first, begin + long + errors * last], width=STEEP), B: net}

    copies = drives, {"a": A, "b": A, "latency": draw.choice([0.2, 5.0, 20.0]), "time": 0.0, "count": 0}
    return Case(nets(0), {A: EXACT, B: band}, {18: copies, 19: rule(draw, (Count, Copy, While, Toggle, Pulse), B, A)}, watched=(19,),
                solver_errs=0.0, coarse=nets(1), finer=nets(left))


def resting_beside_a_level(draw: Random) -> Case:
    """An input, the enable or the supply rests a few millivolts beside a level. The solver can be off by as much."""
    error_v, name, band = 0.0033, draw.choice([A, A, "enable", "supply"]), draw.choice([EXACT, NARROW, WIDE])
    start = VDD if name == "supply" else draw.choice([0.0, VDD])
    level = draw.choice([OFF_V, LEAST_V]) if name == "supply" else VDD * band[(start > 0) == (draw.random() < 0.8)]
    before = 1 if start > 0 else -1  # The side from which the net comes.
    shown = level + before * draw.uniform(-0.5, 1.5) * error_v
    true = shown + draw.choice([-before, -before, before]) * draw.uniform(0.3, 0.95) * error_v
    begins, ends, wide = draw.uniform(60, 200), draw.uniform(260, 420), draw.choice([STEEP, 5.0, 30.0])
    after = VDD if name != A else draw.choice([0.0, VDD])

    def net(volts: float) -> Given:
        return Given(((0.0, start), (begins, start), (begins + wide, volts), (ends, volts), (ends + wide, after), (HORIZON + 200, after)))

    case = Case({A: steps(draw, [draw.uniform(40, 450)]), B: steps(draw, [draw.uniform(40, 450)])}, {A: band, B: EXACT},
                {18: rule(draw, (Count, Copy, Inverse, Toggle, Beat), A, A), 19: rule(draw, (Copy, Once, Count), B, A)}, solver_errs=0.0,
                error_v=error_v, coarse={name: net(shown)}, finer={name: net(shown)})
    if name == A:
        return replace(case, nets={**case.nets, A: net(true)})
    case = replace(case, bands={**case.bands, A: EXACT, "enable": band}, enable=STEADY)
    return replace(case, **{name: net(true)})


def beside_a_level_from_the_start(draw: Random) -> Case:
    """The supply, the enable or an input lies closer to a level than the solver can tell from time zero on, often for the whole run."""
    error_v, name, band = 0.0033, draw.choice([A, "enable", "supply", "supply"]), draw.choice([EXACT, NARROW, WIDE])
    level = draw.choice([ON_V, LEAST_V]) if name == "supply" else VDD * draw.choice(band)
    side = draw.choice([-1, 1])
    shown, true = level + side * draw.uniform(0.05, 0.6) * error_v, level - side * draw.uniform(0.05, 0.35) * error_v
    leaves, wide = draw.uniform(150, 400), draw.choice([STEEP, 5.0, 30.0])
    stays, after = draw.random() < 0.6, VDD if name != A else draw.choice([0.0, VDD])

    def net(volts: float) -> Given:
        moves = () if stays else ((leaves, volts), (leaves + wide, after))
        return Given(((0.0, volts), *moves, (HORIZON + 200, volts if stays else after)))

    case = Case({A: steps(draw, [draw.uniform(40, 450)]), B: steps(draw, [draw.uniform(40, 450)])}, {A: band, B: EXACT},
                {18: rule(draw, (Copy, Inverse, Count, Beat), A, A), 19: rule(draw, (Once, Beat, Copy), B, A)}, solver_errs=0.0,
                error_v=error_v, coarse={name: net(shown)}, finer={name: net(shown)})
    if name == A:
        return replace(case, nets={**case.nets, A: net(true)})
    case = replace(case, bands={**case.bands, A: EXACT, "enable": band}, enable=STEADY)
    return replace(case, **{name: net(true)})


def in_one_loop_only(draw: Random) -> Case:
    """An output changes in only one of the two loops, because the chip starts a little earlier there and its boot goes another way.

    It changes right after the moment at which the check looks, in the middle of the run or at its end. Truly it can be before.
    """
    only_finer, starts, off = draw.random() < 0.7, draw.uniform(12, 60), draw.choice([-1, 1]) * draw.uniform(0.4, 0.95)
    looks = draw.choice([HORIZON, HORIZON, draw.uniform(200, 450)])
    parts = Program.BOOT + starts + off * draw.uniform(0.35, 0.9)  # The two loops, and the truth beside the finer one, lie on both sides.
    has_it = 0.2 if only_finer else 1.0  # The share of the error in the loop with the change.
    boots = {"a": A, "b": A, "time": parts, "latency": looks + draw.uniform(0.05, 0.8) - (Program.BOOT + starts + has_it * off),
             "count": int((off > 0) == only_finer)}

    def view(share: float) -> Nets:
        return {"enable": ramp(starts + share * off, STEEP)}

    check = Check(HighAtEnd(19), 0.5, at_most=True) if looks == HORIZON else Check(VoltsAt(Charged(19, 0.3), looks), 0.3, at_most=True)
    return Case({A: steps(draw, [draw.uniform(80, 450)])}, {A: EXACT, "enable": EXACT}, {18: rule(draw, (Copy, Pulse, Toggle), A, A), 19: (BootsApart, boots)},
                enable=view(0)["enable"], solver_errs=0.0, coarse=view(1), finer=view(0.2), check=check,
                worst={(19, 1, 1): -(TOLERANCE - ROUNDING)})


def wavering_loops(draw: Random) -> Case:
    """A solver shows an edge at one of two times, and its loop ends with a firmware that was told the other one.

    The limit lies just inside of what a valid solver can make of the time that it shows. So no such case may have a closed
    verdict, whichever of the two the engine goes by.
    """
    while True:
        rises, off, apart = draw.uniform(60, 300), draw.choice([-1, 1]) * draw.uniform(0.2, 0.95), draw.choice([-1, 1]) * draw.uniform(0.3, 0.9)
        latency, finer = draw.uniform(5, 150), draw.random() < 0.7
        seen = rises + (off / FINER if finer else off)
        case = Case({A: ramp(rises, STEEP), B: steps(draw, [draw.uniform(40, 450)])}, {A: EXACT, B: EXACT},
                    {18: (Copy, {"a": A, "b": A, "latency": latency, "time": 0.0, "count": 1}), 19: rule(draw, (Copy, Once, Pulse), B, B)},
                    watched=(18,), solver_errs=0.0, coarse={A: ramp(rises + off, STEEP)}, finer={A: ramp(rises + off / FINER, STEEP)},
                    wavers={A: Wavering(18, latency, *draw.sample([seen, seen + apart], 2))}, finer_wavers=finer)
        shown = case.course(middle(case), case.coarse).pads
        found = barely_broken(draw, draw.choice([FirstRise, LongestHigh, TimeHigh])(18), corrected(shown, shown_errors(case)))
        if found and found[0].status(shown, HORIZON) == "pass":
            return replace(case, check=found[0], worst=found[1])


def outputs_in_a_row(draw: Random, gpios: tuple[int, ...]) -> Case:
    """Outputs that change within each other's error, once or twice, like pins that a boot sets one after the other.

    The limit lies just inside of what a valid solver can make of it. So no such case may have a closed verdict.
    """
    while True:
        begins, rules = [draw.uniform(40, 200), draw.uniform(260, 440)][:draw.choice([1, 2, 2])], {}
        for gpio in gpios:
            levels = draw.choice(["010", "101"])[:len(begins) + 1]
            changes = [(begin + draw.uniform(0.0, 1.8), level) for begin, level in zip(begins, levels[1:], strict=True)]
            rules[gpio] = script((0.0, levels[0]), *changes), {"a": A, "b": A, "latency": 0.0, "time": 0.0, "count": 1}
        case = Case({A: steps(draw, [])}, {A: EXACT}, rules, watched=gpios, solver_errs=0.0)
        source = OfThree(gpios, draw.choice(list(OfThree.RULES))) if len(gpios) == 3 else Joined(*gpios, draw.choice(list(Joined.RULES)))
        quantity = draw.choice([ShortestHigh, LongestHigh, TimeHigh, TimeHigh, Rises])(source)
        found = barely_broken(draw, quantity, case.course(middle(case)).pads)
        if found:
            return replace(case, check=found[0], worst=found[1])


def barely_broken(draw: Random, quantity: Quantity, pads: Pads) -> tuple[Check, dict[Kind, float]] | None:
    """A check that these pads pass and that a valid solver only just turns, with the errors of that solver.

    An upper limit on the shortest pulse is left out: it only fails if several pulses get longer at once. The guide names that.
    """
    side, most = draw.choice([1, -1]), TOLERANCE - ROUNDING
    if isinstance(quantity, ShortestHigh):  # A pulse that is not there, or longer than this, but can be shorter.
        limit, side = draw.uniform(0.15, 1.5), -1
        worst = worst_errors(draw, lambda item: -abs(quantity.of(item, HORIZON) - limit / 2), pads, most)
    else:
        worst = worst_errors(draw, lambda item: side * quantity.of(item, HORIZON), pads, most)
        limit = quantity.of(misplaced(pads, worst), HORIZON) - side * (0.5 if isinstance(quantity, Rises) else draw.uniform(0.05, 0.12))
    check = Check(quantity, limit, at_most=side > 0)
    turned = check.status(pads, HORIZON) == "pass" and check.surely(misplaced(pads, worst), HORIZON, ROUNDING) == "fail"
    return (check, worst) if turned else None


def two_in_a_row(draw: Random) -> Case:
    """Two such outputs."""
    return outputs_in_a_row(draw, (18, 19))


def three_in_a_row(draw: Random) -> Case:
    """Three of them. The worst case can lie where two meet while the third one is as far off as it can be."""
    return outputs_in_a_row(draw, (18, 19, 21))


FAR = 8.0  # More than twice the largest error in an ordinary circuit.


def is_far_apart(course: Course) -> bool:
    """Whether all that a chip notices comes well apart, all that it does lasts, and nothing is close to the end of the run."""
    noticed = [time for time, _, _ in course.noticed]
    done = [[time for time, _ in states[1:]] for states in course.pads.values()]
    apart = [later - earlier for times in (noticed, *done) for earlier, later in pairwise(times)]
    apart += [abs(time - HORIZON) for times in (noticed, *done) for time in times]
    return min([*apart, course.closest_look, course.closest_race]) >= FAR and not course.below_range


def as_shown(case: Case, check: Check, share: float = 1.0) -> Check:
    """The check as the solver judges it, with this share of the error of its value."""
    return replace(check, limit=check.limit - share * case.value_off)


def far_limit(draw: Random, case: Case, chips: list[Pads]) -> Check | None:
    """A check that no valid chip and no valid solver comes close to turning, if the quantity allows that."""
    quantity = drawn_quantity(draw, case, chips[0])
    values, space = [quantity.of(pads, HORIZON) for pads in chips], draw.uniform(8, 40)
    if isinstance(quantity, HighAtEnd | Rises):
        check = Check(quantity, max(values) + 0.5, at_most=True)
    elif isinstance(quantity, Highest | AtEnd | VoltsAt):
        check = Check(quantity, max(values) + draw.uniform(0.3, 1.0), at_most=True)
    elif draw.random() < 0.5 and math.isfinite(max(values)):
        check = Check(quantity, max(values) + 4 * FAR + space, at_most=True)
    else:
        check = Check(quantity, max(min(min(values), HORIZON) - 4 * FAR - space, 1.0), at_most=False)
    return check if all(holds_for_every_solver(check, pads, HORIZON, FAR / 2) for pads in chips) else None


def clear_distances(draw: Random) -> Case:
    """An ordinary circuit in which nothing is close to anything else.

    It has steep, quick and slow edges, small steps far from any level, a clean reset, and errors that finer steps show.
    """
    while True:
        moments, width = sorted(draw.uniform(260, 470) for _ in range(draw.randint(1, 3))), draw.choice([STEEP, STEEP, 1.6, 12.0])
        source, band = steps(draw, moments, width=width), draw.choice([WIDE, NARROW, EXACT])
        others = [Follows(18, VDD / draw.choice([1.8, 6.0])), Charged(18, draw.choice([0.5, 1.0])), steps(draw, [draw.uniform(240, 470)], width=STEEP)]
        net, late = draw.choice(others), draw.uniform(0.2, 0.9)
        rules = {18: rule(draw, (Copy, Inverse, Pulse, Toggle, While), A, A), 19: rule(draw, (Copy, Pulse, Toggle, Count, Once), B, A)}
        if draw.random() < 0.4:  # GPIO19 lifts the input by a small step long before it changes.
            source, rules[19] = Nudged(source, 19, VDD * draw.uniform(0.02, 0.1)), (Once, options(draw, B, B))
        case = Case({A: source, B: net}, {A: band, B: draw.choice([WIDE, NARROW, EXACT])}, rules, solver_errs=0.5, clear=True)
        if isinstance(net, Follows) and draw.random() < 0.5:
            case = replace(case, coarse={B: replace(net, late=late)}, finer={B: replace(net, late=late / FINER)}, solver_errs=0.0)
        if draw.random() < 0.4:
            starts = [draw.uniform(12, 25), draw.uniform(100, 130), draw.uniform(190, 230)][:draw.choice([1, 3])]
            case = replace(case, enable=steps(draw, starts, width=STEEP), bands={**case.bands, "enable": NARROW}, minimum_low=5.0)
        courses = [case.course(chip) for chip in (*extremes(case, draw), *between(case, draw))]
        if all(map(is_far_apart, courses)) and (check := far_limit(draw, case, [course.pads for course in courses])):
            return replace(case, check=check, timed=what_it_states(draw, check))


FAMILIES = (pulses, slow_edges, slow_and_fast, coinciding, three_inputs, moved_pairs, met_in_the_middle, answered_in_between,
            nudged_before, feedback, late_feedback, power_and_enable, unsettled_starts, short_lows, last_moments, dented,
            unknown_pads, leftover_charge, two_unknown_pads, unknown_until_an_edge, close_outcomes, quick_edges,
            pulled_outputs, partly_known_pads, chained_errors, late_answers, near_levels, resting_beside_a_level, clear_distances,
            opposite_errors, not_there_yet, errors_add_up, values_off, two_in_a_row, three_in_a_row,
            beside_a_level_from_the_start, in_one_loop_only, wavering_loops)
SEED_IDS = {
    pulses: "pulses", slow_edges: "slow_edges", slow_and_fast: "slow_and_fast", coinciding: "coinciding",
    three_inputs: "three_inputs", moved_pairs: "moved_pairs", met_in_the_middle: "met_in_the_middle",
    answered_in_between: "answered_in_between", nudged_before: "nudged_before", feedback: "feedback",
    late_feedback: "late_feedback", power_and_enable: "power_and_enable", unsettled_starts: "unsettled_starts",
    short_lows: "short_lows", last_moments: "last_moments", dented: "dented", unknown_pads: "unknown_pads",
    leftover_charge: "leftover_charge", two_unknown_pads: "two_unknown_pads", unknown_until_an_edge: "unknown_until_an_edge",
    close_outcomes: "close_outcomes", quick_edges: "quick_edges", pulled_outputs: "pulled_outputs",
    partly_known_pads: "partly_known_pads", chained_errors: "chained_errors", late_answers: "late_answers",
    near_levels: "near_levels", resting_beside_a_level: "resting_beside_a_level", clear_distances: "clear_distances",
    opposite_errors: "opposite_errors", not_there_yet: "not_there_yet", errors_add_up: "errors_add_up",
    values_off: "values_off", two_in_a_row: "two_in_a_row", three_in_a_row: "three_in_a_row",
    beside_a_level_from_the_start: "beside_a_level_from_the_start", in_one_loop_only: "in_one_loop_only",
    wavering_loops: "wavering_loops",
}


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
    return ValidChip({name: declared_points(case, name) for name in case.bands})


def declared_points(case: Case, name: str) -> tuple[float, float]:
    low, high = case.bands[name]
    return (low + high - case.hysteresis * (high - low)) / 2, (low + high + case.hysteresis * (high - low)) / 2


def extremes(case: Case, draw: Random) -> list[ValidChip]:
    """The declared chip and those whose every choice lies at an end of its range, as many of all combinations as fit."""
    ends = [[(low, low), (low, high), (high, high)] if low < high else [(low, high)] for low, high in case.bands.values()]
    corners = [dict(zip(case.bands, points, strict=True)) for points in product(*ends)]
    notices = [0.0, case.minimum_low] if case.minimum_low else [0.0]
    periods = sum({Doubtful: 1, DoubtfulTwice: 2, PartlyKnown: 2}.get(kind, 0) for kind, _ in case.rules.values())
    unknown = ["".join(states) or "0" for states in product("0Z1", repeat=periods)]

    def chips(points: list[dict]) -> list[ValidChip]:
        return [ValidChip(points, after, levels, draw.randrange(10**6), finds)
                for points, after, levels, finds in product(points, notices, unknown, case.finds)]

    first, others = chips([middle(case).points, *case.also]), chips(corners)
    draw.shuffle(others)
    return [*first, *others][:EXTREMES]


def between(case: Case, draw: Random) -> Iterator[ValidChip]:
    for _ in range(BETWEEN):
        points = {name: tuple(sorted((draw.uniform(*band), draw.uniform(*band)))) for name, band in case.bands.items()}
        yield ValidChip(points, draw.uniform(0, case.minimum_low), "".join(draw.choices("0Z1", k=4)), draw.randrange(10**6))


# Checks

def drawn_quantity(draw: Random, case: Case, pads: Pads) -> Quantity:
    source, both = draw.choice(case.watched), []
    volts = [Highest(Charged(source, draw.uniform(3, 60)))]
    if len(case.watched) > 1 and (case.compares or draw.random() < 0.15):
        source, volts = Joined(*draw.sample(case.watched, 2), draw.choice(list(Joined.RULES))), []
        both = [Overlap(*case.watched), Differ(*case.watched)] * 2
    if case.node:
        changes = [time for time, _ in pads[case.node.source][1:]] or [0.0]
        times = [min(max(draw.choice(changes) + draw.uniform(-3, 6), 0.0), HORIZON) for _ in range(4)]
        volts = [*(VoltsAt(case.node, time) for time in times), AtEnd(case.node), Highest(case.node)]
    quantities = [FirstRise(source), FirstRise(source), LastFall(source), ShortestHigh(source), LongestHigh(source), ShortestPeriod(source),
                  HighAtEnd(source), Rises(source), *volts, *both]
    return draw.choice([item for item in quantities if not case.only or isinstance(item, case.only)])


def drawn_check(draw: Random, case: Case, chips: list[Pads]) -> Check:
    """A limit close to what one of these chips does."""
    pads = draw.choice(chips)
    quantity = drawn_quantity(draw, case, pads)
    found, side = quantity.of(pads, HORIZON), draw.choice([-1, 1])
    if isinstance(quantity, HighAtEnd):
        return Check(quantity, 0.5, at_most=True)
    if isinstance(quantity, Rises):
        return Check(quantity, max(found + side * 0.5, 0.5), at_most=True)
    if isinstance(quantity, Highest | AtEnd | VoltsAt):
        return Check(quantity, max(found + side * draw.uniform(0.011, 0.3), 0.01), at_most=True)
    if math.isinf(found) or draw.random() < 0.08:
        return Check(quantity, HORIZON + draw.uniform(0.05, 3.0), at_most=True)
    away = draw.choice([draw.uniform(0.05, 0.9), draw.uniform(0.05, 0.9), draw.uniform(0.9, 3.0), draw.uniform(3.0, 30.0)])
    return Check(quantity, max(found + side * away, 0.05), at_most=True)


def what_it_states(draw: Random, check: Check) -> str:
    """What a check says itself about the errors that it stands. Only one about a single output can say all that it compares."""
    of_one_output = isinstance(check.quantity, FirstRise | ShortestHigh | LongestHigh | ShortestPeriod) and isinstance(check.quantity.source, int)
    return draw.choice(["lengths", "", "", "margin"] if of_one_output else ["", "", "", "margin"])


def check_on_the_edge(draw: Random, case: Case, first: Pads, finer: Pads, others: list[Pads]) -> Check | None:
    """A limit that has room for the errors of the first solution, as far as this quantity shows them, but not for those of another."""
    quantity, most = drawn_quantity(draw, case, first), TOLERANCE - ROUNDING
    value = quantity.of(first, HORIZON) + case.value_off
    changes = abs(quantity.of(finer, HORIZON) + case.value_off / FINER - value) * FINER / (FINER - 1)
    farthest = reach(quantity, first, HORIZON, TOLERANCE) + changes
    if isinstance(quantity, HighAtEnd | Rises) or not math.isfinite(value + farthest):
        return None
    for pads in draw.sample(others, len(others)):
        other = quantity.of(pads, HORIZON)
        for side in (1, -1):
            begins, ends = value + side * farthest, other + side * (reach(quantity, pads, HORIZON, most) - ROUNDING)
            if math.isfinite(ends) and side * (ends - begins) > 0:
                check = Check(quantity, max(draw.uniform(begins, ends), 0.001), at_most=side > 0)
                if any(check.status(misplaced(pads, Errors(draw, most)), HORIZON) == "fail" for _ in range(SOLVERS)):
                    return check
    return None


def levels(pads: Pads) -> list[list[str]]:
    return [[level for _, level in states] for states in pads.values()]


def dissenters(check: Check, chips: list[Pads]) -> int:
    """How many of these chips have another status than most of them."""
    return len(chips) - Counter(check.status(pads, HORIZON) for pads in chips).most_common(1)[0][1]


@cache
def drawn(family: Callable[[Random], Case], number: int) -> Case:
    """A case whose check, as a rule, has another status for a few valid chips or solvers. Such a case has no closed verdict."""
    seed_id = SEED_IDS[family]
    draw = Random(f"{seed_id}/{number}")
    case = replace(family(draw), hysteresis=Random(f"{seed_id}/{number}/points").choice([0.0, 0.0, 0.2, 0.5, 0.9]))
    if draw.random() < case.solver_errs:
        case = as_solved(draw, case)
    if case.check:
        return case
    at_first_sight, off = case.course(middle(case), case.coarse, case.misled).pads, shown_errors(case)
    chips = [(chip, course.pads) for chip in extremes(case, draw) if is_covered(course := case.course(chip))]
    pads = [pads for _, pads in chips] or [at_first_sight]
    checks = [drawn_check(draw, case, pads) for _ in range(CANDIDATES)]
    solved = [misplaced(corrected(at_first_sight, off), Errors(draw, TOLERANCE - ROUNDING)) for _ in range(SOLVERS)]
    tempting = [*pads, at_first_sight] if draw.random() < 0.7 else [at_first_sight, *solved]
    if case.coarse:  # A check that tells apart what the solver shows and what the chip does, if it does something else.
        both = [(pads, case.course(chip, case.coarse).pads) for chip, pads in chips]
        tempting = next(([true, shown] for true, shown in both if levels(true) != levels(shown)), tempting)

    def disagree(check: Check, pads: list[Pads]) -> bool:
        return len({check.surely(item, HORIZON, ROUNDING) for item in pads} - {None}) > 1

    def complete(check: Check) -> Case:
        return replace(case, check=check, chips_disagree=disagree(check, pads), timed="" if case.value_off else what_it_states(draw, check))

    if draw.random() < case.on_the_edge:
        solutions = [corrected(case.course(chip, case.coarse).pads, off) for chip in extremes(case, draw)[:12]]
        finer = case.course(middle(case), case.finer).pads
        edgy = filter(None, (check_on_the_edge(draw, case, at_first_sight, finer, solutions) for _ in range(12)))
        if check := next(edgy, None):
            return complete(check)

    disputed = sorted((check for check in checks if dissenters(check, tempting)), key=lambda check: dissenters(check, tempting))
    check = next((check for check in disputed if disagree(check, tempting)), checks[0]) if draw.random() < 0.8 else checks[0]
    if (as_shown(case, check).status(at_first_sight, HORIZON) == "fail") == (draw.random() < 0.75):  # Mostly one that seems to pass.
        check = replace(check, at_most=False)
    return complete(check)


# The engine

def declaration(case: Case) -> dict:
    def thresholds(name: str) -> dict:
        (low, high), (falls, rises) = case.bands[name], declared_points(case, name)
        return {key: {"supply_fraction": share} for key, share in (("low", low), ("falling", falls), ("rising", rises), ("high", high))}

    pins = [{"gpio": int(name.removeprefix("gpio")), "pad": name, "input": thresholds(name)} for name in case.nets]
    pins += [{"gpio": gpio, "pad": f"out{gpio}", "output": {"high_ohm": 30.0, "low_ohm": 20.0}, "pull_ohm": 45e3, "unknown": ACCEPTED}
             for gpio in case.rules]
    enable = {"enable": {"pad": "8", "minimum_low_s": case.minimum_low * US, "thresholds": thresholds("enable")}} if case.enable else {}
    return coupling(pins=pins, tolerance_s=TOLERANCE * US, shortest_pulse_s=2 * TOLERANCE * US, step_ratio=FINER, **enable,
                    budget={"rounds": case.rounds},
                    supply={"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6], "settle_s": 0.0, "below_range": ACCEPTED})


class PulledCircuit(ExactCircuit):
    """The drives also say what an internal pull does while the pad is released: U for up and D for down."""

    def _drives(self, run):
        drives = super()._drives(run)
        nets = {str(pin["gpio"]): {} for pin in self._chip["pins"]}
        pulls = {int(pad["id"].removeprefix("chip-gpio").removesuffix("-pull")): pad["states"] for pad in self._boundary.pulls(run, nets)}
        for gpio, states in pulls.items():
            changes = sorted([(time, 0, level) for time, level in drives[gpio]] + [(state["time_s"], 1, state["level"]) for state in states])
            now, found = ["Z", "Z"], []
            for time, which, level in changes:
                now[which] = level
                if found and found[-1][0] == time:
                    found.pop()
                found.append((time, now[0] if now[0] != "Z" else {"1": "U", "0": "D", "Z": "Z"}[now[1]]))
            drives[gpio] = [state for state, before in zip(found, [(0.0, None), *found], strict=False) if state[1] != before[1]]
        return drives


def pad_change(at_us: float, gpio: int, state: str) -> PadChange:
    """Drive and pull of the pad's record: a pull is the last letter of a state, or all of it."""
    pull = state[-1] if state[-1] in "UD" else "N"
    return PadChange(round(at_us * 1000), gpio, state.removesuffix(pull) or "Z", pull)


def answered(firmware: Program, inputs) -> list[PadChange]:
    """The firmware's answer to a whole history of what the chip saw, up to the end of the loop."""
    pads, levels, on = [], {}, False
    firmware.stop()

    def run_to(end_ns: float) -> None:
        while on and (time := firmware.next_time()) * 1000 < end_ns:
            pads.extend(pad_change(time, gpio, state) for gpio, state in firmware.advance(time))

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
    run_to((HORIZON + AFTER) * 1000)
    return pads


def verdict(case: Case) -> dict:
    """What a user reads: the corner's record, with the status of the check."""
    def pads_of(drives) -> Pads:
        return {gpio: [(time / US, level) for time, level in states] for gpio, states in drives.items()}

    def shown(*views: Nets) -> Callable[[dict], dict]:
        return lambda drives: {int(name.removeprefix("gpio")) if name.startswith("gpio") else name: [(time * US, level) for time, level in line]
                               for name, line in case.circuit(*views)(pads_of(drives)).items()}

    def judged(share: float) -> Callable[[dict], list[dict]]:
        asked = as_shown(case, case.check, share)

        def checks(drives) -> list[dict]:
            pads, check = pads_of(drives), {"id": "check"}
            if case.timed == "lengths":
                lengths = [(length * US, *(edge and (edge[0], round(edge[1] * 1000)) for edge in edges)) for length, *edges in compared(asked, pads, HORIZON)]
                check |= {"lengths": lengths, "margin_s": min((abs(length) for length, *_ in lengths), default=math.inf)}
            elif case.timed:  # Two changes can be off against each other, so that it compares twice the error with this.
                check["margin_s"] = 2 * US * steady_for(asked, pads, HORIZON, 2 * MOST_KNOWN)
            elif math.isfinite(margin := asked.margin(pads, HORIZON)):
                check |= {"value": asked.quantity.of(pads, HORIZON) + share * case.value_off, "margin": margin}
            return [{**check, "status": asked.status(pads, HORIZON)}]

        return checks

    chip = declaration(case)
    setup = Setup(chip, ScriptedGuest(chip, lambda inputs: answered(Program(case.rules), inputs)), lambda variant: PulledCircuit(
        chip, HORIZON * US, shown(case.finer if variant.refined else case.coarse, case.wavers if variant.refined == case.finer_wavers else {}), variant,
        checks=judged(1 / FINER if variant.refined else 1.0), error_v=case.error_v))
    (corner,) = couple_corners({"nominal": setup}, HORIZON * US)["corners"]
    return corner


# The judge

@dataclass(frozen=True)
class Wrong:
    """A closed verdict says one thing of a check, and a valid chip does another.

    Either the circuit shows that by itself, or the solver has these errors in the times of the outputs. `named` is what the
    guide says about it, if that is the only reason: an answer right before the chip is switched off can be missing, and the
    margins do not try that several pulses appear or vanish at once.
    """

    case: str
    check: Check
    said: str
    really: str
    by_us: float
    errors: dict | None
    chip: ValidChip
    named: str = ""

    def __str__(self) -> str:
        errors = f" ({self.named})" if self.named else ""
        errors += f", solver off by { {kind: round(error, 2) for kind, error in self.errors.items()} }" if self.errors else ""
        return f"{self.case}: said {self.said}, is {self.really} by {self.by_us} us: {self.check} for {self.chip}{errors}"


@dataclass
class Tally:
    """`wrong` has every passed check that one of the chips at the extremes does not pass, and `changed` those that did not
    pass but have another status for such a chip.

    What the guide leaves open is only counted: `between` has chips inside their ranges, of which the engine tries a sample,
    and `named` has the rest. `agreeing` and `disagreeing` count the verdicts by what the chips do. `needless` has the clear
    cases without a closed verdict, and why.
    """

    agreeing: Counter = field(default_factory=Counter)
    disagreeing: Counter = field(default_factory=Counter)
    wrong: list[Wrong] = field(default_factory=list)
    changed: list[Wrong] = field(default_factory=list)
    between: list[Wrong] = field(default_factory=list)
    named: list[Wrong] = field(default_factory=list)
    unsaid: list[str] = field(default_factory=list)
    needless: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        found = {"wrong": self.wrong, "changed": self.changed, "between": self.between, "named by the guide": self.named}
        counts = ", ".join(f"{len(items)} {name}" for name, items in found.items())
        others = f"{len(self.unsaid)} unsaid, {len(self.needless)} needless"
        lines = [f"chips disagree {dict(self.disagreeing)}, agree {dict(self.agreeing)}: {counts}, {others}"]
        lines += [f"  needless {item}" for item in self.needless[:12]]
        lines += [f"  {name} {item}" for name, items in found.items() for item in sorted(items, key=lambda item: -item.by_us)[:12]]
        return "\n".join(lines)


def contradictions(name: str, case: Case, corner: dict, chips: Iterable[ValidChip], draw: Random) -> Iterator[Wrong]:
    """Every chip, and every valid solver that shows it, for which the check has another status than the verdict says.

    A solver can show the outputs at the wrong times. If the circuit, as it is or as it is shown, takes their changes up to the
    tolerance earlier or later, the chip may also see another edge, or two of them in another order.
    """
    check, said = case.check, corner["checks"][0]["status"]
    if said == "unknown":
        return
    known_to, shown_off = corner["estimates"].get("known_to_s", TOLERANCE * US) / US, cache(partial(shown_errors, case))
    worst = [defaultdict(float, case.worst)] if case.worst else []
    judged: set[str] = set()

    def judge(chip: ValidChip, course: Course, pads: Pads, expected: Pads, errors: Errors | None = None) -> Iterator[Wrong]:
        if check.status(pads, HORIZON) != said and (really := check.surely(pads, HORIZON, ROUNDING)) not in (None, said):
            named = ""
            if check.surely(without_last_answers(pads, course.switch_offs, 2 * TOLERANCE), HORIZON, ROUNDING) in (None, said):
                named = "an answer right before a switch-off"
            elif errors and levels(pads) == levels(expected) and check.status(expected, HORIZON) == said and several_change(check, expected, pads):
                named = "several pulses at once"
            yield Wrong(name, check, said, really, check.wrong_by(pads, HORIZON, said), errors, chip, named)

    for chip in chips:
        true, shown = case.course(chip), case.course(chip, case.coarse)
        if str((true.pads, shown.pads)) in judged:
            continue
        judged.add(str((true.pads, shown.pads)))
        off = shown_off(chip.unknown)
        expected = corrected(shown.pads, off)
        # Nobody shows the errors of changes that the finer loop does not have.
        alone = {(gpio, number) for gpio, states in shown.pads.items() for number in range(1, len(states))} - {*off} if case.coarse else ()
        wider = dict.fromkeys(alone, known_to / TOLERANCE)
        if is_covered(true, known_to) and is_valid_solution(expected, true.pads, TOLERANCE, wider):
            yield from judge(chip, true, true.pads, expected)
        if is_covered(shown, known_to):
            for errors in (*worst, *(Errors(draw, TOLERANCE - ROUNDING) for _ in range(SOLVERS))):
                yield from judge(chip, shown, misplaced(expected, errors, wider=wider), expected, errors)
        for number, errors in enumerate((*worst, *(Errors(draw, TOLERANCE - ROUNDING) for _ in range(CIRCUITS)))):
            other = case.course(chip, case.coarse if number % 2 else {}, errors=errors)
            taken = misplaced(other.pads, errors)
            if is_covered(other, known_to) and is_valid_solution(expected, taken, TOLERANCE, wider):
                yield from judge(chip, other, taken, expected, errors)


def several_change(check: Check, expected: Pads, pads: Pads) -> bool:
    """Whether it takes more than one pulse to turn this check: more than one appears or vanishes, or the shortest gets longer."""
    if not isinstance(check.quantity, Highest | AtEnd | VoltsAt | Overlap | Differ):
        one, other = (len(highs(item, check.quantity.source, HORIZON)) for item in (expected, pads))
        only_all = isinstance(check.quantity, ShortestHigh) and check.at_most and min(one, other) > 1
        return only_all or abs(one - other) > 1
    return False


def judge(tally: Tally, name: str, case: Case, corner: dict, draw: Random) -> None:
    """Hold one verdict against valid chips."""
    (tally.disagreeing if case.chips_disagree else tally.agreeing)[corner["status"]] += 1
    if corner["status"] != "closed":
        if case.clear:
            tally.needless.append(f"{name}: {corner['status']}, {corner['reasons'][0]['text'] if corner['reasons'] else None}")
        return
    chips = extremes(case, draw)
    if not corner["assumes"] and any(case.course(chip).below_range for chip in chips):
        tally.unsaid.append(name)
    if found := max(contradictions(name, case, corner, chips, draw), key=lambda item: (not item.named, item.by_us), default=None):
        (tally.named if found.named else tally.wrong if found.said == "pass" else tally.changed).append(found)
    elif sampled := next(contradictions(name, case, corner, between(case, draw), draw), None):
        (tally.named if sampled.named else tally.between).append(sampled)


@pytest.mark.parametrize("family", FAMILIES, ids=lambda family: family.__name__)
def test_no_valid_chip_contradicts_a_verdict(family):
    tally = Tally()
    baseline_closed = set()
    for number in range(CASES):
        case = drawn(family, number)
        corner = verdict(case)
        if number < 4 and corner["status"] == "closed":
            baseline_closed.add(number)
        if SEED_IDS[family] == "late_feedback" and number == 2:
            assert corner["status"] == "closed", corner["reasons"]
            assert corner["reasons"] == []
        judge(tally, f"{SEED_IDS[family]}/{number}", case, corner, Random(number))
    print(family.__name__, tally)
    assert not tally.wrong and not tally.changed, str(tally)
    assert not tally.unsaid and not tally.needless, str(tally)
    if CASES >= 4:
        baseline = {"pulses": {1, 2}, "slow_edges": {2}, "slow_and_fast": {0}, "moved_pairs": {3},
                    "nudged_before": {3}, "feedback": {0, 1, 2}, "late_feedback": {2},
                    "power_and_enable": {1}, "last_moments": {3}, "pulled_outputs": {0, 3},
                    "late_answers": {3}, "clear_distances": {0, 1, 2, 3}}
        # These closed before events were matched by cause. A closed result may be gained, never lost.
        assert baseline.get(SEED_IDS[family], set()) <= baseline_closed


def test_two_chips_that_were_written_apart_do_the_same():
    """The chip of this judge against the one of the engine's author, wherever no event ties with another one."""
    compared = 0
    for family, number in product((slow_edges, slow_and_fast, three_inputs, feedback, power_and_enable, short_lows), range(4)):
        case = drawn(family, number)
        nets = {name: Follower(net.source, net.volts_per_us, net.rest, net.inverted) if isinstance(net, Follows) else list(net.points)
                for name, net in case.nets.items()}
        world = World(HORIZON, list(case.supply.points), list(case.enable.points) if case.enable else None, nets, case.bands, case.minimum_low)
        for chip in [middle(case), *between(case, Random(number))][:4]:
            mine = [live(case.circuit(), replace(chip, ties=ties), Program(case.rules), HORIZON, Declared(TOLERANCE)).pads for ties in (0, 1)]
            theirs = [Truth(world, Chip(chip.points, seed, chip.notices_low_after), Firmware(case.rules)).pads for seed in (0, 1)]
            if mine[0] == mine[1] and theirs[0] == theirs[1]:
                compared += 1
                for gpio, states in mine[0].items():
                    assert [level for _, level in states] == [level for _, level in theirs[0][gpio]]
                    assert [time for time, _ in states] == pytest.approx([time for time, _ in theirs[0][gpio]], abs=1e-5)
    assert compared > 80


def test_the_rule_for_margins_finds_the_checks_that_a_valid_solver_turns():
    """The rule itself, without the engine, against many random valid solvers.

    It takes several pulses that appear or vanish at once to get past it, about one check in a thousand.
    """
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
    assert len(missed) <= turned / 200, missed


# Wrong verdicts that this campaign has found, each small enough to work out by hand

OPTIONS = {"a": A, "b": A, "latency": 0.0, "time": 0.0, "count": 1}
LATE = ValidChip({A: (0.25, 0.75)})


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


LATER = script((0.0, "0"), (300.0, "1"), (350.0, "0")), OPTIONS  # What is left to measure once an earlier pulse is gone.


def test_a_short_pulse_does_not_escape_by_vanishing():
    """GPIO18 is high for 0.9 us, and both edges are known to 1 us. So it can be high for less than the 0.5 us that are asked for.

    If both are off by all of that, there is no such pulse, and the shortest one has 50 us.
    """
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, {18: (script((0.0, "0"), (100.0, "1"), (100.9, "0")), OPTIONS), 19: LATER},
                check=Check(ShortestHigh(Joined(18, 19, "or")), 0.5, at_most=False))
    pads = case.course(middle(case)).pads
    for by, shortest in ((0.0, 0.9), (0.3, 0.3), (1.0, 50.0)):
        edges_off = Counter({(18, 1, 1): by, (18, -1, 0): -by})  # Its first falling edge is that at the start.
        assert case.check.quantity.of(misplaced(pads, edges_off), HORIZON) == pytest.approx(shortest)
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


@pytest.mark.parametrize(("apart", "least"), [((0.4,), 0.3), ((0.2, 0.5, 0.8), 0.7)], ids=["one pair", "the middle one of three"])
def test_two_outputs_can_change_at_the_same_moment(apart, least):
    """GPIO18 and GPIO19 have different levels for a moment, at every other rise.

    If one of them comes 1 us late, they differ at least as long. At the same moment one pair does not differ at all. Three
    pairs differ for 0.6 instead of 1.5 us, if the middle one meets.
    """
    def pulses_of(late: list[float]) -> type[Rule]:
        return script((0.0, "0"), *((100.0 * number + part, level) for number, by in enumerate(late, start=1) for part, level in ((by - 60, "1"), (-10, "0"))))

    every_other = [by for later in apart for by in (later, 0.0)][:-1]
    rules = {18: (pulses_of([0.0] * len(every_other)), OPTIONS), 19: (pulses_of(every_other), OPTIONS)}
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, rules, check=Check(Differ(18, 19), least, at_most=False))
    pads, middle_one = case.course(middle(case)).pads, apart[len(apart) // 2]
    differ = [case.check.quantity.of(misplaced(pads, defaultdict(float, {(18, 1, 1): late})), HORIZON) for late in (0.0, 1.0, middle_one)]
    assert differ == pytest.approx([sum(apart), sum(1 - by for by in apart), sum(abs(by - middle_one) for by in apart)], abs=1e-6)
    assert [found >= least for found in differ] == [True, True, False]
    assert verdict(case)["status"] == "inconclusive"


def test_a_pulse_can_be_shortest_right_after_two_outputs_meet():
    """GPIO18 rises at 100 us and GPIO19 at 101 us. GPIO19 is high alone from 300 to 350 us only. No time alone may be below 0.5 us.

    At the ends of their errors GPIO19 is also high alone for 1 us at 100 us, and at the same moment not at all. In between it
    is for 0.2 us.
    """
    rules = {18: (script((0.0, "0"), (97.0, "1"), (297.0, "0")), OPTIONS), 19: (script((0.0, "0"), (98.0, "1"), (347.0, "0")), OPTIONS)}
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, rules, check=Check(ShortestHigh(Joined(19, 18, "and not")), 0.5, at_most=False))
    pads = case.course(middle(case)).pads
    moved = [misplaced(pads, defaultdict(float, {(18, 1, 1): by, (19, 1, 1): -by})) for by in (0.0, 0.5, 0.6, 1.0)]
    assert [case.check.quantity.of(item, HORIZON) for item in moved] == pytest.approx([50.0, 50.0, 0.2, 1.0])
    assert [case.check.status(item, HORIZON) for item in moved] == ["pass", "pass", "fail", "pass"]
    assert verdict(case)["status"] == "inconclusive"


def test_a_value_can_be_largest_where_two_outputs_meet():
    """GPIO18 is high from 100 to 200 us and GPIO19 from 200.3 to 300 us. They differ for 199.7 us, and 201.85 us are allowed.

    The outer edges can add 1 us each. The inner ones add 0.3 us if they meet, and less than nothing at the ends of their errors.
    """
    rules = {18: (script((0.0, "0"), (97.0, "1"), (197.0, "0")), OPTIONS), 19: (script((0.0, "0"), (197.3, "1"), (297.0, "0")), OPTIONS)}
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, rules, check=Check(Differ(18, 19), 201.85, at_most=True))
    pads, outer = case.course(middle(case)).pads, {(18, 1, 1): -1.0, (19, -1, 0): 1.0}  # Its first fall is from released to low.
    differ = [case.check.quantity.of(misplaced(pads, defaultdict(float, errors)), HORIZON) for errors in ({}, outer, {**outer, (19, 1, 1): -0.3}, {**outer, (19, 1, 1): -1.0})]
    assert differ == pytest.approx([199.7, 201.7, 202.0, 201.3])
    assert verdict(case)["status"] == "inconclusive"


def test_an_outcome_right_beside_the_first_one_has_margins_of_its_own():
    """The firmware looks at GPIO34 at 65 us and answers 100 us later, or 0.08 us after that if it still was low.

    The usual chip saw it rise at 60 us, the late one sees it at 70 us. They answer at 165.00 and 165.08 us, known to 1 us.
    """
    case = Case({A: ramp(40.0, 40.0)}, {A: WIDE}, {18: (Polls, {**OPTIONS, "latency": 100.0, "time": 62.0, "count": 0.08})},
                check=Check(FirstRise(18), 166.03, at_most=True))
    usual, late = (case.course(chip).pads for chip in (middle(case), LATE))
    assert [case.check.quantity.of(pads, HORIZON) for pads in (usual, late)] == pytest.approx([165.0, 165.08])
    assert [case.check.status(misplaced(pads, defaultdict(lambda: 1.0)), HORIZON) for pads in (usual, late)] == ["pass", "fail"]
    assert verdict(case)["status"] == "inconclusive"


def test_a_quick_edge_is_seen_early_or_late():
    """GPIO34 needs 0.9 us between its levels. The usual chip answers at 200 us, the late one at 200.45 us, known to 1 us."""
    case = Case({A: ramp(100.0, 1.8)}, {A: WIDE}, {18: (Copy, {**OPTIONS, "latency": 99.1})}, check=Check(FirstRise(18), 201.2, at_most=True))
    late = case.course(LATE).pads
    assert FirstRise(18).of(late, HORIZON) == pytest.approx(200.45)
    assert case.check.status(misplaced(late, defaultdict(lambda: 1.0)), HORIZON) == "fail"
    assert verdict(case)["status"] == "inconclusive"


def test_a_pull_can_come_late():
    """GPIO18 is released, and pulled up from 200 us on. 0.5 us later its net is at 0.29 V, but at 0 V if the pull is 1 us late."""
    node = Charged(18, 1.0, pulled=5.5)
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, {18: (script((0.0, "Z"), (197.0, "U")), OPTIONS)},
                check=Check(VoltsAt(node, 200.5), 0.2, at_most=False))
    pads = case.course(middle(case)).pads
    volts = [case.check.quantity.of(item, HORIZON) for item in (pads, misplaced(pads, defaultdict(lambda: 1.0)))]
    assert volts == pytest.approx([0.287, 0.0], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def test_a_partly_known_pad_has_a_state_of_its_own_in_every_period():
    """GPIO18 is released or high from 100 to 160 and from 200 to 260 us. GPIO19 is high from 100 to 160 us only.

    They differ for 60 us if GPIO18 does the same both times. If it is released first and high later, they differ for 120 us.
    """
    partly, known = script((0.0, "Z"), (97.0, "Z1"), (157.0, "Z"), (197.0, "Z1"), (257.0, "Z")), script((0.0, "0"), (97.0, "1"), (157.0, "0"))
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, {18: (partly, OPTIONS), 19: (known, OPTIONS)}, check=Check(Differ(18, 19), 90.0, at_most=True))
    differ = [case.check.quantity.of(case.course(ValidChip({A: EXACT}, unknown=states)).pads, HORIZON) for states in ("ZZ", "11", "Z1")]
    assert differ == pytest.approx([60.0, 60.0, 120.0])
    assert verdict(case)["status"] == "inconclusive"


def test_a_net_that_only_just_misses_a_level():
    """GPIO18 copies GPIO34 and charges the net of GPIO35 for 11.6 us, up to 0.288 of the supply. Shown are 10 us, and 0.248.

    A chip that switches at 0.25 sees GPIO35 rise, and GPIO19 answers that. The usual chip switches at 0.5.
    """
    def seen(*moments: float) -> Nets:
        return {A: steps(Random(0), moments, width=STEEP)}

    case = Case({**seen(100.0, 111.6), B: Follows(18, 0.0248 * VDD)}, {A: EXACT, B: WIDE},
                {18: (Copy, {**OPTIONS, "latency": 5.0}), 19: (Count, {**OPTIONS, "a": B, "b": B, "latency": 5.0})},
                check=Check(HighAtEnd(19), 0.5, at_most=True), coarse=seen(100.8, 110.8), finer=seen(100.8, 110.8))
    early = ValidChip({A: EXACT, B: (0.25, 0.25)})
    assert [case.check.status(case.course(early, view).pads, HORIZON) for view in (case.coarse, {})] == ["pass", "fail"]
    assert verdict(case)["status"] == "inconclusive"


def test_the_errors_of_a_chain_decide_what_comes_first():
    """GPIO34 moves GPIO18, and that moves GPIO35. Both inputs are shown 0.95 us late, and GPIO36 is shown 0.95 us early.

    So GPIO36 seems to rise 2.7 us before GPIO35, although it rises 0.15 us after it.
    """
    def nets(share: float) -> Nets:
        off = share * 0.95
        return {A: ramp(100.0 + off, STEEP), B: Follows(18, VDD / 2, late=off), C: ramp(121.15 - off, STEEP)}

    first = {"a": C, "b": B, "latency": 5.0, "time": 0.0, "count": 1}
    case = Case(nets(0), dict.fromkeys((A, B, C), EXACT), {18: (Copy, {**OPTIONS, "latency": 20.0}), 19: (First, first)},
                check=Check(HighAtEnd(19), 0.5, at_most=False), coarse=nets(1), finer=nets(1 / FINER))
    rises = [{name: time for time, name, _ in case.course(middle(case), view).noticed} for view in ({}, case.coarse)]
    assert [moments[B] - moments[C] for moments in rises] == pytest.approx([-0.15, 2.7], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def chain_shown_late(by: float) -> Nets:
    """GPIO34 rises at 100 us, and GPIO35 1 us after GPIO18. A solver shows both this much later."""
    return {A: ramp(100.0 + by, STEEP), B: Follows(18, VDD / 2, late=by)}


CHAIN = {18: (Copy, {**OPTIONS, "latency": 20.0}), 19: (Copy, {**OPTIONS, "a": B, "b": B, "latency": 5.0})}


def test_a_gap_that_the_errors_close():
    """GPIO21 falls and GPIO19 rises after it. Shown is a gap of 2.7 us, and with finer steps 0.56 us. In truth both are high for 0.15 us.

    No loop shows an overlap, so its value does not move. The inputs are far apart.
    """
    def nets(share: float) -> Nets:
        return {**chain_shown_late(share * 0.95), C: ramp(71.15 - share * 0.95, STEEP)}

    falls = Inverse, {**OPTIONS, "a": C, "b": C, "latency": 55.0}
    case = Case(nets(0), dict.fromkeys((A, B, C), EXACT), {**CHAIN, 21: falls}, check=Check(Overlap(19, 21), 0.05, at_most=True),
                coarse=nets(1), finer=nets(1 / FINER))
    found = [case.course(middle(case), view).pads for view in (case.coarse, case.finer, {})]
    assert [pads[19][-1][0] - pads[21][-1][0] for pads in found] == pytest.approx([2.7, 0.5625, -0.15], abs=0.001)
    assert [case.check.quantity.of(pads, HORIZON) for pads in found] == pytest.approx([0.0, 0.0, 0.15], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def test_a_pulse_that_is_gone_at_the_corrected_times_still_counts():
    """GPIO19 rises with the first of two inputs and falls with the second. GPIO36 seems to be the first by 1.6 us, and is the second by 0.3 us.

    The finer loop points to a rise at 126.3 and a fall at 126.0 us, and that is no pulse. In truth GPIO19 rises at 126.0 us, known
    to 1 us, and nothing may rise before 125.5 us. Without this pulse GPIO21 is the first, at 303 us.
    """
    def nets(share: float) -> Nets:
        return {**chain_shown_late(share * 0.7), C: ramp(121.3 - share * 0.5, STEEP)}

    toggles = Toggle, {**OPTIONS, "a": B, "b": C, "latency": 5.0}
    case = Case(nets(0), dict.fromkeys((A, B, C), EXACT), {18: CHAIN[18], 19: toggles, 21: LATER}, timed="margin",
                check=Check(FirstRise(Joined(19, 21, "or")), 125.5, at_most=False), coarse=nets(1), finer=nets(1 / FINER))
    true, shown = (case.course(middle(case), view).pads[19][-2:] for view in ({}, case.coarse))
    assert [time for time, _ in (*true, *shown)] == pytest.approx([126.0, 126.3, 125.8, 127.4], abs=0.001)
    assert [shown_errors(case)[19, number] for number in (2, 3)] == pytest.approx([0.5, -1.4], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def test_a_voltage_and_the_time_of_its_change_can_both_be_off():
    """GPIO19 charges a net from 126 us on, shown from 127.9 us on. At 140 us it has 2.49 V, or 2.56 V if that starts 1 us earlier.

    The solver shows it 0.1 V too low. At the right time that is 2.39 V, and 2.46 V if it starts 1 us earlier. 2.5 V are allowed.
    """
    check = Check(VoltsAt(Charged(19, 10.0), 140.0), 2.5, at_most=True)
    case = Case(chain_shown_late(0), dict.fromkeys((A, B), EXACT), CHAIN, check=check, coarse=chain_shown_late(0.95),
                finer=chain_shown_late(0.95 / FINER), value_off=-0.1)
    true = case.course(middle(case)).pads
    volts = [check.quantity.of(pads, HORIZON) for pads in (true, misplaced(true, defaultdict(lambda: -1.0)))]
    assert volts == pytest.approx([2.486, 2.564], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def test_an_answer_after_the_end_can_come_before_it():
    """GPIO18 follows GPIO34 by 25 us. It seems to rise at 501.3 us, after the end of the run.

    GPIO34 is shown 0.95 us late, and needs 0.96 us between its levels. An early chip answers at 499.87 us.
    """
    case = Case({A: ramp(474.39, 1.92)}, {A: WIDE}, {18: (Copy, {**OPTIONS, "latency": 25.0})}, coarse={A: ramp(475.34, 1.92)},
                finer={A: ramp(475.34, 1.92)}, check=Check(HighAtEnd(18), 0.5, at_most=True))
    early = case.course(ValidChip({A: (0.25, 0.25)}))
    assert FirstRise(18).of(early.pads, HORIZON) == pytest.approx(499.87)
    assert FirstRise(18).of(case.course(middle(case), case.coarse).pads, HORIZON + AFTER) == pytest.approx(501.3)
    assert verdict(case)["status"] == "inconclusive"


def test_an_input_can_rest_closer_to_a_level_than_the_solver_can_tell():
    """GPIO34 comes down to 0.7503 of the supply as shown, and to 0.7497 in truth. That is 2 mV apart, and the solver may be 3.3 mV off.

    Above 0.75 every chip reads a high level. Below it one does not, and GPIO18 answers.
    """
    def rests(share: float) -> Nets:
        return {A: Given(((0.0, VDD), (100.0, VDD), (110.0, share * VDD), (HORIZON + 200, share * VDD)))}

    case = Case(rests(0.7497), {A: WIDE}, {18: (Inverse, {**OPTIONS, "latency": 5.0})}, check=Check(HighAtEnd(18), 0.5, at_most=True),
                error_v=0.0033, coarse=rests(0.7503), finer=rests(0.7503))
    assert case.check.status(case.course(ValidChip({A: (0.75, 0.75)})).pads, HORIZON) == "fail"
    assert verdict(case)["status"] == "inconclusive"


def test_a_supply_can_lie_beside_a_level_for_the_whole_run():
    """The supply stays at 1.999 V as shown, and at 2.001 V in truth. The solver may be 3.3 mV off, and the chip starts above 2 V.

    As shown it never starts. In truth it does, and GPIO18 is high from 53 us on.
    """
    case = Case({A: steps(Random(0), [])}, {A: EXACT}, {18: (Once, {**OPTIONS, "time": 50.0})}, supply=Given(((0.0, 2.001), (HORIZON + 200, 2.001))),
                error_v=0.0033, coarse={"supply": Given(((0.0, 1.999), (HORIZON + 200, 1.999)))}, finer={"supply": Given(((0.0, 1.999), (HORIZON + 200, 1.999)))},
                check=Check(HighAtEnd(18), 0.5, at_most=True))
    pads = [case.course(middle(case), view).pads for view in (case.coarse, {})]
    assert [case.check.status(item, HORIZON) for item in pads] == ["pass", "fail"]
    assert FirstRise(18).of(pads[1], HORIZON) == pytest.approx(53.0)
    assert verdict(case)["status"] == "inconclusive"


def test_a_change_that_only_the_finer_loop_has_counts():
    """The chip starts at 20.0 us, and at 20.8 us as shown. If it does so before 20.5 us, GPIO18 rises 480.2 us later, else never.

    With finer steps it starts at 20.2 us, and GPIO18 rises at 500.4 us, after the end of the run. In truth it does at 500.2 us,
    known to 1 us, so it can be high at the end.
    """
    boots = BootsApart, {**OPTIONS, "time": 23.5, "latency": 477.2}
    case = Case({A: steps(Random(0), [])}, {A: EXACT, "enable": EXACT}, {18: boots}, enable=ramp(20.0, STEEP), check=Check(HighAtEnd(18), 0.5, at_most=True),
                coarse={"enable": ramp(20.8, STEEP)}, finer={"enable": ramp(20.2, STEEP)})
    rises = [FirstRise(18).of(case.course(middle(case), view).pads, HORIZON + AFTER) for view in (case.coarse, case.finer, {})]
    assert rises == pytest.approx([math.inf, 500.4, 500.2], abs=0.001)
    assert verdict(case)["status"] == "inconclusive"


def test_what_is_left_over_in_the_finer_loop_counts():
    """GPIO18 follows GPIO34 by 100 us. The nominal loop shows GPIO34 at 100.0 us, and the finer solver at 100.6 us.

    Its loop wavers and ends with a firmware that was told 99.7 us. By what the solver shows, the true time is 100.8 us, known to
    1 us. So GPIO18 can rise at 201.8 us, and 201.6 us are allowed.
    """
    for told, seen in ((99.7, 100.6), (100.6, 99.7)):  # Which of the two the firmware is told last depends on the loop.
        case = Case({A: ramp(100.8, STEEP)}, {A: EXACT}, {18: (Copy, {**OPTIONS, "latency": 100.0})}, check=Check(FirstRise(18), 201.6, at_most=True),
                    coarse={A: ramp(100.0, STEEP)}, finer={A: ramp(100.6, STEEP)}, wavers={A: Wavering(18, 100.0, told, seen)})
        assert shown_errors(case)[18, 2] == pytest.approx(0.8, abs=0.001)
        assert verdict(case)["status"] == "inconclusive"


def test_a_step_far_from_every_level_does_no_harm():
    """GPIO19 lifts GPIO34 at once from nothing to a tenth of the supply, long before that rises. Low is anything below a quarter."""
    case = Case({A: Nudged(ramp(300.0, 1.0), 19, 0.1 * VDD)}, {A: WIDE},
                {18: (Copy, {**OPTIONS, "latency": 5.0}), 19: (Once, {**OPTIONS, "time": 50.0})}, check=Check(FirstRise(18), 350.0, at_most=True))
    corner = verdict(case)
    assert corner["status"] == "closed" and corner["checks"][0]["status"] == "pass", corner["reasons"]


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
