"""Tests for matching events across solver runs."""

import math
from dataclasses import replace
from types import SimpleNamespace

import pytest

from tracecad.sim.firmware.chip import ChipView, Exchange, Waveforms
from tracecad.sim.firmware.history import GuestRun, InputEvent, Observation, PadChange
from tracecad.sim.firmware.lineage import first_difference_ns, match_refined, on_time
from tracecad.sim.firmware.loop import Closure
from tracecad.sim.firmware.variants import Change


def closure(*, switches=(), inputs=(), pads=(), on=((0.0, 0.001),)):
    waves = Waveforms((0, 0.001), (3.3, 3.3), None, {})
    view = ChipView((), (), frozenset(), on, on, waves, 0.001, 0.001,
                    switches={"gpio1": tuple((i, t * 1e-9, v) for i, (t, v) in enumerate(switches))})
    return Closure(tuple(inputs), GuestRun(tuple(pads)), Observation((), view), 1, 1, 1000000, 1000000)


def matching(nominal, fixed, finer, corrected=None, end_ns=1000000):
    return match_refined(nominal, fixed, finer, corrected, tolerance_s=1e-6,
                         ratio=2, end_ns=end_ns, supply={"operating_v": [1, 4]})


def test_identical_switches_are_confirmed():
    a = closure(switches=[(10000, 1), (20000, 0)])
    result = matching(a, a, a)
    assert result.inputs == {Change("gpio1", 0): Change("gpio1", 0), Change("gpio1", 1): Change("gpio1", 1)}
    assert not result.unconfirmed_inputs
    assert math.isinf(first_difference_ns(a, a))


def test_off_time_switch_is_ignored():
    a = closure(switches=[(10000, 1), (20000, 0)], on=((0, 15e-6),))
    assert [item[0] for item in on_time(a.observation.view)["gpio1"]] == [0]


@pytest.mark.parametrize(("corrected_at", "confirmed"), [(120000, True), (110000, False), (None, False)])
def test_corrected_solve_distinguishes_sliding_from_replacement(corrected_at, confirmed):
    nominal = closure(switches=[(100000, 1)])
    finer = closure(switches=[(110000, 1)], pads=[PadChange(50000, 2, "1", "N")])
    corrected = closure(switches=[(corrected_at, 1)]) if corrected_at is not None else None
    result = matching(nominal, nominal, finer, corrected)
    assert (Change("gpio1", 0) in result.inputs) is confirmed
    assert (Change("gpio1", 0) in result.unconfirmed_inputs) is not confirmed


def test_crossing_before_first_difference_and_stayed():
    nominal = closure(switches=[(10000, 1), (100000, 0)])
    finer = closure(switches=[(15000, 1), (100500, 0)], pads=[PadChange(50000, 2, "1", "N")])
    result = matching(nominal, nominal, finer)
    assert set(result.inputs) == {Change("gpio1", 0), Change("gpio1", 1)}


def test_prefix_ignores_pad_tail():
    a = closure(pads=[PadChange(10000, 2, "1", "N")])
    b = closure(pads=[PadChange(10000, 2, "1", "N"), PadChange(110000, 2, "Z", "N")])
    result = matching(a, a, b, end_ns=100000)
    assert result.pads == {(2, 10000): (2, 10000)}
    assert not result.unconfirmed_pads


def test_prefix_keeps_a_counterpart_just_beyond_cutoff():
    old = closure(switches=[(99000, 1)], pads=[PadChange(99000, 2, "1", "N")])
    new = closure(switches=[(101000, 1)], pads=[PadChange(101000, 2, "1", "N")])
    result = matching(old, old, new, end_ns=100000)
    assert Change("gpio1", 0) in result.unconfirmed_inputs
    assert result.pads == {(2, 99000): (2, 101000)}


def test_pad_same_reaction_nearest_and_replacement():
    original = closure(pads=[PadChange(t, 2, v, "N") for t, v in
                             [(415000, "1"), (500000, "Z"), (520000, "1"), (600000, "Z")]])
    replacement = closure(pads=[PadChange(t, 2, v, "N") for t, v in
                                [(400000, "1"), (410000, "Z"), (415000, "1"), (500000, "Z")]])
    result = matching(original, original, replacement)
    assert result.unconfirmed_pads
    simple = closure(pads=[PadChange(50000, 2, "1", "N"), PadChange(100000, 2, "Z", "N")])
    moved = closure(pads=[PadChange(50000, 2, "1", "N"), PadChange(97000, 2, "Z", "N")])
    assert len(matching(simple, simple, moved).pads) == 2


def test_first_difference_is_what_the_chip_does_to_its_circuit():
    """Told inputs are what the circuit does. Only the outputs and when the chip was told it is on drive the circuit."""
    a = closure(inputs=[InputEvent(10000, "gpio1", 1)])
    b = closure(inputs=[InputEvent(12000, "gpio1", 1)])
    assert first_difference_ns(a, b) == math.inf
    on, later = (closure(inputs=[InputEvent(at, "enable", 1)]) for at in (10000, 12000))
    assert first_difference_ns(on, later) == 10000
    out, moved = (closure(pads=[PadChange(at, 2, "1", "N")]) for at in (30000, 31000))
    assert first_difference_ns(out, moved) == 30000


