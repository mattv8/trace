"""When a path may conduct: every threshold approached, held and passed, from time zero and later.

Stiff sources hold the pins and the rail, so each expected state follows from the declared thresholds alone.
"""

import math
import re
import subprocess

import pytest
from mux_circuits import (
    ON_RESISTANCE,
    Waves,
    circuit,
    dc,
    drawing,
    multiplexer,
    pwl,
    resistive,
    simulate,
)

from tracecad.sim.backends import ngspice
from tracecad.sim.connectivity import Element
from tracecad.sim.devices.power_path import PowerMux
from tracecad.sim.models import inspect

EVENT = 1e-3
EDGE = 1e-6
STORAGE = ("C1", "47uF", "RAIL", "GND")
RELEASE_V, BLOCKING_V = 0.017, 0.042  # SLVSFG1A section 6.5.
LOW_SUPPLY = {"uvlo": 0.5, "uvlo_hysteresis": 0.05}  # A path that conducts below 1 V.
MODELS = ("tps2116", "power_mux")


def moved(net: str, before: float, after: float, at: float = EVENT, over: float = EDGE) -> dict:
    return pwl(net, (0, before), (at, before), (at + over, after))


def observe(*sources: dict, parts=(), mux: dict | None = None, **bench) -> Waves:
    bench = {"duration_s": 3e-3, "step_s": 5e-5, "loads": [resistive(1e4)], "sources": list(sources), **bench}
    return simulate(circuit(bench, parts, mux))


def carriers(waves: Waves, start: float = 0.0) -> set[str]:
    """Every supply that the rail has had from start on, also for a single solver sample."""
    return set(waves.order(start))


def rail_above_aux(*points: tuple[float, float], select: dict, model: str = "tps2116", method: str = "trap") -> Waves:
    rail = pwl("RAIL", *((time, 3.3 + above) for time, above in points))
    return observe(select, dc("MODE", 3.0), dc("MAIN", 0.0), dc("AUX", 3.3), rail, mux=multiplexer(model),
                   solver={"method": method})


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("above_v", [0.0169, 0.0171, 0.0175, 0.0181, 0.030, 0.0419, 0.0421])
def test_rail_held_from_time_zero_connects_only_at_the_release_level(above_v, model, method):
    waves = rail_above_aux((0, above_v), (EVENT, above_v), select=dc("SELECT", 0.0), model=model, method=method)
    # The operating point has no reverse current, so the first sample shows none.
    assert carriers(waves, waves.times[1]) == ({"aux"} if above_v < RELEASE_V else {""})


@pytest.mark.parametrize("model", MODELS)
def test_output_exactly_at_the_release_level_is_released(model):
    """A level that is reached counts as passed: 0.125 V above 3.5 V, which binary numbers hold exactly."""
    limits = {"reverse_release": 0.125, "reverse_blocking": 0.25}
    waves = observe(dc("SELECT", 2.0), dc("MODE", 3.0), dc("MAIN", 3.5), dc("AUX", 0.0),
                    pwl("RAIL", (0, 3.7), (EVENT, 3.7), (EVENT + EDGE, 3.625)), mux=multiplexer(model, parameters=limits))
    assert waves.order() == ["", "main"]


@pytest.mark.parametrize(("above_v", "connects"), [(0.99e-4, True), (1.01e-4, False)])
def test_threshold_keeps_its_own_accuracy_beside_a_distant_one(above_v, connects):
    """Released 0.1 mV above the input, blocked at 5 V."""
    waves = observe(moved("SELECT", 2.0, 0.0), dc("MODE", 3.0), dc("MAIN", 0.0), dc("AUX", 3.3, 1e-6), dc("RAIL", 3.3 + above_v, 1e-6),
                    mux=multiplexer("power_mux", parameters={"reverse_release": 1e-4, "reverse_blocking": 5.0}))
    assert waves.order()[-1] == ("aux" if connects else "")


@pytest.mark.parametrize(("above_v", "connects"), [(0.0165, True), (0.0175, False), (0.030, False), (0.041, False)])
@pytest.mark.parametrize("before_v", [-0.05, 0.0, 0.1])
def test_open_path_judges_the_rail_when_it_is_selected(before_v, above_v, connects):
    """However the rail got there, a level above the release level keeps an open path open."""
    waves = rail_above_aux((0, before_v), (EVENT, before_v), (EVENT + EDGE, above_v), (2 * EVENT, above_v),
                           select=moved("SELECT", 2.0, 0.0, at=1.5 * EVENT))
    assert waves.order()[-1] == ("aux" if connects else "")


# The pin that moves, from where to where in 20 ms, the other pins, the path that gives way, and the declared threshold.
SLOW_RAMPS = [
    ("SELECT", 1.1, 0.9, {}, "main", 0.996), ("SELECT", 0.9, 1.1, {}, "aux", 1.0), ("MODE", 1.1, 0.2, {}, "main", 0.35),
    ("MAIN", 1.7, 1.5, {"AUX": 1.5}, "main", 1.55),
    ("AUX", 3.3, 3.7, {"SELECT": 0.0, "MODE": 0.0}, "main", 3.5), ("MAIN", 3.0, 3.6, {"SELECT": 0.0, "MODE": 0.0}, "aux", 3.4)]


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("pin", "start", "end", "others", "leaving", "threshold"), SLOW_RAMPS)
def test_slow_ramp_changes_the_supply_at_the_declared_threshold(pin, start, end, others, leaving, threshold, method):
    """The level at which the old path opens, although the solver may take steps of 0.5 ms."""
    pins = {"SELECT": 2.0, "MODE": 3.0, "MAIN": 3.3, "AUX": 3.3} | others
    still = [dc(net, volts) for net, volts in pins.items() if net != pin]
    waves = observe(moved(pin, start, end, over=20 * EVENT), *still, parts=[STORAGE], loads=[resistive(1e3)],
                    duration_s=22 * EVENT, step_s=5e-4, solver={"method": method})
    opened = next(end_s for name, _, end_s in waves.supplies() if name == leaving)
    assert start + (end - start) * (opened - EVENT) / (20 * EVENT) == pytest.approx(threshold, rel=1e-5)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_ripple_that_changes_nothing_costs_no_solver_steps(method):
    """The output swings by 10 nV around its input. The direction of that current decides nothing."""
    rail = {"id": "rail", "net": "RAIL", "kind": "sine", "value": 3.3, "amplitude": 1e-8, "frequency_hz": 1e5, "resistance_ohm": 1e-3}
    waves = observe(dc("SELECT", 2.0), dc("MODE", 3.0), dc("MAIN", 3.3), dc("AUX", 0.0), rail, loads=[resistive(1e5)],
                    duration_s=1e-3, step_s=1e-6, solver={"method": method})
    assert len(waves.times) < 1100


