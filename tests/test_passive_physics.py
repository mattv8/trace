"""Biased capacitors, saturating inductors and series parasitics against closed forms, on real ngspice."""

import json
import math
from bisect import bisect_left
from itertools import pairwise
from pathlib import Path

import pytest

from tracecad.sim.compiler.passives import emit_passive, inductances
from tracecad.sim.connectivity import Element
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.service import solve

# An illustrative class-II shape: steep loss, unequal segments, not a real part.
BIAS = [[0.0, 1.0], [2.0, 0.9], [4.0, 0.62], [6.3, 0.35], [10.0, 0.18]]
SATURATION = [[0.0, 1.0], [1.0, 0.98], [2.0, 0.85], [3.0, 0.55], [4.0, 0.3]]
FARAD, HENRY = 10e-6, 22e-6


def _design(components: dict, bench: dict, corner: dict) -> dict:
    """Two-terminal passives: reference -> (model, value, first net, second net)."""
    parts = [{"ref": ref, "value": value, "pins": {"1": first, "2": second}}
             for ref, (_, value, first, second) in components.items()]
    bindings = {ref: {"model": kind, "pin_map": {"p": "1", "n": "2"}} for ref, (kind, *_) in components.items()}
    spec = {"version": 1, "ground": "GND", "bindings": bindings,
            "testbenches": [{"id": "b", "corners": [{"id": "c", **corner}], **bench}]}
    SimulationSpec.model_validate(spec)
    return {"name": "passive", "components": parts, "simulation_spec": spec}


def _solve(components: dict, bench: dict, corner: dict) -> tuple[list[float], dict[str, list[float]]]:
    wave = solve(_design(components, bench, corner), {}).wave
    return wave["x"], {trace["name"]: trace["values"] for trace in wave["traces"]}


def _ratio(curve: list, x: float) -> float:
    for (left, low), (right, high) in pairwise(curve):
        if x <= right:
            return low + (high - low) * (x - left) / (right - left)
    return curve[-1][1]


def _area(curve: list, x: float) -> float:
    """Signed integral of the curve from zero, by quadrature that is exact between breakpoints."""
    grid = sorted({0.0, abs(x), *(point for point, _ in curve if point < abs(x))})
    area = sum((right - left) * (_ratio(curve, left) + _ratio(curve, right)) / 2 for left, right in pairwise(grid))
    return math.copysign(area, x)


def _integral(x: list[float], y: list[float]) -> float:
    return sum((b - a) * (c + d) / 2 for (a, b), (c, d) in zip(pairwise(x), pairwise(y), strict=True))


def _at(x: list[float], y: list[float], position: float) -> float:
    index = max(1, bisect_left(x, position))
    fraction = (position - x[index - 1]) / (x[index] - x[index - 1])
    return y[index - 1] + fraction * (y[index] - y[index - 1])


def _window(x: list[float], y: list[float], start: float, stop: float) -> tuple[list[float], list[float]]:
    inside = [(a, b) for a, b in zip(x, y, strict=True) if start < a < stop]
    return [start, *(a for a, _ in inside), stop], [_at(x, y, start), *(b for _, b in inside), _at(x, y, stop)]


OUT = {"id": "v", "kind": "voltage", "net": "OUT"}
DRIVE = {"id": "i", "kind": "current", "source": "drive"}


def _drive(kind: str = "dc", **shape) -> dict:
    return {"id": "drive", "net": "IN", "kind": kind, **shape}


@pytest.mark.parametrize("bias", [0.0, 1.0, 3.0, -3.0, 5.0, 9.0])
def test_small_signal_capacitance_follows_the_bias_curve(bias):
    hertz = 1000.0
    _, traces = _solve({"C1": ("capacitor", "10uF", "IN", "GND")},
                       {"analysis": "ac", "sweep": {"start": hertz, "stop": 3 * hertz, "points": 3},
                        "sources": [_drive(value=bias, ac=1.0)], "probes": [DRIVE]},
                       {"variations": {"C1": {"bias": BIAS}}})
    assert traces["i"][0] / (2 * math.pi * hertz) == pytest.approx(FARAD * _ratio(BIAS, abs(bias)), rel=1e-6)


