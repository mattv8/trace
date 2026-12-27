"""Matching a variant to its finding loop."""

from dataclasses import replace

from tests.test_coupling_chip import ENABLE, HORIZON_S, STEADY, US, declaration, waves
from tests.test_coupling_lineage import closure
from tracecad.sim.firmware.chip import ChipBoundary
from tracecad.sim.firmware.corner import Comparison
from tracecad.sim.firmware.history import GuestRun, Observation, PadChange
from tracecad.sim.firmware.lineage import match_variant, placed_order
from tracecad.sim.firmware.loop import Closure
from tracecad.sim.firmware.variants import NOMINAL, Change, Pair, Variant


def comparison(**kwargs):
    return Comparison(NOMINAL, closure=closure(**kwargs))


def test_variant_events_are_matched_by_position_not_time():
    before = comparison(switches=[(10000, 1), (20000, 0)])
    after = comparison(switches=[(100000, 1), (200000, 0)])
    result = match_variant(before, after, end_ns=1000000)
    assert result.inputs == {Change("gpio1", 0): Change("gpio1", 0), Change("gpio1", 1): Change("gpio1", 1)}


def test_variant_different_reaction_sequences_are_unconfirmed():
    before = comparison(pads=[PadChange(10000, 2, "1", "N"), PadChange(20000, 2, "0", "N")])
    after = comparison(pads=[PadChange(10000, 2, "1", "N"), PadChange(20000, 2, "Z", "N")])
    result = match_variant(before, after, end_ns=1000000)
    assert (2, 10000) in result.pads
    assert (2, 20000) in result.mismatched_pads


def test_unmapped_reaction_is_not_positive_mismatch():
    from tracecad.sim.firmware.history import InputEvent

    before = comparison(inputs=[InputEvent(10000, "gpio1", 1)],
                        pads=[PadChange(20000, 2, "1", "N")])
    after = comparison(pads=[PadChange(20000, 2, "1", "N")])
    result = match_variant(before, after, end_ns=1000000)
    assert (2, 20000) in result.unconfirmed_pads
    assert not result.mismatched_pads


def test_same_input_prefix_across_different_nanosecond_grouping():
    from tracecad.sim.firmware.history import InputEvent

    old = closure(inputs=[InputEvent(10000, "gpio1", 1), InputEvent(10000, "gpio2", 1)],
                  pads=[PadChange(20000, 2, "1", "N")])
    new = closure(inputs=[InputEvent(10000, "gpio1", 1), InputEvent(10001, "gpio2", 1)],
                  pads=[PadChange(20000, 2, "1", "N")])
    old_view = replace(old.observation.view, switches={"gpio1": ((0, 10e-6, 1),), "gpio2": ((0, 10e-6, 1),)})
    new_view = replace(new.observation.view, switches={"gpio1": ((0, 10e-6, 1),), "gpio2": ((0, 10.001e-6, 1),)})
    old = replace(old, observation=replace(old.observation, view=old_view))
    new = replace(new, observation=replace(new.observation, view=new_view))
    result = match_variant(Comparison(NOMINAL, closure=old), Comparison(NOMINAL, closure=new),
                           end_ns=1000000)
    assert result.pads == {(2, 20000): (2, 20000)}


def test_missing_observation_exchange_does_not_crash():
    from tracecad.sim.firmware.history import InputEvent

    before = comparison(inputs=[InputEvent(10000, "gpio1", 1), InputEvent(900000, "gpio1", 0)],
                        switches=[(10000, 1), (900000, 0)], pads=[PadChange(20000, 2, "1", "N")])
    after = comparison(inputs=before.closure.inputs, switches=[(10000, 1)],
                       pads=[PadChange(20000, 2, "1", "N")])
    result = match_variant(before, after, end_ns=1000000)
    assert isinstance(result.unconfirmed_pads, frozenset)


