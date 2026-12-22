"""Independent compiler checks for bounded component models."""

from types import SimpleNamespace

import pytest

from tracecad.sim.compiler import _check_islands, _device, _probes
from tracecad.sim.connectivity import Element, resolve_elements


def part(kind, nodes=("1", "0"), **manifest):
    return Element("X1", kind, nodes, {"value": 1e-6}, manifest)


def test_capacitor_esr_is_series():
    lines = _device(part("capacitor", esr_ohm=0.2), 3, None)
    assert lines == ["resr3 1 esr3 0.20000000000000001", "cx3 esr3 0 9.9999999999999995e-07"]


def test_saturation_is_not_silently_ignored():
    with pytest.raises(ValueError, match="SATURATION"):
        _device(part("inductor", saturation_a=1), 0, None)


def test_optocoupler_does_not_bridge_isolated_domains():
    opto = part("aqy212sx", ("1", "0", "2", "3"))
    bench = {"sources": [], "loads": []}
    with pytest.raises(ValueError, match="FLOATING"):
        _check_islands([opto], bench, {"GND": "0", "IN": "1", "OUT": "2", "RETURN": "3"}, {})


@pytest.fixture
def resistor_design():
    return {
        "components": [{"ref": "R1", "value": "1k", "pins": {"1": "A", "2": "GND"}}],
        "simulation_spec": {"ground": "GND", "bindings": {
            "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
        }},
    }


def test_variation_applied_after_resolution(resistor_design):
    element, = resolve_elements(resistor_design, {"id": "c", "variations": {"R1": {"derating": 0.9}}})
    assert element.parameters["value"] == 900


@pytest.mark.parametrize("corner", [
    {"variations": {"missing": {}}},
    {"variations": {"R1": {}}, "parameters": {"R1": {"value": 2}}},
])
def test_rejects_unknown_or_conflicting_variation(resistor_design, corner):
    with pytest.raises(ValueError):
        resolve_elements(resistor_design, corner)


def test_variation_cannot_scale_manual_override_or_digital_port(resistor_design):
    binding = resistor_design["simulation_spec"]["bindings"]["R1"]
    binding["parameters"] = {"value": 100}
    with pytest.raises(ValueError, match="VARIATION_CONFLICT"):
        resolve_elements(resistor_design, {"id": "hot", "variations": {"R1": {"tolerance_pct": 1}}})
    binding.update(model="port", parameters={})
    with pytest.raises(ValueError, match="passive"):
        resolve_elements(resistor_design, {"id": "cold", "variations": {"R1": {"esr_ohm": 1}}})


def test_device_current_uses_allowed_generated_observable(monkeypatch):
    device = SimpleNamespace(CURRENTS=("contact",), FAULTS=("contact_open",),
                             emit=lambda part, index, fault: [f"vcontactz{index} 1 0 0"])
    monkeypatch.setattr("tracecad.sim.compiler.DEVICES", {"aqy212sx": device})
    relay = part("aqy212sx", ("1", "0", "2", "3"))
    bench = {"analysis": "op", "sources": [], "probes": [
        {"kind": "device_current", "ref": "X1", "observable": "contact"}
    ]}
    assert _device(relay, 0, "contact_open") == ["vcontactz0 1 0 0"]
    assert _probes(bench, {}, {}, [relay], {})[1] == ["i(vcontactz0)"]
    bench["probes"][0]["observable"] = "contact) bad"
    with pytest.raises(ValueError, match="PROBE"):
        _probes(bench, {}, {}, [relay], {})
