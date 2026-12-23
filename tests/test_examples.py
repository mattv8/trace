import json
from pathlib import Path

import pytest

from tracecad.cli import EXAMPLE_FIXTURES, example
from tracecad.engine import Design
from tracecad.firmware.inventory import inventory, non_programmable

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def load_design(name):
    return json.loads((EXAMPLES / name / "design.json").read_text())


@pytest.mark.parametrize("name", ["garage-controller", "led-circuit"])
def test_design_shape(name):
    design = load_design(name)
    assert design["name"] == name
    assert design["width"] > 0 and design["height"] > 0
    assert design["components"]
    refs = [component["ref"] for component in design["components"]]
    assert len(refs) == len(set(refs))
    for component in design["components"]:
        assert component["footprint"] and component["pins"]
        assert 0 <= component["x"] <= design["width"]
        assert 0 <= component["y"] <= design["height"]
        assert all(isinstance(pin, str) and isinstance(net, str) for pin, net in component["pins"].items())


def test_garage_relay_channels_are_independent_and_active_high():
    design = load_design("garage-controller")
    assert (design["width"], design["height"], design["layers"]) == (40, 30, 4)
    parts = {part["ref"]: part for part in design["components"]}
    mcu = parts["U1"]
    assert mcu["value"] == "ESP32-MINI-1-N4"
    assert "14" not in mcu["pins"]
    outputs = []
    for index, pin, signal in [(1, "13", "DOOR"), (2, "15", "LIGHT"), (3, "11", "LOCK")]:
        relay = parts[f"K{index}"]
        gpio = mcu["pins"][pin]
        series = parts[f"R{index}"]
        pull = parts[f"R{index + 3}"]
        assert series["value"] == "220" and set(series["pins"].values()) == {gpio, relay["pins"]["1"]}
        assert pull["value"] == "10k" and set(pull["pins"].values()) == {gpio, "GND"}
        assert relay["value"] == "AQY212S"
        assert relay["pins"] == {"1": f"{signal}_LED", "2": "GND", "3": f"{signal}_A", "4": f"{signal}_B"}
        outputs.extend((f"{signal}_A", f"{signal}_B"))
    assert list(parts["J2"]["pins"].values()) == outputs
    assert len(set(outputs)) == 6


def test_led_fixture_is_series_connected_and_requests_autoroute():
    design = load_design("led-circuit")
    assert design["constraints"]["autoroute"] is True
    parts = {part["ref"]: part for part in design["components"]}
    assert parts["R1"]["footprint"].endswith("R_0805_2012Metric")
    assert parts["D1"]["footprint"].endswith("LED_0805_2012Metric")
    assert parts["J1"]["pins"]["1"] == parts["R1"]["pins"]["1"]
    assert parts["R1"]["pins"]["2"] == parts["D1"]["pins"]["2"]
    assert parts["D1"]["pins"]["1"] == parts["J1"]["pins"]["2"]


@pytest.mark.parametrize("name", EXAMPLE_FIXTURES)
def test_example_firmware_inventory_and_classifications(name):
    expected = {
        "garage-controller": {"K1", "K2", "K3", "U2", "U3", "U4", "U5", "U6", "U7"},
        "amplifier": {"U1"},
        "led-circuit": set(),
    }
    design = Design.model_validate(example(name)).model_dump(mode="json", exclude_none=True)
    assert {item["ref"] for item in non_programmable(design)} == expected[name]
    rows = inventory(design)
    assert [row["ref"] for row in rows] == (["U1"] if name == "garage-controller" else [])
    assert all(not row["issues"] for row in rows)
