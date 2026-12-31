import copy
import json
import os
import shutil
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from coupling_fixtures import coupling

from tracecad import fabrication, manufacturing
from tracecad import jobs as jobs_module
from tracecad.qualification import design_digest
from tracecad.sim import models
from tracecad.sim import qualification as gate
from tracecad.sim import service as simulation_service
from tracecad.sim.allowance import Ended, Reached
from tracecad.sim.devices import current_limitations, describe, known_fault, versions
from tracecad.sim.devices.efuse import OMITTED_BEHAVIOR_NOTE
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
        run=lambda design, settings, allowance=None: solver_result(),
    )
    monkeypatch.setitem(sys.modules, "tracecad.sim.service", fake)
    monkeypatch.setattr(gate, "_solver_version", lambda: VERSION, raising=False)
    return fake


def assert_blocked(design, *, revision=REVISION):
    report = gate.qualify(design, revision)
    assert report["passed"] is False
    assert report["blockers"]
    return report


def test_qualification_allowance_is_lazy_and_cleans_up():
    with gate._QualificationAllowance(package_deadline=float("inf")) as allowance:
        assert allowance._temp is None
        directory = allowance.directory
        assert directory.is_dir()
    assert not directory.exists()


def test_allowance_deadlines_do_not_interrupt_completed_solver(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(gate.time, "monotonic", lambda: clock[0])
    allowance = gate._QualificationAllowance(package_deadline=300)
    clock[0] = 121
    for reached in (None, Reached("s", 0.5, 1, 0.5)):
        with pytest.raises(Ended, match="LIMIT"):
            allowance.tick(reached, False)
    assert allowance.tick(Reached("s", 1, 1, 1), False)
    clock[0] = 0
    allowance = gate._QualificationAllowance(package_deadline=10)
    clock[0] = 10
    with pytest.raises(Ended, match="LIMIT") as caught:
        allowance.tick(None, False)
    assert "package" in caught.value.stage


def test_preflight_output_budget_is_scoped_without_compiling(monkeypatch):
    design = base_design()
    bench = copy.deepcopy(design["simulation_spec"]["testbenches"][0])
    bench.update(id="large", analysis="tran", duration_s=0.98, step_s=0.0000125,
                 corners=[{"id": "cold"}, {"id": "hot"}],
                 probes=[{"id": f"v{i}", "kind": "voltage", "net": f"N{i}"} for i in range(30)],
                 assertions=[])
    design["simulation_spec"]["testbenches"].append(bench)
    monkeypatch.setattr(gate, "_service", lambda: pytest.fail("must not compile"))
    preflight = gate.preflight(design)
    oversized = preflight["oversized_cases"]
    assert [item["case"] for item in oversized] == ["large/cold", "large/hot"]
    assert "preflight binary output estimate" in oversized[0]["message"]
    assert "16.0 MiB" in oversized[0]["message"] and "bytes" in oversized[0]["message"]
    report = gate.qualify(design, REVISION)
    scoped = next(item for item in report["skipped"] if "preflight binary output estimate" in item["cause"])
    assert scoped["cases"] == ["large/cold", "large/hot"]
    assert next(item for item in report["open"] if item["cause"] == scoped["cause"])["names"] == scoped["cases"]
    bench["probes"] = [{"id": f"v{i}", "kind": "voltage", "net": f"N{i % 2}"} for i in range(30)]
    assert "oversized_cases" not in gate.preflight(design)


def test_extreme_transient_ratio_reports_step_budget_without_overflow(service):
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench.update(analysis="tran", duration_s=1e5, step_s=1e-308)
    bench["assertions"][0]["effect"] = "tran"
    assert "bench dc: solver step budget exceeded" in gate.preflight(design)["blockers"]
    report = gate.qualify(design, REVISION)
    assert "bench dc: solver step budget exceeded" in report["blockers"]
    assert report["skipped"][0]["cases"] == ["dc/nominal"]


@pytest.mark.parametrize(("end", "expected"), [
    (Ended("MEMORY", killed=True), "evaluation worker ended with SIGKILL"),
    (Ended("MEMORY", actual_bytes=300000000), "measured RSS"),
    (Ended("MEMORY", needed_samples=200, room_samples=100), "estimated >= 200 samples; cap 100 samples"),
    (Ended("MEMORY", room_samples=100), "exceeded waveform room; cap 100 samples"),
    (Ended("MEMORY"), "memory allocation failed"),
])
def test_memory_diagnostics_only_claim_known_facts(service, monkeypatch, end, expected):
    def terminate(design, settings, allowance):
        raise end

    monkeypatch.setattr(service, "run", terminate)
    report = gate.qualify(base_design(), REVISION)
    message = report["runs"][0]["limitations"][0]
    assert expected in message
    assert "None" not in message
    assert "host memory pressure" not in message


def test_allocation_failure_below_cap_is_an_error(service, monkeypatch):
    def terminate(design, settings, allowance):
        raise Ended("MEMORY", stage="waveform evaluation memory", actual_bytes=32 * 1024 * 1024,
                    cap_bytes=256 * 1024 * 1024, allocation_failed=True)

    monkeypatch.setattr(service, "run", terminate)
    report = gate.qualify(base_design(), REVISION)
    assert report["runs"][0]["status"] == "error"
    assert "memory allocation failed" in report["blockers"][0]
    assert "measured RSS 32.0 MiB" in report["blockers"][0]


@pytest.mark.parametrize(("end", "status", "expected"), [
    (Ended("OUTPUT_LIMIT", stage="stream", actual_bytes=20000000, cap_bytes=16777216, needed_samples=10),
     "limit_exceeded", ["stream", "20000000", "16777216"]),
    (Ended("SAMPLE_LIMIT", needed_samples=100001, room_samples=100000),
     "limit_exceeded", ["100001", "100000"]),
    (Ended("MEMORY", actual_bytes=300000000, cap_bytes=268435456),
     "limit_exceeded", ["300000000", "268435456"]),
    (Ended("MEMORY", killed=True), "transient_killed", ["SIGKILL", "256.0 MiB"]),
    (Ended("DISK"), "limit_exceeded", ["temporary plot disk", "64.0 MiB"]),
    (Ended("LIMIT"), "limit_exceeded", ["elapsed", "120 s", "300 s"]),
])
def test_resource_termination_fails_closed(service, monkeypatch, tmp_path, end, status, expected):
    def terminate(design, settings, allowance):
        raise end

    monkeypatch.setattr(service, "run", terminate)
    report = gate.qualify(base_design(), REVISION)
    assert not report["passed"]
    assert report["runs"][0]["status"] == status
    text = " ".join(report["blockers"])
    assert "dc/nominal" in text
    assert all(value in text for value in expected)
    if end.killed:
        assert "actual" not in text
    result = manufacturing.qualify(tmp_path, base_design(), REVISION, [])
    assert not result["submission_files"]


def test_stopped_propagates_from_qualification(service, monkeypatch):
    def stop(design, settings, allowance):
        raise Ended("STOPPED")

    monkeypatch.setattr(service, "run", stop)
    with pytest.raises(Ended, match="STOPPED"):
        gate.qualify(base_design(), REVISION)


def test_package_deadline_records_remaining_cases(service, monkeypatch, tmp_path):
    design = base_design()
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    clock = [0.0]
    monkeypatch.setattr(gate.time, "monotonic", lambda: clock[0])

    def run(design, settings, allowance):
        clock[0] = 301
        return solver_result()

    monkeypatch.setattr(service, "run", run)
    report = gate.qualify(design, REVISION)
    assert not report["passed"]
    assert len(report["runs"]) == 1
    assert report["open"][0]["names"] == ["dc/b", "dc/c"]
    assert report["open"][0]["cause"] == gate.NOT_RUN
    assert report["skipped"] == [{"cause": gate.NOT_RUN, "cases": ["dc/b", "dc/c"]}]
    (tmp_path / "simulation.json").write_text(json.dumps(report))
    reasons = fabrication._simulation_reasons(tmp_path, design, REVISION, report)
    assert reasons
    assert not any("unaccounted" in reason for reason in reasons)
    clock[0] = 0
    result = manufacturing.qualify(tmp_path, design, REVISION, [])
    step = next(step for step in result["steps"] if step["id"] == "simulation")
    assert step["skipped"] == report["skipped"]
    assert step["failed_cases"]["total"] == 3


def test_production_runs_without_operator_or_engineering_review(monkeypatch, service):
    monkeypatch.delenv(APPROVALS_ENV, raising=False)
    design = base_design()
    design["evidence"] = []
    report = gate.qualify(design, REVISION)
    assert report["passed"], report["blockers"]
    assert gate.reasons(report, design, REVISION) == []


def test_production_ignores_invalid_operator_policy(policy, service):
    design = base_design()
    path = policy([approval(design)])
    path.write_text("not json")
    design["evidence"] = []
    report = gate.qualify(design, REVISION)
    assert report["passed"], report["blockers"]
    assert gate.reasons(report, design, REVISION) == []


def test_production_rejects_solver_version_mismatch(monkeypatch, service):
    design = base_design()
    assert gate.qualify(design, REVISION)["passed"]
    monkeypatch.setattr(service, "run", lambda d, s, allowance=None: solver_result(version="ngspice-other"))
    report = gate.qualify(design, REVISION)
    assert not report["passed"]
    assert report["blockers"]


def test_production_rechecks_compiled_digest(monkeypatch, service):
    design = base_design()
    report = gate.qualify(design, REVISION)
    assert report["passed"], report["blockers"]
    monkeypatch.setattr(service, "compile_report", lambda d, s: {"compiled_sha256": "d" * 64})
    assert gate.reasons(report, design, REVISION)


@pytest.mark.parametrize("result", [
    {"status": "error"},
    {"status": "unavailable"},
    {"checks": [{"name": "out-level", "status": "fail", "value": 0.0, "margin": -1.0}]},
    {"compiled_sha256": "d" * 64},
])
def test_production_rejects_failed_or_inconsistent_solver_result(monkeypatch, service, result):
    design = base_design()
    assert gate.qualify(design, REVISION)["passed"]
    monkeypatch.setattr(service, "run", lambda d, s, allowance=None: solver_result(**result))
    report = gate.qualify(design, REVISION)
    assert not report["passed"]
    assert report["blockers"]


def test_release_warnings_are_available_without_running():
    assert gate.release_warnings(base_design()) == []


def test_operator_digest_cannot_qualify_exploratory_device(policy, service):
    design = base_design()
    design["components"][0]["mpn"] = "0466.750NR"
    design["components"][0]["footprint"] = "Fuse:Fuse_1206_3216Metric"
    design["simulation_spec"]["bindings"]["R1"] = {"model": "fuse0466", "pin_map": {"p": "1", "n": "2"}}
    lock_bindings(design)
    policy([approval(design)])
    assert not gate.qualify_first_article(design, REVISION)["passed"]


def test_digital_model_is_unsupported_in_preflight():
    design = base_design()
    design["components"].append({"ref": "U1", "value": "logic", "pins": {"1": "VIN", "2": "OUT"},
                                 "footprint": "", "mpn": "", "x": 3, "y": 1, "rotation": 0})
    design["simulation_spec"]["bindings"]["U1"] = {"model": "digital", "pin_map": {"a": "1", "out": "2"}}
    lock_bindings(design)
    assert ("Models that are private or unsupported for qualification: U1 digital. Bind a built-in electrical model, "
            "or declare the part as a port.") in gate.preflight(design)["blockers"]


@pytest.mark.parametrize(("change", "row"), [
    ("missing_part", "Bindings without a part: R1. Remove each binding or add its part."),
    ("no_benches", "no testbenches to qualify"),
])
def test_preflight_names_design_gaps(change, row):
    design = base_design()
    spec = design["simulation_spec"]
    if change == "missing_part":
        design["components"] = [part for part in design["components"] if part["ref"] != "R1"]
    else:
        spec["testbenches"] = []
    assert row in gate.preflight(design)["blockers"]


@pytest.mark.parametrize(("change", "reason"), [
    ("no_source", "Requirements without a source: REQ-1."),
    ("other_effect", "Assertions whose effect is not the analysis of their bench: dc/out-level."),
])
def test_production_keeps_machine_checkable_assertion_constraints(policy, service, change, reason):
    design = base_design()
    spec = design["simulation_spec"]
    if change == "no_source":
        spec["requirements"]["REQ-1"] = ""
    else:
        spec["testbenches"][0]["assertions"][0]["effect"] = "tran"
    policy([approval(design)])
    assert any(item.startswith(reason) for item in gate.qualify(design, REVISION)["blockers"])
    assert any(item.startswith(reason) for item in gate.qualify_first_article(design, REVISION)["blockers"])


def test_qualification_names_unreviewed_assertion_effect(policy, service):
    design = base_design()
    policy([approval(design, effects={"R1": [], "R2": []})])
    assert ("Assertions whose effect the operator's approval does not cover: dc/out-level. "
            "The operator has to review it.") in gate.qualify_first_article(design, REVISION)["blockers"]


def test_qualification_names_missing_revision(policy, service):
    design = base_design()
    policy([approval(design)])
    assert "revision: missing" in gate.qualify(design, "")["blockers"]


LIMITS = {"vdd-gnd": [-0.3, 3.6], "sink": [-1e-6, 1e-3], "temperature_c": [20.0, 30.0]}


def packaged_design(model="tps389001dser", **binding):
    """The divider with one packaged part beside it, whose binding states its limits."""
    design, manifest = base_design(), models.inspect(model)
    nets = {terminal: "GND" if terminal in {"gnd", "n"} else "VIN" for terminal in manifest["terminals"]}
    pads = manifest["pin_map"] or {terminal: str(pad) for pad, terminal in enumerate(manifest["terminals"], 1)}
    design["components"].append({"ref": "U7", "value": "part", "mpn": manifest["mpn"], "footprint": manifest["footprint"], "x": 3, "y": 1,
                                 "rotation": 0, "pins": {pad: nets[terminal] for terminal, pad in pads.items()}})
    design["simulation_spec"]["bindings"]["U7"] = {"model": model, "pin_map": pads, "operating_limits": LIMITS, **binding}
    lock_bindings(design)
    return design


def test_release_warnings_identify_correction_and_out_of_range_override():
    design = packaged_design("tps3808g01", parameters={"release_delay": 0.04})
    warnings = gate.release_warnings(design)
    assert all(item["kind"] == "simulation" for item in warnings)
    assert {item["id"] for item in warnings} == {
        "simulation:limitation-correction:U7",
        "simulation:parameter:U7:release_delay",
    }
    assert gate.release_warnings(design) == warnings


def test_release_warnings_use_resolved_characterization_for_empty_version_deltas():
    design = packaged_design("aqy212sx", operating_limits=None, parameters={"on_resistance": 3.0})
    assert "simulation:parameter:U7:on_resistance" in {row["id"] for row in gate.release_warnings(design)}


def test_release_visuals_include_parameter_and_omit_solver_without_transient():
    design = packaged_design("tps3808g01", parameters={"release_delay": 0.04})
    visuals = gate.release_warning_visuals(design)
    point = visuals["simulation:parameter:U7:release_delay"]
    assert point["basis"] == "fact"
    assert point["points"][0]["position"] == "above"
    assert point["points"][0]["origins"] == [{"kind": "binding"}]
    assert "simulation:limitation-correction:U7" not in visuals


def test_solver_visual_uses_shortest_time_and_optional_max_step():
    from types import SimpleNamespace

    part = SimpleNamespace(ref="U1", manifest={"parameters": {"glitch_immunity": 1e-5, "assertion_delay": 2e-5}},
                           binding=SimpleNamespace(parameters={}))
    bench = SimpleNamespace(id="tran", analysis="tran", step_s=1e-6, solver=None)
    visual = gate._solver_visual(part, SimpleNamespace(testbenches=[bench]), "Part")
    assert visual["guide_step_s"] == pytest.approx(1e-6, rel=1e-12, abs=0)
    assert visual["benches"][0]["max_step_s"] is None
    assert gate._solver_visual(part, SimpleNamespace(testbenches=[]), "Part") is None


def test_solver_visual_rejects_invalid_supervisor_base():
    part = SimpleNamespace(ref="U1", manifest={"kind": "tlv803ea29", "parameters": {
        "glitch_immunity": 1e-5, "assertion_delay": 2e-5}}, binding=SimpleNamespace(parameters={"threshold": -1}))
    bench = SimpleNamespace(id="tran", analysis="tran", step_s=1e-6, solver=None)
    assert gate._solver_visual(part, SimpleNamespace(testbenches=[bench]), "Part") is None


def test_solver_visual_uses_valid_corner_minima_and_skips_invalid_overrides():
    part = SimpleNamespace(ref="U1", manifest={"kind": "tlv803ea29", "parameters": {
        "glitch_immunity": 1e-5, "assertion_delay": 3e-5}}, binding=SimpleNamespace(parameters={}))
    corners = [SimpleNamespace(parameters={"U1": params}) for params in (
        {"glitch_immunity": 5e-6}, {"assertion_delay": 1.5e-5},
        {"glitch_immunity": -1, "assertion_delay": 1e-6},
        {"glitch_immunity": 1e-6, "assertion_delay": -1},
        {"assertion_delay": 1e-7},
    )]
    bench = SimpleNamespace(id="tran", analysis="tran", step_s=1e-6, solver=None, corners=corners)
    visual = gate._solver_visual(part, SimpleNamespace(testbenches=[bench]), "Part")
    assert visual["glitch_immunity_s"] == 5e-6
    assert visual["assertion_delay_s"] == 1.5e-5
    assert visual["guide_step_s"] == pytest.approx(5e-7, rel=1e-12, abs=0)


def test_converter_visual_uses_corner_frequency():
    from types import SimpleNamespace

    part = SimpleNamespace(ref="U1", manifest={
        "kind": "lmr36510a_switching",
        "parameters": {"switching_frequency": 400000, "peak_limit": 2, "valley_limit": 1,
                       "slope_compensation": 320000},
        "characterization": {"assumptions": {"slope_compensation": {"nominal": 320000, "high": 640000}}}},
        binding=SimpleNamespace(parameters={}))
    corner = SimpleNamespace(id="slow", parameters={"U1": {"slope_compensation": 320000,
                                                             "switching_frequency": 200000}})
    bench = SimpleNamespace(id="transient", corners=[corner])
    visual = gate._slope_visual(part, SimpleNamespace(testbenches=[bench]), "Part")
    assert visual["reference_slope_a_per_period"] == pytest.approx(0.8)
    assert visual["model_upper_slope_a_per_period"] == pytest.approx(1.6)
    assert [p["slope_a_per_period"] for p in visual["configured_slopes"]] == pytest.approx([0.8, 1.6])


def test_converter_visual_inherits_slope_and_skips_invalid_corner_frequency():
    from types import SimpleNamespace

    part = SimpleNamespace(ref="U1", manifest={
        "kind": "lmr36510a_switching",
        "parameters": {"switching_frequency": 400000, "peak_limit": 2, "valley_limit": 1,
                       "slope_compensation": 320000},
        "characterization": {"assumptions": {"slope_compensation": {"nominal": 320000, "high": 640000}}}},
        binding=SimpleNamespace(parameters={}))
    corners = [SimpleNamespace(id="slow", parameters={"U1": {"switching_frequency": 200000}}),
               SimpleNamespace(id="invalid", parameters={"U1": {"switching_frequency": 0,
                                                                  "slope_compensation": 640000}}),
               SimpleNamespace(id="too-slow", parameters={"U1": {"switching_frequency": 1.0}})]
    visual = gate._slope_visual(part, SimpleNamespace(testbenches=[SimpleNamespace(id="tran", corners=corners)]), "Part")
    assert [point["slope_a_per_period"] for point in visual["configured_slopes"]] == pytest.approx([0.8, 1.6])
    assert visual["configured_slopes"][1]["origins"] == [{"kind": "corner", "bench": "tran", "corner": "slow"}]
    part.binding.parameters["switching_frequency"] = 1.0
    assert gate._slope_visual(part, SimpleNamespace(testbenches=[]), "Part") is None


def test_parameter_visual_groups_origins_and_rejects_invalid_ranges():
    from types import SimpleNamespace

    part = SimpleNamespace(ref="U1")
    origin = {"kind": "binding"}
    corner = {"kind": "corner", "bench": "b", "corner": "c"}
    fact = {"low": 1, "high": 2, "nominal": 1.5}
    entry = gate._ParameterOverride("x", fact, "assumption",
                                    [({"x": 3}, origin), ({"x": 3}, corner), ({"x": 1.5}, corner)],
                                    1, 2, [3])
    visual = gate._range_visual(part, entry, "Part")
    assert visual["basis"] == "assumption"
    assert visual["points"][0]["origins"] == [origin, corner]
    assert visual["points"][1]["position"] == "inside"
    from dataclasses import replace

    assert gate._range_visual(part, replace(entry, low=3, high=2), "Part") is None
    assert gate._range_visual(part, replace(entry, low=float("nan"), high=None), "Part") is None
    assert gate._range_visual(part, replace(entry, low=None), "Part")["low"] is None


def test_device_provenance_excludes_private_models(monkeypatch):
    model = models.inspect("tlv803ea29dckr")
    design = {"simulation_spec": {"bindings": {ref: {"pin_map": {}} for ref in ("public", "flagged", "private")}}}
    compiled = {"models": {
        "public": model,
        "flagged": {**model, "private": True},
        "private": {**model, "id": "private-" + "a" * 64},
    }}
    monkeypatch.setattr(simulation_service, "_inspect", lambda *args: {"coverage": {"unverified": []}, "diagnostics": []})
    monkeypatch.setattr(simulation_service, "current_limitations", lambda model: [])
    verdict = SimpleNamespace(wave={"limitations": [], "x": []}, samples=0, waveform_sha256="hash", checks=[])
    monkeypatch.setattr(simulation_service, "_judged", lambda *args: ({"id": "dc"}, {"id": "nominal"}, compiled, verdict))
    report = simulation_service.run(design, {})
    assert set(report["device_provenance"]) == {"public"}
    assert set(report["models"]) == {"public", "flagged", "private"}


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_report_identifies_the_packaged_device_without_changing_model_digests():
    design = packaged_design("tlv803ea29dckr")
    manifest = models.inspect("tlv803ea29dckr")
    report = simulation_service.run(design, {})
    assert report["status"] == "simulated"
    assert report["models"]["U7"] == manifest["digest"]
    assert report["device_provenance"] == {
        "U7": {
            "model": "tlv803ea29dckr", "version": "1", "digest": manifest["digest"],
            "mpn": "TLV803EA29DCKR", "footprint": "Package_TO_SOT_SMD:SOT-323_SC-70",
            "pins": manifest["pin_map"], "source": manifest["source"],
            "verified": False, "limitations": manifest["limitations"],
        }
    }
    part = next(item for item in simulation_service.inspect_design(design)["models"] if item["ref"] == "U7")
    assert {key: part[key] for key in ("mpn", "footprint", "pins", "verified", "limitations")} == {
        key: report["device_provenance"]["U7"][key]
        for key in ("mpn", "footprint", "pins", "verified", "limitations")
    }


DIGEST = "e" * 64


def diagnostic_suite():
    """A companion bench whose corner changes a part value. The release gate never sees it."""
    bench = {
        "id": "wide", "analysis": "op",
        "sources": [{"id": "VS", "net": "VIN", "kind": "dc", "value": 3.3}],
        "probes": [{"id": "vout", "kind": "voltage", "net": "OUT"}],
        "assertions": [{"id": "wide-level", "requirement": "DIAG-1", "probe": "vout", "metric": "last", "minimum": 0.0, "maximum": 3.3}],
        "corners": [{"id": "bom", "parameters": {"R1": {"value": 2000.0}}}],
    }
    return {"testbenches": [bench], "requirements": {"DIAG-1": "Exploratory."}}


def test_inspect_tags_each_bench_and_keeps_the_release_gate_clean():
    design = base_design()
    report = simulation_service.inspect_design(design, diagnostic_spec=diagnostic_suite(), diagnostic_suite_digest=DIGEST)
    assert [(bench["id"], bench["purpose"]) for bench in report["benches"]] == [("dc", "release"), ("wide", "diagnostic")]
    assert report["defaults"] == {"bench": "dc", "corner": "nominal"}
    assert report["benches"][1]["corners"] == ["bom"]
    assert report["coverage"]["runs"] == 1
    assert report["diagnostic_suite"] == {
        "digest": DIGEST, "benches": [report["benches"][1]], "requirements": {"DIAG-1": "Exploratory."}}
    assert gate.preflight(design) == {"blockers": [], "packaged": [], "excluded_corners": []}


def test_without_a_suite_inspection_lists_release_benches_only():
    report = simulation_service.inspect_design(base_design())
    assert [bench["purpose"] for bench in report["benches"]] == ["release"]
    assert "diagnostic_suite" not in report


def test_compile_runs_release_by_default_and_names_the_diagnostic_bench():
    design, suite = base_design(), diagnostic_suite()
    release = simulation_service.compile_report(design, {}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert (release["status"], release["purpose"], release["diagnostic_suite_digest"], release["settings"]) == (
        "compiled", "release", None, {"bench": "dc", "corner": "nominal"})
    diagnostic = simulation_service.compile_report(design, {"bench": "wide", "corner": "bom"}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert (diagnostic["status"], diagnostic["purpose"], diagnostic["diagnostic_suite_digest"]) == ("compiled", "diagnostic", DIGEST)
    unnamed = simulation_service.compile_report(design, {"bench": "wide"})
    assert (unnamed["status"], unnamed["diagnostics"][-1]["code"]) == ("unavailable", "UNKNOWN_BENCH")


def test_a_companion_suite_leaves_the_release_compilation_identical():
    design, suite = base_design(), diagnostic_suite()
    alone = simulation_service.compile_report(design, {})
    with_suite = simulation_service.compile_report(design, {}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert with_suite["compiled_sha256"] == alone["compiled_sha256"]
    release = simulation_service.prepare(design, {}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert release.design["simulation_spec"]["requirements"] == {"REQ-1": "Output sits at mid-rail"}
    diagnostic = simulation_service.prepare(design, {"bench": "wide", "corner": "bom"}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert diagnostic.design["simulation_spec"]["requirements"] == {"DIAG-1": "Exploratory."}
    assert (diagnostic.purpose, diagnostic.diagnostic_suite_digest) == ("diagnostic", DIGEST)


def test_diagnostic_suite_does_not_inherit_release_assumed_requirements():
    design = base_design()
    design["simulation_spec"]["assumed_requirements"] = ["REQ-1"]
    diagnostic = simulation_service.prepare(
        design, {"bench": "wide", "corner": "bom"}, diagnostic_spec=diagnostic_suite(), diagnostic_suite_digest=DIGEST,
    )
    assert diagnostic.design["simulation_spec"]["assumed_requirements"] is None
    assert design["simulation_spec"]["assumed_requirements"] == ["REQ-1"]


@pytest.mark.parametrize("invalid", [{"testbenches": [{}]}, {"testbenches": [{"id": "dc", "analysis": "op"}]}])
def test_an_invalid_diagnostic_suite_is_an_unavailable_report_for_compile_and_run(invalid):
    design = base_design()
    compiled = simulation_service.compile_report(design, {}, diagnostic_spec=invalid, diagnostic_suite_digest=DIGEST)
    assert compiled["status"] == "unavailable"
    assert compiled["diagnostics"][-1]["code"] == "DIAGNOSTIC_SUITE"
    assert compiled["coverage"] == simulation_service.inspect_design(design)["coverage"]
    ran = simulation_service.run(design, {}, diagnostic_spec=invalid, diagnostic_suite_digest=DIGEST)
    assert ran["status"] == "unavailable"
    assert ran["diagnostics"][-1]["code"] == "DIAGNOSTIC_SUITE"


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_run_reports_the_case_it_ran():
    design, suite = base_design(), diagnostic_suite()
    release = simulation_service.run(design, {}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert (release["status"], release["purpose"], release["diagnostic_suite_digest"]) == ("simulated", "release", None)
    diagnostic = simulation_service.run(design, {"bench": "wide", "corner": "bom"}, diagnostic_spec=suite, diagnostic_suite_digest=DIGEST)
    assert (diagnostic["status"], diagnostic["purpose"], diagnostic["diagnostic_suite_digest"]) == ("simulated", "diagnostic", DIGEST)
    assert diagnostic["settings"] == {"bench": "wide", "corner": "bom"}


def characterization(design, **changes):
    """What an operator writes down after somebody has compared the model with the real part."""
    [part] = gate.preflight(design)["packaged"]
    return {"evidence": "Bench report 7", "operating_limits": LIMITS, "limitations_sha256": part["limitations_sha256"], **changes}


@pytest.mark.parametrize("record", [
    {"parameters": {"threshhold /srv/private": [0, 0.5]}}, {"operating_limits": LIMITS | {"vddgnd /srv/private": [0, 1]}},
])
def test_a_record_with_a_name_that_the_model_does_not_have_is_refused_without_repeating_it(policy, service, record):
    """A misspelled range would restrict nothing. What the operator wrote stays in the operator's file."""
    design = packaged_design()
    policy([approval(design, characterized={"U7": characterization(design, **record)})])
    assert gate.qualify_first_article(design, REVISION)["blockers"] == [
        "Characterizations with a limit or parameter that the model does not have: U7 tps389001dser. The operator has to correct the approval."]


def efuse_design():
    """The divider with the sourced TPS259535DSGR single-FET eFuse, pinned as its datasheet lists."""
    design = base_design()
    design["components"].append({
        "ref": "U1", "value": "EFUSE", "mpn": "TPS259535DSGR", "x": 3, "y": 1, "rotation": 0,
        "footprint": "Package_SON:WSON-8-1EP_2x2mm_P0.5mm_EP0.9x1.6mm",
        "pins": {"1": "DVDT", "2": "EN", "3": "VIN", "4": "VIN", "5": "VOUT", "6": "VOUT", "7": "ILIM", "8": "GND", "9": "GND"},
    })
    design["simulation_spec"]["bindings"]["U1"] = {
        "model": "efuse_qod",
        "pin_map": {"dvdt": "1", "en": "2", "in": "3", "out": "5", "qod": "6", "ilim": "7", "gnd": "8"},
        "shared_pads": {"in": ["4"], "gnd": ["9"]},
    }
    lock_bindings(design)
    return design


def test_preflight_discloses_omitted_behavior_of_a_packaged_efuse():
    [part] = gate.preflight(efuse_design())["packaged"]
    assert (part["ref"], part["omitted_behavior"]) == ("U1", OMITTED_BEHAVIOR_NOTE)


def test_preflight_combines_study_corner_and_model_disclosures_without_policy(monkeypatch):
    design = efuse_design()
    design["evidence"] = []
    design["simulation_spec"]["studies"] = [supply_study()]
    design["simulation_spec"]["testbenches"][0]["corners"] = [
        {"id": "cable", "source_resistance_ohm": {"VS": 0.12}}]
    monkeypatch.delenv(APPROVALS_ENV, raising=False)
    result = gate.preflight(design)
    assert result["excluded_studies"] == ["supply-range"]
    assert result["excluded_corners"][0]["excluded_fields"] == ["source_resistance_ohm.VS"]
    assert result["packaged"][0]["omitted_behavior"] == OMITTED_BEHAVIOR_NOTE
    assert all("approval" not in reason.lower() and "engineering review" not in reason.lower()
               and "independent characterization" not in reason.lower() for reason in result["blockers"])


def test_preflight_names_unbound_parts_in_natural_order():
    design = base_design()
    design["components"] += [{**design["components"][0], "ref": ref} for ref in ("R10", "R2A", "R3")]
    assert ("Parts without a model: R2A, R3, R10. Bind each one; declare connectors and parts without a model as a port."
            in gate.preflight(design)["blockers"])


def test_missing_characterization_temperature_is_advisory_for_production(policy, service):
    design = packaged_design(operating_limits={"vdd-gnd": [-0.3, 3.6]})
    assert gate.qualify(design, REVISION)["passed"]
    policy([approval(design)])
    assert ("Packaged models whose operating limits name no temperature: U7 tps389001dser. "
            "Add temperature_c; every characterization states it.") in gate.qualify_first_article(design, REVISION)["blockers"]


@pytest.mark.parametrize(("corners", "limits", "names"), [
    ([{"id": "hot", "temperature_c": 85}], LIMITS, "dc/hot U7"),
    ([], LIMITS | {"temperature_c": [30, 40]}, "dc U7"),
    ([{"id": "broken", "temperature_c": 85, "faults": {"U7": "open"}},
      {"id": "hot", "temperature_c": 85}], LIMITS, "dc/hot U7"),
])
def test_preflight_names_temperature_outside_limits_without_compiling(monkeypatch, corners, limits, names):
    design = packaged_design(operating_limits=limits)
    design["simulation_spec"]["testbenches"][0]["corners"] = corners
    monkeypatch.setattr(gate, "_service", lambda: pytest.fail("preflight must not compile or run"))
    row = ("Corners outside the operating temperature of a part: "
           f"{names}. Such a run gives no result; keep it in another project.")
    assert row in gate.preflight(design)["blockers"]


def test_oversized_integer_in_characterization_fails_closed(policy, service):
    design = packaged_design()
    record = characterization(design, operating_limits=LIMITS | {"sink": [0, 10**400]})
    policy([approval(design, characterized={"U7": record})])
    assert not gate.approved(design)
    assert "approval 1: characterized ranges are invalid" in gate.qualify_first_article(design, REVISION)["blockers"]
    assert "simulation: approval 1: characterized ranges are invalid" in gate.recheck_first_article(design)


@pytest.mark.parametrize("where", ["characterization", "approval"])
def test_duplicate_approval_members_fail_closed(policy, service, where):
    design = packaged_design()
    path = policy([approval(design, characterized={"U7": characterization(design)})])
    text = path.read_text()
    key = '"operating_limits":' if where == "characterization" else '"reviewer":'
    path.write_text(text.replace(key, f'{key} {{}}, {key}', 1))
    assert not gate.approved(design)
    assert "approval policy is not valid JSON or repeats a key" in gate.qualify_first_article(design, REVISION)["blockers"]
    assert "simulation: approval policy is not valid JSON or repeats a key" in gate.recheck_first_article(design)


def test_preflight_orders_part_rows_and_packaged_naturally():
    design = packaged_design()
    spec = design["simulation_spec"]
    resistor = design["components"][0]
    packaged = design["components"][-1]
    design["components"] = [{**part, "ref": ref} for ref, part in [
        ("U10", packaged), ("R10", resistor), ("U2", packaged), ("R2", resistor), ("R²", resistor),
    ]]
    spec["bindings"] = {
        "U10": copy.deepcopy(spec["bindings"]["U7"]),
        "R10": {**spec["bindings"]["R1"], "parameters": {"value": 1000}},
        "U2": copy.deepcopy(spec["bindings"]["U7"]),
        "R2": {**spec["bindings"]["R1"], "parameters": {"value": 1000}},
        "R²": {**spec["bindings"]["R1"], "parameters": {"value": 1000}},
    }
    found = gate.preflight(design)
    assert ("Passive parts whose binding sets the value: R2, R10, R². "
            "Remove it there; the value comes from the BOM.") in found["blockers"]
    assert [part["ref"] for part in found["packaged"]] == ["U2", "U10"]


def test_preflight_groups_unsupported_and_unasserted_benches():
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    design["simulation_spec"]["testbenches"] = [
        {**copy.deepcopy(bench), "id": name, "analysis": "digital", "duration_s": 1, "assertions": []}
        for name in ("first", "second")
    ]
    blockers = gate.preflight(design)["blockers"]
    assert ("Benches with a digital or mixed analysis: first, second. They cannot count for manufacturing; "
            "move such benches to the companion diagnostic suite.") in blockers
    assert ("Benches without assertions: first, second. Their coverage is unverified; "
            "state what each one has to prove.") in blockers


def test_a_characterized_packaged_part_qualifies_within_its_limits(policy, service):
    design = packaged_design()
    policy([approval(design, characterized={"U7": characterization(design)})])
    assert gate.approved(design)
    report = gate.qualify(design, REVISION)
    assert report["passed"], report["blockers"]
    [part] = report["packaged"]
    manifest = models.inspect("tps389001dser")
    assert (part["ref"], part["model"], part["version"], part["digest"]) == ("U7", "tps389001dser", "1", manifest["digest"])
    assert part["operating_limits"] == LIMITS and part["limitations"] == manifest["limitations"]
    assert "Bench report" not in json.dumps(report)  # The review package goes to people who may not read the approvals.
    assert gate.reasons(json.loads(json.dumps(report)), design, REVISION) == [] and gate.recheck(design) == []


def test_an_approval_without_a_characterization_does_not_carry_a_packaged_part(policy, service):
    design = packaged_design()
    policy([approval(design)])
    production = gate.qualify(design, REVISION)
    assert production["passed"], production["blockers"]
    assert gate.reasons(production, design, REVISION) == []
    report = gate.qualify_first_article(design, REVISION)
    assert report["passed"], report["blockers"]
    assert report["release"] == "first_article"
    assert gate.first_article_reasons(report, design, REVISION) == []
    assert gate.recheck_first_article(design) == []
    assert gate.reasons(report, design, REVISION)
    assert any("U7" in caveat and "tps389001dser" in caveat for caveat in gate.exploratory_models(design))
    policy([approval(design, compiled_sha256=["d" * 64])])
    assert not gate.qualify_first_article(design, REVISION)["passed"]
    assert gate.recheck_first_article(design)
    assert gate.first_article_reasons(report, design, REVISION)


def test_first_article_rejects_stale_failed_and_relabelled_reports(policy, service):
    design = packaged_design()
    policy([approval(design)])
    report = gate.qualify_first_article(design, REVISION)
    for mutate in (
        lambda r: r.update(release="production"),
        lambda r: r.update(revision="b" * 32),
        lambda r: r["runs"][0]["checks"][0].update(status="fail"),
        lambda r: r["runs"][0].update(compiled_sha256="d" * 64),
        lambda r: r.update(runs=[]),
    ):
        changed = copy.deepcopy(report)
        mutate(changed)
        assert gate.first_article_reasons(changed, design, REVISION)


def test_first_article_does_not_bypass_invalid_characterization_or_approval(policy, service):
    design = packaged_design()
    policy([approval(design, characterized={"U7": characterization(design, limitations_sha256="d" * 64)})])
    assert not gate.qualify_first_article(design, REVISION)["passed"]
    bad = approval(design)
    bad["models"]["U7"] = "d" * 64
    policy([bad])
    assert not gate.qualify_first_article(design, REVISION)["passed"]
    policy([])
    assert not gate.qualify_first_article(design, REVISION)["passed"]


def test_first_article_release_is_not_production_and_rechecks_compiled_digest(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])
    report = gate.qualify_first_article(design, REVISION)
    assert gate.first_article_reasons(report, design, REVISION) == []
    assert gate.reasons(report, design, REVISION)
    assert gate.first_article_reasons(gate.qualify(design, REVISION), design, REVISION)
    monkeypatch.setattr(service, "compile_report", lambda d, s: {"compiled_sha256": "d" * 64})
    assert gate.recheck_first_article(design)


@pytest.mark.parametrize(("record", "line"), [
    ({"operating_limits": LIMITS | {"vdd-gnd": [-0.3, 3.5]}}, "Operating limits that are missing or wider than the characterized ones: U7 vdd-gnd."),
    ({"operating_limits": LIMITS | {"ct-gnd": [0, 5]}}, "Operating limits that are missing or wider than the characterized ones: U7 ct-gnd."),
    ({"operating_limits": LIMITS | {"temperature_c": [22, 30]}}, "Operating limits that are missing or wider than the characterized ones: U7 temperature_c."),
    ({"parameters": {"threshold": [1.10, 1.14]}}, "Model parameters outside their characterized range: U7 threshold."),
    ({"parameters": {"threshold": [1.16, 1.20]}}, "Model parameters outside their characterized range: U7 threshold."),
    ({"limitations_sha256": "0" * 64}, "Packaged models whose warnings differ from the reviewed ones: U7 tps389001dser."),
])
def test_the_gate_holds_a_design_to_the_recorded_characterization(policy, service, record, line):
    design = packaged_design()
    policy([approval(design, characterized={"U7": characterization(design, **record)})])
    [reason] = gate.qualify_first_article(design, REVISION)["blockers"]
    assert reason.startswith(line)


def test_an_operator_may_record_more_than_the_design_uses(policy, service):
    design = packaged_design(parameters={"threshold": 1.14})
    wider = {name: [low - 1, high + 1] for name, (low, high) in LIMITS.items()}
    policy([approval(design, characterized={"U7": characterization(design, operating_limits=wider, parameters={"threshold": [1.13, 1.16]})})])
    assert gate.approved(design)


@pytest.mark.parametrize("where", ["binding", "corner"])
def test_a_changed_parameter_needs_a_characterized_range(policy, service, where):
    """The digest of a model does not cover its parameters, so an approved digest alone says nothing about them."""
    design = packaged_design(**({"parameters": {"threshold": 1.14}} if where == "binding" else {}))
    if where == "corner":
        design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "low", "parameters": {"U7": {"threshold": 1.14}}}]
    policy([approval(design, characterized={"U7": characterization(design)})])
    [reason] = gate.qualify_first_article(design, REVISION)["blockers"]
    assert reason.startswith("Model parameters outside their characterized range: U7 threshold.")
    policy([approval(design, characterized={"U7": characterization(design, parameters={"threshold": [1.14, 1.15]})})])
    assert gate.approved(design)


def test_only_values_that_a_run_uses_need_a_range(policy, service):
    """Each corner sets the threshold, so the default never runs and the evidence need not cover it."""
    design = packaged_design()
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "low", "parameters": {"U7": {"threshold": 1.14}}}]
    policy([approval(design, characterized={"U7": characterization(design, parameters={"threshold": [1.139, 1.141]})})])
    assert gate.approved(design)
    del design["simulation_spec"]["testbenches"][0]["corners"]
    policy([approval(design, characterized={"U7": characterization(design, parameters={"threshold": [1.139, 1.141]})})])
    assert not gate.approved(design)


def test_a_parameter_that_the_model_does_not_have_is_a_reason_and_no_error(policy, service):
    design = packaged_design()
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "odd", "parameters": {"U7": {"unknown": 1.0}}}]
    policy([approval(design, characterized={"U7": characterization(design)})])
    [reason] = gate.qualify_first_article(design, REVISION)["blockers"]
    assert reason.startswith("Model parameters outside their characterized range: U7 unknown.")


