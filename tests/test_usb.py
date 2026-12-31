import json
import os
import re
from pathlib import Path

import pytest
import sexpdata

from tracecad.kicad_libraries import EDGE_USB, edge_footprint

USB = Path(__file__).resolve().parents[1] / "examples/garage-controller/usb.json"


def components():
    return {part["ref"]: part for part in json.loads(USB.read_text())["components"]}


def test_cc_pulldowns_and_esd_pin_nets():
    parts = components()
    assert {pin: parts["J3"]["pins"][pin] for pin in ("A5", "B5")} == {
        "A5": "USB_CC1", "B5": "USB_CC2",
    }
    for ref, net in (("R20", "USB_CC1"), ("R21", "USB_CC2")):
        assert parts[ref]["value"] == "5.1k"
        assert parts[ref]["pins"] == {"1": net, "2": "GND"}
    assert parts["D1"]["pins"] == {
        "1": "USB_DP", "2": "GND", "3": "USB_DM",
        "4": "USB_DM", "5": "USB_5V", "6": "USB_DP",
    }
    assert {pin: parts["J3"]["pins"][pin] for pin in ("A6", "A7", "B6", "B7")} == {
        "A6": "USB_DP", "A7": "USB_DM", "B6": "USB_DP", "B7": "USB_DM",
    }
    assert {pin: parts["U4"]["pins"][pin] for pin in ("3", "4")} == {
        "3": "USB_DP", "4": "USB_DM",
    }


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_part_footprints_exist_and_all_connected_pads_exist():
    library = Path(os.environ["KICAD10_FOOTPRINT_DIR"])

    for part in components().values():
        lib, name = part["footprint"].split(":")
        footprint = (sexpdata.dumps(edge_footprint(EDGE_USB)) if part["footprint"] == EDGE_USB
                     else (library / f"{lib}.pretty" / f"{name}.kicad_mod").read_text())
        pads = set(re.findall(r'\(pad "([^"]+)"', footprint))
        assert set(part["pins"]) <= pads, part["ref"]


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_usb_edge_variant_preserves_non_silkscreen_geometry():
    library = Path(os.environ["KICAD10_FOOTPRINT_DIR"])
    source = library / "Connector_USB.pretty/USB_C_Receptacle_HRO_TYPE-C-31-M-12.kicad_mod"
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