def test_constant_current_charges_the_integrated_curve():
    amps, stop = 1e-3, 50e-3
    times, traces = _solve({"C1": ("capacitor", "10uF", "OUT", "GND")},
                           {"analysis": "tran", "duration_s": stop, "step_s": 5e-5, "initial_v": {"OUT": 0.0},
                            "sources": [{"id": "feed", "net": "GND", "return_net": "OUT", "kind": "current",
                                         "value": amps}], "probes": [OUT]},
                           {"variations": {"C1": {"bias": BIAS}}})
    assert traces["v"][-1] > 6.3
    for time, volts in zip(times, traces["v"], strict=True):
        assert FARAD * _area(BIAS, volts) == pytest.approx(amps * time, abs=2e-9)


def test_closed_voltage_cycle_returns_charge_and_energy():
    """Q(V) is a state function: whole periods through both polarities store nothing."""
    period = 1e-3
    times, traces = _solve({"C1": ("capacitor", "10uF", "IN", "GND")},
                           {"analysis": "tran", "duration_s": 3 * period, "step_s": 2e-6,
                            "sources": [_drive("sine", value=2.0, amplitude=6.0, frequency_hz=1 / period)],
                            "probes": [{**OUT, "net": "IN"}, DRIVE]},
                           {"variations": {"C1": {"bias": BIAS}}})
    current = [-value for value in traces["i"]]
    power = [volts * amps for volts, amps in zip(traces["v"], current, strict=True)]
    swing = FARAD * (_area(BIAS, 8.0) - _area(BIAS, -4.0))
    trough, crest = 1.75 * period, 2.25 * period
    assert _integral(*_window(times, current, trough, crest)) == pytest.approx(swing, rel=1e-4)
    # The first period is left out: the solver records the current step at time zero as a ramp.
    assert _integral(*_window(times, current, period, 3 * period)) == pytest.approx(0, abs=1e-4 * swing)
    assert _integral(*_window(times, power, period, 3 * period)) == pytest.approx(0, abs=1e-4 * swing * 8.0)


@pytest.mark.parametrize("bias, volts", [(None, 0.0), (BIAS, 5.0)])
def test_parasitic_tank_rings_at_its_closed_form_frequency_and_damping(bias, volts):
    """A 10 mV step excites series ESL, C and ESR; the biased case linearises at 5 V."""
    esl, esr, step, start = 2e-9, 5e-3, 1e-2, 1e-7
    farad = FARAD * (_ratio(BIAS, volts) if bias else 1.0)
    variation = {"esl_h": esl, "esr_ohm": esr, **({"bias": bias} if bias else {})}
    times, traces = _solve({"C1": ("capacitor", "10uF", "IN", "GND")},
                           {"analysis": "tran", "duration_s": 4e-6, "step_s": 2e-9,
                            "sources": [_drive("pwl", value=volts, points=[
                                [0.0, volts], [start, volts], [start + 1e-11, volts + step], [1.0, volts + step]])],
                            "probes": [DRIVE]}, {"variations": {"C1": variation}})
    decay = esr / (2 * esl)
    ring = math.sqrt(1 / (esl * farad) - decay ** 2)
    peak = step / (ring * esl)
    for time, amps in zip(times, traces["i"], strict=True):
        elapsed = time - start
        expected = peak * math.exp(-decay * elapsed) * math.sin(ring * elapsed) if elapsed > 0 else 0.0
        assert -amps == pytest.approx(expected, abs=0.01 * peak)


def test_constant_voltage_drives_the_integrated_inductance_curve():
    volts, stop = 1.0, 60e-6
    times, traces = _solve({"L1": ("inductor", "22uH", "IN", "GND")},
                           {"analysis": "tran", "duration_s": stop, "step_s": 1e-7,
                            "sources": [_drive("pwl", value=0.0, points=[[0.0, 0.0], [1e-9, volts], [1.0, volts]],
                                               resistance_ohm=1e-6)], "probes": [DRIVE]},
                           {"variations": {"L1": {"bias": SATURATION}}})
    assert -traces["i"][-1] > 3.0
    for time, amps in zip(times, traces["i"], strict=True):
        assert HENRY * _area(SATURATION, -amps) == pytest.approx(volts * max(0.0, time - 0.5e-9), abs=5e-9)