@pytest.mark.parametrize(("design", "line"), [
    (lambda: packaged_design("thermal_fuse", operating_limits={"fuse": [0, 1], "temperature_c": [20, 30]}),
     "Models that stand for no particular product: U7 thermal_fuse."),
    (lambda: packaged_design("fuse0466", operating_limits={"fuse": [0, 1], "temperature_c": [20, 30]}, digest=next(
        entry["digest"] for version, entry in versions("fuse0466").items() if known_fault("fuse0466", version))),
     "Packaged models with a known fault: U7 fuse0466."),
])
def test_some_packaged_models_never_qualify(policy, service, design, line):
    design = design()
    policy([approval(design, characterized={"U7": characterization(
        design, operating_limits=design["simulation_spec"]["bindings"]["U7"]["operating_limits"])})])
    [reason] = assert_blocked(design)["blockers"]
    assert reason.startswith(line)


def test_a_corner_that_breaks_a_packaged_part_never_qualifies(policy, service):
    design = packaged_design()
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "stuck", "faults": {"U7": "open"}}]
    policy([approval(design, characterized={"U7": characterization(design)})])
    [reason] = assert_blocked(design)["blockers"]
    assert reason.startswith("Corners that open or short a packaged part: dc/stuck.")


def test_a_later_correction_of_a_model_closes_the_gate_again(policy, service, monkeypatch):
    design = packaged_design()
    policy([approval(design, characterized={"U7": characterization(design)})])
    report = gate.qualify_first_article(design, REVISION)
    assert report["passed"]
    note = models.inspect("tps389001dser")["limitations"][0]
    monkeypatch.setitem(versions("tps389001dser"), "1", versions("tps389001dser")["1"] | {
        "limitation_correction": {"message": "Corrected.", "replacements": {note: "It reacts later than stated."}}})
    assert not gate.approved(design) and gate.first_article_reasons(report, design, REVISION)