@pytest.mark.parametrize(("above_v", "stays"), [(0.041, True), (0.043, False)])
@pytest.mark.parametrize("over_s", [EDGE, 5e-4])
def test_conducting_path_opens_only_beyond_the_blocking_level(above_v, stays, over_s):
    """The sources behind both pins drop some of the voltage, so the rail source sits that much higher."""
    seen = above_v * (ON_RESISTANCE + 2e-3) / ON_RESISTANCE
    waves = rail_above_aux((0, -0.05), (EVENT, -0.05), (EVENT + over_s, seen), (3 * EVENT, seen), select=dc("SELECT", 0.0))
    assert waves.order()[-1] == ("aux" if stays else "")


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("over_s", [EDGE, 1e-4, 6e-4])
def test_conducting_path_rides_out_reverse_current_for_the_response_time(over_s, method):
    """SLVSFG1A section 6.5: 2 us. The rail ends 80 mV above the input and passes the blocking level on its way."""
    waves = rail_above_aux((0, -0.05), (EVENT, -0.05), (EVENT + over_s, 0.08), (3 * EVENT, 0.08),
                           select=dc("SELECT", 0.0), method=method)
    above = [rail - aux for rail, aux in zip(waves["rail"], waves["aux"], strict=True)]
    after = next(index for index, volts in enumerate(above) if volts > BLOCKING_V)
    share = (BLOCKING_V - above[after - 1]) / (above[after] - above[after - 1])
    passed = waves.times[after - 1] + share * (waves.times[after] - waves.times[after - 1])
    (_, _, opened), _ = waves.supplies()
    assert opened - passed == pytest.approx(2e-6, rel=0.01)  # The time ends when the current ends.


# Where the failing input starts and ends, and the other one stays. IN2 has to lead by 0.2 V to start.
AROUND_LOCKOUT = {"tps2116": (1.85, 1.54, 1.61, {}), "power_mux": (10.25, 9.94, 10.02, {"uvlo": 10.0, "uvlo_hysteresis": 0.05})}


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(("failing", "remaining"), [("MAIN", "AUX"), ("AUX", "MAIN")])
def test_highest_input_mode_uses_the_only_valid_input(failing, remaining, model):
    """TI SLVSGZ5A table 7-1: an input is used if it is higher than the other one and at least 1.6 V.

    The failing input ends within the margins of the other one, and returns there without taking the rail back.
    """
    start, end, steady, parameters = AROUND_LOCKOUT[model]
    falls = pwl(failing, (0, start), (EVENT, start), (1.2 * EVENT, end), (2 * EVENT, end), (2.2 * EVENT, steady + 0.05))
    waves = observe(falls, dc(remaining, steady), dc("SELECT", 0.0), dc("MODE", 0.0), parts=[STORAGE],
                    mux=multiplexer(model, parameters=parameters), loads=[resistive(1e3)])
    assert waves.order() == [failing.lower(), "", remaining.lower()]
    assert waves["rail"][-1] == pytest.approx(steady, abs=2e-3)


def test_highest_input_mode_starts_on_the_only_valid_input():
    waves = observe(dc("MAIN", 1.5), dc("AUX", 1.61), dc("SELECT", 0.0), dc("MODE", 0.0))
    assert carriers(waves) == {"aux"}


@pytest.mark.parametrize(("lead_v", "feeding"), [(5e-4, "aux"), (-5e-4, "main")])
def test_highest_input_mode_starts_as_it_would_go_on(lead_v, feeding):
    """The lead exceeds margins of 0.1 mV, so the start may not choose the other input and transfer at once."""
    mux = multiplexer("power_mux", parameters={"input1_margin": 1e-4, "input2_margin": 1e-4})
    waves = observe(dc("MAIN", 3.3), dc("AUX", 3.3 + lead_v), dc("SELECT", 0.0), dc("MODE", 0.0), parts=[STORAGE],
                    loads=[resistive(1e3)], mux=mux)
    assert carriers(waves, waves.times[1]) == {feeding}
    assert waves.lowest("rail") > 3.299


# The part names it, or the solver finds no operating point at all.
NO_SETTLED_START = "(THRESHOLD: U1: .*no settled start|OPERATING_POINT: ).*initial_v"
# Two supplies in highest-input mode as (volts, ohms), the load, and the input that keeps it for good.
LASTING = [
    ((3.6, 1.0), (3.3, 1e-3), 12.0, "main"), ((3.3, 1e-3), (3.6, 1.0), 12.0, "aux"),
    ((1.70, 1.2), (1.63, 0.05), 10.0, "aux"), ((1.63, 0.05), (1.70, 1.2), 10.0, "main"),
    ((3.3, 1e-3), (3.35, 1e-3), 1e3, "main"), ((3.3, 1e-3), (3.55, 1e-3), 1e3, "aux"), ((3.3, 0.1), (3.3, 0.1), 10.0, "main"),
]


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("first", "second", "load_ohm", "feeding"), LASTING)
def test_settled_start_in_highest_input_mode_lasts(first, second, load_ohm, feeding, method, model):
    """The run starts on IN1 if the declared rule lets it keep the load, otherwise on IN2, and nothing changes from then on."""
    waves = observe(dc("MAIN", *first), dc("AUX", *second), dc("SELECT", 0.0), dc("MODE", 0.0), parts=[("C1", "1uF", "RAIL", "GND")],
                    loads=[resistive(load_ohm)], mux=multiplexer(model), duration_s=5e-3, solver={"method": method})
    volts, ohms = first if feeding == "main" else second
    assert carriers(waves) == {feeding}
    settled = volts * load_ohm / (load_ohm + ohms + ON_RESISTANCE)
    assert (min(waves["rail"]), max(waves["rail"])) == pytest.approx((settled, settled), rel=1e-4)


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("select_v", [0.0, 0.998, 1.0, 2.0])
@pytest.mark.parametrize("aux_v", [3.25, 3.3, 3.35])
def test_first_choice_in_highest_input_mode_is_the_first_input(aux_v, select_v, model):
    """The run starts with MODE high on either input. When MODE goes low, IN1 counts as the last choice within the margins.

    With PR1 in its band or at its threshold at time zero, the choice is easily left to the path that the solver takes.
    """
    waves = observe(dc("MAIN", 3.3), dc("AUX", aux_v), pwl("SELECT", (0, select_v), (EVENT, select_v), (EVENT + EDGE, 0.0)),
                    moved("MODE", 3.0, 0.0), parts=[STORAGE], loads=[resistive(33.0)], mux=multiplexer(model))
    assert waves.order()[0] == ("main" if select_v else "aux")
    assert waves.order()[-1] == "main"


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("before", [{"MODE": 3.0, "SELECT": 0.0}, {"MODE": 3.0, "SELECT": 2.0}, {"MODE": 0.0, "SELECT": 2.0}],
                         ids=["IN2 by hand", "IN1 by hand", "both off"])
