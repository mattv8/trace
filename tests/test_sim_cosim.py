from copy import deepcopy

import pytest

from tracecad.sim.firmware.protocol import couple

CAPABILITIES = {"pin_feedback", "power_feedback", "reset_feedback"}


class Firmware:
    target = "esp32"
    image_sha256 = "a" * 64
    capabilities = CAPABILITIES

    def step_until(self, time_s, inputs):
        level = 1 if inputs["power"] and not inputs["reset"] else 0
        return [{"pin": "GPIO1", "time_s": time_s, "level": level}]


class Electrical:
    capabilities = CAPABILITIES

    def advance_until(self, time_s, events):
        powered = time_s < 1.0
        return {"time_s": time_s, "pins": {"GPIO1": events[-1]["level"]},
                "power": powered, "reset": not powered}


def scenario():
    return {
        "target": "esp32", "image_sha256": "a" * 64, "pins": ["GPIO1"],
        "duration_s": 2.0, "step_s": 1.0,
        "initial_inputs": {"pins": {"GPIO1": 0}, "power": True, "reset": False},
        "required_capabilities": {"firmware": [], "electrical": []},
    }


def test_brownout_feedback_changes_next_firmware_output():
    settings = scenario()
    original = deepcopy(settings)
    result = couple(Firmware(), Electrical(), settings)
    assert [event["level"] for event in result["events"]] == [1, 1, 0]
    assert result["samples"][1]["power"] is False
    assert "nonqualif" in " ".join(result["limitations"]).lower()
    assert settings == original


def test_rejects_missing_feedback_capability():
    electrical = Electrical()
    electrical.capabilities = {"pin_feedback"}
    with pytest.raises(ValueError):
        couple(Firmware(), electrical, scenario())


def test_exact_decimal_endpoint_is_sampled_once():
    result = couple(Firmware(), Electrical(), {**scenario(), "duration_s": 0.07, "step_s": 0.01})
    assert [sample["time_s"] for sample in result["samples"]] == pytest.approx([i / 100 for i in range(8)])


@pytest.mark.parametrize("change", ["identity", "late", "negative", "unknown_pin", "missing_state", "time"])
def test_rejects_invalid_adapter_behavior(change):
    fw, electrical, settings = Firmware(), Electrical(), scenario()
    if change == "identity":
        settings["image_sha256"] = "b" * 64
    elif change == "late":
        fw.step_until = lambda time_s, inputs: [
            {"pin": "GPIO1", "time_s": time_s + 1, "level": 1}
        ]
    elif change == "negative":
        fw.step_until = lambda time_s, inputs: [
            {"pin": "GPIO1", "time_s": -0.5 if time_s == 0 else time_s, "level": 1}
        ]
    elif change == "unknown_pin":
        fw.step_until = lambda time_s, inputs: [
            {"pin": "GPIO2", "time_s": time_s, "level": 1}
        ]
    elif change == "missing_state":
        electrical.advance_until = lambda time_s, events: {
            "time_s": time_s, "pins": {"GPIO1": 1}, "power": True
        }
    elif change == "time":
        electrical.advance_until = lambda time_s, events: {
            "time_s": time_s + 1, "pins": {"GPIO1": 1}, "power": True, "reset": False
        }
    with pytest.raises(ValueError):
        couple(fw, electrical, settings)


def test_rejects_step_budget():
    settings = scenario()
    settings["duration_s"] = 10000
    with pytest.raises(ValueError):
        couple(Firmware(), Electrical(), settings)


def test_rejects_fractional_step_budget_overflow():
    settings = scenario()
    settings["duration_s"] = 9999.5
    with pytest.raises(ValueError):
        couple(Firmware(), Electrical(), settings)
