import copy
import hashlib
import json

import pytest

from tracecad import fabrication, qualification
from tracecad.circuits import registry
from tracecad.circuits.led import LED
from tracecad.cli import example
from tracecad.jobs import Jobs
from tracecad.lab_models import CircuitModel, ExportPolicy


@pytest.fixture
def fake_policy(monkeypatch):
    calls = []

    def blockers(design):
        calls.append(("blockers", design))
        return ["fake blocker"]

    def design_reasons(design, profile):
        calls.append(("design", design, profile))
        return ["fake design reason"]

    def run_reasons(runs):
        calls.append(("runs", runs))
        return ["fake run reason"]

    def run(*args):
        pytest.fail("simulation must not run")

    fake = CircuitModel(
        id="fake", label="Fake", example="led-circuit", settings=LED.settings,
        fields=(), part=LED.part, run=run, qualification=({},),
        export=ExportPolicy(blockers, design_reasons, run_reasons),
    )
    monkeypatch.setattr(registry, "CIRCUIT_MODELS", (fake, *registry.CIRCUIT_MODELS))
    return calls


def test_qualification_uses_blockers(fake_policy):
    design = example("led-circuit")
    report = qualification.simulate(design, "revision")
    assert report["blockers"] == ["fake blocker"]
    assert report["passed"] is False
    assert fake_policy == [("blockers", design)]


def test_export_uses_design_and_run_reasons(tmp_path, fake_policy):
    design = example("led-circuit")
    runs = []
    report = {"revision": "revision", "design_sha256": qualification.design_digest(design),
              "profile": "fake", "passed": True, "blockers": [], "runs": runs}
    (tmp_path / "simulation.json").write_text(json.dumps(report))
    reasons = fabrication._simulation_reasons(tmp_path, design, "revision")
    assert reasons.index("fake design reason") < reasons.index("fake run reason")
    assert ("design", design, "fake") in fake_policy
    assert ("runs", runs) in fake_policy


def test_model_without_export_has_no_policy_reasons(tmp_path):
    design = example("led-circuit")
    report = {"revision": "revision", "design_sha256": qualification.design_digest(design),
              "profile": "led", "passed": True, "blockers": [], "runs": []}
    (tmp_path / "simulation.json").write_text(json.dumps(report))
    reasons = fabrication._simulation_reasons(tmp_path, design, "revision")
    assert not any("policy" in reason or "fake" in reason for reason in reasons)


def test_model_gate_rechecks_only_policy_models(tmp_path, fake_policy, monkeypatch):
    jobs = Jobs(None)
    design = example("led-circuit")
    with pytest.raises(FileNotFoundError):
        jobs._verify_model_gate(tmp_path, design, "revision", {})
    monkeypatch.setattr(registry, "CIRCUIT_MODELS", tuple(
        model for model in registry.CIRCUIT_MODELS if model.id != "fake"
    ))
    jobs._verify_model_gate(tmp_path, design, "revision", {})


def test_model_gate_rechecks_policy_named_by_report(tmp_path, fake_policy):
    files = tmp_path / "files"
    files.mkdir()
    (files / "simulation.json").write_text(json.dumps({"profile": "fake"}))
    with pytest.raises(FileNotFoundError):
        Jobs(None)._verify_model_gate(tmp_path, {"components": []}, "revision", {})


def test_model_gate_consults_policy_named_only_by_report(tmp_path, fake_policy):
    files = tmp_path / "files"
    files.mkdir()
    report = files / "simulation.json"
    report.write_text(json.dumps({"profile": "fake", "runs": []}))
    gate = {"simulation_sha256": hashlib.sha256(report.read_bytes()).hexdigest()}
    with pytest.raises(FileNotFoundError):
        Jobs(None)._verify_model_gate(tmp_path, {"components": []}, "revision", gate)
    assert ("runs", []) in fake_policy


def test_garage_export_policy_directly():
    from tracecad.circuits.garage import policy

    design = example("garage-controller")
    moved = copy.deepcopy(design)
    next(part for part in moved["components"] if part["ref"] == "C28")["x"] += 0.1
    assert policy.EXPORT.blockers(design) == []
    assert policy.EXPORT.blockers(moved) == [
        "Garage layout differs from the board used for copper resistance extraction."
    ]
    assert policy.EXPORT.design_reasons(design, "garage") == []
    assert policy.EXPORT.design_reasons(design, "led") == [
        "simulation: profile does not match the garage circuit"
    ]
    assert policy.EXPORT.design_reasons(moved, "led") == [
        "simulation: profile does not match the garage circuit",
        "simulation: garage layout does not match extracted copper",
    ]
    for runs in (None, []):
        assert policy.EXPORT.run_reasons(runs) == [
            "simulation: garage run inventory does not match current policy"
        ]
