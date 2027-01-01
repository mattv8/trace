"""Hosted MCP, HTTP and simulation wiring for issues #164, #167, #170, #171 and #172."""

import errno
import json
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient

from tracecad import engine, field_batch
from tracecad.api import create_app
from tracecad.cli import example
from tracecad.identity import policy, tool_policy
from tracecad.identity.auth import bootstrap
from tracecad.identity.context import Principal, bind
from tracecad.identity.scoped_store import ScopedStore
from tracecad.identity.tool_policy import HOSTED_TOOLS, authorize_call
from tracecad.mcp_server import create_server
from tracecad.sim import models
from tracecad.sim import tools as simulation
from tracecad.store import Store

LMR = "lmr36510a"
LMR_V3 = "2bbcb5b69cff540779bbf223ab410e67180cb5d5ad874ae20709c0d7879aa464"
PRIVATE = f"private-{'b' * 64}"
BATCH = "/api/projects/demo/lab/fields/batch"
AUTH = {"Authorization": "Bearer secret"}
RESISTOR_SPEC = {
    "version": 1,
    "ground": "GND",
    "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
    "testbenches": [{"id": "dc", "analysis": "op"}],
}
LOADING = {
    "ref": "F1",
    "model": "fuse0466",
    "version": "2",
    "mpn": "0466",
    "observable": "i(vF1)",
    "quantity": "current",
    "steady_value": 1.2,
    "peak_value": 1.5,
    "unit": "A",
    "rating": {"min": None, "max": 1.0, "unit": "A"},
    "conditions": {"temperature_c": 25},
    "source": "Littelfuse 0466 datasheet",
    "regime": "above_continuous",
    "transient_duration_s": None,
    "message": "steady current exceeds the continuous rating",
}
RANGE = {
    "code": "PARAMETER_RANGE",
    "bench": "dc",
    "corner": "nominal",
    "ref": "U1",
    "model": LMR,
    "version": "3",
    "parameter": "vin",
    "requested": 5.5,
    "unit": "V",
    "min": 2.9,
    "typ": None,
    "max": 4.5,
    "basis": "outside_published",
    "source": "TI LMR36510A datasheet",
    "message": "requested vin is outside the published range",
}
DELAY = {
    "name": "rise",
    "status": "pass",
    "metric": "delay",
    "reference": "VIN",
    "direction": "rising",
    "reference_direction": "rising",
    "threshold": 1.5,
    "threshold_unit": "V",
    "reference_threshold": 0.5,
    "reference_threshold_unit": "V",
    "reference_threshold_inherited": False,
    "window_s": [0.0, 0.001],
    "detail": "ok",
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    def generate(design, destination, earlier_no_connects=()):
        (destination / "design.json").write_text(json.dumps(design))
        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (destination / name).write_text(name)
        return []

    monkeypatch.setattr(engine, "generate", generate)
    project = Store(tmp_path)
    project.save(
        {
            "name": "demo",
            "components": [
                {"ref": "R1", "value": "1k", "pins": {"1": "GND", "2": "VIN"},
                 "footprint": "Resistor_SMD:R_0603_1608Metric"},
                {"ref": "U1", "value": "LMR36510A", "pins": {"1": "VIN", "2": "GND"},
                 "footprint": "Package_SO:SOIC-8"},
            ],
        },
        None,
    )
    return project


def _with_spec(store, spec):
    current = store.inspect("demo")
    return store.save({**current["design"], "simulation_spec": spec}, current["revision"])["revision"]


def _lmr_spec(digest=LMR_V3):
    return {
        "version": 1,
        "ground": "GND",
        "bindings": {"U1": {"model": LMR, "pin_map": {"VIN": "1"}, "digest": digest}},
        "testbenches": [{"id": "dc", "analysis": "op"}],
    }


def _allow_only(monkeypatch, allowed=(), refused=()):
    """Stand in for the identity policy: only the named projects, and no refused capability, are granted."""
    checks = []

    def authorize(name, capability, *, archived_owner=False):
        checks.append((name, capability))
        if name not in allowed or capability in refused:
            raise PermissionError("denied")
        return "viewer"

    monkeypatch.setattr(tool_policy, "authorize", authorize)
    monkeypatch.setattr(policy, "authorize", authorize)
    return checks


def _principal():
    return bind(Principal(db="", user_id="user-1", site_role="member", source="mcp"))


def _call(server, tool, user_id=None, **arguments):
    from tests.support.mcp_helpers import unwrap_mcp_text

    async def invoke():
        if user_id is None:
            return await server.call_tool(tool, arguments)
        with bind(Principal(db="", user_id=user_id, site_role="member", source="mcp")):
            return await server.call_tool(tool, arguments)

    return unwrap_mcp_text(anyio.run(invoke))


@pytest.mark.parametrize(("status", "step_status", "qualification_status"), [
    ("queued", "pass", "pass"),
    ("running", "pass", "pass"),
    ("ready", "pass", "pass"),
    ("failed", "fail", "failed"),
    ("partial", "fail", "failed"),
])
def test_simulation_inspect_matches_hosted_review_manufacturing_gate(
    store, status, step_status, qualification_status
):
    revision = _with_spec(store, RESISTOR_SPEC)
    server = create_server(store, hosted=True)

    def reconciliation(selected):
        simulation_result = _call(server, "simulation_inspect", name="demo", revision=selected)["reconciliation"]
        review_result = _call(server, "project_review", name="demo", revision=selected)["package"][
            "simulation_reconciliation"
        ]
        assert simulation_result == review_result
        return simulation_result

    before = reconciliation(revision)
    assert before["qualification_state"] == before["qualification_status"] == "not_run"
    assert before["qualification_skipped"] == before["release_cases_total"]

    job_id = "a" * 32
    directory = store.job_dir("demo", job_id)
    directory.mkdir(parents=True)
    step = {"id": "simulation", "status": step_status, "qualification_status": qualification_status}
    if qualification_status == "failed":
        step["failed_cases"] = {"failed": 1, "total": 1, "cases": ["dc/nominal"]}
    job = {"id": job_id, "kind": "manufacturing", "revision": revision, "status": status,
           "gate": {"revision": revision, "status": "blocked", "steps": [step]}}
    (directory / "job.json").write_text(json.dumps(job))

    result = reconciliation(revision)
    if status in {"queued", "running"}:
        assert result["qualification_state"] == result["qualification_status"] == "not_run"
        assert result["qualification_skipped"] == result["release_cases_total"]
    else:
        assert result["qualification_state"] == "ran"
        assert result["qualification_status"] == qualification_status
        assert result["qualification_skipped"] == 0
        assert result["qualification_failed"] == (qualification_status == "failed")
        assert result["failed_cases"] == (["dc/nominal"] if qualification_status == "failed" else [])

    newer = _with_spec(store, RESISTOR_SPEC)
    current = reconciliation(newer)
    assert current["qualification_state"] == "not_run"
    assert reconciliation(revision) == result


def test_hosted_old_revision_reconciliation_survives_withdrawn_eligible_gate(store, monkeypatch):
    from tracecad import fabrication, jobs

    rev1 = _with_spec(store, RESISTOR_SPEC)
    job_id = "9" * 32
    directory = store.job_dir("demo", job_id)
    directory.mkdir(parents=True)
    job = {"id": job_id, "kind": "manufacturing", "revision": rev1, "status": "ready",
           "created_at": "2026-01-01", "gate": {"revision": rev1, "status": "eligible", "steps": [
               {"id": "simulation", "status": "pass", "qualification_status": "pass"}
           ]}}
    (directory / "job.json").write_text(json.dumps(job))
    rev2 = _with_spec(store, RESISTOR_SPEC)
    monkeypatch.setattr(jobs.Jobs, "_firmware", lambda *_: {})
    monkeypatch.setattr(jobs, "_complete_steps", lambda *_: True)
    monkeypatch.setattr(jobs, "target_of", lambda *_: None)
    monkeypatch.setattr(jobs.Jobs, "_current_evidence", lambda *_: True)
    monkeypatch.setattr(jobs.Jobs, "_read_general_report", lambda *_: {})
    monkeypatch.setattr(fabrication, "_simulation_reasons", lambda *_args, **_kwargs: [])
    refreshed = jobs.Jobs(store).get("demo", job_id)
    assert refreshed["gate"]["status"] == "blocked"
    assert "newer revision" in refreshed["gate"]["blockers"][0]["message"]

    server = create_server(store, hosted=True)
    for revision, state, status in ((rev2, "not_run", "not_run"), (rev1, "ran", "pass")):
        result = _call(server, "simulation_inspect", name="demo", revision=revision)["reconciliation"]
        review = _call(server, "project_review", name="demo", revision=revision)["package"]["simulation_reconciliation"]
        assert result == review
        assert result["qualification_state"] == state
        assert result["qualification_status"] == status
        assert result["qualification_skipped"] == (result["release_cases_total"] if revision == rev2 else 0)


def test_simulation_inspect_gate_reload_enforces_scoped_read(store, monkeypatch):
    revision = _with_spec(store, RESISTOR_SPEC)
    job_id = "b" * 32
    directory = store.job_dir("demo", job_id)
    directory.mkdir(parents=True)
    (directory / "job.json").write_text(json.dumps({
        "id": job_id, "revision": revision, "kind": "manufacturing", "status": "ready",
        "gate": {"revision": revision, "status": "eligible", "steps": [
            {"id": "simulation", "status": "pass", "qualification_status": "pass"}
        ]},
    }))
    checks = _allow_only(monkeypatch, allowed=("demo",))

    def no_write_inspect(*_args, **_kwargs):
        raise AssertionError("write-capable inspect called")

    monkeypatch.setattr(ScopedStore, "inspect", no_write_inspect)
    with _principal():
        result = simulation.inspect_design(ScopedStore(store), "demo", revision)
    assert result["reconciliation"]["qualification_status"] == "pass"
    assert checks.count(("demo", "read")) >= 2

    def deny_job(*_args):
        raise PermissionError("job access denied")

    monkeypatch.setattr(ScopedStore, "job_dir", deny_job)
    with _principal(), pytest.raises(PermissionError, match="denied"):
        simulation.inspect_design(ScopedStore(store), "demo", revision)


def test_hosted_newer_attempt_supersedes_completed_gate(store):
    revision = _with_spec(store, RESISTOR_SPEC)
    server = create_server(store, hosted=True)
    step = {"id": "simulation", "status": "pass", "qualification_status": "pass"}
    old_id, new_id = "d" * 32, "e" * 32
    old = {"id": old_id, "revision": revision, "kind": "manufacturing", "status": "ready",
           "created_at": "2026-01-01", "gate": {"revision": revision, "status": "blocked", "steps": [step]}}
    new = {**old, "id": new_id, "created_at": "2026-01-02", "status": "queued"}
    for job in (old, new):
        directory = store.job_dir("demo", job["id"])
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps(job))

    def compare():
        result = _call(server, "simulation_inspect", name="demo", revision=revision)["reconciliation"]
        review = _call(server, "project_review", name="demo", revision=revision)["package"]["simulation_reconciliation"]
        assert result == review
        return result

    assert compare()["qualification_status"] == "not_run"
    new["status"] = "failed"
    new["gate"] = {"revision": revision, "status": "blocked", "steps": [
        {"id": "simulation", "status": "fail", "qualification_status": "failed",
         "failed_cases": {"failed": 1, "total": 1, "cases": ["dc/nominal"]}}
    ]}
    (store.job_dir("demo", new_id) / "job.json").write_text(json.dumps(new))
    result = compare()
    assert result["qualification_state"] == "ran"
    assert result["qualification_status"] == "failed"
    assert result["failed_cases"] == ["dc/nominal"]