def test_every_released_correction_changes_the_warnings_that_the_gate_compares():
    """The gate notices a correction by its warnings alone, so one that only adds a message would leave an old review in force."""
    corrected = [(kind, version) for kind in models.DEVICES for version, entry in versions(kind).items() if "limitation_correction" in entry]
    assert corrected
    for kind, version in corrected:
        manifest = describe(kind, version)
        assert current_limitations(manifest) != manifest["limitations"], (kind, version)


@pytest.mark.parametrize("record", [
    None, [], {"U9": {}}, {"U7": {}}, {"U7": {"evidence": ""}}, {"U7": {"limitations_sha256": "x"}}, {"U7": {"operating_limits": {"vdd-gnd": [0, 5]}}},
    {"U7": {"operating_limits": LIMITS | {"sink": [1, 0]}}}, {"U7": {"operating_limits": LIMITS | {"sink": [0, None]}}},
    {"U7": {"operating_limits": LIMITS | {"sink": [0, 1, 2]}}},
    {"U7": {"operating_limits": LIMITS | {"sink": [float("-inf"), float("inf")]}}},
    {"U7": {"parameters": {"threshold": 1.15}}}, {"U7": {"approved": True}},
])
def test_a_malformed_characterization_fails_closed(policy, service, record):
    design = packaged_design()
    if isinstance(record, dict) and record.get("U7"):
        record = {"U7": characterization(design) | record["U7"]}
    policy([approval(base_design()), approval(design, characterized=record)])
    assert not gate.approved(design)
    assert any(reason.startswith("approval 2: ") for reason in gate.qualify_first_article(design, REVISION)["blockers"])