@pytest.mark.parametrize(("late", "lead_v", "chosen"), [
    ("MAIN", 0.05, "aux"), ("MAIN", 0.099, "aux"), ("MAIN", 0.101, "main"),
    ("AUX", 0.15, "main"), ("AUX", 0.199, "main"), ("AUX", 0.201, "aux")])
def test_last_comparison_of_the_inputs_counts_when_the_higher_one_is_asked_for(late, lead_v, chosen, before, model):
    """One input is there alone, the other one comes later, and then MODE and PR1 are low. The inputs were compared all the time:
    the first one stays the choice until the other one leads by its margin, whichever path conducted before."""
    alone = "AUX" if late == "MAIN" else "MAIN"
    asks = [moved(pin, volts, 0.0) for pin, volts in before.items()]
    waves = observe(dc(alone, 3.3), moved(late, 0.0, 3.3 + lead_v, at=1.5e-4), *asks, parts=[STORAGE], loads=[resistive(100.0)],
                    duration_s=4e-3, mux=multiplexer(model))
    assert waves.order()[-1] == chosen


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(("peak_v", "chosen"), [(3.35, "main"), (3.49, "main"), (3.51, "aux"), (3.65, "aux")])
@pytest.mark.parametrize(("mode_v", "select_v", "before"), [(3.0, 2.0, "main"), (3.0, 0.0, "aux"), (0.0, 2.0, "")])
def test_first_result_of_the_comparison_can_change_before_it_counts(mode_v, select_v, before, peak_v, chosen, model):
    """IN1 at 3.30 and IN2 at 3.35 V from the start on. IN2 rises for a moment, and later MODE and PR1 are both low."""
    rises = pwl("AUX", (0, 3.35), (2e-4, 3.35), (2.1e-4, peak_v), (4e-4, peak_v), (4.1e-4, 3.35))
    waves = observe(dc("MAIN", 3.3), rises, moved("MODE", mode_v, 0.0), moved("SELECT", select_v, 0.0), parts=[STORAGE],
                    loads=[resistive(100.0)], duration_s=4e-3, mux=multiplexer(model))
    assert waves.order()[0] == before
    assert waves.order()[-1] == chosen


# Every threshold as the declared parameters, the pin that rests on it, and what stands on the other pins. HIGHEST: MODE and PR1 low.
BINARY = {"input1_margin": 0.0625, "input2_margin": 0.125, "reverse_release": 0.125, "reverse_blocking": 0.25,
          "priority_reference": 1.0, "priority_hysteresis": 0.0625, "uvlo": 1.5, "uvlo_hysteresis": 0.25, "mode_low": 0.5, "mode_high": 1.0}
HIGHEST = {"SELECT": 0.0, "MODE": 0.0}
RESTING = {
    "power_mux": [
        ("AUX", 3.125, HIGHEST | {"MAIN": 3.0}), ("AUX", 2.9375, HIGHEST | {"MAIN": 3.0}), ("MAIN", 2.875, HIGHEST | {"AUX": 3.0}),
        ("SELECT", 1.0, {}), ("SELECT", 0.9375, {}), ("MODE", 1.0, {}), ("MODE", 0.5, {}), ("MODE", 0.5, {"SELECT": 0.0}),
        ("MAIN", 1.5, {}), ("MAIN", 1.25, {}), ("AUX", 1.5, {"SELECT": 0.0}), ("AUX", 1.25, {"SELECT": 0.0}),
        ("AUX", 1.25, HIGHEST | {"MAIN": 0.0}), ("RAIL", 3.125, {}), ("RAIL", 3.25, {})],
    "tps2116": [
        ("AUX", 3.5, HIGHEST), ("AUX", 3.2, HIGHEST), ("SELECT", 1.0, {}), ("SELECT", 0.996, {}), ("MODE", 1.0, {}), ("MODE", 0.35, {}),
        ("MAIN", 1.6, {}), ("MAIN", 1.55, {}), ("AUX", 1.6, {"SELECT": 0.0}), ("AUX", 1.55, {"SELECT": 0.0}),
        ("RAIL", 3.317, {}), ("RAIL", 3.342, {})]}


def assert_start_lasts_or_is_refused(model: str, pins: dict[str, float], method: str = "trap") -> None:
    supply_v = 3.0 if model == "power_mux" else 3.3
    pins = {"SELECT": 2.0, "MODE": 3.0, "MAIN": supply_v, "AUX": supply_v} | pins
    ideal = [{"id": net.lower(), "net": net, "kind": "dc", "value": value} for net, value in pins.items()]
    held = "RAIL" in pins
    try:
        waves = observe(*ideal, parts=[] if held else [("C1", "1uF", "RAIL", "GND")], loads=[resistive(100.0)],
                        mux=multiplexer(model, parameters=BINARY if model == "power_mux" else {}), solver={"method": method})
    except ValueError as error:
        assert re.search(NO_SETTLED_START, str(error))
    else:
        after = waves.times[1]  # An operating point has no reverse current; what a held rail feeds back begins right after it.
        assert len(carriers(waves, after)) == 1
        assert max(waves["rail"]) - min(waves["rail"]) < 1e-6
        assert carriers(waves, after) == {name for name, *_ in waves.supplies()} or held


