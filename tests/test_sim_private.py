"""Private model integration; isolated solver execution is explicitly opt-in."""

import json
import os
from types import SimpleNamespace

import pytest

from tracecad.sim import models, service

PRIVATE_SPICE = ".model secretfixture D (is=2.345e-14 n=1.37)"


@pytest.fixture
def private_circuit(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_MODEL_DIR", str(tmp_path))
    manifest = models.import_model({
        "mpn": "synthetic-diode", "manufacturer": "Fixture", "footprint": "Test:D",
        "source": "local fixture", "license": "local-use", "version": "1",
        "spice": PRIVATE_SPICE,
    })
    design = {
        "components": [
            {"ref": "R1", "value": "1k", "footprint": "Test:R", "pins": {"1": "VCC", "2": "OUT"}},
            {"ref": "D1", "value": "diode", "mpn": "synthetic-diode", "footprint": "Test:D",
             "pins": {"1": "OUT", "2": "GND"}},
        ],
        "simulation_spec": {
            "version": 1, "ground": "GND",
            "bindings": {
                "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
                "D1": {"model": manifest["id"], "digest": manifest["digest"], "pin_map": {"a": "1", "k": "2"}},
            },
            "requirements": {"bias": "Diode forward bias"},
            "testbenches": [{
                "id": "bias", "analysis": "op",
                "sources": [{"id": "supply", "net": "VCC", "kind": "dc", "value": 5}],
                "probes": [{"id": "output", "kind": "voltage", "net": "OUT"}],
                "assertions": [{"id": "forward", "requirement": "bias", "probe": "output",
                                "metric": "last", "minimum": 0.2, "maximum": 1.8}],
            }],
        },
    }
    return design, manifest


def assert_private_definition_absent(*reports):
    text = json.dumps(reports).lower()
    assert PRIVATE_SPICE.lower() not in text
    assert "secretfixture" not in text
    assert ".model" not in text
    assert ".subckt" not in text
    assert "2.345e-14" not in text


def test_instance_name_cannot_alias_a_subcircuit_terminal(private_circuit):
    design, _ = private_circuit
    model = models.import_model({
        "mpn": "synthetic-diode", "manufacturer": "Fixture", "footprint": "Test:D",
        "source": "fixture", "license": "local-use", "version": "1",
        "spice": ".subckt demo tracepart k\nR1 tracepart part0 1000\nR2 part0 k 1000\n.ends demo",
    })
    design["simulation_spec"]["bindings"]["D1"] = {
        "model": model["id"], "pin_map": {"tracepart": "1", "k": "2"},
    }
    _, _, compiled = service._compile(design, {})
    assert "R1 tracepart part0 1000" in compiled["deck"]
    assert ".subckt part0 tracepart k" in compiled["deck"]


def test_private_model_without_isolated_runner_is_unavailable(private_circuit, monkeypatch):
    design, manifest = private_circuit
    monkeypatch.delenv("TRACE_NGSPICE_IMAGE", raising=False)
    info = service.inspect_design(design)
    compiled = service.compile_report(design, {"bench": "bias"})
    result = service.run(design, {"bench": "bias"})
    assert compiled["status"] == "compiled"
    assert result["status"] == "unavailable"
    assert result["engine"] == "none"
    assert not result["traces"]
    assert any("isolated solver" in item["message"].lower() for item in result["diagnostics"])
    assert_private_definition_absent(manifest, models.inspect(manifest["id"]), models.search("synthetic"),
                                     info, compiled, result)


@pytest.mark.parametrize("mismatch", ["digest", "mpn", "footprint"])
def test_private_model_mismatch_blocks_execution(private_circuit, monkeypatch, mismatch):
    design, manifest = private_circuit
    monkeypatch.delenv("TRACE_NGSPICE_IMAGE", raising=False)
    if mismatch == "digest":
        design["simulation_spec"]["bindings"]["D1"]["digest"] = "0" * 64
    else:
        design["components"][1][mismatch] = "wrong"
    info = service.inspect_design(design)
    result = service.run(design, {"bench": "bias"})
    assert result["status"] == "unavailable"
    assert result["engine"] == "none"
    assert "D1" in info["coverage"]["missing"]
    assert any(item["code"] == "INVALID_BINDING" for item in info["diagnostics"])
    assert_private_definition_absent(manifest, info, result)


def test_private_model_runs_only_in_opted_in_isolated_image(private_circuit, tmp_path):
    if not os.environ.get("TRACE_NGSPICE_IMAGE"):
        pytest.skip("set TRACE_NGSPICE_IMAGE to a local Docker image ID to opt in")
    design, manifest = private_circuit
    result = service.run(design, {"bench": "bias"})
    assert result["status"] == "simulated", result
    assert result["engine"] == "ngspice"
    assert 0.2 < result["traces"][0]["values"][-1] < 1.8
    assert result["checks"][0]["status"] == "pass"
    assert "D1" in result["coverage"]["unverified"]
    assert_private_definition_absent(manifest, service.inspect_design(design),
                                     service.compile_report(design, {"bench": "bias"}), result)
    folder = tmp_path / "run"
    folder.mkdir()
    allowance = SimpleNamespace(directory=folder, memory_bytes=1 << 30, tick=lambda reached, can_pause: True)
    assert service.run(design, {"bench": "bias"}, allowance) == result
