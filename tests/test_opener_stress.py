"""Exploratory stress simulations are not hardware qualification."""

import importlib
import math
import shutil
from copy import deepcopy
from dataclasses import replace
from itertools import pairwise

import pytest
from opener_cases import (
    KNOWN_FAILURES,
    SIMULATION_DIR,
    cases,
    failures,
    fixture,
    solved,
)
from power_transients_reference import FuseReference, Run, SeriesRlc

from tracecad.garage_characterization import Point, Series
from tracecad.sim import service
from tracecad.sim.connectivity import resolve_elements

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


@pytest.fixture(scope="module")
def design(monkeypatch_module):
    monkeypatch_module.syspath_prepend(str(SIMULATION_DIR))
    return fixture("stress")


@pytest.fixture(scope="module")
def monkeypatch_module():
    with pytest.MonkeyPatch.context() as patch:
        yield patch


def test_decay_uses_low_device_thresholds_and_distinct_loads(design):
    benches = {bench["id"]: bench for bench in design["simulation_spec"]["testbenches"]}
    for voltage in (12, 30):
        for name, resistance in (("heavy", 6.6), ("light", 33.0)):
            bench = benches[f"decay-{voltage}v-{name}"]
            assert next(load for load in bench["loads"] if load["net"] == "3V3")["resistance_ohm"] == resistance
            assert bench["corners"][0]["parameters"]["U6"]["threshold"] == 2.871
            assert bench["corners"][0]["parameters"]["U2"]["uvlo_falling"] == 3.1
            points = next(source for source in bench["sources"] if source["id"] == "accessory")["points"]
            assert points == [[0.0, 0.0], [0.011, voltage], [0.25, voltage], [0.85, 0.0], [1.0, 0.0]]


@pytest.mark.parametrize(("load", "expected_uf"), [
    ("light", [88, 53, 88, 88]), ("heavy", [70.4, 42.4, 70.4, 70.4]),
])
def test_usb_transition_resolves_effective_storage_capacitance(design, load, expected_uf):
    bench = next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == f"usb-transitions-{load}")
    parts = {part.ref: part for part in resolve_elements(design, bench["corners"][0])}
    assert [parts[ref].parameters["value"] * 1e6 for ref in ("C16", "C17", "C25", "C28")] == pytest.approx(expected_uf)


@pytest.mark.parametrize(("bench", "corner"), cases("stress"))
def test_every_case_fails_exactly_the_checks_that_the_readme_explains(bench, corner):
    assert failures("stress", bench, corner) == KNOWN_FAILURES["stress"].get((bench, corner), set())


@pytest.mark.parametrize(("corner", "ohm", "starts"), [("nominal", 100.0, True), ("fast-monitor", 100.0, True), ("fast-monitor", 110.0, False)])
def test_a_weak_supply_starts_the_board_with_little_to_spare(design, corner, ohm, starts):
    """The inrush of the converter causes dips at U7. TI states twice how long one has to last: 20 us (table 6.6) and 9.9 us (figure 6-5)."""
    weaker = deepcopy(design)
    bench = next(item for item in weaker["simulation_spec"]["testbenches"] if item["id"] == "weak-start")
    next(item for item in bench["corners"] if item["id"] == corner)["source_resistance_ohm"] = {"accessory": ohm}
    solution = solved("stress", "weak-start", corner) if ohm == 100.0 else service.solve(weaker, {"bench": "weak-start", "corner": corner})
    traces, times = {trace["name"]: trace["values"] for trace in solution.wave["traces"]}, solution.wave["x"]
    # Before 20 ms the converter powers U7 up.
    resets = sum(before > 0.5 >= after for time, (before, after) in zip(times, pairwise(traces["monitor"]), strict=False) if time > 0.02)
    crossings = [time for time, (before, after) in zip(times, pairwise(traces["sense"]), strict=False) if (before < 0.405) != (after < 0.405) and time > 0.02]
    longest = max(end - start for start, end in zip(crossings[::2], crossings[1::2], strict=False))
    assert (resets == 0) == starts, resets
    assert {check["name"]: check["status"] for check in solution.checks()}["rail-up-within-90-ms"] == ("pass" if starts else "fail")
    assert longest == pytest.approx(10.6e-6 if starts else 11.6e-6, abs=0.2e-6)


