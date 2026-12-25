"""Biased capacitors, saturating inductors and series parasitics against closed forms, on real ngspice."""

import math
from bisect import bisect_left
from itertools import pairwise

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


@pytest.mark.parametrize("bias", [0.5, 1.5, -2.5, 3.7])
def test_small_signal_inductance_follows_the_saturation_curve(bias):
    hertz = 1e4
    _, traces = _solve({"L1": ("inductor", "22uH", "OUT", "GND")},
                       {"analysis": "ac", "sweep": {"start": hertz, "stop": 3 * hertz, "points": 3},
                        "sources": [{"id": "drive", "net": "OUT", "kind": "current", "value": bias, "ac": 1.0}], "probes": [OUT]},
                       {"variations": {"L1": {"bias": SATURATION}}})
    assert traces["v"][0] / (2 * math.pi * hertz) == pytest.approx(HENRY * _ratio(SATURATION, abs(bias)), rel=1e-6)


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


@pytest.mark.parametrize("value, farad, ohm", [("1pF", 1e-12, 1e7), ("100pF", 1e-10, 1e6), ("10uF", 1e-5, 1.0)])
def test_accuracy_does_not_depend_on_the_size_of_the_part(value, farad, ohm):
    """A step charges the part through a resistor, with 0.5 uA to 5 A. The time to reach a voltage is an integral."""
    step_v, tau = 5.0, ohm * farad
    bench = {"analysis": "tran", "duration_s": 6 * tau, "step_s": tau / 50, "probes": [OUT, DRIVE],
             "sources": [_drive("pwl", value=0.0, points=[[0.0, 0.0], [0.1 * tau, 0.0], [0.1001 * tau, step_v], [99 * tau, step_v]])]}
    circuit = {"R1": ("resistor", f"{ohm:g}", "IN", "OUT"), "C1": ("capacitor", value, "OUT", "GND")}
    levels = [step_v * (1 - math.exp(-7 * index / 5000)) for index in range(5001)]
    reached = [0.10005 * tau]
    for low, high in pairwise(levels):
        middle = (_ratio(BIAS, low) + _ratio(BIAS, high)) / 2
        reached.append(reached[-1] + tau * middle * math.log((step_v - low) / (step_v - high)))
    times, traces = _solve(circuit, bench, {"variations": {"C1": {"bias": BIAS}}})
    for time, volts, amps in zip(times, traces["v"], traces["i"], strict=True):
        if 0.12 * tau < time < reached[-1]:
            expected = _at(reached, levels, time)
            assert volts == pytest.approx(expected, abs=1e-4 * step_v)
            assert -amps == pytest.approx((step_v - expected) / ohm, abs=1e-4 * step_v / ohm)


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
    ("capacitor", {"bias": [[0.0, 1.0], [0.999e-3, 0.9]]}, {}, "X1: .* at least 0.001 V"),
    ("inductor", {"bias": [[0.0, 1.0], [0.999e-6, 0.9]]}, {}, "X1: .* at least 1e-06 A"),
])
def test_variation_without_physical_meaning_or_data_is_refused(kind, variation, corner, message):
    design = _design({"X1": (kind, "1", "IN", "GND")},
                     {"analysis": "op", "sources": [_drive(value=1.0, resistance_ohm=1.0)], "probes": [DRIVE]},
                     {**corner, "variations": {"X1": variation}})
    with pytest.raises(ValueError, match=message):
        solve(design, {})


@pytest.mark.parametrize("fault, volts", [("open", 1.0), ("short", 0.0)])
def test_a_failed_part_ignores_its_variation(fault, volts):
    """Its temperature curve ends below the temperature of the corner, and its bias curve below the source voltage."""
    _, traces = _solve({"C1": ("capacitor", "1uF", "OUT", "GND"), "R1": ("resistor", "1k", "IN", "OUT")},
                       {"analysis": "tran", "duration_s": 1e-4, "step_s": 1e-6,
                        "sources": [_drive(value=1.0)], "probes": [OUT]},
                       {"temperature_c": 60.0, "faults": {"C1": fault},
                        "variations": {"C1": {"bias": [[0.0, 1.0], [0.5, 0.8]], "esl_h": 1e-9, "esr_ohm": 0.1,
                                              "temperature": [[-40.0, 0.9], [50.0, 0.8]]}}})
    assert traces["v"][-1] == pytest.approx(volts, abs=1e-6)


