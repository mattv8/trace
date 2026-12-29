"""What a valid chip, or the error of the solver, can settle in more than one way, and the loops that settle it.

Two inputs on the same ramp belong to different transistors, and one input can switch early on the
way up and late on the way down. So every fact is settled on its own, in all combinations with the
others. Between its extremes a chip sees the same edges at other times. Firmware can depend on those
times in ways that no extreme shows, so some chips in between are tried on top. That is a sample and
proves nothing about the others.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from itertools import combinations, product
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
class Found:
    """The level that the chip finds at an input when it starts, if the net then lies between the two switching points.

    The input stage was off before, so it can come up either way. An outcome is the level. Starts are counted from power-on.
    """

    channel: str
    start: int

    @property
    def outcomes(self) -> tuple[int, int]:
        return 0, 1

    def named(self, level: int) -> str:
        return f"{self.channel} found {'high' if level else 'low'} at start {self.start + 1}"

    def __str__(self) -> str:
        return f"the level of {self.channel} at start {self.start + 1}"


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


@dataclass(frozen=True, order=True)
class TripleOrder:
    """Relative guest ticks, plus which crossings sharing the reset tick are physically after reset."""

    ticks: tuple[int, int, int]
    after_reset: tuple[int, ...] = ()
    timing: str = ""

    def gap_probes(self):
        for a, b in combinations(range(max(self.ticks) + 1), 2):
            for label, direction in (("shortest", 1), ("longest", -1)):
                yield f"{label} gap {a + 1}–{b + 1}", a, b, direction


@dataclass(frozen=True)
class Triple:
    """One bounded group; its outcomes are joint placements, not independent pair choices."""

    changes: tuple[Change, Change, Change]
    outcomes: tuple[TripleOrder, ...]
    at_s: float = field(compare=False)

    def probes_gaps(self) -> bool:
        """Every proposed rank order includes both timing extremes for each gap."""
        found = set(self.outcomes)
        ranks = {TripleOrder(order.ticks, order.after_reset) for order in found}
        return bool(ranks) and ranks <= found and all(
            TripleOrder(order.ticks, order.after_reset, name) in found for order in ranks for name, *_ in order.gap_probes())

    def named(self, order: TripleOrder) -> str:
        groups = [" + ".join(f"{change.channel} #{change.number + 1}"
                             for change, rank in zip(self.changes, order.ticks, strict=True) if rank == tick)
                  for tick in range(max(order.ticks) + 1)]
        gated = ", ".join(f"{self.changes[i].channel} #{self.changes[i].number + 1}" for i in order.after_reset)
        timing = f", {order.timing}" if order.timing else ""
        return f"{' before '.join(groups)} at {self.at_s:.7g} s" + (f" ({gated} after reset)" if gated else "") + timing

    def __str__(self) -> str:
        return f"the order of three changes ({listed(change.channel for change in self.changes)}) at {self.at_s:.7g} s"


Fact = Switching | Found | Pair | Triple
Choice = float | Change | TripleOrder


@dataclass(frozen=True, order=True)
class Period:
    """A time during which nobody can state a pad, counted from power-on. It has one level for as long as it lasts."""

    gpio: int
    number: int

    def __str__(self) -> str:
        return f"the unknown level of gpio{self.gpio}" + (f", period {self.number + 1}" if self.number else "")


Entry = tuple[int, int]  # A GPIO, and the number of a change in what the circuit gets from its pad.


@dataclass(frozen=True)
class Variant:
    """How one loop settles what is not certain, and how fine its solver is.

    An input whose switching point stays open switches where the declaration assumes it, and an unknown pad without a
    level is released. During the spells, in ns, all outputs are held at one level, whatever the firmware does. The moves,
    in ns, make changes of the pads come later than they did. A state that they would remove lasts for shortest_ns.
    Margin variants are used for moved-pad comparisons, including those with no pad moves.
    """

    name: str
    settled: Mapping[Fact, Choice] = field(default_factory=dict)
    pads: Mapping[Period, PadLevel] = field(default_factory=dict)
    held: PadLevel | None = None
    spells: tuple[tuple[int, int], ...] = ()
    refined: bool = False
    moves: Mapping[Entry, int] = field(default_factory=dict)
    shortest_ns: int = 0
    margin: bool = False


_LEVELS: dict[PadLevel, str] = {"0": "low", "Z": "released", "1": "high"}
NOMINAL = Variant("declared")
REFINED = Variant("refined", refined=True)


def listed(names: Iterable[object], most: int = 6) -> str:
    """The names in one sentence, and how many more there are."""
    found = sorted({str(name) for name in names})
    shown = found[:most] + ([f"{len(found) - most} more"] if len(found) > most else [])
    return " and ".join([", ".join(shown[:-1]), shown[-1]] if len(shown) > 1 else shown)


def _settled(settled: Mapping[Fact, Choice]) -> Variant:
    return Variant(", ".join(fact.named(outcome) for fact, outcome in settled.items()), settled)


def settlings(base: Variant, facts: Collection[Fact]) -> Iterator[Variant]:
    """One variant for every combination of the outcomes of these facts, on top of what the base settles."""
    for outcomes in product(*(fact.outcomes for fact in facts)):
        chip = _settled({**base.settled, **dict(zip(facts, outcomes, strict=True))})
        yield replace(chip, name=", ".join(filter(None, (chip.name, _pads_named(base.pads)))), pads=base.pads)


def _pads_named(pads: Mapping[Period, PadLevel]) -> str:
    levels = defaultdict(list)
    for period in sorted(pads):
        levels[period.gpio].append(_LEVELS[pads[period]])
    return ", ".join(f"gpio{gpio} unknown as {', then as '.join(names)}" for gpio, names in levels.items())


def chips_between(facts: Iterable[Switching], periods: Iterable[Period], count: int) -> Iterator[Variant]:
    """Chips whose inputs switch at points spread over everything between the extremes, always the same ones.

    Each has levels of its own on the pads that nobody can state.
    """
    ordered, unknown = sorted(facts), sorted(periods)
    axes = [Axis(str(name), ()) for name in (*ordered, *unknown)]
    for shares in latin_hypercube(axes, count, seed=0) if ordered else ():
        chosen = dict(zip(ordered, shares, strict=False))
        pads = {period: [*_LEVELS][int(len(_LEVELS) * share)] for period, share in zip(unknown, shares[len(ordered):], strict=True)}
        for channel in {fact.channel for fact in ordered}:
            both = [Switching(channel, "falling"), Switching(channel, "rising")]
            if all(fact in chosen for fact in both):  # No input falls above the level at which it rises.
                chosen |= zip(both, sorted(chosen[fact] for fact in both), strict=True)
        chip = _settled(chosen)
        yield replace(chip, name=", ".join(filter(None, (chip.name, _pads_named(pads)))), pads=pads)


def pad_levels(base: Variant, periods: Mapping[Period, Iterable[PadLevel]]) -> Iterator[Variant]:
    """The base with every combination of levels in the periods in which nobody can state a pad."""
    ordered = sorted(periods)
    for levels in product(*(periods[period] for period in ordered)):
        pads = {**base.pads, **dict(zip(ordered, levels, strict=True))}
        yield Variant(f"{base.name}; {_pads_named(pads)}" if base.settled else _pads_named(pads), base.settled, pads)


def outputs_below_range(spells: tuple[tuple[int, int], ...]) -> list[Variant]:
    """A chip whose outputs all have one level while it is below its operating range."""
    return [Variant(f"all outputs {name} below its range", held=level, spells=spells) for level, name in (("0", "low"), ("1", "high"))]
