"""Public service tests for digital, mixed-signal and recorded firmware circuits."""

import shutil
from copy import deepcopy

import pytest
from pydantic import ValidationError

from tracecad.sim import service
from tracecad.sim.digital_contracts import Gate

NGSPICE = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def gate(ref="U1", kind="dff"):
    return {"ref": ref, "kind": kind, "delay_s": 0.1, "vil": 0.3, "vih": 0.7,
            "resistance_ohm": 1000.0}


def digital_design():
    events = [
        ("RESET", 0, "1"), ("CLK", 0, "0"), ("DATA", 0, "1"),
        ("RESET", 0.5, "0"), ("CLK", 1, "1"), ("CLK", 1.5, "0"),
        ("DATA", 2, "X"), ("CLK", 2.5, "1"), ("CLK", 3, "0"),
        ("DATA", 3.5, "0"), ("CLK", 4, "1"),
    ]
    return {
        "components": [{"ref": "U1", "pins": {"5": "GND", "9": "DATA", "3": "CLK",
                                                       "7": "RESET", "2": "Q"}}],
        "simulation_spec": {
            "version": 1, "ground": "GND",
            "bindings": {"U1": {"model": "digital", "pin_map": {
                "vn": "5", "d": "9", "clk": "3", "reset": "7", "out": "2"}}},
            "requirements": {"q": "The output is known"},
            "testbenches": [{
                "id": "logic", "analysis": "digital", "duration_s": 5.0,
                "digital": {"gates": [gate()], "events": [
                    {"net": net, "time_s": time, "level": level} for net, time, level in events]},
                "probes": [{"id": "q", "kind": "logic", "net": "Q"}],
                "assertions": [{"id": "check", "requirement": "q", "probe": "q",
                                "metric": "last", "minimum": 0.0}],
                "corners": [{"id": "nominal"}, {"id": "hot", "temperature_c": 80.0}],
            }],
        },
    }


def test_digital_run_refuses_extracted_copper_it_cannot_apply():
    design = digital_design()
    design["components"].append({"ref": "J1", "pins": {"1": "Q", "2": "GND"}})
    design["simulation_spec"]["bindings"]["J1"] = {"model": "port", "pin_map": {"q": "1", "gnd": "2"}}
    share = {"low": 0.9, "high": 1.1}
    design["simulation_spec"]["interconnect"] = [{
        "id": "q", "net": "Q", "return_net": "GND", "anchor": "a",
        "terminals": [{"node": "a", "ref": "U1", "pad": "2", "returns_at": {"ref": "U1", "pad": "5"}},
                      {"node": "b", "ref": "J1", "pad": "1", "returns_at": {"ref": "J1", "pad": "2"}}],
        "branches": [{"id": "ab", "start": "a", "end": "b", "resistance_ohm": 0.1}],
        "couplings": [], "shunts": [],
        "provenance": {"board_sha256": "0" * 64, "stack_sha256": "0" * 64, "method": "test", "temperature_c": 25.0,
                       "resistance": share, "inductance": share, "capacitance": share,
                       "lowest_hz": 0.0, "highest_hz": 1e6, "assumptions": []},
    }]
    result = service.run(design, {"bench": "logic", "corner": "nominal"})
    assert result["status"] == "unavailable"
    assert result["diagnostics"][-1]["code"] == "DIGITAL_ONLY"


def test_dff_public_run_resets_captures_unknown_and_recovers_in_corner():
    result = service.run(digital_design(), {"bench": "logic", "corner": "nominal"})
    assert result["status"] == "simulated", result
    assert result["engine"] == "digital"
    assert result["events"][0]["message"]
    assert result["events"][0]["time_ms"] == 0
    assert result["settings"] == {"bench": "logic", "corner": "nominal"}
    values = result["traces"][0]["values"]
    for time, expected in [(0.1, 0), (1.1, 1), (2.6, -1), (4.1, 0)]:
        index = min(range(len(result["x"])), key=lambda i: abs(result["x"][i] - time))
        assert result["x"][index] == pytest.approx(time)
        assert values[index] == expected
    assert result["checks"][0]["status"] == "unknown"
    assert len(result["waveform_sha256"]) == 64


def test_logic_without_thermal_model_cannot_claim_hot_corner():
    result = service.run(digital_design(), {"bench": "logic", "corner": "hot"})
    assert result["status"] == "unavailable"
    assert not result["checks"]


def test_logic_preflight_rejects_gate_with_missing_role():
    design = digital_design()
    mapping = design["simulation_spec"]["bindings"]["U1"]["pin_map"]
    mapping["a"] = mapping.pop("clk")
    assert service.compile_report(design, {})["status"] == "unavailable"


def test_digital_missing_pin_and_unknown_corner_are_blocked():
    design = digital_design()
    design["simulation_spec"]["bindings"]["U1"]["pin_map"]["clk"] = "missing"
    result = service.run(design, {"bench": "logic"})
    assert result["status"] == "unavailable"
    assert not result["traces"]
    result = service.run(digital_design(), {"bench": "logic", "corner": "missing"})
    assert result["status"] == "unavailable"
    assert any(d["code"] == "UNKNOWN_CORNER" for d in result["diagnostics"])


def test_digital_fault_corner_is_not_silently_ignored():
    design = digital_design()
    design["simulation_spec"]["testbenches"][0]["corners"].append(
        {"id": "fault", "faults": {"U1": "open"}}
    )
    result = service.run(design, {"bench": "logic", "corner": "fault"})
    assert result["status"] == "unavailable"
    assert not result["traces"]


