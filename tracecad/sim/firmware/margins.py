"""Whether the checks hold although no time in the result is exact.

Every time is only known to the tolerance, or to what the finer solver shows if that is more. The error of an output's
change depends on the output, on its direction and on whether it is an odd or an even one, and stays the same during a run.
Every check has to hold for the worst sum of such errors. One that is made of times is compared with its limits. Then all of
them are judged again with the outputs moved: first several kinds of change at once, to find what jumps, and then one kind
at a time, whose effects add up. The loop is closed within the same error, so only the circuit has to be solved again.
"""

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from itertools import pairwise, takewhile

from .corner import Comparison, Loops, checks
from .history import (
    NS,
    GuestRun,
    PadChange,
    PadLevel,
    acts_apart_ns,
    common_shifts,
    gpio_channel,
    in_time,
    shifts,
    unknown_periods,
)
from .locate import SolverFailure
from .variants import Period

_RANKS = {"0": 0, "1": 2}
_RELEASED = 1  # A released pad lies between both levels.
# Share of the tolerance within which the chip does the same in two loops, so that only one of them needs these solutions.
_NEARLY = 0.1
# Metrics that are the time between two changes, or its inverse.
_TIMES = frozenset(("delay", "longest_above", "longest_below", "settling_time", "frequency"))

Entry = tuple[int, int]  # A GPIO and the number of one of its changes.
Kind = tuple[int, int, bool]  # The GPIO, the direction (1 up, -1 down), and whether it is an even change of this kind.
Move = Callable[[Kind], int]  # How many times the error a kind of change comes later.


def known_to_s(loops: Loops, refined: Comparison) -> float:
    """How far any time in the result can be off, as far as the finer solver's own loop can be compared.

    With steps that are n times shorter it keeps up to one nth of the error, and shows the rest.
    """
    moves, ratio = [0], loops.coupling["step_ratio"]
    if refined.finished:
        nominal, finer = loops.nominal.closure, refined.closure
        moves += common_shifts(nominal.inputs, finer.observation.events) + common_shifts(nominal.run.pads, finer.run.pads)
    shown_ns = max(abs(move) for move in moves if move is not None)
    return max(loops.coupling["tolerance_s"], shown_ns / NS * ratio / (ratio - 1))


# Checks that are made of times

def _time_margin(check: dict) -> float | None:
    """How far a check that is made of times is from another verdict, in seconds. Any other check has no such margin.

    A check can state it itself, as `margin_s`. Then pulses that the error makes or removes are accounted for, too, and the
    circuit need not be solved again.
    """
    if "margin_s" in check:
        return abs(check["margin_s"])
    if check.get("metric") not in _TIMES or not check.get("value"):
        return None
    limits = [limit for limit in (check.get("minimum"), check.get("maximum")) if limit is not None]
    if check["metric"] == "frequency":
        return min((abs(1 / limit - 1 / check["value"]) for limit in limits if limit), default=math.inf)
    return min((abs(limit - check["value"]) for limit in limits), default=math.inf)


def _us(time_ns: float) -> str:
    return f"{time_ns / 1000:.3g} µs"


# Moved outputs

def _pads(run: GuestRun) -> dict[int, list[PadChange]]:
    found = defaultdict(list)
    for change in run.pads:
        found[change.gpio].append(change)
    return found


def _edges(run: GuestRun, levels: Mapping[Period, PadLevel]) -> dict[Entry, Kind]:
    """Every change that moves a pad up or down, if its unknown periods have these levels."""
    found = {}
    for gpio, changes in _pads(run).items():
        ranks = [_RANKS.get(change.assumed(levels.get(Period(gpio, number)))[0], _RELEASED) if number is not None else
                 _RANKS.get(change.drive, _RELEASED) for change, number in zip(changes, unknown_periods(changes), strict=True)]
        counts = defaultdict(int)
        for index, (before, after) in enumerate(pairwise(ranks), start=1):
            if before != after:
                direction = 1 if after > before else -1
                found[gpio, index] = (gpio, direction, bool(counts[direction] % 2))
                counts[direction] += 1
    return found