@pytest.mark.parametrize("content", [None, "{bad json"])
def test_hosted_missing_or_corrupt_reloaded_job_has_safe_error(store, monkeypatch, tmp_path, content):
    revision = _with_spec(store, RESISTOR_SPEC)
    job_id = "f" * 32
    directory = store.job_dir("demo", job_id)
    directory.mkdir(parents=True)
    path = directory / "job.json"
    job = {"id": job_id, "revision": revision, "kind": "manufacturing", "status": "ready"}
    path.write_text(json.dumps(job))
    original_inspect = simulation._inspect_readonly

    def inspect_then_corrupt(*args):
        project = original_inspect(*args)
        if content is None:
            path.unlink()
        else:
            path.write_text(content)
        return project

    monkeypatch.setattr(simulation, "_inspect_readonly", inspect_then_corrupt)
    server = create_server(store, hosted=True)
    with pytest.raises(Exception) as error:
        _call(server, "simulation_inspect", name="demo", revision=revision)
    assert "manufacturing gate metadata is unavailable" in str(error.value)
    assert str(tmp_path) not in str(error.value)
    assert "job.json" not in str(error.value)


@pytest.mark.parametrize("tool", ["simulation_inspect", "project_review"])
def test_hosted_unreadable_job_reload_has_safe_error(store, monkeypatch, tmp_path, tool):
    revision = _with_spec(store, RESISTOR_SPEC)
    job_id = "e" * 32
    directory = store.job_dir("demo", job_id)
    directory.mkdir(parents=True)
    path = directory / "job.json"
    path.write_text(json.dumps({
        "id": job_id, "revision": revision, "kind": "manufacturing", "status": "ready",
    }))
    inspect = store.inspect
    read_text = Path.read_text
    inspected = False

    def inspect_first(*args, **kwargs):
        nonlocal inspected
        result = inspect(*args, **kwargs)
        inspected = True
        return result

    def deny_job_read(file, *args, **kwargs):
        if inspected and file == path:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return read_text(file, *args, **kwargs)

    monkeypatch.setattr(store, "inspect", inspect_first)
    monkeypatch.setattr(Path, "read_text", deny_job_read)
    server = create_server(store, hosted=True)
    with pytest.raises(Exception) as error:
        _call(server, tool, name="demo", revision=revision)
    assert "manufacturing gate metadata is unavailable" in str(error.value)
    assert str(tmp_path) not in str(error.value)
    assert "job.json" not in str(error.value)


