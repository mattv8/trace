import copy
import json
import os
import shutil
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from coupling_fixtures import coupling

from tracecad import jobs as jobs_module
from tracecad import manufacturing, pcbway
from tracecad.qualification import design_digest
from tracecad.sim import models
from tracecad.sim import qualification as gate
from tracecad.sim.qualification import APPROVALS_ENV

REVISION = "a" * 32
COMPILED = "c" * 64
WAVE = "a" * 64
VERSION = "ngspice-44"


def base_spec():
    return {
        "version": 1,
        "ground": "GND",
        "bindings": {
            "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
            "R2": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
        },
        "testbenches": [{
            "id": "dc",
            "analysis": "op",
            "sources": [{"id": "VS", "net": "VIN", "kind": "dc", "value": 3.3}],
            "probes": [{"id": "vout", "kind": "voltage", "net": "OUT"}],
            "assertions": [{
                "id": "out-level", "requirement": "REQ-1", "probe": "vout", "metric": "last",
                "minimum": 1.0, "maximum": 2.0, "effect": "op",
            }],
        }],
        "requirements": {"REQ-1": "Output sits at mid-rail"},
    }


def base_design():
    design = {
        "name": "divider", "layers": 2, "width": 10, "height": 10,
        "components": [
            {"ref": "R1", "value": "1k", "footprint": "R_0402", "mpn": "", "pins": {"1": "VIN", "2": "OUT"},
             "x": 1, "y": 1, "rotation": 0},
            {"ref": "R2", "value": "1k", "footprint": "R_0402", "mpn": "", "pins": {"1": "OUT", "2": "GND"},
             "x": 2, "y": 1, "rotation": 0},
        ],
        "evidence": [{"id": "engineering-review", "category": "decision", "status": "resolved",
                      "source": "review memo", "text": "reviewed"}],
        "simulation_spec": base_spec(),
    }
    lock_bindings(design)
    return design


def lock_bindings(design):
    """Each binding locks the digest of the manifest it resolves to, as a real design must."""
    for ref, binding in design["simulation_spec"]["bindings"].items():
        component = next(c for c in design["components"] if c["ref"] == ref)
        binding["digest"] = models.resolve(component, binding)["digest"]


def approval(design, **changes):
    """The operator's exact approval for a design: digest, locked models, effects and compiled digests."""
    scoped = {}
    for ref, binding in design["simulation_spec"]["bindings"].items():
        component = next(c for c in design["components"] if c["ref"] == ref)
        scoped[ref] = models.resolve(component, binding)
    item = {
        "design_sha256": design_digest(design), "reviewer": "Independent reviewer",
        "source": "review-memo-2026-12-01",
        "models": {ref: m["digest"] for ref, m in scoped.items()},
        "effects": {ref: list(m["effects"]) for ref, m in scoped.items()},
        "boundary_refs": [], "compiled_sha256": [COMPILED], "solver_version": VERSION,
    }
    item.update(changes)
    return item


def solver_result(**changes):
    result = {
        "status": "simulated", "engine": "ngspice", "version": VERSION, "waveform_sha256": WAVE,
        "compiled_sha256": COMPILED,
        "checks": [{"name": "out-level", "status": "pass", "value": 1.65, "margin": 0.35}],
        "limitations": [],
    }
    result.update(changes)
    return result


@pytest.fixture
def policy(tmp_path, monkeypatch):
    project = tmp_path / "project"  # the policy lives beside, never inside, the project directory
    project.mkdir()
    monkeypatch.chdir(project)

    def write(items, mode=0o600, name="approvals.json"):
        path = tmp_path / name
        path.write_text(json.dumps(items))
        os.chmod(path, mode)
        monkeypatch.setenv(APPROVALS_ENV, str(path))
        return path

    return write


@pytest.fixture
def service(monkeypatch):
    fake = SimpleNamespace(
        compile_report=lambda design, settings: {"compiled_sha256": COMPILED},
        run=lambda design, settings: solver_result(),
    )
    monkeypatch.setitem(sys.modules, "tracecad.sim.service", fake)
    return fake


