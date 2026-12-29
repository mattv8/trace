"""Whether every distance on which a closed loop rests is larger than its error.

The search tries other outcomes only within windows made of the tolerance. A time can be off by more: by what the finer
solver's own loop shows, and by what the firmware of a loop was not told. So each loop is asked in the end, on what its
solution recorded, whether the windows were wide enough: the order of two changes, the length of a pulse, how far the loop goes
on after the end of the run, and in volts how closely a net passes a level.

Every change is taken at its corrected time, to which the finer loop points. So what moves together keeps its distance. An
emulated boot takes up to 0.3 ms longer if the enable comes a few nanoseconds earlier, and everything after it comes later.
"""

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Collection, Hashable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from .chip import SUPPLY as _SUPPLY
from .chip import ChipBoundary, ChipView, Seen, value_at
from .history import Doubt, common_shifts
from .loop import Closure
from .variants import Change, Pair, Triple

_ROUNDING_V = 1e-9
_EDGE_S = 2e-9  # A net still moves during the edge of the pad that stops it.
_WIDER = 3
_SHORTLY = 0.05  # Share of the error of a distance in which a slope is measured.
_INPUT_ADVICE = ". Give the net more room, use a smaller reltol, or list {} under ignored if the loop can do without it"


def whole_error(shown: float, ratio: float) -> float:
    """The error of which a finer solver shows this much. With steps that are n times shorter it keeps up to one nth."""
    return shown * ratio / (ratio - 1)


def shown_errors(view: ChipView, nominal: ChipView, finer: ChipView, ratio: float) -> dict[Change, float]:
    """How much later each change of a loop truly comes, as far as the finer loop shows it for the same one of the nominal loop.

    The same change has the same number and value on its channel, up to where the channels part.
    """
    found = {}
    for channel, own in view.switches.items():
        for (number, _, value), (_, usual_s, usual), (_, finer_s, other) in zip(own, nominal.switches[channel], finer.switches[channel], strict=False):
            if not value == usual == other:
                break
            found[Change(channel, number)] = whole_error(finer_s - usual_s, ratio)
    return found


def doubted_changes(own: Closure, nominal: Closure, finer: Closure, shown: Collection[Change]) -> set[Change]:
    """On channels with different raw sequences, firmware must witness an ordinal match in all three loops."""
    views = [loop.observation.view for loop in (own, nominal, finer)]
    different = {channel for channel in views[0].switches if len({
        tuple((number, value) for number, time_s, value in view.switches[channel] if time_s <= view.until_s)
        for view in views}) > 1}
    if not different:
        return set()
    told, usual, fine = (_witnesses(loop, different) for loop in (own, nominal, finer))
    return {change for change, _ in views[0].changes if change.channel in different
            and not (change in shown and change in told and told[change] == usual.get(change) == fine.get(change))}


def _witnesses(loop: Closure, channels: set[str]) -> dict[Change, tuple[int, int, int]]:
    """Raw zip position, sent event ordinal and value, when the exchange comes from that crossing."""
    view, counts, exchanges = loop.observation.view, Counter(), {}
    for exchange, shift in zip(view.exchanges, common_shifts(view.events, loop.inputs), strict=True):
        channel = exchange.event.channel
        counts[channel] += 1
        if channel in channels and shift is not None and exchange.crossing is not None:
            exchanges[channel, id(exchange.crossing), exchange.time_s, exchange.event.value] = counts[channel]
    positions = {Change(channel, number): position for channel in channels
                 for position, (number, _, _) in enumerate(view.switches[channel])}
    return {change: (positions[change], ordinal, switch.value) for change, switch in view.changes if change in positions
            and (ordinal := exchanges.get((change.channel, id(switch.crossing), switch.time_s, switch.value))) is not None}


@dataclass(frozen=True)
class Errors[Key: Hashable]:
    """How far the changes of one loop are off.

    The true time of a change is the one shown, plus the error that the finer loop shows for it, plus up to unseen_s either way
    that nobody sees. One that the finer loop does not have can be unknown_s off, either way.
    """

    unseen_s: float
    unknown_s: float
    shown_s: Mapping[Key, float] = field(default_factory=dict)
    extra_unknown_s: Mapping[Key, float] = field(default_factory=dict)

    def shown(self, change: Key) -> float:
        return self.shown_s.get(change, 0.0)

    def around(self, change: Key) -> float:
        return self.extra_unknown_s.get(change, self.unseen_s if change in self.shown_s else self.unknown_s)

    @property
    def largest_s(self) -> float:
        """How far any change can be off."""
        return max(self.unknown_s, max(self.extra_unknown_s.values(), default=0.0),
                   self.unseen_s + max(map(abs, self.shown_s.values()), default=0.0))