def board_with_every_gap():
    """What a board from Lab usually lacks before anybody thinks of manufacturing."""
    design = packaged_design()
    design["evidence"] = []
    spec = design["simulation_spec"]
    del spec["bindings"]["U7"]["operating_limits"]
    spec["bindings"]["R1"]["parameters"] = {"value": 1000.0}
    [bench] = spec["testbenches"]
    [assertion] = bench["assertions"]
    del assertion["effect"]
    bench["assertions"].append({**assertion, "id": "again"})
    bench["corners"] = [{"id": "low", "parameters": {"R1": {"value": 900.0}, "R2": {"value": 900.0}}}, {"id": "weak", "source_resistance_ohm": {"VS": 5.0}}]
    return design


def test_every_gap_of_the_design_is_named_before_an_approval_exists(service):
    design = board_with_every_gap()
    gaps = [
        "Assertions without an effect: dc (2). Set each one to the analysis of its bench.",
        "Passive parts whose binding sets the value: R1. Remove it there; the value comes from the BOM.",
        "Corners that change a BOM value: dc/low. They cannot count for manufacturing; move such cases to the companion diagnostic suite.",
        ("Corners with exploratory variations: dc/weak. They cannot count for manufacturing; move such cases to the companion "
         "diagnostic suite (or declare external cable impedances as separate fixed benches for release review)."),
    ]
    assert gate.preflight(design)["blockers"] == gaps
    blockers = assert_blocked(design)["blockers"]
    assert blockers == gaps


