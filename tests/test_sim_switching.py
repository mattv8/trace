"""End-to-end characterization of idealized switching circuits, not physical validation."""

import math
import shutil

import pytest

from tracecad.sim import service

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def part(ref, value, pins, kind, terminals, parameters=None):
    component = {"ref": ref, "value": value, "footprint": "Test:Fixture", "pins": pins}
    binding = {"model": kind, "pin_map": terminals}
    if parameters:
        binding["parameters"] = parameters
    return component, binding


def design(parts, bench):
    return {
        "components": [component for component, _ in parts],
        "simulation_spec": {
            "version": 1,
            "ground": "GND",
            "bindings": {component["ref"]: binding for component, binding in parts},
            "requirements": {},
            "testbenches": [bench],
        },
    }


def run(circuit, corner="nominal"):
    result = service.run(circuit, {"bench": circuit["simulation_spec"]["testbenches"][0]["id"], "corner": corner})
    assert result["status"] == "simulated", result
    assert result["engine"] == "ngspice"
    return result


def sample(result, name, time):
    trace = next(trace for trace in result["traces"] if trace["name"] == name)
    times = result["x"]
    index = min(range(len(times)), key=lambda i: abs(times[i] - time))
    assert abs(times[index] - time) < 0.0001
    return trace["values"][index]


def pulse(net, delay, width, period):
    return {"id": "drive", "net": net, "kind": "pulse", "value": 5, "low": 0,
            "delay_s": delay, "rise_s": 1e-6, "fall_s": 1e-6, "width_s": width, "period_s": period}


def voltage(net):
    return {"id": "out", "kind": "voltage", "net": net}


def test_flyback_diode_clamps_inductive_switch_release():
    parts = [
        part("R1", "100", {"1": "VCC", "2": "COIL"}, "resistor", {"p": "1", "n": "2"}),
        part("L1", "10mH", {"1": "COIL", "2": "DRAIN"}, "inductor", {"p": "1", "n": "2"}),
        part("D1", "diode", {"1": "DRAIN", "2": "VCC"}, "diode", {"a": "1", "k": "2"}),
        part("R2", "100k", {"1": "DRAIN", "2": "GND"}, "resistor", {"p": "1", "n": "2"}),
        part("S1", "switch", {"1": "DRAIN", "2": "GND", "3": "CTRL", "4": "GND"},
             "switch", {"p": "1", "n": "2", "cp": "3", "cn": "4"},
             {"ron": 0.1, "roff": 1e9, "vt": 2.5, "vh": 0}),
    ]
    bench = {"id": "flyback", "analysis": "tran", "duration_s": 0.01, "step_s": 1e-5,
             "sources": [{"id": "supply", "net": "VCC", "kind": "dc", "value": 5},
                         pulse("CTRL", 0.001, 0.004, 0.02)],
             "probes": [voltage("DRAIN")],
             "corners": [{"id": "nominal"}, {"id": "diode_open", "faults": {"D1": "open"}}]}
    circuit = design(parts, bench)
    normal = run(circuit)
    assert sample(normal, "out", 0.003) < 0.05
    release = [v for t, v in zip(normal["x"], normal["traces"][0]["values"]) if 0.005 <= t <= 0.0052]
    assert 5.1 < max(release) < 6.5
    fault = run(circuit, "diode_open")
    release_fault = [v for t, v in zip(fault["x"], fault["traces"][0]["values"]) if 0.005 <= t <= 0.0052]
    assert max(release_fault) > 8


def test_comparator_positive_feedback_has_hysteresis():
    parts = [
        part("R1", "10k", {"1": "REF", "2": "PLUS"}, "resistor", {"p": "1", "n": "2"}),
        part("R2", "100k", {"1": "OUT", "2": "PLUS"}, "resistor", {"p": "1", "n": "2"}),
        part("U1", "comparator", {"1": "PLUS", "2": "IN", "3": "VCC", "4": "GND", "5": "OUT"},
             "comparator", {"plus": "1", "minus": "2", "vp": "3", "vn": "4", "out": "5"}),
    ]
    bench = {"id": "schmitt", "analysis": "tran", "duration_s": 0.02, "step_s": 1e-5,
             "sources": [{"id": "vcc", "net": "VCC", "kind": "dc", "value": 5},
                         {"id": "ref", "net": "REF", "kind": "dc", "value": 2.5},
                         {"id": "ramp", "net": "IN", "kind": "pwl", "value": 0,
                          "points": [[0, 0], [0.01, 4], [0.02, 0]]}],
             "probes": [voltage("OUT")],
             "corners": [{"id": "nominal"}, {"id": "feedback_open", "faults": {"R2": "open"}}]}
    circuit = design(parts, bench)
    normal = run(circuit)
    assert sample(normal, "out", 0.006125) > 4.5
    assert sample(normal, "out", 0.013875) < 0.5
    fault = run(circuit, "feedback_open")
    assert sample(fault, "out", 0.006125) > 4.5
    assert sample(fault, "out", 0.013875) > 4.5


def test_sensor_divider_capacitive_sampling_response():
    parts = [
        part("R1", "10k", {"1": "VIN", "2": "SENSE"}, "resistor", {"p": "1", "n": "2"}),
        part("R2", "10k", {"1": "SENSE", "2": "GND"}, "resistor", {"p": "1", "n": "2"}),
        part("C1", "1uF", {"1": "SENSE", "2": "GND"}, "capacitor", {"p": "1", "n": "2"}),
    ]
    bench = {"id": "sensor", "analysis": "tran", "duration_s": 0.03, "step_s": 2e-5,
             "sources": [pulse("VIN", 0.001, 0.028, 0.05)], "probes": [voltage("SENSE")],
             "corners": [{"id": "nominal"}, {"id": "capacitor_open", "faults": {"C1": "open"}}]}
    circuit = design(parts, bench)
    normal = run(circuit)
    expected = 2.5 * (1 - math.exp(-1))
    assert sample(normal, "out", 0.006) == pytest.approx(expected, abs=0.05)
    assert 2.43 < sample(normal, "out", 0.021) < 2.50
    fault = run(circuit, "capacitor_open")
    assert 2.49 < sample(fault, "out", 0.006) < 2.51


def test_open_drain_bus_pullup_and_open_pullup_fault():
    parts = [
        part("R1", "4.7k", {"1": "VCC", "2": "BUS"}, "resistor", {"p": "1", "n": "2"}),
        part("S1", "switch", {"1": "BUS", "2": "GND", "3": "CTRL", "4": "GND"},
             "switch", {"p": "1", "n": "2", "cp": "3", "cn": "4"},
             {"ron": 1, "roff": 1e9, "vt": 2.5, "vh": 0}),
    ]
    bench = {"id": "bus", "analysis": "tran", "duration_s": 0.01, "step_s": 1e-5,
             "sources": [{"id": "vcc", "net": "VCC", "kind": "dc", "value": 5},
                         pulse("CTRL", 0.002, 0.004, 0.02)],
             "probes": [voltage("BUS")],
             "corners": [{"id": "nominal"}, {"id": "pullup_open", "faults": {"R1": "open"}}]}
    circuit = design(parts, bench)
    normal = run(circuit)
    assert sample(normal, "out", 0.001) > 4.9
    assert sample(normal, "out", 0.004) < 0.01
    assert sample(normal, "out", 0.008) > 4.9
    fault = run(circuit, "pullup_open")
    assert sample(fault, "out", 0.008) < 0.1