@pytest.mark.parametrize("beside", [0.0, 1e-9, -1e-9])
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("model", "pin", "volts", "others"), [(model, *case) for model, cases in RESTING.items() for case in cases])
def test_start_on_a_threshold_lasts_or_is_refused_by_name(model, pin, volts, others, method, beside):
    """People type round numbers. The operating point and the run have to turn at the same side of them."""
    assert_start_lasts_or_is_refused(model, others | {pin: volts * (1 + beside)}, method)


@pytest.mark.parametrize(("pin", "volts", "near", "others"), [
    ("MAIN", 1.25, 2.5e-6, {}), ("AUX", 1.25, 2.5e-6, {"SELECT": 0.0}), ("SELECT", 0.9375, 6.25e-7, {}), ("MODE", 0.5, 5e-6, {}),
    ("AUX", 3.125, -1.25e-6, HIGHEST | {"MAIN": 3.0}), ("MAIN", 3.0625, -6.25e-7, HIGHEST | {"AUX": 3.0})])
def test_start_beside_a_threshold_lasts_or_is_refused_by_name(pin, volts, near, others):
    """A level within 0.001 % of a threshold or of its band (`near`) has reached it. Starts around that line have to last too."""
    for step in range(12):
        assert_start_lasts_or_is_refused("power_mux", others | {pin: volts + near * (step + 0.5) / 4})


@pytest.mark.parametrize("model", MODELS)
def test_weak_input_a_margin_above_the_feeding_one_does_not_change_a_settled_start(model):
    """IN2 feeds. IN1 cannot, and stands `input1_margin` above it: no state lasts there, and 10 uV lower IN2 stays."""
    for volts in (3.09999, 3.1, 3.10001, 3.1001):
        try:
            waves = observe(dc("SELECT", 0.0), dc("MODE", 0.0), dc("MAIN", volts, 31.0), {"id": "aux", "net": "AUX", "kind": "dc", "value": 3.0},
                            parts=[("C1", "1uF", "RAIL", "GND")], loads=[drawing(0.1)], mux=multiplexer(model))
        except ValueError as error:
            assert volts >= 3.1
            assert re.search(NO_SETTLED_START, str(error))
        else:
            assert volts < 3.1
            assert waves.order() == ["aux"]


@pytest.mark.parametrize("analysis", ["op", "tran"])
def test_two_supplies_that_give_way_to_each_other_have_no_settled_start(analysis):
    """0.8 A across 0.5 ohm are 0.4 V, more than either margin. Such a pair alternates, whichever one starts."""
    supplies = [dc("MAIN", 3.8, 0.5), dc("AUX", 3.8, 0.5), dc("SELECT", 0.0), dc("MODE", 0.0)]
    with pytest.raises(ValueError, match=NO_SETTLED_START):
        observe(*supplies, parts=[STORAGE], loads=[resistive(4.5)], analysis=analysis)
    waves = observe(*supplies, parts=[STORAGE], loads=[resistive(4.5)], initial_v={"RAIL": 3.4})
    assert waves.order().count("main") > 1 and waves.order().count("aux") > 1


# Pins that decide, where they come from, where they come to rest, and which input then feeds the rail.
HELD = [
    ("SELECT", 1.2, 0.997, "main"), ("SELECT", 0.8, 0.999, "aux"),
    ("SELECT", 1.2, 0.9955, "aux"), ("SELECT", 0.8, 1.0005, "main"),
    ("MODE", 1.5, 0.36, "main"), ("MODE", 0.2, 0.99, ""), ("MODE", 1.5, 0.34, ""), ("MODE", 0.2, 1.01, "main"),
    ("MAIN", 3.0, 1.56, "main"), ("MAIN", 1.0, 1.59, ""), ("MAIN", 3.0, 1.54, ""), ("MAIN", 1.0, 1.61, "main"),
    # A level that is reached counts as passed.
    ("SELECT", 1.2, 0.996, "aux"), ("SELECT", 0.8, 1.0, "main"), ("MODE", 1.5, 0.35, ""), ("MODE", 0.2, 1.0, "main"),
    ("MAIN", 3.0, 1.55, ""), ("MAIN", 1.0, 1.6, "main"),
]


@pytest.mark.parametrize(("pin", "before", "after", "feeding"), HELD)
@pytest.mark.parametrize("over_s", [EDGE, 5e-4])
def test_pin_held_near_a_threshold_keeps_the_choice_it_came_with(pin, before, after, feeding, over_s):
    """Between two thresholds the last choice holds. Just beyond them it changes."""
    pins = {"SELECT": 2.0, "MODE": 3.0, "MAIN": 3.3, "AUX": 3.3}
    sources = [moved(net, before, after, over=over_s) if net == pin else dc(net, volts) for net, volts in pins.items()]
    waves = observe(*sources, parts=[("C1", "1uF", "RAIL", "GND")], loads=[resistive(1e3)], duration_s=1e-2)
    assert waves.order()[-1] == feeding


@pytest.mark.parametrize(("pins", "feeding"), [
    ({"SELECT": 0.9965}, "main"), ({"SELECT": 0.9955}, "aux"), ({"MODE": 0.36}, "main"), ({"MODE": 0.34}, ""),
    ({"MAIN": 1.551}, "main"), ({"MAIN": 1.549}, ""), ({"MODE": 0.0, "SELECT": 0.0}, "main"),
    # A level that is reached counts as passed, as it does later on. TI specifies 0.35 V as a low MODE.
    ({"SELECT": 0.996}, "aux"), ({"MODE": 0.35}, ""), ({"MAIN": 1.55}, ""),
    ({"MODE": 0.0, "SELECT": 0.0, "AUX": 3.55}, "aux"), ({"MODE": 0.0, "SELECT": 0.0, "AUX": 3.45}, "main")])
def test_level_inside_a_band_counts_as_above_it_at_time_zero(pins, feeding):
    """There is no last choice yet. The operating point and the transient have to start on the same input.

    In highest-input mode IN1 starts unless IN2 leads by its margin.
    """
    sources = [dc(net, volts) for net, volts in ({"SELECT": 2.0, "MODE": 3.0, "MAIN": 3.3, "AUX": 3.3} | pins).items()]
    waves = observe(*sources, parts=[("C1", "1uF", "RAIL", "GND")], loads=[resistive(1e3)])
    assert waves.order(EVENT) == [feeding]
    point = observe(*sources, loads=[resistive(1e3)], analysis="op")
    assert point.order() == waves.order() == [feeding]


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(("start_v", "feeding"), [(1.5502, "main"), (1.55001, "main"), (1.549, "")])
def test_input_inside_its_lockout_band_stays_on_from_the_start(start_v, feeding, model):
    waves = observe(dc("SELECT", 2.0), dc("MODE", 3.0), dc("MAIN", start_v), dc("AUX", 0.0),
                    parts=[("C1", "1uF", "RAIL", "GND")], loads=[resistive(1e5)], mux=multiplexer(model))
    assert carriers(waves) == {feeding}


