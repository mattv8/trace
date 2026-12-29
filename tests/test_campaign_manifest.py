from copy import deepcopy

import pytest

from tracecad.sim import campaign_manifest


@pytest.fixture
def design():
    return {
        "components": [{"ref": "R1", "value": "1k", "pins": {"1": "OUT", "2": "GND"}}],
        "simulation_spec": {
            "version": 1,
            "ground": "GND",
            "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
            "testbenches": [{"id": "saved", "analysis": "tran", "duration_s": 1,
                             "step_s": 0.1}],
        },
    }


@pytest.fixture(autouse=True)
def solver(monkeypatch):
    monkeypatch.setattr(campaign_manifest.matrix, "solver_build", lambda: "test-solver")


def test_manifest_expands_and_pins_without_changing_the_design(design):
    original = deepcopy(design)
    extras = [{"id": f"extra{i}", "analysis": "tran", "duration_s": 1, "step_s": 0.1} for i in range(32)]
    manifest = campaign_manifest.create(design, "a" * 32, extras)
    assert len(manifest["cases"]) == 33
    assert manifest["cases"][-1] == {"bench": "extra31", "corner": "nominal"}
    selected = campaign_manifest.case_design(manifest, design, 32)
    assert selected["simulation_spec"]["testbenches"][0]["id"] == "extra31"
    assert selected["simulation_spec"]["bindings"]["R1"]["digest"]
    assert design == original
    campaign_manifest.verify(manifest, design)


def test_tampering_and_changed_design_are_rejected(design):
    manifest = campaign_manifest.create(design, "a" * 32, [])
    altered = deepcopy(manifest)
    altered["cases"][0]["corner"] = "other"
    with pytest.raises(ValueError):
        campaign_manifest.verify(altered, design)
    design["components"][0]["value"] = "2k"
    with pytest.raises(ValueError):
        campaign_manifest.verify(manifest, design)


def test_duplicate_extra_and_private_binding_rejected(design):
    with pytest.raises(ValueError):
        campaign_manifest.create(design, "a" * 32, [design["simulation_spec"]["testbenches"][0]])
    design["simulation_spec"]["bindings"]["R1"]["model"] = "private-" + "a" * 64
    with pytest.raises(ValueError):
        campaign_manifest.create(design, "a" * 32, [])


def test_unbound_components_are_allowed_but_unknown_bindings_are_not(design):
    design["components"].append({"ref": "R2", "value": "1k", "pins": {"1": "OUT", "2": "GND"}})
    campaign_manifest.create(design, "a" * 32, [])
    design["simulation_spec"]["bindings"]["R3"] = design["simulation_spec"]["bindings"]["R1"]
    with pytest.raises(ValueError):
        campaign_manifest.create(design, "a" * 32, [])


def test_invalid_links_capacity_and_solver_change_are_rejected(design, monkeypatch):
    bad = {"id": "other", "analysis": "tran", "duration_s": 1, "step_s": 0.1,
           "corners": [{"id": "bad", "parameters": {"R9": {"value": 2}}}]}
    with pytest.raises(ValueError):
        campaign_manifest.create(design, "a" * 32, [bad])
    many = [{"id": f"e{i}", "analysis": "op"} for i in range(128)]
    with pytest.raises(ValueError):
        campaign_manifest.create(design, "a" * 32, many)
    manifest = campaign_manifest.create(design, "a" * 32, [])
    monkeypatch.setattr(campaign_manifest.matrix, "solver_build", lambda: "another-solver")
    with pytest.raises(ValueError):
        campaign_manifest.verify(manifest, design)


def test_case_selects_the_requested_corner(design):
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "first"}, {"id": "second"}]
    manifest = campaign_manifest.create(design, "a" * 32, [])
    selected = campaign_manifest.case_design(manifest, design, 1)
    assert [corner["id"] for corner in selected["simulation_spec"]["testbenches"][0]["corners"]] == ["second"]
    with pytest.raises(ValueError):
        campaign_manifest.case_design(manifest, design, -1)


def test_case_preserves_studies_for_its_selected_corner(design):
    design["simulation_spec"]["testbenches"][0]["corners"] = [{"id": "first"}, {"id": "second"}]
    parameter = {"id": "temp", "unit": "C", "nominal": 25, "low": 0, "high": 50,
                 "provenance": "assumption", "source": "test",
                 "targets": [{"kind": "temperature_c"}]}
    design["simulation_spec"]["studies"] = [
        {"id": "first-study", "bench": "saved", "corner": "first", "parameters": [parameter], "one_at_a_time": {}},
        {"id": "second-study", "bench": "saved", "corner": "second", "parameters": [parameter], "one_at_a_time": {}},
    ]
    manifest = campaign_manifest.create(design, "a" * 32, [])
    selected = campaign_manifest.case_design(manifest, design, 1)
    assert [study["id"] for study in selected["simulation_spec"]["studies"]] == ["second-study"]