def test_hosted_reconciliation_keeps_lab_passes_separate_from_gate(store):
    from test_sim_gate import base_design

    from tracecad import lab_results
    from tracecad.sim import service

    current = store.inspect("demo")
    design = {**base_design(), "name": "demo"}
    design["components"] = [{**component, "footprint": "Resistor_SMD:R_0402", "mpn": "R"}
                            for component in design["components"]]
    revision = store.save(design, current["revision"])["revision"]
    compiled = service.compile_report(design, {"bench": "dc"})
    report = {"purpose": "release", "settings": {"bench": "dc"}, "status": "simulated",
              "engine": "ngspice", "compiled_sha256": compiled["compiled_sha256"],
              "models": compiled["models"], "checks": [{"name": "voltage", "status": "pass"}]}
    lab_results.remember(store, "demo", revision, "page", json.dumps(report))
    server = create_server(store, hosted=True)
    result = _call(server, "simulation_inspect", name="demo", revision=revision)["reconciliation"]
    review = _call(server, "project_review", name="demo", revision=revision)["package"]["simulation_reconciliation"]
    assert result == review
    assert result["lab_matched_pass"] == result["passing_assertions"] == 1
    assert result["qualification_state"] == result["qualification_status"] == "not_run"
    job_id = "c" * 32
    directory = store.job_dir("demo", job_id)
    directory.mkdir(parents=True)
    (directory / "job.json").write_text(json.dumps({
        "id": job_id, "revision": revision, "kind": "manufacturing", "status": "ready",
        "gate": {"revision": revision, "status": "blocked", "steps": [
            {"id": "simulation", "status": "pass", "qualification_status": "pass"}
        ]},
    }))
    result = _call(server, "simulation_inspect", name="demo", revision=revision)["reconciliation"]
    review = _call(server, "project_review", name="demo", revision=revision)["package"]["simulation_reconciliation"]
    assert result == review
    assert result["lab_matched_pass"] == result["passing_assertions"] == 1
    assert result["qualification_state"] == "ran"
    assert result["qualification_status"] == "pass"


