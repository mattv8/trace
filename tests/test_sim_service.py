import shutil

import pytest
from lab_submit import run_report

from tracecad import lab
from tracecad.cli import example
from tracecad.store import Store


def circuit():
    design = example("led-circuit")
    design["name"] = "photometer"
    design["simulation_spec"] = {"version": 1, "ground": "GND"}
    return design


def test_missing_models_never_fall_back_to_legacy_led(tmp_path):
    store = Store(tmp_path)
    saved = store.save(circuit(), None)
    info = lab.inspect_lab(store, "photometer")
    assert info["profile"] == "general"
    assert info["coverage"]["resolved"] == 0
    assert {d["ref"] for d in info["diagnostics"] if "ref" in d} == {"J1", "D1", "R1"}
    result = run_report(store, "photometer", saved["revision"], {})
    assert result["status"] == "unavailable" and not result["traces"]


def test_compile_reports_resolved_inputs_without_exposing_solver_text():
    import json
    from pathlib import Path

    from tracecad.sim.service import compile_report

    design = json.loads((Path(__file__).parents[1] / "examples/amplifier/design.json").read_text())
    result = compile_report(design, {"bench": "operating-point"})
    assert result["resolved"]["R1"]["parameters"] == {"value": 1000}
    assert result["resolved"]["U1"]["pin_map"]["out"] == "1"
    assert "deck" not in result
    assert result["coverage"]["requirements"]["covered"] == 2
    assert result["coverage"]["runs"] == 3
    assert result["coverage"]["unlocked"]
    design["components"].extend([
        {"ref": "H1", "pins": {}, "assembly": "board-only"},
        {"ref": "TP1", "pins": {"1": "GND"}, "assembly": "board-only"},
    ])
    with_features = compile_report(design, {"bench": "operating-point"})
    assert with_features["status"] == "compiled"
    assert with_features["compiled_sha256"] == result["compiled_sha256"]
    assert with_features["coverage"]["total"] == result["coverage"]["total"]
    design["components"][0]["x"] = 6
    moved = compile_report(design, {"bench": "operating-point"})
    assert moved["compiled_sha256"] == result["compiled_sha256"]
    assert moved["design_sha256"] != result["design_sha256"]


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_unseen_active_design_tracks_corners_and_rejects_unmodeled_effect(tmp_path):
    store = Store(tmp_path)
    design = circuit()
    design["simulation_spec"].update(
        bindings={
            "J1": {"model": "port", "pin_map": {"plus": "1", "minus": "2"}},
            "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
            "D1": {"model": "diode", "pin_map": {"a": "2", "k": "1"}},
        },
        requirements={"signal": "bias", "heat": "junction temperature"},
        assumed_requirements=["signal"],
        testbenches=[{
            "id": "bias", "analysis": "op",
            "sources": [{"id": "supply", "net": "VCC", "kind": "dc", "value": 5}],
            "probes": [{"id": "out", "net": "LED_A", "kind": "voltage"}],
            "corners": [{"id": "normal"}, {"id": "off", "sources": {"supply": 0}}],
            "assertions": [
                {"id": "vf", "requirement": "signal", "probe": "out", "metric": "last",
                 "minimum": 0.2, "maximum": 1.8},
                {"id": "thermal", "requirement": "heat", "probe": "out", "metric": "last",
                 "effect": "self_heating", "maximum": 2},
            ],
        }],
    )
    revision = store.save(design, None)["revision"]
    for corner, expected in [("normal", "pass"), ("off", "fail")]:
        result = run_report(store, "photometer", revision, {"bench": "bias", "corner": corner})
        assert result["status"] == "simulated", result
        assert [c["status"] for c in result["checks"]] == [expected, "unknown"]
        assert result["checks"][0]["requirement_text"] == "bias"
        assert result["checks"][0]["assumed"] is True
        assert result["checks"][1]["requirement_text"] == "junction temperature"
        assert result["coverage"]["unverified"]
        assert len(result["waveform_sha256"]) == 64
