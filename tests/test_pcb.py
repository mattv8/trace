import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET

import pytest
import sexpdata
from shapely.geometry import Polygon, box

from tracecad.engine import generate
from tracecad.pcb import generate_pcb
from tracecad.routing import route_nets

FOOTPRINT = '''(footprint "R" (version 20240108) (generator pcbnew)
  (layer "F.Cu")
  (pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
  (model "/unsafe/model.wrl"))
'''


def nodes(root, kind):
    return [item for item in root if isinstance(item, list) and item and str(item[0]) == kind]


def descendants(root, kind):
    return [node for item in root if isinstance(item, list) for node in (
        ([item] if item and str(item[0]) == kind else []) + descendants(item, kind)
    )]


def fields(root):
    return {str(item[0]): item[1:] for item in root if isinstance(item, list) and item}


def design():
    return {
        "name": "test", "width": 20, "height": 10, "layers": 2,
        "autoroute": True, "constraints": {},
        "components": [
            {"ref": "R1", "value": "1k", "footprint": "Test:R", "x": 4, "y": 5,
             "rotation": 0, "pins": {"1": "A", "2": "JOIN"}},
            {"ref": "R2", "value": "1k", "footprint": "Test:R", "x": 12, "y": 5,
             "rotation": 0, "pins": {"1": "JOIN", "2": "B"}},
        ],
    }


def library(tmp_path, monkeypatch):
    root = tmp_path / "footprints"
    (root / "Test.pretty").mkdir(parents=True)
    (root / "Test.pretty" / "R.kicad_mod").write_text(FOOTPRINT)
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))


@pytest.mark.parametrize(("layers", "clearance", "width"), [(2, 0.25, 0.25), (4, 0.2, 0.2)])
def test_generated_project_contains_routing_rules(tmp_path, monkeypatch, layers, clearance, width):
    library(tmp_path, monkeypatch)
    generate({**design(), "layers": layers}, tmp_path)
    project = json.loads((tmp_path / "board.kicad_pro").read_text())
    assert project["board"]["design_settings"]["rules"] == {
        "min_clearance": clearance, "min_track_width": width, "min_via_diameter": 0.6,
        "min_through_hole_diameter": 0.3, "min_via_annular_width": 0.15,
        "min_copper_edge_clearance": 0.5, "min_hole_clearance": 0.25, "min_hole_to_hole": 0.25,
    }
    assert project["net_settings"]["classes"] == [{
        "name": "Default", "clearance": clearance, "track_width": width,
        "via_diameter": 0.6, "via_drill": 0.3, "wire_width": 6, "bus_width": 12,
    }]


@pytest.mark.kicad
def test_native_drc_enforces_generated_rules(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    generate({**design(), "layers": 4}, tmp_path)
    board = tmp_path / "board.kicad_pcb"
    text = board.read_text()
    text = re.sub(r'(\(segment\s+\(start [^)]*\)\s+\(end [^)]*\)\s+\(width )[^)]+',
                  r'\g<1>0.15', text, count=1)
    assert "(width 0.15)" in text
    text = text.rstrip()[:-1] + (
        '\n(via (at 10 8) (size 0.5) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))\n)\n'
    )
    board.write_text(text)
    report = tmp_path / "drc.json"
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json",
                    "-o", str(report), str(board)], check=True, capture_output=True, text=True)
    violations = json.loads(report.read_text())["violations"]
    assert any(item["type"] == "track_width" for item in violations), violations
    assert any(item["type"] == "via_diameter" for item in violations), violations
    (tmp_path / "board.kicad_pro").write_text('{"meta":{"filename":"board.kicad_pro","version":1}}\n')
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json",
                    "-o", str(report), str(board)], check=True, capture_output=True, text=True)
    violations = json.loads(report.read_text())["violations"]
    assert not any(item["type"] == "via_diameter" for item in violations), violations