@pytest.mark.parametrize("analysis", ["op", "tran"])
@pytest.mark.parametrize(("supply_v", "divider"), [
    (1.663, ()), (4.4, (("R1", "33k", "MAIN", "SELECT"), ("R2", "10k", "SELECT", "GND")))])
def test_supply_that_cannot_carry_its_load_is_refused_by_name(supply_v, divider, analysis):
    """Behind 0.5 ohm and with 1 ohm at the rail, IN1 or its divider falls below the threshold. There is no settled state."""
    pins = [dc("MODE", 3.0), dc("MAIN", supply_v, 0.5), dc("AUX", 0.0), *([] if divider else [dc("SELECT", 2.0)])]
    with pytest.raises(ValueError, match=NO_SETTLED_START):
        observe(*pins, parts=[STORAGE, *divider], loads=[resistive(1.0)], analysis=analysis)


def test_supply_that_cannot_carry_its_load_may_start_from_an_empty_output():
    waves = observe(dc("SELECT", 2.0), dc("MODE", 3.0), dc("MAIN", 1.663, 0.5), dc("AUX", 0.0),
                    parts=[STORAGE], loads=[resistive(1.0)], initial_v={"RAIL": 0.0})
    assert carriers(waves) == {"", "main"}


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("pin", "before", "during"), [("SELECT", 2.0, 0.9), ("MODE", 3.0, 0.3), ("MAIN", 3.3, 1.5)])
@pytest.mark.parametrize(("lasts_s", "readings"), [(2e-9, ({"main"}, {"main", ""})), (19e-9, ({"main"}, {"main", ""})),
                                                   (21e-9, ({"main", ""},)), (1e-7, ({"main", ""},))])
def test_interruption_restarts_the_whole_delay_from_one_percent_of_the_response_time_on(lasts_s, readings, pin, before, during, method):
    """2 us is the shortest declared time. An interruption of less than 20 ns may be overlooked. Otherwise the whole delay follows."""
    steady = [dc(net, volts) for net, volts in {"SELECT": 2.0, "MODE": 3.0, "MAIN": 3.3, "AUX": 0.0}.items() if net != pin]
    end = EVENT + 1e-10 + lasts_s
    dip = pwl(pin, (0, before), (EVENT, before), (EVENT + 1e-10, during), (end, during), (end + 1e-10, before))
    waves = observe(dip, *steady, parts=[STORAGE], loads=[resistive(100.0)], solver={"method": method})
    assert carriers(waves) in readings
    assert waves.order()[-1] == "main"
    assert all(0.999 * 6.2e-6 < gap < 1.01 * (6.2e-6 + lasts_s) for gap in waves.unpowered())


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("lasts_s", [2.1e-8, 2.6e-8, 3.3e-8, 5e-8])
def test_restarted_delay_is_as_long_as_the_first_one(lasts_s, method):
    """An interruption empties the timer within nanoseconds, and it runs again right after. The speed of the one may not enter the other."""
    middle = EVENT + 25e-6
    end = middle + 1e-10 + lasts_s
    select = pwl("SELECT", (0, 0.5), (EVENT, 0.5), (EVENT + 1e-10, 2.0), (middle, 2.0), (middle + 1e-10, 0.9), (end, 0.9), (end + 1e-10, 2.0))
    waves = observe(select, dc("MODE", 3.0), dc("MAIN", 3.3), dc("AUX", 0.0), parts=[STORAGE], loads=[resistive(100.0)],
                    mux=multiplexer("power_mux", parameters={"switchover_delay": 5e-5}), solver={"method": method}, initial_v={"RAIL": 2.0})
    [_, connected] = [begin for _, begin, _ in waves.supplies()]
    assert connected - end == pytest.approx(5e-5, rel=2e-3)


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("storage", "step_s", "reltol"), [("47uF", 5e-4, 1e-3), ("47uF", 5e-5, 1e-3), ("1uF", 5e-5, 1e-3), ("47uF", 5e-5, 1e-2)])
def test_passive_rail_never_rises_above_its_source(storage, step_s, reltol, method, model):
    """From 3.0 to 3.3 V without a coil. Resistors and a capacitor cannot overshoot, so no current returns to the source."""
    waves = observe(moved("SELECT", 2.0, 0.0), dc("MODE", 3.0), dc("MAIN", 3.0), dc("AUX", 3.3), parts=[("C1", storage, "RAIL", "GND")],
                    loads=[resistive(100.0)], step_s=step_s, solver={"method": method, "reltol": reltol}, mux=multiplexer(model))
    assert waves.order() == ["main", "", "aux"]
    assert max(waves["rail"]) < 3.3 + 1e-4
    assert min(waves["aux-current"]) > -1e-6


# Examples of docs/power-mux.md: volts of both inputs, ohms of their sources and of the path, farads, load in ohms, step.
ORDINARY_BOARD = ((3.0, 3.3), 0.05, ON_RESISTANCE, 1e-5, 100.0, 1e-5)
SMALL_RESISTANCE = ((3.0, 5.0), 1e-3, 0.002, 1e-7, 1e5, 1e-5)
LOWER_INPUT = ((3.33, 3.30), 1e-3, ON_RESISTANCE, 330e-6, 66.0, 1e-5)
FINER = [{"reltol": reltol, "max_step_s": 1e-7} for reltol in (1e-3, 1e-4, 1e-5, 1e-6)]


