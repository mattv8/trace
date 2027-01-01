"""Project C6 modules carry an antenna rule area in their footprint."""

import json
import os
import subprocess

import pytest
import sexpdata
from shapely import affinity
from shapely.geometry import box

from tracecad import pcb
from tracecad.project_footprints import footprint_node


def design(rotation=0, identifier="c6", explicit=True):
    pads = [{"number": "49", "x": x + 1, "y": y + 2, "width": 1,
             "height": 1, "shape": "rect"}
            for x in (-1.975, 0, 1.975) for y in (-1.975, 0, 1.975)]
    pads.append({"number": "1", "x": -4.9, "y": -2, "width": 0.7,
                 "height": 0.7, "shape": "rect"})
    definition = {"source": "manufacturer drawing", "courtyard": {"x": -7, "y": -5, "width": 16, "height": 14},
                  "outline": {"x": -6, "y": -4.5, "width": 14, "height": 13}, "pads": pads}
    if explicit:
        definition["antenna_keepout"] = "esp32-c6-mini-1"
    return {"name": "antenna", "width": 60, "height": 60, "layers": 2,
            "autoroute": True, "constraints": {}, "components": [
                {"ref": "U1", "value": "esp32-c6-mini-1", "footprint": f"Project:{identifier}",
                 "x": 29, "y": 28, "rotation": rotation, "pins": {"1": "A", "49": "GND"}}],
            "project_footprints": {identifier: definition}}


def items(node, name):
    return [part for part in node if isinstance(part, list) and part and str(part[0]) == name]


@pytest.mark.parametrize("change", ["missing", "polygon", "layer", "tracks"])
def test_saved_c6_antenna_preflight_rejects_changes(tmp_path, change):
    from tracecad.sim.parity import c6_antenna_findings

    data = design()
    path = tmp_path / "board"
    pcb.write_board(data, path)
    root = sexpdata.loads(path.read_text())
    footprint = items(root, "footprint")[0]
    zone = items(footprint, "zone")[0]
    if change == "missing":
        footprint.remove(zone)
        data["project_footprints"]["c6"].pop("antenna_keepout")
    elif change == "polygon":
        items(items(items(zone, "polygon")[0], "pts")[0], "xy")[0][1] += 1
    elif change == "layer":
        items(zone, "layers")[0][1:] = ["F.Cu"]
    else:
        items(items(zone, "keepout")[0], "tracks")[0][1] = sexpdata.Symbol("allowed")
    path.write_text(sexpdata.dumps(root))
    findings = c6_antenna_findings(data, path)
    assert findings and "save a new revision" in findings[0]["message"].lower()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270, 37])
def test_saved_c6_antenna_preflight_accepts_valid_board(tmp_path, rotation):
    from tracecad.sim.parity import c6_antenna_findings

    data = design(rotation)
    path = tmp_path / "board"
    pcb.write_board(data, path)
    assert c6_antenna_findings(data, path) == []


@pytest.mark.parametrize("identity", ["value", "mpn", "identifier", "field"])
def test_saved_c6_antenna_preflight_detects_each_identity(tmp_path, identity):
    from tracecad.sim.parity import c6_antenna_findings

    data = design()
    path = tmp_path / "board"
    pcb.write_board(data, path)
    root = sexpdata.loads(path.read_text())
    footprint = items(root, "footprint")[0]
    footprint.remove(items(footprint, "zone")[0])
    path.write_text(sexpdata.dumps(root))
    component = data["components"][0]
    component["value"] = "other"
    if identity != "field":
        data["project_footprints"]["c6"].pop("antenna_keepout")
    if identity == "value":
        component["value"] = "ESP32-C6-MINI-1"
    elif identity == "mpn":
        component["mpn"] = "ESP32-C6-MINI-1"
    elif identity == "identifier":
        data["project_footprints"]["esp32-c6-mini-1"] = data["project_footprints"].pop("c6")
        component["footprint"] = "Project:esp32-c6-mini-1"
    assert c6_antenna_findings(data, path)


def test_saved_antenna_preflight_ignores_unrelated_parts(tmp_path):
    from tracecad.sim.parity import c6_antenna_findings

    data = design(explicit=False)
    data["components"][0]["value"] = "ESP32-C6-MINI-1U"
    path = tmp_path / "board"
    pcb.write_board(data, path)
    assert c6_antenna_findings(data, path) == []


@pytest.mark.kicad
def test_native_checks_refuse_legacy_c6_without_antenna(tmp_path):
    from tracecad.engine import generate
    from tracecad.worker import run_job

    data = design()
    source = tmp_path / "source"
    source.mkdir()
    generated = generate(data, source)
    data["project_footprints"]["c6"].pop("antenna_keepout")
    (source / "design.json").write_text(json.dumps(data))
    path = source / "board.kicad_pcb"
    root = sexpdata.loads(path.read_text())
    footprint = items(root, "footprint")[0]
    footprint.remove(items(footprint, "zone")[0])
    path.write_text(sexpdata.dumps(root))
    result = run_job(source, tmp_path / "output", "checks", generated)
    assert result["status"] == "failed"
    assert any(f["code"] == "c6_antenna_unverified" and "save a new revision" in f["message"].lower()
               for f in result["findings"])


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_project_zone_follows_placement(rotation):
    data = design(rotation)
    component = data["components"][0]
    placed = pcb.place_part(component, data["project_footprints"])
    expected = affinity.translate(
        affinity.rotate(box(-20.6, -24, 22.6, -3.6), rotation, origin=(0, 0)), 29, 28)
    assert len(placed.keepouts) == 1
    assert placed.keepouts[0].symmetric_difference(expected).area < 1e-8