def timing_doubts(view: ChipView, errors: Errors[Change]) -> Iterator[Doubt]:
    yield from _orders(view, errors)
    yield from _pulses(view, errors)
    yield from _ends(view, errors)


def too_small(boundary: ChipBoundary, view: ChipView, errors: Errors[Change], tolerance_s: float, acts_s: Sequence[float] | None) -> Iterator[Doubt]:
    """Every distance of this loop that its error can bridge.

    `acts_s` are the times at which the chip acts on its circuit. They are left out if the circuit is also solved with moved
    outputs, because that shows what these do to its nets.
    """
    yield from timing_doubts(view, errors)
    window_s = 0.0 if acts_s is None else 2 * errors.unseen_s
    for channel, level, margin, spells, both_tried in boundary.watched(view):
        advice = _INPUT_ADVICE.format(channel.upper()) if channel.startswith("gpio") else ""
        found = [*_near_misses(view, f"{channel} comes as close to its {level}", margin, spells, _others(view, channel, acts_s or ()), window_s, tolerance_s)]
        found += [] if both_tried else _starts_beside(view, f"{channel} begins as close to its {level}", margin, spells, tolerance_s)
        yield from (Doubt(doubt.start_s, doubt.text + advice) for doubt in found)


def _others(view: ChipView, channel: str, acts_s: Sequence[float]) -> list[float]:
    """The acts that this net, or the supply that sets its levels, did not cause itself by passing a level.

    Such a one comes when the net gets there, not when it stops.
    """
    caused = [switch.time_s for _, switch in view.changes if switch.source in (channel, _SUPPLY)]
    return [act_s for act_s in acts_s if act_s and not any(abs(act_s - cause_s) < _EDGE_S for cause_s in caused)]


def _us(time_s: float) -> str:
    return f"{time_s * 1e6:.3g} µs"


def _between(one: Seen, other: Seen, errors: Errors[Change]) -> tuple[float, float, str]:
    """How far the second change truly comes after the first one, how much of that nobody sees, and both in words."""
    shown_s, needed_s = other[1].from_s - one[1].to_s, errors.around(one[0]) + errors.around(other[0])
    truly_s = shown_s + errors.shown(other[0]) - errors.shown(one[0])
    corrected = "" if abs(truly_s - shown_s) < 1e-9 else f", and {_us(truly_s)} at the times to which the finer loop points"
    return truly_s, needed_s, f"{_us(max(shown_s, 0.0))}{corrected}. That is known to {_us(needed_s)}"


def _orders(view: ChipView, errors: Errors[Change]) -> Iterator[Doubt]:
    tried = {frozenset(fact.outcomes) for fact in view.uncertain if isinstance(fact, Pair)}
    triples = {change: fact for fact in view.uncertain if isinstance(fact, Triple) and fact.probes_gaps()
               and view._triple_plans.get(fact, {}).keys() == set(fact.outcomes) for change in fact.changes}
    changes = sorted(view.changes, key=lambda item: item[1].from_s)
    widest_s = 2 * errors.largest_s
    for number, one in enumerate(changes):
        if one[1].from_s > view.until_s:
            return
        for index in range(number + 1, len(changes)):
            other = changes[index]
            if other[1].from_s - one[1].to_s > widest_s:
                break
            truly_s, needed_s, words = _between(one, other, errors)
            if one[1].source == other[1].source or truly_s >= needed_s or frozenset((one[0], other[0])) in tried:
                continue
            triple = triples.get(one[0])
            correction_s = abs(errors.shown(one[0]) - errors.shown(other[0]))
            # Only a plan with both gap extremes can defer a doubt to the final witness audit.
            # Larger errors found by refinement or by moving outputs cannot use that plan.
            if triple is None or other[0] not in triple.changes or needed_s + correction_s > view._triple_slack_s + 1e-15:
                yield Doubt(one[1].time_s, f"the changes of {one[0].channel} and {other[0].channel} are apart by {words}, and nobody tried the other order")