def test_twice_the_typical_delay_of_the_multiplexer_leaves_the_rail_up(design):
    slower = deepcopy(design)
    bench = next(item for item in slower["simulation_spec"]["testbenches"] if item["id"] == "usb-transitions-heavy")
    twice = {"switchover_delay_1v8": 35.4e-6, "switchover_delay": 12.4e-6, "switchover_delay_5v": 16e-6}
    bench["corners"][0].setdefault("parameters", {})["U3"] = twice
    lowest = {check["name"]: check["value"] for check in service.solve(slower, {"bench": bench["id"], "corner": bench["corners"][0]["id"]}).checks()}["handover-minimum"]
    assert observed(bench["id"], bench["corners"][0]["id"])[0]["handover-minimum"]["value"] == pytest.approx(3.258, abs=1e-3)
    assert lowest == pytest.approx(3.237, abs=1e-3)


def observed(bench, corner):
    """The checks and traces of one case, on the solver's own samples."""
    solution = solved("stress", bench, corner)
    return ({check["name"]: check for check in solution.checks()},
            {trace["name"]: trace["values"] for trace in solution.wave["traces"]}, solution.wave["x"])


def stored(design, corner, net):
    """The effective capacitance from one net to ground in a corner."""
    pads = {part["ref"]: part["pins"] for part in design["components"]}
    return sum(part.parameters["value"] for part in resolve_elements(design, corner)
               if part.kind == "capacitor" and set(pads[part.ref].values()) == {net, "GND"})


@pytest.mark.parametrize(("corner", "threshold", "amps", "status"), [
    ("nominal", 2.93, 0.0295, "pass"), ("late-reset", 2.871, 0.0295, "fail"), ("late-reset-busy", 2.871, 0.0775, "pass")])
def test_time_below_minimum_follows_from_the_storage_behind_the_open_mux(design, corner, threshold, amps, status):
    """The rail falls from 3.0 V to the supervisor's threshold, then the 1 µF at EN discharges through 150 ohm."""
    bench = next(bench for bench in design["simulation_spec"]["testbenches"] if bench["id"] == "idle-decay")
    farad = stored(design, next(item for item in bench["corners"] if item["id"] == corner), "3V3")
    expected = farad * (3.0 - threshold) / amps + 150.0 * 1e-6 * math.log(threshold / 0.6)
    checks, _, _ = observed("idle-decay", corner)
    assert checks["rail-before-cutoff"]["status"] == "pass"
    assert checks["below-minimum-enabled"]["value"] == pytest.approx(expected, abs=8e-5)
    assert checks["below-minimum-enabled"]["status"] == status


def test_a_slow_decay_exceeds_the_melting_i2t_without_heating_the_fuse():
    """The integral says the fuse melts. A separately integrated heat balance agrees with the model that it stays cool."""
    checks, traces, times = observed("decay-12v-heavy", "low-threshold")
    result = Run(None, times, traces)
    assert result.integral("fuse", of=lambda amps: amps**2) > 1.2 * 0.0276
    fuse = FuseReference(0.106, 1.9, 0.0276, 1.17, ((0.53, 0.048), (0.29, 15.0)))
    expected = max(level for _, level in fuse.melting(lambda time: result.at("fuse", time), 1.0, 5e-4))
    assert checks["fuse-margin"]["value"] == pytest.approx(expected, rel=0.02)
    assert checks["fuse-margin"]["status"] == "pass"
    # The older check stays in the report and exceeds its limit, which holds for pulses up to 1 ms.
    assert checks["fuse-i2t"]["value"] > 1.2 * 0.0276
    assert checks["fuse-i2t"]["status"] == "fail"


PATH_OHM = 0.02 + 0.106 + 0.0888  # Closed contact, cold fuse and the series resistance of the Schottky.


def schottky_v(amps):
    """The forward voltage of the SS110 without its series resistance, from the parameters of its manufacturer."""
    return 2.0865 * 0.025865 * math.log(1 + amps / 17.007e-6)


@pytest.mark.parametrize(("corner", "volts", "ohm", "henry"), [
    ("nominal", 20.0, 0.23, 1.5e-6), ("stiff-30v", 30.0, 0.05, 0.4e-6), ("weak-supply", 20.0, 2.0, 5e-6)])
def test_insertion_peak_is_that_of_the_lead_and_the_input_capacitors(design, corner, volts, ohm, henry):
    _, traces, _ = observed("accessory-insertion", corner)
    peak = max(traces["fuse"])
    series = SeriesRlc(volts - schottky_v(peak), ohm + PATH_OHM, henry, stored(design, {}, "ACC_PROTECTED"))
    assert peak == pytest.approx(series.peak_current()[1], rel=0.02)


