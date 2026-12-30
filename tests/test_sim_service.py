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
        summary = result["probe_summaries"][0]
        assert summary["name"] == "out"
        assert summary["min"] == summary["max"] == summary["last"]
        assert summary["peak_to_peak"] == 0.0


def test_probe_summaries_cover_transient_digital_and_invalid_traces():
    from tracecad.sim.evaluation import summarize_probes

    wave = {"axis": "s", "engine": "ngspice", "x": [0, 1, 3],
            "traces": [{"name": "unasserted", "unit": "V", "values": [0, 4, 2]},
                       {"name": "bad", "unit": "V", "values": [0, float("nan"), 2]},
                       {"name": "short", "unit": "V", "values": [1]}]}
    summary, = summarize_probes({"solver": {"record_from_s": 0.5}}, wave)
    assert summary == {"name": "unasserted", "unit": "V", "min": 0.0, "min_at": 0.0,
                       "max": 4.0, "max_at": 1.0, "peak_abs": 4.0, "peak_to_peak": 4.0,
                       "last": 2.0, "window": [0.0, 3.0], "recorded_from_s": 0.5,
                       "mean": pytest.approx(8 / 3), "rms": pytest.approx(8 ** 0.5)}
    digital, = summarize_probes({}, {**wave, "engine": "digital", "traces": wave["traces"][:1]})
    assert "mean" not in digital and "rms" not in digital
    assert summarize_probes({}, {**wave, "x": []}) == []


def test_probe_summaries_support_operating_point_and_sweeps():
    from tracecad.sim.evaluation import summarize_probes

    wave = {"axis": "V", "x": [0], "traces": [{"name": "v", "unit": "V", "values": [-2]}]}
    assert summarize_probes({}, wave) == [{"name": "v", "unit": "V", "min": -2.0, "max": -2.0,
                                          "peak_abs": 2.0, "peak_to_peak": 0.0, "last": -2.0}]
    swept = {**wave, "x": [0, 1], "traces": [{"name": "v", "unit": "V", "values": [-2, 3]}]}
    summary, = summarize_probes({}, swept)
    assert summary["window"] == [0.0, 1.0]
    assert "mean" not in summary and "rms" not in summary


def test_digital_run_reports_probe_summaries():
    from test_sim_allowance import ring_design

    from tracecad.sim.service import run

    report = run(ring_design(100), {})
    assert report["status"] == "simulated"
    assert {item["name"] for item in report["probe_summaries"]} == {"a", "enable"}
    assert all("mean" not in item and "rms" not in item for item in report["probe_summaries"])
