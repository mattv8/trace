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
from tracecad.sim.firmware.history import GuestRun, InputEvent, PadChange

US = 1e-6
HORIZON_S = 0.1


def fraction(low=0.25, high=0.75, rising=0.6, falling=0.4):
    return {name: {"supply_fraction": value}
            for name, value in (("low", low), ("high", high), ("rising", rising), ("falling", falling))}


ENABLE = {"low": {"volts": 0.6}, "high": {"supply_fraction": 0.75}, "rising": {"supply_fraction": 0.5},
          "falling": {"supply_fraction": 0.5}}


def declaration(**changes):
    raw = {
        "id": "loop", "bench": "b", "ref": "U1", "target": "chip", "tolerance_s": 1e-6,
        "supply": {"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": [3.0, 3.6], "settle_s": 50 * US},
        "enable": {"pad": "8", "thresholds": ENABLE, "minimum_low_s": 50 * US},
        "pins": [{"gpio": 34, "pad": "9", "input": fraction()},
                 {"gpio": 18, "pad": "30", "output": {"high_ohm": 30.0, "low_ohm": 20.0}, "pull_ohm": 45000.0}],
        **changes,
    }
    return Coupling.model_validate(raw).model_dump(exclude_none=True)


def boundary(reading="declared", corner=None, **changes):
    return ChipBoundary(declaration(**changes), HORIZON_S, reading=reading, corner=corner)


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
    assert view.on == ((pytest.approx(0.03665), HORIZON_S),)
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
    (excursion,) = view.outside
    assert excursion.start_s == pytest.approx(0.0303)
    assert excursion.end_s == pytest.approx(0.0407)
    assert excursion.extreme_v == pytest.approx(2.3)
    high = [(0, 3.3), (0.03, 3.3), (0.031, 3.9), (0.032, 3.3), (HORIZON_S, 3.3)]
    (excursion,) = boundary(enable=None).observe(waves(high)).outside
    assert excursion.extreme_v == pytest.approx(3.9)


def test_excursions_while_the_chip_is_off_are_not_execution():
    dead = [(0, 0.0), (HORIZON_S, 0.0)]
    assert boundary(enable=None).observe(waves(dead)).outside == ()