@pytest.mark.parametrize("corner", ["nominal", "stiff-30v", "weak-supply"])
def test_an_insertion_that_does_not_take_place_is_noticed(design, corner):
    """With an open fuse no current flows, so no limit is exceeded. The condition of the case has to fail."""
    opened = deepcopy(design)
    bench = next(bench for bench in opened["simulation_spec"]["testbenches"] if bench["id"] == "accessory-insertion")
    next(item for item in bench["corners"] if item["id"] == corner)["faults"] = {"F1": "open"}
    checks = {check["name"]: check["status"] for check in service.solve(opened, {"bench": bench["id"], "corner": corner}).checks()}
    assert checks == {"insertion-arrived": "fail", "insertion-i2t": "pass", "converter-input": "pass"}


def test_the_condition_of_the_insertion_follows_from_its_slowest_corner(design):
    """20 V charge the input for 80 us after the last bounce. What still flows then sets the drop of the diode."""
    checks, traces, _ = observed("accessory-insertion", "weak-supply")
    ohm = 2.0 + PATH_OHM
    amps = 20.0 / ohm * math.exp(-80e-6 / (ohm * stored(design, {}, "ACC_PROTECTED")))
    arrived = 20.0 - schottky_v(amps) - ohm * amps
    assert traces["protected"][-1] == pytest.approx(arrived, abs=0.05)
    assert checks["insertion-arrived"]["minimum"] == pytest.approx(arrived - 0.65, abs=0.05)


@pytest.mark.parametrize("corner", ["nominal", "large-storage"])
def test_unloaded_converter_output_discharges_in_seconds(design, corner):
    """The feedback divider and the pulled-down priority line are the known part of the leakage."""
    checks, traces, times = observed("usb-retention", corner)
    assert checks["buck-discharged"]["status"] == "pass"
    bench = next(bench for bench in design["simulation_spec"]["testbenches"] if bench["id"] == "usb-retention")
    farad = stored(design, next(item for item in bench["corners"] if item["id"] == corner), "BUCK_3V3")
    known_ohm = 1 / (1 / 142.2e3 + 1 / 56e3)
    empty = next(time for time, volts in zip(times, traces["buck"], strict=True) if volts <= 1.0)
    slowest = farad * known_ohm * math.log(3.37)
    assert 0.5 * slowest < empty < slowest
    after_handover = next(volts for time, volts in zip(times, traces["buck"], strict=True) if time >= 0.15)
    assert after_handover > 3.2


def test_a_bridge_powered_from_the_rail_does_not_enable_the_mcu_early():
    """Ideal 3.3 V lines hold EN up before the rail exists; pins that follow the rail cannot."""
    checks, traces, times = observed("powered-bridge", "nominal")
    assert checks["below-minimum-enabled"]["value"] == 0
    assert {name: check["status"] for name, check in checks.items()} == dict.fromkeys(checks, "pass")
    rising = [enable for time, enable, rail in zip(times, traces["en"], traces["rail"], strict=True) if rail < 2.9 and time < 0.1]
    assert max(rising) < 0.2


def test_characterization_variants_are_independent_and_bounded(design):
    stress = importlib.import_module("stress")
    varied = stress.sensitivity_design(stress.example_inputs())
    benches = varied["simulation_spec"]["testbenches"]
    original = design["simulation_spec"]["testbenches"]
    assert len(benches) == len(original)
    assert sum(len(b["corners"]) or 1 for b in benches) <= 32
    assert [b for b in benches if b["id"] != "door-stress"] == [
        b for b in original if b["id"] != "door-stress"
    ]
    corners = next(b for b in benches if b["id"] == "door-stress")["corners"]
    by_id = {c["id"]: c for c in corners}
    assert {"sensitivity-nominal", "C24-low", "C24-high", "U1-gpio_r-low", "U1-gpio_r-high"} <= by_id.keys()
    assert by_id["C24-low"]["variations"]["C24"]["derating"] == pytest.approx(0.5)
    assert by_id["C24-high"]["source_resistance_ohm"]["gpio-door"] == 25
    assert by_id["U1-gpio_r-low"]["variations"]["C24"]["derating"] == pytest.approx(0.7)
    assert by_id["U1-gpio_r-high"]["source_resistance_ohm"]["gpio-door"] == 33


