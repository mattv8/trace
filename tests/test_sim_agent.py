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