# #167: model_inspect ACL on hosted MCP and in the default-deny map.


def test_model_inspect_by_id_needs_only_a_principal(monkeypatch):
    checks = _allow_only(monkeypatch)
    with _principal():
        authorize_call("model_inspect", {"model": LMR})
    assert checks == []


def test_model_inspect_on_a_project_requires_read_access(monkeypatch):
    checks = _allow_only(monkeypatch, allowed=("demo",))
    with _principal(), pytest.raises(PermissionError):
        authorize_call("model_inspect", {"name": "other-proj", "ref": "U1"})
    assert checks == [("other-proj", "read")]


def test_model_inspect_checks_an_empty_project_name(monkeypatch):
    checks = _allow_only(monkeypatch)
    with _principal(), pytest.raises(PermissionError):
        authorize_call("model_inspect", {"name": "", "ref": "U1"})
    assert checks == [("", "read")]


def test_model_inspect_refuses_a_non_text_project_name(monkeypatch):
    _allow_only(monkeypatch, allowed=("demo",))
    with _principal(), pytest.raises(TypeError):
        authorize_call("model_inspect", {"name": 5, "ref": "U1"})


def test_model_inspect_stays_open_without_a_project_name_on_hosted_mcp(tmp_path, monkeypatch):
    checks = _allow_only(monkeypatch)
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    assert _call(server, "model_inspect", "user-1", model=LMR)["version"] == models.inspect(LMR)["version"]
    assert checks == []