def assert_blocked(design, *, revision=REVISION):
    report = gate.qualify(design, revision)
    assert report["passed"] is False
    assert report["blockers"]
    return report


def test_operator_digest_cannot_qualify_exploratory_device(policy, service):
    design = base_design()
    design["components"][0]["mpn"] = "0466.750NR"
    design["components"][0]["footprint"] = "Fuse:Fuse_1206_3216Metric"
    design["simulation_spec"]["bindings"]["R1"] = {"model": "fuse0466", "pin_map": {"p": "1", "n": "2"}}
    lock_bindings(design)
    policy([approval(design)])
    assert_blocked(design)


@pytest.mark.parametrize("variation", [
    {"variations": {"R1": {"tolerance_pct": 1}}},
    {"source_resistance_ohm": {"VS": 1}},
])
def test_exploratory_variations_block_even_with_matching_digest(policy, service, variation):
    design = base_design()
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "corner", **variation}]
    policy([approval(design)])
    assert_blocked(design)


@pytest.mark.parametrize("studies_field", [{}, {"studies": None}], ids=["absent", "null"])
def test_approved_general_design_qualifies(policy, service, studies_field):
    design = base_design()
    design["simulation_spec"].update(studies_field)
    policy([approval(design)])
    assert gate.approved(design)
    report = gate.qualify(design, REVISION)
    assert report["passed"] and report["blockers"] == [], report["blockers"]
    assert report["profile"] == "general"
    assert report["runs"] == [{
        "settings": {"bench": "dc"}, "compiled_sha256": COMPILED, "status": "simulated",
        "engine": "ngspice", "version": VERSION, "waveform_sha256": WAVE,
        "checks": [{"name": "out-level", "status": "pass", "value": 1.65, "margin": 0.35}],
        "limitations": [], "blockers": [], "passed": True,
    }]
    assert gate.reasons(report, design, REVISION) == []
    assert gate.recheck(design) == []


def test_empty_studies_are_invalid(policy, service):
    design = base_design()
    design["simulation_spec"]["studies"] = []
    policy([approval(design)])
    assert assert_blocked(design)["blockers"] == ["simulation_spec is invalid"]


def supply_study():
    return {
        "id": "supply-range", "bench": "dc",
        "parameters": [{
            "id": "supply", "unit": "V", "nominal": 3.3, "low": 1.5, "high": 3.5,
            "targets": [{"kind": "source", "id": "VS"}],
            "provenance": "assumption", "source": "Test input range",
        }],
        "one_at_a_time": {},
    }


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_qualification_refuses_a_declared_study_even_with_matching_approval(policy):
    from tracecad.sim import service as solver
    from tracecad.sim.study.engine import Execution, run_study
    from tracecad.sim.study.testbench import bench_problem

    design = base_design()
    nominal = solver.run(design, {"bench": "dc"})
    assert nominal["status"] == "simulated", nominal
    assert nominal["checks"][0]["status"] == "pass"
    design["simulation_spec"]["studies"] = [supply_study()]
    study = run_study(bench_problem(design, "supply-range"), Execution(workers=1))
    assert study.status == "fail"
    worst = study.finding("out-level.minimum").worst
    assert study.record(worst.case).vector["supply"] == 1.5
    assert worst.value == pytest.approx(0.75)
    policy([approval(design, compiled_sha256=[nominal["compiled_sha256"]], solver_version=nominal["version"])])

    report = assert_blocked(design)
    assert len(report["blockers"]) == 1
    assert "supply-range" in report["blockers"][0]
    assert "unsupported for qualification" in report["blockers"][0]
    assert report["runs"] == []
    assert not gate.approved(design)


def test_missing_policy_fails_closed(service):
    design = base_design()
    assert not gate.approved(design)
    assert any("not configured" in reason for reason in assert_blocked(design)["blockers"])


