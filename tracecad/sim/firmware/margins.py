"""Whether the checks hold although no time in the result is exact.

The true time of a change is the one that the loop shows, plus the error that the finer solver's own loop shows for this
change, plus up to the tolerance that nobody sees. The finer loop shows errors that add up along a feedback, and how much
longer an emulated boot takes. What moves together there moves together here.

What nobody sees depends on the output, on its direction and on whether the change is an odd or an even one, and stays the same
during a run. To it comes what the firmware of a loop, or of the finer one, was not told: moves that were left when it closed,
and inputs that pass their undefined range so fast that no loop tries when other chips see them.

So every check is judged again, in every loop on which the verdict rests. First at the corrected times, to which the finer loop
points. Around these it has to hold for the worst sum of all that nobody sees. One that is made of times is compared with its
limits. For any other the pads move, drives and pulls: several kinds of change at once, to find what jumps, and then one kind at
a time, whose effects add up. To these comes what a finer solver changes of the value with the same outputs. The loop is closed
within the same error, so only the circuit has to be solved again.

The finer loop measures the errors of the nominal chip. It has to reach the same conclusion and may find no other fact, and
needs no margins of its own. The other loops take over the error of the same change.
"""

import math
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterator, Mapping, Sequence
from dataclasses import dataclass

from .chip import ChipBoundary, Kind, Step, moved
from .corner import Comparison, Loops, checks, other_edges
from .distances import Errors, shown_errors, too_small, whole_error
from .history import (
    ENABLE,
    NS,
    Doubt,
    GuestRun,
    PadChange,
    common_shifts,
    gpio_channel,
    shifts,
)
from .locate import SolverFailure
from .loop import Closure, Inconsistent
from .validity import spells_below_range
from .variants import Change, Entry, Variant, listed

# Metrics that are the time between two changes, or its inverse.
_TIMES = frozenset(("delay", "longest_above", "longest_below", "settling_time", "frequency"))
_DIRECTIONS = {1: "rises", -1: "falls", 0: "changes"}
_ALIKE = 0.005  # Two distances that differ by less than this share of the error are the same one.

Schedule = dict[int, list[Step]]  # By GPIO.
Move = Callable[[Kind], int]  # How many times the unseen error a kind of change comes later.
Edge = tuple[int, int]  # A GPIO, and when its pad changes in this loop, in ns.
Length = tuple[float, Edge | None, Edge | None]  # In seconds, and the changes between which it lies.


def largest_shown_s(loops: Loops, refined: Comparison, ratio: float) -> float:
    """The most that the finer solver's own loop shows any time to be off, as far as the two loops can be compared."""
    moves = [0]
    if refined.finished:
        nominal, finer = loops.nominal.closure, refined.closure
        moves += common_shifts(nominal.inputs, finer.inputs) + common_shifts(nominal.run.pads, finer.run.pads)
    return whole_error(max(abs(move) for move in moves if move is not None) / NS, ratio)


def finer_left_s(refined: Comparison, ratio: float) -> float:
    """What the firmware of the finer loop was not told when it closed, in full.

    Its pads follow the times that it was told and not those that its circuit then shows. So the finer loop can point beside the
    true time by that much.
    """
    return whole_error(refined.closure.left_ns / NS, ratio) if refined.finished else 0.0


def lone_changes(loops: Loops, refined: Comparison, known_s: float) -> Iterator[Doubt]:
    """Changes that only one of the two solvers' own loops has, if they can belong to the run.

    The checks were never asked about a run with the change and without it. How far such a change is off nobody shows, but no
    other one is off by more than known_to_s.
    """
    if not refined.finished:
        return
    end_ns = loops.limits.horizon_ns
    nominal, finer = loops.nominal.closure, refined.closure
    for who, own, other in (("nominal", nominal, finer), ("finer", finer, nominal)):
        for events, others in ((own.inputs, other.inputs), (own.run.pads, other.run.pads)):
            lone = next((event for event, shift in zip(events, common_shifts(events, others), strict=True)
                         if shift is None and event.at_ns - known_s * NS <= end_ns), None)
            if lone:
                name = gpio_channel(lone.gpio) if isinstance(lone, PadChange) else lone.channel
                yield Doubt(min(lone.at_ns, end_ns) / NS, (
                    f"only the {who} loop changes {name} at {lone.at_ns / NS:.9g} s. That can be {_us(known_s)} off, and the run ends at "
                    f"{end_ns / NS:.9g} s, so nobody can say whether the run has this change. The changes of a pin are matched one after the other, "
                    "so the two loops may already differ before"))


