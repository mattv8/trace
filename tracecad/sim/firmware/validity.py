"""What in a run nobody can vouch for, by the same rules for every run that a verdict rests on."""

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Literal

from .chip import ChipView, Excursion, undeclared_states
from .history import NS, Doubt, GuestRun, Observation


@dataclass(frozen=True)
class UnknownState:
    """A time for which the emulator cannot state what a pad does, or whether a released pad is pulled."""

    gpio: int
    what: Literal["drive", "pull"]
    start_s: float
    end_s: float
    accepted: bool


def unknown_states(pins: Sequence[dict], run: GuestRun, horizon_s: float) -> Iterator[UnknownState]:
    """Every time a declared state is not certain. Only an unknown drive needs an accepted length."""
    horizon_ns = round(horizon_s * NS)
    for pin in pins:
        changes = [change for change in run.pads if change.gpio == pin["gpio"]]
        ends = [change.at_ns for change in changes[1:]] + [horizon_ns] * bool(changes)
        for what, group in groupby(zip(changes, ends, strict=True), key=lambda item: item[0].unknown):
            spell = list(group)
            start_s, end_s = spell[0][0].at_ns / NS, spell[-1][1] / NS
            if what == "drive" and "output" in pin:
                accepted = end_s - start_s <= pin.get("unknown", {}).get("longest_s", 0.0)
                yield UnknownState(pin["gpio"], what, start_s, end_s, accepted)
            elif what == "pull" and "pull_ohm" in pin:
                yield UnknownState(pin["gpio"], what, start_s, end_s, True)


def _below_range(supply: dict, excursion: Excursion) -> bool:
    """Whether the declaration accepts it: the chip runs on for a moment while its supply falls, and is then reset."""
    longest_s = supply.get("below_range", {}).get("longest_s", 0.0)
    return excursion.ends_off and excursion.extreme_v < supply["operating_v"][0] and excursion.end_s - excursion.start_s <= longest_s


def spells(supply: dict, view: ChipView) -> tuple[tuple[int, int], ...]:
    """The accepted times below the operating range, in ns. What the pads then do is unknown."""
    return tuple((math.floor(item.start_s * NS), math.ceil(item.end_s * NS)) for item in view.outside
                 if _below_range(supply, item))


def problems(coupling: dict, run: GuestRun, observation: Observation, horizon_s: float, *, late_ns: float = 0.0) -> list[Doubt]:
    """Everything that makes this result unreliable, whatever its checks say.

    A doubt about the switching of an input is not among them: loops with its other valid outcomes settle it. Neither
    is one about what the chip executes on its way to an accepted reset, because its pads then count as unknown. In this
    run the chip can have switched off late_ns after the circuit says so.
    """
    supply, view = coupling["supply"], observation.view
    below = spells(supply, view)
    found = [doubt for doubt in (*view.doubts, *run.doubts) if not doubt.channel
             and not (doubt.execution and any(start <= doubt.start_s * NS <= end + late_ns for start, end in below))]
    found += undeclared_states(coupling["pins"], run)
    if observation.resolution_s > coupling["tolerance_s"]:
        found.append(Doubt(observation.coarse_from_s, "the solver places an abrupt event less exactly than the tolerance"))
    low, high = supply["operating_v"]
    found += [Doubt(item.start_s, f"the chip runs outside its operating range of {low:g} to {high:g} V")
              for item in view.outside if not _below_range(supply, item)]
    found += [Doubt(item.start_s, f"GPIO{item.gpio} has an unknown drive for longer than the declaration accepts")
              for item in unknown_states(coupling["pins"], run, horizon_s) if not item.accepted]
    return found