def test_model_inspect_on_hosted_mcp_refuses_an_unreadable_project(tmp_path, monkeypatch):
    _allow_only(monkeypatch, allowed=("demo",))
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    with pytest.raises(Exception, match="denied"):
        _call(server, "model_inspect", "user-1", name="other-proj", ref="U1")
    with pytest.raises(Exception, match="denied"):
        _call(server, "model_inspect", "user-1", name="", ref="U1")


# #167: model_inspect resolution by ID, digest, and project revision.


def test_model_inspect_by_id_returns_the_head_release():
    manifest = simulation.model_inspect(LMR)
    assert manifest["version"] == models.inspect(LMR)["version"]
    assert manifest["digest"] == models.inspect(LMR)["digest"]


def test_model_inspect_with_a_digest_returns_that_release_and_the_newer_version():
    manifest = simulation.model_inspect(LMR, digest=LMR_V3)
    assert manifest["version"] == "3" and manifest["digest"] == LMR_V3
    head = models.inspect(LMR)
    assert manifest["newer_version"] == {"version": head["version"], "digest": head["digest"]}
    assert manifest["release_notices"]
    assert manifest["corrected_limitations"]


def test_model_inspect_rejects_an_unavailable_digest():
    with pytest.raises(ValueError, match="unavailable"):
        simulation.model_inspect(LMR, digest="f" * 64)


def test_model_inspect_keeps_the_positional_model_call_compatible():
    assert simulation.model_inspect("resistor", hosted=True)["id"] == "resistor"


def test_model_inspect_rejects_a_model_combined_with_a_project_reference(store):
    with pytest.raises(ValueError, match="not both"):
        simulation.model_inspect(LMR, store=store, name="demo", ref="U1")


def test_model_inspect_reports_the_bound_release_after_a_model_upgrade(store):
    revision = _with_spec(store, _lmr_spec())
    manifest = simulation.model_inspect(store=store, name="demo", ref="U1", hosted=True)
    assert manifest["version"] == "3" and manifest["digest"] == LMR_V3
    assert manifest["newer_version"]["version"] == models.inspect(LMR)["version"]
    assert manifest["binding"]["project"] == "demo"
    assert manifest["binding"]["revision"] == revision
    assert manifest["binding"]["ref"] == "U1"
    assert manifest["binding"]["pinned"] is True
    assert manifest["binding"]["digest"] == LMR_V3


def test_model_inspect_project_lookup_rejects_a_caller_digest(store):
    _with_spec(store, _lmr_spec())
    with pytest.raises(ValueError, match="cannot be combined"):
        simulation.model_inspect(store=store, name="demo", ref="U1", digest=LMR_V3)
    with pytest.raises(ValueError, match="cannot be combined"):
        simulation.model_inspect(store=store, name="demo", ref="U1", digest=models.inspect(LMR)["digest"])
    assert simulation.model_inspect(store=store, name="demo", ref="U1")["version"] == "3"


def test_redaction_keeps_division_and_removes_absolute_paths():
    arithmetic = "limit = (10.3 - VBR) / 19.399 and ct_threshold / ct_current"
    assert simulation._safe(arithmetic) == arithmetic
    assert simulation._safe("opened /srv/private/key, /etc/passwd or /tmp/foo") == "opened [path] [path] or [path]"


@pytest.mark.parametrize("model", ["smf6_0a_tsc", "tps389001dser"])
def test_packaged_manifests_keep_division_text_and_no_spice(model):
    raw = json.loads(json.dumps(models.inspect(model)))
    assert " / " in json.dumps(raw)
    shown = simulation.model_inspect(model)
    assert shown == raw
    assert ".subckt" not in json.dumps(shown)


