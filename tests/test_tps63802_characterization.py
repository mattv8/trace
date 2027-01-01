"""Cross-check the averaged TPS63802 example against independent calculations."""

import json
import shutil
from copy import deepcopy
from pathlib import Path

import pytest

from tracecad import engineering
from tracecad.engine import Design
from tracecad.sim import models, qualification, service, tools
from tracecad.sim.backends import ngspice
from tracecad.sim.characterization import tps63802_reference as reference
from tracecad.sim.devices import buck_loop
from tracecad.store import Store

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/converters/tps63802-3v45.json"
NGSPICE = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


@pytest.fixture
def design():
    return json.loads(EXAMPLE.read_text())


def bench(design, name):
    return next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == name)


def run(design, name, corner=None):
    settings = {"bench": name}
    if corner:
        settings["corner"] = corner
    return service.run(design, settings)


def values(report, name):
    return next(trace["values"] for trace in report["traces"] if trace["name"] == name)


def sample(report, name, time):
    index = min(range(len(report["x"])), key=lambda i: abs(report["x"][i] - time))
    return values(report, name)[index]


def passed(report):
    assert report["status"] == "simulated", report
    assert report["checks"]
    assert all(check["status"] == "pass" for check in report["checks"]), report["checks"]


def test_example_schema_and_model_approval_are_distinct_from_board_review(design):
    Design.model_validate(design)
    assert qualification.preflight(design)["blockers"] == []
    digest = design["simulation_spec"]["bindings"]["U1"]["digest"]
    assert not models.inspect_pinned("tps63802", digest=digest)["qualification_eligible"]
    assert not engineering.engineering_review_valid(design)


def test_inspection_reports_board_coverage_separately(design, tmp_path):
    del design["simulation_spec"]["bindings"]["C2"]
    store = Store(tmp_path)
    revision = store.save(design, None)["revision"]
    report = tools.inspect_design(store, design["name"], revision)
    assert any("C2" in message for message in report["qualification"]["blockers"])
    digest = design["simulation_spec"]["bindings"]["U1"]["digest"]
    assert not models.inspect_pinned("tps63802", digest=digest)["qualification_eligible"]


@NGSPICE
@pytest.mark.parametrize(("vin", "peak", "ripple"), [
    (3.0, 1.4276932026, 0.00350696982),
    (3.2, 1.2991543767, 0.00273071817),
    (3.45, 1.7070137034, 0.00416540819),
    (3.6, 1.0438403415, 0.000347997363),
    (4.0, 1.2855574059, 0.00214077916),
    (4.4, 1.4596124533, 0.00326429299),
])
def test_operating_point_matches_independent_model(design, vin, peak, ripple):
    item = bench(design, "steady-sweep")
    item["corners"] = [{"id": "sweep", "sources": {"vin": vin}}]
    report = run(design, "steady-sweep", "sweep")
    passed(report)
    out, current_in, current_out = (values(report, name)[0] for name in ("out", "input", "output"))
    analytical = reference.operating_point(vin, 3.45, 1)
    cycle = reference.switching_cycle(vin, 3.45, 1)
    assert out == pytest.approx(3.45, abs=0.005)
    assert current_in == pytest.approx(analytical.input_a, rel=0.02)
    assert 0 < out * current_out < vin * current_in
    assert cycle.peak_a == pytest.approx(peak, rel=1e-6, abs=0)
    assert cycle.total_ripple_v == pytest.approx(ripple, rel=1e-6, abs=0)
    assert vin > reference.dropout_boundary(3.45, 1).min_vin_v


@NGSPICE
@pytest.mark.parametrize("corner", ["vin-3v0", "vin-3v45", "vin-4v4", "vin-3v45-fpwm"])
def test_load_step_passes_and_recovers(design, corner):
    report = run(design, "load-step", corner)
    passed(report)
    out = values(report, "out")
    assert min(out) > 3.30
    assert max(out) < 3.60
    assert out[-1] == pytest.approx(3.45, abs=0.005)


@NGSPICE
def test_enable_and_mode_toggles(design):
    passed(run(design, "en-mode-toggle"))


