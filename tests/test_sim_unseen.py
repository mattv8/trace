"""End-to-end checks against hand-derived circuit approximations."""

import copy
import math
import shutil

import pytest

from tracecad.sim.service import run

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def circuit(parts, sources, output="OUT", analysis="op", sweep=None):
    components, bindings = [], {}
    for ref, kind, pins, parameters in parts:
        components.append({"ref": ref, "value": "1k", "pins": {
            str(i): net for i, (_, net) in enumerate(pins, 1)
        }})
        bindings[ref] = {
            "model": kind, "pin_map": {terminal: str(i) for i, (terminal, _) in enumerate(pins, 1)},
            "parameters": parameters,
        }
    bench = {
        "id": "measurement", "analysis": analysis, "sources": sources,
        "probes": [{"id": "out", "kind": "voltage", "net": output}],
    }
    if sweep:
        bench["sweep"] = sweep
    return {
        "components": components,
        "simulation_spec": {
            "version": 1, "ground": "GND", "bindings": bindings,
            "testbenches": [bench], "requirements": {},
        },
    }


def resistor(ref, positive, negative, value):
    return (ref, "resistor", [("p", positive), ("n", negative)], {"value": value})


def source(name, net, value, ac=0):
    return {"id": name, "net": net, "kind": "dc", "value": value, "ac": ac}


def npn_circuit():
    return circuit([
        resistor("R1", "VCC", "OUT", 1000),
        ("Q1", "npn", [("c", "OUT"), ("b", "BASE"), ("e", "GND")], {"is": 1e-14, "bf": 100}),
    ], [source("supply", "VCC", 5), source("bias", "BASE", 0.65)])


def pmos_circuit():
    return circuit([
        resistor("R1", "OUT", "GND", 1000),
        ("Q1", "pmos", [("d", "OUT"), ("g", "GND"), ("s", "VCC")], {"vto": -1, "kp": 0.001}),
    ], [source("supply", "VCC", 5)])


def amplifier_circuit():
    return circuit([
        resistor("R1", "FB", "GND", 1000), resistor("R2", "OUT", "FB", 2000),
        ("U1", "opamp", [("plus", "IN"), ("minus", "FB"), ("vp", "VCC"),
                         ("vn", "GND"), ("out", "OUT")], {"gain": 100000}),
    ], [source("supply", "VCC", 10), source("input", "IN", 1)])


def regulator_circuit():
    return circuit([
        ("U1", "regulator", [("in", "VIN"), ("gnd", "GND"), ("out", "OUT")],
         {"voltage": 3.3, "dropout": 0.3}),
        resistor("R1", "OUT", "GND", 1000),
    ], [source("input", "VIN", 5)])


def filter_circuit():
    return circuit([
        resistor("R1", "IN", "MID", 1000), resistor("R2", "MID", "SENSE", 1000),
        ("C1", "capacitor", [("p", "MID"), ("n", "OUT")], {"value": 1e-6}),
        ("C2", "capacitor", [("p", "SENSE"), ("n", "GND")], {"value": 1e-6}),
        ("U1", "opamp", [("plus", "SENSE"), ("minus", "OUT"), ("vp", "VCC"),
                         ("vn", "GND"), ("out", "OUT")], {"gain": 100000}),
    ], [source("supply", "VCC", 10), source("input", "IN", 2.5, ac=1)],
        analysis="ac", sweep={"start": 10, "stop": 1000, "points": 100})


@pytest.mark.parametrize(("builder", "expected", "tolerance"), [
    (npn_circuit, 5 - 1000 * 1e-14 * (math.exp(0.65 / 0.0258649) - 1), 0.08),
    (pmos_circuit, math.sqrt(15), 0.03),
    (amplifier_circuit, 100000 / (1 + 100000 / 3), 0.01),
    (regulator_circuit, 3.3, 0.001),
])
def test_active_operating_points_against_independent_oracles(builder, expected, tolerance):
    result = run(builder(), {"bench": "measurement"})
    assert result["status"] == "simulated", result
    assert result["traces"][0]["values"][-1] == pytest.approx(expected, abs=tolerance)


def test_sallen_key_ac_transfer_against_closed_form():
    result = run(filter_circuit(), {"bench": "measurement"})
    assert result["status"] == "simulated", result
    gain = 100000 / 100001
    for frequency, actual in zip(result["x"], result["traces"][0]["values"], strict=True):
        s = 1j * 2 * math.pi * frequency * 0.001
        expected = abs(gain / (1 + (3 - gain) * s + s * s))
        assert actual == pytest.approx(expected, rel=0.02, abs=1e-5)


def renamed(data):
    data = copy.deepcopy(data)
    net_names = {net: "N" + str(i) for i, net in enumerate(sorted({
        net for component in data["components"] for net in component["pins"].values() if net != "GND"
    }, reverse=True), 1)}
    for component in data["components"]:
        component["pins"] = {pad: net_names.get(net, net) for pad, net in component["pins"].items()}
    bench = data["simulation_spec"]["testbenches"][0]
    for item in bench["sources"] + bench["probes"]:
        item["net"] = net_names.get(item["net"], item["net"])
    data["components"].reverse()
    return data


@pytest.mark.parametrize("builder", [npn_circuit, pmos_circuit, amplifier_circuit, regulator_circuit, filter_circuit])
def test_consistent_net_rename_and_component_reorder_preserve_results(builder):
    data = builder()
    original = run(data, {"bench": "measurement"})
    changed = run(renamed(data), {"bench": "measurement"})
    assert original["status"] == changed["status"] == "simulated", (original, changed)
    assert changed["x"] == pytest.approx(original["x"])
    assert changed["traces"][0]["values"] == pytest.approx(original["traces"][0]["values"], rel=1e-6, abs=1e-8)


def test_declared_failing_requirement_is_reported():
    data = regulator_circuit()
    data["simulation_spec"]["requirements"] = {"output": "Output must exceed four volts"}
    data["simulation_spec"]["testbenches"][0]["assertions"] = [
        {"id": "too-high", "requirement": "output", "probe": "out", "metric": "last", "minimum": 4.0}
    ]
    result = run(data, {"bench": "measurement"})
    assert result["status"] == "simulated", result
    assert result["checks"][0]["status"] == "fail"


@pytest.mark.parametrize(("voltage", "expected"), [(2.5, 2.2), (5.0, 3.3)])
def test_regulator_dropout_and_nominal_corners(voltage, expected):
    data = regulator_circuit()
    data["simulation_spec"]["testbenches"][0]["corners"] = [
        {"id": "input", "sources": {"input": voltage}}
    ]
    result = run(data, {"bench": "measurement", "corner": "input"})
    assert result["status"] == "simulated", result
    assert result["traces"][0]["values"][-1] == pytest.approx(expected, abs=0.001)