def test_model_inspect_project_reference_needs_a_name_ref_and_binding(store):
    _with_spec(store, _lmr_spec())
    with pytest.raises(ValueError, match="project name and component ref are required"):
        simulation.model_inspect(store=store, name="demo", ref="  ")
    with pytest.raises(ValueError, match="no simulation binding for U9"):
        simulation.model_inspect(store=store, name="demo", ref="U9")


def test_hosted_model_inspect_refuses_private_models_by_id_and_binding(store):
    with pytest.raises(ValueError, match="hosted"):
        simulation.model_inspect(PRIVATE, hosted=True)
    private = {"U1": {"model": PRIVATE, "pin_map": {"VIN": "1"}}}
    _with_spec(store, {**_lmr_spec(), "bindings": private})
    with pytest.raises(ValueError, match="hosted"):
        simulation.model_inspect(store=store, name="demo", ref="U1", hosted=True)


# #164: hosted model_bind of the Taiwan Semiconductor SMF6.0A needs its manufacturer.


def test_hosted_model_bind_requires_the_smf6_manufacturer(store):
    current = store.inspect("demo")
    revision = store.save({**current["design"], "components": [
        *current["design"]["components"],
        {"ref": "D1", "value": "SMF6.0A", "mpn": "SMF6.0A", "footprint": "Diode_SMD:D_SOD-123F",
         "pins": {"1": "VIN", "2": "GND"}},
    ]}, current["revision"])["revision"]
    server = create_server(store, hosted=True)
    binding = {"model": "smf6_0a_tsc", "pin_map": {"a": "2", "k": "1"}}
    with pytest.raises(Exception, match="manufacturer is required"):
        _call(server, "model_bind", name="demo", expected=revision, ref="D1", binding=binding)
    bound = _call(server, "model_bind", name="demo", expected=revision, ref="D1",
                  binding={**binding, "manufacturer": "Taiwan Semiconductor"})
    assert bound["digest"] == models.inspect("smf6_0a_tsc")["digest"]
    assert store.inspect("demo")["design"]["simulation_spec"]["bindings"]["D1"]["digest"] == bound["digest"]


# #170: simulation_inspect attaches the release reconciliation.


def test_simulation_inspect_attaches_the_release_reconciliation(store):
    revision = _with_spec(store, RESISTOR_SPEC)
    result = simulation.inspect_design(store, "demo", hosted=True)
    reconciliation = result["reconciliation"]
    assert reconciliation["revision"] == revision
    assert reconciliation["operator_policy_state"] in {"configured", "missing", "invalid"}
    assert reconciliation["qualification_state"] == "not_run"


# #171 / #166 / #168: summaries keep device loading, range diagnostics and delay crossings.


def _report(**extra):
    return {
        "status": "pass",
        "engine": "ngspice",
        "version": "44",
        "axis": "s",
        "x": [0.0, 1.0],
        "settings": {"bench": "dc"},
        "traces": [{"name": "VOUT", "unit": "V", "values": [0.0, 1.0]}],
        "checks": [{"name": "low", "status": "pass", "detail": "ok"}],
        "diagnostics": [],
        "waveform_sha256": "c" * 64,
        "compiled_sha256": "d" * 64,
        **extra,
    }


def test_submit_and_result_keep_device_loading_and_range_diagnostics(store):
    revision = _with_spec(store, RESISTOR_SPEC)
    stored = simulation.persist_submission(store, "demo", revision, {"bench": "dc"},
                                           _report(device_loading=[LOADING], diagnostics=[RANGE]))
    read = simulation.read_result(store, "demo", stored["id"])
    assert read["device_loading"] == [LOADING]
    assert read["diagnostics"] == [RANGE]


def test_oversized_device_loading_keeps_overloads_first_and_still_stores(store):
    revision = _with_spec(store, RESISTOR_SPEC)
    within = [{**LOADING, "ref": f"W{index}", "regime": "within_continuous", "message": "y" * 900}
              for index in range(10)]
    overloads = [{**LOADING, "ref": f"F{index}", "message": "x" * 900} for index in range(490)]
    stored = simulation.persist_submission(store, "demo", revision, {"bench": "dc"},
                                           _report(device_loading=within + overloads))
    read = simulation.read_result(store, "demo", stored["id"])
    assert len(read["device_loading"]) == 32
    assert read["device_loading_omitted"] == 468
    assert {entry["regime"] for entry in read["device_loading"]} == {"above_continuous"}
    assert stored["device_loading_omitted"] == 468


