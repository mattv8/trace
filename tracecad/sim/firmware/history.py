"""Event histories that an emulated chip and its circuit exchange, in integer nanoseconds from power-on."""

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

NS = 1_000_000_000  # In a second.
ENABLE = "enable"
DETECTOR = "detector"
Assumed = Literal["Z", "0", "1"]
_PULL_TOWARDS = {"Z": "N", "0": "D", "1": "U"}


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

    def assumed(self, level: Assumed) -> tuple[str, str]:
        """Drive and pull when unknown ones are `level`: Z leaves them out, 0 and 1 drive and pull that way."""
        drive = {"X": level, "Z0": "Z" if level == "Z" else "0", "Z1": "Z" if level == "Z" else "1"}.get(self.drive, self.drive)
        return drive, _PULL_TOWARDS[level] if self.unknown == "pull" else self.pull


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
    """Something neither simulator can decide, from start_s on. `covered` names the readings that bound it."""

    start_s: float
    text: str
    end_s: float | None = None
    covered: bool = False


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

    An abrupt event of the circuit, such as a comparator that flips, can come up to resolution_s too early.
    From coarse_from_s on that is more than the tolerance.
    """

    events: tuple[InputEvent, ...]
    view: object = None
    solution: object = None
    times: Sequence[float] = ()
    resolution_s: float = 0.0
    coarse_from_s: float = math.inf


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


def shifts(old: Sequence[Event], new: Sequence[Event]) -> list[int] | None:
    """How far each event of `old` moved, in its order, or None when the histories have different events."""
    old_tracks, new_tracks = _tracks(old), _tracks(new)
    if {track: [event.state for event in events] for track, events in old_tracks.items()} != {
            track: [event.state for event in events] for track, events in new_tracks.items()}:
        return None
    later = {track: iter(events) for track, events in new_tracks.items()}
    return [next(later[event.track]).at_ns - event.at_ns for event in old]


def history_digest(inputs: Sequence[InputEvent], pads: Sequence[PadChange], resets: Sequence[Reset] = ()) -> str:
    rows = [[event.at_ns, *event.track, *event.state] for event in (*inputs, *pads, *resets)]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