def test_characterization_rejects_unimplemented_bindings(design):
    stress = importlib.import_module("stress")
    unsupported = Series("mux_hysteresis", "U3", "TPS2116", "V", "estimate", "test",
                         "supply_v", {"temperature_c": 25.0}, (Point(3.3, 0.01, 0.0),),
                         quantity="pr1_hysteresis")
    with pytest.raises(ValueError, match="unsupported"):
        stress.sensitivity_design([(unsupported, {"supply_v": 3.3, "temperature_c": 25.0})])


@pytest.mark.parametrize(("index", "field", "value"), [
    (0, "bias_v", 12.0), (0, "temperature_c", 50.0),
    (1, "supply_v", 12.0), (1, "temperature_c", 50.0),
])
def test_rejects_unrelated_stress_characterization(design, index, field, value):
    stress = importlib.import_module("stress")
    series, conditions = stress.example_inputs()[index]
    if field == series.axis:
        series = replace(series, points=(Point(value, series.points[0].value, series.points[0].uncertainty),))
    else:
        series = replace(series, fixed={**series.fixed, field: value})
    with pytest.raises(ValueError, match="condition"):
        stress.sensitivity_design([(series, {**conditions, field: value})])


def test_characterization_changes_simulated_relay_current(design):
    stress = importlib.import_module("stress")
    varied = stress.sensitivity_design(stress.example_inputs())
    low = service.run(varied, {"bench": "door-stress", "corner": "U1-gpio_r-low"})
    high = service.run(varied, {"bench": "door-stress", "corner": "U1-gpio_r-high"})
    assert low["status"] == high["status"] == "simulated"
    low_check = next(c for c in low["checks"] if c["name"] == "led-on")
    high_check = next(c for c in high["checks"] if c["name"] == "led-on")
    assert low_check["value"] != high_check["value"]


MEASURED_EFFICIENCY = (
    Series("efficiency", "U2", "LMR36510ADDAR", "ratio", "estimate", "illustrative test",
           "input_v", {"output_v": 3.3, "load_a": 0.1, "temperature_c": 25.0}, (Point(20.0, 0.8, 0.1),)),
    {"input_v": 20.0, "output_v": 3.3, "load_a": 0.1, "temperature_c": 25.0})


def test_current_buck_refuses_an_imposed_efficiency(design):
    """It computes its losses, so a measured efficiency is something to compare with, not an input."""
    stress = importlib.import_module("stress")
    with pytest.raises(ValueError, match="computes its efficiency"):
        stress.sensitivity_design([MEASURED_EFFICIENCY])


def test_efficiency_and_multiple_capacitors_vary_one_at_a_time(design):
    stress = importlib.import_module("stress")
    inputs = stress.example_inputs()
    inputs.extend([
        MEASURED_EFFICIENCY,
        (Series("capacitance_ratio", "C25", "GRM31CR60J227ME11L", "ratio", "estimate",
                "illustrative test", "bias_v", {"temperature_c": 25.0},
                (Point(3.3, 0.6, 0.1),)),
         {"bias_v": 3.3, "temperature_c": 25.0}),
    ])
    varied = stress.sensitivity_design(inputs, {"lmr36510a": "2"})
    bench = next(b for b in varied["simulation_spec"]["testbenches"] if b["id"] == "door-stress")
    corners = {c["id"]: c for c in bench["corners"]}
    assert corners["U2-efficiency-low"]["parameters"]["U2"]["efficiency"] == pytest.approx(0.7)
    assert corners["C25-high"]["parameters"]["U2"]["efficiency"] == pytest.approx(0.8)
    assert corners["C25-high"]["variations"]["C24"]["derating"] == pytest.approx(0.7)
    assert corners["C24-low"]["variations"]["C25"]["derating"] == pytest.approx(0.6)
    result = service.run(varied, {"bench": "door-stress", "corner": "U2-efficiency-low"})
    assert result["status"] == "simulated", result


@pytest.mark.parametrize(("input_v", "output_v", "load_a"), [
    (0.0, 3.3, 0.1), (12.0, 3.3, 0.1), (20.0, 5.0, 0.1), (20.0, 3.3, 0.2),
])
def test_stress_efficiency_rejects_unrelated_points(design, input_v, output_v, load_a):
    stress = importlib.import_module("stress")
    fixed = {"output_v": output_v, "load_a": load_a, "temperature_c": 25.0}
    series = Series("efficiency", "U2", "LMR36510ADDAR", "ratio", "estimate", "test",
                    "input_v", fixed, (Point(input_v, 0.8, 0.1),))
    with pytest.raises(ValueError, match="condition"):
        stress.sensitivity_design([(series, {**fixed, "input_v": input_v})], {"lmr36510a": "2"})
