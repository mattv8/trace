"""Event histories that an emulated chip and its circuit exchange, in integer nanoseconds from power-on."""

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Literal

NS = 1_000_000_000  # In a second.
ENABLE = "enable"
DETECTOR = "detector"
PadLevel = Literal["0", "1"]
_PULL_TOWARDS = {"0": "D", "1": "U"}


def gpio_channel(gpio: int) -> str:
    return f"gpio{gpio}"


@dataclass(frozen=True)
class InputEvent:
    """What the circuit does to the chip: a new value on one channel.

    ENABLE is 1 while the chip is on. DETECTOR is the number of brown-out detector
    levels the supply is above. A GPIO channel is the digital level of that pin.
    """

    at_ns: int
    channel: str
    value: int

    @property
    def track(self) -> tuple:
        return (self.channel,)

    @property
    def state(self) -> tuple:
        return (self.value,)


@dataclass(frozen=True)
class PadChange:
    """What the chip does to the circuit: a new state of one pad.

    Z is released and X is unknown. Z0 and Z1 are partly known: released, or driven to that level.
    """

    at_ns: int
    gpio: int
    drive: Literal["0", "1", "Z", "X", "Z0", "Z1"]
    pull: Literal["N", "U", "D", "X"]

    @property
    def track(self) -> tuple:
        return (self.gpio,)

    @property
    def state(self) -> tuple:
        return self.drive, self.pull

    @property
    def unknown(self) -> Literal["drive", "pull"] | None:
        """What nobody can state about the pad. A pull does not matter while the pad is driven."""
        if self.drive in ("X", "Z0", "Z1"):
            return "drive"
        return "pull" if (self.drive, self.pull) == ("Z", "X") else None

    def assumed(self, level: PadLevel | None) -> tuple[str, str]:
        """Drive and pull when unknown ones go to `level`. Without a level they are left out."""
        if self.unknown == "drive":
            driven = level if self.drive == "X" else self.drive[1]
            return (driven if level else "Z"), self.pull
        if self.unknown == "pull":
            return self.drive, _PULL_TOWARDS[level] if level else "N"
        return self.drive, self.pull


def unknown_periods(changes: Iterable[PadChange]) -> list[int | None]:
    """For every change of one pad the number of the period in which nobody can state it, or nothing if anybody can."""
    found, number, unknown = [], -1, False
    for change in changes:
        number += change.unknown is not None and not unknown
        unknown = change.unknown is not None
        found.append(number if unknown else None)
    return found


@dataclass(frozen=True)
class Reset:
    at_ns: int
    origin: str
    cause: str
    scope: str

    @property
    def track(self) -> tuple:
        return ("reset",)

    @property
    def state(self) -> tuple:
        return self.origin, self.cause, self.scope


@dataclass(frozen=True)
class Doubt:
    """Something neither simulator can decide, from start_s on. The same cause always has the same text.

    A doubt about what the chip executes says no more than that its supply is too low, and it ends with the next reset.
    """

    start_s: float
    text: str
    execution: bool = False


@dataclass(frozen=True)
class GuestRun:
    pads: tuple[PadChange, ...]
    resets: tuple[Reset, ...] = ()
    doubts: tuple[Doubt, ...] = ()
    evidence: dict = field(default_factory=dict)
    serial: bytes = b""


@dataclass(frozen=True)
class Observation:
    """The input events that a circuit solution causes, how the chip saw them, and the solution itself.

    The circuit is solved a little further than the run lasts, to find the events around its end. `solution` stops at end_s.
    `pads` are the outputs it was made with.

    An abrupt event of the circuit, such as a comparator that flips, can come up to resolution_s too early.
    From coarse_from_s on that is more than the solver was asked for.
    """

    events: tuple[InputEvent, ...]
    view: object = None
    solution: object = None
    times: Sequence[float] = ()
    resolution_s: float = 0.0
    coarse_from_s: float = math.inf
    pads: tuple[PadChange, ...] = ()
    end_s: float = math.nan


Event = InputEvent | PadChange | Reset


def in_time[E: Event](events: Iterable[E]) -> list[E]:
    """Sort by time and channel. Several events of one channel in one nanosecond keep their order."""
    return sorted(events, key=lambda event: (event.at_ns, event.track))