def test_preflight_never_looks_at_the_approvals(policy, monkeypatch):
    design = packaged_design()
    policy([approval(design, characterized={"U7": characterization(design)})])
    monkeypatch.setattr(gate, "load_approvals", lambda: pytest.fail("a reader of the design learned about the approvals"))
    result = gate.preflight(design)
    assert result["blockers"] == []
    assert [part["ref"] for part in result["packaged"]] == ["U7"] and "limitations" not in result["packaged"][0]


@pytest.mark.parametrize("variation", [
    {"variations": {"R1": {"tolerance_pct": 1}}},
    {"source_resistance_ohm": {"VS": 1}},
    {"source_inductance_h": {"VS": 1e-6}},
    {"load_scale": {"load": 1.1}},
])
def test_exploratory_variations_block_even_with_matching_digest(policy, service, variation):
    design = base_design()
    if "load_scale" in variation:
        design["simulation_spec"]["testbenches"][0]["loads"] = [{"id": "load", "net": "OUT", "resistance_ohm": 1000}]
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "corner", **variation}]
    policy([approval(design)])
    assert ("Corners with exploratory variations: dc/corner. They cannot count for manufacturing; move such cases to the companion "
            "diagnostic suite (or declare external cable impedances as separate fixed benches for release review).") in (
        assert_blocked(design)["blockers"]
    )


