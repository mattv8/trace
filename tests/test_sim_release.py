"""Synthetic operator approval exercises qualification, not fabrication approval."""

import copy
import json
import shutil

import pytest

from tracecad import engineering, fabrication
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


def test_real_qualification_fresh_release_linkage_without_operator_approval(approved_amplifier, tmp_path):
    design, policy = approved_amplifier
    revision = "synthetic-revision"
    report = qualification.qualify(design, revision)
    assert report["passed"], report["blockers"]
    assert len(report["runs"]) == 2
    assert all(run["engine"] == "ngspice" and run["passed"] for run in report["runs"])
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    assert fabrication._simulation_reasons(tmp_path, design, revision, report) == []
    assert "fresh qualification report required" in " ".join(
        fabrication._simulation_reasons(tmp_path, design, revision, None)
    )
    changed = copy.deepcopy(design)
    next(part for part in changed["components"] if part["ref"] == "R2")["value"] = "3k"
    assert "design digest" in " ".join(fabrication._simulation_reasons(tmp_path, changed, revision, report))
    policy.write_text("[]")
    assert fabrication._simulation_reasons(tmp_path, design, revision, report) == []


@pytest.mark.parametrize("first_article", [False, True])
def test_release_rejects_contradictory_state_and_inventory(approved_amplifier, first_article):
    design, _ = approved_amplifier
    revision = "synthetic-revision"
    qualify = qualification.qualify_first_article if first_article else qualification.qualify
    reasons = qualification.first_article_reasons if first_article else qualification.reasons
    report = qualify(design, revision)
    assert not reasons(report, design, revision)
    for change in ({"qualification_state": "not_run"}, {"inventory": []},
                   {"open": [{"message": "not run"}]}, {"skipped": [{"cause": "missing"}]}):
        assert reasons({**report, **change}, design, revision)


def test_approved_general_design_has_no_missing_validation_profile(approved_amplifier):
    design, _ = approved_amplifier
    assert qualification.approved(design)
    assert not any(finding["code"] == "no_validation_profile" for finding in engineering.validate(design))


def supervised_board(limits):
    """A TPS389001DSER that holds EN low while a 3.3 V rail dips, with everything an approval needs from the design."""
    supervisor = models.inspect("tps389001dser")
    nets = {"sense": "SENSE", "gnd": "GND", "mr": "RAIL", "vdd": "RAIL", "ct": "CT", "reset": "EN"}
    passives = {"R1": ("resistor", "170k", "RAIL", "SENSE"), "R2": ("resistor", "100k", "SENSE", "GND"),
                "R3": ("resistor", "47k", "RAIL", "EN"), "C1": ("capacitor", "4.7nF", "CT", "GND")}
    components = [{"ref": "U7", "value": "supervisor", "mpn": supervisor["mpn"], "footprint": supervisor["footprint"],
                   "pins": {pad: nets[terminal] for terminal, pad in supervisor["pin_map"].items()}}]
    components += [{"ref": ref, "value": value, "footprint": "Resistor_SMD:R_0603_1608Metric", "pins": {"1": first, "2": second}}
                   for ref, (_, value, first, second) in passives.items()]
    bindings = {"U7": {"model": supervisor["id"], "pin_map": supervisor["pin_map"], "operating_limits": limits}}
    bindings |= {ref: {"model": kind, "pin_map": {"p": "1", "n": "2"}} for ref, (kind, *_) in passives.items()}
    for binding in bindings.values():
        binding["digest"] = models.inspect(binding["model"])["digest"]
    dip = [[0, 3.3], [0.008, 3.3], [0.010, 2.6], [0.012, 2.6], [0.013, 3.3], [0.026, 3.3]]
    bench = {"id": "dip", "analysis": "tran", "duration_s": 0.026, "step_s": 2e-5,
             "sources": [{"id": "rail", "net": "RAIL", "kind": "pwl", "value": 3.3, "points": dip}],
             "probes": [{"id": "rail", "kind": "voltage", "net": "RAIL"}, {"id": "en", "kind": "voltage", "net": "EN"}],
             "assertions": [{"id": "enabled-before-dip", "requirement": "reset", "probe": "en", "metric": "max",
                             "stop": 0.008, "minimum": 2.0, "effect": "tran"},
                            {"id": "overlap", "requirement": "reset", "probe": "rail", "metric": "below_while_enabled", "threshold": 3.0,
                             "reference": "en", "reference_threshold": 0.6, "maximum": 0.001, "effect": "tran"}]}
    return {"name": "supervised", "layers": 2, "width": 40, "height": 20,
            "components": [{**item, "x": 5 + 5 * index, "y": 5} for index, item in enumerate(components)],
            "evidence": [{"id": "engineering-review", "category": "decision", "status": "resolved",
                          "text": "Synthetic test review, not physical validation.", "source": "Test-only operator approval"}],
            "simulation_spec": {"version": 1, "ground": "GND", "bindings": bindings, "testbenches": [bench],
                                "requirements": {"reset": "EN may be high for 1 ms at most while the rail is below 3 V"}}}


