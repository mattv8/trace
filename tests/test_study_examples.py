"""The study examples against solutions that use neither a circuit solver nor Trace's own arithmetic."""

import itertools
import json
import math
import shutil
from itertools import pairwise
from pathlib import Path

import pytest

from tracecad.engine import Design
from tracecad.sim import service
from tracecad.sim.study.engine import Execution, run_study
from tracecad.sim.study.testbench import bench_problem
from tracecad.sim.study_contracts import Study

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")

EXAMPLES = Path(__file__).parents[1] / "examples/studies"
METHODS = ("one_at_a_time", "extremes", "sampling", "search")


def load(name):
    return json.loads((EXAMPLES / f"{name}.json").read_text())


def declared(design):
    [study] = design["simulation_spec"]["studies"]
    return study


def bench_of(design):
    [bench] = design["simulation_spec"]["testbenches"]
    return bench


def explore(design, **methods):
    """Run the declared study with fewer methods than it asks for, so that the test stays short."""
    study = declared(design)
    for method in METHODS:
        study.pop(method, None)
    study.update(methods)
    return run_study(bench_problem(design, study["id"]), Execution(workers=2))


def at(curve, x):
    for (left, low), (right, high) in pairwise(curve):
        if x <= right:
            return low + (high - low) * (x - left) / (right - left)
    raise ValueError(x)


@pytest.mark.parametrize("name", ["hold-up", "undervoltage-cutoff", "input-filter"])
def test_every_example_is_a_valid_design_that_passes_on_its_own(name):
    design = Design.model_validate(load(name)).model_dump(mode="json", exclude_none=True)
    assert Study.model_validate(declared(design)) == Study.model_validate(declared(load(name)))
    bench = bench_of(design)
    for corner in bench["corners"]:
        result = service.run(design, {"bench": bench["id"], "corner": corner["id"]})
        assert result["status"] == "simulated" and not result["coverage"]["missing"]
        assert {check["status"] for check in result["checks"]} == {"pass"}


# Hold-up: the capacitors' charge, the load's power and the diode's leakage decide how far the bus sags

MARKED_F, LOAD_W, INTERRUPTION_S = 4 * 22e-6, 0.1, 0.01


def leakage(ambient):
    """Reverse current of the diode's published SPICE model with the standard temperature law, EG 1.11 eV and XTI 3."""
    kelvin, emission, electron_volt = ambient + 273.15, 2.0865, 11604.52
    return (17.007e-6 * (kelvin / 300.15) ** (3 / emission)
            * math.exp(1.11 * electron_volt / emission * (1 / 300.15 - 1 / kelvin)))


def sagged(start_v, inputs, corner, steps=4000):
    """Integrate dV/dt = -I/C(V) over the interruption with the midpoint rule."""
    capacitor = corner["variations"]["C1"]
    scale = (MARKED_F * (1 + inputs["tolerance"] / 100) * inputs["ageing"]
             * at(capacitor["temperature"], inputs["ambient"]))
    power, reverse = LOAD_W * inputs["load"], leakage(inputs["ambient"])

    def slope(volts):
        ratio = 1 + inputs["bias-loss"] * (at(capacitor["bias"], volts) - 1)
        return -(power / volts + reverse) / (scale * ratio)

    volts, step = start_v, INTERRUPTION_S / steps
    for _ in range(steps):
        volts += step * slope(volts + step / 2 * slope(volts))
    return volts


@pytest.fixture(scope="module")
def hold_up():
    design = load("hold-up")
    bench_of(design)["assertions"].append(
        {"id": "charged", "requirement": "hold-up", "probe": "bus", "metric": "at", "at": 0.00099, "minimum": 6.0})
    return bench_of(design)["corners"][0], explore(design, one_at_a_time={}, extremes={"max_runs": 64})


def test_hold_up_fails_only_when_its_inputs_vary_together(hold_up):
    _, report = hold_up
    bus, pulse = report.finding("bus-holds.minimum"), report.finding("recharge-current.maximum")
    assert not report.problems and report.status == "fail"
    assert bus.nominal_margin > 2 and bus.worst_by_stage["one-at-a-time"].margin > 1 and bus.worst.margin < -1
    assert report.record(bus.worst.case).vector["ambient"] == -40.0
    assert pulse.worst.margin > 10
    for finding in (bus, pulse):
        assert abs(finding.refined.change) < 1e-3 * abs(finding.worst.margin)


def test_every_hold_up_case_follows_the_charge_that_is_left(hold_up):
    corner, report = hold_up
    differences = [record.result.metrics["bus-holds"] - sagged(record.result.metrics["charged"], record.vector, corner)
                   for record in report.records]
    assert len(differences) > 50 and max(map(abs, differences)) < 0.01


# Undervoltage cut-off: the divider equation

