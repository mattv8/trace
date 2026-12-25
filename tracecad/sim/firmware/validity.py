"""What in a run nobody can vouch for, by the same rules for every run that a verdict rests on."""

import math
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Literal

from .chip import ChipView, Excursion, undeclared_states
from .history import NS, Doubt, GuestRun, Observation, PadChange, unknown_periods
from .variants import Period


@dataclass(frozen=True)
class UnknownState:
    """A time for which the emulator cannot state what a pad does, or whether a released pad is pulled."""

    period: Period
    what: Literal["drive", "pull"]
    start_s: float
    end_s: float
    accepted: bool
    records: tuple[tuple[PadChange, int], ...]  # Of the whole period, and how long each lasts, in ns.


def unknown_states(pins: Sequence[dict], run: GuestRun, until_s: float) -> Iterator[UnknownState]:
    """Every time up to here at which a declared state is not certain. Only an unknown drive needs an accepted length."""
    until_ns = round(until_s * NS)
    for pin in pins:
        changes = [change for change in run.pads if change.gpio == pin["gpio"] and change.at_ns < until_ns]
        ends = [change.at_ns for change in changes[1:]] + [until_ns] * bool(changes)
        numbers = unknown_periods(changes)
        records = defaultdict(list)
        for change, end_ns, number in zip(changes, ends, numbers, strict=True):
            records[number].append((change, end_ns - change.at_ns))
        for what, group in groupby(zip(changes, ends, numbers, strict=True), key=lambda item: item[0].unknown):
            spell = list(group)
            start_s, end_s, period = spell[0][0].at_ns / NS, spell[-1][1] / NS, Period(pin["gpio"], spell[0][2] or 0)
            if what == "drive" and "output" in pin:
                accepted = end_s - start_s <= pin.get("unknown", {}).get("longest_s", 0.0)
                yield UnknownState(period, what, start_s, end_s, accepted, tuple(records[period.number]))
            elif what == "pull" and "pull_ohm" in pin:
                yield UnknownState(period, what, start_s, end_s, True, tuple(records[period.number]))


@dataclass(frozen=True)
class Assumed:
    """A time below the operating range for which the declaration assumes that the chip keeps working, and the doubts
    that this answers."""

    spell: Excursion
    answers: tuple[str, ...]


def assumptions(supply: dict, view: ChipView, doubts: Iterable[Doubt] = ()) -> list[Assumed]:
    """The chip runs on for a moment while its supply falls, and is then switched off."""
    longest_s, low = supply.get("below_range", {}).get("longest_s", 0.0), supply["operating_v"][0]
    return [Assumed(item, tuple(sorted({doubt.text for doubt in doubts if doubt.execution and item.start_s <= doubt.start_s <= item.end_s})))
            for item in view.outside(*supply["operating_v"])
            if item.ends_off and item.extreme_v < low and item.end_s - item.start_s <= longest_s]


def spells_below_range(supply: dict, view: ChipView) -> tuple[tuple[int, int], ...]:
    """These times, in whole nanoseconds."""
    return tuple((math.floor(item.spell.start_s * NS), math.ceil(item.spell.end_s * NS)) for item in assumptions(supply, view))


def problems(coupling: dict, run: GuestRun, observation: Observation, own: Iterable[Doubt]) -> tuple[list[Doubt], list[Assumed]]:
    """Everything that makes this result unreliable, whatever its checks say, and what the declaration assumes about it.

    `own` are the doubts of the guest's adapter about what its emulator does not see.
    """
    supply, view = coupling["supply"], observation.view
    doubts = [doubt for doubt in (*view.doubts, *run.doubts, *own) if doubt.start_s < view.until_s]
    assumed = assumptions(supply, view, doubts)
    spells = [item.spell for item in assumed]
    found = [doubt for doubt in doubts
             if not (doubt.execution and any(spell.start_s <= doubt.start_s <= spell.end_s for spell in spells))]
    found += undeclared_states(coupling["pins"], run)
    if observation.resolution_s > coupling["tolerance_s"]:
        found.append(Doubt(observation.coarse_from_s, "the solver places an abrupt event less exactly than the tolerance"))
    low, high = supply["operating_v"]
    found += [Doubt(item.start_s, f"the chip runs outside its operating range of {low:g} to {high:g} V")
              for item in view.outside(low, high) if item not in spells]
    found += [Doubt(item.start_s, f"GPIO{item.period.gpio} has an unknown drive for longer than the declaration accepts")
              for item in unknown_states(coupling["pins"], run, view.until_s) if not item.accepted]
    return found, assumed