def test_cable_corners_explain_fixed_fixture_equivalence(policy, service):
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"][0].update(value=5.25, resistance_ohm=0.12, inductance_h=700e-9)
    bench["corners"] = [
        {"id": name, "sources": {"VS": voltage}, "source_resistance_ohm": {"VS": resistance},
         "source_inductance_h": {"VS": inductance}}
        for name, voltage, resistance, inductance in (
            ("default", 5.25, 0.12, 700e-9), ("short", 5.5, 0.05, 100e-9), ("long", 5.5, 0.2, 3e-6))
    ]
    result = gate.preflight(design)
    assert len(result["blockers"]) == 1
    assert all("approval" not in reason for reason in result["blockers"])
    assert [item["corner"] for item in result["excluded_corners"]] == ["short", "long"]
    for item, resistance, inductance in zip(result["excluded_corners"], (0.05, 0.2), (100e-9, 3e-6)):
        assert item["excluded_fields"] == ["source_resistance_ohm.VS", "source_inductance_h.VS"]
        assert item["equivalent_fixed_fixture"] is True
        assert item["normalized_sources"] == [{**bench["sources"][0], "value": 5.5,
                                                "resistance_ohm": resistance, "inductance_h": inductance}]
        assert item["remediation"] == "fixed_bench_or_diagnostic_suite"
    policy([approval(design)])
    assert not gate.approved(design)
    assert gate.qualify_first_article(design, REVISION)["blockers"]


