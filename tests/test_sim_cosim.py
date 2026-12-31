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
    assert result["samples"][0]["time_s"] == 0.0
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


def nina_fixture():
    pads = {0: "27", 1: "22", 3: "23", 25: "16", 27: "18", 32: "7"}
    design = {"components": [{"ref": "U1", "mpn": "NINA-W106-00B",
                              "pins": {pad: f"GPIO{gpio}" for gpio, pad in pads.items()}}]}
    coupling = {"ref": "U1", "target": "nina-w106-00b", "tolerance_s": 1e-6,
                "pins": [{"gpio": gpio, "pad": pad} for gpio, pad in pads.items()],
                "supply": {"pad": "10", "ground_pad": "6"}, "enable": {"pad": "19"}}
    return design, coupling


def test_nina_mapping_power_and_ground():
    from tracecad.sim.firmware.esp32 import check_mapping

    design, coupling = nina_fixture()
    check_mapping(design, coupling)
    check_mapping(design, {**coupling, "supply": {"pad": "10", "ground_pad": "13"}})
    for ground in ("9", "11", "15", "33", "10", "19", "7"):
        with pytest.raises(ValueError, match="not a ground"):
            check_mapping(design, {**coupling, "supply": {"pad": "10", "ground_pad": ground}})
    with pytest.raises(ValueError, match="not the supply"):
        check_mapping(design, {**coupling, "supply": {"pad": "9"}})
    with pytest.raises(ValueError, match="not the enable"):
        check_mapping(design, {**coupling, "enable": {"pad": "9"}})


def test_nina_flash_and_guest(tmp_path):
    from tests.test_coupling_esp32 import FakeBackend, records
    from tests.test_esp32_flash import table
    from tracecad.sim.firmware.esp32 import (
        Esp32Firmware,
        Esp32Guest,
        assemble_flash,
        check_mapping,
    )
    from tracecad.sim.firmware.history import InputEvent, Observation
    from tracecad.sim.firmware.loop import Limits, close

    for name, content in (("bootloader.bin", b"boot"), ("partitions.bin", table()),
                          ("firmware.bin", b"\xe9app")):
        (tmp_path / name).write_bytes(content)
    flash = assemble_flash(tmp_path, "nina-w106-00b")
    assert len(flash) == 4 * 1024 * 1024
    design, coupling = nina_fixture()
    check_mapping(design, coupling)

    def execute(folder, *_):
        records(folder, pads="P 800000000 25 L N gpio c", events=("E 0 0", "E 300000000 1"))
        return "fake-engine"

    firmware = Esp32Firmware(flash, coupling["target"], image="test", work=tmp_path, backend=FakeBackend(execute))
    guest = Esp32Guest(firmware, coupling, 1.0)
    run = guest.run((InputEvent(0, "enable", 0), InputEvent(300_000_000, "enable", 1)))
    assert any(pad.gpio == 25 and pad.at_ns == 800_000_000 for pad in run.pads)
    assert run.evidence["engine"] == "fake-engine"

    class Circuit:
        def solve(self, run, inputs):
            return Observation((InputEvent(0, "enable", 0), InputEvent(300_000_000, "enable", 1)))

        def follow(self, other):
            pass

    limits = Limits(horizon_ns=1_000_000_000, until_ns=1_000_000_000, ends_ns=1_000_002_000,
                    tolerance_ns=1000, rounds=10, events=100, emulated_ns=10_000_000_000)
    closure = close(guest, Circuit(), limits)
    assert closure.unfinished is None
    assert any(pad.gpio == 25 and pad.at_ns == 800_000_000 for pad in closure.run.pads)
