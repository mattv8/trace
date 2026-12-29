"""Evidence that events in related solves have the same lineage."""

import math
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .chip import ChipView
from .history import ENABLE, NS, InputEvent, PadChange, first_difference, first_disorder
from .loop import Closure
from .triple_order import whole_ns
from .validity import spells_below_range
from .variants import Change, Triple, TripleOrder

if TYPE_CHECKING:
    from .corner import Comparison
    from .variants import Pair


@dataclass(frozen=True)
class Matching:
    """Confirmed counterparts and positional counterparts that lack confirmation."""

    inputs: Mapping[Change, Change]
    pads: Mapping[tuple[int, int], tuple[int, int]]
    spells: Mapping[int, int]
    unconfirmed_inputs: frozenset[Change]
    unconfirmed_pads: frozenset[tuple[int, int]]
    unconfirmed_spells: frozenset[int]
    mismatched_pads: frozenset[tuple[int, int]] = frozenset()
    unconfirmed_events: frozenset[InputEvent] = frozenset()


def first_difference_ns(before: Closure, after: Closure) -> float:
    """When what the chip does to its circuit first differs: its outputs, or when it was told it is on."""
    differences = []
    enables = [[event for event in closure.inputs if event.channel == ENABLE] for closure in (before, after)]
    for a, b in ((*enables,), (before.run.pads, after.run.pads)):
        left, right = defaultdict(list), defaultdict(list)
        for event in a:
            left[event.track].append((event.at_ns, event.state))
        for event in b:
            right[event.track].append((event.at_ns, event.state))
        for track in left.keys() | right.keys():
            one, two = left[track], right[track]
            for index in range(max(len(one), len(two))):
                old = one[index] if index < len(one) else None
                new = two[index] if index < len(two) else None
                if old != new:
                    differences.append(min(item[0] for item in (old, new) if item is not None))
                    break
    return min(differences, default=math.inf)


def on_time(view: ChipView, slack_s: float = 0.0) -> dict[str, list[tuple[int, float, int]]]:
    """Switches at an on-time, retaining their original numbers. With slack, also those that come that much before a start."""
    return {channel: [row for row in switches if any(start - slack_s <= row[1] <= end for start, end in view.on)]
            for channel, switches in view.switches.items()}


def _boot(view: ChipView, at_ns: float, slack_ns: float = 0.0) -> int | None:
    return next((i for i, (start, end) in enumerate(view.on) if start * NS - slack_ns <= at_ns <= end * NS), None)


def _told_exchanges(closure: Closure) -> dict:
    """Each told input with the exchange of this solve that it stands for. A loop can tell its guest a time that its
    circuit then shows a little apart, so they are paired per channel in order, as the solve itself pairs them."""
    shown = defaultdict(list)
    for exchange in closure.observation.view.exchanges:
        shown[exchange.event.track].append(exchange)
    told, found = defaultdict(int), {}
    for event in closure.inputs:
        index = told[event.track]
        told[event.track] += 1
        if index < len(shown[event.track]) and shown[event.track][index].event.state == event.state:
            found[event] = shown[event.track][index]
    return found