def test_saturation_rating_needs_an_inductance_curve_that_reaches_it():
    def run(variation: dict) -> list[float]:
        return _solve({"L1": ("inductor", "22uH", "IN", "GND")},
                      {"analysis": "tran", "duration_s": 1e-6, "step_s": 1e-8,
                       "sources": [_drive(value=1.0, resistance_ohm=1.0)], "probes": [DRIVE]},
                      {"variations": {"L1": variation}})[1]["i"]

    with pytest.raises(ValueError, match="SATURATION"):
        run({"saturation_a": 3.0})
    with pytest.raises(ValueError, match="reach the saturation current"):
        run({"saturation_a": 5.0, "bias": SATURATION})
    assert run({"saturation_a": 3.0, "bias": SATURATION})[-1] == pytest.approx(-1.0, rel=1e-6)


@pytest.mark.parametrize("kind, celsius, ratio", [
    ("capacitor", 25.0, 1.0), ("capacitor", 85.0, 0.85), ("capacitor", 55.0, 0.925), ("resistor", -40.0, 0.75)])
def test_temperature_curve_scales_the_value_between_its_points(kind, celsius, ratio):
    design = _design({"X1": (kind, "10", "IN", "GND")},
                     {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-5,
                      "sources": [_drive(value=1.0)], "probes": [DRIVE]},
                     {"temperature_c": celsius,
                      "variations": {"X1": {"temperature": [[-40.0, 0.75], [25.0, 1.0], [85.0, 0.85]]}}})
    assert solve(design, {}).compiled["models"]["X1"]["parameters"]["value"] == pytest.approx(10 * ratio)


@pytest.mark.parametrize("kind, variation, corner, message", [
    ("capacitor", {"temperature": [[0.0, 1.1], [25.0, 1.0]]}, {"temperature_c": 60.0}, "outside the supplied"),
    ("resistor", {"bias": BIAS}, {}, "no bias curve"),
    ("inductor", {"esl_h": 1e-9}, {}, "series inductance"),
])
def test_variation_without_physical_meaning_or_data_is_refused(kind, variation, corner, message):
    design = _design({"X1": (kind, "1", "IN", "GND")},
                     {"analysis": "op", "sources": [_drive(value=1.0, resistance_ohm=1.0)], "probes": [DRIVE]},
                     {**corner, "variations": {"X1": variation}})
    with pytest.raises(ValueError, match=message):
        solve(design, {})


@pytest.mark.parametrize("fault, volts", [("open", 1.0), ("short", 0.0)])
def test_a_failed_part_ignores_its_variation(fault, volts):
    _, traces = _solve({"C1": ("capacitor", "1uF", "OUT", "GND"), "R1": ("resistor", "1k", "IN", "OUT")},
                       {"analysis": "tran", "duration_s": 1e-4, "step_s": 1e-6,
                        "sources": [_drive(value=1.0)], "probes": [OUT]},
                       {"temperature_c": 60.0, "faults": {"C1": fault},
                        "variations": {"C1": {"bias": BIAS, "esl_h": 1e-9, "esr_ohm": 0.1,
                                              "temperature": [[-40.0, 0.9], [85.0, 0.8]]}}})
    assert traces["v"][-1] == pytest.approx(volts, abs=1e-6)


def test_shunt_inductance_adds_its_voltage_step():
    """A current-sense resistor with series inductance reads V = R i + L di/dt during a ramp."""
    ohms, henries, slope = 0.1, 5e-9, 1e6
    times, traces = _solve({"R1": ("resistor", "0.1", "OUT", "GND"), "R2": ("resistor", "1k", "IN", "OUT")},
                           {"analysis": "tran", "duration_s": 2e-6, "step_s": 2e-9,
                            "sources": [_drive("pwl", value=0.0, points=[[0.0, 0.0], [2e-6, slope * 2e-6 * 1000.0]])],
                            "probes": [OUT, DRIVE]}, {"variations": {"R1": {"esl_h": henries}}})
    amps = -_at(times, traces["i"], 1e-6)
    assert _at(times, traces["v"], 1e-6) == pytest.approx(ohms * amps + henries * slope, rel=2e-3)


def test_biased_storage_converges_from_an_operating_point():
    """The DC solution sees an open capacitor and a shorted inductor, without a singular matrix."""
    _, traces = _solve({"L1": ("inductor", "22uH", "IN", "OUT"), "C1": ("capacitor", "10uF", "OUT", "GND"),
                        "R1": ("resistor", "10", "OUT", "GND")},
                       {"analysis": "op", "sources": [_drive(value=5.0, resistance_ohm=1.0)], "probes": [OUT]},
                       {"variations": {"L1": {"bias": SATURATION, "esr_ohm": 0.5},
                                       "C1": {"bias": BIAS, "esr_ohm": 0.01, "esl_h": 1e-9}}})
    assert traces["v"][0] == pytest.approx(5.0 * 10 / 11.5, rel=1e-9)