def transfer_to_aux(example: tuple, **solver) -> Waves:
    """One transfer at 0.1 ms. The last current through IN1 shows that it took place."""
    volts, source_ohm, path_ohm, farads, load_ohm, step_s = example
    waves = observe(moved("SELECT", 2.0, 0.0, at=1e-4), dc("MODE", 3.0), dc("MAIN", volts[0], source_ohm), dc("AUX", volts[1], source_ohm),
                    loads=[{**resistive(load_ohm), "capacitance_f": farads}], duration_s=1e-3, step_s=step_s, solver=solver,
                    mux=multiplexer(parameters={"on_resistance": path_ohm}))
    assert waves["main-current"][0] == pytest.approx(volts[0] / load_ohm, rel=2e-3)
    assert waves["main-current"][-1] == 0.0
    return waves


def current_back(waves: Waves) -> tuple[float, float]:
    """The largest current back into IN2, and the largest one from 0.5 ms after the transfer on."""
    back = [(time, max(-amperes, 0.0)) for time, amperes in zip(waves.times, waves["aux-current"], strict=True)]
    return max(amperes for _, amperes in back), max(amperes for time, amperes in back if time > 6e-4)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_ordinary_board_shows_no_false_reverse_current(method):
    for setting in ({}, *FINER):
        waves = transfer_to_aux(ORDINARY_BOARD, method=method, **setting)
        assert waves.order() == ["main", "", "aux"]
        assert waves["aux-current"][-1] == pytest.approx(3.3 / 100.09, rel=1e-3)
        assert max(current_back(waves)) < 1e-6


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_real_reverse_current_is_there_at_every_setting(method):
    """The storage discharges into the lower input. That follows from the circuit."""
    for setting in ({}, *FINER):
        waves = transfer_to_aux(LOWER_INPUT, method=method, **setting)
        assert current_back(waves) == pytest.approx((0.39, 0.0), abs=4e-3)
        assert waves["aux-current"][-1] == pytest.approx(3.3 / 66.041, rel=1e-3)


@pytest.mark.parametrize(("method", "peak_a", "late_a", "refined_a"), [
    ("trap", 9.9, 3.6, (9.9, 0.094, 9.3e-4, 3.1e-4)), ("gear", 1.35, 0.0, (2.0, 2.3, 0.14, 0.012))])
def test_false_reverse_current_vanishes_only_when_both_settings_are_refined(method, peak_a, late_a, refined_a):
    """No input can lift the output above itself. The solver's error can, and two milliohms turn it into amperes."""
    coarse = current_back(transfer_to_aux(SMALL_RESISTANCE, method=method))
    assert coarse == pytest.approx((peak_a, late_a), rel=0.1, abs=1e-3)
    refined = [current_back(transfer_to_aux(SMALL_RESISTANCE, method=method, **setting)) for setting in FINER]
    assert [peak for peak, _ in refined] == pytest.approx(refined_a, rel=0.1, abs=1e-3)
    assert max(late for _, late in refined) < 1e-3


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_plain_resistor_and_capacitor_show_a_false_reverse_current_too(method):
    """The reason that both guides give: no part of ours, 41 mohm and 1 uF behind a source that rises within 40 ns."""
    parts = [("R1", "resistor", "0.041", "IN", "OUT"), ("C1", "capacitor", "1uF", "OUT", "GND"), ("R2", "resistor", "100k", "OUT", "GND")]
    rises = {"id": "in", "net": "IN", "kind": "pwl", "value": 3.0, "points": [[0, 3.0], [1e-4, 3.0], [1e-4 + 4e-8, 3.3]]}
    design = {"name": "plain", "components": [{"ref": ref, "value": value, "pins": {"1": first, "2": second}} for ref, _, value, first, second in parts],
              "simulation_spec": {"version": 1, "ground": "GND",
                                  "bindings": {ref: {"model": model, "pin_map": {"p": "1", "n": "2"}} for ref, model, *_ in parts},
                                  "testbenches": [{"id": "bench", "analysis": "tran", "duration_s": 1e-3, "step_s": 1e-5, "sources": [rises],
                                                   "solver": {"method": method}, "probes": [{"id": net, "kind": "voltage", "net": net} for net in ("IN", "OUT")]}]}}
    plain = simulate(design)
    back = [(time, (output - source) / 0.041) for time, source, output in zip(plain.times, plain["IN"], plain["OUT"], strict=True)]
    lasting = max(amperes for time, amperes in back if time > 2e-4)
    if method == "gear":
        assert max(amperes for _, amperes in back) == pytest.approx(0.3, rel=0.15)
        assert lasting < 1e-6
    else:
        assert lasting > 1e-3


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_lifted_rail_feeds_the_input_below_it(method):
    """The counter-check: 10 mV above its input, a conducting path carries reverse current, as both sources say."""
    waves = rail_above_aux((0, 0.01), (EVENT, 0.01), select=dc("SELECT", 0.0), method=method)
    assert waves["aux-current"][-1] == pytest.approx(-0.01 / (ON_RESISTANCE + 2e-3), rel=1e-3)


def relay(design: dict, source: str, target: str) -> dict:
    """An AQY212S that joins two nets from EVENT on. Its contact has no capacitance, so the target net jumps."""
    part = inspect("aqy212sx")
    pads, spec = part["pin_map"], design["simulation_spec"]
    nets = {"anode": "LED", "cathode": "GND", "a": source, "b": target}
    design["components"] += [
        {"ref": "K1", "mpn": part["mpn"], "footprint": part["footprint"], "pins": {pads[name]: net for name, net in nets.items()}},
        {"ref": "R9", "value": "330", "pins": {"1": "DRIVE", "2": "LED"}}]
    spec["bindings"] |= {"K1": {"model": "aqy212sx", "pin_map": pads},
                         "R9": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}}
    spec["testbenches"][0]["sources"].append(moved("DRIVE", 0.0, 3.3))
    return design


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(("cell_v", "reltol"), [(3.0, 1e-3), (3.35, 1e-3), (3.35, 1e-7), (4.0, 1e-3)])
def test_relay_may_connect_an_input_that_has_no_capacitor(cell_v, reltol, model):
    """The voltage jumps within one solver step and comes to rest within the margins of the other input."""
    bench = {"duration_s": 3e-3, "step_s": 5e-5, "loads": [resistive(10.0)], "solver": {"reltol": reltol},
             "sources": [dc("MAIN", 3.3), dc("CELL", cell_v), dc("SELECT", 2.0), dc("MODE", 3.0)]}
    design = circuit(bench, [STORAGE, ("R2", "100k", "AUX", "GND")], multiplexer(model))
    waves = simulate(relay(design, "CELL", "AUX"))
    assert waves["aux"][-1] == pytest.approx(cell_v, abs=1e-3)
    assert waves.order() == ["main"]