class _TriggerIndex:
    def __init__(self, closure: Closure, input_keys: Mapping[Change, Change] | None):
        self.view = closure.observation.view
        self.input_keys = input_keys
        self.exchanges = _told_exchanges(closure)
        self.crossing_candidates = defaultdict(list)
        for change, switch in self.view.changes:
            self.crossing_candidates[change.channel, id(switch.crossing)].append(change)
        self.legacy_candidates = {}
        self.inputs = sorted(closure.inputs, key=lambda event: event.at_ns)
        self.times = [event.at_ns for event in self.inputs]
        self.off = defaultdict(list)
        for event in closure.inputs:
            if (event.channel == ENABLE and not event.value
                    and (exchange := self.exchanges.get(event)) is not None
                    and any(abs(exchange.time_s - end) < 1e-15 for _, end in self.view.on)):
                self.off[event.at_ns].append(event)
        self.cache = {}

    def trigger(self, pad: PadChange):
        off = self.off.get(pad.at_ns, ())
        boot = _boot(self.view, pad.at_ns)
        if off and boot is None:
            boot = next(i for i, (_, end) in enumerate(self.view.on)
                        if abs(self.exchanges[off[0]].time_s - end) < 1e-15)
        if boot is None:
            return None
        start = self.view.on[boot][0] * NS
        if off:
            cache_key = ("off", boot, pad.at_ns)
        else:
            left, right = bisect_left(self.times, start), bisect_left(self.times, pad.at_ns)
            cache_key = ("inputs", boot, left, right)
        if cache_key not in self.cache:
            inputs = off if off else self.inputs[left:right]
            self.cache[cache_key] = self._identity(boot, start, inputs)
        return self.cache[cache_key]

    def _identity(self, boot, start, inputs):
        if not inputs:
            return ("boot", boot), start
        last = max(event.at_ns for event in inputs)
        keys = []
        for event in inputs:
            exchange = self.exchanges.get(event)
            if exchange is None and self.view.exchanges:
                return None
            if exchange is not None and abs(exchange.time_s * NS - start) <= 1:
                continue
            if exchange is not None:
                candidates = self.crossing_candidates.get((event.channel, id(exchange.crossing)), ())
            else:
                if event not in self.legacy_candidates:
                    self.legacy_candidates[event] = [
                        Change(event.channel, number) for number, time_s, value in self.view.switches.get(event.channel, ())
                        if value == event.value and abs(time_s * NS - event.at_ns) <= 1]
                candidates = self.legacy_candidates[event]
            if len(candidates) != 1:
                return None
            key = candidates[0]
            if self.input_keys is not None:
                key = self.input_keys.get(key)
                if key is None:
                    return None
            keys.append(key)
        if not keys:
            return ("boot", boot), start
        return ("input", boot, tuple(sorted(keys))), last


def _pad_pairs(before: Closure, after: Closure, inputs: Mapping[Change, Change], boots: Mapping[int, int], end_ns: float):
    reverse_inputs = {value: key for key, value in inputs.items()}
    reverse_boots = {value: key for key, value in boots.items()}
    tracks = []
    for closure in (before, after):
        by_gpio = defaultdict(list)
        for pad in closure.run.pads:
            by_gpio[pad.gpio].append(pad)
        tracks.append(by_gpio)
    included = [{pad for pads in track.values() for pad in pads if pad.at_ns <= end_ns} for track in tracks]
    for gpio in tracks[0].keys() | tracks[1].keys():
        for old, new in zip(tracks[0][gpio], tracks[1][gpio]):
            if min(old.at_ns, new.at_ns) <= end_ns:
                included[0].add(old)
                included[1].add(new)
    groups = []
    for closure, keys, boot_map, selected in ((before, None, None, included[0]), (after, reverse_inputs, reverse_boots, included[1])):
        grouped = defaultdict(list)
        trigger_index = _TriggerIndex(closure, keys)
        for pad in closure.run.pads:
            if pad not in selected:
                continue
            trigger = trigger_index.trigger(pad)
            if trigger is None:
                continue
            identity, at = trigger
            if boot_map is not None:
                mapped = boot_map.get(identity[1])
                if mapped is None:
                    continue
                identity = (identity[0], mapped, *identity[2:])
            grouped[(pad.gpio, identity)].append((pad, at))
        groups.append(grouped)
    confirmed = {}
    left_by_gpio, right_by_gpio = defaultdict(list), defaultdict(list)
    for closure, group, selected in ((before, left_by_gpio, included[0]), (after, right_by_gpio, included[1])):
        for pad in closure.run.pads:
            if pad in selected:
                group[pad.gpio].append(pad)
    candidates = {}
    for gpio in left_by_gpio.keys() | right_by_gpio.keys():
        for old, new in zip(left_by_gpio[gpio], right_by_gpio[gpio]):
            if old.state == new.state:
                candidates[(gpio, old.at_ns)] = (gpio, new.at_ns)
    mismatched = set()
    for key, old_group in groups[0].items():
        if key not in groups[1]:
            continue
        new_group = groups[1].get(key, [])
        old_times = defaultdict(list)
        new_times = defaultdict(list)
        for pad, trigger in old_group:
            old_times[pad.state].append(pad.at_ns - trigger)
        for pad, trigger in new_group:
            new_times[pad.state].append(pad.at_ns - trigger)
        for times in (*old_times.values(), *new_times.values()):
            times.sort()
        prefix_matches = True
        for (old, old_trigger), (new, new_trigger) in zip(old_group, new_group):
            old_key, new_key = (old.gpio, old.at_ns), (new.gpio, new.at_ns)
            prefix_matches &= old.state == new.state
            if not prefix_matches:
                mismatched.add(old_key)
                continue
            if candidates.get(old_key) != new_key:
                mismatched.add(old_key)
                continue
            old_rel, new_rel = old.at_ns - old_trigger, new.at_ns - new_trigger
            if (_strict_nearest(old_rel, new_rel, new_times[old.state])
                    and _strict_nearest(new_rel, old_rel, old_times[new.state])):
                confirmed[old_key] = new_key
            else:
                mismatched.add(old_key)
    mismatched |= _apart_in_boot(before, after, candidates, confirmed.keys() | mismatched, boots, included)
    return confirmed, frozenset(candidates.keys() - confirmed.keys()), frozenset(mismatched)