@NGSPICE
def test_forced_pwm_backfeed_reverses_power_but_pfm_does_not(design):
    item = bench(design, "en-mode-toggle")
    item["sources"][1] = {"id": "enable", "kind": "dc", "net": "EN", "value": 3.6}
    item["sources"].append({"id": "backfeed", "kind": "dc", "net": "BACK", "value": 4.5})
    item["loads"] = []
    design["components"].append({
        "ref": "R5", "value": "2", "footprint": "Resistor_SMD:R_0603_1608Metric",
        "x": 40, "y": 20, "pins": {"1": "BACK", "2": "OUT"},
    })
    design["simulation_spec"]["bindings"]["R5"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    report = run(design, "en-mode-toggle")
    assert report["status"] == "simulated", report
    assert abs(sample(report, "output", 0.001)) < 0.01
    assert sample(report, "input", 0.004) < -0.1
    assert sample(report, "output", 0.004) < -0.1
    assert abs(sample(report, "output", 0.006)) < 0.01


@NGSPICE
def test_dropout_inside_operating_limits_and_uvlo_outside_them(design):
    report = run(design, "dropout-ramp")
    passed(report)
    item = bench(design, "dropout-ramp")
    (start_t, start_v), (end_t, end_v) = item["sources"][0]["points"][:2]
    def time_at(voltage):
        return start_t + (voltage - start_v) * (end_t - start_t) / (end_v - start_v)

    boundary = reference.dropout_boundary(3.45, 1.8).min_vin_v
    assert 1.7 < boundary < 1.8
    assert sample(report, "out", time_at(boundary + 0.1)) > 3.4
    assert sample(report, "out", time_at(boundary - 0.1)) < 3.3
    item["sources"][0]["points"] = [[0, 3.45], [0.007, 1.1], [0.008, 1.1]]
    refused = run(design, "dropout-ramp")
    assert refused["status"] == "unavailable"
    assert "OPERATING_LIMITS" in str(refused)
    design["simulation_spec"]["bindings"]["U1"]["operating_limits"]["vin-gnd"] = [-0.01, 5.5]
    outside = run(design, "dropout-ramp")
    assert outside["status"] == "simulated", outside
    (start_t, start_v), (end_t, end_v) = item["sources"][0]["points"][:2]
    assert sample(outside, "input", time_at(1.27)) > 0.5
    assert abs(values(outside, "input")[-1]) < 1e-6
    assert values(outside, "out")[-1] < 0.2
    assert values(outside, "pg")[-1] < 0.05


@NGSPICE
@pytest.mark.parametrize("corner", ["vin-3v0", "vin-3v45", "vin-4v4"])
def test_loop_margins(design, corner):
    passed(run(design, "loop-response", corner))
    margins = buck_loop.measure(design, {"bench": "loop-response", "corner": corner}, "inject").margins()
    assert 15_000 <= margins.crossover_hz <= 120_000
    assert margins.phase_deg >= 45
    assert margins.gain_db is None or margins.gain_db >= 10


@NGSPICE
@pytest.mark.parametrize(("corner", "target"), [("ref-low", 0.495 * 6.9), ("ref-high", 0.505 * 6.9)])
def test_reference_corners(design, corner, target):
    report = run(design, "steady-sweep", corner)
    passed(report)
    assert values(report, "out")[0] == pytest.approx(target, abs=0.002)


@NGSPICE
def test_power_stage_parameter_corner(design):
    item = bench(design, "steady-sweep")
    nominal = {corner: run(design, "steady-sweep", corner) for corner in ("vin-3v0", "vin-4v4")}
    for corner in item["corners"]:
        if corner["id"] in nominal:
            corner["parameters"] = {"U1": {
                "buck_high_resistance": 0.094, "buck_low_resistance": 0.060,
                "boost_high_resistance": 0.086, "boost_low_resistance": 0.036,
            }}
    for corner, base in nominal.items():
        changed = run(design, "steady-sweep", corner)
        passed(base)
        passed(changed)
        assert values(changed, "input")[0] > values(base, "input")[0] * 1.005

    item = bench(design, "dropout-ramp")
    nominal = run(design, "dropout-ramp")
    item["corners"] = [{"id": "limited", "parameters": {"U1": {"boost_peak": 4.0}}}]
    limited = run(design, "dropout-ramp", "limited")
    passed(nominal)
    assert limited["status"] == "simulated", limited
    assert values(limited, "out")[-1] < values(nominal, "out")[-1] - 0.1


@NGSPICE
@pytest.mark.parametrize("inductance", ["0.37u", "0.57u"])
def test_inductor_tolerance_loop_margin(design, inductance):
    next(component for component in design["components"] if component["ref"] == "L1")["value"] = inductance
    margins = buck_loop.measure(design, {"bench": "loop-response", "corner": "vin-3v45"}, "inject").margins()
    assert margins.phase_deg >= 45


@NGSPICE
def test_solver_methods_and_shuffled_components_agree(design):
    baseline = run(design, "load-step", "vin-3v45")
    passed(baseline)
    expected = {check["name"]: check["value"] for check in baseline["checks"]}
    for method in ("trap", "gear"):
        for reltol in (None, 1e-5):
            changed = deepcopy(design)
            solver = {"method": method}
            if reltol is not None:
                solver["reltol"] = reltol
            bench(changed, "load-step")["solver"] = solver
            compiled_bench, _, compiled = service._compile(changed, {"bench": "load-step", "corner": "vin-3v45"})
            lines = compiled["deck"].splitlines()
            indices = [index for index, line in enumerate(lines) if index and line and line[0].lower() in "bclrsvi"]
            elements = [lines[index] for index in indices][::-1]
            for index, element in zip(indices, elements, strict=True):
                lines[index] = element
            shuffled = "\n".join(lines) + "\n"
            assert shuffled != compiled["deck"]
            wave = ngspice.run({**compiled, "deck": shuffled}, compiled_bench)
            out = values(wave, "out")
            assert min(out) == pytest.approx(expected["minimum"], abs=0.005)
            assert max(out) == pytest.approx(expected["maximum"], abs=0.005)
            assert out[-1] == pytest.approx(expected["settled"], abs=0.001)


@NGSPICE
def test_feedforward_capacitor_and_miswire(design):
    design["components"].append({
        "ref": "C3", "value": "22p", "footprint": "Capacitor_SMD:C_0603_1608Metric",
        "x": 32, "y": 22, "pins": {"1": "SENSE", "2": "FB"},
    })
    design["simulation_spec"]["bindings"]["C3"] = {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}}
    passed(run(design, "load-step", "vin-3v45"))
    design["components"][-1]["pins"]["1"] = "VIN"
    assert run(design, "load-step", "vin-3v45")["status"] == "unavailable"


