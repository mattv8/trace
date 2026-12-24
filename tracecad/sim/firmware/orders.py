"""Other orders in which a chip could have seen events that are too close for the solver to order.

An event time is only as good as the solver. When two inputs change within less than its error,
nobody knows which one came first, and firmware can depend on that. So the guest also runs with
every other order, and its answer must stay the same.
"""

import math
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace

from .chip import ChipView, Exchange
from .history import DETECTOR, ENABLE, NS, InputEvent


@dataclass(frozen=True)
class _Unit:
    """Events that belong together: one change of an input, or a start with everything the chip then finds.

    Changes with the same source have a certain order. The supply is the source of its detector and of a power loss.
    """

    source: str
    at_ns: int
    events: tuple[InputEvent, ...]

    @property
    def enable(self) -> int | None:
        """1 if the chip starts with it, 0 if the chip switches off."""
        first = self.events[0]
        return first.value if first.channel == ENABLE else None

    def moved_to(self, at_ns: int) -> "_Unit":
        return replace(self, at_ns=at_ns, events=tuple(replace(event, at_ns=at_ns) for event in self.events))


@dataclass(frozen=True)
class OtherOrder:
    """A history with some events in another order, and how far that moved any of them.

    Its answer must be that of the closed loop or, around the end of an on-time, that of the `unaware` chip: one that
    noticed none of these events. Such a chip and the one it is compared with stay on for as long as the solver allows.
    """

    events: tuple[InputEvent, ...]
    moved_ns: int
    start_s: float
    channels: tuple[str, ...]
    unaware: tuple[InputEvent, ...] | None = None


def _units(exchanges: Iterable[Exchange], powered: Iterable[tuple[float, float]], slack_ns: float) -> list[_Unit]:
    """The changes in time order. What a chip finds at its start moves with the start, unless it is as new as that.

    The values at time zero are no changes.
    """
    by_supply = {moment for spell in powered for moment in spell}
    changes = [item for item in exchanges if item.crossing]
    found = []
    for item in changes:
        channel = item.event.channel
        if item.since_s is None:
            settled = [other.event for other in changes if other.since_s is not None and other.time_s == item.time_s
                       and (item.time_s - other.since_s) * NS > slack_ns] if channel == ENABLE else []
            source = DETECTOR if channel == ENABLE and item.time_s in by_supply else channel
            found.append(_Unit(source, item.event.at_ns, (item.event, *settled)))
        elif (item.time_s - item.since_s) * NS <= slack_ns:
            found.append(_Unit(channel, item.event.at_ns, (item.event,)))
    # A value that is new at the start came just before it.
    return sorted(found, key=lambda unit: (unit.at_ns, unit.enable == 1))


def _by_source(units: Iterable[_Unit]) -> dict[str, list[_Unit]]:
    tracks = defaultdict(list)
    for unit in units:
        tracks[unit.source].append(unit)
    return tracks


def _clusters(units: Sequence[_Unit], slack_ns: float) -> Iterator[list[_Unit]]:
    """Runs of units that follow each other within the slack while the chip stays on, and have more than one source."""
    clusters: list[list[_Unit]] = []
    last_ns = -math.inf
    for unit in units:
        if unit.enable == 0:
            last_ns = -math.inf
            continue
        if unit.at_ns - last_ns > slack_ns:
            clusters.append([])
        clusters[-1].append(unit)
        last_ns = unit.at_ns
    yield from (cluster for cluster in clusters if len(_by_source(cluster)) > 1)


def _sequences(tracks: dict[str, list[_Unit]]) -> Iterator[list[_Unit]]:
    """Every sequence of none, some or all units that keeps the order within each source, the empty one first."""
    waiting: list[tuple[list[_Unit], dict[str, list[_Unit]]]] = [([], tracks)]
    while waiting:
        sequence, left = waiting.pop()
        yield sequence
        for source, (first, *later) in left.items():
            rest = {name: units for name, units in left.items() if name != source} | ({source: later} if later else {})
            waiting.append(([*sequence, first], rest))


def _timed(order: Sequence[_Unit]) -> list[_Unit]:
    """The units at times that fit their order. A start keeps its time, because a boot depends on it to the nanosecond."""
    start = next((index for index, unit in enumerate(order) if unit.enable == 1), None)
    found: list[_Unit] = []
    for index, unit in enumerate(order):
        if start is not None and index < start:
            at_ns = min(unit.at_ns, order[start].at_ns - (start - index))
        else:
            at_ns = max(unit.at_ns, found[-1].at_ns + 1) if found else unit.at_ns
        found.append(unit.moved_to(at_ns))
    return found


class _Histories:
    """Builds histories in which some units come in another order and everything else stays."""

    def __init__(self, exchanges: Sequence[Exchange], horizon_ns: int):
        self._events = [item.event for item in exchanges]
        self._horizon_ns = horizon_ns

    def ordered(self, order: Sequence[_Unit], usual: Iterable[_Unit]) -> tuple[tuple[InputEvent, ...], int]:
        """The history with `order` in the place of the `usual` units, and how far any of them moved to fit it."""
        timed = _timed(order)
        replaced = {event for unit in usual for event in unit.events}
        events = [event for event in self._events if event not in replaced] + [event for unit in timed for event in unit.events]
        history = sorted((event for event in events if event.at_ns < self._horizon_ns), key=lambda event: event.at_ns)
        return tuple(history), max(abs(new.at_ns - old.at_ns) for old, new in zip(order, timed, strict=True))


def _channels(units: Iterable[_Unit]) -> tuple[str, ...]:
    return tuple(sorted({unit.events[0].channel for unit in units}))


def other_orders(exchanges: Sequence[Exchange], view: ChipView, slack_ns: float,
                 horizon_ns: int) -> Iterator[Iterator[OtherOrder]]:
    """Every history that differs from the one exchanged only in the order of events closer than the slack.

    They come in groups, one for each run of close events.
    """
    histories = _Histories(exchanges, horizon_ns)
    units = _units(exchanges, view.powered, slack_ns)
    for cluster in _clusters(units, slack_ns):
        yield _reordered(histories, cluster)
    changes = [unit for unit in (*units, *_units(view.missed, (), slack_ns)) if unit.enable is None]
    for off in (unit for unit in units if unit.enable == 0):
        close = [unit for unit in changes if unit.source != off.source and abs(unit.at_ns - off.at_ns) <= slack_ns]
        yield _around_off(histories, off, close, slack_ns)


def _reordered(histories: _Histories, cluster: list[_Unit]) -> Iterator[OtherOrder]:
    """Everything that can happen in another order while the chip is on."""
    for order in _sequences(_by_source(cluster)):
        if len(order) == len(cluster) and order != cluster:
            yield OtherOrder(*histories.ordered(order, cluster), cluster[0].at_ns / NS, _channels(cluster))


def _around_off(histories: _Histories, off: _Unit, close: Sequence[_Unit], slack_ns: float) -> Iterator[OtherOrder]:
    """What the chip can still have noticed just before it switched off, with all the time it can have had to answer."""
    late = off.moved_to(math.ceil(off.at_ns + slack_ns))
    unaware = None
    for noticed in _sequences(_by_source(close)):
        order = [*noticed, late, *(unit for unit in close if unit not in noticed)]
        events, moved_ns = histories.ordered(order, [off, *close])
        if unaware is None:
            unaware = events
        else:
            yield OtherOrder(events, moved_ns, min(off.at_ns, close[0].at_ns) / NS, _channels([off, *close]), unaware)