def test_start_before_the_supply_settles_is_a_doubt():
    ramp = [(0, 0.0), (0.0033, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(ramp))
    (doubt,) = view.doubts
    assert "supply" in doubt.text and not doubt.covered
    assert doubt.start_s == pytest.approx(0.002)


@pytest.mark.parametrize("width_us, short", [(40, True), (80, False)])
def test_enable_pulse_below_the_recognition_limit_is_never_ignored(width_us, short):
    edge = 1 * US
    start, end = 0.05, 0.05 + width_us * US
    enable = [(0, 3.3), (start, 3.3), (start + edge, 0.0), (end, 0.0), (end + edge, 3.3), (HORIZON_S, 3.3)]
    view = boundary().observe(waves(STEADY, enable))
    assert [value for _, _, value in events(view, "enable")] == [1, 0, 1]
    assert [("shorter" in doubt.text, doubt.covered) for doubt in view.doubts] == ([(True, True)] if short else [])
    assert [value for _, _, value in events(boundary("early").observe(waves(STEADY, enable)), "enable")] == [1, 0, 1]
    late = events(boundary("late").observe(waves(STEADY, enable)), "enable")
    if short:
        assert late == [(0, "enable", 1)]
    else:
        # The latest documented reaction: low for the whole minimum time.
        assert late[1][0] == pytest.approx((start + edge * 2.7 / 3.3 + 50 * US) * 1e9, abs=1)


def test_enable_that_stops_inside_the_band_is_a_doubt():
    enable = [(0, 3.3), (0.05, 3.3), (0.051, 1.0), (0.06, 1.0), (0.061, 3.3), (HORIZON_S, 3.3)]
    view = boundary().observe(waves(STEADY, enable))
    (doubt,) = view.doubts
    assert "enable" in doubt.text and doubt.covered
    assert doubt.end_s == pytest.approx(0.06 + 0.001 * (2.475 - 1.0) / 2.3)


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


def test_undefined_input_level_is_a_covered_doubt():
    runt = [(0, 0.0), (0.04, 0.0), (0.045, 1.6), (0.05, 0.0), (HORIZON_S, 0.0)]
    view = boundary(enable=None).observe(waves(STEADY, pin=runt))
    (doubt,) = view.doubts
    assert "GPIO34" in doubt.text and doubt.covered
    assert doubt.start_s == pytest.approx(0.04 + 0.005 * 0.825 / 1.6)
    assert [v for _, _, v in events(boundary("early", enable=None).observe(waves(STEADY, pin=runt)), "gpio34")] == [0, 1, 0]
    assert [v for _, _, v in events(boundary("late", enable=None).observe(waves(STEADY, pin=runt)), "gpio34")] == [0]


def test_every_exchange_keeps_its_solver_bracket_and_bound():
    ramp = [(0, 0.0), (0.04, 0.0), (0.06, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(STEADY, pin=ramp))
    rise = next(item for item in view.exchanges if item.event == InputEvent(52_000_000, "gpio34", 1))
    assert rise.crossing.before_s <= 0.052 <= rise.crossing.after_s
    assert rise.crossing.after_s - rise.crossing.before_s == pytest.approx(1e-3)
    assert (rise.earliest_s, rise.latest_s) == (pytest.approx(0.045), pytest.approx(0.055))


def test_event_time_is_never_before_its_cause():
    pin = [(0, 0.0), (0.0400000003, 0.0), (0.0400000103, 3.3), (HORIZON_S, 3.3)]
    view = boundary(enable=None).observe(waves(STEADY, pin=pin))
    rise = view.exchanges[-1]
    assert rise.crossing.time_s == pytest.approx(0.0400000063, abs=1e-12)
    assert rise.event.at_ns == 40_000_007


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
    assert any("boot" in doubt.text and not doubt.covered for doubt in doubts) is not valid


def test_events_at_or_after_the_horizon_are_not_sent():
    late_edge = [(0, 0.0), (0.0999, 0.0), (HORIZON_S, 5.0)]
    view = boundary(enable=None).observe(waves(STEADY, pin=late_edge))
    assert all(event.at_ns < HORIZON_S * 1e9 for event in view.events)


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
    for assume in ("Z", "0", "1"):
        (driver,) = boundary().drivers(run, nets, assume=assume)
        assert driver["states"][0]["level"] == assume


def test_partly_known_drive_is_released_or_driven_to_its_only_level():
    run = GuestRun(pads=(PadChange(0, 18, "Z0", "N"), PadChange(100, 18, "Z1", "N")))
    nets = {"18": {"net": "OUT", "supply_net": "3V3"}}
    found = {assume: [state["level"] for state in boundary().drivers(run, nets, assume=assume)[0]["states"]]
             for assume in ("Z", "0", "1")}
    assert found == {"Z": ["Z"], "0": ["0", "1"], "1": ["0", "1"]}


def test_unknown_pull_is_bounded_by_both_pulls_and_leaves_the_drive_alone():
    run = GuestRun(pads=(PadChange(0, 18, "Z", "N"), PadChange(1000, 18, "Z", "X"), PadChange(2000, 18, "0", "N")))
    nets = {"18": {"net": "OUT", "supply_net": "3V3"}}
    states = {assume: {pad["id"]: [state["level"] for state in pad["states"]] for pad in boundary().drivers(run, nets, assume)}
              for assume in ("Z", "0", "1")}
    assert states == {"Z": {"chip-gpio18": ["Z", "0"]},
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
                              [pytest.approx(5.001e-3), 1e-5], [HORIZON_S, 1e-5]]
    assert boundary().current(inputs) is None


@pytest.mark.parametrize("change, message", [
    ({"pins": [{"gpio": 34, "pad": "9"}]}, "input, an output or both"),
    ({"pins": [{"gpio": 34, "pad": "8", "input": fraction()}]}, "declared once"),
    ({"pins": [{"gpio": 34, "pad": "9", "input": fraction(rising=0.8)}]}, "ordered"),
    ({"pins": [{"gpio": 18, "pad": "9", "output": {"high_ohm": 1.0, "low_ohm": 1.0}, "strap": "1"}]}, "strap"),
    ({"readings": ["late"]}, "start with declared"),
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