def test_group_writable_policy_fails_closed(policy, service):
    design = base_design()
    policy([approval(design)], mode=0o620)
    assert not gate.approved(design)


def test_symlinked_policy_fails_closed(policy, service, tmp_path, monkeypatch):
    design = base_design()
    real = policy([approval(design)], name="real.json")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    monkeypatch.setenv(APPROVALS_ENV, str(link))
    assert not gate.approved(design)


@pytest.mark.parametrize("content", ["not json", "{}", "[{\"design_sha256\": \"x\"}]"])
def test_malformed_policy_fails_closed(policy, service, content, tmp_path):
    design = base_design()
    path = policy([approval(design)])
    path.write_text(content)
    assert not gate.approved(design)


def test_policy_inside_project_directory_fails_closed(policy, service, tmp_path, monkeypatch):
    design = base_design()
    path = policy([approval(design)])
    monkeypatch.chdir(path.parent)
    assert not gate.approved(design)


def test_incomplete_approval_fields_fail_closed(policy, service):
    design = base_design()
    item = approval(design)
    del item["compiled_sha256"]
    policy([item])
    assert not gate.approved(design)


def test_tampered_design_loses_its_approval(policy, service):
    design = base_design()
    policy([approval(design)])
    design["components"][1]["value"] = "2k"
    assert not gate.approved(design)


def test_missing_simulation_spec_blocks(policy, service):
    design = base_design()
    policy([approval(design)])
    del design["simulation_spec"]
    assert_blocked(design)


def test_firmware_is_unsupported(policy, service):
    design = base_design()
    design["simulation_spec"]["firmware"] = {"events": []}
    policy([approval(design)])
    assert not gate.approved(design)


def test_firmware_in_a_closed_loop_is_unsupported(policy, service):
    """The same design qualifies without the loop, so nothing else blocks it."""
    design = base_design()
    spec = design["simulation_spec"]
    [bench] = spec["testbenches"]
    bench.update(analysis="tran", duration_s=1e-3, step_s=1e-5)
    bench["assertions"][0]["effect"] = "tran"
    pads = {"1": "GND", "3": "VIN", "30": "OUT", "9": "OUT"}
    design["components"].append({"ref": "U1", "value": "port", "pins": pads})
    spec["bindings"]["U1"] = {"model": "port", "pin_map": {f"p{pad}": pad for pad in pads}}
    lock_bindings(design)
    policy([approval(design, boundary_refs=["U1"])])
    assert gate.approved(design)
    spec["couplings"] = [coupling(bench=bench["id"])]
    policy([approval(design, boundary_refs=["U1"])])
    report = assert_blocked(design)
    assert report["blockers"] == ["firmware coupling is exploratory and unsupported for qualification"]
    assert not gate.approved(design)


def test_digital_analysis_is_unsupported(policy, service):
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench.update(analysis="digital", duration_s=0.001)
    policy([approval(design)])
    assert not gate.approved(design)


def test_exploratory_run_without_assertions_is_not_qualified(policy, service):
    design = base_design()
    design["simulation_spec"]["testbenches"][0]["assertions"] = []
    design["simulation_spec"]["requirements"] = {}
    policy([approval(design)])
    report = assert_blocked(design)
    assert any("coverage is unverified" in reason for reason in report["blockers"])


@pytest.mark.parametrize("effect", [None, "transient-only"])
def test_assertion_needs_explicit_reviewed_effect(policy, service, effect):
    design = base_design()
    assertion = design["simulation_spec"]["testbenches"][0]["assertions"][0]
    if effect is None:
        assertion.pop("effect")
    else:
        assertion["effect"] = effect
    policy([approval(design)])
    assert not gate.approved(design)


def test_uncovered_requirement_blocks(policy, service):
    design = base_design()
    design["simulation_spec"]["requirements"]["REQ-2"] = "Second requirement"
    policy([approval(design)])
    assert not gate.approved(design)