def untold_s(closure: Closure) -> float:
    """What the firmware of a closed loop was not told, all together."""
    return closure.left_ns / NS + closure.observation.view.passed_s


# Checks

def _lengths(check: dict) -> list[Length]:
    """How far a check that is made of times is from another verdict. Any other check has no such lengths.

    A check can state all of its `lengths`. Then it accounts for every pulse that an error makes or removes, and the circuit
    need not be solved again. One that only states the smallest, as `margin_s`, is solved at the corrected times.
    """
    if "lengths" in check:
        return check["lengths"]
    if "margin_s" in check:
        return [(check["margin_s"], None, None)]
    if check.get("metric") not in _TIMES or not check.get("value"):
        return []
    limits = [limit for limit in (check.get("minimum"), check.get("maximum")) if limit is not None]
    if check["metric"] == "frequency":
        return [(1 / limit - 1 / check["value"], None, None) for limit in limits if limit]
    return [(limit - check["value"], None, None) for limit in limits]


def _distances(check: dict) -> list[float]:
    """How far the value lies inside of each limit, below zero outside. Without limits only the margin is known."""
    value, limits = check.get("value"), (check.get("minimum"), check.get("maximum"))
    if value is None or limits == (None, None):
        return [check["margin"]] if "margin" in check else []
    return [way * (value - limit) for way, limit in zip((1, -1), limits, strict=True) if limit is not None]


def _lost(before: dict, after: dict) -> list[float]:
    """How much closer each limit is that decides the status, whether the value then comes out or in.

    A check can lose its value and keep its status, for example if what it measures now comes after the end of the run.
    """
    was, now = _distances(before), _distances(after)
    if len(was) != len(now):
        return [0.0] * len(was)
    return [max(0.0, abs(one) - abs(other)) if (one < 0) == (before["status"] == "fail") else 0.0 for one, other in zip(was, now, strict=True)]


def _frequency(check: dict) -> bool:
    return check.get("metric") == "frequency" and "lengths" not in check and "margin_s" not in check


def _period_change(first: dict, second: dict) -> float:
    """Cancel the common limit before subtraction. Its reciprocal can overflow or round away part of the change."""
    if not (_frequency(first) and _frequency(second)):
        return math.inf
    limits = (first.get("minimum"), first.get("maximum"))
    if limits == (None, None) or limits != (second.get("minimum"), second.get("maximum")):
        return math.inf
    if any(type(limit) not in (int, float) or not -math.inf < limit < math.inf for limit in limits if limit is not None):
        return math.inf
    a, b = first.get("value"), second.get("value")
    if any(type(rate) not in (int, float) or not 0 < rate < math.inf for rate in (a, b)):
        return math.inf
    before, after = 1 / a, 1 / b
    if not (0 < before < math.inf and 0 < after < math.inf):
        return math.inf
    return abs(before - after)


def _length_error(nominal: dict, finer: dict, ratio: float) -> float:
    if _frequency(nominal) or _frequency(finer):
        return whole_error(_period_change(nominal, finer), ratio)
    return _changed(lambda check: [length for length, *_ in _lengths(check)], nominal, finer, ratio)


def _changed(distances: Callable[[dict], list[float]], nominal: dict, finer: dict, ratio: float) -> float:
    """How far the distances of a check are off, as far as a finer solver with the same outputs shows it."""
    was, now = distances(nominal), distances(finer)
    if len(was) != len(now):
        return math.inf if "lengths" in nominal else 0.0
    largest = 0.0
    for one, other in zip(was, now, strict=True):
        if one == other == -math.inf and "lengths" in nominal and nominal["status"] == finer["status"] == "fail":
            # Both checks already failed for a missing counterpart. Still compare every other length.
            continue
        change = abs(one - other)
        if not math.isfinite(change):
            return math.inf
        largest = max(largest, whole_error(change, ratio))
    return largest


