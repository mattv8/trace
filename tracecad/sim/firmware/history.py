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
PadLevel = Literal["0", "Z", "1"]  # Low, released or high.
_PULL_TOWARDS = {"0": "D", "1": "U"}
_MAY_DRIVE = {"X": "01", "Z0": "0", "Z1": "1"}


_LATE_TOLERANCES, _LATE_SHARE = 4, 0.01


def matters_until_s(tolerance_s: float, horizon_s: float) -> float:
    """Up to when a loop can show something that truly comes before the end of its run. All of it is treated like the run."""
    return horizon_s + max(_LATE_TOLERANCES * tolerance_s, _LATE_SHARE * horizon_s)


def loop_ends_s(tolerance_s: float, horizon_s: float) -> float:
    """How long circuit and firmware go on. This is as much later again, so that an answer to what matters is in the loop."""
    return 2 * matters_until_s(tolerance_s, horizon_s) - horizon_s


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
        """Drive and pull if the pad is as near to this level as it can be while nobody can state it. Without one it is released."""
        if self.unknown is None:
            return self.drive, self.pull
        if level in ("0", "1") and level in _MAY_DRIVE.get(self.drive, ""):
            return level, self.pull
        return "Z", _PULL_TOWARDS.get(level, "N") if self.pull == "X" else self.pull


def possible_levels(records: Sequence[tuple[PadChange, int]], least_ns: float) -> tuple[PadLevel, ...]:
    """The levels that a pad can have in one period in which nobody can state it, from its records and how long each lasts.

    The lowest and the highest state that the records allow, and released if it is another one. If it differs from one of them
    for no longer than least_ns, it is left out: the errors of the times make and lose a pulse that short anyway.
    """
    ways = {level: [change.assumed(level) for change, _ in records] for level in ("0", "Z", "1")}

    def apart_ns(level: PadLevel) -> int:
        return sum(lasts for one, other, (_, lasts) in zip(ways[level], ways["Z"], records, strict=True) if one != other)

    lowest, highest = (level if ways[level] != ways["Z"] else "Z" for level in ("0", "1"))
    between = ("Z",) if min(apart_ns("0"), apart_ns("1")) > least_ns else ()
    return tuple(dict.fromkeys((lowest, *between, highest)))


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


class Rounds:
    """Compares each round of a loop with the one before it."""

    def __init__(self):
        self._pads: tuple[PadChange, ...] | None = None
        self._enables: list[InputEvent] = []

    def changed_s(self, run: GuestRun, inputs: Sequence[InputEvent]) -> float:
        """When the chip first acts on the circuit in another way than in the last round: through a pad or its current."""
        pads, enables = self._pads, self._enables
        self._pads, self._enables = run.pads, [event for event in inputs if event.channel == ENABLE]
        if pads is None:
            return 0.0
        found = (first_difference(pads, self._pads, 0), first_difference(enables, self._enables, 0))
        return min((difference.at_ns for difference in found if difference), default=math.inf) / NS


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


def shifts(old: Sequence[Event], new: Sequence[Event], end_ns: float = math.inf) -> list[int] | None:
    """How far each event of `old` moved, in its order, or None when the histories have different events before the end.

    After the end of the run one of them can have an event that the other one has not got to.
    """
    there, back = common_shifts(old, new), common_shifts(new, old)
    if any(shift is None and event.at_ns < end_ns for events, found in ((old, there), (new, back)) for event, shift in zip(events, found, strict=True)):
        return None
    return [shift for shift in there if shift is not None]


def history_digest(inputs: Sequence[InputEvent], pads: Sequence[PadChange], resets: Sequence[Reset] = ()) -> str:
    rows = [[event.at_ns, *event.track, *event.state] for event in (*inputs, *pads, *resets)]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