def _apart_in_boot(before: Closure, after: Closure, candidates, decided, boots, included) -> set[tuple[int, int]]:
    """Pads whose reaction cannot be mapped, but whose counterpart is not the nearest one of its kind in the same boot."""
    views = before.observation.view, after.observation.view

    def times(closure, view, selected):
        found = defaultdict(list)
        for pad in closure.run.pads:
            if pad in selected and (boot := _boot(view, pad.at_ns)) is not None:
                found[pad.gpio, pad.state, boot].append(pad.at_ns - view.on[boot][0] * NS)
        return {key: sorted(values) for key, values in found.items()}

    old_times, new_times = (times(closure, view, selected) for closure, view, selected in zip((before, after), views, included))
    states = [{(pad.gpio, pad.at_ns): pad.state for pad in closure.run.pads} for closure in (before, after)]
    apart = set()
    for old_key, new_key in candidates.items():
        old_boot, new_boot = _boot(views[0], old_key[1]), _boot(views[1], new_key[1])
        if old_key in decided or old_boot is None or boots.get(old_boot) != new_boot:
            continue
        state = states[0][old_key]
        old_rel, new_rel = old_key[1] - views[0].on[old_boot][0] * NS, new_key[1] - views[1].on[new_boot][0] * NS
        if not (_strict_nearest(old_rel, new_rel, new_times.get((old_key[0], state, new_boot), []))
                and _strict_nearest(new_rel, old_rel, old_times.get((old_key[0], state, old_boot), []))):
            apart.add(old_key)
    return apart


def _strict_nearest(target, chosen, times):
    index = bisect_left(times, chosen)
    distance = abs(target - chosen)
    return (index < len(times) and times[index] == chosen
            and (index == 0 or abs(target - times[index - 1]) > distance)
            and (index + 1 == len(times) or abs(target - times[index + 1]) > distance))