@dataclass(frozen=True)
class Difference:
    """The first time two histories disagree. `observed` is true when the newer one has an event there."""

    at_ns: int
    observed: bool


def _tracks(events: Iterable[Event]) -> dict[tuple, list[Event]]:
    tracks = defaultdict(list)
    for event in events:
        tracks[event.track].append(event)
    return tracks


def first_difference(old: Sequence[Event], new: Sequence[Event], tolerance_ns: float) -> Difference | None:
    """Compare per channel, so events of different channels at nearly the same time may swap."""
    old_tracks, new_tracks = _tracks(old), _tracks(new)
    found = []
    for track in old_tracks.keys() | new_tracks.keys():
        before, after = old_tracks[track], new_tracks[track]
        same = 0
        for one, other in zip(before, after, strict=False):
            if one.state != other.state or abs(one.at_ns - other.at_ns) > tolerance_ns:
                break
            same += 1
        old_ns = before[same].at_ns if same < len(before) else math.inf
        new_ns = after[same].at_ns if same < len(after) else math.inf
        if min(old_ns, new_ns) < math.inf:
            found.append(Difference(int(min(old_ns, new_ns)), new_ns <= old_ns))
    if not found:
        return None
    at_ns = min(difference.at_ns for difference in found)
    return Difference(at_ns, any(difference.observed for difference in found if difference.at_ns == at_ns))


def _order(one: Event, other: Event) -> int:
    return (one.at_ns > other.at_ns) - (one.at_ns < other.at_ns)


def first_disorder(old: Sequence[Event], new: Sequence[Event], before_ns: float) -> tuple[int, int] | None:
    """When the first two events that both histories have, but in different orders, begin and end.

    Events are matched per channel, up to before_ns. Those of one nanosecond come together, which is an order of its own:
    what a chip finds when it starts is no change to it.
    """
    old_tracks, new_tracks = _tracks(old), _tracks(new)
    pairs = [pair for track in old_tracks for pair in zip(old_tracks[track], new_tracks[track], strict=False)
             if max(event.at_ns for event in pair) < before_ns]
    pairs.sort(key=lambda pair: (pair[0].at_ns, pair[0].track))
    for (one, new_one), (other, new_other) in pairwise(pairs):
        if _order(one, other) != _order(new_one, new_other):
            times = [event.at_ns for event in (one, new_one, other, new_other)]
            return min(times), max(times)
    return None


Acts = tuple[GuestRun, Sequence[InputEvent]]  # What a chip does, and the inputs that it does it for.


def acts_apart_ns(one: Acts, other: Acts, tolerance_ns: float) -> float:
    """When a chip first acts on its circuit in another way: through a pad, or through its supply current."""
    pads, currents = zip(*((run.pads, [event for event in inputs if event.channel == ENABLE]) for run, inputs in (one, other)), strict=True)
    found = (first_difference(*pads, tolerance_ns), first_difference(*currents, tolerance_ns))
    return min((difference.at_ns for difference in found if difference), default=math.inf)


class Rounds:
    """Compares each round of a loop with the one before it."""

    def __init__(self):
        self._last: Acts | None = None

    def changed_s(self, run: GuestRun, inputs: Sequence[InputEvent]) -> float:
        """When the chip first acts in another way than in the last round."""
        last, self._last = self._last, (run, inputs)
        return acts_apart_ns(last, self._last, 0) / NS if last else 0.0


def common_shifts(old: Sequence[Event], new: Sequence[Event]) -> list[int | None]:
    """How far each event of `old` moved, in its order, up to where its channel has other events in the two histories."""
    later = {track: iter(events) for track, events in _tracks(new).items()}
    parted, found = set(), []
    for event in old:
        other = next(later.get(event.track, iter(())), None)
        if other is None or other.state != event.state:
            parted.add(event.track)
        found.append(None if event.track in parted else other.at_ns - event.at_ns)
    return found


def shifts(old: Sequence[Event], new: Sequence[Event]) -> list[int] | None:
    """How far each event of `old` moved, in its order, or None when the histories have different events."""
    found = common_shifts(old, new)
    return None if len(old) != len(new) or None in found else found


def history_digest(inputs: Sequence[InputEvent], pads: Sequence[PadChange], resets: Sequence[Reset] = ()) -> str:
    rows = [[event.at_ns, *event.track, *event.state] for event in (*inputs, *pads, *resets)]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