@pytest.mark.parametrize(("layers", "net", "expected"), [(4, "GND", True), (2, "GND", False), (4, "A", False)])
def test_ground_plane_zone(tmp_path, monkeypatch, layers, net, expected):
    library(tmp_path, monkeypatch)
    board = design()
    board["layers"] = layers
    board["components"][0]["pins"]["1"] = net
    dest = tmp_path / "board"
    generate_pcb(board, dest)
    root = sexpdata.loads(dest.read_text())
    zones = [part for part in root if isinstance(part, list) and part and str(part[0]) == "zone"]
    assert bool(zones) is expected
    if expected:
        zone = fields(zones[0])
        assert zone["net_name"] == ["GND"]
        assert zone["layer"] == ["In1.Cu"]
        assert str(zone["connect_pads"][0]) == "yes"
        assert fields(zone["connect_pads"])["clearance"] == [0.2]
        assert zone["min_thickness"] == [0.2]
        assert fields(zone["fill"])["island_removal_mode"] == [0]
        assert [xy[1:] for xy in descendants(zone["polygon"], "xy")] == [[0, 0], [20, 0], [20, 10], [0, 10]]


@pytest.mark.parametrize("layers", [2, 4])
def test_design_keepout_emits_all_copper_rule_area(tmp_path, monkeypatch, layers):
    library(tmp_path, monkeypatch)
    board = design()
    board["layers"] = layers
    board["constraints"]["keepouts"] = [{"x": 7, "y": 1, "width": 2, "height": 3}]
    dest = tmp_path / "board"
    generate_pcb(board, dest)
    text = dest.read_text()
    root = sexpdata.loads(text)
    [zone] = [zone for zone in nodes(root, "zone") if nodes(zone, "keepout")]
    assert fields(zone)["layers"] == ["*.Cu"]
    assert {key: str(value[0]) for key, value in fields(nodes(zone, "keepout")[0]).items()} == {
        key: "not_allowed" for key in ("tracks", "vias", "pads", "copperpour", "footprints")
    }
    points = [point[1:] for point in descendants(zone, "xy")]
    assert [7, 1] in points and [9, 4] in points
    generate_pcb(board, dest)
    assert dest.read_text() == text


def test_plane_cutout_is_pour_only_and_not_a_routing_obstacle(tmp_path, monkeypatch):
    from tracecad import pcb, routed

    library(tmp_path, monkeypatch)
    fingerprints = []
    route = pcb.route_multilayer

    def capture(pads, keepouts, width, height):
        fingerprints.append(routed.fingerprint(pads, keepouts, width, height))
        return route(pads, keepouts, width, height)

    monkeypatch.setattr(pcb, "route_multilayer", capture)
    board = design()
    board["layers"] = 4
    board["components"][0]["pins"]["1"] = "GND"
    dest = tmp_path / "board"
    generate_pcb(board, dest)
    original = sexpdata.loads(dest.read_text())
    board["constraints"]["plane_cutouts"] = [{"x": 2, "y": 0, "width": 8, "height": 10}]
    findings = generate_pcb(board, dest)
    assert not [f for f in findings if f["severity"] == "error"]
    root = sexpdata.loads(dest.read_text())
    zones = [p for p in root if isinstance(p, list) and p and str(p[0]) == "zone"]
    rule = next(p for p in zones if nodes(p, "keepout"))
    assert fields(rule)["layer"] == ["In1.Cu"]
    assert {key: str(value[0]) for key, value in fields(nodes(rule, "keepout")[0]).items()} == {
        "tracks": "allowed", "vias": "allowed", "pads": "allowed", "copperpour": "not_allowed", "footprints": "allowed",
    }
    assert [p for p in root if isinstance(p, list) and p and str(p[0]) in {"segment", "via"}] == [
        p for p in original if isinstance(p, list) and p and str(p[0]) in {"segment", "via"}
    ]
    assert len(fingerprints) == 2 and fingerprints[0] == fingerprints[1]