def _boot_pairs(before: ChipView, after: ChipView, confirmed: Mapping[Change, Change]) -> dict[int, int]:
    result = {}
    left = {round(time * NS): Change(ENABLE, number) for number, time, value in before.switches.get(ENABLE, ()) if value == 1}
    right = {round(time * NS): Change(ENABLE, number) for number, time, value in after.switches.get(ENABLE, ()) if value == 1}
    for i, (start, _) in enumerate(before.on):
        for j, (other, _) in enumerate(after.on):
            a, b = round(start * NS), round(other * NS)
            if a == b == 0 or a in left and b in right and confirmed.get(left[a]) == right[b]:
                result[i] = j
    return result


def _spell_pairs(nominal, fixed, finer, corrected, boots, *, tolerance_ns, ratio, end_ns, supply, spell_evidence):
    def spell_boot(view, start):
        return next((i for i, (a, b) in enumerate(view.on) if a * NS - 1 < start <= b * NS), None)

    def spells(closure):
        if closure is None:
            return ()
        view = closure.observation.view
        if view.waves is None:
            return view._spell_starts
        return tuple((start, spell_boot(view, start)) for start, _ in spells_below_range(supply, view))

    closures = (nominal, fixed, finer, corrected)
    evidence = [spells(closure) for closure in closures]
    if spell_evidence is not None:
        for i, supplied in enumerate(spell_evidence):
            view = closures[i].observation.view if closures[i] is not None else None
            evidence[i] = tuple((start, spell_boot(view, start) if view else None) for start, _ in supplied)
    left, step, right, corr = ([row for row in rows if row[0] <= end_ns] for rows in evidence)
    old_view, new_view = nominal.observation.view, finer.observation.view
    old_counts, new_counts = Counter(boot for _, boot in left), Counter(boot for _, boot in right)
    groups = []
    for rows in (left, step, right, corr):
        grouped = defaultdict(list)
        for start, boot in rows:
            grouped[boot].append(start)
        groups.append(grouped)
    confirmed = {}
    candidates = {a[0] for a, _ in zip(left, right)}
    difference = first_difference_ns(nominal, finer)
    for x, old_group in groups[0].items():
        y = boots.get(x)
        if x is None or y is None or old_counts[x] != new_counts[y] or fixed is None:
            continue
        fixed_view = fixed.observation.view
        if len(old_view.on) != len(fixed_view.on) or x >= len(fixed_view.on):
            continue
        old_boot, fixed_boot = old_view.on[x][0] * NS, fixed_view.on[x][0] * NS
        if min(old_boot, fixed_boot) < nominal.horizon_ns and abs(old_boot - fixed_boot) > tolerance_ns:
            continue
        fixed_group, new_group = groups[1][x], groups[2][y]
        if len(fixed_group) != len(old_group):
            continue
        corr_group = groups[3][x]
        corr_boot_matches = False
        if corrected is not None and len(corrected.observation.view.on) == len(old_view.on):
            corr_boot = corrected.observation.view.on[x][0] * NS
            new_boot = new_view.on[y][0] * NS
            corr_boot_matches = abs((corr_boot - old_boot) - ratio / (ratio - 1) * (new_boot - fixed_boot)) <= tolerance_ns
        for i, (old, fixed_start, new) in enumerate(zip(old_group, fixed_group, new_group, strict=True)):
            if min(old, fixed_start) < nominal.horizon_ns and abs(old - fixed_start) > tolerance_ns:
                continue
            drive = new - fixed_start
            same = max(old, new) < difference or abs(drive) <= tolerance_ns
            if corr_boot_matches and len(corr_group) == len(old_group):
                same |= abs((corr_group[i] - old) - ratio / (ratio - 1) * drive) <= tolerance_ns
            if same:
                confirmed[old] = new
    return confirmed, frozenset(candidates - confirmed.keys())