def test_result_keeps_delay_crossing_settings(store):
    revision = _with_spec(store, RESISTOR_SPEC)
    stored = simulation.persist_submission(store, "demo", revision, {"bench": "dc"},
                                           _report(checks=[DELAY]))
    check = simulation.read_result(store, "demo", stored["id"])["checks"][0]
    assert check["window_s"] == [0.0, 0.001]
    assert check["reference_threshold"] == 0.5
    assert check["reference_threshold_inherited"] is False


def test_compare_shows_device_loading_advisories_only_when_a_side_reports_them(store):
    revision = _with_spec(store, RESISTOR_SPEC)
    plain = simulation.persist_submission(store, "demo", revision, {"bench": "dc"}, _report())
    loaded = simulation.persist_submission(store, "demo", revision, {"bench": "dc"},
                                           _report(device_loading=[LOADING]))
    assert "loading_advisories" not in simulation.compare(store, "demo", plain["id"], plain["id"])
    changed = simulation.compare(store, "demo", plain["id"], loaded["id"])
    assert changed["loading_advisories"]["before"] == []
    assert changed["loading_advisories"]["after"] == [{
        "ref": "F1", "model": "fuse0466", "regime": "above_continuous",
        "steady_value": 1.2, "peak_value": 1.5, "unit": "A", "rating": {"min": None, "max": 1.0, "unit": "A"},
    }]


# #172: lab_fields_batch needs run; lab_fields_batch_status needs read.


def test_batch_capabilities_are_declared_in_the_default_deny_map():
    assert HOSTED_TOOLS["lab_fields_batch"] == "run"
    assert HOSTED_TOOLS["lab_fields_batch_status"] == "read"


def test_hosted_batch_submission_needs_run_and_status_needs_read(tmp_path, monkeypatch):
    calls = []

    def submit(store, name, results=None, *, batch_id=None, options=None):
        calls.append((name, results, batch_id, options))
        return {"id": "b" * 32, "status": "running"}

    monkeypatch.setattr(field_batch, "submit_or_resume", submit)
    monkeypatch.setattr(field_batch, "status", lambda store, name, batch_id: {"id": batch_id, "status": "completed"})
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    checks = _allow_only(monkeypatch, allowed=("demo",), refused=("run",))
    with pytest.raises(Exception, match="denied"):
        _call(server, "lab_fields_batch", "viewer-1", name="demo", results=["a" * 64])
    assert calls == []
    assert _call(server, "lab_fields_batch_status", "viewer-1", name="demo", batch_id="b" * 32) == {
        "id": "b" * 32, "status": "completed"}
    assert ("demo", "run") in checks and ("demo", "read") in checks
    _allow_only(monkeypatch, allowed=("demo",))
    assert _call(server, "lab_fields_batch", "editor-1", name="demo", results=["a" * 64],
                 options={"detail": "standard"})["status"] == "running"
    assert calls == [("demo", ["a" * 64], None, {"detail": "standard"})]


def _token_client(store):
    return TestClient(create_app(store, "secret"), base_url="http://localhost")


@pytest.mark.parametrize("body", [
    {"results": "a" * 64},
    {"results": [["a" * 64]]},
    {"results": ["a" * 64], "options": ["detail"]},
    {"results": ["a" * 64], "extra": 1},
    {"batch_id": []},
    {"batch_id": {}},
    {"batch_id": "bad"},
    {"batch_id": "A" * 32},
])
def test_http_batch_refuses_mistyped_fields_before_storage(store, monkeypatch, body):
    calls = []
    monkeypatch.setattr(field_batch, "submit_or_resume", lambda *args, **kwargs: calls.append(args) or {})
    assert _token_client(store).post(BATCH, json=body, headers=AUTH).status_code == 400
    assert calls == []