def test_engineering_review_is_required(policy, service):
    design = base_design()
    design["evidence"] = []
    policy([approval(design)])
    assert not gate.approved(design)


@pytest.mark.parametrize("changes", [
    {"models": {"R1": "f" * 64, "R2": "f" * 64}},
    {"effects": {"R1": ["op"], "R2": ["op", "dc", "tran", "ac"]}},
    {"effects": {"R1": ["op", "dc", "tran", "ac", "digital"], "R2": ["op", "dc", "tran", "ac"]}},
])
def test_locked_model_digest_and_reviewed_effects_must_match(policy, service, changes):
    design = base_design()
    policy([approval(design, **changes)])
    assert not gate.approved(design)


def test_generic_model_without_exact_scope_is_not_approved(policy, service):
    design = base_design()
    item = approval(design)
    del item["models"]["R2"], item["effects"]["R2"]
    policy([item])
    assert not gate.approved(design)


def test_private_model_is_unsupported(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])
    real = models.resolve

    def private(component, binding):
        return {**real(component, binding), "private": True}

    monkeypatch.setattr(models, "resolve", private)
    assert not gate.approved(design)


def test_undeclared_port_is_denied_and_declared_port_is_scoped(policy, service):
    design = base_design()
    design["components"].append({"ref": "P1", "value": "", "footprint": "", "mpn": "", "pins": {"1": "VIN"},
                                 "x": 0, "y": 0, "rotation": 0})
    design["simulation_spec"]["bindings"]["P1"] = {"model": "port", "pin_map": {"1": "1"}}
    lock_bindings(design)
    policy([approval(design)])
    assert not gate.approved(design)
    policy([approval(design, boundary_refs=["P1"])])
    assert gate.approved(design)


def test_declared_port_outside_policy_is_denied(policy, service):
    design = base_design()
    design["components"].append({"ref": "P1", "value": "", "footprint": "", "mpn": "", "pins": {"1": "VIN"},
                                 "x": 0, "y": 0, "rotation": 0})
    design["simulation_spec"]["bindings"]["P1"] = {"model": "port", "pin_map": {"1": "1"}}
    lock_bindings(design)
    policy([approval(design, boundary_refs=["P2"])])
    assert not gate.approved(design)


def test_binding_digest_must_match_manifest(policy, service):
    design = base_design()
    unlocked = copy.deepcopy(design)
    del unlocked["simulation_spec"]["bindings"]["R2"]["digest"]
    item = approval(unlocked)  # the operator approves the design as it is actually submitted
    design["simulation_spec"]["bindings"]["R2"]["digest"] = "0" * 64
    item["design_sha256"] = design_digest(design)
    policy([item])
    assert not gate.approved(design)
    design = base_design()
    del design["simulation_spec"]["bindings"]["R2"]["digest"]
    policy([approval(design)])
    assert not gate.approved(design)


def test_approval_has_no_extra_or_missing_model_entries(policy, service):
    design = base_design()
    item = approval(design)
    item["models"]["R9"] = item["models"]["R1"]
    item["effects"]["R9"] = item["effects"]["R1"]
    policy([item])
    assert not gate.approved(design)
    design = base_design()
    item = approval(design)
    del item["models"]["R2"], item["effects"]["R2"]
    policy([item])
    assert not gate.approved(design)


def test_assertion_effect_must_equal_analysis(policy, service):
    design = base_design()
    design["simulation_spec"]["testbenches"][0]["assertions"][0]["effect"] = "dc"
    policy([approval(design)])
    assert not gate.approved(design)


def test_assertion_needs_a_bound(policy, service):
    design = base_design()
    assertion = design["simulation_spec"]["testbenches"][0]["assertions"][0]
    assertion.pop("minimum"), assertion.pop("maximum")
    policy([approval(design)])
    assert not gate.approved(design)


