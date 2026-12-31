"""The chip boundary on piecewise linear waveforms, where every event time is exact."""

from dataclasses import replace
from itertools import pairwise

import pytest
from pydantic import ValidationError

from tracecad.sim.firmware.chip import (
    ChipBoundary,
    Waveforms,
    undeclared_states,
)
from tracecad.sim.firmware.coupling_contracts import Coupling, check_links
from tracecad.sim.firmware.history import (
    GuestRun,
    InputEvent,
    PadChange,
    possible_levels,
)
from tracecad.sim.firmware.variants import (
    NOMINAL,
    REFINED,
    Change,
    Found,
    Pair,
    Period,
    Switching,
    Variant,
)

US = 1e-6
HORIZON_S = 0.1
UNTIL_S, END_S = 0.101, 0.102  # Up to here something can truly belong to the run, and then the loop ends.


def fraction(low=0.25, high=0.75, rising=0.6, falling=0.4):
    return {name: {"supply_fraction": value}
            for name, value in (("low", low), ("high", high), ("rising", rising), ("falling", falling))}


ENABLE = {"low": {"volts": 0.6}, "high": {"supply_fraction": 0.75}, "rising": {"supply_fraction": 0.5},
          "falling": {"supply_fraction": 0.5}}


def declaration(**changes):
    raw = {
        "id": "loop", "bench": "b", "ref": "U1", "target": "chip", "tolerance_s": 1e-6,
        "supply": {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6], "settle_s": 50 * US},
        "enable": {"pad": "8", "thresholds": ENABLE, "minimum_low_s": 50 * US}, "shortest_pulse_s": 1e-3,
        "pins": [{"gpio": 34, "pad": "9", "input": fraction()},
                 {"gpio": 18, "pad": "30", "output": {"high_ohm": 30.0, "low_ohm": 20.0}, "pull_ohm": 45000.0}],
        **changes,
    }
    return Coupling.model_validate(raw).model_dump(exclude_none=True)


def boundary(extreme=None, corner=None, **changes):
    """The declared chip, or one whose inputs all switch as early or as late as they validly can."""
    facts = [Switching(channel, direction) for channel in ("enable", "gpio34") for direction in ("rising", "falling")]
    settled = {fact: fact.outcomes[("early", "late").index(extreme)] for fact in facts} if extreme else {}
    return ChipBoundary(declaration(**changes), HORIZON_S, Variant("test", settled), corner)


def assuming(level, spells=()):
    """The chip with this level on GPIO18 while nobody can state it, or during these spells."""
    pads = {Period(18, 0): level} if level and not spells else {}
    return ChipBoundary(declaration(), HORIZON_S, Variant("test", pads=pads, held=level if spells else None, spells=spells))


def piecewise(times, points):
    """Sample a polyline at every time in `times`."""
    values = []
    for time in times:
        (t0, v0), (t1, v1) = next((a, b) for a, b in pairwise(points) if a[0] <= time <= b[0])
        values.append(v0 + (v1 - v0) * (time - t0) / (t1 - t0) if t1 > t0 else v1)
    return values


def waves(supply, enable=None, pin=None):
    lines = [line for line in (supply, enable, pin) if line]
    times = sorted({time for line in lines for time, _ in line} | {index * 1e-3 for index in range(101)})
    return Waveforms(times, piecewise(times, supply), piecewise(times, enable or supply),
                     {34: piecewise(times, pin or [(0, 0.0), (HORIZON_S, 0.0)])})


STEADY = [(0, 3.3), (HORIZON_S, 3.3)]


def events(view, channel=None):
    return [(event.at_ns, event.channel, event.value) for event in view.events
            if channel is None or event.channel == channel]


def test_chip_is_on_only_with_supply_and_enable():
    ramp = [(0, 0.0), (0.0033, 3.3), (HORIZON_S, 3.3)]
    enable = [(0, 0.0), (0.02, 0.0), (0.0533, 3.3), (HORIZON_S, 3.3)]
    view = boundary().observe(waves(ramp, enable))
    # The pin reaches half the supply at 0.02 + 0.0333 / 2 seconds.
    assert events(view, "enable") == [(0, "enable", 0), (36_650_000, "enable", 1)]
    assert view.on == ((pytest.approx(0.03665), UNTIL_S),)
    assert not view.doubts


def test_start_time_uncertainty_spans_the_undefined_enable_band():
    ramp = [(0, 0.0), (0.0033, 3.3), (HORIZON_S, 3.3)]
    enable = [(0, 0.0), (0.02, 0.0), (0.0533, 3.3), (HORIZON_S, 3.3)]
    view = boundary().observe(waves(ramp, enable))
    start = next(item for item in view.exchanges if item.event.value == 1)
    slope = 3.3 / 0.0333
    assert start.earliest_s == pytest.approx(0.02 + 0.6 / slope)
    assert start.latest_s == pytest.approx(0.02 + 0.75 * 3.3 / slope)
    early = events(boundary("early").observe(waves(ramp, enable)), "enable")[1][0]
    late = events(boundary("late").observe(waves(ramp, enable)), "enable")[1][0]
    assert early == pytest.approx(start.earliest_s * 1e9, abs=1)
    assert late == pytest.approx(start.latest_s * 1e9, abs=1)