@pytest.mark.parametrize("variation", [{"saturation_a": 5.0, "bias": SATURATION}, {"saturation_a": 5.0}])
@pytest.mark.parametrize("fault, volts", [("open", 1.0), ("short", 0.0)])
def test_a_failed_coil_needs_no_data_up_to_its_saturation_current(variation, fault, volts):
    _, traces = _solve({"L1": ("inductor", "22uH", "OUT", "GND"), "R1": ("resistor", "1k", "IN", "OUT")},
                       {"analysis": "op", "sources": [_drive(value=1.0)], "probes": [OUT]},
                       {"faults": {"L1": fault}, "variations": {"L1": variation}})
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


def _part(ref: str, value: str, pins: dict, model: str, pin_map: dict, **binding) -> tuple[dict, dict]:
    return {"ref": ref, "value": value, "pins": pins}, {ref: {"model": model, "pin_map": pin_map, **binding}}


@pytest.mark.parametrize("step", [1e-5, 2.5e-6, 1.25e-6])
def test_settled_storage_behind_a_diode_survives_the_loss_of_its_supply(step):
    """The current of the storage is near zero here. Tested as a branch current, rounding alone stopped the solver."""
    marked, cold, watts, lost_at, back_at = 88e-6, 0.895, 0.1, 0.00101, 0.011
    curve = [[0.0, 1.0], [2.0, 0.93], [4.7, 0.65], [7.5, 0.43], [9.3, 0.34], [13.2, 0.23], [25.0, 0.1]]
    supply = _drive("pwl", value=12.0, resistance_ohm=0.0764, inductance_h=3e-7, damping_ohm=50.0, points=[
        [0.0, 12.0], [0.001, 12.0], [lost_at, 0.0], [back_at, 0.0], [0.01101, 12.0], [0.02, 12.0]])
    design = _design({"C1": ("capacitor", "88uF", "OUT", "GND")},
                     {"analysis": "tran", "duration_s": 0.02, "step_s": step, "solver": {"reltol": 1e-5}, "probes": [OUT],
                      "sources": [supply],
                      "loads": [{"id": "converter", "net": "OUT", "current": {
                          "kind": "dc", "value": watts / 12.0, "power_v": 12.0, "knee_v": 4.0}}]},
                     {"temperature_c": -40.0, "variations": {
                         "C1": {"bias": curve, "derating": cold, "esr_ohm": 1e-3, "esl_h": 1.1e-10}}})
    diode, binding = _part("D1", "SS110", {"1": "OUT", "2": "IN"}, "ss110", {"a": "2", "k": "1"})
    design["components"].append({**diode, "mpn": "SS110", "footprint": "Diode_SMD:D_SMA"})
    design["simulation_spec"]["bindings"] |= binding
    wave = solve(design, {}).wave
    [bus] = [trace["values"] for trace in wave["traces"]]
    settled, lowest = _at(wave["x"], bus, lost_at), _at(wave["x"], bus, back_at)
    levels = [lowest + (settled - lowest) * index / 2000 for index in range(2001)]
    released = marked * cold * _integral(levels, [volts * _ratio(curve, volts) for volts in levels])
    assert released == pytest.approx(watts * (back_at - lost_at), rel=2e-3)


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
    """The charge belongs to the declared voltage, the coil starts without a current, and the first steps are those of constant parts."""
    constant_times, constant = started["constant"]
    times, traces = started[name]
    assert traces["v"][0] == pytest.approx(DECLARED_V, abs=1e-6)
    # After its first picosecond the coil carries V * 1 ps / L. The net behind the source's resistance starts with that.
    assert -traces["i"][0] == pytest.approx((SUPPLY_V - DECLARED_V) * 1e-12 / HENRY, rel=0.01)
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


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("kind, value, quantity", [("capacitor", "10uF", "v"), ("inductor", "22uH", "i")])
def test_the_end_of_the_data_counts_in_volts_and_amperes(kind, value, quantity, sign):
    """On a steep tail the charge and the flux hardly grow, although the voltage or the current is far outside.

    With coarser steps the solver itself overshoots the end of the data by a few tenths of a percent, and the run is refused.
    """
    def run(level: float):
        return _solve({"X1": (kind, value, "OUT", "GND"), "R1": ("resistor", "1", "IN", "OUT")},
                      {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6, "solver": {"reltol": 1e-6, "max_step_s": 1e-7},
                       "sources": [_drive("pwl", value=0.0, points=[[0.0, 0.0], [1e-5, sign * level], [1.0, sign * level]])],
                       "probes": [OUT, DRIVE]},
                      {"variations": {"X1": {"bias": [[0.0, 1.0], [1.0, 1e-6]], "esr_ohm": 1e-3}}})

    _, traces = run(0.999)
    assert max(map(abs, traces[quantity])) == pytest.approx(0.999, rel=2e-3)
    for level in (1.002, 1.25):
        with pytest.raises(ValueError, match="BIAS: X1"):
            run(level)


