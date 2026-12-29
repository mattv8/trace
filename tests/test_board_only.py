import csv
import json
import os
import subprocess

import pytest
import sexpdata
from pydantic import ValidationError

from tracecad.engine import Component, generate
from tracecad.worker import run_job


def _part(footprint, pins, **overrides):
    return {
        "ref": "TP1", "value": "Feature", "footprint": footprint,
        "pins": pins, "x": 20, "y": 12, "assembly": "board-only", **overrides,
    }


def _design(feature):
    return {
        "name": "board-only", "width": 40, "height": 25, "layers": 2, "components": [
            {"ref": "R1", "value": "1k", "footprint": "Resistor_SMD:R_0603_1608Metric",
             "pins": {"1": "SIGNAL", "2": "GND"}, "x": 10, "y": 8},
            {"ref": "R2", "value": "1k", "footprint": "Resistor_SMD:R_0603_1608Metric",
             "pins": {"1": "SIGNAL", "2": "GND"}, "x": 10, "y": 16},
            feature,
        ],
    }


def _items(node, tag):
    return [item for item in node if isinstance(item, list) and item and str(item[0]) == tag]


def _feature_footprint(tmp_path, feature):
    root = sexpdata.loads((tmp_path / "board.kicad_pcb").read_text())
    return next(footprint for footprint in _items(root, "footprint") if footprint[1] == feature["footprint"])