def test_solver_compiled_digest_must_match_approval(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])
    monkeypatch.setattr(service, "run", lambda d, s: solver_result(compiled_sha256="d" * 64))
    assert_blocked(design)


def test_unexpected_passing_check_is_rejected(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])
    checks = [{"name": "out-level", "status": "pass", "value": 1.65, "margin": 0.35},
              {"name": "smuggled", "status": "pass"}]
    monkeypatch.setattr(service, "run", lambda d, s: solver_result(checks=checks))
    report = assert_blocked(design)
    assert any("unexpected check smuggled" in reason for reason in report["blockers"])


def test_policy_inside_trace_home_is_rejected(policy, service, monkeypatch, tmp_path):
    design = base_design()
    path = policy([approval(design)])
    monkeypatch.setenv("TRACE_HOME", str(path.parent))
    assert not gate.approved(design)


def test_general_design_clears_no_validation_profile_with_review():
    from tracecad import engineering

    design = base_design()
    assert engineering.validate(design) == []
    design["evidence"] = []
    findings = engineering.validate(design)
    assert [finding["code"] for finding in findings] == ["no_validation_profile"]
    assert findings[0]["evidence"] == "engineering-review"
    assert findings[0]["message"] == (
        "The general simulation profile applies, but no resolved engineering-review decision with a source exists."
    )


def test_manufacturing_gate_names_required_evidence_and_file_blockers(tmp_path, monkeypatch):
    from tracecad import manufacturing, pcbway, qualification

    design = base_design()
    monkeypatch.setattr(qualification, "simulate", lambda *_: {"blockers": [], "passed": True})
    monkeypatch.setattr(pcbway, "prepare", lambda *_args, **_kwargs: [
        "evidence: pcbway-stackup must be resolved with a source", "file: missing board",
    ])
    monkeypatch.setattr(pcbway, "_firmware_reasons", lambda *_: [])
    result = manufacturing.qualify(tmp_path, design, "revision", [])
    assert next(item for item in result["required_evidence"] if item["id"] == "pcbway-stackup")["satisfied"] is False
    evidence, file = [item for item in result["blockers"] if item["step"] == "pcbway_rules"]
    assert evidence["evidence"] == "pcbway-stackup"
    assert "evidence" not in file


def test_binding_cannot_override_bom_passive_value(policy, service):
    design = base_design()
    design["simulation_spec"]["bindings"]["R1"]["parameters"] = {"value": 2000}
    policy([approval(design)])
    assert not gate.approved(design)


def test_corner_cannot_override_bom_passive_value(policy, service):
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench["corners"] = [{"id": "hot", "parameters": {"R2": {"value": 1500}}}]
    policy([approval(design, compiled_sha256=[COMPILED])])
    assert not gate.approved(design)


def test_corner_budget_is_enforced(policy, service):
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    second = copy.deepcopy(bench)
    second["id"] = "dc2"
    bench["corners"] = [{"id": f"c{i}"} for i in range(17)]
    second["corners"] = [{"id": f"d{i}"} for i in range(17)]
    design["simulation_spec"]["testbenches"].append(second)
    policy([approval(design)])
    assert not gate.approved(design)


def test_compiled_digest_mismatch_never_runs_solver(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])
    monkeypatch.setattr(service, "compile_report", lambda d, s: {"compiled_sha256": "d" * 64})
    monkeypatch.setattr(service, "run", lambda d, s: pytest.fail("solver must not run"))
    report = assert_blocked(design)
    assert report["runs"][0]["blockers"] == ["compiled digest is not the approved digest"]


def test_approved_compiled_list_must_cover_every_run(policy, service):
    design = base_design()
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "hot"}, {"id": "cold"}]
    policy([approval(design, compiled_sha256=[COMPILED])])
    assert not gate.approved(design)


