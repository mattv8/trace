"""Acceptance checks for the hosted TPS63802 model."""

import json
import shutil
from pathlib import Path

import pytest
from lab_submit import submit

from tracecad.engine import Design
from tracecad.sim import models, service, tools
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