def match_refined(nominal: Closure, fixed: Closure | None, finer: Closure, corrected: Closure | None,
                  *, tolerance_s: float, ratio: float, end_ns: float, supply: Mapping, spell_evidence=None) -> Matching:
    """Match nominal events with the finer loop using the available solve evidence."""
    views = [closure.observation.view if closure else None for closure in (nominal, fixed, finer, corrected)]
    # A crossing that a finer solver moves across a start, within the tolerance, still belongs to that boot.
    rows = [on_time(view, tolerance_s) if view else {} for view in views]
    tolerance_ns = tolerance_s * NS
    difference = first_difference_ns(nominal, finer)
    confirmed, candidates = {}, set()
    for channel, old_rows in rows[0].items():
        new_rows = rows[2].get(channel, [])
        matching_prefix = fixed_prefix = corrected_prefix = True
        fixed_rows = rows[1].get(channel, [])
        corr_rows = rows[3].get(channel, [])
        for index, (old, new) in enumerate(zip(old_rows, new_rows)):
            matching_prefix &= old[2] == new[2]
            fixed_prefix &= index < len(fixed_rows) and fixed_rows[index][2] == old[2]
            corrected_prefix &= index < len(corr_rows) and corr_rows[index][2] == old[2]
            if min(old[1], new[1]) * NS > end_ns:
                continue
            if old[2] != new[2]:
                continue
            key, other = Change(channel, old[0]), Change(channel, new[0])
            candidates.add(key)
            if not matching_prefix:
                continue
            old_ns, new_ns = old[1] * NS, new[1] * NS
            same = max(old_ns, new_ns) < difference
            fixed_matches = (fixed_prefix
                             and (min(old_ns, fixed_rows[index][1] * NS) >= nominal.horizon_ns
                                  or abs(old_ns - fixed_rows[index][1] * NS) <= tolerance_ns))
            if fixed_matches:
                drive = new_ns - fixed_rows[index][1] * NS
                same |= abs(drive) <= tolerance_ns
                if corrected_prefix:
                    correction = corr_rows[index][1] * NS - old_ns
                    same |= abs(correction - ratio / (ratio - 1) * drive) <= tolerance_ns
            if same:
                confirmed[key] = other
    boots = _boot_pairs(views[0], views[2], confirmed)
    times = []
    for view_rows in (rows[0], rows[2]):
        indexed = {}
        for channel, channel_rows in view_rows.items():
            for number, time_s, _ in channel_rows:
                indexed.setdefault(Change(channel, number), time_s * NS)
        times.append(indexed)
    for key, other in list(confirmed.items()):
        if key.channel == ENABLE:
            continue
        old_boot = _boot(views[0], times[0][key], tolerance_ns)
        new_boot = _boot(views[2], times[1][other], tolerance_ns)
        if boots.get(old_boot) != new_boot or old_boot is None:
            del confirmed[key]
    pads, unconfirmed_pads, mismatched_pads = _pad_pairs(nominal, finer, confirmed, boots, end_ns)
    spells, unconfirmed_spells = _spell_pairs(nominal, fixed, finer, corrected, boots,
                                             tolerance_ns=tolerance_ns, ratio=ratio, end_ns=end_ns, supply=supply,
                                             spell_evidence=spell_evidence)
    events = _unconfirmed_events(nominal, finer, confirmed, end_ns)
    return Matching(confirmed, pads, spells, frozenset(candidates - confirmed.keys()), unconfirmed_pads,
                    unconfirmed_spells, mismatched_pads, events)


def _unconfirmed_events(nominal, finer, confirmed, end_ns):
    def crossing_keys(closure):
        """Each told input's raw crossing, and the last crossing of its own channel before it, which sets a value found at a start."""
        view = closure.observation.view
        by_crossing = {id(switch.crossing): change for change, switch in view.changes}
        keys = {}
        for event, exchange in _told_exchanges(closure).items():
            own = next((Change(event.channel, number) for number, time_s, value in reversed(view.switches.get(event.channel, ()))
                        if value == event.value and time_s <= exchange.time_s), None)
            keys[event] = (by_crossing.get(id(exchange.crossing)) if exchange.crossing is not None else None, own)
        return keys

    old_keys, new_keys = crossing_keys(nominal), crossing_keys(finer)
    tracks = defaultdict(list)
    for event in finer.inputs:
        tracks[event.track].append(event)
    positions = defaultdict(int)
    result = set()
    for event in nominal.inputs:
        index = positions[event.track]
        positions[event.track] += 1
        others = tracks[event.track]
        if not event.at_ns or index >= len(others):
            continue
        other = others[index]
        if event.state != other.state or min(event.at_ns, other.at_ns) > end_ns:
            continue
        pairs = zip(old_keys.get(event, (None, None)), new_keys.get(other, (None, None)), strict=True)
        if not any(None not in (old, new) and confirmed.get(old) == new for old, new in pairs):
            result.add(event)
    return frozenset(result)


