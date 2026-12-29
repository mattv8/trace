import copy
from dataclasses import FrozenInstanceError

import pytest

from tracecad.sim.connectivity import graph, resolve_elements
from tracecad.sim.service import inspect_design


def design():
    return {
        "components": [
            {"ref": "R2", "value": "2k", "pins": {"1": "Z", "2": "GND", "3": ""}},
            {"ref": "R1", "value": "1k", "pins": {"1": "A", "2": "Z"}},
        ],
        "simulation_spec": {
            "ground": "GND",
            "bindings": {
                "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}, "parameters": {}},
                "R2": {"model": "resistor", "pin_map": {"p": "2", "n": "1"}, "parameters": {}},
            },
        },
    }


def test_graph_numbers_nets_deterministically_and_preserves_nc():
    data = design()
    expected = {
        "nodes": {"GND": "0", "A": "1", "Z": "2"},
        "pads": {"R1": {"1": "A", "2": "Z"}, "R2": {"1": "Z", "2": "GND", "3": ""}},
    }
    assert graph(data) == expected
    data["components"].reverse()
    assert graph(data) == expected


def test_board_only_features_keep_pads_but_need_no_model():
    data = design()
    data["components"].extend([
        {"ref": "H1", "pins": {}, "assembly": "board-only"},
        {"ref": "TP1", "pins": {"1": "A"}, "assembly": "board-only"},
    ])
    assert graph(data)["pads"]["TP1"] == {"1": "A"}
    assert [element.ref for element in resolve_elements(data, {})] == ["R1", "R2"]
    info = inspect_design(data)
    assert info["coverage"]["total"] == 2
    assert info["coverage"]["missing"] == []
    assert {part["ref"] for part in info["models"]} == {"R1", "R2"}


def test_stale_board_only_port_binding_explains_how_to_remove_it():
    data = design()
    data["components"].append({"ref": "TP1", "pins": {"1": "A"}, "assembly": "board-only"})
    data["simulation_spec"]["bindings"]["TP1"] = {"model": "port", "pin_map": {"left": "1"}}
    data["simulation_spec"]["bindings"]["X1"] = {"model": "port", "pin_map": {}}
    diagnostics = {item["ref"]: item for item in inspect_design(data)["diagnostics"] if "ref" in item}
    assert "board-only" in diagnostics["TP1"]["message"]
    assert "testbench_apply" in diagnostics["TP1"]["message"]
    assert diagnostics["X1"]["message"].endswith("component removed")
    with pytest.raises(ValueError, match="TP1:.*board-only.*testbench_apply"):
        resolve_elements(data, {})
    del data["simulation_spec"]["bindings"]["TP1"]
    with pytest.raises(ValueError, match="EXTRA_BINDING: X1: no matching component"):
        resolve_elements(data, {})


def test_ir_uses_terminal_order_and_corner_parameters_without_mutation():
    data = design()
    original = copy.deepcopy(data)
    elements = resolve_elements(data, {"parameters": {"R1": {"value": 2200.0}}})
    assert [element.ref for element in elements] == ["R1", "R2"]
    assert elements[0].nodes == ("1", "2")
    assert elements[1].nodes == ("0", "2")
    assert elements[0].parameters == {"value": 2200.0}
    assert elements[1].parameters == {"value": 2000.0}
    assert data == original
    with pytest.raises(FrozenInstanceError):
        elements[0].ref = "R3"


@pytest.mark.parametrize("change", ["missing", "extra"])
def test_rejects_binding_set_mismatch(change):
    data = design()
    bindings = data["simulation_spec"]["bindings"]
    if change == "missing":
        del bindings["R1"]
    else:
        bindings["R3"] = bindings["R1"]
    with pytest.raises(ValueError):
        resolve_elements(data, {})


def test_rejects_missing_ground():
    data = design()
    data["simulation_spec"]["ground"] = "NOT_PRESENT"
    with pytest.raises(ValueError):
        graph(data)


def test_rejects_missing_or_disconnected_terminal():
    data = design()
    data["components"][1]["pins"]["1"] = ""
    with pytest.raises(ValueError):
        resolve_elements(data, {})


def test_ports_and_digital_have_no_element_nodes():
    data = design()
    data["simulation_spec"]["bindings"]["R1"] = {
        "model": "port", "pin_map": {"left": "1", "right": "2"}, "parameters": {},
    }
    data["simulation_spec"]["bindings"]["R2"] = {
        "model": "digital", "pin_map": {"a": "1", "out": "2"}, "parameters": {},
    }
    elements = resolve_elements(data, {})
    assert [(element.kind, element.nodes) for element in elements] == [("port", ()), ("digital", ())]