def _us(time_s: float) -> str:
    return f"{time_s * 1e6:.3g} µs"


# Moved pads

@dataclass(frozen=True)
class _Loop:
    """One loop, what its circuit got from the pads, and how far everything in it is off.

    corrected_ns is how much later each change of a pad truly comes, as far as the finer loop shows it, and around_ns how much
    earlier or later than that it can come.
    """

    item: Comparison
    usual: list[dict]
    boundary: ChipBoundary
    schedule: Schedule
    kinds: dict[Entry, Kind]
    changes: Errors[Change]
    pads: Errors[Edge]
    corrected_ns: dict[Entry, int]
    around_ns: dict[Entry, int]

    def moves(self, move: Move) -> dict[Entry, int]:
        return {entry: self.corrected_ns[entry] + move(kind) * self.around_ns[entry] for entry, kind in self.kinds.items()}

    def pads_after(self, moves: Mapping[Entry, int], shortest_ns: int) -> tuple:
        """What the circuit gets then."""
        return tuple(tuple(moved(steps, gpio, moves, shortest_ns)) for gpio, steps in self.schedule.items())


@dataclass(frozen=True)
class _Neighbours:
    """Two changes that the unseen error can bring into another order, and how far each of them can be off."""

    first: Kind
    second: Kind
    apart_ns: int
    first_around_ns: int
    second_around_ns: int


def _neighbours(loop: _Loop) -> Iterator[_Neighbours]:
    """Every two changes of different kinds of which the second follows the first closely enough."""
    changes = sorted((loop.schedule[gpio][number][0] + loop.corrected_ns[gpio, number], loop.around_ns[gpio, number], kind)
                     for (gpio, number), kind in loop.kinds.items())
    widest_ns = max((around_ns for _, around_ns, _ in changes), default=0)
    for number, (at_ns, own_ns, kind) in enumerate(changes):
        for index in range(number + 1, len(changes)):
            later_ns, its_ns, later = changes[index]
            if later_ns - at_ns >= own_ns + widest_ns:
                break
            if kind != later and later_ns - at_ns < own_ns + its_ns:
                yield _Neighbours(kind, later, later_ns - at_ns, own_ns, its_ns)


def _meetings(loop: _Loop) -> Iterator[tuple[str, tuple[Kind, Kind], dict[Entry, int]]]:
    """Every two close changes of different pads, moved to right before and right after each other. Each goes its share of the way.

    While two changes move against each other, the value of a check only goes one way until they meet, and one way after that.
    So it is largest or smallest at the ends of their errors, or right before or right after they meet, and nowhere else. Pairs
    of the same kinds that are as far apart, up to a small part of the error, meet together.
    """
    met = set()
    for pair in _neighbours(loop):
        together_ns = pair.first_around_ns + pair.second_around_ns
        alike = pair.first, pair.second, round(pair.apart_ns / (_ALIKE * together_ns))
        if pair.first[0] == pair.second[0] or alike in met:
            continue
        met.add(alike)
        for closer_ns, when in ((pair.apart_ns - 1, "right before"), (pair.apart_ns + 1, "right after")):
            if closer_ns > together_ns:
                continue
            later_ns = round(closer_ns * pair.first_around_ns / together_ns)
            ways = {pair.first: later_ns, pair.second: later_ns - closer_ns}
            yield (f"{_named(pair.first)} {when} {_named(pair.second)}", (pair.first, pair.second),
                   {entry: loop.corrected_ns[entry] + ways.get(kind, 0) for entry, kind in loop.kinds.items()})


def _named(kind: Kind) -> str:
    return f"{gpio_channel(kind[0])} {_DIRECTIONS[kind[1]]}"