def _variant_switches(view, end_ns):
    rows = defaultdict(list)
    for channel, switches in view.switches.items():
        for number, physical_s, value in switches:
            key = Change(channel, number)
            raw = view._raw_switches.get(key)
            time_s = raw.time_s if raw is not None else physical_s
            if physical_s * NS <= end_ns:
                rows[channel].append((key, time_s, value))
    return rows


def _variant_boots(base, variant, old_rows, new_rows):
    old_view, new_view = base.closure.observation.view, variant.closure.observation.view
    old_starts = [row for row in old_rows.get(ENABLE, ()) if row[2]]
    new_starts = [row for row in new_rows.get(ENABLE, ()) if row[2]]
    pairs, starts = {}, {}
    for i, (old_start, _) in enumerate(old_view.on):
        for j, (new_start, _) in enumerate(new_view.on):
            if round(old_start * NS) == round(new_start * NS) == 0:
                pairs[i] = j
                continue
            old = next((row for row in old_starts if round(row[1] * NS) == round(old_start * NS)), None)
            new = next((row for row in new_starts if round(row[1] * NS) == round(new_start * NS)), None)
            if old is None or new is None:
                continue
            old_pos, new_pos = old_starts.index(old), new_starts.index(new)
            if old_pos != new_pos:
                continue
            raw = old_view._raw_switches.get(old[0])
            within = raw is not None and round(raw.earliest_s * NS) <= round(new[1] * NS) <= round(raw.latest_s * NS)
            placed = any(old[0] in pair.outcomes and new[0] in pair.outcomes for pair in new_view._placed_pairs)
            if within or placed:
                pairs[i], starts[old[0]] = j, new[0]
    return pairs, starts


def _variant_crossings(base, variant, end_ns):
    from .variants import Switching

    old_view, new_view = base.closure.observation.view, variant.closure.observation.view
    old_rows, new_rows = _variant_switches(old_view, end_ns), _variant_switches(new_view, end_ns)
    boots, confirmed = _variant_boots(base, variant, old_rows, new_rows)
    difference = first_difference_ns(base.closure, variant.closure)
    candidates = set()
    for channel in old_rows.keys() | new_rows.keys():
        for old_boot in [*range(len(old_view.on)), None]:
            new_boot = boots.get(old_boot) if old_boot is not None else None
            if old_boot is not None and new_boot is None:
                continue
            def belongs(view, row, boot):
                if boot is None:
                    return _boot(view, row[1] * NS) is None
                previous_end = view.on[boot - 1][1] if boot else 0
                return previous_end <= row[1] <= view.on[boot][1]

            old = [row for row in old_rows[channel] if belongs(old_view, row, old_boot)]
            new = [row for row in new_rows[channel] if belongs(new_view, row, new_boot)]
            prefix_matches = True
            for index, (a, b) in enumerate(zip(old, new)):
                if a[2] == b[2]:
                    candidates.add(a[0])
                prefix_matches &= a[2] == b[2]
                if prefix_matches:
                    fact = Switching(channel, "rising" if a[2] else "falling")
                    if (max(a[1], b[1]) * NS < difference
                            and fact in base.found_facts and fact in variant.variant.settled):
                        raw = old_view._raw_switches.get(a[0])
                        within = (raw is not None
                                  and round(raw.earliest_s * NS) <= round(b[1] * NS) <= round(raw.latest_s * NS))
                        placed = any(a[0] in pair.outcomes and b[0] in pair.outcomes
                                     for pair in new_view._placed_pairs)
                        if not (within or placed):
                            continue
                    confirmed[a[0]] = b[0]
    return confirmed, candidates, boots


