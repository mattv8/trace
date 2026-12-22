import json
from pathlib import Path

from tracecad.engine import Design
from tracecad.firmware.inventory import inventory
from tracecad.firmware.qualification import evaluate


def test_garage_mcu_inventory_uses_reviewed_pads_and_mandatory_scenarios():
    design = json.loads(Path("examples/garage-controller/design.json").read_text())
    rows = inventory(design)
    mcu = next(row for row in rows if row["ref"] == "U1")
    assert mcu["target"] == "esp32-mini-1-n4"
    assert mcu["pins"]["32"] == "GPIO32"
    assert mcu["pins"]["0"] == "BOOT"
    assert set(mcu["required"]) >= {"pulses", "faults", "network", "ota"}
    assert not mcu["issues"]


def test_unknown_ic_blocks_and_passive_design_does_not():
    assert inventory({"name": "simple", "components": [{"ref": "R1", "value": "10k", "pins": {}}]}) == []
    rows = inventory({"name": "simple", "components": [{"ref": "U1", "value": "mystery", "pins": {}}]})
    assert rows[0]["target"] == "unsupported"
    assert rows[0]["issues"]


def test_reviewed_non_mcu_components_do_not_block():
    components = [
        {"ref": "U1", "value": "Ideal opamp", "pins": {}},
        {"ref": "U2", "value": "LMR36510ADDA", "mpn": "LMR36510ADDAR", "pins": {}},
    ]
    assert inventory({"name": "simple", "components": components}) == []


def test_mcu_without_connected_reviewed_gpio_blocks():
    component = {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"3": "3V3"}}
    assert inventory({"name": "test", "components": [component]})[0]["issues"]


def test_explicit_mapping_must_match_reviewed_target():
    component = {
        "ref": "U1", "value": "ESP32-MINI-1-N4", "mpn": "ESP32-MINI-1-N4",
        "pins": {"11": "SIGNAL", "13": "OTHER"},
        "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "13"}, "required": ["functional"]},
    }
    assert inventory({"name": "test", "components": [component]})[0]["issues"]


def test_mcu_metadata_round_trips_and_absent_metadata_is_omitted():
    design = json.loads(Path("examples/garage-controller/design.json").read_text())
    design["components"][0]["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"}, "required": ["functional"]
    }
    saved = Design.model_validate(design).model_dump(mode="json", exclude_none=True)
    assert saved["components"][0]["mcu"] == design["components"][0]["mcu"]
    assert "mcu" not in saved["components"][1]


def test_declared_unsupported_mcu_can_be_covered_by_human_exception():
    component = {
        "ref": "X1", "mpn": "STM32F103C8T6", "pins": {"P1": "SIGNAL"},
        "mcu": {"target": "stm32f103", "pads": {"5": "P1"}, "required": []},
    }
    row = inventory({"name": "test", "components": [component]})[0]
    assert row["target"] == "stm32f103"
    assert row["pins"] == {"5": "SIGNAL"}
    assert row["issues"] == []
    snapshot = {"assignments": {"X1": {"target": "stm32f103", "image": "a" * 64}}}
    result = evaluate({"name": "test", "components": [component]}, "b" * 32, snapshot)
    assert result["rows"][0]["status"] == "unsupported"
    assert result["rows"][0]["can_except"]


def test_unsupported_mcu_rejects_missing_mpn_duplicate_pad_and_noncanonical_gpio():
    component = {
        "ref": "U1", "value": "unknown", "pins": {"P1": "SIGNAL"},
        "mcu": {"target": "stm32", "pads": {"01": "P1", "2": "P1"}},
    }
    assert inventory({"components": [component]})[0]["issues"]


def test_tinypico_requires_explicit_reviewed_header_labels():
    component = {
        "ref": "X1", "mpn": "TinyPICO", "pins": {"GPIO23": "DATA"},
        "mcu": {"target": "tinypico", "pads": {"23": "GPIO23"}},
    }
    row = inventory({"components": [component]})[0]
    assert row["pins"] == {"23": "DATA"}
    assert not row["issues"]
    component["mcu"]["pads"] = {"23": "GPIO19"}
    assert inventory({"components": [component]})[0]["issues"]
    del component["mcu"]
    assert inventory({"components": [component]})[0]["issues"]


def test_mini_supports_additional_datasheet_pads():
    component = {
        "ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"30": "CLK"},
        "mcu": {"target": "esp32-mini-1-n4", "pads": {"18": "30"}},
    }
    row = inventory({"components": [component]})[0]
    assert row["pins"] == {"18": "CLK"}
    assert not row["issues"]


def test_renamed_garage_circuit_retains_requirements():
    design = json.loads(Path("examples/garage-controller/design.json").read_text())
    design["name"] = "renamed"
    assert set(inventory(design)[0]["required"]) >= {"pulses", "faults", "network", "ota"}


def test_suspected_mcu_with_nonstandard_reference_is_not_ignored():
    component = {"ref": "X1", "mpn": "ESP32-S3-WROOM-1", "pins": {"1": "GND"}}
    assert inventory({"components": [component]})[0]["issues"]
    component = {"ref": "X2", "value": "module", "footprint": "RF_Module:ESP32-X", "pins": {"1": "GND"}}
    assert inventory({"components": [component]})[0]["issues"]
    component = {"ref": "X3", "value": "module", "footprint": "MCU_Generic:Package", "pins": {"1": "GND"}}
    assert inventory({"components": [component]})[0]["issues"]
