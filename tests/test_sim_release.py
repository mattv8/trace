"""Synthetic operator approval exercises qualification, not fabrication approval."""

import copy
import json
import shutil

import pytest

from tracecad import engineering, pcbway
from tracecad.cli import example
from tracecad.engine import Design
from tracecad.qualification import design_digest
from tracecad.sim import models, qualification, service

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


@pytest.fixture
def approved_amplifier(tmp_path, monkeypatch):
    design = example("amplifier")
    spec = design["simulation_spec"]
    for bench in spec["testbenches"]:
        bench["corners"] = [corner for corner in bench.get("corners", []) if corner["id"] != "saturation"]
        for assertion in bench["assertions"]:
            assertion["effect"] = bench["analysis"]
    for binding in spec["bindings"].values():
        binding["digest"] = models.inspect(binding["model"])["digest"]
    design["evidence"] = [{
        "id": "engineering-review", "category": "decision", "status": "resolved",
        "text": "Synthetic test review, not physical validation.",
        "source": "Test-only operator approval",
    }]
    design = Design.model_validate(design).model_dump(mode="json", exclude_none=True)
    spec = design["simulation_spec"]
    compiled = []
    versions = set()
    for bench in spec["testbenches"]:
        for corner in bench["corners"] or [{"id": "nominal"}]:
            settings = {"bench": bench["id"], "corner": corner["id"]} if bench["corners"] else {"bench": bench["id"]}
            compile_report = service.compile_report(design, settings)
            assert compile_report["status"] == "compiled", compile_report
            compiled.append(compile_report["compiled_sha256"])
            result = service.run(design, settings)
            assert result["status"] == "simulated", result
            versions.add(result["version"])
    assert len(versions) == 1
    bindings = spec["bindings"]
    approval = {
        "design_sha256": design_digest(design), "reviewer": "Synthetic reviewer",
        "source": "Test-only local approval; not evidence of engineering review",
        "models": {ref: binding["digest"] for ref, binding in bindings.items()},
        "effects": {ref: models.inspect(binding["model"])["effects"] for ref, binding in bindings.items()},
        "boundary_refs": [ref for ref, binding in bindings.items() if binding["model"] == "port"],
        "compiled_sha256": compiled, "solver_version": versions.pop(),
    }
    policy = tmp_path / "operator-policy.json"
    policy.write_text(json.dumps([approval]))
    policy.chmod(0o600)
    monkeypatch.setenv("TRACE_SIM_APPROVALS", str(policy))
    return design, policy


def test_real_qualification_fresh_release_linkage_and_revocation(approved_amplifier, tmp_path):
    design, policy = approved_amplifier
    revision = "synthetic-revision"
    report = qualification.qualify(design, revision)
    assert report["passed"], report["blockers"]
    assert len(report["runs"]) == 2
    assert all(run["engine"] == "ngspice" and run["passed"] for run in report["runs"])
    (tmp_path / pcbway.SIMULATION).write_text(json.dumps(report))
    assert pcbway._simulation_reasons(tmp_path, design, revision, report) == []
    assert "fresh qualification report required" in " ".join(
        pcbway._simulation_reasons(tmp_path, design, revision, None)
    )
    changed = copy.deepcopy(design)
    next(part for part in changed["components"] if part["ref"] == "R2")["value"] = "3k"
    assert "design digest" in " ".join(pcbway._simulation_reasons(tmp_path, changed, revision, report))
    policy.write_text("[]")
    assert "no single operator approval" in " ".join(
        pcbway._simulation_reasons(tmp_path, design, revision, report)
    )


def test_approved_general_design_has_no_missing_validation_profile(approved_amplifier):
    design, _ = approved_amplifier
    assert qualification.approved(design)
    assert not any(finding["code"] == "no_validation_profile" for finding in engineering.validate(design))