def _ways(loop: _Loop) -> Iterator[tuple[str, Move]]:
    """Moves of several kinds of change at once, and what to call them.

    A check can jump if two changes change places or a pulse vanishes. For that they have to move against each other. Close
    neighbours do so alone. Others may only meet on a net behind them, so every two kinds also do so together with the rest.
    And a check of several pulses, such as the shortest one, may only change if they all get longer or shorter together.
    """
    yield "all outputs come earlier", lambda _: -1
    yield "all outputs come later", lambda _: 1
    for own in (1, -1):  # A change without a direction of its own goes with the rises once, and once with the falls.
        yield "all pulses are longer", lambda kind, own=own: -(kind[1] or own)
        yield "all pulses are shorter", lambda kind, own=own: kind[1] or own
    parts = {"every other pulse": lambda kind: kind[2]}
    parts |= {gpio_channel(gpio): lambda kind, gpio=gpio: kind[0] == gpio for gpio in sorted({gpio for gpio, _, _ in loop.kinds.values()})}
    for name, part in parts.items():
        rest = "the rest" if name == "every other pulse" else "all other outputs"
        yield f"{name} comes earlier and {rest} later", lambda kind, part=part: -1 if part(kind) else 1
        yield f"{name} comes later and {rest} earlier", lambda kind, part=part: 1 if part(kind) else -1
        yield f"{name} is longer and {rest} shorter", lambda kind, part=part: -kind[1] if part(kind) else kind[1]
        yield f"{name} is shorter and {rest} longer", lambda kind, part=part: kind[1] if part(kind) else -kind[1]
    close = [*_neighbours(loop)]
    for first, second in sorted({(pair.first, pair.second) for pair in close} | {(pair.second, pair.first) for pair in close if not pair.apart_ns}):
        yield f"{_named(first)} later and {_named(second)} earlier", lambda kind, first=first, second=second: (kind == first) - (kind == second)


