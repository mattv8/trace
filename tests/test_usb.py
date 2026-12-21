import json
import re
from pathlib import Path

import pytest
import sexpdata

from tracecad.kicad_libraries import EDGE_USB, edge_footprint

USB = Path(__file__).resolve().parents[1] / "examples/garage-controller/usb.json"


def components():
    return {part["ref"]: part for part in json.loads(USB.read_text())["components"]}


def test_usb_connector_cc_data_and_ground():
    parts = components()
    assert parts["J3"]["mpn"] == "TYPE-C-31-M-12"
    assert parts["J3"]["footprint"] == "TraceEdge:USB-C-HRO-Edge"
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


def test_part_footprints_exist_and_all_connected_pads_exist(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    library = root / ".sessions/trace/kicad/KiCad/KiCad.app/Contents/SharedSupport/footprints"
    if not library.exists():
        pytest.skip("local KiCad footprint library is unavailable")
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(library))

    for part in components().values():
        lib, name = part["footprint"].split(":")
        footprint = (sexpdata.dumps(edge_footprint(EDGE_USB)) if part["footprint"] == EDGE_USB
                     else (library / f"{lib}.pretty" / f"{name}.kicad_mod").read_text())
        pads = set(re.findall(r'\(pad "([^"]+)"', footprint))
        assert set(part["pins"]) <= pads, part["ref"]


def test_usb_edge_variant_preserves_non_silkscreen_geometry(monkeypatch):
    library = Path(__file__).resolve().parents[1] / (
        ".sessions/trace/kicad/KiCad/KiCad.app/Contents/SharedSupport/footprints"
    )
    source = library / "Connector_USB.pretty/USB_C_Receptacle_HRO_TYPE-C-31-M-12.kicad_mod"
    if not source.is_file():
        pytest.skip("local pinned KiCad footprint is unavailable")
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(library))
    original = sexpdata.loads(source.read_text())
    variant = edge_footprint(EDGE_USB)

    def non_silk(node):
        return [item for item in node[2:] if not (
            isinstance(item, list) and any(
                isinstance(child, list) and child[:2] == [sexpdata.Symbol("layer"), "F.SilkS"]
                for child in item
            )
        )]

    assert non_silk(variant) == non_silk(original)
    silk_lines = [item for item in variant if isinstance(item, list) and item
                  and str(item[0]) == "fp_line"
                  and [sexpdata.Symbol("layer"), "F.SilkS"] in item]
    assert silk_lines
    assert all(point[2] <= 3.3 for item in silk_lines for point in item
               if isinstance(point, list) and point and str(point[0]) in {"start", "end"})
