"""The two example boards that native KiCad saved, against independent field solutions of their copper.

The conductor paths below were read off the boards by hand. The meshed plane takes a few seconds per solution.
"""

import json
import math
import os
import re
from pathlib import Path

import numpy as np
import parasitics_reference as reference
import pytest
from shapely import contains_xy
from shapely.geometry import Polygon

from tracecad.sim.parasitics.binding import interconnect, verify
from tracecad.sim.parasitics.extraction import extract
from tracecad.sim.parasitics.stack import Stackup

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "interconnect"
PINS = {"plane-feed": ("V5", [("J1", "1"), ("J2", "1"), ("C1", "1")]),
        "routed-return": ("VIN", [("J1", "1"), ("C1", "1")])}
VIA, HEADER_PIN = 0.1625, 0.5125  # Middles of the plated walls in mm.


def _example(name):
    folder = EXAMPLES / name
    declared = json.loads((folder / "stack.json").read_text())
    stack = Stackup(**{**declared, "permittivity": tuple(declared["permittivity"])})
    return json.loads((folder / "design.json").read_text()), folder / "board.kicad_pcb", stack


def _extracted(name):
    design, board, stack = _example(name)
    net, pins = PINS[name]
    return extract(design, board, net, pins, stack, return_net="GND")


def _strip(*points, width=0.3, copper=0.035):
    return reference.polyline(list(points), math.exp(-1.5) * (width + copper), width)


def _barrel(x, y, lower, upper, radius=VIA):
    return reference.polyline([(x, y, lower), (x, y, upper)], radius)


def _plane_feed():
    """Closed loops J1 to J2 and J1 to C1. Heights count from the middle of In1.Cu; positions are on a 0.5 mm grid."""
    front, back = 0.22625, -1.33875
    source = _barrel(5, 12.5, 0, front, HEADER_PIN) + _strip((5, 12.5, front), (5, 10, front), width=1.7)
    trunk = (source + _strip((5, 10, front), (12, 10, front)) + _barrel(12, 10, front, back)
             + _strip((12, 10, back), (20, 10, back)) + _barrel(20, 10, back, front) + _strip((20, 10, front), (30, 10, front)))
    load = (_strip((30, 10, front), (44, 10, front)) + _strip((44, 10, front), (44, 12.5, front), width=1.7)
            + _barrel(44, 12.5, front, 0, HEADER_PIN))
    capacitor = (_strip((30, 10, front), (30, 5.5, front), (26, 5.5, front))
                 + _strip((26, 5.5, front), (26, 8.5, front), width=1.135)
                 + _strip((26, 8.5, front), (23.5, 8.5, front)) + _barrel(23.5, 8.5, front, 0))
    return [trunk + load, trunk + capacitor]


def _cut_away(board):
    """Cells without copper according to KiCad's own fill of the ground plane."""
    text = board.read_text()
    points = re.findall(r"\(xy (\S+) (\S+)\)", text[text.index("(filled_polygon"):])
    copper = Polygon([(float(x), float(y)) for x, y in points]).buffer(0)
    assert len(copper.interiors) == 4  # Two header pins and two vias of V5.
    return lambda x, y: not contains_xy(copper, x, y)


def test_plane_feed_loops_match_a_meshed_plane_with_and_without_its_holes():
    result = _extracted("plane-feed")
    sheet = reference.Sheet((2.25, 46.75), (4.75, 14.75), 0.5)
    whole = reference.sheet_loops(_plane_feed(), sheet)
    assert np.array(result.closed_inductance_h) == pytest.approx(whole, rel=0.01)
    _, board, _ = _example("plane-feed")
    pierced = np.diag(reference.sheet_loops(_plane_feed(), sheet, _cut_away(board)))
    extracted = np.diag(result.closed_inductance_h)
    assert np.all(pierced > np.diag(whole))
    assert np.all(pierced < extracted * result.inductance.high)


def test_routed_return_loop_matches_direct_integration():
    front, back = 1.565, 0.0
    loop = (_barrel(5, 8, front, back, HEADER_PIN) + _strip((5, 8, back), (40.5, 8.1, back), (40.5, 11.4, back))
            + _barrel(40.5, 11.4, back, front) + _strip((40.5, 11.4, front), (42, 11.475, front))
            + _strip((42, 11.475, front), (42, 8.525, front), width=1.135)
            + _strip((42, 8.525, front), (42, 10.4, front), (41, 10.4, front), (41, 10.5, front), (5, 10.54, front))
            + _strip((5, 10.54, front), (5, 8, front), width=1.7))
    result = _extracted("routed-return")
    assert result.closed_inductance_h[0][0] == pytest.approx(reference.wire_inductance(loop), rel=0.01)


@pytest.mark.skipif(not os.getenv("KICAD_CLI") or not os.getenv("KICAD10_FOOTPRINT_DIR"),
                    reason="requires native KiCad and footprint libraries")
@pytest.mark.parametrize("name", PINS)
def test_native_kicad_rebuilds_the_same_network_without_findings(tmp_path, name):
    from tracecad.jobs import Jobs
    from tracecad.store import Store

    design, _, stack = _example(name)
    circuit = {key: value for key, value in design.items() if key != "simulation_spec"}
    store = Store(tmp_path / "store")
    project = store.save(circuit, None)
    jobs = Jobs(store)
    queued = jobs.submit(project["name"], project["revision"], "checks")
    assert jobs.run_once()
    key = project["name"], queued["id"]
    checked = jobs.get(*key)
    assert (checked["status"], checked["findings"]) == ("ready", [])
    rules = json.loads(jobs.file(*key, "drc.json").read_text())
    assert (rules["violations"], rules["unconnected_items"]) == ([], [])

    net, pins = PINS[name]
    board = jobs.file(*key, "board.kicad_pcb")
    rebuilt = interconnect(extract(circuit, board, net, pins, stack, return_net="GND"), "feed")
    entry, = design["simulation_spec"]["interconnect"]
    verify(circuit, {**entry, "provenance": {**entry["provenance"], "board_sha256": rebuilt["provenance"]["board_sha256"]}},
           board, stack)
    # KiCad writes new identifiers on every save, so an entry belongs to one saved file.
    with pytest.raises(ValueError, match="extracted from another board"):
        verify(circuit, entry, board, stack)
