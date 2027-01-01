"""Acceptance checks for the hosted TPS63802 model."""

import json
import shutil
from pathlib import Path

import pytest
from lab_submit import submit

from tracecad.engine import Design
from tracecad.sim import models, service, tools
from tracecad.sim.backends import ngspice
from tracecad.sim.devices import buck_loop
from tracecad.store import Store

MODEL = "tps63802"
PIN_MAP = dict(zip(
    ("en", "mode", "agnd", "fb", "pg", "vout", "l2", "gnd", "l1", "vin"),
    map(str, range(1, 11)),
    strict=True,
))
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "tps63802.json"


def test_hosted_discovery_and_exact_pinout():
    manifest = tools.model_inspect(MODEL, hosted=True)
    assert manifest["version"] == "2"
    assert manifest["effects"] == ["op", "tran", "ac"]
    assert manifest["characterization"]["facts"]
    assert manifest["characterization"]["assumptions"]
    assert manifest in tools.model_search("TPS63802DLAR", hosted=True)
    assert manifest in tools.model_search("tps63", hosted=True)
    assert manifest["manufacturer"] == "Texas Instruments"
    assert manifest["mpn"] == "TPS63802DLAR"
    assert manifest["footprint"] == "Project:ti-dla0010a"
    assert manifest["pin_map"] == PIN_MAP
    assert not manifest["qualification_eligible"]