@pytest.mark.parametrize(("top", "feeding"), [("22k", "main"), ("23.05k", "aux"), ("24k", "aux")])
def test_relay_may_switch_the_divider_at_pr1(top, feeding):
    """PR1 jumps from 0 to 1.03, 0.9985 or 0.97 V: past its band, into it, or just below."""
    bench = {"duration_s": 3e-3, "step_s": 5e-5, "loads": [resistive(10.0)],
             "sources": [dc("MAIN", 3.3), dc("AUX", 3.3), dc("MODE", 3.0)]}
    design = circuit(bench, [STORAGE, ("R2", top, "FEED", "SELECT"), ("R3", "10k", "SELECT", "GND")])
    assert simulate(relay(design, "MAIN", "FEED")).order()[-1] == feeding


def declared(mux: dict | None = None, load_ohm: float = 100.0, **voltages: float) -> Waves:
    """IN1 is live and selected from time zero on. Some voltages may be declared; the others settle."""
    bench = {"initial_v": voltages} if voltages else {}
    return observe(dc("SELECT", 2.0), dc("MODE", 3.0), dc("MAIN", 3.3), dc("AUX", 0.0), parts=[STORAGE],
                   loads=[resistive(load_ohm)], duration_s=5e-3, mux=mux, **bench)


def test_two_outputs_in_parallel_exchange_a_real_current_from_the_first_microseconds_on():
    """The promise of a settled start holds for one switch per output: an operating point has no reverse current."""
    design = circuit({"duration_s": 1e-4, "step_s": 1e-6, "loads": [resistive(100.0)],
                      "sources": [dc("SELECT", 2.0), dc("MODE", 3.0), dc("MAIN", 3.30), dc("AUX", 0.0), dc("OTHER", 3.31)]},
                     [("C1", "1uF", "RAIL", "GND")])
    first, spec = design["components"][0], design["simulation_spec"]
    design["components"].append(first | {"ref": "U2", "pins": {pad: "OTHER" if net == "MAIN" else net for pad, net in first["pins"].items()}})
    spec["bindings"]["U2"] = spec["bindings"]["U1"]
    waves = simulate(design)
    path = ON_RESISTANCE + 1e-3
    rail = (3.30 / path + 3.31 / path) / (2 / path + 1 / 100.0)
    assert waves["main-current"][0] == pytest.approx(0.0, abs=1e-9)
    assert waves.at("main-current", 5e-6) == pytest.approx((3.30 - rail) / path, rel=1e-2)
    assert (3.30 - rail) / path < -0.1


def test_change_of_input_costs_about_65_solver_samples(monkeypatch):
    """With the five probes of these tests more than a thousand changes fit into the output limit."""
    sizes, execute = [], ngspice._execute

    def measured(*arguments):
        sizes.append(len(raw := execute(*arguments)))
        return raw

    def toggled(changes: int) -> Waves:
        points = [(0.0, 2.0)]
        for number in range(1, changes + 1):
            points += [(number * EVENT, points[-1][1]), (number * EVENT + EDGE, 0.0 if number % 2 else 2.0)]
        return observe(pwl("SELECT", *points), dc("MODE", 3.0), dc("MAIN", 3.3), dc("AUX", 3.3), parts=[STORAGE],
                       loads=[resistive(33.0)], duration_s=(changes + 1) * EVENT, step_s=EVENT / 4)

    monkeypatch.setattr(ngspice, "_execute", measured)
    few, many = toggled(2), toggled(12)
    assert (len(many.times) - len(few.times)) / 10 == pytest.approx(65, abs=7)
    assert 1000 < ngspice.MAX_RAW_BYTES / ((sizes[1] - sizes[0]) / 10) < 2000


@pytest.mark.parametrize("model", MODELS)
def test_output_declared_empty_beside_a_live_input_starts_softly(model):
    """Nothing says that the path was on before time zero, so SLVSFG1A section 6.6 applies: 1.2 ms delay, 1.3 ms rise."""
    waves = declared(multiplexer(model), RAIL=0.0)
    tenth, ninety = (waves.crossing("rail", share * 3.3) for share in (0.1, 0.9))
    assert tenth == pytest.approx(1.2e-3, rel=0.05)
    assert ninety - tenth == pytest.approx(1.3e-3, rel=0.05)
    assert waves["main-current"][0] == 0
    assert max(waves["main-current"]) < 0.25


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("rail_v", [0.5, 1.65, 2.969, 2.971, 3.29])
def test_declared_output_continues_its_soft_start_where_it_stands(rail_v, model):
    """No path carries current at time zero, so the declared voltage neither loads the input nor causes an inrush."""
    waves = declared(multiplexer(model), RAIL=rail_v)
    assert waves["main-current"][0] == 0
    assert waves["main"][0] == pytest.approx(3.3, abs=1e-9)
    assert max(waves["main-current"]) < 0.25
    assert waves.lowest("rail") > rail_v - 3e-3
    if rail_v < 0.9 * 3.3:
        remaining = (0.9 - rail_v / 3.3) * 1.3e-3 / 0.8
        assert waves.crossing("rail", 0.9 * 3.3) == pytest.approx(remaining, rel=0.05, abs=5e-6)


@pytest.mark.parametrize(("mux", "load_ohm"), [
    (None, 100.0), (multiplexer("power_mux", parameters={"on_resistance": 100.0}), 100.0)])
def test_declaring_another_voltage_does_not_change_the_settled_start(mux, load_ohm):
    """PR1 is at 2 V anyway. The input feeds the load at time zero, not a source that does not exist."""
    settled, elsewhere = declared(mux, load_ohm), declared(mux, load_ohm, SELECT=2.0)
    for name in ("rail", "main-current"):
        assert elsewhere[name][0] == pytest.approx(settled[name][0], rel=1e-6)
        assert min(elsewhere[name]) == pytest.approx(min(settled[name]), rel=1e-6)
    assert carriers(elsewhere) == {"main"}