@NGSPICE
def test_dead_enable_and_removed_step_are_detected(design):
    for name in ("steady-sweep", "load-step"):
        item = bench(design, name)
        next(source for source in item["sources"] if source["id"] == "enable")["value"] = 0
        report = run(design, name, "vin-3v45")
        assert report["status"] == "simulated", report
        assert any(check["status"] != "pass" for check in report["checks"])
    item = bench(design, "load-step")
    item["sources"][1]["value"] = 3.6
    item["loads"][0]["current"] = {"kind": "dc", "value": 0.1, "knee_v": 1}
    report = run(design, "load-step", "vin-3v45")
    assert report["status"] == "simulated", report
    assert any(check["name"] == "step" and check["status"] != "pass" for check in report["checks"])


@NGSPICE
@pytest.mark.parametrize("event", ["load-step", "en-mode-toggle", "dropout-ramp"])
def test_spoiled_event_fails_declared_checks(design, event):
    item = bench(design, event)
    if event == "load-step":
        item["loads"][0]["current"] = {"kind": "dc", "value": 1, "knee_v": 1}
    elif event == "en-mode-toggle":
        item["sources"][2] = {"id": "mode", "kind": "dc", "net": "MODE", "value": 0}
    else:
        item["sources"][1] = {"id": "enable", "kind": "pwl", "net": "EN", "value": 3.6,
                              "points": [[0, 3.6], [0.001, 3.6], [0.00101, 0], [0.008, 0]]}
    report = run(design, event, "vin-3v45" if event == "load-step" else None)
    assert report["status"] == "simulated", report
    assert any(check["status"] != "pass" for check in report["checks"])


@NGSPICE
@pytest.mark.parametrize(("name", "corner"), [
    ("en-mode-toggle", None),
    ("dropout-ramp", None),
    ("loop-response", "vin-3v45"),
])
def test_other_benches_cannot_pass_with_enable_off(design, name, corner):
    item = bench(design, name)
    index = next(i for i, source in enumerate(item["sources"]) if source["id"] == "enable")
    item["sources"][index] = {"id": "enable", "kind": "dc", "net": "EN", "value": 0}
    report = run(design, name, corner)
    assert report["status"] != "simulated" or any(check["status"] != "pass" for check in report["checks"])