def _moved(run: GuestRun, moves: Mapping[Entry, int], shortest_ns: int = 0) -> GuestRun:
    """The run with some output changes moved, in ns. None overtakes another one of its pad, and the first states stay.

    A pulse that this would remove keeps the shortest length. With zero it is gone.
    """
    found = []
    for gpio, changes in _pads(run).items():
        last_ns = changes[0].at_ns
        found.append(changes[0])
        for index, change in enumerate(changes[1:], start=1):
            last_ns = max(change.at_ns + moves.get((gpio, index), 0), last_ns + shortest_ns)
            found.append(replace(change, at_ns=last_ns))
    return replace(run, pads=tuple(in_time(found)))


def _neighbours(run: GuestRun, edges: Mapping[Entry, Kind], error_ns: int) -> list[tuple[Kind, Kind]]:
    """Kinds of change that the error can bring into another order, because the second follows the first closely enough."""
    pads, found = _pads(run), set()
    changes = sorted((pads[gpio][index].at_ns, kind) for (gpio, index), kind in edges.items())
    for number, (at_ns, kind) in enumerate(changes, start=1):
        for later_ns, later in takewhile(lambda change, at_ns=at_ns: change[0] - at_ns < 2 * error_ns, changes[number:]):
            found |= {(kind, later)} | ({(later, kind)} if later_ns == at_ns else set())
    return sorted((one, other) for one, other in found if one != other)


def _named(kind: Kind) -> str:
    return f"{gpio_channel(kind[0])} {'rises' if kind[1] > 0 else 'falls'}"


def _ways(run: GuestRun, edges: Mapping[Entry, Kind], error_ns: int) -> Iterator[tuple[str, Move]]:
    """Moves of several kinds of change at once, and what to call them.

    A check can jump if two changes change places or a pulse vanishes. For that they have to move against each other. Close
    neighbours do so alone. Others may only meet on a net behind them, so every two kinds also do so together with the rest.
    """
    yield "all outputs come earlier", lambda _: -1
    yield "all outputs come later", lambda _: 1
    yield "all pulses are longer", lambda kind: -kind[1]
    yield "all pulses are shorter", lambda kind: kind[1]
    yield "every other pulse comes earlier and the rest later", lambda kind: -1 if kind[2] else 1
    yield "every other pulse comes later and the rest earlier", lambda kind: 1 if kind[2] else -1
    for gpio in sorted({gpio for gpio, _, _ in edges.values()}):
        yield f"{gpio_channel(gpio)} comes earlier and all other outputs later", lambda kind, gpio=gpio: -1 if kind[0] == gpio else 1
        yield f"{gpio_channel(gpio)} comes later and all other outputs earlier", lambda kind, gpio=gpio: 1 if kind[0] == gpio else -1
    for first, second in _neighbours(run, edges, error_ns):
        yield f"{_named(first)} later and {_named(second)} earlier", lambda kind, first=first, second=second: (kind == first) - (kind == second)


