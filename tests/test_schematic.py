import json
import os
import re
import subprocess
import uuid
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

import pytest
import sexpdata

from tracecad.schematic import generate_schematic


def children(node, name):
    return [item for item in node if isinstance(item, list) and item and str(item[0]) == name]


def _pin_positions(root):
    libraries = {
        symbol[1]: symbol
        for symbol in children(children(root, "lib_symbols")[0], "symbol")
    }
    positions = {}
    for symbol in children(root, "symbol"):
        ref = next(prop[2] for prop in children(symbol, "property") if prop[1] == "Reference")
        x, y, angle = children(symbol, "at")[0][1:4]
        assert angle == 0
        library = libraries[children(symbol, "lib_id")[0][1]]
        for unit in children(library, "symbol"):
            for pin in children(unit, "pin"):
                number = children(pin, "number")[0][1]
                dx, dy = children(pin, "at")[0][1:3]
                positions[(ref, number)] = (round(x + dx, 4), round(y - dy, 4))
    return positions


def _wire_components(root, include_labels=False):
    segments = [
        [tuple(point[1:]) for point in children(children(wire, "pts")[0], "xy")]
        for wire in children(root, "wire")
    ]
    points = {point for segment in segments for point in segment}
    points.update(_pin_positions(root).values())
    points.update(tuple(children(junction, "at")[0][1:3]) for junction in children(root, "junction"))
    labels = children(root, "global_label") + children(root, "label")
    points.update(tuple(children(label, "at")[0][1:3]) for label in labels)
    parent = {point: point for point in points}

    def find(point):
        while parent[point] != point:
            point = parent[point]
        return point

    def join(a, b):
        parent[find(a)] = find(b)

    for start, end in segments:
        for point in points:
            cross = (point[0] - start[0]) * (end[1] - start[1]) - (point[1] - start[1]) * (end[0] - start[0])
            if abs(cross) < 1e-6 and all(
                min(start[i], end[i]) - 1e-6 <= point[i] <= max(start[i], end[i]) + 1e-6
                for i in (0, 1)
            ):
                join(start, point)
    if include_labels:
        by_name = {}
        for label in labels:
            point = tuple(children(label, "at")[0][1:3])
            if label[1] in by_name:
                join(point, by_name[label[1]])
            by_name[label[1]] = point
    return {point: find(point) for point in points}


def _garage_design():
    directory = Path(__file__).resolve().parents[1] / "examples/garage-controller"
    design = json.loads((directory / "design.json").read_text())
    refs = {component["ref"] for component in design["components"]}
    for filename in ("power.json", "usb.json"):
        for component in json.loads((directory / filename).read_text())["components"]:
            if component["ref"] not in refs:
                design["components"].append(component)
                refs.add(component["ref"])
    return design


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
    positions = _pin_positions(root)
    connected = _wire_components(root, include_labels=True)
    assert connected[positions["R1", "1"]] == connected[positions["J1", "1"]]
    assert connected[positions["R1", "2"]] == connected[positions["J1", "2"]]
    assert connected[positions["R1", "1"]] != connected[positions["R1", "2"]]
    labels = children(root, "global_label") + children(root, "label")
    for net, pin in (("SIGNAL", ("R1", "1")), ("GND", ("R1", "2"))):
        assert any(
            label[1] == net
            and connected[tuple(children(label, "at")[0][1:3])] == connected[positions[pin]]
            for label in labels
        )
    assert dest.read_text() == _regenerate(design, tmp_path)


def _regenerate(design, tmp_path):
    directory = tmp_path / "again"
    directory.mkdir()
    dest = directory / "board.kicad_sch"
    generate_schematic(design, dest)
    return dest.read_text()


@pytest.mark.parametrize("pins", [
    (("C13", "1"), ("C16", "1"), ("C17", "1")),
    (("C13", "2"), ("C16", "2"), ("C17", "2")),
    (("R1", "2"), ("K1", "1")),
    (("R1", "1"), ("R4", "1")),
])
def test_garage_local_connections_use_real_wires(tmp_path, pins):
    schematic = tmp_path / "board.kicad_sch"
    generate_schematic(_garage_design(), schematic)
    root = sexpdata.loads(schematic.read_text())
    positions = _pin_positions(root)
    connected = _wire_components(root)
    assert len({connected[positions[pin]] for pin in pins}) == 1, pins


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


def _wide_design():
    from tracecad.engine import Design

    shared_pins = {str(number): f"BUS{number}" for number in range(1, 251)}
    components = [
        {"ref": f"U{number}", "value": "IC", "footprint": "Test:IC",
         "x": 0, "y": 0, "pins": shared_pins}
        for number in (1, 2)
    ]
    groups = {"W" * 96: ["U1", "U2"]}
    for number in range(1, 199):
        ref = f"R{number}"
        pair = (number - 1) // 2
        components.append({
            "ref": ref, "value": "1k", "footprint": "Test:R", "x": 0, "y": 0,
            "pins": {"1": f"A{pair}", "2": f"B{pair}"},
        })
        groups[f"{number:03d}" + "W" * 93] = [ref]
    return Design.model_validate({
        "name": "wide", "width": 40, "height": 30, "layers": 2,
        "components": components, "schematic_groups": groups,
    }).model_dump(exclude_none=True)