@pytest.mark.parametrize(("cutout", "layers", "ground"), [
    ({"x": 1, "y": 1, "width": 0.08, "height": 0.08}, 4, True),
    ({"x": 1, "y": 1, "width": 0.49, "height": 1}, 4, True),
    ({"x": 1, "y": 1, "width": 1, "height": 0.49}, 4, True),
    ({"x": 1, "y": 1, "width": 0, "height": 1}, 4, True),
    ({"x": 1, "y": 1, "width": 1, "height": -1}, 4, True),
    ({"x": 19, "y": 1, "width": 2, "height": 1}, 4, True),
    ({"x": -1, "y": 1, "width": 2, "height": 1}, 4, True),
    ({"x": 1, "y": 1, "width": 1, "height": 1}, 2, True),
    ({"x": 1, "y": 1, "width": 1, "height": 1}, 4, False),
])
def test_invalid_plane_cutout(tmp_path, monkeypatch, cutout, layers, ground):
    library(tmp_path, monkeypatch)
    board = design()
    board["layers"] = layers
    if ground:
        board["components"][0]["pins"]["1"] = "GND"
    board["constraints"]["plane_cutouts"] = [cutout]
    findings = generate_pcb(board, tmp_path / "board")
    assert any(f["code"] == "invalid_plane_cutout" and f["severity"] == "error" for f in findings)


@pytest.mark.kicad
def test_native_refill_excludes_design_keepout(tmp_path, monkeypatch):
    from tracecad.worker import run_job

    library(tmp_path, monkeypatch)
    board = design()
    board["layers"] = 4
    board["components"][0]["pins"]["1"] = "GND"
    board["constraints"]["keepouts"] = [{"x": 7, "y": 1, "width": 2, "height": 2}]
    source = tmp_path / "source"
    source.mkdir()
    generate(board, source)
    output = tmp_path / "output"
    run_job(source, output, "checks")
    root = sexpdata.loads((output / "board.kicad_pcb").read_text())
    zones = [item for item in root if isinstance(item, list) and item and str(item[0]) == "zone"]
    filled = [item for zone in zones for item in zone
              if isinstance(item, list) and item and str(item[0]) == "filled_polygon"]
    assert filled
    forbidden = box(7.01, 1.01, 8.99, 2.99)
    for polygon in filled:
        pts = next(item for item in polygon if isinstance(item, list) and item and str(item[0]) == "pts")
        assert not Polygon([(float(p[1]), float(p[2])) for p in pts[1:]]).intersects(forbidden)


