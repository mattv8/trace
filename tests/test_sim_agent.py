import copy
import json
import shutil

import pytest
from lab_submit import submit
from test_sim_gate import base_design
from test_sim_gate import diagnostic_suite as companion_suite

from tracecad import git_tracking, lab, lab_results
from tracecad.cli import example
from tracecad.identity import db, policy
from tracecad.identity.scoped_store import ScopedStore
from tracecad.lab_reconciliation import reconcile_release_simulation
from tracecad.sim import devices, service, tools
from tracecad.sim import diagnostic_suite as suites
from tracecad.store import Store


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_amplifier_compare_across_revisions(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    spec = design.pop("simulation_spec")
    initial = store.save(design, None)["revision"]
    applied = tools.testbench_apply(store, "amplifier", initial, spec)["revision"]
    settings = {"bench": "operating-point", "corner": "nominal"}
    before = submit(store, "amplifier", applied, settings)
    assert before["status"] == "simulated"
    design = store.inspect("amplifier", applied)["design"]
    next(part for part in design["components"] if part["ref"] == "R2")["value"] = "1k"
    revised = store.save(design, applied)["revision"]
    after = submit(store, "amplifier", revised, settings)
    assert after["status"] == "simulated"
    result = tools.compare(store, "amplifier", before["id"], after["id"], applied, revised)
    assert result["same_waveform"] is False
    assert result["before"]["settings"] == settings == result["after"]["settings"]
    assert result["changed_baselines"] == []
    delta = result["measurement_deltas"][0]
    assert delta["name"] == "output-near-three" and delta["unit"] == "V"
    assert delta["value_delta"] < -0.9
    assert delta["margin_delta"] < -0.9
    assert result["changed_checks"][0]["after"] == "fail"
    assert "deck" not in str(result).lower()


def test_compare_missing_digests_and_changed_baselines(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    initial = store.save(design, None)["revision"]
    changed = copy.deepcopy(design)
    changed["simulation_spec"]["testbenches"][0]["assertions"][0]["minimum"] = 2.0
    revised = store.save(changed, initial)["revision"]
    check = {"name": "output-near-three", "status": "pass", "unit": "V", "value": 3.0, "margin": 0.05}
    settings = {"bench": "operating-point", "corner": "nominal"}
    left = {"revision": initial, "settings": settings, "checks": [check]}
    right = {"revision": revised, "settings": settings, "checks": [check]}
    a = tools._persist(store, "amplifier", initial, left)
    b = tools._persist(store, "amplifier", revised, right)
    result = tools.compare(store, "amplifier", a, b, initial, revised)
    assert result["same_waveform"] is False
    assert result["measurement_deltas"] == []
    assert result["changed_baselines"] == [{"name": "output-near-three", "fields": ["minimum"]}]


def test_compare_detects_changed_assumption(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    design["simulation_spec"].pop("assumed_requirements", None)
    initial = store.save(design, None)["revision"]
    changed = copy.deepcopy(design)
    changed["simulation_spec"]["assumed_requirements"] = ["nominal-output"]
    revised = store.save(changed, initial)["revision"]
    settings = {"bench": "operating-point", "corner": "nominal"}
    a = tools._persist(store, "amplifier", initial, {"revision": initial, "settings": settings})
    b = tools._persist(store, "amplifier", revised, {"revision": revised, "settings": settings})
    result = tools.compare(store, "amplifier", a, b, initial, revised)
    assert {"name": "output-near-three", "fields": ["assumed"]} in result["changed_baselines"]


def test_compare_rejects_incompatible_units_and_reports_settings(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    revision = store.save(design, None)["revision"]
    check = {"name": "output-near-three", "status": "pass", "unit": "V", "value": 3.0}
    left = {"revision": revision, "settings": {"bench": "operating-point", "corner": "nominal"},
            "checks": [check], "waveform_sha256": "a" * 64}
    right = {**left, "settings": {"bench": "operating-point", "corner": "saturation"},
             "checks": [{**check, "unit": "A", "value": 4.0}]}
    a = tools._persist(store, "amplifier", revision, left)
    b = tools._persist(store, "amplifier", revision, right)
    result = tools.compare(store, "amplifier", a, b, revision, revision)
    assert result["same_waveform"] is True
    assert result["before"]["settings"]["corner"] == "nominal"
    assert result["after"]["settings"]["corner"] == "saturation"
    assert result["measurement_deltas"] == []


def companion_project(tmp_path):
    """A release bench and a companion diagnostic bench on one revision, with the suite's digest."""
    store = Store(tmp_path)
    design = base_design()
    for part in design["components"]:
        part.update(footprint="Resistor_SMD:R_0603_1608Metric", mpn="RC0603FR-071KL")
    revision = store.save(design, None)["revision"]
    saved = suites.apply(store, "divider", revision, companion_suite())
    return store, revision, saved


def test_inspect_and_compile_tell_the_companion_bench_apart(tmp_path):
    store, revision, saved = companion_project(tmp_path)
    inspected = tools.inspect_design(store, "divider", revision)
    assert [(bench["id"], bench["purpose"]) for bench in inspected["benches"]] == [("dc", "release"), ("wide", "diagnostic")]
    assert inspected["diagnostic_suite"]["digest"] == saved["digest"]
    diagnostic = tools.compile_design(store, "divider", revision, {"bench": "wide"})
    assert diagnostic["status"] == "compiled"
    assert diagnostic["purpose"] == "diagnostic" and diagnostic["diagnostic_suite_digest"] == saved["digest"]
    assert diagnostic["settings"] == {"bench": "wide"}
    release = tools.compile_design(store, "divider", revision, {"bench": "dc"})
    assert release["purpose"] == "release" and release["diagnostic_suite_digest"] is None
    assert release["settings"]["bench"] == "dc"


def test_compare_judges_a_diagnostic_result_by_its_pinned_snapshot(tmp_path):
    store, revision, saved = companion_project(tmp_path)
    settings = {"bench": "wide", "corner": "bom"}
    check = {"name": "wide-level", "status": "pass", "unit": "V", "value": 2.0, "margin": 0.5}
    report = {"status": "pass", "settings": settings, "checks": [check], "x": [], "purpose": "diagnostic",
              "diagnostic_suite_digest": saved["digest"]}
    before = tools.persist_submission(store, "divider", revision, settings, report)["id"]
    edited = {"testbenches": [{**companion_suite()["testbenches"][0], "assertions": [
        {**companion_suite()["testbenches"][0]["assertions"][0], "maximum": 2.5}]}],
        "requirements": companion_suite()["requirements"]}
    newer = suites.apply(store, "divider", revision, edited, saved["digest"])
    assert newer["digest"] != saved["digest"]
    assert suites.current(store, "divider", revision)["digest"] == newer["digest"]
    # The old result still names the snapshot it was judged with, so the edit shows only against a result pinned to the new one.
    moved = {**report, "diagnostic_suite_digest": newer["digest"]}
    after = tools.persist_submission(store, "divider", revision, settings, moved)["id"]
    changed = tools.compare(store, "divider", before, after, revision, revision)
    assert changed["changed_baselines"] == [{"name": "wide-level", "fields": ["maximum"]}]
    assert changed["before"]["diagnostic_suite_digest"] == saved["digest"]
    assert changed["after"]["diagnostic_suite_digest"] == newer["digest"]


def test_a_packaged_device_summary_is_bounded_and_has_no_limitations(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    design.pop("simulation_spec")
    revision = store.save(design, None)["revision"]
    binding = {"model": "tlv803ea29dckr", "version": "1", "digest": "d" * 64, "mpn": "TLV803EA29DCKR",
               "footprint": "SOT-23-5", "pins": {"VDD": "1", "GND": "2", "RESET": "3"}, "source": "datasheet",
               "verified": False, "limitations": ["Limitation text. " * 60]}
    provenance = {f"U{index}": binding for index in range(512)}
    report = {"status": "pass", "settings": {"bench": "b", "corner": "c"}, "checks": [], "x": [],
              "device_provenance": provenance}
    record = tools.persist_submission(store, "amplifier", revision, {"bench": "b", "corner": "c"}, report)
    stored = tools.read_result(store, "amplifier", record["id"], revision)
    assert set(stored["device_provenance"]["U0"]) == {"model", "version", "digest", "mpn", "footprint", "pins", "source", "verified"}
    assert len(json.dumps(stored["device_provenance"])) < tools.MAX_RECORD_BYTES  # 512 bindings fit; limitation text would not.
    assert stored["lab_result"] is None


def test_a_stored_summary_without_lab_result_reads_with_none(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    design.pop("simulation_spec")
    revision = store.save(design, None)["revision"]
    legacy = {"status": "pass", "revision": revision, "settings": {"bench": "b", "corner": "c"}, "checks": []}
    result_id = tools._persist(store, "amplifier", revision, legacy)
    record = tools.read_result(store, "amplifier", result_id, revision)
    assert record["lab_result"] is None
    assert record["id"] == result_id
    assert "lab_result" not in legacy


def test_persisted_summary_names_its_lab_result_and_keeps_request_settings(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    design.pop("simulation_spec")
    revision = store.save(design, None)["revision"]
    resolved = {"bench": "b", "corner": "nominal"}
    report = {"status": "pass", "settings": resolved, "checks": [], "x": []}
    named = tools.persist_submission(store, "amplifier", revision, {"bench": "b"}, report, lab_result="f" * 64)
    assert named["settings"] == {"bench": "b"}
    assert tools.read_result(store, "amplifier", named["id"], revision)["lab_result"] == "f" * 64
    unnamed = tools.persist_submission(store, "amplifier", revision, {"bench": "b"}, report)
    assert unnamed["lab_result"] is None and unnamed["id"] != named["id"]


def test_empty_device_provenance_is_omitted_from_stored_summary(tmp_path):
    store, revision, _ = companion_project(tmp_path)
    record = tools.persist_submission(store, "divider", revision, {"bench": "dc"}, {"device_provenance": {}})
    assert "device_provenance" not in tools.read_result(store, "divider", record["id"], revision)


def test_compare_rejects_missing_diagnostic_snapshot(tmp_path):
    store, revision, saved = companion_project(tmp_path)
    report = {"purpose": "diagnostic", "diagnostic_suite_digest": saved["digest"]}
    record = tools.persist_submission(store, "divider", revision, {"bench": "wide"}, report)
    (store.diagnostic_suites_dir("divider") / "snapshots" / f'{saved["digest"]}.json').unlink()
    with pytest.raises(ValueError, match="diagnostic suite snapshot not found"):
        tools.compare(store, "divider", record["id"], record["id"], revision, revision)


def test_compare_rejects_diagnostic_snapshot_of_another_revision(tmp_path):
    store, revision, saved = companion_project(tmp_path)
    design = store.inspect("divider", revision)["design"]
    design["components"][0]["value"] = "2k"
    other_revision = store.save(design, revision)["revision"]
    report = {"purpose": "diagnostic", "diagnostic_suite_digest": saved["digest"]}
    record = tools.persist_submission(store, "divider", other_revision, {"bench": "wide"}, report)
    with pytest.raises(ValueError, match="diagnostic suite snapshot does not match revision"):
        tools.compare(store, "divider", record["id"], record["id"], other_revision, other_revision)


def test_large_device_report_uses_compact_provenance(tmp_path):
    store, revision, _ = companion_project(tmp_path)
    model = devices.describe("lmr36510a_switching", "1")
    models = {f"U{i}": model for i in range(220)}
    provenance = {
        ref: {"model": model["id"], "version": model["version"], "digest": "a" * 64,
              "mpn": model["mpn"], "footprint": model["footprint"], "pins": model["pin_map"],
              "source": model["source"], "verified": model["verified"]}
        for ref in models
    }
    report = {"diagnostics": service._release_notices(models), "device_provenance": provenance}
    record = tools.persist_submission(store, "divider", revision, {"bench": "dc"}, report)
    assert set(record["device_provenance"]["U0"]) == set(tools.COMPACT_PROVENANCE_KEYS)
    assert len(tools._canonical_bytes({key: value for key, value in record.items() if key != "id"})) <= tools.MAX_RECORD_BYTES


@pytest.mark.parametrize("oversized", [False, True])
def test_provenance_never_makes_a_storable_base_too_large(tmp_path, oversized):
    store, revision, _ = companion_project(tmp_path)
    base = {"revision": revision, "settings": {"bench": "dc"}, "lab_result": None,
            "traces": [], "points": 0, "checks": []}
    while len(tools._canonical_bytes(base)) < tools.MAX_RECORD_BYTES - 1000:
        base["checks"].append({"text": "x" * 900})
    base["checks"].append({"text": ""})
    remaining = tools.MAX_RECORD_BYTES - len(tools._canonical_bytes(base)) - 5
    base["checks"][-1]["text"] = "x" * remaining
    if oversized:
        base["checks"].append({"text": "overflow"})
    report = {"checks": base["checks"], "device_provenance": {"U1": {"model": "device", "digest": "a" * 64}}}
    if oversized:
        with pytest.raises(ValueError, match="simulation result is too large to store"):
            tools.persist_submission(store, "divider", revision, {"bench": "dc"}, report)
    else:
        record = tools.persist_submission(store, "divider", revision, {"bench": "dc"}, report)
        assert "device_provenance" not in record


@pytest.mark.parametrize("mixed", [False, True])
def test_private_device_provenance_is_never_published(tmp_path, mixed):
    store, revision, _ = companion_project(tmp_path)
    provenance = {"private-ref": {"model": "private-" + "a" * 64, "source": "operator-secret"},
                  "flagged-ref": {"model": "other", "private": True, "source": "operator-secret"}}
    if mixed:
        provenance["U1"] = {"model": "tlv803ea29dckr", "source": "built-in"}
    record = tools.persist_submission(store, "divider", revision, {"bench": "dc"}, {"device_provenance": provenance})
    assert "operator-secret" not in json.dumps(record)
    assert set(record.get("device_provenance", {})) == ({"U1"} if mixed else set())


def test_scoped_simulation_reads_do_not_recover_pending_audits(tmp_path, monkeypatch):
    store, revision, saved = companion_project(tmp_path)
    scoped = ScopedStore(store)
    original_connect = db.connect
    def readonly_connect(*args, **kwargs):
        if kwargs.get("write"):
            pytest.fail("read-only simulation must not open a write transaction")
        return original_connect(*args, **kwargs)
    monkeypatch.setattr(db, "connect", readonly_connect)
    monkeypatch.setattr("tracecad.identity.scoped_store.connect", readonly_connect)
    calls = []
    monkeypatch.setattr(policy, "authorize", lambda name, role: calls.append((name, role)))
    pending = store.diagnostic_suites_dir("divider") / "audit-pending" / "pending.json"
    pending.parent.mkdir(exist_ok=True)
    pending.write_text('{"pending": true}')
    report = {"purpose": "diagnostic", "diagnostic_suite_digest": saved["digest"]}
    record = tools.persist_submission(store, "divider", revision, {"bench": "wide"}, report)
    release = tools.persist_submission(store, "divider", revision, {"bench": "dc"}, {})
    design = store.inspect("divider", revision)["design"]
    older = {"purpose": "release", "settings": {"bench": "dc"}, "status": "simulated", "engine": "ngspice",
             "checks": [{"name": "voltage", "status": "pass"}]}
    seeded = lab_results.remember(store, "divider", revision, "page", json.dumps(older))
    job_id = "a" * 32
    directory = store.job_dir("divider", job_id)
    directory.mkdir(parents=True)
    (directory / "job.json").write_text(json.dumps({
        "id": job_id, "revision": revision, "kind": "manufacturing", "status": "ready",
        "gate": {"revision": revision, "status": "eligible", "steps": [
            {"id": "simulation", "status": "pass", "qualification_status": "pass"}
        ]},
    }))
    reconciliation = tools.inspect_design(scoped, "divider", revision)["reconciliation"]
    assert reconciliation["qualification_state"] == "ran"
    assert reconciliation["qualification_status"] == "pass"
    tools.compile_design(scoped, "divider", revision, {"bench": "wide"})
    tools.read_result(scoped, "divider", record["id"], revision)
    tools.compare(scoped, "divider", record["id"], record["id"], revision, revision)
    tools.compare(scoped, "divider", release["id"], release["id"], revision, revision)
    lab.inspect_lab(scoped, "divider", revision)
    git_tracking.snapshot_manifest(scoped, "divider", revision)
    assert lab_results.get_result(scoped, "divider", seeded)["id"] == seeded
    reconciled = reconcile_release_simulation(scoped, "divider", design, revision)
    assert reconciled["lab_results_available"] is True
    assert calls and all(call == ("divider", "read") for call in calls)
    assert pending.read_text() == '{"pending": true}'
    def deny(name, role):
        raise PermissionError("read denied")
    monkeypatch.setattr(policy, "authorize", deny)
    for operation in (
        lambda: tools.inspect_design(scoped, "divider", revision),
        lambda: tools.compile_design(scoped, "divider", revision, {"bench": "wide"}),
        lambda: tools.compare(scoped, "divider", record["id"], record["id"], revision, revision),
    ):
        with pytest.raises(PermissionError, match="read denied"):
            operation()


def test_hosted_lab_entrypoints_do_not_settle_pending_audits(tmp_path, monkeypatch):
    import anyio
    from fastapi.testclient import TestClient

    from tracecad.api import create_app
    from tracecad.identity import scoped_store, tool_policy
    from tracecad.identity.context import Principal, bind
    from tracecad.mcp_server import create_server

    store, revision, _ = companion_project(tmp_path)
    scoped = ScopedStore(store)
    pending = store.diagnostic_suites_dir("divider") / "audit-pending" / "pending.json"
    pending.parent.mkdir(exist_ok=True)
    pending.write_text('{"pending": true}')
    calls = []
    def authorize(name, role):
        calls.append((name, role))
    monkeypatch.setattr(policy, "authorize", authorize)
    monkeypatch.setattr(tool_policy, "authorize", authorize)
    original_connect = db.connect

    def readonly_connect(*args, **kwargs):
        if kwargs.get("write"):
            pytest.fail("lab read must not open a write transaction")
        return original_connect(*args, **kwargs)

    monkeypatch.setattr(db, "connect", readonly_connect)
    monkeypatch.setattr(scoped_store, "connect", readonly_connect)
    server = create_server(scoped, hosted=True)
    client = TestClient(create_app(scoped, None), base_url="http://localhost")
    principal = Principal(db="unused", user_id="viewer", site_role="member", source="mcp")

    async def call():
        return await server.call_tool("lab_inspect", {"name": "divider", "revision": revision})

    with bind(principal):
        result = anyio.run(call)
        payload = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
        assert payload["revision"] == revision
        assert pending.read_text() == '{"pending": true}'
        response = client.get("/api/projects/divider/lab", params={"revision": revision})
    assert response.status_code == 200
    assert response.json()["revision"] == revision
    assert pending.read_text() == '{"pending": true}'
    assert calls and all(call == ("divider", "read") for call in calls)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_large_submission_resolves_requirement_from_pinned_revision(tmp_path):
    from tracecad.sim import service

    store = Store(tmp_path)
    design = example("amplifier")
    text = "é" * 980 + " /private/secret"
    design["simulation_spec"]["requirements"]["nominal-output"] = text
    bench = design["simulation_spec"]["testbenches"][0]
    original = bench["assertions"][0]
    bench["assertions"] = [{**original, "id": f"check-{i}", "minimum": 100, "maximum": 101}
                           for i in range(128)]
    revision = store.save(design, None)["revision"]
    settings = {"bench": "operating-point"}
    report = service.run(design, settings)
    assert report["status"] == "simulated"
    result = tools.persist_submission(store, "amplifier", revision, settings, report)
    stored = (tmp_path / "simulation-results" / "amplifier" / revision / f"{result['id']}.json").read_text()
    assert "requirement_text" not in stored
    changed = copy.deepcopy(design)
    changed["simulation_spec"]["requirements"]["nominal-output"] = "new limit"
    store.save(changed, revision)
    read = tools.read_result(store, "amplifier", result["id"], revision)
    assert len(read["checks"]) == 128
    assert read["checks"][0]["requirement_text"] == "é" * 980 + " [path]"
    assert read["checks"][0]["requirement"] == "nominal-output"
    assert read["checks"][0]["status"] == "fail"


def test_older_result_keeps_its_digest_and_stored_requirement_text(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    revision = store.save(design, None)["revision"]
    record = {"revision": revision, "checks": [
        {"name": "old", "requirement": "nominal-output", "requirement_text": "original text"},
        {"name": "unknown", "requirement": "missing"},
    ]}
    result_id = tools._persist(store, "amplifier", revision, record)
    path = tmp_path / "simulation-results" / "amplifier" / revision / f"{result_id}.json"
    before = path.read_bytes()
    read = tools.read_result(store, "amplifier", result_id, revision)
    assert read["id"] == result_id
    assert read["checks"] == record["checks"]
    assert path.read_bytes() == before


def test_board_only_bindings_are_rejected_before_saving(tmp_path):
    store = Store(tmp_path)
    design = example("amplifier")
    design["components"].append({"ref": "TP1", "value": "Feature",
                                 "footprint": "TestPoint:TestPoint_Pad_1.5x1.5mm",
                                 "pins": {"1": "GND"}, "x": 4, "y": 4, "assembly": "board-only"})
    revision = store.save(design, None)["revision"]
    binding = {"model": "port", "pin_map": {"pad": "1"}}
    with pytest.raises(ValueError, match="board-only"):
        tools.model_bind(store, "amplifier", revision, "TP1", binding)
    spec = copy.deepcopy(design["simulation_spec"])
    spec["bindings"]["TP1"] = binding
    with pytest.raises(ValueError, match="board-only"):
        tools.testbench_apply(store, "amplifier", revision, spec)
    assert store.inspect("amplifier")["revision"] == revision