@pytest.mark.parametrize("model", MODELS)
def test_path_that_opens_below_the_restart_voltage_draws_nothing_back(model):
    """An overload holds the rail at 0.8 V when PR1 deselects IN1. The current only falls to zero."""
    waves = observe(moved("SELECT", 2.0, 0.0), dc("MODE", 3.0), dc("MAIN", 0.9), dc("AUX", 0.0),
                    pwl("RAIL", (0, 0.8), (2 * EVENT, 0.8)), mux=multiplexer(model, parameters=LOW_SUPPLY))
    assert waves.order() == ["main", ""]
    assert min(waves["main-current"]) > -1e-6


def test_fast_start_settings_are_as_fast_as_declared():
    times = {"startup_delay": 1e-6, "startup_rise": 1e-6, "switchover_delay": 1e-6}
    waves = observe(dc("SELECT", 2.0), dc("MODE", 3.0), moved("MAIN", 0.0, 3.3, over=1e-9), dc("AUX", 0.0),
                    loads=[resistive(100.0)], mux=multiplexer("power_mux", parameters=times))
    tenth, ninety = (waves.crossing("rail", share * 3.3) for share in (0.1, 0.9))
    assert tenth - EVENT == pytest.approx(2e-6, rel=0.03)
    assert ninety - tenth == pytest.approx(1e-6, rel=0.02)


@pytest.mark.parametrize("ground_v", [0.7, -5.0])
def test_device_ground_may_differ_from_the_ground_of_the_circuit(ground_v):
    """Every level counts from the ground pin. A rounding error across it must not turn a decision."""
    runs = {}
    for shift in (0.0, ground_v):
        sources = [dc("LOW", shift), dc("MODE", shift + 3.0), dc("MAIN", shift + 5.0), dc("AUX", shift + 3.3),
                   moved("SELECT", shift + 2.0, shift)]
        bench = {"duration_s": 3e-3, "step_s": 5e-5, "sources": sources, "loads": [{**resistive(10.0), "return_net": "LOW"}]}
        parts = [("C1", "47uF", "RAIL", "LOW"), ("R1", "1k", "LOW", "GND")]
        runs[shift] = simulate(circuit(bench, parts, gnd="LOW"))
    level, lifted = runs.values()
    assert lifted.order() == level.order() == ["main", "", "aux"]
    assert lifted.unpowered() == pytest.approx(level.unpowered(), rel=1e-3)
    lows = [(waves, waves["rail"].index(waves.lowest("rail"))) for waves in (level, lifted)]
    earlier, later = sorted(waves.times[index] for waves, index in lows)
    step = min(waves.times[index] - waves.times[index - 1] for waves, index in lows)
    assert later - earlier <= step
    assert lifted.at("rail", earlier) - ground_v == pytest.approx(level.at("rail", earlier), abs=1e-5)


def disturbed(pin: str, before: float, held: float, wild_v: float) -> list[str]:
    """The pin comes to rest at `held`. At 10 us its source lets go and a clamp takes over, some 0.4 mV beside it.

    The clamp does not conduct until then, so one iteration computes `wild_v` and the next one is right again.
    """
    amperes, sign = wild_v / 220, 1 if wild_v > 0 else -1
    clamp = held + sign * (abs(amperes) * 1e-3 + 1e-4)
    return [f"vhold hold 0 pwl(0 {before} 1u {before} 2u {held})", f"shold hold {pin} ctl 0 link",
            ".model link sw(ron=1m roff=1e9 vt=0.5 vh=0)", "bctl ctl 0 v=time>10u ? 0 : 1",
            f"ipull 0 {pin} {amperes}", f"rpull {pin} 0 220",
            f"bclamp {pin} 0 i=time>5u ? {'max' if sign > 0 else 'min'}(v({pin})-{clamp:.9g},0)*1000 : 0"]


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("step", ["0.5u", "5u"])
@pytest.mark.parametrize(("before", "held", "wild_v", "mode", "load", "idle"), [
    (3.0, 3.35, 66, 0, (100, "47u"), "secondary"), (3.7, 3.35, -66, 0, (100, "47u"), "primary"),
    (1.0, 1.58, 66, 3, (20, "1u"), "secondary")])
def test_discarded_iteration_leaves_no_trace(before, held, wild_v, mode, load, idle, step, method):
    """IN2 rests inside a band while nothing asks for it. At 20 us MODE and PR1 change and its history decides.

    It came from 3.0 V and rests 50 mV above IN1: IN1 keeps the load. It came from 3.7 V: IN2 gets the load. It
    never reached 1.6 V: with MODE high it is selected and must not feed the rail.
    """
    busy = "primary" if idle == "secondary" else "secondary"
    nodes = {"gnd": "0", "out": "out", "in1": "in1", "pr1": "pr", "mode": "mode", "in2": "in2"}
    part = Element("U1", "power_mux", tuple(nodes[name] for name in PowerMux.TERMINALS), dict(PowerMux.DEFAULTS), {})
    deck = "\n".join([
        "wild iteration", *PowerMux.emit(part, 0, None), *disturbed("in2", before, held, wild_v),
        "v1 in1 0 3.3", f"vm mode 0 pwl(0 3 20u 3 21u {mode})", "vp pr 0 pwl(0 2 20u 2 21u 0)",
        f"rl out 0 {load[0]}", f"cl out 0 {load[1]}", f".options method={method}", ".control", f"tran {step} 80u 0 {step}",
        f"meas tran most max i(v{idle}z0) from=23u to=80u", f"meas tran least min i(v{idle}z0) from=23u to=80u",
        f"meas tran carried min i(v{busy}z0) from=60u to=80u", "meas tran rail find v(out) at=80u",
        "quit", ".endc", ".end"])
    result = subprocess.run(["ngspice", "-b"], input=deck, text=True, capture_output=True, check=True)
    found = {name: float(value) for name, value in
             re.findall(r"(?im)^(most|least|carried|rail)\s*=\s*([-+0-9.e]+)", result.stdout)}
    assert max(abs(found["most"]), abs(found["least"])) < 1e-6
    if mode == 0:
        amperes = {"primary": 3.3, "secondary": held}[busy] / (load[0] + ON_RESISTANCE)
        assert (found["carried"], found["rail"]) == pytest.approx((amperes, amperes * load[0]), rel=1e-3)
    else:  # IN1 lets go when PR1 passes its threshold. From then on the 1 uF feed 20 ohm alone.
        assert found["rail"] == pytest.approx(3.3 * math.exp(-(80 - 20.5) / 20), rel=0.06)  # In steps of up to 5 us.
        assert abs(found["carried"]) < 1e-6