def test_binding_rejects_duplicate_pad_and_missing_terminal():
    component = {
        "ref": "U1", "mpn": "TPS63802DLAR", "footprint": "Project:ti-dla0010a",
        "pins": {str(i): f"N{i}" for i in range(1, 11)},
    }
    binding = {"model": MODEL, "manufacturer": "Texas Instruments", "pin_map": PIN_MAP}
    models.resolve(component, binding)
    for pin_map in ({**PIN_MAP, "vin": "9"}, {k: v for k, v in PIN_MAP.items() if k != "fb"}):
        with pytest.raises(ValueError):
            models.resolve(component, {**binding, "pin_map": pin_map})
    for changed in ({"footprint": "Project:wrong"}, {"mpn": "TPS63802OTHER"}):
        with pytest.raises(ValueError):
            models.resolve({**component, **changed}, binding)
    with pytest.raises(ValueError, match="manufacturer"):
        models.resolve(component, {**binding, "manufacturer": "Other"})
    with pytest.raises(ValueError, match="unsupported model parameters"):
        models.resolve(component, {**binding, "digest": "b565f466d9575b25018eefb0a9eb079b2d5e7fa6268fc1b3a4276191a46f1f58",
                                   "parameters": {"reference": 0.5}})


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("vin", [3.0, 3.45, 3.6, 4.4])
def test_v2_no_load_operating_point(vin):
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["analysis"] = "op"
    bench.pop("duration_s")
    bench.pop("step_s")
    bench["sources"][0]["value"] = vin
    bench["loads"] = []
    wave = service.solve(design, {"bench": "load-step"}).wave
    traces = {trace["name"]: trace["values"][0] for trace in wave["traces"]}
    assert 3.449 < traces["out"] < 3.451
    assert traces["pg"] > 3.3
    assert traces["input"] > 0
    assert abs(traces["output"]) < 0.0001


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("vin", [3.0, 3.45, 3.6, 4.4])
def test_v2_no_load_transient(vin):
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"][0]["value"] = vin
    bench["loads"] = []
    times, traces = solve(design)
    assert 3.449 < sample(times, traces, "out", 0.009) < 3.451
    assert sample(times, traces, "pg", 0.009) > 3.3


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("vin", [3.0, 3.45, 4.4])
def test_v2_operating_point_regulates_and_conserves_power(vin):
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["analysis"] = "op"
    bench.pop("duration_s")
    bench.pop("step_s")
    bench["sources"][0]["value"] = vin
    bench["loads"][0]["current"] = {"kind": "dc", "value": 1, "knee_v": 1}
    wave = service.solve(design, {"bench": "load-step"}).wave
    traces = {trace["name"]: trace["values"][0] for trace in wave["traces"]}
    assert traces["out"] == pytest.approx(3.45, abs=0.001)
    assert traces["pg"] > 3.3
    assert 0 < traces["out"] * traces["output"] < vin * traces["input"]


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("vin", [3.0, 3.45, 4.4])
@pytest.mark.parametrize("current", [0.1, 1.0])
def test_v2_feedback_loop_stability(vin, current):
    design = json.loads(EXAMPLE.read_text())
    spec = design["simulation_spec"]
    bench = spec["testbenches"][0]
    bench["analysis"] = "ac"
    bench.pop("duration_s")
    bench.pop("step_s")
    bench["sweep"] = {"start": 10, "stop": 1e7, "points": 400}
    bench["sources"][0]["value"] = vin
    bench["sources"].append({"id": "inject", "net": "TOP", "return_net": "OUT", "kind": "dc",
                             "value": 0, "resistance_ohm": 1e-3, "ac": 1})
    bench["loads"][0]["current"] = {"kind": "dc", "value": current, "knee_v": 1}
    next(part for part in design["components"] if part["ref"] == "R1")["pins"]["1"] = "TOP"
    design["components"].append({"ref": "R4", "value": "10", "footprint": "Resistor_SMD:R_0603_1608Metric",
                                 "x": 40, "y": 20, "pins": {"1": "OUT", "2": "TOP"}})
    spec["bindings"]["R4"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    margins = buck_loop.measure(design, {"bench": "load-step"}, "inject").margins()
    assert margins.crossover_hz > 5_000
    assert margins.phase_deg >= 45
    assert margins.gain_db is None or margins.gain_db >= 10


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("reference", [0.495, 0.505])
def test_v2_reference_and_power_stage_corners(reference):
    design = json.loads(EXAMPLE.read_text())
    spec = design["simulation_spec"]
    spec["bindings"]["U1"]["parameters"] = {
        "reference": reference, "buck_high_resistance": 0.075, "boost_peak": 4.0,
    }
    bench = spec["testbenches"][0]
    bench.update(analysis="op")
    bench.pop("duration_s")
    bench.pop("step_s")
    bench["loads"][0]["current"] = {"kind": "dc", "value": 1, "knee_v": 1}
    wave = service.solve(design, {"bench": "load-step"}).wave
    traces = {trace["name"]: trace["values"][0] for trace in wave["traces"]}
    assert traces["out"] == pytest.approx(reference * 6.9, abs=0.005)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("limits", [
    {"vin-gnd": [0, 3]}, {"vout-gnd": [0, 3]},
    {"input": [0, 0.001]}, {"output": [0, 0.001]}, {"temperature_c": [30, 40]},
])
def test_v2_operating_limits_are_enforced(limits):
    design = json.loads(EXAMPLE.read_text())
    spec = design["simulation_spec"]
    spec["bindings"]["U1"]["operating_limits"] = limits
    bench = spec["testbenches"][0]
    bench["analysis"] = "op"
    bench.pop("duration_s")
    bench.pop("step_s")
    bench["loads"][0]["current"] = {"kind": "dc", "value": 1, "knee_v": 1}
    report = service.run(design, {"bench": "load-step"})
    assert report["status"] == "unavailable"
    assert "OPERATING_LIMITS" in str(report)


def test_example_uses_real_inductor_and_feedback_divider():
    design = json.loads(EXAMPLE.read_text())
    Design.model_validate(design)
    parts = {part["ref"]: part for part in design["components"]}
    bindings = design["simulation_spec"]["bindings"]
    assert set(parts["L1"]["pins"].values()) == {"SW1", "SW2"}
    assert bindings["L1"]["parameters"]["value"] == 0.47e-6
    assert set(parts["R1"]["pins"].values()) == {"OUT", "FB"}
    assert set(parts["R2"]["pins"].values()) == {"FB", "GND"}
    assert 0.5 * (1 + bindings["R1"]["parameters"]["value"] / bindings["R2"]["parameters"]["value"]) == 3.45


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("vin", [3.0, 3.2, 3.45, 3.8, 4.4])
@pytest.mark.parametrize("mode", [0, 3.6])
def test_load_step_regulates_across_crossover(vin, mode):
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    for source in bench["sources"]:
        if source["id"] == "vin":
            source["value"] = vin
        elif source["id"] == "mode":
            source["value"] = mode
    wave = service.solve(design, {"bench": "load-step"}).wave
    traces = {trace["name"]: trace["values"] for trace in wave["traces"]}
    assert wave["x"][-1] >= 0.00999
    # Broad exploratory sanity bounds, not a datasheet accuracy or ripple specification.
    for start, stop, current in ((0.003, 0.0039, 0.1), (0.006, 0.0099, 1.0)):
        indices = [i for i, time in enumerate(wave["x"]) if start <= time <= stop]
        assert indices
        for i in indices:
            out, pg = traces["out"][i], traces["pg"][i]
            input_current, output_current = traces["input"][i], traces["output"][i]
            assert 3.35 < out < 3.55
            assert out - 0.05 < pg <= out
            assert output_current == pytest.approx(current, abs=0.01)
            assert input_current > 0
            output_power = output_current * out
            assert output_power < input_current * vin < output_power * 1.2
    transition = [traces["out"][i] for i, time in enumerate(wave["x"]) if 0.004 <= time <= 0.005]
    assert transition and 3.25 < min(transition) <= max(transition) < 3.55


def solve(design):
    wave = service.solve(design, {"bench": "load-step"}).wave
    return wave["x"], {trace["name"]: trace["values"] for trace in wave["traces"]}


def sample(times, traces, name, time):
    return traces[name][min(range(len(times)), key=lambda i: abs(times[i] - time))]


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_v2_uvlo_hysteresis():
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["duration_s"] = 0.012
    bench["sources"][0].update(kind="pwl", points=[
        [0, 3.6], [0.002, 3.6], [0.0021, 1.45], [0.004, 1.45],
        [0.0041, 1.1], [0.006, 1.1], [0.0061, 1.55], [0.008, 1.55],
        [0.0081, 2.0], [0.012, 2.0],
    ])
    bench["loads"][0]["current"] = {"kind": "dc", "value": 0.1, "knee_v": 1}
    times, traces = solve(design)
    assert sample(times, traces, "pg", 0.0035) > 3.3
    assert sample(times, traces, "pg", 0.0055) < 0.01
    assert sample(times, traces, "pg", 0.0075) < 0.01
    assert sample(times, traces, "pg", 0.0115) > 3.3
    turnoff = [value for time, value in zip(times, traces["output"], strict=True) if 0.004 <= time <= 0.0043]
    assert turnoff and max(turnoff) < 0.2


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_v2_cold_start_has_delay_and_soft_start():
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["initial_v"] = {"OUT": 0, "VIN": 3.6}
    bench["sources"][0]["resistance_ohm"] = 0.001
    times, traces = solve(design)
    assert sample(times, traces, "out", 0.0002) < 0.1
    assert 0.1 < sample(times, traces, "out", 0.00045) < 3.4
    assert sample(times, traces, "out", 0.0015) > 3.4


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_v2_soft_start_is_independent_of_short_delay():
    design = json.loads(EXAMPLE.read_text())
    spec = design["simulation_spec"]
    spec["bindings"]["U1"]["parameters"] = {"enable_delay": 1e-6, "soft_start": 0.01}
    bench = spec["testbenches"][0]
    bench["duration_s"] = 0.015
    bench["initial_v"] = {"OUT": 0, "VIN": 3.6}
    bench["sources"][0]["resistance_ohm"] = 0.001
    bench["loads"][0]["current"] = {"kind": "dc", "value": 0.1, "knee_v": 1}
    times, traces = solve(design)
    assert sample(times, traces, "out", 0.001) < 1
    assert sample(times, traces, "out", 0.012) > 3.4


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_v2_long_enable_delay_precedes_short_soft_start():
    design = json.loads(EXAMPLE.read_text())
    spec = design["simulation_spec"]
    spec["bindings"]["U1"]["parameters"] = {"enable_delay": 0.01, "soft_start": 1e-5}
    bench = spec["testbenches"][0]
    bench["duration_s"] = 0.012
    bench["initial_v"] = {"OUT": 0, "VIN": 3.6}
    bench["sources"][0]["resistance_ohm"] = 0.001
    bench["loads"][0]["current"] = {"kind": "dc", "value": 0.1, "knee_v": 1}
    times, traces = solve(design)
    assert sample(times, traces, "out", 0.00999) < 0.01
    assert sample(times, traces, "out", 0.0105) > 3.3


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("reltol", [None, 1e-5])
def test_v2_brief_disable_restarts_full_enable_delay(method, reltol):
    design = json.loads(EXAMPLE.read_text())
    spec = design["simulation_spec"]
    spec["bindings"]["U1"]["parameters"] = {"enable_delay": 0.01, "soft_start": 1e-5}
    bench = spec["testbenches"][0]
    bench["duration_s"] = 0.012
    bench["solver"] = {"method": method}
    if reltol is not None:
        bench["solver"]["reltol"] = reltol
    bench["sources"][1].update(kind="pwl", points=[
        [0, 3.6], [0.001, 3.6], [0.00100002, 0], [0.001005, 0],
        [0.00100502, 3.6], [0.012, 3.6],
    ])
    bench["loads"][0]["current"] = {"kind": "dc", "value": 1, "knee_v": 1}
    times, traces = solve(design)
    assert sample(times, traces, "out", 0.0009) > 3.3
    assert sample(times, traces, "out", 0.002) < 0.05
    assert sample(times, traces, "out", 0.011) < 0.05
    assert abs(sample(times, traces, "output", 0.011)) < 0.001
    assert sample(times, traces, "out", 0.0115) > 3.3


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("reltol", [None, 1e-5])
def test_v2_shuffled_spice_element_order(method, reltol):
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["duration_s"] = 0.006
    bench["sources"][0]["value"] = 3.45
    bench["solver"] = {"method": method}
    if reltol is not None:
        bench["solver"]["reltol"] = reltol
    normalized, _, compiled = service._compile(design, {})
    lines = compiled["deck"].splitlines()
    positions = [i for i, line in enumerate(lines) if i and line and line[0].lower() in "bcrsv"]
    reordered = list(reversed([lines[i] for i in positions]))
    for index, line in zip(positions, reordered, strict=True):
        lines[index] = line
    shuffled = {**compiled, "deck": "\n".join(lines)}
    before, after = (ngspice.run(deck, normalized) for deck in (compiled, shuffled))
    before_out = next(trace["values"] for trace in before["traces"] if trace["name"] == "out")
    after_out = next(trace["values"] for trace in after["traces"] if trace["name"] == "out")
    assert max(before_out) == pytest.approx(max(after_out), abs=0.005)
    assert before_out[-1] == pytest.approx(after_out[-1], abs=0.001)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_enable_shutdown_and_restart_drops_and_restores_pg():
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"][1].update(kind="pwl", points=[
        [0, 3.6], [0.004, 3.6], [0.00401, 0], [0.006, 0], [0.00601, 3.6], [0.01, 3.6],
    ])
    times, traces = solve(design)
    for time in (0.003, 0.009):
        assert 3.35 < sample(times, traces, "out", time) < 3.55
        assert sample(times, traces, "pg", time) > 3.3
    assert sample(times, traces, "out", 0.0055) < 0.1
    assert sample(times, traces, "pg", 0.0055) < 0.01
    assert abs(sample(times, traces, "input", 0.0055)) < 0.001
    assert abs(sample(times, traces, "output", 0.0055)) < 0.001


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_overload_drops_output_and_power_good():
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["loads"][0]["current"]["points"] = [[0, 0.1], [0.004, 0.1], [0.0041, 8], [0.01, 8]]
    times, traces = solve(design)
    assert sample(times, traces, "pg", 0.003) > 3.3
    assert sample(times, traces, "out", 0.009) < 1
    assert sample(times, traces, "pg", 0.009) < 0.01
    assert 0 < sample(times, traces, "output", 0.009) < 5


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_mode_change_with_backfeed_permits_reverse_power():
    design = json.loads(EXAMPLE.read_text())
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"][2].update(kind="pwl", points=[
        [0, 0], [0.006, 0], [0.00601, 3.6], [0.0091, 3.6], [0.009101, 0],
    ])
    bench["sources"].append({"id": "backfeed", "kind": "dc", "net": "BACK", "value": 4.5})
    bench["loads"] = []
    design["components"].append({
        "ref": "R4", "value": "2", "footprint": "Resistor_SMD:R_0603_1608Metric",
        "x": 40, "y": 20, "pins": {"1": "BACK", "2": "OUT"},
    })
    design["simulation_spec"]["bindings"]["R4"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    times, traces = solve(design)
    assert sample(times, traces, "out", 0.005) > 4.4
    assert abs(sample(times, traces, "output", 0.005)) < 0.01
    assert 3.35 < sample(times, traces, "out", 0.009) < 3.6
    input_current = sample(times, traces, "input", 0.009)
    output_current = sample(times, traces, "output", 0.009)
    output_voltage = sample(times, traces, "out", 0.009)
    assert input_current < -0.1 and output_current < -0.1
    assert 0 < -input_current * 3.6 < -output_current * output_voltage
    assert abs(sample(times, traces, "input", 0.0092)) < 0.001
    assert sample(times, traces, "out", 0.0099) > 4.4


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_hosted_saved_fixture_compiles_and_submits(tmp_path):
    design = json.loads(EXAMPLE.read_text())
    spec = design.pop("simulation_spec")
    store = Store(tmp_path)
    revision = store.save(design, None)["revision"]
    revision = tools.testbench_apply(store, design["name"], revision, spec, hosted=True)["revision"]
    inspected = tools.inspect_design(store, design["name"], revision, hosted=True)
    assert inspected["revision"] == revision
    manifest = tools.model_inspect(store=store, name=design["name"], revision=revision, ref="U1", hosted=True)
    assert manifest["id"] == MODEL and manifest["binding"]["pinned"]
    settings = {"bench": "load-step"}
    compiled = tools.compile_design(store, design["name"], revision, settings, hosted=True)
    assert compiled["status"] == "compiled", compiled
    result = submit(store, design["name"], revision, settings, hosted=True)
    assert result["status"] == "simulated", result
    assert result["compiled_sha256"] == compiled["compiled_sha256"]
    stored = tools.read_result(store, design["name"], result["id"], revision, hosted=True)
    assert stored["waveform_sha256"] == result["waveform_sha256"]