def test_identifier_adds_zone_without_explicit_field():
    data = design(identifier="esp32-c6-mini-1-n8", explicit=False)
    assert items(footprint_node("esp32-c6-mini-1-n8", data["project_footprints"]["esp32-c6-mini-1-n8"]), "zone")


def test_import_geometry_keeps_rule_area_local_when_rotated(tmp_path):
    from tracecad.board_import import verify_geometry

    data = design()
    first, second = tmp_path / "first", tmp_path / "second"
    pcb.write_board(data, first)
    data["components"][0].update(rotation=90, x=32, y=29)
    pcb.write_board(data, second)
    verify_geometry(sexpdata.loads(first.read_text()), sexpdata.loads(second.read_text()), set())


@pytest.mark.parametrize(("value", "mpn"), [
    (" ESP32-C6-MINI-1 ", "other"),
    ("other", " esp32-c6-mini-1-n8 "),
])
def test_any_component_identity_requires_zone(tmp_path, value, mpn):
    data = design(explicit=False)
    data["components"][0].update(value=value, mpn=mpn)
    findings = pcb.write_board(data, tmp_path / "board").findings
    assert any(f["code"] == "footprint_unavailable" for f in findings)


@pytest.mark.parametrize("remove", [True, False])
def test_bad_anchor_is_rejected(tmp_path, remove):
    data = design()
    pads = data["project_footprints"]["c6"]["pads"]
    if remove:
        pads.pop(0)
    else:
        pads[-1]["x"] += 0.1
    assert any(f["code"] == "footprint_unavailable" for f in pcb.write_board(data, tmp_path / "board").findings)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("drilled", [False, True])
def test_project_pad_or_drill_in_antenna_is_rejected(tmp_path, rotation, drilled):
    from tracecad.router_exchange import dsn

    data = design(rotation)
    data["layers"] = 4
    pad = data["project_footprints"]["c6"]["pads"][-1]
    pad.update(height=4.0, width=4.0 if drilled else 0.7)
    if drilled:
        pad.update(shape="circle", drill=3.5)
    component = data["components"][0]
    with pytest.raises(ValueError, match="antenna"):
        pcb.place_part(component, data["project_footprints"])
    findings = pcb.write_board(data, tmp_path / "board").findings
    assert any(f["code"] == "footprint_unavailable" for f in findings)
    with pytest.raises(ValueError, match="footprints of U1"):
        dsn(data)


def test_unused_valid_c6_still_has_normalized_library(tmp_path):
    from tracecad.kicad_libraries import prepare_libraries

    data = design()
    data["components"] = []
    (tmp_path / "design.json").write_text(json.dumps(data))
    (tmp_path / "board.kicad_sch").write_text("(kicad_sch (lib_symbols))")
    prepare_libraries(tmp_path)
    node = sexpdata.loads((tmp_path / "Project.pretty/c6.kicad_mod").read_text())
    assert node[1] == "c6"
    assert len(items(node, "zone")) == 1
    assert items(node, "version")


@pytest.mark.parametrize("name", ["ESP32-C6-MINI-1U", "ESP32-C6-MINI-10", "other"])
def test_unrelated_parts_do_not_require_zone(tmp_path, name):
    data = design(explicit=False)
    data["components"][0]["value"] = name
    assert not any(f["code"] == "footprint_unavailable" for f in pcb.write_board(data, tmp_path / "board").findings)


@pytest.mark.kicad
@pytest.mark.parametrize(("rotation", "track"), [(0, (30, 15)), (90, (45, 30))])
def test_native_project_library_and_antenna_rule_area(tmp_path, rotation, track):
    from tracecad.engine import generate
    from tracecad.kicad_libraries import prepare_libraries
    from tracecad.worker import run_job

    data = design(rotation)
    data["layers"] = 4
    if rotation == 90:
        data["components"][0].update(x=32, y=29)
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    generated = generate(data, source)
    assert not [f for f in generated if f["severity"] == "error"]
    result = run_job(source, output, "checks", generated)
    assert not [f for f in result["findings"] if f["severity"] == "error"], result
    assert not any("lib_footprint_mismatch" in str(f) for f in result["findings"])
    report = json.loads((output / "parity.json").read_text())
    assert report["schematic_parity"] == []
    assert not any(item["type"] == "lib_footprint_mismatch" for item in report["violations"])
    prepare_libraries(source)
    library = sexpdata.loads((source / "Project.pretty/c6.kicad_mod").read_text())
    assert len(items(library, "zone")) == 1
    path, report_path = output / "board.kicad_pcb", tmp_path / "drc.json"
    board = sexpdata.loads(path.read_text())
    s = sexpdata.Symbol
    board.append([s("segment"), [s("start"), *track], [s("end"), track[0] + 1, track[1]],
                  [s("width"), 0.25], [s("layer"), "F.Cu"], [s("net"), 1]])
    path.write_text(sexpdata.dumps(board))
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json",
                    "-o", str(report_path), str(path)], check=True, capture_output=True, text=True)
    assert any(item["type"] == "items_not_allowed" for item in json.loads(report_path.read_text())["violations"])