def match_variant(base: "Comparison", variant: "Comparison", *, end_ns: float) -> Matching:
    """Match a variant's crossings and reactions to its finding loop."""
    if base.closure is None or variant.closure is None:
        return Matching({}, {}, {}, frozenset(), frozenset(), frozenset())
    inputs, candidates, boots = _variant_crossings(base, variant, end_ns)
    on_keys = {Change(channel, number) for channel, rows in on_time(base.closure.observation.view).items()
               for number, _, _ in rows}
    inputs = {key: value for key, value in inputs.items() if key in on_keys}
    candidates &= on_keys
    pads, unconfirmed_pads, mismatched_pads = _pad_pairs(base.closure, variant.closure, inputs, boots, end_ns)
    return Matching(inputs, pads, {}, frozenset(candidates - inputs.keys()), unconfirmed_pads, frozenset(),
                    mismatched_pads)


def _same_raw(old: ChipView, new: ChipView, key: Change, tolerance_s: float) -> bool:
    """The same raw crossing of its channel: everything that channel did before it agrees, and it lies within the tolerance.

    A switch-off that the firmware's answer delays can bring such a crossing into the other side of the end of an on-time.
    """
    old_raw, new_raw = old._raw_switches.get(key), new._raw_switches.get(key)
    values = [[switch.value for change, switch in sorted(view._raw_switches.items(), key=lambda item: item[0].number)
               if change.channel == key.channel and change.number <= key.number] for view in (old, new)]
    return (old_raw is not None and new_raw is not None and values[0] == values[1]
            and abs(new_raw.time_s - old_raw.time_s) <= tolerance_s)


def placed_order(pair: "Pair", finding: "Comparison", variant: "Comparison", *, tolerance_s: float) -> bool | None:
    """Whether a recorded placement enacts the order relative to the finding loop."""
    from .chip import placed_time

    if finding.closure is None or variant.closure is None:
        return None
    old_view, new_view = finding.closure.observation.view, variant.closure.observation.view
    placement = new_view._placed_pairs.get(pair)
    old_raw, new_raw = old_view._raw_switches, new_view._raw_switches
    if any(key not in old_raw or key not in new_raw for key in pair.outcomes):
        return None
    matches, _, _ = _variant_crossings(finding, variant, math.inf)
    if any(matches.get(key) != key and not _same_raw(old_view, new_view, key, tolerance_s) for key in pair.outcomes):
        return False
    first = variant.variant.settled.get(pair)
    if first not in pair.outcomes:
        return None
    if placement is not None and placement.first != first:
        return False
    physical = {Change(channel, number): time_s for channel, rows in new_view.switches.items()
                for number, time_s, _ in rows}
    if any(key not in physical for key in pair.outcomes):
        return None
    if placement is None:
        return (old_raw[first].time_s < old_raw[pair.other(first)].time_s
                and physical[first] < physical[pair.other(first)]
                and all(abs(physical[key] - old_raw[key].time_s) <= tolerance_s
                        and abs(new_raw[key].time_s - old_raw[key].time_s) <= tolerance_s
                        for key in pair.outcomes))
    old_moved_s, old_anchor_s = old_raw[placement.moved].time_s, old_raw[placement.fixed].time_s
    expected = placed_time(old_moved_s, old_anchor_s, placement.lead_ns, placement.first == placement.moved)
    if expected == old_moved_s:
        return (physical[first] < physical[pair.other(first)]
                and all(abs(physical[key] - old_raw[key].time_s) <= tolerance_s for key in pair.outcomes))
    # The lead is the placement's own. The change that stays may only have moved if the firmware already acted otherwise before.
    answered = first_difference_ns(finding.closure, variant.closure) < min(old_anchor_s, placement.anchor_s) * NS
    return (abs((placement.moved_to_s - placement.anchor_s) - (expected - old_anchor_s)) <= 1 / NS
            and abs(placement.anchor_s - old_anchor_s) <= (tolerance_s if answered else 1 / NS)
            and abs(physical[placement.fixed] - placement.anchor_s) <= 1 / NS
            and abs(physical[placement.moved] - placement.moved_to_s) <= 1 / NS)