def spell_closure(start_ns):
    start = start_ns * 1e-9
    end = 100e-6
    times = (0, start - 1e-6, start + 1e-6, end, 0.001)
    waves = Waveforms(times, (3, 3, 1, 1, 3), None, {})
    on = ((0, end),)
    view = ChipView((), (), frozenset(), on, on, waves, 0.001, 0.001)
    return Closure((), GuestRun(()), Observation((), view), 1, 1, 1000000, 1000000)


def test_spell_start_step_leg_must_stay_within_tolerance():
    supply = {"operating_v": [2, 4], "below_range": {"longest_s": 100e-6}}
    nominal = spell_closure(40000)
    moved = spell_closure(45000)
    good = match_refined(nominal, nominal, nominal, None, tolerance_s=1e-6,
                         ratio=2, end_ns=1000000, supply=supply)
    bad = match_refined(nominal, moved, nominal, None, tolerance_s=1e-6,
                        ratio=2, end_ns=1000000, supply=supply)
    assert len(good.spells) == 1
    assert set(bad.unconfirmed_spells) == set(good.spells)


def test_spell_in_another_boot_is_unconfirmed():
    supply = {"operating_v": [2, 4], "below_range": {"longest_s": 100e-6}}
    nominal = spell_closure(40000)
    finer = spell_closure(70000)
    view = finer.observation.view
    finer = replace(finer, observation=replace(finer.observation,
                    view=replace(view, on=((0, 50e-6), (60e-6, 100e-6)),
                                 longest_on=((0, 50e-6), (60e-6, 100e-6)))))
    result = match_refined(nominal, nominal, finer, None, tolerance_s=1e-6,
                           ratio=2, end_ns=1000000, supply=supply)
    assert result.unconfirmed_spells == {40000}


def test_crossing_in_unmatched_boot_is_unconfirmed():
    nominal = closure(switches=[(100000, 1)])
    finer = closure(switches=[(100000, 1)], on=((0, 50e-6), (80e-6, 0.001)))
    result = matching(nominal, nominal, finer)
    assert Change("gpio1", 0) in result.unconfirmed_inputs


def test_delivered_event_without_raw_counterpart_is_unconfirmed():
    event = InputEvent(100000, "gpio1", 1)
    crossing = object()
    initial = closure(switches=[(100000, 1)], inputs=[event])
    view = initial.observation.view
    exchange = Exchange(event, 100e-6, crossing, 100e-6, 100e-6)
    view = replace(view, exchanges=(exchange,), changes=((Change("gpio1", 0), SimpleNamespace(crossing=crossing)),))
    nominal = replace(initial, observation=replace(initial.observation, view=view))
    missing = replace(nominal, observation=replace(nominal.observation, view=replace(view, switches={"gpio1": ()})))
    assert matching(nominal, nominal, nominal).unconfirmed_events == frozenset()
    assert matching(nominal, nominal, missing).unconfirmed_events == {event}


@pytest.mark.parametrize("count", [100, 200, 400])
def test_crossing_candidates_are_indexed_once_per_view(count):
    class CountedSwitch:
        visits = 0

        def __init__(self, crossing):
            self._crossing = crossing

        @property
        def crossing(self):
            type(self).visits += 1
            return self._crossing

    events = [InputEvent(1000 * (i + 1), "gpio1", i % 2) for i in range(count)]
    crossings = [object() for _ in events]
    initial = closure(switches=[(event.at_ns, event.value) for event in events], inputs=events,
                      pads=[PadChange(1000 * (i + 1) + 100, 2, "1", "N") for i in range(count)])
    view = initial.observation.view
    view = replace(view, exchanges=tuple(Exchange(event, event.at_ns * 1e-9, crossing, 0, 0)
                                         for event, crossing in zip(events, crossings)),
                   changes=tuple((Change("gpio1", i), CountedSwitch(crossing))
                                 for i, crossing in enumerate(crossings)))
    observed = replace(initial, observation=replace(initial.observation, view=view))
    result = matching(observed, observed, observed)
    assert len(result.pads) == count
    assert CountedSwitch.visits <= 4 * count


def test_duplicate_crossing_candidates_remain_ambiguous():
    event = InputEvent(10000, "gpio1", 1)
    crossing = object()
    initial = closure(switches=[(10000, 1)], inputs=[event], pads=[PadChange(20000, 2, "1", "N")])
    view = initial.observation.view
    view = replace(view, exchanges=(Exchange(event, 10e-6, crossing, 0, 0),),
                   changes=((Change("gpio1", 0), SimpleNamespace(crossing=crossing)),
                            (Change("gpio1", 1), SimpleNamespace(crossing=crossing))))
    observed = replace(initial, observation=replace(initial.observation, view=view))
    result = matching(observed, observed, observed)
    assert not result.pads
    assert result.unconfirmed_pads == {(2, 20000)}