class Margins:
    """Judges loops again for the errors of their times, and stops at the first check that changes."""

    def __init__(self, loops: Loops, error_s: float):
        self._loops, self._error_ns = loops, math.ceil(error_s * NS)
        self._judged: list[Comparison] = []

    def judge(self, items: Iterable[Comparison], base: Comparison | None = None) -> None:
        """Judge closed loops, or what one closed loop, the base, does with other levels of its unknown pads.

        Such a level can move an input by less than the tolerance. The firmware did not hear of that, so its outputs can be
        off by as much more.
        """
        for item in items:
            if self._loops.reasons:
                return
            if not item.finished or self._known(item):
                continue
            self._judged.append(item)
            moves = shifts(base.closure.observation.events, item.closure.observation.events) if base else None
            error_ns = self._error_ns + max(map(abs, moves or ()), default=0)
            try:
                self._judge(item, error_ns)
            except SolverFailure as error:
                self._loops.add(0.0, f"nobody can say what the checks make of outputs that come {_us(error_ns)} earlier or later: {error}")

    def _known(self, item: Comparison) -> bool:
        """Whether a loop in which the chip does next to the same was judged like this. Then so does its circuit."""
        nearly_ns = _NEARLY * self._loops.limits.tolerance_ns
        acts, *others = ((loop.closure.run, loop.closure.inputs) for loop in (item, *self._judged))
        return any((other.variant.pads, other.variant.held) == (item.variant.pads, item.variant.held)
                   and math.isinf(acts_apart_ns(acts, its, nearly_ns)) for other, its in zip(self._judged, others, strict=True))

    def _judge(self, item: Comparison, error_ns: int) -> None:
        usual, edges = checks(item.closure), _edges(item.closure.run, item.variant.pads)
        for check in usual:
            margin_s = _time_margin(check)
            if margin_s is not None and margin_s * NS < 2 * error_ns:
                self._add(check, item, error_ns, f"it only holds for {_us(margin_s / 2 * NS)}")
        if self._loops.reasons or all("margin_s" in check for check in usual):
            return
        self._judge_at_once(item, usual, edges, error_ns)
        if not self._loops.reasons:
            self._judge_one_by_one(item, usual, edges, error_ns)

    def _judge_at_once(self, item: Comparison, usual: Sequence[dict], edges: Mapping[Entry, Kind], error_ns: int) -> None:
        """Several kinds of change at once, alike and against each other. A pulse that this removes is also tried at its shortest."""
        run, words = item.closure.run, {}
        for word, move in _ways(run, edges, error_ns):
            moves = {entry: error_ns * move(kind) for entry, kind in edges.items()}
            for shortest_ns in (0, 1):
                words.setdefault(_moved(run, moves, shortest_ns).pads, word)
        found = self._loops.rejudged(item, [replace(run, pads=pads) for pads in words])
        for word, moved in zip(words.values(), found, strict=True):
            for before, after in zip(usual, moved, strict=True):
                if before["status"] != after["status"] and not self._loops.reasons:
                    self._add(before, item, error_ns, f"it changes if {word}")

    def _judge_one_by_one(self, item: Comparison, usual: Sequence[dict], edges: Mapping[Entry, Kind], error_ns: int) -> None:
        """One kind of change at a time, both ways. What each of them does at most to the value of a check adds up."""
        effects = [0.0] * len(usual)
        moves = [dict.fromkeys((entry for entry, kind in edges.items() if kind == only), way)
                 for only in sorted({*edges.values()}) for way in (error_ns, -error_ns)]
        found = self._loops.rejudged(item, [_moved(item.closure.run, move) for move in moves])
        for both in zip(found[::2], found[1::2], strict=True):
            for index, (before, *moved) in enumerate(zip(usual, *both, strict=True)):
                if any(after["status"] != before["status"] for after in moved):
                    effects[index] = math.inf
                else:
                    effects[index] += max(abs(after.get("value", 0.0) - before.get("value", 0.0)) for after in moved)
        for check, effect in zip(usual, effects, strict=True):
            margin = abs(check.get("margin", math.inf))
            if effect and effect >= margin:
                self._add(check, item, error_ns, f"it only holds for {_us(error_ns * margin / effect)}" if math.isfinite(effect)
                          else "it changes with a single output")

    def _add(self, check: dict, item: Comparison, error_ns: int, why: str) -> None:
        where = "" if item is self._loops.nominal else f"in the loop with {item.variant.name} "
        self._loops.add(0.0, f"the check {check.get('name') or check['id']} has no margin for the {_us(error_ns)} to which every time is "
                             f"known: {where}{why}")
