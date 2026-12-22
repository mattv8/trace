import pytest
from pydantic import ValidationError

from tracecad.sim.compiler.stimuli import emit
from tracecad.sim.contracts import Assertion, Bench, Corner, Probe, SimulationSpec


def test_variation_combines_nominal_and_temperature_without_mutating_manifest():
    from tracecad.sim.variations import apply_variations

    manifest = {"parameters": {"value": 100.0, "other": 2}}
    corner = Corner(id="hot", temperature_c=125, variations={"R1": {
        "tolerance_pct": -5, "derating": 0.8, "tempco_ppm": 100,
        "esr_ohm": 0.1, "saturation_a": 2,
    }})
    result = apply_variations("R1", manifest, corner)
    assert result["parameters"]["value"] == pytest.approx(100 * 0.95 * 0.8 * 1.01)
    assert result["esr_ohm"] == 0.1
    assert result["saturation_a"] == 2
    assert manifest == {"parameters": {"value": 100.0, "other": 2}}


def test_corner_resistance_lowers_voltage_source_and_checks_ids():
    bench = {"analysis": "op", "sources": [{"id": "s", "kind": "dc", "net": "V", "value": 5}]}
    lines, _, _ = emit(bench, {"source_resistance_ohm": {"s": 3}}, {"V": "1"})
    assert lines == ["v1 src1 0 DC 5", "rsrc1 src1 1 3"]
    with pytest.raises(ValueError):
        emit(bench, {"source_resistance_ohm": {"missing": 3}}, {"V": "1"})
    bench["sources"][0]["resistance_ohm"] = 9
    lines, _, _ = emit(bench, {"source_resistance_ohm": {"s": 2}}, {"V": "1"})
    assert lines[-1] == "rsrc1 src1 1 2"
    bench["sources"][0]["kind"] = "current"
    with pytest.raises(ValueError):
        emit(bench, {"source_resistance_ohm": {"s": 2}}, {"V": "1"})


def test_variations_reject_nonphysical_effective_value():
    from tracecad.sim.variations import apply_variations

    corner = Corner(id="cold", temperature_c=-200, variations={"R1": {"tempco_ppm": 10000}})
    with pytest.raises(ValueError):
        apply_variations("R1", {"parameters": {"value": 10}}, corner)
    with pytest.raises(ValidationError):
        Corner(id="c", variations={"R1": {"tolerance_pct": -100}})


def test_contracts_accept_new_fields_and_reject_invalid_links():
    corner = Corner(id="c", source_resistance_ohm={"s": 2}, faults={"R1": "led_open"},
                    variations={"R1": {"tolerance_pct": -10, "derating": 0.5}})
    probe = Probe(id="p", kind="device_current", ref="R1", observable="led")
    assert probe.ref == "R1"
    Bench(id="b", analysis="op", sources=[{"id": "s", "net": "n", "kind": "dc", "value": 1}],
          probes=[probe], corners=[corner])
    with pytest.raises(ValidationError):
        SimulationSpec(version=1, ground="g", testbenches=[{"id": "b", "analysis": "op",
                       "corners": [{"id": "c", "variations": {"missing": {}}}]}])
    with pytest.raises(ValidationError):
        Corner(id="c", variations={"R1": {"derating": 1.1}})
    with pytest.raises(ValidationError):
        Probe(id="p", kind="device_current", ref="R1")


def test_new_metric_contract():
    assertion = Assertion(id="a", requirement="r", probe="p", metric="below_while_enabled",
                          threshold=3, reference="en", reference_threshold=2)
    assert assertion.reference_threshold == 2
