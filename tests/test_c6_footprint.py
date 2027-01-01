"""The pinned KiCad C6 module includes its antenna rule area and nine ground lands."""

import json
import os
import subprocess
import xml.etree.ElementTree as ET

import pytest
import sexpdata
from shapely import affinity
from shapely.geometry import box

from tracecad import pcb
from tracecad.engine import generate
from tracecad.kicad_libraries import prepare_libraries
from tracecad.sim.parity import board_parity, manufacturing_parity

FOOTPRINT = "RF_Module:ESP32-C6-MINI-1"


def component(rotation=0):
    return {"ref": "U1", "value": "ESP32-C6-MINI-1", "footprint": FOOTPRINT,
            "x": 40, "y": 40, "rotation": rotation, "pins": {"49": "GND"}}


@pytest.mark.kicad
@pytest.mark.parametrize("rotation", [0, 90, 180, 270, 37])
def test_stock_c6_preserves_all_ground_lands_and_antenna(rotation):
    placed = pcb.place_part(component(rotation))
    lands = [pad for pad in placed.pads if pad["number"] == "49"]
    assert len(lands) == 9
    assert all(pad["net"] == "GND" for pad in lands)
    expected = affinity.translate(
        affinity.rotate(box(-21.6, -26, 21.6, -5.6), rotation, origin=(0, 0)), 40, 40)
    assert len(placed.keepouts) == 1
    assert placed.keepouts[0].symmetric_difference(expected).area < 1e-8


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_reviewed_stock_antenna_survives_silkscreen_edits(tmp_path):
    from tracecad.artwork import inspect_artwork
    from tracecad.sim.parity import c6_antenna_findings

    design = {"name": "c6", "width": 80, "height": 80, "layers": 2, "components": [component(90)]}
    source = inspect_artwork(design, "U1")
    line = next(mark for mark in source["marks"] if mark["kind"] == "fp_line")
    x, y = line["start"]
    design["artwork"] = [{"ref": "U1", "source": source["source"], "mark": line["mark"], "start": [x + 0.1, y]}]
    board = tmp_path / "board.kicad_pcb"
    pcb.generate_pcb(design, board)
    assert "TraceArtwork:" in board.read_text()
    assert c6_antenna_findings(design, board) == []


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_stock_c6_antenna_preflight_accepts_native_rewrite(tmp_path):
    from tracecad.sim.parity import c6_antenna_findings
    from tracecad.worker import run_job

    design = {"name": "c6", "width": 80, "height": 80, "layers": 2,
              "components": [{**component(), "pins": {str(pin): "" for pin in range(1, 54)}}]}
    source = tmp_path / "source"
    source.mkdir()
    findings = generate(design, source)
    assert c6_antenna_findings(design, source / "board.kicad_pcb") == []
    result = run_job(source, tmp_path / "output", "checks", findings)
    assert result["status"] != "failed", result
    assert c6_antenna_findings(design, tmp_path / "output" / "board.kicad_pcb") == []


def test_modified_stock_c6_is_rejected_before_parsing(tmp_path, monkeypatch):
    root = tmp_path / "RF_Module.pretty"
    root.mkdir()
    (root / "ESP32-C6-MINI-1.kicad_mod").write_bytes(b"not a footprint")
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="untrusted"):
        pcb.place_part(component())


@pytest.mark.kicad
def test_native_drc_detects_disconnected_ground_land(tmp_path):
    board = {"name": "c6", "width": 60, "height": 60, "layers": 2,
             "autoroute": True, "constraints": {},
             "components": [{**component(), "x": 30, "y": 30}]}
    path = tmp_path / "board.kicad_pcb"
    findings = pcb.generate_pcb(board, path)
    assert not [finding for finding in findings if finding["severity"] == "error"]
    root = sexpdata.loads(path.read_text())
    segments = [item for item in root if isinstance(item, list) and item and str(item[0]) == "segment"]
    assert segments

    def drc():
        report = tmp_path / "drc.json"
        subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json",
                        "-o", str(report), str(path)], check=True, capture_output=True, text=True)
        return json.loads(report.read_text())

    clean = drc()
    assert not clean["unconnected_items"]
    assert not [item for item in clean["violations"] if item["severity"] == "error"]
    root.remove(segments[0])
    path.write_text(sexpdata.dumps(root))
    assert drc()["unconnected_items"]


@pytest.mark.kicad
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_native_schematic_and_normalized_board_parity(tmp_path, rotation):
    part = {**component(rotation), "pins": {str(pin): "GND" if pin in (1, 49) else "" for pin in range(1, 54)}}
    design = {"name": "c6", "width": 80, "height": 80, "layers": 2,
              "components": [part]}
    findings = generate(design, tmp_path)
    assert not [finding for finding in findings if finding["severity"] == "error"], findings
    prepare_libraries(tmp_path)
    board = tmp_path / "board.kicad_pcb"
    for compare in (board_parity, manufacturing_parity):
        assert compare(design, board) == []

    for command, report, source in (
        (["sch", "erc", "--format", "json"], "erc.json", "board.kicad_sch"),
        (["pcb", "drc", "--format", "json", "--schematic-parity"], "drc.json", "board.kicad_pcb"),
    ):
        result = subprocess.run([os.environ["KICAD_CLI"], *command, "--output", str(tmp_path / report),
                                 str(tmp_path / source)], check=False, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
    erc = json.loads((tmp_path / "erc.json").read_text())
    assert not [v for sheet in erc["sheets"] for v in sheet["violations"]], erc
    assert json.loads((tmp_path / "drc.json").read_text())["schematic_parity"] == []

    netlist = tmp_path / "netlist.xml"
    subprocess.run([os.environ["KICAD_CLI"], "sch", "export", "netlist", "--format", "kicadxml",
                    "--output", str(netlist), str(tmp_path / "board.kicad_sch")],
                   check=True, capture_output=True, text=True, timeout=60)
    ground = next(net for net in ET.parse(netlist).getroot().findall("./nets/net")
                  if net.attrib["name"] == "GND")
    assert {(node.attrib["ref"], node.attrib["pin"]) for node in ground} == {("U1", "1"), ("U1", "49")}

    normalized = tmp_path / "normalized.kicad_pcb"
    subprocess.run(["/usr/bin/python3", "-c",
                    "import pcbnew, sys; pcbnew.SaveBoard(sys.argv[2], pcbnew.LoadBoard(sys.argv[1]))",
                    str(board), str(normalized)], check=True, capture_output=True, text=True, timeout=60)
    for compare in (board_parity, manufacturing_parity):
        assert compare(design, normalized) == []
    root = sexpdata.loads(normalized.read_text())
    footprint = next(node for node in root if isinstance(node, list) and node and str(node[0]) == "footprint")
    lands = [node for node in footprint if isinstance(node, list) and node and str(node[0]) == "pad" and node[1] == "49"]
    assert len(lands) == 9
    assert all(any(isinstance(item, list) and item and str(item[0]) == "net" and item[-1] == "GND"
                   for item in pad) for pad in lands)
    footprint.remove(lands[0])
    normalized.write_text(sexpdata.dumps(root))
    for compare in (board_parity, manufacturing_parity):
        assert compare(design, normalized)[0]["code"].endswith("_parity_mismatch")