def test_supply_below_its_power_on_level_turns_the_chip_off():
    dip = [(0, 3.3), (0.03, 3.3), (0.031, 1.0), (0.04, 1.0), (0.041, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(dip))
    off = 0.03 + 0.001 * (3.3 - 1.8) / 2.3
    on = 0.04 + 0.001 * (2.0 - 1.0) / 2.3
    assert events(view, "enable") == [(0, "enable", 1), (pytest.approx(off * 1e9, abs=1), "enable", 0),
                                      (pytest.approx(on * 1e9, abs=1), "enable", 1)]


def test_execution_outside_the_operating_range_is_reported_with_its_depth():
    sag = [(0, 3.3), (0.03, 3.3), (0.031, 2.3), (0.04, 2.3), (0.041, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(sag))
    (excursion,) = view.outside(3.0, 3.6)
    assert excursion.start_s == pytest.approx(0.0303)
    assert excursion.end_s == pytest.approx(0.0407)
    assert excursion.extreme_v == pytest.approx(2.3)
    assert not excursion.ends_off
    high = [(0, 3.3), (0.03, 3.3), (0.031, 3.9), (0.032, 3.3), (HORIZON_S, 3.3)]
    (excursion,) = boundary(enable=None).observe(waves(high)).outside(3.0, 3.6)
    assert excursion.extreme_v == pytest.approx(3.9)
    assert view.outside(2.2, 3.6) == []


def test_excursion_that_ends_with_the_chip_switched_off_says_so():
    dip = [(0, 3.3), (0.03, 3.3), (0.031, 1.0), (HORIZON_S, 1.0)]
    (excursion,) = boundary(enable=None).observe(waves(dip)).outside(3.0, 3.6)
    assert excursion.ends_off
    assert excursion.end_s == pytest.approx(0.03 + 0.001 * (3.3 - 1.8) / 2.3)


def test_excursions_while_the_chip_is_off_are_not_execution():
    dead = [(0, 0.0), (HORIZON_S, 0.0)]
    assert boundary(enable=None).observe(waves(dead)).outside(3.0, 3.6) == []


def test_start_before_the_supply_settles_is_a_doubt():
    ramp = [(0, 0.0), (0.0033, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(ramp))
    (doubt,) = view.doubts
    assert "supply" in doubt.text
    assert doubt.start_s == pytest.approx(0.002)


@pytest.mark.parametrize("valid_us, settled", [(40, False), (51, False), (53, True)])
def test_start_just_after_the_settling_time_is_a_doubt_while_the_solver_cannot_tell(valid_us, settled):
    """The supply needs 50 us, and two times of the solver can each be off by 1 us."""
    supply = [(0, 0.0), (0.01, 0.0), (0.01 + 1e-9, 3.3), (HORIZON_S, 3.3)]
    start = 0.01 + valid_us * US
    enable = [(0, 0.0), (start, 0.0), (start + 1e-9, 3.3), (HORIZON_S, 3.3)]
    doubts = boundary().observe(waves(supply, enable)).doubts
    assert ["before its supply has been valid" in doubt.text for doubt in doubts] == ([] if settled else [True])


@pytest.mark.parametrize("width_us, short", [(40, True), (51, True), (54, False), (80, False)])
def test_enable_pulse_below_the_recognition_limit_is_never_ignored(width_us, short):
    """The limit is 50 us. Up to 2 us above it the solver cannot tell."""
    edge = 1 * US
    start, end = 0.05, 0.05 + width_us * US
    enable = [(0, 3.3), (start, 3.3), (start + edge, 0.0), (end, 0.0), (end + edge, 3.3), (HORIZON_S, 3.3)]
    view = boundary().observe(waves(STEADY, enable))
    assert [value for _, _, value in events(view, "enable")] == [1, 0, 1]
    assert ["low for less than" in doubt.text for doubt in view.doubts] == [True] * short
    # The latest documented reaction: low for the whole minimum time.
    if not short:
        off = [events(boundary(how).observe(waves(STEADY, enable)), "enable")[1][0] for how in ("early", "late")]
        assert off == pytest.approx([(start + edge * share / 3.3 + late * US) * 1e9 for share, late in ((0.825, 0), (2.7, 50))], abs=1)


@pytest.mark.parametrize("share, off_after_us", [(1.0, 0), (0.6, 20), (0.2, 40), (0.0, 50)])
def test_chip_between_the_extremes_takes_part_of_the_time_to_notice_its_enable(share, off_after_us):
    """Of the 50 us that surely reset the chip."""
    enable = [(0, 3.3), (0.05, 3.3), (0.05 + 1e-9, 0.0), (0.0501, 0.0), (0.0501 + 1e-9, 3.3), (HORIZON_S, 3.3)]
    chip = ChipBoundary(declaration(), HORIZON_S, Variant("test", {Switching("enable", "falling"): share}))
    found = [(at_ns, value) for at_ns, _, value in events(chip.observe(waves(STEADY, enable)), "enable")]
    assert found == [(0, 1), (pytest.approx(5e7 + off_after_us * 1000, abs=2), 0), (pytest.approx(5.01e7, abs=2), 1)]


def test_enable_that_turns_around_inside_its_band_is_a_doubt():
    enable = [(0, 3.3), (0.05, 3.3), (0.051, 1.0), (0.06, 1.0), (0.061, 3.3), (HORIZON_S, 3.3)]
    view = boundary().observe(waves(STEADY, enable))
    (doubt,) = view.doubts
    assert "enable turns around between its guaranteed levels" in doubt.text
    assert doubt.start_s == pytest.approx(0.05 + 0.001 * (3.3 - 2.475) / 2.3)


@pytest.mark.parametrize("minimum_us, open_facts", [(50, {Switching("enable", "falling")}), (0.5, set())])
def test_chip_may_take_the_whole_minimum_low_time_to_notice_its_enable(minimum_us, open_facts):
    enable = [(0, 3.3), (0.05, 3.3), (0.05 + 1e-9, 0.0), (HORIZON_S, 0.0)]
    chip = boundary(enable={"pad": "8", "thresholds": ENABLE, "minimum_low_s": minimum_us * US})
    assert chip.observe(waves(STEADY, enable)).uncertain == open_facts


def test_inputs_reach_the_chip_only_while_it_is_on():
    enable = [(0, 0.0), (0.03, 0.0), (0.030001, 3.3), (0.07, 3.3), (0.070001, 0.0), (HORIZON_S, 0.0)]
    square = [(0, 0.0), (0.01, 0.0), (0.010001, 3.3), (0.02, 3.3), (0.020001, 0.0), (0.025, 0.0), (0.025001, 3.3),
              (0.05, 3.3), (0.050001, 0.0), (0.08, 0.0), (0.080001, 3.3), (HORIZON_S, 3.3)]
    view = boundary().observe(waves(STEADY, enable, square))
    on_ns = events(view, "enable")[1][0]
    assert events(view, "gpio34") == [(0, "gpio34", 0), (on_ns, "gpio34", 1),
                                      (pytest.approx(50_000_600, abs=1), "gpio34", 0)]


def test_input_levels_follow_the_supply():
    supply = [(0, 3.3), (0.02, 3.3), (0.06, 2.1), (HORIZON_S, 2.1)]
    pin = [(0, 1.5), (HORIZON_S, 1.5)]
    view = boundary(enable=None).observe(waves(supply, pin=pin))
    # 0.6 of the falling supply passes 1.5 V when the supply passes 2.5 V.
    crossing = 0.02 + 0.04 * (3.3 - 2.5) / 1.2
    assert events(view, "gpio34")[1] == (pytest.approx(crossing * 1e9, abs=1), "gpio34", 1)


def test_input_that_turns_around_inside_its_band_is_a_doubt():
    runt = [(0, 0.0), (0.04, 0.0), (0.045, 1.6), (0.05, 0.0), (HORIZON_S, 0.0)]
    (doubt,) = boundary(enable=None).observe(waves(STEADY, pin=runt)).doubts
    assert "gpio34 turns around between its guaranteed levels" in doubt.text
    assert doubt.start_s == pytest.approx(0.04 + 0.005 * 0.825 / 1.6)
    # At its extremes a chip notices the whole pulse, or nothing.
    assert [v for _, _, v in events(boundary("early", enable=None).observe(waves(STEADY, pin=runt)), "gpio34")] == [0, 1, 0]
    assert [v for _, _, v in events(boundary("late", enable=None).observe(waves(STEADY, pin=runt)), "gpio34")] == [0]


@pytest.mark.parametrize("switching, rise, fall", [
    ({}, 0.6, 0.4), ({"rising": 0.0}, 0.25, 0.4), ({"rising": 1.0}, 0.75, 0.4), ({"falling": 1.0}, 0.6, 0.75),
    ({"falling": 0.0}, 0.6, 0.25), ({"rising": 0.0, "falling": 0.0}, 0.25, 0.25), ({"rising": 1.0, "falling": 1.0}, 0.75, 0.75),
    ({"rising": 0.0, "falling": 1.0}, 0.25, 0.75), ({"rising": 0.5, "falling": 0.3}, 0.5, 0.4)])
def test_each_direction_of_an_input_switches_at_its_own_level(switching, rise, fall):
    """The longest and the shortest valid pulse need the two directions to differ."""
    hill = [(0, 0.0), (0.02, 0.0), (0.04, 3.3), (0.06, 3.3), (0.08, 0.0), (HORIZON_S, 0.0)]
    chip = ChipBoundary(declaration(enable=None), HORIZON_S, Variant("test", {Switching("gpio34", way): how for way, how in switching.items()}))
    times = [at_ns / 1e9 for at_ns, _, _ in events(chip.observe(waves(STEADY, pin=hill)), "gpio34")[1:]]
    assert times == pytest.approx([0.02 + 0.02 * rise, 0.08 - 0.02 * fall], abs=1e-9)


@pytest.mark.parametrize("rises_at, open_facts", [
    # The chip starts while the input is on its way. It can find either level, and for that both switching points matter.
    (0.045, {Switching("enable", "rising"), Switching("gpio34", "rising"), Switching("gpio34", "falling"), Found("gpio34", 0)}),
    (0.030, {Switching("enable", "rising")})])
def test_only_what_a_running_chip_could_notice_is_open(rises_at, open_facts):
    enable = [(0, 0.0), (0.05, 0.0), (0.05001, 3.3), (HORIZON_S, 3.3)]
    slow = [(0, 0.0), (0.01, 0.0), (0.02, 3.3), (0.025, 0.0), (rises_at, 0.0), (rises_at + 0.01, 3.3), (HORIZON_S, 3.3)]
    assert boundary().observe(waves(STEADY, enable, slow)).uncertain == open_facts


def test_every_exchange_keeps_its_solver_bracket():
    ramp = [(0, 0.0), (0.04, 0.0), (0.06, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(STEADY, pin=ramp))
    rise = next(item for item in view.exchanges if item.event == InputEvent(52_000_000, "gpio34", 1))
    assert rise.crossing.before_s <= 0.052 <= rise.crossing.after_s
    assert rise.crossing.after_s - rise.crossing.before_s == pytest.approx(1e-3)


def test_switching_time_that_nothing_tries_is_known_to_the_length_of_its_band():
    """The input passes its band in 0.5 us, less than the tolerance."""
    pin = [(0, 0.0), (0.05, 0.0), (0.05 + 1 * US, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(STEADY, pin=pin))
    rise = view.exchanges[-1]
    assert (rise.earliest_s - 0.05, rise.latest_s - 0.05) == pytest.approx(
        (0.25 * US, 0.75 * US), rel=1e-6, abs=0
    )
    assert not view.uncertain


def test_event_time_is_never_before_its_cause():
    pin = [(0, 0.0), (0.0400000003, 0.0), (0.0400000103, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(STEADY, pin=pin))
    rise = view.exchanges[-1]
    assert rise.crossing.time_s == pytest.approx(0.0400000063, abs=1e-12)
    assert rise.event.at_ns == 40_000_007


def test_detector_acts_on_a_supply_below_its_level():
    """Patch 0021 of the emulator compares strictly, so a supply at exactly the level does not trigger it."""
    supply = {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [2.4, 3.6], "settle_s": 0.0, "detector_v": [2.43, 2.48]}
    for volts, count in ((2.42, 0), (2.43, 1), (2.45, 1), (2.48, 2)):
        view = boundary(enable=None, supply=supply).observe(waves([(0, volts), (HORIZON_S, volts)]))
        assert events(view, "detector") == [(0, "detector", count)]


def test_detector_channel_counts_the_levels_below_the_supply():
    supply = {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6], "settle_s": 0.0,
              "detector_v": [2.43, 2.48, 2.8]}
    dip = [(0, 3.3), (0.03, 3.3), (0.04, 2.45), (0.05, 2.45), (0.06, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None, supply=supply).observe(waves(dip))
    times = [0.03 + 0.01 * (3.3 - level) / 0.85 for level in (2.8, 2.48)]
    times += [0.05 + 0.01 * (level - 2.45) / 0.85 for level in (2.48, 2.8)]
    assert events(view, "detector") == [(0, "detector", 3)] + [
        (pytest.approx(time * 1e9, abs=1), "detector", value) for time, value in zip(times, (2, 1, 2, 3), strict=True)]
    shifted = boundary(enable=None, supply=supply, corner={"detector_offset_v": 0.1}).observe(waves(dip))
    assert [value for _, _, value in events(shifted, "detector")] == [3, 2, 1, 0, 1, 2, 3]


@pytest.mark.parametrize("level, valid", [(3.3, True), (1.5, False), (0.0, False)])
def test_boot_strap_is_checked_at_every_start(level, valid):
    pins = [{"gpio": 34, "pad": "9", "input": fraction(), "strap": "1"}]
    enable = [(0, 0.0), (0.03, 0.0), (0.030001, 3.3), (HORIZON_S, 3.3)]
    pin = [(0, level), (HORIZON_S, level)]
    doubts = boundary(pins=pins).observe(waves(STEADY, enable, pin)).doubts
    assert any("boot" in doubt.text for doubt in doubts) is not valid


@pytest.mark.parametrize("falls_us, valid", [(-1.5, False), (1.5, False), (2.5, True)])
def test_boot_strap_has_to_hold_for_as_long_as_the_solver_cannot_place_the_start(falls_us, valid):
    enable = [(0, 0.0), (0.03, 0.0), (0.03 + 1e-9, 3.3), (HORIZON_S, 3.3)]
    falls = 0.03 + falls_us * US
    pin = [(0, 3.3), (falls, 3.3), (falls + 1e-9, 0.0), (HORIZON_S, 0.0)]
    doubts = boundary(pins=[{"gpio": 34, "pad": "9", "input": fraction(), "strap": "1"}]).observe(waves(STEADY, enable, pin)).doubts
    assert any("boot" in doubt.text for doubt in doubts) is not valid


@pytest.mark.parametrize("after_s, sent, open_", [(-1e-6, True, True), (0.9e-3, True, True), (1.1e-3, True, False), (2.1e-3, False, False)])
def test_what_comes_after_the_run_is_sent_until_the_loop_ends(after_s, sent, open_):
    """An edge just after the end may truly come before it. So the firmware hears of it, and what is open about it is settled."""
    at = HORIZON_S + after_s
    pin = [(0, 0.0), (at, 0.0), (at + 1e-5, 3.3), (HORIZON_S + 0.01, 3.3)]
    times = sorted({time for time, _ in pin} | {HORIZON_S, END_S})
    view = boundary(enable=None).observe(Waveforms(times, [3.3] * len(times), [3.3] * len(times), {34: piecewise(times, pin)}))
    assert len(events(view, "gpio34")) == 1 + sent
    assert view.uncertain == ({Switching("gpio34", "rising")} if open_ else set())
    assert view.on == ((0.0, UNTIL_S),)


@pytest.mark.parametrize("gap_us, found", [(1.5, True), (-1.5, True), (2.5, False)])
def test_changes_that_the_solver_cannot_order_are_a_fact(gap_us, found):
    """The enable falls at 50 ms, and the input rises a little before or after it."""
    enable = [(0, 3.3), (0.05 - 1e-9, 3.3), (0.05 + 1e-9, 0.0), (HORIZON_S, 0.0)]
    rises = 0.05 + gap_us * US
    pin = [(0, 0.0), (rises - 1e-9, 0.0), (rises + 1e-9, 3.3), (HORIZON_S, 3.3)]
    chip = {"enable": {"pad": "8", "thresholds": ENABLE, "minimum_low_s": 0.0}}
    pair = Pair(Change("enable", 0), Change("gpio34", 0), at_s=0.0)
    assert boundary(**chip).observe(waves(STEADY, enable, pin)).uncertain == ({pair} if found else set())
    off_ns = events(boundary(**chip).observe(waves(STEADY, enable, pin)), "enable")[1][0]
    for first, expected in ((Change("gpio34", 0), [(0, "gpio34", 0), (pytest.approx(off_ns - 2000, abs=1), "gpio34", 1)]),
                            (Change("enable", 0), [(0, "gpio34", 0)])):
        settled = ChipBoundary(declaration(**chip), HORIZON_S, Variant("test", {pair: first}))
        if found:
            assert events(settled.observe(waves(STEADY, enable, pin)), "gpio34") == expected


def power_and_enable(on_v=2.0, gap_s=0.0):
    """The supply rises through on_v at 50 ms. The enable falls through its switching level gap_s later."""
    supply = [(0, 0.0), (0.04, 0.0), (0.05, on_v), (0.056, 3.3), (HORIZON_S, 3.3)]
    enable = [(0, 3.3), (0.05 + gap_s - 1e-6, 3.3), (0.05 + gap_s + 1e-6, 2 * on_v / 2 - 3.3), (HORIZON_S, -1.3)]
    chip = {"supply": {"pad": "3", "on_v": on_v, "off_v": on_v, "operating_v": [on_v, 3.6], "settle_s": 0.0},
            "enable": {"pad": "8", "minimum_low_s": 0.0, "thresholds": {name: {"volts": on_v / 2} for name in ENABLE}}}
    return boundary(**chip).observe(waves(supply, enable))


def test_power_and_enable_that_change_together_do_not_start_the_chip():
    """Found in review: applied one after the other they started a chip that is never allowed to run."""
    view = power_and_enable()
    assert events(view, "enable") == [(0, "enable", 0)]
    assert view.on == ()
    assert [doubt.text for doubt in view.doubts] == ["the chip is on or off for less time than the solver can resolve"]


@pytest.mark.parametrize("gap_us, starts, unsure", [(-5, 0, False), (-1, 0, True), (1, 1, True), (5, 1, False)])
def test_start_that_the_solver_cannot_resolve_is_a_doubt(gap_us, starts, unsure):
    """With a tolerance of 1 us, two crossings 2 us apart may be in the other order."""
    view = power_and_enable(gap_s=gap_us * US)
    assert len(view.on) == starts
    assert any("less time than the solver" in doubt.text for doubt in view.doubts) is unsure


@pytest.mark.parametrize("width_us, unsure", [(1, True), (3, False)])
def test_pulse_shorter_than_the_error_of_its_two_edges_is_a_doubt(width_us, unsure):
    start, edge = 0.05, 1e-9
    pulse = [(0, 0.0), (start, 0.0), (start + edge, 3.3), (start + width_us * US, 3.3), (start + width_us * US + edge, 0.0), (HORIZON_S, 0.0)]
    view = boundary(enable=None).observe(waves(STEADY, pin=pulse))
    assert [doubt.text for doubt in view.doubts] == ["gpio34 changes and returns in less time than the solver can resolve"] * unsure


def test_pad_states_become_a_driver_and_a_weak_pull():
    run = GuestRun(pads=(PadChange(0, 18, "Z", "D"), PadChange(100, 18, "0", "N"), PadChange(500, 18, "1", "N"),
                         PadChange(900, 18, "1", "U"), PadChange(2000, 18, "Z", "U")))
    nets = {"18": {"net": "OUT", "supply_net": "3V3", "at": {"ref": "U1", "pad": "30"}}}
    driver, pull = boundary().drivers(run, nets)
    assert driver == {"id": "chip-gpio18", **nets["18"], "high_ohm": 30.0, "low_ohm": 20.0, "edge_s": 1e-9, "states": [
        {"time_s": 0.0, "level": "Z"}, {"time_s": 1e-7, "level": "0"}, {"time_s": 5e-7, "level": "1"},
        {"time_s": 2e-6, "level": "Z"}]}
    assert (pull["id"], pull["high_ohm"], pull["low_ohm"]) == ("chip-gpio18-pull", 45000.0, 45000.0)
    assert [state["level"] for state in pull["states"]] == ["0", "Z", "1"]


def test_corner_scales_the_chip_resistances():
    run = GuestRun(pads=(PadChange(0, 18, "1", "U"),))
    nets = {"18": {"net": "OUT", "supply_net": "3V3"}}
    driver, pull = boundary(corner={"drive_scale": 2.0, "pull_scale": 0.5}).drivers(run, nets)
    assert (driver["high_ohm"], driver["low_ohm"], pull["high_ohm"]) == (60.0, 40.0, 22500.0)


def test_unknown_drive_takes_the_assumed_level():
    run = GuestRun(pads=(PadChange(0, 18, "X", "N"), PadChange(100, 18, "1", "N")))
    nets = {"18": {"net": "OUT", "supply_net": "3V3"}}
    for unknown, level in ((None, "Z"), ("0", "0"), ("1", "1")):
        (driver,) = assuming(unknown).drivers(run, nets)
        assert driver["states"][0]["level"] == level


def test_pads_of_a_chip_outside_its_range_take_the_assumed_level():
    """Only while a level is given: the nominal loop keeps what the emulator says."""
    run = GuestRun(pads=(PadChange(0, 18, "0", "N"), PadChange(100, 18, "1", "U"), PadChange(500, 18, "Z", "N")))
    nets = {"18": {"net": "OUT", "supply_net": "3V3"}}
    found = {level: [(round(state["time_s"] * 1e9), state["level"]) for state in
                     assuming(level, ((200, 400),)).drivers(run, nets)[0]["states"]]
             for level in (None, "0", "1")}
    assert found == {None: [(0, "0"), (100, "1"), (500, "Z")], "0": [(0, "0"), (100, "1"), (200, "0"), (400, "1"), (500, "Z")],
                     "1": [(0, "0"), (100, "1"), (500, "Z")]}


def test_partly_known_drive_is_released_or_driven_to_its_only_level():
    """The pad is as near to the level as its record allows. Found in review: both levels used to give the same drive."""
    run = GuestRun(pads=(PadChange(0, 18, "Z0", "N"), PadChange(100, 18, "Z1", "N"), PadChange(200, 18, "X", "N")))
    nets = {"18": {"net": "OUT", "supply_net": "3V3"}}
    found = {level: [state["level"] for state in assuming(level).drivers(run, nets)[0]["states"]]
             for level in (None, "0", "Z", "1")}
    assert found == {None: ["Z"], "0": ["0", "Z", "0"], "Z": ["Z"], "1": ["Z", "1"]}


@pytest.mark.parametrize("records, levels", [
    ([("Z0", "N", 5000)], ("0", "Z")), ([("Z1", "N", 5000)], ("Z", "1")), ([("X", "N", 5000)], ("0", "Z", "1")),
    ([("Z", "X", 5000)], ("0", "Z", "1")),  # A pull that nobody can state: down, none or up.
    ([("X", "N", 224), ("Z0", "N", 26_000)], ("0", "1")),  # ESP-IDF. High for 224 ns and then released is as good as released.
    ([("X", "N", 2000), ("Z0", "N", 26_000)], ("0", "Z", "1")), ([("X", "N", 500)], ("0", "1"))])
def test_levels_of_an_unknown_period_are_the_states_that_its_records_allow(records, levels):
    """The tolerance is 1 us."""
    assert possible_levels([(PadChange(0, 18, drive, pull), lasts_ns) for drive, pull, lasts_ns in records], 1000) == levels


def test_every_change_that_the_circuit_gets_from_a_pad_has_a_kind():
    """Found in review: a pull that switches on moved the net, but nothing moved the pull."""
    states = ("Z", "N"), ("Z", "U"), ("0", "U"), ("0", "N"), ("1", "D"), ("Z", "N"), ("Z", "N"), ("Z", "D"), ("Z", "U")
    chip = boundary()
    run = GuestRun(tuple(PadChange(index * 1000, 18, *state) for index, state in enumerate(states)))
    assert [step[0] for step in chip.schedule(run)[18]] == [0, 1000, 2000, 3000, 4000, 5000, 7000, 8000]
    directions = [chip.kinds(run)[18, number][1] for number in range(1, 8)]
    # A pull-up; driven low; no more pull-up; driven high; released from high and from a pull-down; a pull-down; a pull-up.
    assert directions == [1, -1, -1, 1, 0, -1, 1]


def test_moves_apply_to_drives_and_pulls_alike():
    run = GuestRun((PadChange(0, 18, "Z", "N"), PadChange(5000, 18, "Z", "U"), PadChange(9000, 18, "1", "N")))
    later = ChipBoundary(declaration(), HORIZON_S, Variant("later", moves={(18, 1): 700, (18, 2): -300}))
    drive, pull = later.drivers(run, {"18": {}})
    assert [(state["time_s"], state["level"]) for state in drive["states"]] == [(0.0, "Z"), (pytest.approx(8.7e-6), "1")]
    assert [(state["time_s"], state["level"]) for state in pull["states"]] == [
        (0.0, "Z"), (pytest.approx(5.7e-6), "1"), (pytest.approx(8.7e-6), "Z")]


def test_inputs_that_pass_their_undefined_range_quickly_add_up():
    """Each edge takes 0.8 us from 25 to 75 %, so another chip sees it up to 0.4 us earlier or later. The tolerance is 1 us."""
    def seen(edges, variant=NOMINAL):
        line = [(0.0, 0.0)]
        for number in range(1, edges + 1):
            before, after = (0.0, 3.3) if number % 2 else (3.3, 0.0)
            line += [(number * 5e-3, before), (number * 5e-3 + 1.6 * US, after)]
        middle = [{"gpio": 34, "pad": "9", "input": fraction(rising=0.5, falling=0.5)}]
        chip = ChipBoundary(declaration(enable=None, pins=middle), HORIZON_S, variant)
        view = chip.observe(waves(STEADY, pin=[*line, (HORIZON_S, line[-1][1])]))
        return view.passed_s, view.uncertain

    assert seen(1) == (pytest.approx(0.4 * US, rel=1e-3), frozenset())
    assert seen(2) == (pytest.approx(0.8 * US, rel=1e-3), frozenset())
    passed_s, (longest,) = seen(4)
    assert (passed_s, longest.channel) == (pytest.approx(0.8 * US, rel=1e-3), "gpio34")
    # Rising and falling take as long here, so by a rounding error a finer loop could take the other one, and differ.
    assert seen(4, REFINED) == (pytest.approx(1.6 * US, rel=1e-3), frozenset())


def test_unknown_pull_is_bounded_by_both_pulls_and_leaves_the_drive_alone():
    run = GuestRun(pads=(PadChange(0, 18, "Z", "N"), PadChange(1000, 18, "Z", "X"), PadChange(2000, 18, "0", "N")))
    nets = {"18": {"net": "OUT", "supply_net": "3V3"}}
    states = {level: {pad["id"]: [state["level"] for state in pad["states"]]
                      for pad in assuming(level).drivers(run, nets)}
              for level in (None, "0", "1")}
    assert states == {None: {"chip-gpio18": ["Z", "0"]},
                      "0": {"chip-gpio18": ["Z", "0"], "chip-gpio18-pull": ["Z", "0", "Z"]},
                      "1": {"chip-gpio18": ["Z", "0"], "chip-gpio18-pull": ["Z", "1", "Z"]}}


@pytest.mark.parametrize("pin, change, words", [
    ({"gpio": 18, "pad": "30", "input": fraction()}, PadChange(5000, 18, "1", "N"), "GPIO18 drives, but is declared as an input"),
    ({"gpio": 18, "pad": "30", "input": fraction()}, PadChange(5000, 18, "X", "N"), "GPIO18 may drive, but is declared as an input"),
    ({"gpio": 18, "pad": "30", "input": fraction()}, PadChange(5000, 18, "Z", "U"), "internal pull, but"),
    ({"gpio": 18, "pad": "30", "input": fraction()}, PadChange(5000, 18, "Z", "X"), "may have an internal pull"),
    ({"gpio": 18, "pad": "30", "output": {"high_ohm": 30.0, "low_ohm": 20.0}}, PadChange(5000, 18, "Z", "D"), "internal pull, but"),
    ({"gpio": 18, "pad": "30", "output": {"high_ohm": 30.0, "low_ohm": 20.0}}, PadChange(5000, 18, "Z", "X"), "may have an internal pull"),
    ({"gpio": 18, "pad": "30", "output": {"high_ohm": 30.0, "low_ohm": 20.0}}, PadChange(5000, 18, "1", "D"), None),
    ({"gpio": 18, "pad": "30", "input": fraction(), "pull_ohm": 45000.0}, PadChange(5000, 18, "Z", "U"), None),
])
def test_what_the_declaration_leaves_out_is_named(pin, change, words):
    run = GuestRun(pads=(PadChange(0, 18, "Z", "N"), change, replace(change, at_ns=9000)))
    found = undeclared_states(declaration(pins=[pin])["pins"], run)
    assert [doubt.start_s for doubt in found] == ([5e-6] if words else [])
    assert all(words in doubt.text and "GPIO18" in doubt.text for doubt in found)


def test_changes_one_nanosecond_apart_keep_both_edges():
    run = GuestRun(pads=(PadChange(0, 18, "0", "N"), PadChange(7, 18, "1", "N"), PadChange(8, 18, "0", "N")))
    (driver,) = boundary().drivers(run, {"18": {"net": "OUT", "supply_net": "3V3"}})
    assert driver["edge_s"] < 1e-9
    assert [state["level"] for state in driver["states"]] == ["0", "1", "0"]


def test_chip_current_follows_the_power_state():
    supply = {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6], "settle_s": 0.0,
              "current": {"on_a": 0.1, "off_a": 1e-5, "knee_v": 1.0}}
    inputs = (InputEvent(0, "enable", 0), InputEvent(1_000_000, "enable", 1), InputEvent(5_000_000, "enable", 0))
    load = boundary(supply=supply).current(inputs)
    assert load["knee_v"] == 1.0
    assert load["points"] == [[0.0, 1e-5], [1e-3, 1e-5], [pytest.approx(1.001e-3), 0.1], [5e-3, 0.1],
                              [pytest.approx(5.001e-3), 1e-5], [pytest.approx(END_S), 1e-5]]
    assert boundary().current(inputs) is None


@pytest.mark.parametrize("change, message", [
    ({"pins": [{"gpio": 34, "pad": "9"}]}, "input, an output or both"),
    ({"pins": [{"gpio": 34, "pad": "8", "input": fraction()}]}, "declared once"),
    ({"pins": [{"gpio": 34, "pad": "9", "input": fraction(rising=0.8)}]}, "ordered"),
    ({"pins": [{"gpio": 18, "pad": "9", "output": {"high_ohm": 1.0, "low_ohm": 1.0}, "strap": "1"}]}, "strap"),
    ({"ignored": [{"gpio": 34, "reason": "not needed"}]}, "declared once"),
    ({"supply": {"pad": "3", "ground_pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6], "settle_s": 0.0}}, "pad 3 has two roles"),
    ({"supply": {"pad": "3", "on_v": 2.0, "off_v": 2.5, "operating_v": [3.0, 3.6], "settle_s": 0.0}}, "switch off"),
    ({"supply": {"pad": "3", "on_v": 3.2, "off_v": 2.5, "operating_v": [3.0, 3.6], "settle_s": 0.0}}, "operating range"),
])
def test_contradictory_declarations_are_refused(change, message):
    with pytest.raises(ValidationError, match=message):
        declaration(**change)


@pytest.mark.parametrize("change, message", [
    ({}, None),
    ({"corners": {"cold": {"drive_scale": 1.2}}}, None),
    ({"bench": "other"}, "unknown coupling bench"),
    ({"ref": "U9"}, "unknown coupled component"),
    ({"corners": {"warm": {"drive_scale": 1.2}}}, "unknown corner of a coupling"),
])
def test_coupling_must_fit_its_specification(change, message):
    item = Coupling.model_validate(declaration(**change))
    corners, refs = {"b": {"nominal", "cold"}, "other-bench": set()}, {"U1", "R1"}
    if message is None:
        check_links([item], corners, refs)
        return
    with pytest.raises(ValueError, match=message):
        check_links([item], corners, refs)


def test_couplings_of_one_design_have_their_own_names():
    item = Coupling.model_validate(declaration())
    with pytest.raises(ValueError, match="duplicate coupling"):
        check_links([item, item], {"b": set()}, {"U1"})
