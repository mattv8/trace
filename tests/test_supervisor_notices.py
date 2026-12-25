"""Later timing advice belongs to identified releases, not to stored model or result bytes."""

import pytest
from test_device_supervisor import PARTS, _supervised, requires_ngspice
from test_lab_results import archived, converter

from tracecad.sim import models, service
from tracecad.sim.study.testbench import bench_problem
from tracecad.store import Store

RELEASED = {
    "tlv803ea29": "78b50d42cefd8799484e8836a5321c1e8fab50861823b07313e37e9968164b7e",
    "tps3808g01": "42500f66c2c39e2be484a8c41d58b94722beca1baccdbdfd714135ba6d366be1",
}


def circuit(model, version="2"):
    return _supervised(model, [(0.0, PARTS[model].good)], version=version, duration_s=1e-3, step_s=1e-5)


def corrections(report):
    return [item for item in report["diagnostics"] if item["code"] == "LIMITATION_CORRECTION"]


def assert_correction(message):
    assert "at every solver setting" in message.lower()
    assert "early" in message and "max_step_s" in message and "tenth" in message
    assert "refine" in message.lower() and "compare" in message and "single curved dip" in message
    assert "5 %" in message and "not a timing bound" in message


def assert_live_advice(model, lines):
    historical = models.inspect(model)["limitations"]
    unaffected = [line for line in historical if "At every solver setting" not in line and "needs no such care" not in line]
    assert [line for line in lines if line in historical] == unaffected
    assert any("sufficiently resolved" in line and "0.05 %" in line and "1 %" in line for line in lines)
    assert any("Refine max_step_s" in line and "single curved dip" in line and "not a bound" in line for line in lines)


@pytest.mark.parametrize("model", RELEASED)
def test_corrected_advice_is_not_a_new_manifest_or_an_uncured_fault(model):
    design = circuit(model)
    manifest = models.inspect(model)
    assert manifest["digest"] == RELEASED[model]
    assert any("At every solver setting" in line for line in manifest["limitations"])
    info = service.inspect_design(design)
    [notice] = corrections(info)
    assert notice["ref"] == "U1" and f"{model} version 2" in notice["message"]
    assert_correction(notice["message"])
    assert "KNOWN_FAULT" not in {item["code"] for item in info["diagnostics"]}
    assert_live_advice(model, info["models"][0]["limitations"])
    assert corrections(service.compile_report(design, {})) == [notice]
    assert corrections(service.run(design, {"bench": "absent"})) == [notice]
    assert models.inspect(model) == manifest
    first = service.inspect_design(circuit(model, "1"))
    assert not corrections(first)
    assert any(d["code"] == "KNOWN_FAULT" and "Version 2 cures it" in d["message"] for d in first["diagnostics"])


@requires_ngspice
@pytest.mark.parametrize("model", RELEASED)
def test_live_result_supersedes_stale_advice_once_and_archiving_does_not_repeat_it(model):
    design = circuit(model)
    report = service.run(design, {})
    assert report["status"] == "simulated" and report["models"]["U1"] == RELEASED[model]
    [notice] = corrections(report)
    assert_correction(notice["message"])
    assert_live_advice(model, report["limitations"])
    assert not service.archived_diagnostics(report, None)


def test_archived_notices_use_only_recorded_digest_and_leave_original_report_intact(tmp_path):
    report = {"status": "simulated", "settings": {"bench": "b"}, "limitations": ["Original note"],
              "models": {"U2": RELEASED["tlv803ea29"], "U1": RELEASED["tlv803ea29"],
                         "U3": RELEASED["tps3808g01"], "U4": "0" * 64, "R1": models.inspect("resistor")["digest"]}}
    store, unrelated = Store(tmp_path), converter()
    revision = store.save(unrelated, None)["revision"]
    notices = archived(store, unrelated["name"], revision, report)
    assert [(d["code"], d["ref"]) for d in notices] == [("LIMITATION_CORRECTION", ref) for ref in ("U1", "U2", "U3")]
    for notice in notices:
        assert_correction(notice["message"])
    assert service.archived_diagnostics({**report, "diagnostics": notices[:1]}, None) == notices[1:]
    assert not service.archived_diagnostics({"models": {"U1": "0" * 64}}, circuit("tlv803ea29"))


def test_an_unlocked_archive_needs_the_exact_saved_compilation():
    design = circuit("tps3808g01")
    del design["simulation_spec"]["bindings"]["U1"]["digest"]
    compiled = service.compile_report(design, {})
    legacy = {"settings": compiled["settings"], "compiled_sha256": compiled["compiled_sha256"]}
    [notice] = service.archived_diagnostics(legacy, design)
    assert [notice] == corrections(compiled)
    [unknown] = service.archived_diagnostics({**legacy, "compiled_sha256": "0" * 64}, design)
    assert unknown["code"] == "UNKNOWN_MODEL_VERSION"


def test_study_warns_about_sampling_without_labelling_the_release_faulty():
    design = circuit("tps3808g01")
    spec = design["simulation_spec"]
    spec["requirements"] = {"r": "Check RESET"}
    spec["testbenches"][0]["assertions"] = [{"id": "rst", "requirement": "r", "probe": "reset", "metric": "last", "minimum": 0}]
    spec["studies"] = [{"id": "s", "bench": "b", "one_at_a_time": {}, "parameters": [{
        "id": "level", "unit": "V", "nominal": 3.3, "low": 3.1, "high": 3.5, "provenance": "assumption",
        "source": "Test supply", "targets": [{"kind": "source", "id": "supply"}],
    }]}]
    [note] = [note for note in bench_problem(design, "s").limitations if "tps3808g01 version 2" in note]
    assert "U1" in note and "Known fault" not in note
    assert_correction(note)