def test_http_batch_rejects_bad_content_through_the_real_validation(store):
    client = _token_client(store)
    for body in ({"results": []}, {"results": ["not-a-digest"]}, {"results": ["a" * 64], "options": {"detail": 7}}):
        assert client.post(BATCH, json=body, headers=AUTH).status_code == 400


def test_http_batch_caps_the_raw_body(store, monkeypatch):
    calls = []
    monkeypatch.setattr(field_batch, "submit_or_resume", lambda *args, **kwargs: calls.append(args) or {})
    oversized = {"results": ["a" * 64], "options": {"pad": "x" * 70000}}
    assert _token_client(store).post(BATCH, json=oversized, headers=AUTH).status_code == 413
    assert calls == []


def test_http_batch_forwards_a_valid_submission(store, monkeypatch):
    calls = []

    def submit(store_, name, results=None, *, batch_id=None, options=None):
        calls.append((name, results, batch_id, options))
        return {"id": "b" * 32, "status": "running"}

    monkeypatch.setattr(field_batch, "submit_or_resume", submit)
    response = _token_client(store).post(BATCH, json={"results": ["a" * 64], "options": {"detail": "standard"}},
                                         headers=AUTH)
    assert response.status_code == 200 and response.json()["id"] == "b" * 32
    assert calls == [("demo", ["a" * 64], None, {"detail": "standard"})]


def test_http_batch_status_maps_unknown_and_malformed_ids_to_not_found(store, monkeypatch):
    client = _token_client(store)
    assert client.get(f"{BATCH}/not-an-id", headers=AUTH).status_code == 404
    assert client.get(f"{BATCH}/{'c' * 32}", headers=AUTH).status_code == 404
    monkeypatch.setattr(field_batch, "status", lambda store_, name, batch_id: {"id": batch_id, "status": "completed"})
    assert client.get(f"{BATCH}/{'c' * 32}", headers=AUTH).json() == {"id": "c" * 32, "status": "completed"}


def test_http_batch_permissions_follow_run_and_read(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "a synthetic test password"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    project_store = Store(tmp_path)
    app = create_app(project_store, None, identity_db=identity_db)
    owner, viewer, editor = [TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
                             for _ in range(3)]
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).is_success
    head = owner.post("/api/snapshots", json={"design": example("led-circuit"), "expected": None}).json()["revision"]
    assert head
    for client, email, role in ((viewer, "viewer@example.org", "viewer"), (editor, "editor@example.org", "editor")):
        invite = owner.post("/api/admin/invitations", json={"email": email}).json()
        assert client.post("/api/auth/accept", json={
            "token": invite["token"], "password": password, "display_name": role}).is_success
        assert client.post("/api/auth/login", json={"email": email, "password": password}).is_success
        assert owner.post("/api/projects/led-circuit/members", json={"email": email, "role": role}).is_success
    batch = "/api/projects/led-circuit/lab/fields/batch"
    assert viewer.post(batch, json={"results": ["a" * 64]}).status_code == 403
    assert editor.post(batch, json={"results": []}).status_code == 400
    from tracecad import field_store

    batch_id = "b" * 32
    with field_store.transaction(project_store, "led-circuit") as db:
        field_batch._tables(db)
        db.execute("INSERT INTO field_batches VALUES (?, ?, ?, ?)", (batch_id, 0, 0, "{}"))
        db.execute("INSERT INTO field_batch_items (batch_id, ordinal, result) VALUES (?, ?, ?)",
                   (batch_id, 0, "a" * 64))
    for member in (viewer, editor):
        response = member.get(f"{batch}/{batch_id}")
        assert response.status_code == 200
        assert response.json()["id"] == batch_id
    missing = f"{batch}/{'c' * 32}"
    assert viewer.get(missing).status_code == 404
    assert editor.get(missing).status_code == 404
    outsider = TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
    invite = owner.post("/api/admin/invitations", json={"email": "outsider@example.org"}).json()
    assert outsider.post("/api/auth/accept", json={
        "token": invite["token"], "password": password, "display_name": "Outsider"}).is_success
    assert outsider.post("/api/auth/login", json={"email": "outsider@example.org", "password": password}).is_success
    assert outsider.post(batch, json={"results": ["a" * 64]}).status_code == 404  # Strangers see no project.
    assert outsider.get(missing).status_code == 404
    assert outsider.get(f"{batch}/{batch_id}").status_code == 404
