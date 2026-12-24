"""What a valid chip, or the error of the solver, can settle in more than one way, and the loops that settle it.

Two inputs on the same ramp belong to different transistors, and one input can switch early on the
way up and late on the way down. So every fact is settled on its own, in all combinations with the
others. Between its extremes a chip sees the same edges at other times. Firmware can depend on those
times in ways that no extreme shows, so some chips in between are tried on top. That is a sample and
proves nothing about the others.
"""

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import product
from typing import Literal

from ..study.designs import latin_hypercube
from ..study.space import Axis
from .history import PadLevel

Direction = Literal["falling", "rising"]


@dataclass(frozen=True, order=True)
class Switching:
    """An input may switch in this direction anywhere between its guaranteed levels.

    An outcome is a share of the way from the low level to the high one.
    """

    channel: str
    direction: Direction

    @property
    def outcomes(self) -> tuple[float, float]:
        """The earliest and the latest."""
        return (0.0, 1.0) if self.direction == "rising" else (1.0, 0.0)

    def named(self, share: float) -> str:
        extremes = dict(zip(self.outcomes, ("early", "late"), strict=True))
        return f"{self.channel} {self.direction} {extremes.get(share) or f'at {100 * share:.0f} %'}"

    def __str__(self) -> str:
        return f"the level at which {self.channel} {'rises' if self.direction == 'rising' else 'falls'}"


@dataclass(frozen=True, order=True)
class Change:
    """One change of a channel, counted from power-on, also while the chip is off."""

    channel: str
    number: int


@dataclass(frozen=True)
class Pair:
    """Two changes too close for the solver to order. An outcome is the one that comes first."""

    one: Change
    two: Change
    at_s: float = field(compare=False)

    @property
    def outcomes(self) -> tuple[Change, Change]:
        return self.one, self.two

    def other(self, change: Change) -> Change:
        return self.two if change == self.one else self.one

    def named(self, first: Change) -> str:
        return f"{first.channel} before {self.other(first).channel} at {self.at_s:.7g} s"

    def __str__(self) -> str:
        return f"the order of {self.one.channel} and {self.two.channel} at {self.at_s:.7g} s"


Fact = Switching | Pair


@dataclass(frozen=True)
class Variant:
    """How one loop settles what is not certain, and how fine its solver is.

    An input whose switching point stays open switches where the declaration assumes it, and an unknown pad without a
    level is released. During the spells, in ns, a pad with a level has that level whatever the firmware does.
    """

    name: str
    settled: Mapping[Fact, float | Change] = field(default_factory=dict)
    pads: Mapping[int, PadLevel] = field(default_factory=dict)
    spells: tuple[tuple[int, int], ...] = ()
    refined: bool = False


NOMINAL = Variant("declared")
REFINED = Variant("refined", refined=True)


def listed(names: Iterable[object], most: int = 6) -> str:
    """The names in one sentence, and how many more there are."""
    found = sorted({str(name) for name in names})
    shown = found[:most] + ([f"{len(found) - most} more"] if len(found) > most else [])
    return " and ".join([", ".join(shown[:-1]), shown[-1]] if len(shown) > 1 else shown)


def _settled(settled: Mapping[Fact, float | Change]) -> Variant:
    return Variant(", ".join(fact.named(outcome) for fact, outcome in settled.items()), settled)


def settlings(base: Variant, facts: Collection[Fact]) -> Iterator[Variant]:
    """One variant for every combination of the outcomes of these facts, on top of what the base settles."""
    for outcomes in product(*(fact.outcomes for fact in facts)):
        yield _settled({**base.settled, **dict(zip(facts, outcomes, strict=True))})


def chips_between(facts: Iterable[Switching], count: int) -> Iterator[Variant]:
    """Chips whose inputs switch at points spread over everything between the extremes, always the same ones."""
    ordered = sorted(facts)
    for shares in latin_hypercube([Axis(str(fact), ()) for fact in ordered], count, seed=0) if ordered else ():
        chosen = dict(zip(ordered, shares, strict=True))
        for channel in {fact.channel for fact in ordered}:
            both = [Switching(channel, "falling"), Switching(channel, "rising")]
            if all(fact in chosen for fact in both):  # No input falls above the level at which it rises.
                chosen |= zip(both, sorted(chosen[fact] for fact in both), strict=True)
        yield _settled(chosen)


def pad_levels(base: Variant, gpios: Iterable[int]) -> Iterator[Variant]:
    """The base with every combination of levels on the pads that nobody can state."""
    ordered = sorted(gpios)
    for levels in product("01", repeat=len(ordered)):
        pads = dict(zip(ordered, levels, strict=True))
        names = ", ".join(f"gpio{gpio} unknown as {'high' if level == '1' else 'low'}" for gpio, level in pads.items())
        yield Variant(f"{base.name}; {names}" if base.settled else names, base.settled, pads)


def outputs_below_range(gpios: Iterable[int], spells: tuple[tuple[int, int], ...]) -> list[Variant]:
    """A chip whose outputs all have one level while it is below its operating range."""
    return [Variant(f"all outputs {name} below its range", pads=dict.fromkeys(gpios, level), spells=spells)
            for level, name in (("0", "low"), ("1", "high"))]