def test_a_smaller_step_resolves_a_run_that_overshoots_the_end_of_the_data():
    """The exact solution stays at 0.999 V. At a steep end the default steps overshoot 1 V, as docs/simulation.md says."""
    def run(**solver):
        return _solve({"C1": ("capacitor", "10uF", "OUT", "GND"), "R1": ("resistor", "1", "IN", "OUT")},
                      {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6, "probes": [OUT], **solver,
                       "sources": [_drive("pwl", value=0.0, points=[[0.0, 0.0], [1e-5, 0.999], [1.0, 0.999]])]},
                      {"variations": {"C1": {"bias": [[0.0, 1.0], [1.0, 1e-3]], "esr_ohm": 1e-3}}})

    with pytest.raises(ValueError, match="BIAS: C1"):
        run()
    _, traces = run(solver={"max_step_s": 1e-7})
    assert traces["v"][-1] == pytest.approx(0.999, rel=1e-3)


@pytest.mark.parametrize("solver", [{}, {"solver": {"record_from_s": 5e-6}}])
def test_the_shortest_accepted_data_are_judged_right_at_a_high_common_voltage(solver):
    """The check needs a millionth of 1 mV, from the difference of two node voltages that are rounded near 1 kV."""
    def run(volts: float):
        return _solve({"C1": ("capacitor", "1uF", "IN", "OUT"), "R1": ("resistor", "1M", "OUT", "GND")},
                      {"analysis": "tran", "duration_s": 1e-5, "step_s": 1e-7, "probes": [OUT], **solver,
                       "sources": [_drive(value=1000.0 + volts), {"id": "common", "net": "OUT", "kind": "dc", "value": 1000.0}]},
                      {"variations": {"C1": {"bias": [[0.0, 1.0], [1e-3, 0.9]]}}})

    run(1e-3 * (1 + 0.5e-6))
    with pytest.raises(ValueError, match="BIAS: C1"):
        run(1e-3 * (1 + 2e-6))


def test_only_circuits_with_bias_data_carry_a_guard():
    circuit = {"C1": ("capacitor", "10uF", "IN", "GND")}
    bench = {"analysis": "op", "sources": [_drive(value=1.0)], "probes": [DRIVE]}
    assert "guards" not in solve(_design(circuit, bench, {"variations": {"C1": {"esr_ohm": 0.1}}}), {}).compiled
    biased = {"variations": {"C1": {"bias": BIAS}}}
    assert len(solve(_design(circuit, bench, biased), {}).compiled["guards"]) == 1
    assert "guards" not in solve(_design(circuit, bench, {**biased, "faults": {"C1": "open"}}), {}).compiled