def mixed_design(**threshold_fields):
    return {
        "components": [{"ref": "U1", "pins": {"8": "VP", "4": "GND", "1": "FB", "6": "FB"}}],
        "simulation_spec": {
            "version": 1, "ground": "GND",
            "bindings": {"U1": {"model": "digital", "pin_map": {
                "vp": "8", "vn": "4", "a": "1", "out": "6"}}},
            "testbenches": [{
                "id": "feedback", "analysis": "tran", "duration_s": 0.01, "step_s": 0.0001,
                "sources": [{"id": "supply", "net": "VP", "kind": "dc", "value": 1.0}],
                "digital": {"gates": [{
                    **gate(kind="not"), "delay_s": 0.0001, **threshold_fields
                }], "events": []},
                "probes": [{"id": "feedback", "kind": "voltage", "net": "FB"}],
                "corners": [{"id": "nominal"}, {"id": "low", "sources": {"supply": 0.8}}],
            }],
        },
    }


@NGSPICE
@pytest.mark.parametrize(("corner", "expected"), [("nominal", 0.5), ("low", 0.4)])
def test_mixed_inverter_feedback_through_public_service(corner, expected):
    result = service.run(
        mixed_design(threshold_mode="rail_fraction"), {"bench": "feedback", "corner": corner}
    )
    assert result["status"] == "simulated", result
    assert result["traces"][0]["values"][-1] == pytest.approx(expected, abs=0.005)
    assert any("mixed" in note.lower() for note in result["limitations"])


@NGSPICE
def test_mixed_inverter_defaults_to_volts_at_low_supply():
    result = service.run(mixed_design(), {"bench": "feedback", "corner": "low"})
    assert result["status"] == "simulated", result
    assert result["traces"][0]["values"][-1] == pytest.approx(0.4666667, abs=1e-6)


@NGSPICE
def test_mixed_rail_fraction_at_zero_supply():
    design = mixed_design(threshold_mode="rail_fraction")
    design["simulation_spec"]["testbenches"][0]["sources"][0]["value"] = 0.0
    result = service.run(design, {"bench": "feedback", "corner": "nominal"})
    assert result["status"] == "simulated", result
    assert result["traces"][0]["values"][-1] == pytest.approx(0.0)


def test_rail_fraction_accepts_endpoints():
    Gate.model_validate({**gate(), "threshold_mode": "rail_fraction", "vil": 0.0, "vih": 1.0})


@pytest.mark.parametrize(("vil", "vih"), [(-0.1, 0.7), (0.3, 1.1), (0.7, 0.7)])
def test_rail_fraction_rejects_invalid_thresholds(vil, vih):
    with pytest.raises(ValidationError, match="digital thresholds|rail_fraction thresholds"):
        Gate.model_validate({**gate(), "threshold_mode": "rail_fraction", "vil": vil, "vih": vih})


def test_mixed_unsupported_dff_and_missing_rail_are_blocked():
    design = mixed_design()
    design["simulation_spec"]["testbenches"][0]["digital"]["gates"][0]["kind"] = "dff"
    assert service.run(design, {"bench": "feedback"})["status"] == "unavailable"
    design = mixed_design()
    del design["simulation_spec"]["bindings"]["U1"]["pin_map"]["vp"]
    assert service.run(design, {"bench": "feedback"})["status"] == "unavailable"


def firmware_design():
    return {
        "components": [{"ref": "S1", "pins": {"8": "VIN", "3": "OUT", "5": "ENABLE", "2": "GND"}}],
        "simulation_spec": {
            "version": 1, "ground": "GND",
            "bindings": {"S1": {"model": "switch", "pin_map": {
                "p": "8", "n": "3", "cp": "5", "cn": "2"}}},
            "firmware": {"target": "esp32", "image_sha256": "a" * 64,
                         "pins": {"GPIO4": "ENABLE"}, "voltage_v": 3.3,
                         "events": [{"pin": "GPIO4", "time_s": 0.0, "level": 0},
                                    {"pin": "GPIO4", "time_s": 0.005, "level": 1}]},
            "testbenches": [{
                "id": "startup", "analysis": "tran", "duration_s": 0.01, "step_s": 0.0001,
                "sources": [{"id": "supply", "net": "VIN", "kind": "dc", "value": 5.0}],
                "loads": [{"net": "OUT", "resistance_ohm": 1000.0}],
                "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}],
                "corners": [{"id": "normal"}, {"id": "low", "sources": {"supply": 2.0}}],
            }],
        },
    }


@NGSPICE
@pytest.mark.parametrize(("corner", "supply"), [("normal", 5.0), ("low", 2.0)])
def test_firmware_replay_enables_switch(corner, supply):
    design = firmware_design()
    original = deepcopy(design)
    result = service.run(design, {"bench": "startup", "corner": corner})
    assert result["status"] == "simulated", result
    values = result["traces"][0]["values"]
    assert values[0] == pytest.approx(0, abs=0.01)
    assert values[-1] == pytest.approx(supply, abs=0.02)
    assert any("replay" in note.lower() for note in result["limitations"])
    assert design == original


def test_firmware_missing_initial_state_is_blocked():
    design = firmware_design()
    design["simulation_spec"]["firmware"]["events"].pop(0)
    result = service.run(design, {"bench": "startup"})
    assert result["status"] == "unavailable"
    assert not result["traces"]