@pytest.mark.parametrize("step", [1e-5, 2.5e-6, 1.25e-6])
def test_settled_storage_behind_a_diode_survives_the_loss_of_its_supply(step):
    """The displacement current is near zero here. Tested as a branch current, rounding alone stopped the solver."""
    design = json.loads((Path(__file__).parents[1] / "examples/studies/hold-up.json").read_text())
    [bench] = design["simulation_spec"]["testbenches"]
    corner, supply, load = bench["corners"][0], bench["sources"][0], bench["loads"][0]["current"]
    bench.update(step_s=step, solver={"reltol": 1e-5})
    corner.update(temperature_c=-40.0, source_resistance_ohm={"supply": 0.0764}, source_inductance_h={"supply": 3e-7})
    wave = solve(design, {}).wave
    bus = next(trace["values"] for trace in wave["traces"] if trace["name"] == "bus")
    lost_at, back_at = supply["points"][2][0], supply["points"][3][0]
    settled, lowest = _at(wave["x"], bus, lost_at), _at(wave["x"], bus, back_at)
    storage = [corner["variations"][f"C{index}"] for index in range(1, 5)]
    cold = [next(low + (high - low) * (-40 - left) / (right - left) for (left, low), (right, high)
                 in pairwise(part["temperature"]) if -40 <= right) for part in storage]
    levels = [lowest + (settled - lowest) * index / 2000 for index in range(2001)]
    released = sum(22e-6 * ratio * _integral(levels, [volts * _ratio(part["bias"], volts) for volts in levels])
                   for part, ratio in zip(storage, cold, strict=True))
    assert released == pytest.approx(load["value"] * load["power_v"] * (back_at - lost_at), rel=2e-3)


# A declared start: the storage has its voltage and nothing else moves

DECLARED_V, SUPPLY_V, LEAD_OHM, LOAD_OHM = 4.0, 5.0, 1.0, 20.0
VARIANTS = {"constant": {}, "flat": {"L1": {"bias": [[0.0, 1.0], [4.0, 1.0]]}, "C1": {"bias": [[0.0, 1.0], [10.0, 1.0]]}},
            "biased": {"L1": {"bias": SATURATION}, "C1": {"bias": BIAS}}}


def _started(variations: dict) -> tuple[list[float], dict[str, list[float]]]:
    """A filter whose output is declared at 4 V, with series parasitics on the capacitor."""
    variations = {"L1": variations.get("L1", {}), "C1": {**variations.get("C1", {}), "esr_ohm": 0.02, "esl_h": 1e-9}}
    return _solve({"L1": ("inductor", "22uH", "IN", "OUT"), "C1": ("capacitor", "10uF", "OUT", "GND"),
                   "R1": ("resistor", f"{LOAD_OHM:g}", "OUT", "GND")},
                  {"analysis": "tran", "duration_s": 2e-4, "step_s": 1e-7, "initial_v": {"OUT": DECLARED_V},
                   "sources": [_drive(value=SUPPLY_V, resistance_ohm=LEAD_OHM)],
                   "probes": [OUT, {"id": "in", "kind": "voltage", "net": "IN"}, DRIVE]}, {"variations": variations})


@pytest.fixture(scope="module")
def started():
    return {name: _started(variations) for name, variations in VARIANTS.items()}


@pytest.mark.parametrize("name", ["flat", "biased"])
def test_a_declared_start_does_not_depend_on_the_bias_data(started, name):
    """The charge belongs to the declared voltage, and the first steps show no current that constant parts would not have."""
    constant_times, constant = started["constant"]
    times, traces = started[name]
    assert traces["v"][0] == pytest.approx(DECLARED_V, abs=1e-6)
    # The curves take 10 ns to move the voltage by 1 mV, even with the largest current that the source can give.
    for index in range(bisect_left(times, 1e-8)):
        for quantity in ("v", "i"):
            expected = _at(constant_times, constant[quantity], times[index])
            assert traces[quantity][index] == pytest.approx(expected, abs=1e-3)


