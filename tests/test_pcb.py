import os
import re
import subprocess
import xml.etree.ElementTree as ET

import pytest
import sexpdata
from shapely.geometry import box

from tracecad.pcb import generate_pcb
from tracecad.routing import route_nets

FOOTPRINT = '''(footprint "R" (version 20240108) (generator pcbnew)
  (layer "F.Cu")
  (pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
  (model "/unsafe/model.wrl"))
'''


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


def test_real_footprints_are_routed_and_deterministic(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    first, second = tmp_path / "one", tmp_path / "two"
    assert not [f for f in generate_pcb(design(), first) if f["severity"] == "error"]
    generate_pcb(design(), second)
    text = first.read_text()
    assert text == second.read_text()
    assert "/unsafe/model.wrl" not in text
    assert '(size 1 1)' in text
    assert '(segment ' in text
    assert '"JOIN"' in text
    sexpdata.loads(text)


def test_thermal_stencil_does_not_isolate_underlying_copper(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints/Test.pretty/R.kicad_mod"
    stencil = '(pad "" smd rect (at 1 0) (size 0.8 0.8) (layers "F.Paste" "F.Mask"))'
    path.write_text(FOOTPRINT.replace("(model", stencil + "\n  (model"))
    dest = tmp_path / "board"
    findings = generate_pcb({**design(), "layers": 4}, dest)
    assert not [f for f in findings if f["severity"] == "error"]
    assert '(segment ' in dest.read_text()
    assert '(layers "F.Paste" "F.Mask")' in dest.read_text()


def test_blocked_route_reports_finding(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["constraints"]["keepouts"] = [{"x": 7, "y": 0, "width": 2, "height": 10}]
    dest = tmp_path / "board"
    findings = generate_pcb(board, dest)
    assert any(f["code"] == "route_blocked" for f in findings)
    assert '(segment ' not in dest.read_text()


def test_missing_footprint_is_explicitly_approximate(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    dest = tmp_path / "board"
    findings = generate_pcb(design(), dest)
    assert any(f["severity"] == "error" and "footprint" in f["code"] for f in findings)
    assert "SCHEMATIC-REVIEW-ONLY" in dest.read_text()


def test_footprint_copper_graphics_are_not_routed(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                    '(fp_line (start -2 0) (end 2 0) (stroke (width 0.2) (type default)) (layer "F.Cu"))'))
    dest = tmp_path / "board"
    findings = generate_pcb(design(), dest)
    assert any(f["code"] == "footprint_unavailable" for f in findings)
    assert "(segment " not in dest.read_text()


def test_placement_outside_board_prevents_routing(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["components"][0]["x"] = 0
    dest = tmp_path / "board"
    findings = generate_pcb(board, dest)
    assert any(f["code"] == "placement_out_of_bounds" for f in findings)
    assert "(segment " not in dest.read_text()


def test_tracks_respect_kicad_default_edge_clearance(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    for part in board["components"]:
        part["y"] = 0.6
    dest = tmp_path / "board"
    findings = generate_pcb(board, dest)
    assert any(f["code"] == "route_blocked" for f in findings)
    assert "(segment " not in dest.read_text()


def test_four_layer_board_lists_inner_copper(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    board = design()
    board["layers"] = 4
    dest = tmp_path / "board"
    generate_pcb(board, dest)
    assert '"In1.Cu"' in dest.read_text()
    assert '"In2.Cu"' in dest.read_text()


def test_locator_hole_is_preserved_as_an_unconnected_obstacle(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                    '(pad "" np_thru_hole circle (at 0 2) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask"))'))
    dest = tmp_path / "board"
    findings = generate_pcb(design(), dest)
    assert not [f for f in findings if f["severity"] == "error"]
    assert dest.read_text().count("np_thru_hole") == 2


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
    assert dest.read_text().count("(hide yes)") == 2
    assert dest.read_text().count('"${REFERENCE}"') == 2
    assert dest.read_text().count('fp_text user "+"') == 2


def test_courtyard_overlap_is_reported(tmp_path, monkeypatch):
    library(tmp_path, monkeypatch)
    path = tmp_path / "footprints" / "Test.pretty" / "R.kicad_mod"
    path.write_text(FOOTPRINT.replace('(model "/unsafe/model.wrl")',
                    '(fp_rect (start -5 -1) (end 5 1) (stroke (width 0.05) (type default)) (fill none) (layer "F.CrtYd"))'))
    findings = generate_pcb(design(), tmp_path / "board")
    assert any(f["code"] == "placement_overlap" for f in findings)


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


@pytest.mark.skipif(not os.getenv("KICAD_CLI"), reason="requires KiCad")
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