def _pulses(view: ChipView, errors: Errors[Change]) -> Iterator[Doubt]:
    last: dict[str, Seen] = {}
    for later in view.changes:
        before = last.get(later[0].channel)
        last[later[0].channel] = later
        if before is None or before[1].crossing.rising == later[1].crossing.rising or before[1].from_s > view.until_s:
            continue
        truly_s, needed_s, words = _between(before, later, errors)
        if truly_s < needed_s:
            yield Doubt(before[1].time_s, f"{later[0].channel} changes and returns within {words}, so nobody can say that it does")


def _ends(view: ChipView, errors: Errors[Change]) -> Iterator[Doubt]:
    """What the loop shows later than it looks for open facts must not belong to the run."""
    looks_s = view.until_s - view.horizon_s
    if errors.largest_s > looks_s * (1 + 1e-9):
        yield Doubt(view.horizon_s, f"times can be {_us(errors.largest_s)} off, and the run looks only {_us(looks_s)} past its end")


def _rests(times: Sequence[float], margin: Sequence[float], error_v: float) -> Iterator[tuple[float, float]]:
    """Where a net stops on its way through a level, closer to it than anybody can tell: from when on, and for how long.

    An even ramp is within the error for a third of the time that it is within three times as much. A net that rests there
    is so for most of it.
    """
    wide = iter(_within(times, margin, _WIDER * error_v))
    outer = next(wide, None)
    for start_s, end_s, crosses in _within(times, margin, error_v):
        while outer and outer[1] < start_s:
            outer = next(wide, None)
        if crosses and outer and end_s - start_s > (outer[1] - outer[0]) / 2:
            yield start_s, end_s - start_s


def _within(times: Sequence[float], margin: Sequence[float], error_v: float) -> Iterator[tuple[float, float, bool]]:
    """Every stay of a curve within this distance of a level, and whether it comes out on the other side.

    A curve that is exactly this far away is inside. It leaves only when it gets further away. Between two samples it is straight.
    """
    sides = [(value > error_v) - (value < -error_v) for value in margin]  # 1 above, -1 below, and 0 inside.
    start_s, came_from = times[0], 0
    for index in range(1, len(margin)):
        was, now = sides[index - 1:index + 1]
        if was == now:
            continue
        slope = (margin[index] - margin[index - 1]) / (times[index] - times[index - 1])
        if was:
            start_s, came_from = times[index - 1] + (was * error_v - margin[index - 1]) / slope, was
        if now:
            yield start_s, times[index - 1] + (now * error_v - margin[index - 1]) / slope, came_from == -now
    if not sides[-1]:
        yield start_s, times[-1], False


def _starts_beside(view: ChipView, what: str, margin: Sequence[float], spells: Sequence[tuple[float, float]], tolerance_s: float) -> Iterator[Doubt]:
    """Where a net lies closer to a level than anybody can tell when it begins to matter. No change shows on which side it is.

    A chip can start between two samples.
    """
    times, error_v = view.waves.times, view.waves.error_v
    if not error_v:
        return
    stays = [*_within(times, margin, error_v)]
    for start, end in spells:
        leaves_s = next((stay_end for stay_start, stay_end, _ in stays if stay_start <= start < stay_end), start)
        lasts_s = min(leaves_s, end) - start
        if lasts_s > tolerance_s:
            yield Doubt(start, f"{what} as {abs(value_at(times, margin, start)) * 1e3:.3g} mV and stays there for {_us(lasts_s)}. "
                               f"That is known to {error_v * 1e3:.3g} mV, so nobody can say on which side of it")


