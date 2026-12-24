"""What nobody can state about one loop, and the loops that try its other valid outcomes.

Two inputs on the same ramp belong to different transistors, and one input can switch early on the
way up and late on the way down. So the extremes of all inputs and pads are tried in all
combinations. Between its extremes a chip switches at other times, but it sees the same edges,
unless the net turns around there. Then one chip is tried for every way to take these turns.
Firmware can also depend on those times in ways that no extreme shows, so some chips in between
are tried on top. That is a sample and proves nothing about the others.
"""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import pairwise, product
from typing import Literal

from ..study.designs import latin_hypercube
from ..study.space import Axis
from .chip import ChipView
from .history import GuestRun, PadLevel
from .levels import RIPPLE

Direction = Literal["rising", "falling"]
# Where an input switches first and last, as a share of the way from its guaranteed low level to the high one.
_EXTREMES: dict[Direction, dict[float, str]] = {"rising": {0.0: "early", 1.0: "late"}, "falling": {1.0: "early", 0.0: "late"}}


@dataclass(frozen=True)
class Switching:
    """An input that may switch in this direction anywhere between its guaranteed levels.

    With a share, the net turns around there: a chip that switches below it sees other edges than one that switches above.
    """

    channel: str
    direction: Direction
    turn: float | None = None

    def like(self, other: "Switching") -> bool:
        if (self.channel, self.direction) != (other.channel, other.direction):
            return False
        return self.turn == other.turn if None in (self.turn, other.turn) else abs(self.turn - other.turn) < RIPPLE


@dataclass(frozen=True)
class Variant:
    """How one loop takes what is not certain, and how fine its solver is.

    An input without a share switches where the declaration assumes it, and an unknown pad without a level is released.
    During the spells, in ns, the chip is outside its operating range, so its pads count as unknown.
    """

    name: str
    switching: Mapping[tuple[str, Direction], float] = field(default_factory=dict)
    pads: Mapping[int, PadLevel] = field(default_factory=dict)
    spells: tuple[tuple[int, int], ...] = ()
    refined: bool = False


NOMINAL = Variant("declared")
REFINED = Variant("refined", refined=True)


def uncertain_switching(view: ChipView, run: GuestRun, tolerance_s: float) -> set[Switching]:
    """Inputs whose switching point matters in this run.

    That is, they stay between their guaranteed levels for longer than the tolerance, or do not pass straight from one to
    the other.
    """
    found = set()
    for channel, visit in view.bands:
        if visit.undecided or visit.end_s - visit.start_s > tolerance_s:
            found |= {Switching(channel, "rising")} if visit.rises else set()
            found |= {Switching(channel, "falling")} if visit.falls else set()
        found |= {Switching(channel, "rising", share) for share in visit.peaks}
        found |= {Switching(channel, "falling", share) for share in visit.valleys}
    for doubt in (*view.doubts, *run.doubts):
        if doubt.channel:
            found |= {Switching(doubt.channel, "rising"), Switching(doubt.channel, "falling")}
    return found


def merged(known: Iterable[Switching], found: Iterable[Switching]) -> list[Switching]:
    """What is known, and what is really new."""
    result = list(known)
    for item in sorted(found, key=lambda item: (item.channel, item.direction, item.turn or 0.0)):
        if not any(item.like(other) for other in result):
            result.append(item)
    return result


def _between(peaks: Iterable[float], valleys: Iterable[float]) -> list[tuple[float, float]]:
    """A falling and a rising point for every way to take the turns of a net that the extremes do not stand for.

    An input notices a peak if it rises below it, and a valley if it falls above it. It never falls above where it rises.
    """
    rises, falls = (list(enumerate(pairwise([0.0, *sorted(turns), 1.0]))) for turns in (peaks, valleys))
    extremes = {(0, 0), (len(falls) - 1, len(rises) - 1), (0, len(rises) - 1)}
    found = []
    for (number, (valley, next_valley)), (count, (peak, next_peak)) in product(falls, rises):
        if valley < next_peak and (number, count) not in extremes:
            rising = (max(peak, valley) + next_peak) / 2
            found.append(((valley + min(next_valley, rising)) / 2, rising))
    return found


def _points(channel: str, facts: Iterable[Switching]) -> list[dict[tuple[str, Direction], float]]:
    """The switching points to try for one input."""
    turns: dict[Direction, list[float]] = {"falling": [], "rising": []}
    directions = sorted({fact.direction for fact in facts})
    for fact in facts:
        if fact.turn is not None:
            turns[fact.direction].append(fact.turn)
    found = [{(channel, direction): share for direction, share in zip(directions, shares, strict=True)}
             for shares in product(*(_EXTREMES[direction] for direction in directions))]
    return found + [{(channel, "falling"): falling, (channel, "rising"): rising}
                    for falling, rising in _between(turns["rising"], turns["falling"])]


def _switched(points: Mapping[tuple[str, Direction], float]) -> Variant:
    """The variant whose inputs switch at these points."""
    names = (f"{channel} {direction} {_EXTREMES[direction].get(share) or f'at {100 * share:.0f} %'}"
             for (channel, direction), share in points.items())
    return Variant(", ".join(names), points)


def switching_variants(facts: Iterable[Switching]) -> Iterator[Variant]:
    """One variant for every combination of the switching points to try. There can be far too many to list."""
    by_channel: dict[str, list[Switching]] = {}
    for fact in sorted(facts, key=lambda fact: fact.channel):
        by_channel.setdefault(fact.channel, []).append(fact)
    for chosen in product(*(_points(channel, items) for channel, items in by_channel.items())):
        yield _switched({point: share for choice in chosen for point, share in choice.items()})


def chips_between(facts: Iterable[Switching], count: int) -> list[Variant]:
    """Chips whose inputs switch at points spread over everything between the extremes, always the same ones."""
    points = sorted({(fact.channel, fact.direction) for fact in facts})
    axes = [Axis(f"{channel} {direction}", ()) for channel, direction in points]
    found = []
    for shares in latin_hypercube(axes, count, seed=0):
        chosen = dict(zip(points, shares, strict=True))
        for channel in {channel for channel, _ in points if {(channel, "falling"), (channel, "rising")} <= chosen.keys()}:
            ends = sorted((chosen[channel, "falling"], chosen[channel, "rising"]))
            chosen[channel, "falling"], chosen[channel, "rising"] = ends
        found.append(_switched(chosen))
    return found


def pad_variants(gpios: Iterable[int], spells: tuple[tuple[int, int], ...]) -> list[Variant]:
    """One variant for every combination of levels of the pads that nobody can state."""
    ordered = sorted(gpios)
    return [Variant(", ".join(f"gpio{gpio} unknown as {'high' if level == '1' else 'low'}" for gpio, level in zip(ordered, levels, strict=True)),
                    pads=dict(zip(ordered, levels, strict=True)), spells=spells)
            for levels in product("01", repeat=len(ordered))]
