import copy
import shutil

import pytest
from lab_submit import submit

from tracecad.cli import example
from tracecad.sim import tools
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