def _near_misses(view: ChipView, what: str, margin: Sequence[float], spells: Sequence[tuple[float, float]], acts_s: Sequence[float],
                 window_s: float, tolerance_s: float) -> Iterator[Doubt]:
    """Where a net turns back, or rests, closer to a level than anybody can tell, on either side of it.

    If a pad stopped the net, the net would have moved on for as long as this pad may come later. A step reached its height
    before that and has nothing left to move. And what still moves towards the level just after may truly come before the net
    turns back, unless it passes the level there, which is a change of its own.
    """
    times, error_v = view.waves.times, view.waves.error_v
    for start, end in spells:
        begin, stop = bisect_left(times, start), bisect_right(times, end)
        if error_v:
            for moment, lasts_s in _rests(times[begin:stop], margin[begin:stop], error_v):
                if lasts_s > tolerance_s:
                    yield Doubt(moment, f"{what} as nobody can tell for {_us(lasts_s)}, on its way through it, so it may pass it that much earlier")
        for first, last, distance_v, beyond in _closest(margin[begin:stop], error_v):
            reached_s, left_s = times[begin + first], times[begin + last]
            way = 1 if (margin[begin + last] > 0) == beyond else -1
            needed_v = error_v
            if window_s:
                latest = bisect_right(acts_s, reached_s + _EDGE_S) - 1
                if latest >= 0 and _stops(times, margin, way, acts_s[latest], reached_s, window_s):
                    needed_v += _moves(times, margin, way, acts_s[latest] - window_s, acts_s[latest])
                passes = any((value > 0) != (margin[begin + last] > 0) for value in margin[begin + last:bisect_right(times, left_s + window_s) + 1])
                needed_v += 0.0 if beyond or passes else _moves(times, margin, way, left_s, left_s + window_s)
            if distance_v <= needed_v and needed_v > _ROUNDING_V:
                yield Doubt(left_s, f"{what} as {distance_v * 1e3:.3g} mV{' beyond it' if beyond else ''}. That is known to {needed_v * 1e3:.3g} mV")


def _closest(margin: Sequence[float], error_v: float) -> Iterator[tuple[int, int, float, bool]]:
    """Where a curve comes closest to a level without passing it, and how far it gets beyond the level where it passes.

    Each with the first and the last sample that is as close, or as far, up to the error.
    """
    slack, start = max(error_v, _ROUNDING_V), 0
    for end in range(1, len(margin) + 1):
        if end < len(margin) and (margin[end] > 0) == (margin[start] > 0):
            continue
        apart = [abs(value) for value in margin[start:end]]
        if start > 0:
            farthest = max(apart)
            inside = [index for index, distance in enumerate(apart) if distance >= farthest - slack]
            yield start + inside[0], start + inside[-1], farthest, True
        if max(apart) > error_v:
            for first, last in _turns_towards(apart, slack, begins_there=start > 0, ends_there=end < len(margin)):
                yield start + first, start + last, apart[last], False
        start = end


def _turns_towards(apart: Sequence[float], slack: float, *, begins_there: bool, ends_there: bool) -> Iterator[tuple[int, int]]:
    """Where a curve that stays on one side of a level is closest to it, at the end of each approach.

    A stay that begins or ends at the level leaves it, or comes to it, there, and that is no turn.
    """
    nearing, extreme, began, last = not begins_there, apart[0], 0, 0

    def turn() -> tuple[int, int]:
        return next(index for index in range(began, last + 1) if apart[index] <= extreme + slack), last

    for index, distance in enumerate(apart):
        if nearing:
            if distance > extreme + slack:
                yield turn()
                nearing, extreme = False, distance
            elif distance <= extreme + _ROUNDING_V:
                extreme, last = min(extreme, distance), index
        elif distance < extreme - slack:
            nearing, extreme, began, last = True, distance, index, index
        else:
            extreme = max(extreme, distance)
    if nearing and not ends_there:
        yield turn()


def _stops(times: Sequence[float], margin: Sequence[float], way: int, act_s: float, reached_s: float, window_s: float) -> bool:
    """Whether a curve loses most of its slope at this moment and has not turned back until it gets closest.

    If it goes on, something else moves it. If it has turned back, the act belongs to an earlier turn.
    """
    if _moves(times, margin, -way, act_s, reached_s) > _ROUNDING_V:
        return False
    shortly_s = _SHORTLY * window_s
    before, after = (_moves(times, margin, way, start_s, start_s + shortly_s) for start_s in (act_s - shortly_s, act_s + _EDGE_S))
    return after < before / 2


def _moves(times: Sequence[float], margin: Sequence[float], way: int, start_s: float, end_s: float) -> float:
    """How much a curve goes this way between two moments, all steps together."""
    first, found = max(bisect_right(times, start_s), 1), 0.0
    for index in range(first, len(times)):
        begins_s, ends_s = times[index - 1], times[index]
        if begins_s >= end_s:
            break
        share = (min(ends_s, end_s) - max(begins_s, start_s)) / (ends_s - begins_s)
        found += max(0.0, way * (margin[index] - margin[index - 1])) * share
    return found