@pytest.mark.parametrize("changes", [
    {"status": "partial"},
    {"engine": "Python nodal analysis"},
    {"version": "other-solver"},
    {"waveform_sha256": None},
    {"checks": [{"name": "out-level", "status": "unknown"}]},
    {"checks": [{"name": "out-level", "status": "pass", "value": 2.5, "margin": -0.5}]},
    {"checks": [{"name": "out-level", "status": "pass", "value": 1.65, "margin": 0.9}]},
    {"checks": [{"name": "out-level", "status": "pass", "value": None, "margin": 0.35}]},
    {"checks": [{"name": "other", "status": "pass", "value": 1.65, "margin": 0.35}]},
    {"checks": []},
    {"checks": [{"status": "pass"}]},
    {"checks": [{"name": "out-level", "status": "pass", "value": 1.65, "margin": 0.35},
                {"name": "out-level", "status": "pass", "value": 1.65, "margin": 0.35}]},
])
def test_adversarial_solver_results_fail_closed(policy, service, monkeypatch, changes):
    design = base_design()
    policy([approval(design)])
    monkeypatch.setattr(service, "run", lambda d, s: solver_result(**changes))
    assert_blocked(design)


def test_solver_exception_fails_closed(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])

    def broken(d, s):
        raise RuntimeError("solver crashed with a deck fragment")

    monkeypatch.setattr(service, "run", broken)
    report = assert_blocked(design)
    assert "deck fragment" not in json.dumps(report)


def test_recorded_report_is_rederived_from_the_spec(policy, service):
    design = base_design()
    policy([approval(design)])
    report = gate.qualify(design, REVISION)
    forged = copy.deepcopy(report)
    forged["runs"].append(copy.deepcopy(forged["runs"][0]))
    assert gate.reasons(forged, design, REVISION)
    orphan_free = copy.deepcopy(report)
    orphan_free["runs"] = []
    assert any("inventory" in reason for reason in gate.reasons(orphan_free, design, REVISION))
    failed = copy.deepcopy(report)
    failed["runs"][0]["checks"][0]["status"] = "fail"
    assert gate.reasons(failed, design, REVISION)
    relabelled = copy.deepcopy(report)
    relabelled["runs"][0]["settings"] = {"bench": "other"}
    assert gate.reasons(relabelled, design, REVISION)
    assert gate.reasons(report, design, "b" * 32)
    other = copy.deepcopy(design)
    other["components"][1]["value"] = "2k"
    assert gate.reasons(report, other, REVISION)


def test_report_claims_are_not_trusted(policy, service):
    design = base_design()
    policy([approval(design)])
    report = gate.qualify(design, REVISION)
    for mutate in (
        lambda r: r.update(passed=True, blockers=["original blocker"]),
        lambda r: r["runs"][0].update(passed=False),
        lambda r: r["runs"][0].update(compiled_sha256="e" * 64),
        lambda r: r.update(profile="legacy"),
    ):
        forged = copy.deepcopy(report)
        mutate(forged)
        assert gate.reasons(forged, design, REVISION)


def test_recheck_detects_compiled_drift_at_download(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])
    monkeypatch.setattr(service, "compile_report", lambda d, s: {"compiled_sha256": "d" * 64})
    assert gate.recheck(design)