def test_flat_bias_data_change_nothing(started):
    times, constant = started["constant"]
    flat_times, flat = started["flat"]
    worst = max(abs(_at(flat_times, flat["v"], time) - volts) for time, volts in zip(times[1:-1], constant["v"][1:-1], strict=True))
    assert worst < 1e-4


@pytest.mark.parametrize("name, storage, winding", [
    ("flat", [[0.0, 1.0], [10.0, 1.0]], [[0.0, 1.0], [4.0, 1.0]]), ("biased", BIAS, SATURATION)])
def test_charge_and_flux_follow_from_the_declared_start(started, name, storage, winding):
    times, traces = started[name]
    coil = [-amps for amps in traces["i"]]
    charge = _integral(times, [amps - volts / LOAD_OHM for amps, volts in zip(coil, traces["v"], strict=True)])
    flux = _integral(times, [first - second for first, second in zip(traces["in"], traces["v"], strict=True)])
    # The capacitor's own voltage differs from the output by the drop across its series resistance.
    inner = traces["v"][-1] - 0.02 * (coil[-1] - traces["v"][-1] / LOAD_OHM)
    assert charge == pytest.approx(FARAD * (_area(storage, inner) - _area(storage, DECLARED_V)), abs=2e-3 * FARAD * DECLARED_V)
    assert flux == pytest.approx(HENRY * (_area(winding, coil[-1]) - _area(winding, coil[0])), abs=2e-3 * HENRY * 4.0)


@pytest.mark.parametrize("kind, manifest, expected", [
    ("inductor", {}, {"lx5": "current"}),
    ("inductor", {"bias_curve": SATURATION, "esr_ohm": 0.1}, {"vwinding5": "current"}),
    ("resistor", {"esl_h": 1e-9}, {"lesl5": "current"}),
    ("capacitor", {"esl_h": 1e-9, "esr_ohm": 0.1}, {"lesl5": "state"}),
    ("capacitor", {"bias_curve": BIAS, "esl_h": 1e-9}, {"lesl5": "state"}),
    ("capacitor", {"bias_curve": BIAS}, {}), ("resistor", {}, {})])
def test_every_inductance_of_a_part_is_named(kind, manifest, expected):
    """Whoever opens the coils for a declared start needs all of them, each with its two nodes first."""
    part = Element("X1", kind, ("1", "0"), {"value": 1e-6}, manifest)
    lines = emit_passive(part, 5)
    assert inductances(part, 5) == expected
    assert {line.split()[0] for line in lines if line.startswith("l")} <= expected.keys()
    for name, role in expected.items():
        [line] = [line for line in lines if line.split()[0] == name]
        assert role == "state" or len(line.split()) == 4


@pytest.mark.parametrize("kind, value, curve, end, unit", [
    ("capacitor", "10uF", [[0.0, 1.0], [6.0, 0.4]], 6.0, "V"), ("inductor", "22uH", [[0.0, 1.0], [3.0, 0.5]], 3.0, "A")])
def test_a_solution_outside_the_bias_data_is_refused(kind, value, curve, end, unit):
    """The curve holds its last ratio beyond its end for the solver only; such a result is never returned."""
    def run(level: float):
        return _solve({"X1": (kind, value, "OUT", "GND"), "R1": ("resistor", "1", "IN", "OUT")},
                      {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6,
                       "sources": [_drive("pwl", value=0.0, points=[[0.0, 0.0], [1e-5, level], [1.0, level]])],
                       "probes": [OUT, DRIVE]}, {"variations": {"X1": {"bias": curve}}})

    _, traces = run(0.99 * end)
    assert max(map(abs, traces["v" if kind == "capacitor" else "i"])) == pytest.approx(0.99 * end, rel=1e-3)
    with pytest.raises(ValueError, match=rf"BIAS: X1: .* ends at {end:g} {unit}"):
        run(1.02 * end)


def test_only_circuits_with_bias_data_carry_a_guard():
    circuit = {"C1": ("capacitor", "10uF", "IN", "GND")}
    bench = {"analysis": "op", "sources": [_drive(value=1.0)], "probes": [DRIVE]}
    assert "guards" not in solve(_design(circuit, bench, {"variations": {"C1": {"esr_ohm": 0.1}}}), {}).compiled
    biased = {"variations": {"C1": {"bias": BIAS}}}
    assert len(solve(_design(circuit, bench, biased), {}).compiled["guards"]) == 1
    assert "guards" not in solve(_design(circuit, bench, {**biased, "faults": {"C1": "open"}}), {}).compiled
