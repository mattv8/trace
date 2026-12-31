"""Pad spacing against KiCad itself, on footprints from its own library."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tracecad.engine import generate
from tracecad.engineering import PAD_SPACING_CODE
from tracecad.pad_spacing import pad_spacing_findings
from tracecad.worker import run_job

pytestmark = pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")

LARGEST_LIMIT_MM = 0.35
DRC_ROUNDING_MM = 1e-4
FINE_PITCH = {
    "U1": ("Package_SO:MSOP-10_3x3mm_P0.5mm", 10, 0),
    "U2": ("Package_DFN_QFN:QFN-16-1EP_3x3mm_P0.5mm_EP1.75x1.75mm", 17, 90),
    "Q1": ("Package_TO_SOT_SMD:SOT-666", 6, 270),
}


def fine_pitch_design(pcbway=None) -> dict:
    target = {"profile": "pcbway", "scope": "assembly", **({"pcbway": pcbway} if pcbway else {})}
    return {
        "name": "fine-pitch", "width": 50, "height": 30, "layers": 2, "autoroute": False, "fabrication": target,
        "components": [
            {"ref": ref, "value": "part", "footprint": footprint, "x": 10 + 14 * index, "y": 15, "rotation": rotation,
             "pins": {str(pin): f"{ref}_{pin}" for pin in range(1, pins + 1)}}
            for index, (ref, (footprint, pins, rotation)) in enumerate(FINE_PITCH.items())
        ],
    }


def drc_gaps(directory: Path) -> dict:
    """The pad gaps KiCad measures under a rule just below the largest limit."""
    (directory / "board.kicad_dru").write_text(
        "(version 1)\n(rule wide (condition \"A.Type == 'Pad' && B.Type == 'Pad'\") "
        f"(constraint clearance (min {LARGEST_LIMIT_MM - 1e-6:.6f}mm)))\n"
    )
    report = directory / "gaps.json"
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--format", "json", "--severity-all", "--units", "mm",
                    "-o", str(report), str(directory / "board.kicad_pcb")], check=True, capture_output=True)
    gaps = {}
    for violation in json.loads(report.read_text())["violations"]:
        measured = re.search(r"actual ([\d.]+) mm", violation["description"])
        pads = [re.search(r"Pad (\S+) .* of (\S+)", item["description"]) for item in violation["items"]]
        if violation["type"] == "clearance" and measured and all(pads):
            gaps[pads[0][2], frozenset(pad[1] for pad in pads)] = float(measured[1])
    return gaps


def test_gaps_match_kicad_drc(tmp_path):
    design = fine_pitch_design()
    generate(design, tmp_path)
    measured = {(finding["ref"], frozenset(pair["pads"])): pair["gap_mm"]
                for finding in pad_spacing_findings(design, tmp_path / "board.kicad_pcb")
                for pair in finding["pad_spacing"]["pairs"]}
    expected = drc_gaps(tmp_path)
    assert {ref for ref, _ in expected} == set(FINE_PITCH)
    assert measured == pytest.approx(expected, abs=DRC_ROUNDING_MM)


def plotted_openings(board: Path, layer: str) -> int:
    """How many pads KiCad plots on a layer."""
    target = board.with_suffix(f".{layer}.gbr")
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "export", "gerbers", "--layers", layer, "--no-x2",
                    "-o", str(target.parent / layer), str(board)], check=True, capture_output=True)
    plots = list((target.parent / layer).glob("*"))
    return sum(plot.read_text().count("D03*") for plot in plots if plot.suffix != ".gbrjob")


@pytest.mark.parametrize("second,copper,openings", [
    ('(pad "" np_thru_hole circle (at 1.0 0) (size 0.8 0.8) (drill 0.8) (layers "*.Cu" "*.Mask"))', 1, 2),
    ('(pad "" np_thru_hole rect (at 1.0 0) (size 0.8 0.8) (drill 0.8) (layers "*.Cu" "*.Mask"))', 2, 2),
    ('(pad "2" smd rect (at 1.1 0) (size 1 1) (layers "F.Cu" "F.Mask") (solder_mask_margin -0.5))', 2, 1),
], ids=["hole without copper", "corners around a hole", "copper without opening"])
def test_only_pads_that_kicad_exposes_count(tmp_path, second, copper, openings):
    board = tmp_path / "board.kicad_pcb"
    board.write_text(f"""(kicad_pcb (version 20241229) (generator "test") (general (thickness 1.6))
        (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (1 "F.Mask" user) (3 "B.Mask" user) (25 "Edge.Cuts" user))
        (net 0 "") (footprint "test" (layer "F.Cu") (at 10 10) (property "Reference" "U1" (at 0 0) (layer "F.Mask") (hide yes))
        (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask")) {second}))""")
    assert (plotted_openings(board, "F.Cu"), plotted_openings(board, "F.Mask")) == (copper, openings)
    assert bool(pad_spacing_findings(fine_pitch_design(), board)) == (copper == openings == 2)


@pytest.mark.parametrize("color,parts", [("green", {"U1"}), ("black", {"U1", "U2", "Q1"})])
def test_checks_job_reports_parts_for_the_chosen_mask(tmp_path, color, parts):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    stored = generate(fine_pitch_design({"process": "standard", "outer_copper_oz": 1, "solder_mask_color": color}),
                      source)
    result = run_job(source, output, "checks")
    fresh = [finding for finding in result["findings"] if finding["code"] == PAD_SPACING_CODE]
    assert {finding["ref"] for finding in fresh} == parts
    assert fresh == [finding for finding in stored if finding["code"] == PAD_SPACING_CODE]