def battery_levels(inputs):
    """The battery voltages at which the comparator turns the load off and on, and the lag of its input filter."""
    warm = (inputs["ambient"] - 25) * 1e-6
    top = 160e3 * (1 + inputs["top-tolerance"] / 100) * (1 + inputs["top-drift"] * warm)
    bottom = 10e3 * (1 + inputs["bottom-tolerance"] / 100) * (1 + inputs["bottom-drift"] * warm)
    feedback = 470e3 * (1 + inputs["feedback-tolerance"] / 100)
    conductance, trip = 1 / top + 1 / bottom + 1 / feedback, inputs["reference"] + inputs["offset"]
    return top * (trip * conductance - inputs["logic"] / feedback), top * trip * conductance, 1e-9 / conductance


def cutoff_delays(inputs):
    """The battery moves by 1 V per ms: down from 24 V, and up again after its turn at 17 V."""
    off, on, lag = battery_levels(inputs)
    return {"cut-off": (24 - off) * 1e-3 + lag, "release": (on - 17.001) * 1e-3 + lag}


def test_cutoff_study_finds_the_extremes_of_the_divider_equation():
    report = explore(load("undervoltage-cutoff"), one_at_a_time={}, extremes={"max_runs": 64}, search={"starts": 1})
    assert not report.problems
    for record in report.records:
        expected = cutoff_delays(record.vector)
        assert {name: record.result.metrics[name] for name in expected} == pytest.approx(expected, abs=1e-5)
    bounds = {item["id"]: (item["low"], item["high"]) for item in report.study["parameters"]}
    corners = [cutoff_delays(dict(zip(bounds, corner, strict=True))) for corner in itertools.product(*bounds.values())]
    for objective, name, extreme in (("cut-off.minimum", "cut-off", min), ("cut-off.maximum", "cut-off", max),
                                     ("release.maximum", "release", max)):
        assert report.finding(objective).worst.value == pytest.approx(extreme(corner[name] for corner in corners), abs=1e-5)
    early, late = report.finding("cut-off.minimum"), report.finding("cut-off.maximum")
    assert early.worst_by_stage["one-at-a-time"].margin > 0 > early.worst.margin
    assert late.worst.margin > 0 and report.finding("release.maximum").worst.margin > 0
    # Drift matters only away from 25 °C. Screening sees each input's mean effect and misses that; the search does not.
    assert early.worst_by_stage["extremes"].value > early.worst.value + 2.5e-5


# Input filter: phasors, with the capacitance that the supply voltage leaves

def ripple(inputs, corner, hertz=36e3):
    angular, capacitor = 2 * math.pi * hertz, corner["variations"]["C1"]
    winding = inputs["winding-at-25"] * at([[-40.0, 0.7495], [85.0, 1.2313]], inputs["ambient"])
    bus = inputs["supply"] * 50 / (50 + 0.02 + winding)
    farad = (22e-6 * at(capacitor["bias"], bus) * at(capacitor["temperature"], inputs["ambient"])
             * (1 + inputs["capacitance"] / 100) * inputs["ageing"])
    branch = inputs["esr"] + 1j * angular * capacitor["esl_h"] + 1 / (1j * angular * farad)
    shunt = 1 / (1 / 50 + 1 / branch)
    series = 0.02 + winding + 1j * angular * 4.7e-6 * (1 + inputs["inductance"] / 100)
    return 0.05 * abs(shunt / (shunt + series))


def highest_ripple(bounds, corner):
    """Scan the box with the lowest losses, then halve the steps around the best point."""
    lossless = {"esr": bounds["esr"][0], "winding-at-25": bounds["winding-at-25"][0]}
    free = [name for name in bounds if name not in lossless]
    grid = [[low + (high - low) * share / 8 for share in range(9)] for low, high in (bounds[name] for name in free)]
    best = max(itertools.product(*grid), key=lambda point: ripple({**dict(zip(free, point, strict=True)), **lossless}, corner))
    point, share = {**dict(zip(free, best, strict=True)), **lossless}, 1 / 8
    while share > 1e-6:
        moves = [{**point, name: min(max(point[name] + sign * share * (high - low), low), high)}
                 for name, (low, high) in bounds.items() for sign in (-1, 1)]
        better = max(moves, key=lambda move: ripple(move, corner))
        if ripple(better, corner) > ripple(point, corner):
            point = better
        else:
            share /= 2
    return ripple(point, corner)


def test_filter_study_finds_the_resonance_between_the_bounds():
    design = load("input-filter")
    corner = bench_of(design)["corners"][0]
    report = explore(design, extremes={"max_runs": 128}, search={"max_runs": 200})
    assert not report.problems
    for record in report.records:
        assert record.result.metrics["ripple-not-amplified"] == pytest.approx(ripple(record.vector, corner), rel=1e-6)
    bounds = {item["id"]: (item["low"], item["high"]) for item in report.study["parameters"]}
    finding = report.finding("ripple-not-amplified.maximum")
    assert report.combination.kind == "vertices" and finding.worst_by_stage["extremes"].margin > 0 > finding.worst.margin
    # With the 300 runs that the example declares, the search comes within 0.1 %.
    assert 0.98 < finding.worst.value / highest_ripple(bounds, corner) < 1 + 1e-6
    assert finding.interior and report.finding("switching-noise.maximum").worst.margin > 0