def test_fixed_cable_benches_are_eligible_but_not_automatically_approved(policy, service):
    design = base_design()
    spec = design["simulation_spec"]
    original = spec["testbenches"][0]
    spec["testbenches"] = []
    for index in range(6):
        bench = copy.deepcopy(original)
        bench["id"] = f"cable{index}"
        bench["sources"][0].update(value=5.25 + index * 0.05, resistance_ohm=0.05 + index * 0.01,
                                   inductance_h=(index + 1) * 1e-7)
        spec["testbenches"].append(bench)
    result = gate.preflight(design)
    assert result["blockers"] == []
    assert result["excluded_corners"] == []
    policy([])
    assert not gate.approved(design)


@pytest.mark.parametrize(("corner", "excluded", "fixed"), [
    ({"source_inductance_h": {"VS": 1e-6}}, ["source_inductance_h.VS"], True),
    ({"parameters": {"R1": {"value": 900}}}, ["parameters.R1.value"], False),
    ({"load_scale": {"load": 1.1}}, ["load_scale.load"], False),
    ({"variations": {"R1": {"tolerance_pct": 1}}}, ["variations.R1.tolerance_pct"], False),
])
def test_excluded_fields_and_remediation(corner, excluded, fixed):
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench["loads"] = [{"id": "load", "net": "OUT", "resistance_ohm": 1000}]
    bench["corners"] = [{"id": "case", **corner}]
    result = gate.preflight(design)
    [item] = result["excluded_corners"]
    assert item["excluded_fields"] == excluded
    assert item["equivalent_fixed_fixture"] is fixed
    assert item["remediation"] == ("fixed_bench_or_diagnostic_suite" if fixed else "diagnostic_suite")
    assert bool(item["normalized_sources"]) is fixed
    assert all("approval" not in reason for reason in result["blockers"])


def test_unchanged_load_and_source_defaults_are_not_excluded():
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"][0].update(resistance_ohm=0.12, inductance_h=700e-9)
    bench["loads"] = [{"id": "load", "net": "OUT", "resistance_ohm": 1000}]
    defaults = {"sources": {"VS": 3.3}, "source_resistance_ohm": {"VS": 0.12},
                "source_inductance_h": {"VS": 700e-9}, "load_scale": {"load": 1.0}}
    bench["corners"] = [{"id": "default", **defaults}]
    assert gate.preflight(design)["excluded_corners"] == []
    assert gate.preflight(design)["blockers"] == []
    bench["corners"].append({"id": "changed", **defaults, "load_scale": {"load": 1.1}})
    [item] = gate.preflight(design)["excluded_corners"]
    assert item["excluded_fields"] == ["load_scale.load"]
    assert set(item["unchanged_fields"]) == {"sources.VS", "source_resistance_ohm.VS", "source_inductance_h.VS"}
    assert "not flagged" in item["policy_reason"]


def test_packaged_fault_has_structured_diagnostic_remediation():
    design = packaged_design()
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "fault", "faults": {"U7": "open"}}]
    result = gate.preflight(design)
    [item] = result["excluded_corners"]
    assert item["excluded_fields"] == ["faults.U7"]
    assert item["equivalent_fixed_fixture"] is False
    assert item["normalized_sources"] == []


def test_series_lead_on_a_current_source_is_not_a_fixed_fixture(policy, service):
    design = base_design()
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"][0].update(kind="current", value=0.01)
    bench["corners"] = [{"id": "lead", "source_inductance_h": {"VS": 2e-7}}]
    result = gate.preflight(design)
    [item] = result["excluded_corners"]
    assert item["excluded_fields"] == ["source_inductance_h.VS"]
    assert item["equivalent_fixed_fixture"] is False
    assert item["normalized_sources"] == []
    assert item["remediation"] == "diagnostic_suite"
    assert result["blockers"]
    assert all("approval" not in reason for reason in result["blockers"])
    assert not gate.approved(design)
    assert item["remediation"] == "diagnostic_suite"
    assert all("approval" not in reason for reason in result["blockers"])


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
        "settings": {"bench": "dc"}, "purpose": "release", "compiled_sha256": COMPILED, "status": "simulated",
        "engine": "ngspice", "version": VERSION, "waveform_sha256": WAVE,
        "checks": [{"name": "out-level", "status": "pass", "value": 1.65, "margin": 0.35}],
        "limitations": [], "blockers": [], "passed": True,
    }]
    assert gate.reasons(report, design, REVISION) == []
    assert gate.recheck(design) == []


def test_board_only_component_needs_no_simulation_binding(policy, service):
    design = base_design()
    design["components"].append({"ref": "H1", "assembly": "board-only", "pins": {}})
    policy([approval(design)])
    report = gate.qualify(design, REVISION)
    assert report["passed"], report["blockers"]
    assert gate.reasons(report, design, REVISION) == []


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
def test_production_excludes_a_failed_exploratory_study_but_runs_the_declared_bench(policy):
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

    assert gate.preflight(design)["blockers"] == []
    automatic = gate.qualify(design, REVISION)
    assert automatic["passed"], automatic["blockers"]
    assert automatic["excluded_studies"] == ["supply-range"]
    assert [run["settings"] for run in automatic["runs"]] == [{"bench": "dc"}]
    assert gate.reasons(automatic, design, REVISION) == []
    assert gate.reasons({**automatic, "excluded_studies": []}, design, REVISION)
    assert gate.reasons({**automatic, "runs": []}, design, REVISION)

    report = gate.qualify_first_article(design, REVISION)
    assert not report["passed"]
    assert len(report["blockers"]) == 1
    assert "supply-range" in report["blockers"][0]
    assert "unsupported for qualification" in report["blockers"][0]
    assert report["runs"] == []
    assert not gate.approved(design)