def test_a_packaged_part_qualifies_only_while_every_run_keeps_its_characterized_limits(tmp_path, monkeypatch):
    """The evidence named here is synthetic. Nobody has characterized this model."""
    policy = tmp_path / "operator-policy.json"
    monkeypatch.setenv("TRACE_SIM_APPROVALS", str(policy))

    def judged(limits):
        design = Design.model_validate(supervised_board(limits)).model_dump(mode="json", exclude_none=True)
        settings = {"bench": "dip"}
        run, bindings = service.run(design, settings), design["simulation_spec"]["bindings"]
        [part] = qualification.preflight(design)["packaged"]
        policy.write_text(json.dumps([{
            "design_sha256": design_digest(design), "reviewer": "Synthetic reviewer", "source": "Test-only local approval",
            "models": {ref: binding["digest"] for ref, binding in bindings.items()},
            "effects": {ref: models.inspect(binding["model"])["effects"] for ref, binding in bindings.items()}, "boundary_refs": [],
            "compiled_sha256": [service.compile_report(design, settings)["compiled_sha256"]], "solver_version": run.get("version", "none"),
            "characterized": {"U7": {"evidence": "Synthetic, for this test only", "operating_limits": limits,
                                     "limitations_sha256": part["limitations_sha256"]}}}]))
        policy.chmod(0o600)
        return design, qualification.qualify(design, "synthetic-revision")

    held = {"vdd-gnd": [-0.3, 3.6], "sense-gnd": [-0.3, 1.6], "reset-gnd": [-0.3, 3.6], "sink": [-1e-6, 1e-3], "temperature_c": [20, 30]}
    design, report = judged(held)
    assert report["passed"], report["blockers"]
    run = service.run(design, {"bench": "dip"})
    assert run["status"] == "simulated", run
    en = next(trace["values"] for trace in run["traces"] if trace["name"] == "en")
    assert max(value for time, value in zip(run["x"], en) if time < 0.008) > 2.0
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    assert fabrication._simulation_reasons(tmp_path, design, "synthetic-revision", report) == []
    assert not any(finding["code"] == "no_validation_profile" for finding in engineering.validate(design))

    _, report = judged(held | {"vdd-gnd": [2.8, 3.6]})  # The rail dips to 2.6 V.
    assert not report["passed"]
    [blocker] = report["blockers"]
    assert all(token in blocker for token in ("Run 1", "OPERATING_LIMITS", "U7", "vdd-gnd", "2.8", "3.6", "characterized"))

    _, report = judged(held | {"vdd-gnd": [-1e6, 3.2]})
    assert not report["passed"]
    assert any(all(token in blocker for token in ("OPERATING_LIMITS", "U7", "vdd-gnd")) for blocker in report["blockers"])