def enacts_triple(closure: Closure, triple: Triple, order: TripleOrder, tolerance_s: float) -> bool:
    """Check the physical witness and what was actually delivered (or gated out) in this loop."""
    view = closure.observation.view
    witness = view._placed_triples.get(triple)
    if witness is None or witness.order != order:
        return False
    ticks = tuple(whole_ns(time_s) for time_s in witness.times_s)
    ranks = {tick: i for i, tick in enumerate(sorted(set(ticks)))}
    if tuple(ranks[tick] for tick in ticks) != order.ticks:
        return False
    reset = next((i for i, key in enumerate(triple.changes) if key.channel == ENABLE), None)
    physically_after = tuple(i for i, time_s in enumerate(witness.times_s) if reset is not None
                             and ticks[i] == ticks[reset] and time_s > witness.times_s[reset])
    if physically_after != order.after_reset:
        return False
    for key, time_s in zip(triple.changes, witness.times_s, strict=True):
        raw = view._raw_switches.get(key)
        if raw is None or (key.number, time_s, raw.value) not in view.switches.get(key.channel, ()):
            return False
        # Off-time crossings are real placements, but must not be reported as events at the cut.
        delivered = reset is None or time_s <= witness.times_s[reset]
        observed = any(exchange.event.channel == key.channel and exchange.time_s == time_s
                       and exchange.crossing is raw.crossing for exchange in view.exchanges)
        if delivered != observed:
            return False
    events = closure.observation.events
    latest_ns = max(ticks)
    difference = first_difference(closure.inputs, events, tolerance_s * NS)
    return ((difference is None or difference.at_ns > latest_ns)
            and not first_disorder(closure.inputs, events, math.inf))


def placed_triple(triple: Triple, finding: "Comparison", variant: "Comparison", *, tolerance_s: float) -> bool:
    """Check all three raw lineages together, even when a crossing is gated off in one loop."""
    old, new = finding.closure, variant.closure
    order = variant.variant.settled.get(triple)
    if old is None or new is None or not isinstance(order, TripleOrder):
        return False
    old_view, new_view = old.observation.view, new.observation.view
    expected = old_view._triple_plans.get(triple, {}).get(order)
    if expected is None or new.inputs != new.observation.events or not enacts_triple(new, triple, order, tolerance_s):
        return False
    actual = new_view._placed_triples[triple].times_s
    if any(not _same_raw(old_view, new_view, key, tolerance_s)
           or old_view._raw_switches[key].source != new_view._raw_switches[key].source
           or old_view._raw_switches[key].was_set or new_view._raw_switches[key].was_set for key in triple.changes):
        return False
    # A loop that reaches the right order but shrinks its tested extremal gap is not evidence.
    if order.timing:
        want, got = (tuple(map(whole_ns, times)) for times in (expected, actual))
        if tuple(tick - min(want) for tick in want) != tuple(tick - min(got) for tick in got):
            return False
    # An enacted order alone is not proof that this variant explores the finding's timing.
    answered_ns = first_difference_ns(old, new)
    return all(abs(a - b) <= (1 / NS if min(a, b) * NS <= answered_ns else tolerance_s)
               for a, b in zip(actual, expected, strict=True))