def test_real_footprints_are_routed_and_deterministic(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    first, second = tmp_path / "one", tmp_path / "two"
    assert not [f for f in generate_pcb(design(), first) if f["severity"] == "error"]
    generate_pcb(design(), second)
    text = first.read_text()
    assert text == second.read_text()
    assert "/unsafe/model.wrl" not in text
    root = sexpdata.loads(text)
    assert any(node[1:] == [1, 1] for node in descendants(root, "size"))
    assert nodes(root, "segment")
    assert any(node[-1] == "JOIN" for node in nodes(root, "net"))


def test_thermal_stencil_does_not_isolate_underlying_copper(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints/Test.pretty/R.kicad_mod"
    stencil = '(pad "" smd rect (at 1 0) (size 0.8 0.8) (layers "F.Paste" "F.Mask"))'
    path.write_text(FOOTPRINT.replace("(model", stencil + "\n  (model"))
    dest = tmp_path / "board"
    findings = generate_pcb({**design(), "layers": 4}, dest)
    assert not [f for f in findings if f["severity"] == "error"]
    root = sexpdata.loads(dest.read_text())
    assert nodes(root, "segment")
    assert any(len(node) == 3 and "F.Paste" in node[1:] and "F.Mask" in node[1:]
               for node in descendants(root, "layers"))


def test_blocked_route_reports_finding(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["constraints"]["keepouts"] = [{"x": 7, "y": 0, "width": 2, "height": 10}]
    dest = tmp_path / "board"
    findings = generate_pcb(board, dest)
    assert any(f["code"] == "route_blocked" for f in findings)
    assert not nodes(sexpdata.loads(dest.read_text()), "segment")


def test_missing_footprint_is_explicitly_approximate(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    dest = tmp_path / "board"
    findings = generate_pcb(design(), dest)
    assert any(f["severity"] == "error" and "footprint" in f["code"] for f in findings)
    unavailable = [f for f in findings if f["code"] == "footprint_unavailable"]
    assert unavailable
    assert all(str(tmp_path) not in f["message"] for f in unavailable)
    assert all("Trace's KiCad library has no such footprint; approximate pads" in f["message"] for f in unavailable)
    assert "SCHEMATIC-REVIEW-ONLY" in dest.read_text()


def test_footprint_copper_graphics_are_not_routed(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                    '(fp_line (start -2 0) (end 2 0) (stroke (width 0.2) (type default)) (layer "F.Cu"))'))
    dest = tmp_path / "board"
    findings = generate_pcb(design(), dest)
    assert any(f["code"] == "footprint_unavailable" for f in findings)
    assert not nodes(sexpdata.loads(dest.read_text()), "segment")


def test_placement_outside_board_prevents_routing(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["components"][0]["x"] = 0
    dest = tmp_path / "board"
    findings = generate_pcb(board, dest)
    assert any(f["code"] == "placement_out_of_bounds" for f in findings)
    assert not nodes(sexpdata.loads(dest.read_text()), "segment")


def test_tracks_respect_kicad_default_edge_clearance(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    for part in board["components"]:
        part["y"] = 0.6
    dest = tmp_path / "board"
    generate_pcb(board, dest)
    segments = [part for part in sexpdata.loads(dest.read_text())
                if isinstance(part, list) and part and str(part[0]) == "segment"]
    assert segments
    for segment in segments:
        fields = {str(item[0]): item[1:] for item in segment[1:]}
        for x, y in (fields["start"], fields["end"]):
            assert min(x, y, board["width"] - x, board["height"] - y) - fields["width"][0] / 2 >= 0.5


def test_four_layer_board_lists_inner_copper(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["layers"] = 4
    dest = tmp_path / "board"
    generate_pcb(board, dest)
    [layers] = nodes(sexpdata.loads(dest.read_text()), "layers")
    assert {"In1.Cu", "In2.Cu"} <= {entry[1] for entry in layers[1:] if isinstance(entry, list)}


def test_locator_hole_is_preserved_as_an_unconnected_obstacle(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                    '(pad "" np_thru_hole circle (at 0 2) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask"))'))
    dest = tmp_path / "board"
    findings = generate_pcb(design(), dest)
    assert not [f for f in findings if f["severity"] == "error"]
    assert sum(str(pad[2]) == "np_thru_hole" for pad in descendants(sexpdata.loads(dest.read_text()), "pad")) == 2


def test_assembly_reference_mode_preserves_fab_labels_and_polarity(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")', '''
        (property "Reference" "REF**" (at 0 -1) (layer "F.SilkS"))
        (fp_text user "${REFERENCE}" (at 0 0) (layer "F.Fab"))
        (fp_text user "+" (at 1 1) (layer "F.SilkS"))'''))
    board = design()
    board["constraints"]["assembly_references_only"] = True
    dest = tmp_path / "board"
    generate_pcb(board, dest)
    root = sexpdata.loads(dest.read_text())
    assert sum(node[1:] == [sexpdata.Symbol("yes")] for node in descendants(root, "hide")) == 2
    texts = descendants(root, "fp_text")
    assert sum(text[2] == "${REFERENCE}" for text in texts) == 2
    assert sum(str(text[1]) == "user" and text[2] == "+" for text in texts) == 2


def test_courtyard_overlap_is_reported(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                    '(fp_rect (start -5 -1) (end 5 1) (stroke (width 0.05) (type default)) (fill none) (layer "F.CrtYd"))'))
    findings = generate_pcb(design(), tmp_path / "board")
    assert any(f["code"] == "placement_overlap" for f in findings)


def test_a_placed_part_matches_the_pads_the_router_gets(tmp_path, monkeypatch):
    from tracecad import pcb

    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints/Test.pretty/R.kicad_mod"
    extra = '(pad "1" smd rect (at 0 2) (size 1 1) (layers "F.Cu"))'
    path.write_text(FOOTPRINT.replace("(model", extra + "\n  (model"))
    board = design()
    board["components"] = board["components"][:1]
    component = board["components"][0]
    component["rotation"] = 90
    component["pins"] = {"1": ""}
    board["layers"] = 4
    captured = []

    def capture(pads, *args):
        captured.extend(pads)
        return [], [], []

    monkeypatch.setattr(pcb, "route_multilayer", capture)
    pcb.write_board(board, tmp_path / "board")
    assert captured == pcb.place_part(component).pads
    assert [pad["net"] for pad in captured] == ["unconnected-(R1-Pad1)", "", "unconnected-(R1-Pad1)_1"]


def test_a_placed_part_matches_the_keepouts_the_router_gets(tmp_path, monkeypatch):
    from tracecad import pcb

    board = design()
    board.update(width=60, height=60, layers=4)
    component = {**board["components"][0], "footprint": "Espressif:ESP32-MINI-1",
                 "x": 30, "y": 30, "rotation": 90, "pins": {}}
    board["components"] = [component]
    captured = []

    def capture(pads, keepouts, *args):
        captured.extend(keepouts)
        return [], [], []

    monkeypatch.setattr(pcb, "route_multilayer", capture)
    pcb.write_board(board, tmp_path / "board")
    assert captured
    assert captured == pcb.place_part(component).keepouts


@pytest.mark.parametrize("graphic", [
    '(fp_circle (center 0 0) (end 3 0) (layer "F.CrtYd"))',
    ('(fp_arc (start -3 0) (mid 0 3) (end 3 0) (layer "F.CrtYd"))'
     '(fp_line (start -3 0) (end 3 0) (layer "F.CrtYd"))'),
])
def test_round_courtyards_are_measured(tmp_path, monkeypatch, graphic):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints/Test.pretty/R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")', graphic))
    board = design()
    board["components"][1]["x"] = 9.9
    findings = generate_pcb(board, tmp_path / "board")
    assert any(f["code"] == "placement_overlap" for f in findings)
    board["components"][1]["x"] = 10.1
    findings = generate_pcb(board, tmp_path / "board")
    assert not any(f["code"] in {"placement_overlap", "courtyard_unsupported"} for f in findings)


@pytest.mark.parametrize(("rotation", "center"), [(0, (10, 10)), (90, (6, 10))])
def test_round_courtyard_does_not_block_its_box_corners(tmp_path, monkeypatch, rotation, center):
    library(tmp_path, monkeypatch)
    root = tmp_path / "footprints/Test.pretty"
    (root / "R.kicad_mod").write_text(
        '(footprint "R" (layer "F.Cu")'
        ' (fp_circle (center 2 2) (end 7 2) (layer "F.CrtYd"))'
        ' (pad "1" smd rect (at 2 2) (size 0.2 0.2) (layers "F.Cu")))')
    (root / "Small.kicad_mod").write_text(
        '(footprint "Small" (layer "F.Cu")'
        ' (pad "1" smd rect (at 0 0) (size 0.2 0.2) (layers "F.Cu")))')
    board = design()
    board.update(width=30, height=30, autoroute=False)
    board["components"] = [
        {**board["components"][0], "x": 8, "y": 8, "rotation": rotation, "pins": {"1": "A"}},
        {**board["components"][1], "footprint": "Test:Small", "pins": {"1": "B"},
         "x": center[0] + 4, "y": center[1] + 4},
    ]
    findings = generate_pcb(board, tmp_path / "board")
    assert not any(f["code"] == "placement_overlap" for f in findings)
    board["components"][1].update(x=center[0] + 5.1, y=center[1])
    findings = generate_pcb(board, tmp_path / "board")
    assert any(f["code"] == "placement_overlap" for f in findings)


def test_arc_and_lines_courtyard_covers_its_bulge(tmp_path, monkeypatch):
    from shapely.geometry import Point

    from tracecad.pcb import place_part

    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints/Test.pretty/R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                    '(fp_arc (start -3 0) (mid 0 3) (end 3 0) (layer "F.CrtYd"))'
                    '(fp_line (start -3 0) (end 3 0) (layer "F.CrtYd"))'))
    courtyard = place_part(design()["components"][0]).courtyard
    assert courtyard.covers(Point(4, 7.9))
    assert not courtyard.covers(Point(6.8, 7.8))


def test_unmeasurable_courtyard_names_the_shape(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints/Test.pretty/R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                                      '(fp_curve (layer "F.CrtYd"))'))
    findings = generate_pcb(design(), tmp_path / "board")
    assert next(f["message"] for f in findings if f["code"] == "courtyard_unsupported") == (
        "R1: its courtyard uses fp_curve, which Trace cannot measure; placement cannot be verified "
        "and the board stays unrouted until the footprint is replaced.")
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                                      '(fp_circle (center 0 0) (layer "F.CrtYd"))'))
    findings = generate_pcb(design(), tmp_path / "board")
    assert any("its courtyard has a shape without coordinates" in f["message"] for f in findings)
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                                      '(fp_circle (center 0 0) (end 0 0) (layer "F.CrtYd"))'))
    findings = generate_pcb(design(), tmp_path / "board")
    assert any(f["code"] == "courtyard_unsupported" and "fp_circle" in f["message"] for f in findings)


def test_skipped_routing_names_what_blocks_it(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["components"] = [{**board["components"][0], "x": -5}]
    findings = generate_pcb(board, tmp_path / "board")
    assert next(f["message"] for f in findings if f["code"] == "route_unsupported") == (
        "Routing skipped until these errors are fixed: R1 placement_out_of_bounds.")
    board["height"] = 40
    board["components"] = [{**board["components"][0], "ref": f"R{i}", "y": i * 4} for i in range(1, 9)]
    findings = generate_pcb(board, tmp_path / "board")
    message = next(f["message"] for f in findings if f["code"] == "route_unsupported")
    assert message == ("Routing skipped until these errors are fixed: R1 placement_out_of_bounds, "
                       "R2 placement_out_of_bounds, R3 placement_out_of_bounds, R4 placement_out_of_bounds, "
                       "R5 placement_out_of_bounds and 3 more.")
    board = design()
    board["constraints"]["plane_cutouts"] = [{"x": 1, "y": 1, "width": 0.1, "height": 1}]
    findings = generate_pcb(board, tmp_path / "board")
    assert next(f["message"] for f in findings if f["code"] == "route_unsupported") == (
        "Routing skipped until these errors are fixed: invalid_plane_cutout.")
    board = design()
    board["components"] = [{**board["components"][0], "footprint": "Test:Missing"}]
    findings = generate_pcb(board, tmp_path / "board")
    assert next(f["message"] for f in findings if f["code"] == "route_unsupported") == (
        "Routing skipped until these errors are fixed: R1 footprint_unavailable.")


def test_skipped_routing_lists_each_ref_and_code_only_once(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["components"] = [{**board["components"][0], "ref": f"R{i}"} for i in range(1, 9)]
    findings = generate_pcb(board, tmp_path / "board")
    assert next(f["message"] for f in findings if f["code"] == "route_unsupported") == (
        "Routing skipped until these errors are fixed: R2 placement_overlap, R3 placement_overlap, "
        "R4 placement_overlap, R5 placement_overlap, R6 placement_overlap and 2 more.")


def test_only_safe_stock_models_are_retained(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    safe = "${KICAD10_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_0805.wrl"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")', f'''
        (model "{safe}")
        (model "${{KICAD10_3DMODEL_DIR}}/../secret.wrl")
        (model "${{KICAD10_3DMODEL_DIR}}/x.3dshapes/${{OTHER}}.wrl")
        (model "/unsafe/model.wrl")'''))
    dest = tmp_path / "board"
    generate_pcb(design(), dest)
    text = dest.read_text()
    assert safe in text
    assert "../secret.wrl" not in text
    assert "${OTHER}" not in text
    assert "/unsafe/model.wrl" not in text


def test_route_detours_around_obstacle():
    pads = [
        {"net": "A", "center": (2, 5), "shape": box(1.5, 4.5, 2.5, 5.5), "front": True},
        {"net": "A", "center": (8, 5), "shape": box(7.5, 4.5, 8.5, 5.5), "front": True},
        {"net": "B", "center": (5, 5), "shape": box(4.5, 4.5, 5.5, 5.5), "front": True},
    ]
    segments, findings = route_nets(pads, [], 10, 10)
    assert not findings
    assert len(segments) == 3


def test_two_layer_board_routes_a_net_with_three_pads(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["height"] = 20
    board["components"].append({"ref": "R3", "value": "1k", "footprint": "Test:R", "x": 8, "y": 14,
                                "rotation": 0, "pins": {"1": "JOIN", "2": "C"}})
    dest = tmp_path / "board"
    findings = generate_pcb(board, dest)
    assert not [finding for finding in findings if finding["code"].startswith("route_")]
    text = dest.read_text()
    assert text.count("(segment ") >= 2
    assert "In1.Cu" not in text


@pytest.mark.parametrize(("codes", "replaced"), [
    ([], True), (["route_blocked"], True), (["route_blocked"] * 2, False), (["route_budget"], False),
])
def test_two_layer_board_keeps_simple_routes_unless_fewer_nets_stay_open(tmp_path, monkeypatch, codes, replaced):
    from tracecad import pcb

    simple = [{"severity": "warning", "code": "route_unsupported", "message": net} for net in ("X", "Y")]
    grid = [{"severity": "error", "code": code, "message": "open"} for code in codes]
    library(tmp_path, monkeypatch)
    monkeypatch.setattr(pcb, "route_nets", lambda *_: ([("JOIN", (5, 5), (11, 5))], simple))
    monkeypatch.setattr(pcb, "route_multilayer",
                        lambda *_: ([("JOIN", (5, 5), (11, 5), 0.25, "B.Cu")], [("JOIN", 5, 5)], grid))
    dest = tmp_path / "board"
    findings = [item for item in generate_pcb(design(), dest) if item["code"].startswith("route_")]
    assert findings == (grid if replaced else simple)
    assert ("(via " in dest.read_text()) is replaced


def test_two_layer_board_beyond_the_router_limit_keeps_its_simple_routes(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["width"], board["height"] = 80, 20
    board["components"] += [
        {"ref": ref, "value": "1k", "footprint": "Test:R", "x": x, "y": 14, "rotation": 0, "pins": pins}
        for ref, x, pins in (("R3", 8, {"1": "BUS", "2": "C"}), ("R4", 20, {"1": "BUS", "2": "D"}),
                             ("R5", 32, {"1": "BUS", "2": "E"}))]
    dest = tmp_path / "board"
    findings = generate_pcb(board, dest)
    assert [finding["code"] for finding in findings if finding["code"].startswith("route_")] == ["route_unsupported"]
    assert "(segment " in dest.read_text()


def test_official_mini_keepout_is_preserved_and_blocks_routing(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["width"], board["height"] = 40, 40
    board["components"] = [
        {"ref": "U1", "value": "ESP32", "footprint": "Espressif:ESP32-MINI-1",
         "x": 20, "y": 20, "rotation": 0, "pins": {"1": "A"}},
        {"ref": "R1", "value": "1k", "footprint": "Test:R",
         "x": 5, "y": 10, "rotation": 0, "pins": {"1": "X", "2": "Y"}},
        {"ref": "R2", "value": "1k", "footprint": "Test:R",
         "x": 35, "y": 10, "rotation": 0, "pins": {"1": "Y", "2": "Z"}},
    ]
    dest = tmp_path / "board"
    findings = generate_pcb(board, dest)
    assert not any(f["code"] == "footprint_unavailable" for f in findings)
    assert '(layers "*.Cu")' in dest.read_text()
    assert '(keepout ' in dest.read_text()
    parsed = sexpdata.loads(dest.read_text())
    from shapely.geometry import LineString
    keepout = box(13.4, 7.8, 26.6, 13.2)
    segments = [part for part in parsed if isinstance(part, list) and part and str(part[0]) == "segment"]
    assert segments
    for segment in segments:
        points = [part[1:3] for part in segment if isinstance(part, list) and part and str(part[0]) in {"start", "end"}]
        assert not LineString(points).intersects(keepout)


@pytest.mark.parametrize("angle, bounds", [
    (0, (13.4, 7.8, 26.6, 13.2)),
    (90, (26.8, 13.4, 32.2, 26.6)),
])
def test_native_antenna_zone_follows_module_placement(tmp_path, angle, bounds):
    from shapely.geometry import Polygon

    board = design()
    board.update(width=40, height=40, components=[{
        "ref": "U1", "value": "ESP32", "footprint": "Espressif:ESP32-MINI-1",
        "x": 20, "y": 20, "rotation": angle, "pins": {"1": "GND"},
    }])
    dest = tmp_path / "board.kicad_pcb"
    generate_pcb(board, dest)
    node = sexpdata.loads(dest.read_text())
    for tag in ("footprint", "zone", "polygon", "pts"):
        node = next(p for p in node if isinstance(p, list) and str(p[0]) == tag)
    polygon = Polygon([p[1:3] for p in node[1:]])
    assert polygon.symmetric_difference(box(*bounds)).area < 1e-8


def test_unrelated_footprint_zone_is_rejected(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")', '(zone (layers "*.Cu"))'))
    dest = tmp_path / "board"
    findings = generate_pcb(design(), dest)
    assert any(f["code"] == "footprint_unavailable" for f in findings)
    assert "(segment " not in dest.read_text()


@pytest.mark.kicad
def test_clockwise_rotation_matches_native_pad_placement_and_route(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(at -1 0) (size 1 1)', '(at -1 0) (size 0.8 0.6)'))
    board = design()
    board["components"][0]["rotation"] = 90
    dest = tmp_path / "board.kicad_pcb"
    findings = generate_pcb(board, dest)
    assert not [finding for finding in findings if finding["severity"] == "error"]
    svg = tmp_path / "copper.svg"
    subprocess.run(
        [os.environ["KICAD_CLI"], "pcb", "export", "svg", "-l", "F.Cu",
         "--mode-single", "--exclude-drawing-sheet", "-o", str(svg), str(dest)],
        check=True, capture_output=True, text=True,
    )
    paths = ET.parse(svg).findall(".//{http://www.w3.org/2000/svg}path")
    polygons = [
        [(float(x), float(y)) for x, y in re.findall(r"(-?\d+\.\d+),(-?\d+\.\d+)", path.get("d", ""))]
        for path in paths
    ]
    small_pad = [points for points in polygons if len(points) == 4
                 and max(x for x, _ in points) - min(x for x, _ in points) < 0.9
                 and max(x for x, _ in points) < 5]
    assert len(small_pad) == 1
    assert max(x for x, _ in small_pad[0]) - min(x for x, _ in small_pad[0]) == pytest.approx(0.6, abs=0.001)
    assert sum(y for _, y in small_pad[0]) / 4 == pytest.approx(4)
    parsed = sexpdata.loads(dest.read_text())
    segments = [part for part in parsed if isinstance(part, list) and part and str(part[0]) == "segment"]
    ends = [tuple(item[1:3]) for segment in segments for item in segment
            if isinstance(item, list) and item and str(item[0]) in {"start", "end"}]
    assert (4, 6) in ends


def test_clockwise_rotation_applies_to_asymmetric_courtyard(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                    '(fp_rect (start -4 -0.5) (end 1 0.5) (stroke (width 0.05) (type default)) (fill none) (layer "F.CrtYd"))'))
    board = design()
    board["components"] = board["components"][:1]
    board["components"][0]["rotation"] = 90
    board["constraints"]["keepouts"] = [{"x": 3.8, "y": 0.8, "width": 0.4, "height": 0.4}]
    findings = generate_pcb(board, tmp_path / "board")
    assert any(finding["code"] == "placement_keepout" for finding in findings)


def test_clockwise_rotation_applies_to_antenna_keepout(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["width"], board["height"] = 40, 40
    board["components"] = [
        {"ref": "U1", "value": "ESP32", "footprint": "Espressif:ESP32-MINI-1",
         "x": 20, "y": 20, "rotation": 90, "pins": {"1": "A"}},
        {"ref": "R1", "value": "1k", "footprint": "Test:R",
         "x": 30, "y": 20, "rotation": 0, "pins": {"1": "X", "2": "Y"}},
    ]
    findings = generate_pcb(board, tmp_path / "board")
    assert any(finding["code"] == "placement_keepout" and finding.get("ref") == "R1"
               for finding in findings)