class Margins:
    """Judges every loop on which the verdict rests by the same rules, and stops at the first reason."""

    def __init__(self, loops: Loops, refined: Comparison, solved_finer: Closure | None, ratio: float):
        """`refined` is the finer solver's own loop, and `solved_finer` its solution with the outputs of the nominal loop."""
        nominal, self._ratio, self._tolerance_s = loops.nominal.closure, ratio, loops.coupling["tolerance_s"]
        self._loops, self._nominal, self._finer = loops, nominal, refined.closure if refined.finished else nominal
        self._largest_shown_s, self.finer_left_s = largest_shown_s(loops, refined, ratio), finer_left_s(refined, ratio)
        self.known_to_s = self._largest_shown_s + self.finer_left_s + self._tolerance_s + untold_s(nominal)
        supply = loops.coupling["supply"]
        usual, finer = (spells_below_range(supply, closure.observation.view) for closure in (nominal, self._finer))
        self._spells_s = {one: whole_error((other - one) / NS, self._ratio) for spell, its in zip(usual, finer, strict=False)
                          for one, other in zip(spell, its, strict=True)} if len(usual) == len(finer) else {}
        usual_checks = checks(nominal)
        fixed = checks(solved_finer) if solved_finer else usual_checks
        both = [*zip(usual_checks, fixed, strict=True)]
        self._rates = {index: one for index, (one, other) in enumerate(both) if _frequency(one) or _frequency(other)}
        self._length_errors_s = [_length_error(*pair, self._ratio) for pair in both]
        self._value_errors = [_changed(_distances, *pair, self._ratio) if index not in self._rates or math.isfinite(self._length_errors_s[index])
                              else math.inf for index, pair in enumerate(both)]
        if self._rates:
            self._check_rates(fixed if solved_finer else [])
            self._check_rates(checks(self._finer) if refined.finished else [])
        self._judged: list[Variant] = []
        self._histories: set[Hashable] = set()  # What the circuits got that were judged, and how far that was off.

    def _check_rates(self, found: list[dict]) -> None:
        """Even an identical status or a reused pad schedule needs a comparable measurement."""
        for index, rate in self._rates.items():
            if index >= len(found) or not math.isfinite(_period_change(rate, found[index])):
                self._loops.add(0.0, f"the check {rate.get('name') or rate['id']} has no comparable frequency measurement")

    def judge(self, items: Sequence[Comparison], base: Comparison | None = None) -> None:
        """Judge loops by what they show, and by what the errors of their times can make of it.

        With a base, they are what this closed loop does with other levels of its unknown pads.
        """
        self._loops.judge(items)
        for item in items:
            if self._loops.reasons:
                return
            self._judged.append(item.variant)
            loop = self._prepared(item, base)
            try:
                self._judge(loop, replayed=base is None)
            except SolverFailure as error:
                self._loops.add(0.0, f"nobody can say what the checks make of outputs that come {_us(loop.pads.unseen_s)} earlier or later: {error}")

    def forgotten(self) -> list[Comparison]:
        """The loops on which the verdict rests and that nobody judged. There should be none."""
        return [item for item in self._loops.rests if item.variant not in self._judged]

    # How far a loop is off

    def _prepared(self, item: Comparison, base: Comparison | None) -> _Loop:
        """A loop with its errors. What nobody sees is the tolerance, and all that the firmware was not told.

        These are the moves that were left when this loop and the finer one closed, the inputs that pass their undefined range
        within the tolerance, and what another level of an unknown pad moves.
        """
        closure, view = item.closure, item.closure.observation.view
        moves = shifts(base.closure.observation.events, closure.observation.events, self._loops.limits.until_ns) if base else None
        untold = untold_s(closure) + max(map(abs, moves or ()), default=0) / NS
        boundary = self._loops.boundary(item.variant)
        schedule, kinds = boundary.schedule(closure.run), boundary.kinds(closure.run)
        self._all_moved(boundary, closure.run, schedule, kinds)
        unseen_s = self._tolerance_s + untold + self.finer_left_s
        unknown_s = self._largest_shown_s + unseen_s
        changes = Errors(unseen_s, unknown_s, shown_errors(view, self._nominal.observation.view, self._finer.observation.view, self._ratio))
        pads = Errors(unseen_s, unknown_s, self._shown_pads(item))
        times = {(gpio, number): (gpio, schedule[gpio][number][0]) for gpio, number in kinds}
        return _Loop(item, checks(closure), boundary, schedule, kinds, changes, pads,
                     {entry: round(pads.shown(edge) * NS) for entry, edge in times.items()},
                     {entry: math.ceil(pads.around(edge) * NS) for entry, edge in times.items()})

    def _shown_pads(self, item: Comparison) -> dict[Edge, float]:
        """How much later each change of a pad truly comes, as far as the finer loop shows it for the same one of the nominal loop."""
        def tracks(run: GuestRun) -> dict[int, list[PadChange]]:
            return {pin["gpio"]: [change for change in run.pads if change.gpio == pin["gpio"]] for pin in self._loops.coupling["pins"]}

        own, usual, finer = map(tracks, (item.closure.run, self._nominal.run, self._finer.run))
        found = {(gpio, at_ns): off_s for gpio in own for at_ns, off_s in self._spells_s.items()} if item.variant.held else {}
        for gpio in own:
            for change, one, other in zip(own[gpio], usual[gpio], finer[gpio], strict=False):
                if not change.state == one.state == other.state:
                    break
                found[gpio, change.at_ns] = whole_error((other.at_ns - one.at_ns) / NS, self._ratio)
        return found

    @staticmethod
    def _all_moved(boundary: ChipBoundary, run: GuestRun, schedule: Schedule, kinds: Mapping[Entry, Kind]) -> None:
        """Every change that a driver or a pull of the circuit has must be one that can be moved."""
        pads = {f"chip-{gpio_channel(gpio)}": {schedule[gpio][number][0] for own, number in kinds if own == gpio} for gpio in schedule}
        for driver in boundary.drivers(run, {str(gpio): {} for gpio in schedule}):
            if not {round(state["time_s"] * NS) for state in driver["states"][1:]} <= pads[driver["id"].removesuffix("-pull")]:
                raise Inconsistent(f"{driver['id']} changes at a time that no kind of change has")

    # Judgement

    def _judge(self, loop: _Loop, *, replayed: bool) -> None:
        """Judge one loop. If the firmware was replayed for it, its circuit is always solved at the corrected times.

        Only checks that state their margins do without circuits whose pads move. Without any check every event has to hold.
        """
        self._check_rates(loop.usual)
        timed = bool(loop.usual) and all("margin_s" in check for check in loop.usual)
        view = loop.item.closure.observation.view
        acts_s = sorted({change.at_ns / NS for change in loop.item.closure.run.pads} | {edge for on in view.on for edge in on}) if timed else None
        for doubt in too_small(loop.boundary, view, loop.changes, self._tolerance_s, acts_s):
            self._loops.add(doubt.start_s, f"{self._where(loop)}{doubt.text}")
        if timed:
            self._judge_end(loop)
        if self._loops.reasons or self._is_known(loop, replayed):
            return
        stated = timed and all("lengths" in check for check in loop.usual)
        corrected, *shortest = self._corrected(loop) if replayed or not stated else [loop.usual]
        for index, check in enumerate(loop.usual):
            for found in (corrected, *shortest):
                self._judge_lengths(loop, check, found[index], self._length_errors_s[index])
        met = self._judge_at_once(loop) if not (self._loops.reasons or timed) else []
        if not (self._loops.reasons or timed):
            self._judge_one_by_one(loop, corrected, met)

    def _judge_end(self, loop: _Loop) -> None:
        """A check that is not solved with moved outputs cannot say what an output does that truly comes on the other side of the end."""
        end_ns = self._loops.limits.horizon_ns
        for (gpio, number), around_ns in loop.around_ns.items():
            shown_ns = loop.schedule[gpio][number][0]
            truly_ns = shown_ns + loop.corrected_ns[gpio, number]
            if min(shown_ns, truly_ns - around_ns) <= end_ns <= max(shown_ns, truly_ns + around_ns):
                self._loops.add(shown_ns / NS, f"{self._where(loop)}{gpio_channel(gpio)} changes {_us(abs(shown_ns - end_ns) / NS)} from the end of the run, and "
                                               f"can be {_us((abs(truly_ns - shown_ns) + around_ns) / NS)} off, so the checks may or may not see it")

    def _is_known(self, loop: _Loop, replayed: bool) -> bool:
        """Whether a circuit that got the same, to the nanosecond and with the same errors, was judged like this."""
        enables = tuple(event for event in loop.item.closure.inputs if event.channel == ENABLE)
        off = tuple((*entry, loop.corrected_ns[entry], loop.around_ns[entry]) for entry in loop.kinds)
        history = tuple((gpio, *steps) for gpio, steps in loop.schedule.items()), enables, off, loop.pads.unseen_s
        # A loop whose firmware was replayed is judged by more than one that only has another circuit.
        known = {(True, history), (replayed, history)} & self._histories
        self._histories.add((replayed, history))
        return bool(known)

    def _corrected(self, loop: _Loop) -> list[list[dict]]:
        """The checks at the times to which the finer loop points. They have to say what the loop says.

        If a pulse is gone there, they are also asked with this pulse at its shortest.
        """
        if not any(loop.corrected_ns.values()):
            return [loop.usual]
        ways = {loop.pads_after(loop.corrected_ns, shortest_ns): (loop.corrected_ns, shortest_ns) for shortest_ns in (1, 0)}
        found = []
        for closure in self._loops.moved_circuits(loop.item, [*ways.values()][::-1]):
            self._holds(loop, closure, "every output comes when the finer loop shows it")
            found.append(checks(closure))
        return found

    def _judge_lengths(self, loop: _Loop, check: dict, corrected: dict, error_s: float) -> None:
        """Compare what is made of times with its limits, at the corrected times."""
        if _frequency(check) and not math.isfinite(error_s):
            self._add(check, loop, "the change in timing cannot be bounded")
            return
        stated = "lengths" in check
        everywhere_s = max((loop.pads.unseen_s, *(around_ns / NS for around_ns in loop.around_ns.values()))) if "margin_s" in check else loop.pads.unseen_s
        for (shown_s, start, end), (length_s, *_) in zip(_lengths(check), _lengths(check if stated else corrected), strict=False):
            truly_s = length_s + (loop.pads.shown(end) - loop.pads.shown(start) if stated else 0.0)
            needed_s = error_s + (sum(loop.pads.around(edge) for edge in (start, end) if edge) if start != end else
                                  2 * (loop.pads.unseen_s if stated else everywhere_s))
            if math.copysign(1, shown_s) * truly_s < needed_s:
                self._add(check, loop, f"it is {_us(abs(truly_s))} from a limit, and that is known to {_us(needed_s)}")

    def _judge_at_once(self, loop: _Loop) -> list[tuple[tuple[Kind, Kind], list[dict]]]:
        """Several kinds of change at once, alike and against each other. A pulse that this removes is also tried at its shortest.

        Returns the checks where two close changes meet.
        """
        words, meetings, met = {}, {}, []
        ways = [(word, loop.moves(move)) for word, move in _ways(loop)]
        for word, kinds, moves in _meetings(loop):
            ways.append((word, moves))
            meetings.setdefault(loop.pads_after(moves, 0), kinds)
        for word, moves in ways:
            for shortest_ns in (0, 1):
                words.setdefault(loop.pads_after(moves, shortest_ns), (word, (moves, shortest_ns)))
        solved = self._loops.moved_circuits(loop.item, [moved_by for _, moved_by in words.values()])
        for (pads, (word, _)), after in zip(words.items(), solved, strict=True):
            self._holds(loop, after, word)
            if self._loops.reasons:
                return []
            if pads in meetings:
                met.append((meetings[pads], checks(after)))
        return met

    def _judge_one_by_one(self, loop: _Loop, corrected: Sequence[dict], met: Sequence[tuple[tuple[Kind, Kind], list[dict]]]) -> None:
        """One kind of change at a time, both ways. What each of them takes at most from the distance to a limit adds up.

        To this comes what two close changes take where they meet, as far as it is more than the two take on their own.
        """
        kinds, found = sorted({*loop.kinds.values()}), []
        ways = [(only, way) for only in kinds for way in (1, -1)]
        solved = self._loops.moved_circuits(loop.item, [(loop.moves(lambda kind, only=only, way=way: way * (kind == only)), 0) for only, way in ways])
        for (only, way), after in zip(ways, solved, strict=True):
            self._holds(loop, after, f"{_named(only)} {'later' if way > 0 else 'earlier'}")
            if self._loops.reasons:
                return
            found.append(checks(after))
        for index, (before, error) in enumerate(zip(corrected, self._value_errors, strict=True)):
            lost = [_lost(before, after[index]) for after in found]
            lost_where_met = [(pair, _lost(before, after[index])) for pair, after in met]
            for position, distance in enumerate(map(abs, _distances(before))):
                alone = {kind: max(one[position], other[position]) for kind, one, other in zip(kinds, lost[::2], lost[1::2], strict=True)}
                further = defaultdict(float)
                for (first, second), its in lost_where_met:
                    further[first, second] = max(further[first, second], its[position] - alone[first] - alone[second])
                taken = error + sum(alone.values()) + sum(further.values())
                if taken and taken >= distance:
                    self._add(before, loop, f"it only holds for {_us(loop.pads.unseen_s * distance / taken)}")

    def _holds(self, loop: _Loop, after: Closure, word: str) -> None:
        """A moved circuit must show the same edges to the chip and the same status of every check.

        How much later the chip sees its edges does not matter.
        """
        other = other_edges(loop.item.closure, after, self._loops.limits.until_ns)
        if other and not self._loops.reasons:
            self._loops.add(0.0, f"{self._where(loop)}{listed(other)} may see other edges, because times can be {_us(loop.pads.unseen_s)} off: "
                                 f"they change if {word}{self._quick_answer(loop, other)}")
        moved = checks(after)
        self._check_rates(moved)
        for check, moved_check in zip(loop.usual, moved, strict=True):
            if check["status"] != moved_check["status"] and not self._loops.reasons:
                self._add(check, loop, f"it changes if {word}")

    @staticmethod
    def _quick_answer(loop: _Loop, channels: Sequence[str]) -> str:
        """Tell if an output follows an edge so soon that a moved one comes before the edge that it answers."""
        changes = sorted(loop.schedule[gpio][number][0] for gpio, number in loop.kinds)
        gaps_ns = [changes[index] - event.at_ns for event in loop.item.closure.inputs if event.channel in channels and event.at_ns
                   and (index := bisect_left(changes, event.at_ns)) < len(changes)]
        gap_s = min(gaps_ns, default=math.inf) / NS
        return f". An output changes only {_us(gap_s)} after such an edge, so it can come before what it answers" if gap_s < 2 * loop.pads.unseen_s else ""

    def _where(self, loop: _Loop) -> str:
        return "" if loop.item is self._loops.nominal else f"in the loop with {loop.item.variant.name} "

    def _add(self, check: dict, loop: _Loop, why: str) -> None:
        self._loops.add(0.0, f"the check {check.get('name') or check['id']} has no margin for times that are {_us(loop.pads.unseen_s)} off: "
                             f"{self._where(loop)}{why}")
