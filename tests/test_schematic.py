import json
import os
import subprocess
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import sexpdata

from tracecad.schematic import generate_schematic


def children(node, name):
    return [item for item in node if isinstance(item, list) and item and str(item[0]) == name]


def test_generated_schematic_connects_pins_by_named_labels(tmp_path):
    design = {
        "name": "example",
        "components": [
            {"ref": "R1", "value": "1k", "footprint": "R:R", "pins": {"1": "SIGNAL", "2": "GND"}},
            {"ref": "J1", "value": "Conn", "footprint": "C:C", "pins": {"1": "SIGNAL", "2": "GND"}},
        ],
    }
    dest = tmp_path / "board.kicad_sch"
    generate_schematic(design, dest)
    root = sexpdata.loads(dest.read_text())
    assert str(root[0]) == "kicad_sch"
    assert children(root, "uuid")[0][1] == str(uuid.uuid5(uuid.NAMESPACE_URL, "trace:root"))
    symbols = children(root, "symbol")
    assert len(symbols) == 2
    assert {children(s, "uuid")[0][1] for s in symbols} == {
        str(uuid.uuid5(uuid.NAMESPACE_URL, "trace:R1")),
        str(uuid.uuid5(uuid.NAMESPACE_URL, "trace:J1")),
    }
    labels = children(root, "global_label")
    assert sorted(label[1] for label in labels) == ["GND", "GND", "SIGNAL", "SIGNAL"]
    wires = children(root, "wire")
    assert len(wires) == 4
    endpoints = {
        tuple(point[1:])
        for wire in wires
        for point in children(children(wire, "pts")[0], "xy")
    }
    for label in labels:
        assert tuple(children(label, "at")[0][1:3]) in endpoints
    assert dest.read_text() == _regenerate(design, tmp_path)


def _regenerate(design, tmp_path):
    directory = tmp_path / "again"
    directory.mkdir()
    dest = directory / "board.kicad_sch"
    generate_schematic(design, dest)
    return dest.read_text()


def test_pin_endpoints_connect_and_unassigned_pins_are_marked(tmp_path):
    design = {
        "name": "example",
        "components": [
            {"ref": "U1", "value": 'quoted "value"', "pins": {"1": "A", "2": "", "3": "B", "4": "C"}}
        ],
    }
    dest = tmp_path / "board.kicad_sch"
    generate_schematic(design, dest)
    root = sexpdata.loads(dest.read_text())
    symbol = children(root, "symbol")[0]
    x, y = children(symbol, "at")[0][1:3]
    library = children(children(root, "lib_symbols")[0], "symbol")[0]
    units = children(library, "symbol")
    pins = children(units[1], "pin")
    pin_positions = {
        children(pin, "number")[0][1]: (
            round(x + children(pin, "at")[0][1], 4),
            round(y - children(pin, "at")[0][2], 4),
        )
        for pin in pins
    }
    connections = {
        tuple(point[1:])
        for wire in children(root, "wire")
        for point in children(children(wire, "pts")[0], "xy")
    }
    assert {pin_positions[n] for n in ("1", "3", "4")} <= connections
    assert tuple(children(children(root, "no_connect")[0], "at")[0][1:]) == pin_positions["2"]
    assert children(symbol, "property")[1][2] == 'quoted "value"'


def test_large_schematic_fits_its_paper(tmp_path):
    design = {
        "components": [
            {"ref": f"U{i}", "value": "IC", "pins": {str(n): f"NET{n}" for n in range(1, 21)}}
            for i in range(20)
        ]
    }
    dest = tmp_path / "board.kicad_sch"
    generate_schematic(design, dest)
    root = sexpdata.loads(dest.read_text())
    paper = children(root, "paper")[0]
    assert paper[1] == "User"
    assert max(children(symbol, "at")[0][2] for symbol in children(root, "symbol")) + 30 < paper[3]


@pytest.mark.skipif(not os.environ.get("KICAD_CLI"), reason="KICAD_CLI not configured")
def test_native_kicad_netlist_matches_design(tmp_path):
    design = {
        "components": [
            {"ref": "U1", "value": "IC", "pins": {"1": "SIGNAL", "2": "GND", "3": "OTHER", "4": ""}},
            {"ref": "J1", "value": "Connector", "pins": {"1": "SIGNAL", "2": "GND", "3": "OTHER"}},
        ]
    }
    schematic = tmp_path / "board.kicad_sch"
    netlist = tmp_path / "board.xml"
    generate_schematic(design, schematic)
    subprocess.run(
        [os.environ["KICAD_CLI"], "sch", "export", "netlist", "--format", "kicadxml", "--output", str(netlist), str(schematic)],
        check=True, capture_output=True, text=True, timeout=60,
    )
    root = ET.parse(netlist).getroot()
    nets = {
        net.attrib["name"]: {(node.attrib["ref"], node.attrib["pin"]) for node in net.findall("node")}
        for net in root.findall("./nets/net")
        if not net.attrib["name"].startswith("unconnected-")
    }
    assert nets == {
        "SIGNAL": {("U1", "1"), ("J1", "1")},
        "GND": {("U1", "2"), ("J1", "2")},
        "OTHER": {("U1", "3"), ("J1", "3")},
    }
    unconnected = [net for net in root.findall("./nets/net") if net.attrib["name"].startswith("unconnected-")]
    assert len(unconnected) == 1
    assert [(node.attrib["ref"], node.attrib["pin"], node.attrib["pintype"]) for node in unconnected[0]] == [
        ("U1", "4", "passive+no_connect")
    ]


@pytest.mark.skipif(not os.environ.get("KICAD_CLI"), reason="KICAD_CLI not configured")
def test_native_led_schematic_pcb_parity_has_no_net_conflicts(tmp_path):
    from tracecad.engine import generate

    design_path = Path(__file__).resolve().parents[1] / "examples/led-circuit/design.json"
    generate(json.loads(design_path.read_text()), tmp_path)
    report = tmp_path / "parity.json"
    result = subprocess.run(
        [os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json", "--schematic-parity",
         "--output", str(report), str(tmp_path / "board.kicad_pcb")],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert report.exists(), result.stdout + result.stderr
    assert "failed to fetch schematic netlist" not in (result.stdout + result.stderr).lower()
    parity = json.loads(report.read_text())["schematic_parity"]
    assert not [item for item in parity if item["type"] == "net_conflict"], parity