@pytest.mark.skipif(not os.environ.get("KICAD_CLI"), reason="KICAD_CLI not configured")
def test_native_wide_schematic_netlist_matches_every_pin(tmp_path):
    design = _wide_design()
    schematic = tmp_path / "board.kicad_sch"
    netlist = tmp_path / "board.xml"
    generate_schematic(design, schematic)
    root = sexpdata.loads(schematic.read_text())
    assert max(children(symbol, "at")[0][1] for symbol in children(root, "symbol")) > 10000
    subprocess.run(
        [os.environ["KICAD_CLI"], "sch", "export", "netlist", "--format", "kicadxml",
         "--output", str(netlist), str(schematic)],
        check=True, capture_output=True, text=True, timeout=60,
    )
    expected = defaultdict(set)
    for component in design["components"]:
        for pin, net in component["pins"].items():
            expected[net].add((component["ref"], pin))
    actual = {}
    for net in ET.parse(netlist).getroot().findall("./nets/net"):
        name = net.attrib["name"]
        assert name not in actual
        nodes = net.findall("node")
        actual[name] = {(node.attrib["ref"], node.attrib["pin"]) for node in nodes}
        assert len(actual[name]) == len(nodes)
    assert actual == expected


@pytest.mark.skipif(not os.environ.get("KICAD_CLI"), reason="KICAD_CLI not configured")
def test_long_group_title_svg_artwork_fits_paper(tmp_path):
    title = "W" * 96
    design = {
        "components": [{"ref": "R1", "value": "1k", "pins": {"1": "A", "2": "B"}}],
        "schematic_groups": {title: ["R1"]},
    }
    schematic = tmp_path / "board.kicad_sch"
    generate_schematic(design, schematic)
    paper = children(sexpdata.loads(schematic.read_text()), "paper")[0]
    subprocess.run(
        [os.environ["KICAD_CLI"], "sch", "export", "svg", "--output", str(tmp_path), str(schematic)],
        check=True, capture_output=True, text=True, timeout=60,
    )
    svg = ET.parse(tmp_path / "board.svg").getroot()
    namespace = {"svg": "http://www.w3.org/2000/svg"}
    title_groups = [
        group for group in svg.findall(".//svg:g[@class='stroked-text']", namespace)
        if group.findtext("svg:desc", namespaces=namespace) == title
    ]
    assert len(title_groups) == 1
    coordinates = []
    for path in title_groups[0].findall("svg:path", namespace):
        coordinates.extend(
            (float(x), float(y))
            for x, y in re.findall(r"[ML]\s*(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)", path.attrib["d"])
        )
    assert coordinates
    assert all(0 <= x <= paper[2] and 0 <= y <= paper[3] for x, y in coordinates)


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
def test_native_garage_netlist_matches_all_design_pins(tmp_path):
    design = _garage_design()
    schematic = tmp_path / "board.kicad_sch"
    netlist = tmp_path / "board.xml"
    generate_schematic(design, schematic)
    subprocess.run(
        [os.environ["KICAD_CLI"], "sch", "export", "netlist", "--format", "kicadxml",
         "--output", str(netlist), str(schematic)],
        check=True, capture_output=True, text=True, timeout=60,
    )
    expected = defaultdict(set)
    unconnected = set()
    for component in design["components"]:
        for pin, net in component["pins"].items():
            key = (component["ref"], pin)
            if net:
                expected[net].add(key)
            else:
                unconnected.add(key)

    actual = {}
    actual_unconnected = set()
    for net in ET.parse(netlist).getroot().findall("./nets/net"):
        nodes = net.findall("node")
        pins = {(node.attrib["ref"], node.attrib["pin"]) for node in nodes}
        assert len(pins) == len(nodes)
        if net.attrib["name"].startswith("unconnected-"):
            assert len(nodes) == 1
            assert nodes[0].attrib["pintype"] == "passive+no_connect"
            actual_unconnected.update(pins)
        else:
            assert all(node.attrib["pintype"] == "passive" for node in nodes)
            assert net.attrib["name"] not in actual
            actual[net.attrib["name"]] = pins
    assert actual_unconnected == unconnected
    # KiCad may omit an isolated named pin from its exported netlist.
    assert {name: pins for name, pins in actual.items() if len(pins) > 1} == {
        name: pins for name, pins in expected.items() if len(pins) > 1
    }
    assert all(name in expected and pins == expected[name] for name, pins in actual.items())
    for name, pins in expected.items():
        if len(pins) == 1 and name not in actual:
            assert pins.isdisjoint(set().union(*actual.values(), actual_unconnected))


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