def _check_parity(tmp_path):
    report = tmp_path / "parity.json"
    result = subprocess.run(
        [os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json", "--schematic-parity",
         "--output", str(report), str(tmp_path / "board.kicad_pcb")],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed to fetch schematic netlist" not in (result.stdout + result.stderr).lower()
    parity = json.loads(report.read_text())["schematic_parity"]
    assert not parity, parity


def test_board_only_is_optional_and_keeps_unnumbered_hole_pinless():
    component = Component.model_validate(_part("MountingHole:MountingHole_3.2mm_M3", {}))
    assert component.model_dump(exclude_none=True)["assembly"] == "board-only"
    assert component.pins == {}

    installed = _design(None)["components"][0]
    assert "assembly" not in Component.model_validate(installed).model_dump(exclude_none=True)
    with pytest.raises(ValidationError, match="pins"):
        Component.model_validate({**installed, "pins": {}})


@pytest.mark.parametrize(("updates", "message"), [
    ({"footprint": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"}, "footprint"),
    ({"footprint": "TestPoint:TestPoint_Keystone_5000-5004_Miniature"}, "footprint"),
    ({"mpn": "5000"}, "mpn"),
    ({"pins": {"1": "SIGNAL", "2": "GND"}}, "net"),
    ({"mcu": {"target": "esp32"}}, "mcu"),
    ({"non_programmable": {"mpn": "Chip", "reason": "Fixed-function device",
                           "source": "https://example.com/part"}}, "non_programmable"),
])
def test_board_only_rejects_installed_parts_programming_and_multiple_nets(updates, message):
    part = _part("TestPoint:TestPoint_Pad_1.5x1.5mm", {"1": "SIGNAL"})
    with pytest.raises(ValidationError, match=message):
        Component.model_validate(part | updates)


@pytest.mark.kicad
@pytest.mark.parametrize("footprint", [
    "TestPoint:TestPoint_Pad_1.5x1.5mm",
    "TestPoint:TestPoint_Pad_D1.5mm",
    "MountingHole:MountingHole_3.2mm_M3_Pad",
])
def test_numbered_feature_retains_its_net_and_matches_native_symbol(tmp_path, footprint):
    feature = _part(footprint, {"1": "SIGNAL"})
    findings = generate(_design(feature), tmp_path)
    assert not [finding for finding in findings if finding.get("ref") == feature["ref"]], findings
    _check_parity(tmp_path)
    pad, = _items(_feature_footprint(tmp_path, feature), "pad")
    assert _items(pad, "net")[0][2] == "SIGNAL"


@pytest.mark.kicad
@pytest.mark.parametrize(("footprint", "pad_type", "size"), [
    ("MountingHole:MountingHole_3.2mm_M3", "np_thru_hole", 3.2),
    ("Fiducial:Fiducial_1mm_Mask2mm", "smd", 1.0),
])
def test_unnumbered_feature_keeps_geometry_and_matches_native_symbol(tmp_path, footprint, pad_type, size):
    feature = _part(footprint, {})
    findings = generate(_design(feature), tmp_path)
    assert not [finding for finding in findings if finding.get("ref") == feature["ref"]], findings
    _check_parity(tmp_path)
    node = _feature_footprint(tmp_path, feature)
    pad, = _items(node, "pad")
    assert (pad[1], str(pad[2]), str(pad[3])) == ("", pad_type, "circle")
    assert _items(pad, "size")[0][1:] == [size, size]
    assert not _items(pad, "net")
    if pad_type == "np_thru_hole":
        assert _items(pad, "drill")[0][1:] == [size]
    assert {"exclude_from_bom", "exclude_from_pos_files"} <= set(map(str, _items(node, "attr")[0][1:]))


@pytest.mark.kicad
def test_numbered_board_only_footprint_requires_pins(tmp_path):
    feature = _part("MountingHole:MountingHole_3.2mm_M3_Pad", {})
    findings = generate(_design(feature), tmp_path)
    assert any(finding.get("ref") == feature["ref"] and finding["code"] == "footprint_unavailable"
               for finding in findings), findings


@pytest.mark.kicad
@pytest.mark.parametrize("change", ["x", "y", "rotation", "net"])
def test_manufacturing_blocks_a_board_only_feature_that_differs_from_design(tmp_path, change):
    feature = _part("TestPoint:TestPoint_Pad_1.5x1.5mm", {"1": "SIGNAL"}, rotation=90)
    source = tmp_path / "source"
    source.mkdir()
    generate(_design(feature), source)
    path = source / "board.kicad_pcb"
    root = sexpdata.loads(path.read_text())
    footprint = next(node for node in _items(root, "footprint") if node[1] == feature["footprint"])
    if change == "net":
        pad, = _items(footprint, "pad")
        ground = next(net for net in _items(root, "net") if net[2] == "GND")
        _items(pad, "net")[0][:] = ground
    else:
        at, = _items(footprint, "at")
        at[{"x": 1, "y": 2, "rotation": 3}[change]] += 2
    path.write_text(sexpdata.dumps(root))

    result = run_job(source, tmp_path / "out", "manufacturing", revision="board-only")
    assert result["gate"]["status"] == "blocked", result
    assert any(finding["code"] == "manufacturing_parity_mismatch" and feature["ref"] in finding["message"]
               for finding in result["gate"]["blockers"]), result


@pytest.mark.kicad
def test_native_npth_is_drilled_but_not_in_manufacturing_bom_or_positions(tmp_path):
    hole = _part("MountingHole:MountingHole_3.2mm_M3", {}, ref="H1", rotation=90)
    fiducial = _part("Fiducial:Fiducial_1mm_Mask2mm", {}, ref="FID1", x=30)
    design = _design(hole)
    design["components"].append(fiducial)
    source = tmp_path / "source"
    source.mkdir()
    generate(design, source)
    out = tmp_path / "out"
    result = run_job(source, out, "manufacturing", revision="board-only")
    assert not any(finding["code"].startswith("manufacturing_parity_") for finding in result["findings"]), result
    for name, column in (("bom.csv", "Reference"), ("position.csv", "Ref")):
        with (out / name).open(newline="") as file:
            assert {row[column] for row in csv.DictReader(file)} == {"R1", "R2"}
    drill, = out.glob("*.drl")
    contents = drill.read_text()
    assert "C3.200" in contents and "NPTH" in contents, contents


@pytest.mark.kicad
@pytest.mark.parametrize("copper", [
    '(segment (start 16 12) (end 24 12) (width 0.25) (layer "F.Cu") (net 2))',
    '(via (at 20 12) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2))',
], ids=["track", "via"])
def test_native_drc_rejects_copper_through_npth(tmp_path, copper):
    generate(_design(_part("MountingHole:MountingHole_3.2mm_M3", {}, ref="H1")), tmp_path)
    board = tmp_path / "board.kicad_pcb"
    root = sexpdata.loads(board.read_text())
    root.append(sexpdata.loads(copper))
    board.write_text(sexpdata.dumps(root))

    report = tmp_path / "drc.json"
    result = subprocess.run(
        [os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json", "--output", str(report), str(board)],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    violations = json.loads(report.read_text())["violations"]
    assert any("hole" in item["type"] and any("H1" in part["description"] for part in item["items"])
               for item in violations), violations