def test_general_report_without_fresh_run_is_rejected_by_pcbway(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    fresh = gate.qualify(design, REVISION)
    directory = tmp_path / "artifacts"
    directory.mkdir()
    (directory / "simulation.json").write_text(json.dumps(fresh))
    reasons = pcbway.prepare(directory, design, REVISION, [])
    assert "simulation: fresh qualification report required" in reasons


def test_archived_report_must_equal_the_fresh_run(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    fresh = gate.qualify(design, REVISION)
    directory = tmp_path / "artifacts"
    directory.mkdir()
    (directory / "simulation.json").write_text(json.dumps({**fresh, "passed": True, "runs": []}))
    reasons = pcbway.prepare(directory, design, REVISION, [], report=fresh)
    assert "simulation: archived report does not match the fresh qualification run" in reasons


def test_matching_fresh_run_passes_simulation_gate(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    fresh = gate.qualify(design, REVISION)
    directory = tmp_path / "artifacts"
    directory.mkdir()
    (directory / "simulation.json").write_text(json.dumps(fresh, allow_nan=False, indent=2))
    reasons = pcbway.prepare(directory, design, REVISION, [], report=fresh)
    assert not [reason for reason in reasons if reason.startswith("simulation:")]


class JobStore:
    """The minimal store surface the job queue uses, carrying a general design."""

    def __init__(self, root, design):
        self.root = root
        self.revision = REVISION
        self.design = design
        self.source_dir = root / "revision"
        self.source_dir.mkdir()
        for name in ("design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (self.source_dir / name).write_text(name)

    def list(self):
        return [{"name": "project", "revision": self.revision}]

    def inspect(self, name, revision=None):
        return {"name": name, "revision": self.revision, "design": self.design}

    def source(self, name, revision):
        return self.source_dir

    def job_dir(self, name, job_id):
        return self.root / "jobs" / name / job_id

    def evidence_dir(self, name):
        return self.root / "evidence" / name

    @contextmanager
    def release_read(self, name, revision):
        if revision != self.revision:
            raise RuntimeError("revision conflict")
        yield self.design


def general_download(tmp_path, design, *, archived_report=None):
    """A ready manufacturing job whose archived report and gate were produced together."""
    import hashlib

    store = JobStore(tmp_path, design)
    jobs = jobs_module.Jobs(store)
    job = jobs.submit("project", store.revision, "manufacturing")
    folder = store.job_dir("project", job["id"])
    (folder / "files").mkdir()
    archive = folder / "files" / "pcbway-submission.zip"
    archive.write_bytes(b"fixture")
    report = folder / "files" / "simulation.json"
    simulation = gate.qualify(design, REVISION) if archived_report is None else archived_report
    report.write_text(json.dumps(simulation, allow_nan=False, indent=2))
    firmware = jobs._firmware("project", store.revision)
    assert firmware["evaluation"]["status"] == "not-applicable"
    steps = ["checks", "simulation", "firmware", "pcbway_rules", "review_package", "submission_package"]
    gate_record = {
        "job_id": job["id"], "status": "eligible", "revision": store.revision,
        "steps": [{"id": key, "status": "pass", "revision": store.revision} for key in steps],
        "blockers": [], "submission_files": [archive.name],
        "submission_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "simulation_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
        "firmware": firmware["evaluation"], "firmware_binding": firmware,
    }
    job.update(status="ready", files=[archive.name, report.name], gate=gate_record)
    (folder / "job.json").write_text(json.dumps(job))
    if archived_report is None:
        assert jobs.file("project", job["id"], archive.name) == archive
    return jobs, job, archive, report, gate_record


def test_general_download_succeeds_when_archive_is_current(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, _, _ = general_download(tmp_path, design)
    assert jobs.file("project", job["id"], archive.name) == archive


def test_download_rechecks_approval_after_compilation(policy, service, tmp_path, monkeypatch):
    design = base_design()
    policy([approval(design)])
    jobs, job, _, _, _ = general_download(tmp_path, design)

    def revoke_during_recheck(_design):
        policy([])
        return []

    monkeypatch.setattr(gate, "recheck", revoke_during_recheck)
    with pytest.raises(FileNotFoundError), jobs.open_submission("project", job["id"]):
        pass


def test_package_status_withdraws_revoked_general_approval(policy, service, tmp_path, monkeypatch):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, _, _ = general_download(tmp_path, design)
    monkeypatch.setattr(gate, "recheck", lambda *_: pytest.fail("status must not compile benches"))
    assert jobs.get("project", job["id"])["gate"]["status"] == "eligible"
    policy([])
    project = {"name": "project", "history": [job["revision"]], "jobs": [job]}
    for result in (jobs.get("project", job["id"]), jobs.refreshed(project)["jobs"][0]):
        assert result["gate"]["status"] == "blocked"
        assert result["gate"]["submission_files"] == []
        assert archive.name not in result["files"]


def test_package_status_withdraws_changed_general_report(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, report, _ = general_download(tmp_path, design)
    report.write_text("{}")
    result = jobs.get("project", job["id"])
    assert result["gate"]["status"] == "blocked"
    assert archive.name not in result["files"]


def test_open_submission_refuses_archive_approved_before_studies_were_blocked(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    archived_report = gate.qualify(design, REVISION)
    assert archived_report["passed"], archived_report["blockers"]

    design["simulation_spec"]["studies"] = [supply_study()]
    policy([approval(design)])
    # The old gate approved the exact design digest but recorded only its nominal bench run.
    archived_report["design_sha256"] = design_digest(design)
    jobs, job, _, _, _ = general_download(tmp_path, design, archived_report=archived_report)

    with pytest.raises(FileNotFoundError, match=r"pcbway-submission\.zip"), jobs.open_submission("project", job["id"]):
        pass


def test_download_rejects_a_solver_version_change_alone(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, _, _ = general_download(tmp_path, design)
    policy([approval(design, solver_version="ngspice-45")])
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], archive.name)


def test_download_rejects_a_corrupt_archived_report(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, report, _ = general_download(tmp_path, design)
    report.write_text("{ not json")
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], archive.name)


def test_download_rejects_a_report_edited_and_rehashed(policy, service, tmp_path):
    import hashlib

    design = base_design()
    policy([approval(design)])
    jobs, job, archive, report, gate_record = general_download(tmp_path, design)
    forged = json.loads(report.read_text())
    forged["runs"][0]["checks"][0]["status"] = "fail"
    report.write_text(json.dumps(forged))
    gate_record["simulation_sha256"] = hashlib.sha256(report.read_bytes()).hexdigest()
    (report.parent.parent / "job.json").write_text(json.dumps(job))
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], archive.name)


def test_download_rejects_compiled_drift(policy, service, tmp_path, monkeypatch):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, _, _ = general_download(tmp_path, design)
    monkeypatch.setattr(service, "compile_report", lambda d, s: {"compiled_sha256": "d" * 64})
    with pytest.raises(FileNotFoundError):
        jobs.file("project", job["id"], archive.name)


@pytest.mark.parametrize("entry", [
    {"models": {"R1": ["not", "a", "digest"]}, "effects": {"R1": ["op"]}},
    {"models": {"R1": "a" * 64}, "effects": {"R1": [["op"]]}},
    {"models": {"R1": "a" * 64}, "effects": {"R1": [{"op": 1}]}},
    {"models": {"R1": "a" * 64}, "effects": {"R1": "op"}},
])
def test_nested_non_string_items_fail_closed_without_exception(policy, service, entry):
    design = base_design()
    item = approval(design)
    item.update(entry)
    policy([item])
    assert gate.approved(design) is False
    assert gate.qualify(design, REVISION)["passed"] is False


@pytest.mark.parametrize("refs", [[["P1"]], [{"P1": 1}], [1]])
def test_nested_non_string_boundary_refs_fail_closed(policy, service, refs):
    design = base_design()
    policy([approval(design, boundary_refs=refs)])
    assert gate.approved(design) is False


def test_review_archive_keeps_legacy_design_json_and_excludes_private_files(tmp_path):
    import zipfile

    directory = tmp_path / "artifacts"
    directory.mkdir()
    for name in ("board.drl", "simulation.json", "board-F_Cu.gtl", "pcb-F_Cu.svg", "secret.txt", "design.json"):
        (directory / name).write_text("x")
    manufacturing.package_review(directory, [])
    with zipfile.ZipFile(directory / "pcbway-review.zip") as archive:
        names = set(archive.namelist())
    assert {"board.drl", "simulation.json", "board-F_Cu.gtl", "pcb-F_Cu.svg", "design.json", "manifest.json"} <= names
    assert "secret.txt" not in names