def test_missing_policy_is_optional_for_production_but_not_first_article(monkeypatch, service):
    design = base_design()
    monkeypatch.delenv(APPROVALS_ENV, raising=False)
    assert not gate.approved(design)
    assert gate.qualify(design, REVISION)["passed"]
    assert gate.qualify_first_article(design, REVISION)["blockers"] == [
        "No operator approval file is configured, so no simulation counts for manufacturing yet. The operator installs it once the design is final."]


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
    assert any("P1" in caveat and "port" in caveat for caveat in gate.exploratory_models(design))
    assert gate.first_article_reasons(gate.qualify_first_article(design, REVISION), design, REVISION) == []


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
    monkeypatch.setattr(service, "run", lambda d, s, allowance=None: solver_result(compiled_sha256="d" * 64))
    assert_blocked(design)


def test_unexpected_passing_check_is_rejected(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])
    checks = [{"name": "out-level", "status": "pass", "value": 1.65, "margin": 0.35},
              {"name": "smuggled", "status": "pass"}]
    monkeypatch.setattr(service, "run", lambda d, s, allowance=None: solver_result(checks=checks))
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


def test_manufacturing_gate_names_file_blockers(tmp_path, monkeypatch):
    from tracecad import fabrication, manufacturing, qualification

    design = base_design()
    monkeypatch.setattr(qualification, "simulate", lambda *_: {"blockers": [], "passed": True})
    monkeypatch.setattr(fabrication, "prepare", lambda *_args, **_kwargs: ["file: missing board"])
    monkeypatch.setattr(fabrication, "_firmware_reasons", lambda *_, **__: [])
    result = manufacturing.qualify(tmp_path, design, "revision", [])
    [file] = [item for item in result["blockers"] if item["step"] == "manufacturing_rules"]
    assert "missing board" in file["message"]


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
    monkeypatch.setattr(service, "run", lambda d, s, allowance=None: pytest.fail("solver must not run"))
    report = gate.qualify_first_article(design, REVISION)
    assert not report["passed"]
    assert report["runs"][0]["blockers"] == ["compiled digest is not the approved digest"]


def test_a_run_that_does_not_compile_says_so(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])
    monkeypatch.setattr(service, "compile_report", lambda d, s: {"status": "unavailable"})
    assert assert_blocked(design)["blockers"] == ["Run 1: does not compile. Run this bench in Lab to see why."]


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
    monkeypatch.setattr(service, "run", lambda d, s, allowance=None: solver_result(**changes))
    assert_blocked(design)


def test_solver_exception_fails_closed(policy, service, monkeypatch):
    design = base_design()
    policy([approval(design)])

    def broken(d, s, allowance=None):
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
    assert gate.recheck_first_article(design)


def test_general_report_without_fresh_run_is_rejected_by_fabrication(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    fresh = gate.qualify(design, REVISION)
    directory = tmp_path / "artifacts"
    directory.mkdir()
    (directory / "simulation.json").write_text(json.dumps(fresh))
    reasons = fabrication.prepare(directory, design, REVISION, [])
    assert "simulation: fresh qualification report required" in reasons


def test_archived_report_must_equal_the_fresh_run(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    fresh = gate.qualify(design, REVISION)
    directory = tmp_path / "artifacts"
    directory.mkdir()
    (directory / "simulation.json").write_text(json.dumps({**fresh, "passed": True, "runs": []}))
    reasons = fabrication.prepare(directory, design, REVISION, [], report=fresh)
    assert "simulation: archived report does not match the fresh qualification run" in reasons


def test_matching_fresh_run_passes_simulation_gate(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    fresh = gate.qualify(design, REVISION)
    directory = tmp_path / "artifacts"
    directory.mkdir()
    (directory / "simulation.json").write_text(json.dumps(fresh, allow_nan=False, indent=2))
    reasons = fabrication.prepare(directory, design, REVISION, [], report=fresh)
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
    archive = folder / "files" / "manufacturing-submission.zip"
    archive.write_bytes(b"fixture")
    report = folder / "files" / "simulation.json"
    simulation = gate.qualify(design, REVISION) if archived_report is None else archived_report
    report.write_text(json.dumps(simulation, allow_nan=False, indent=2))
    firmware = jobs._firmware("project", store.revision)
    assert firmware["evaluation"]["status"] == "not-applicable"
    steps = ["checks", "simulation", "firmware", "manufacturing_rules", "review_package", "submission_package"]
    gate_record = {
        "job_id": job["id"], "status": "eligible", "revision": store.revision,
        "steps": [{"id": key, "status": "pass", "revision": store.revision} for key in steps],
        "blockers": [], "submission_files": [archive.name],
        "submission_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "simulation_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
        "firmware": firmware["evaluation"], "firmware_binding": firmware,
        "fabrication": fabrication.target_of(design),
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


def test_download_ignores_approval_revoked_during_recheck(policy, service, tmp_path, monkeypatch):
    design = base_design()
    policy([approval(design)])
    jobs, job, _, _, _ = general_download(tmp_path, design)

    def revoke_during_recheck(_design):
        policy([])
        return []

    monkeypatch.setattr(gate, "recheck", revoke_during_recheck)
    with jobs.open_submission("project", job["id"]) as submission:
        assert submission is not None


def test_package_status_ignores_revoked_operator_approval(policy, service, tmp_path, monkeypatch):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, _, _ = general_download(tmp_path, design)
    monkeypatch.setattr(gate, "recheck", lambda *_: pytest.fail("status must not compile benches"))
    assert jobs.get("project", job["id"])["gate"]["status"] == "eligible"
    policy([])
    project = {"name": "project", "history": [job["revision"]], "jobs": [job]}
    for result in (jobs.get("project", job["id"]), jobs.refreshed(project)["jobs"][0]):
        assert result["gate"]["status"] == "eligible"
        assert archive.name in result["files"]


def test_package_status_withdraws_changed_general_report(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, report, _ = general_download(tmp_path, design)
    report.write_text("{}")
    result = jobs.get("project", job["id"])
    assert result["gate"]["status"] == "blocked"
    assert archive.name not in result["files"]


def test_package_discloses_studies_outside_the_required_inventory(service, tmp_path):
    from html import unescape

    from tracecad import fabrication, manufacturing

    design = base_design()
    design["simulation_spec"]["studies"] = [supply_study()]
    result = manufacturing.qualify(tmp_path, design, REVISION, [])
    assert any(item["code"] == "excluded_study" and "supply-range" in item["message"]
               for item in result["advisories"])
    assert "supply-range" in unescape((tmp_path / fabrication.CHECKLIST).read_text())


def test_open_submission_refuses_archive_that_omits_the_declared_study_exclusion(policy, service, tmp_path):
    design = base_design()
    policy([approval(design)])
    archived_report = gate.qualify(design, REVISION)
    assert archived_report["passed"], archived_report["blockers"]

    design["simulation_spec"]["studies"] = [supply_study()]
    policy([approval(design)])
    # The old gate approved the exact design digest but recorded only its nominal bench run.
    archived_report["design_sha256"] = design_digest(design)
    jobs, job, _, _, _ = general_download(tmp_path, design, archived_report=archived_report)

    with pytest.raises(FileNotFoundError, match=r"manufacturing-submission\.zip"), jobs.open_submission("project", job["id"]):
        pass


def test_download_rejects_a_solver_version_change_alone(policy, service, tmp_path, monkeypatch):
    design = base_design()
    policy([approval(design)])
    jobs, job, archive, _, _ = general_download(tmp_path, design)
    monkeypatch.setattr(gate, "_solver_version", lambda: "ngspice-45")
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
    assert gate.qualify_first_article(design, REVISION)["passed"] is False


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
    with zipfile.ZipFile(directory / "manufacturing-review.zip") as archive:
        names = set(archive.namelist())
    assert {"board.drl", "simulation.json", "board-F_Cu.gtl", "pcb-F_Cu.svg", "design.json", "manifest.json"} <= names
    assert "secret.txt" not in names