def test_repeated_input_interval_reuses_trigger_work(monkeypatch):
    from tracecad.sim.firmware import lineage
    from tracecad.sim.firmware.history import InputEvent

    class CountedExchanges(dict):
        visits = 0

        def get(self, key, default=None):
            type(self).visits += 1
            return super().get(key, default)

    original = lineage._told_exchanges
    monkeypatch.setattr(lineage, "_told_exchanges", lambda run: CountedExchanges(original(run)))
    events = [InputEvent(1000 * (i + 1), "gpio1", i % 2) for i in range(60)]
    pads = [PadChange(100000 + i * 10, 2, "1", "N") for i in range(100)]
    item = comparison(inputs=events, switches=[(e.at_ns, e.value) for e in events], pads=pads)
    result = match_variant(item, item, end_ns=1000000)
    assert len(result.pads) == len(pads)
    assert CountedExchanges.visits <= 2 * len(events)


def test_off_time_pulse_does_not_renumber_on_time_crossings():
    boots = ((0.0, 30e-6), (100e-6, 1e-3))
    before = comparison(switches=[(10000, 1), (20000, 0), (40000, 1), (50000, 0), (110000, 1)], on=boots)
    after = comparison(switches=[(10000, 1), (20000, 0), (40000, 1), (50000, 0), (60000, 1), (70000, 0), (110000, 1)], on=boots)
    result = match_variant(before, after, end_ns=1000000)
    assert result.inputs[Change("gpio1", 0)] == Change("gpio1", 0)
    assert result.inputs[Change("gpio1", 1)] == Change("gpio1", 1)
    assert Change("gpio1", 2) not in result.inputs


def test_gated_placement_matches_finding_waveform():
    enable = [(0, 3.3), (0.05 - 1e-9, 3.3), (0.05 + 1e-9, 0.0), (HORIZON_S, 0.0)]
    rise = 0.05 + 1.5 * US
    pin = [(0, 0.0), (rise - 1e-9, 0.0), (rise + 1e-9, 3.3), (HORIZON_S, 3.3)]
    chip = declaration(enable={"pad": "8", "thresholds": ENABLE, "minimum_low_s": 0.0})
    pair = Pair(Change("enable", 0), Change("gpio34", 0), at_s=0.0)

    def observe(variant):
        view = ChipBoundary(chip, HORIZON_S, variant).observe(waves(STEADY, enable, pin))
        loop = Closure(view.events, GuestRun(()), Observation(view.events, view), 1, 1, 100000000, 100000000)
        return Comparison(variant, closure=loop)

    finding = observe(NOMINAL)
    variant = observe(Variant("placed", {pair: pair.two}))
    assert placed_order(pair, finding, variant, tolerance_s=1e-6) is True
    natural = observe(Variant("natural", {pair: pair.one}))
    assert placed_order(pair, finding, natural, tolerance_s=1e-6) is True
    natural_view = replace(natural.closure.observation.view, _placed_pairs={})
    natural_loop = replace(natural.closure, observation=replace(natural.closure.observation, view=natural_view))
    assert placed_order(pair, finding, replace(natural, closure=natural_loop), tolerance_s=1e-6) is True
    assert placed_order(pair, finding, observe(NOMINAL), tolerance_s=1e-6) is None
    placement = variant.closure.observation.view._placed_pairs[pair]
    bad_view = replace(variant.closure.observation.view, _placed_pairs={pair: replace(placement, moved_to_s=0.04)})
    bad_loop = replace(variant.closure, observation=replace(variant.closure.observation, view=bad_view))
    assert placed_order(pair, finding, replace(variant, closure=bad_loop), tolerance_s=1e-6) is False
    shift = 0.1e-6
    view = variant.closure.observation.view
    switches = {channel: tuple((number, time + shift if Change(channel, number) in pair.outcomes else time, value)
                               for number, time, value in rows) for channel, rows in view.switches.items()}
    shifted_placement = replace(placement, anchor_s=placement.anchor_s + shift, moved_to_s=placement.moved_to_s + shift)
    shifted_view = replace(view, switches=switches, _placed_pairs={pair: shifted_placement})
    shifted_loop = replace(variant.closure, observation=replace(variant.closure.observation, view=shifted_view))
    assert placed_order(pair, finding, replace(variant, closure=shifted_loop), tolerance_s=1e-6) is False
