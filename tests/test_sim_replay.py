from copy import deepcopy

import pytest
from pydantic import ValidationError

from tracecad.sim.digital_contracts import DigitalSpec, FirmwareSpec
from tracecad.sim.firmware import replay


def firmware():
    return {
        "target": "esp32",
        "image_sha256": "a" * 64,
        "pins": {"GPIO1": "LED"},
        "voltage_v": 3.3,
        "events": [
            {"pin": "GPIO1", "time_s": 0.0, "level": 0},
            {"pin": "GPIO1", "time_s": 1.0, "level": 1},
        ],
    }


def test_replay_emits_finite_edge_without_mutating_inputs():
    design = {"simulation_spec": {"ground": "GND", "firmware": firmware()}}
    bench = {"analysis": "tran", "duration_s": 2.0, "step_s": 0.1, "sources": []}
    original = deepcopy((design, bench))
    result = replay(design, bench)
    source = result["sources"][0]
    assert source["net"] == "LED"
    assert source["return_net"] == "GND"
    assert source["kind"] == "pwl"
    assert source["points"] == [[0.0, 0.0], [1.0, 0.0], [1.0001, 3.3], [2.0, 3.3]]
    assert (design, bench) == original


def test_replay_rejects_missing_initial_state():
    data = firmware()
    data["events"] = data["events"][1:]
    with pytest.raises(ValueError):
        replay({"simulation_spec": {"ground": "GND", "firmware": data}},
               {"analysis": "tran", "duration_s": 2.0, "step_s": 0.1})


@pytest.mark.parametrize("events", [
    [{"pin": "GPIO1", "time_s": 0.0, "level": 0},
     {"pin": "GPIO1", "time_s": 1.0, "level": 1},
     {"pin": "GPIO1", "time_s": 1.00001, "level": 0}],
    [{"pin": "GPIO1", "time_s": 0.0, "level": 0},
     {"pin": "GPIO1", "time_s": 2.0, "level": 1}],
    [{"pin": "unknown", "time_s": 0.0, "level": 0}],
])
def test_replay_rejects_unrepresentable_events(events):
    data = firmware()
    data["events"] = events
    with pytest.raises(ValueError):
        replay({"simulation_spec": {"ground": "GND", "firmware": data}},
               {"analysis": "tran", "duration_s": 2.0, "step_s": 0.1})


def test_contracts_reject_invalid_or_nonfinite_values():
    with pytest.raises(ValidationError):
        DigitalSpec.model_validate({"gates": [{"ref": "U1", "kind": "not",
            "delay_s": float("nan"), "vil": 0.3, "vih": 0.7, "resistance_ohm": 10.0}]})
    data = firmware()
    data["events"][0]["level"] = True
    with pytest.raises(ValidationError):
        FirmwareSpec.model_validate(data)


def test_digital_contract_accepts_declared_gate_and_logic_levels():
    spec = DigitalSpec.model_validate({
        "gates": [{"ref": "U1", "kind": "dff", "delay_s": 1e-9, "vil": 0.3,
                   "vih": 0.7, "resistance_ohm": 50.0, "setup_s": 0.0, "hold_s": 1e-9}],
        "events": [{"net": "D", "time_s": 0.0, "level": "X"}],
    })
    assert spec.gates[0].kind == "dff"
    assert spec.events[0].level == "X"


def test_replay_without_firmware_returns_independent_bench():
    bench = {"sources": [{"id": "s", "value": 1.0}]}
    result = replay({}, bench)
    result["sources"][0]["value"] = 2.0
    assert bench["sources"][0]["value"] == 1.0


def test_replay_rejects_generated_source_id_collision():
    design = {"simulation_spec": {"ground": "GND", "firmware": firmware()}}
    bench = {"analysis": "tran", "duration_s": 2.0, "step_s": 0.1,
             "sources": [{"id": "firmware_0"}]}
    with pytest.raises(ValueError):
        replay(design, bench)
