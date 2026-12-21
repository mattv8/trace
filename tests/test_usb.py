import json
import re
from pathlib import Path

import pytest

USB = Path(__file__).resolve().parents[1] / "examples/garage-controller/usb.json"


def components():
    return {part["ref"]: part for part in json.loads(USB.read_text())["components"]}


def test_usb_connector_cc_data_and_ground():
    parts = components()
    pins = parts["J3"]["pins"]
    assert {pins[p] for p in ("A4", "A9", "B4", "B9")} == {"USB_5V"}
    assert {pins[p] for p in ("A1", "A12", "B1", "B12")} == {"GND"}
    assert pins["A6"] == pins["B6"] == "USB_DP"
    assert pins["A7"] == pins["B7"] == "USB_DM"
    assert set(parts["R20"]["pins"].values()) == {pins["A5"], "GND"}
    assert set(parts["R21"]["pins"].values()) == {pins["B5"], "GND"}
    assert parts["R20"]["value"] == parts["R21"]["value"] == "5.1k"
    assert pins["A5"] != pins["B5"]


def test_bridge_power_data_and_uart_mapping():
    parts = components()
    assert parts["U4"]["pins"] == {
        "2": "GND", "3": "USB_DP", "4": "USB_DM", "5": "USB_3V3",
        "6": "USB_3V3", "7": "USB_3V3", "8": "USB_VBUS_SENSE",
        "9": "USB_RST", "19": "USB_RTS", "20": "UART_TX",
        "21": "UART_RX", "23": "USB_DTR", "25": "GND",
    }
    assert parts["U5"]["pins"] == {
        "1": "USB_5V", "2": "GND", "3": "USB_5V", "5": "USB_3V3"
    }
    assert set(parts["R22"]["pins"].values()) == {"USB_5V", "USB_VBUS_SENSE"}
    assert set(parts["R23"]["pins"].values()) == {"USB_VBUS_SENSE", "GND"}


def test_boot_network_and_buttons():
    parts = components()
    assert parts["Q1"]["pins"] == {"1": "RESET_BASE", "2": "USB_DTR", "3": "EN"}
    assert parts["Q2"]["pins"] == {"1": "BOOT_BASE", "2": "USB_RTS", "3": "BOOT"}
    assert set(parts["R24"]["pins"].values()) == {"USB_RTS", "RESET_BASE"}
    assert set(parts["R25"]["pins"].values()) == {"USB_DTR", "BOOT_BASE"}
    assert set(parts["SW1"]["pins"].values()) == {"EN", "GND"}
    assert set(parts["SW2"]["pins"].values()) == {"BOOT", "GND"}


def test_esd_protection_covers_both_data_lines():
    assert components()["D1"]["pins"] == {
        "1": "USB_DP", "2": "GND", "3": "USB_DM",
        "4": "USB_DM", "5": "USB_5V", "6": "USB_DP",
    }


def test_part_footprints_exist_and_all_connected_pads_exist():
    root = Path(__file__).resolve().parents[1]
    library = root / ".sessions/trace/kicad/KiCad/KiCad.app/Contents/SharedSupport/footprints"
    if not library.exists():
        pytest.skip("local KiCad footprint library is unavailable")

    for part in components().values():
        lib, name = part["footprint"].split(":")
        footprint = (library / f"{lib}.pretty" / f"{name}.kicad_mod").read_text()
        pads = set(re.findall(r'\(pad "([^"]+)"', footprint))
        assert set(part["pins"]) <= pads, part["ref"]
