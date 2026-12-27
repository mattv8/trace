"""The two example boards that native KiCad saved, against independent field solutions of their copper.

The conductor paths below were read off the boards by hand. The meshed plane takes a few seconds per solution.
"""

import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import parasitics_reference as reference
import pytest
from parasitics_boards import FOUR_LAYERS, BoardText
from shapely import contains_xy
from shapely.geometry import Point, Polygon, box

from tracecad import worker
from tracecad.sim.parasitics import board_check
from tracecad.sim.parasitics.binding import interconnect, verify
from tracecad.sim.parasitics.board_check import board_findings
from tracecad.sim.parasitics.charge import at_terminals, to_plane
from tracecad.sim.parasitics.contacts import networks
from tracecad.sim.parasitics.extraction import extract
from tracecad.sim.parasitics.layout import Layout, Track
from tracecad.sim.parasitics.loops import conductors
from tracecad.sim.parasitics.returns import PLANE, find_plane
from tracecad.sim.parasitics.stack import Stackup, checked

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "interconnect"
PINS = {"plane-feed": ("V5", [("J1", "1"), ("J2", "1"), ("C1", "1")]),
        "routed-return": ("VIN", [("J1", "1"), ("C1", "1")])}
VIA, HEADER_PIN = 0.1625, 0.5125  # Middles of the plated walls in mm.


def test_same_number_no_connect_pads_stay_on_separate_nets(tmp_path):
    text = BoardText()
    text.components.append({"ref": "J1", "pins": {"MP": ""}})
    text.raw('(footprint "Test:J1" (layer "F.Cu") (at 0 0) (property "Reference" "J1") '
             '(pad "MP" smd rect (at 5 5) (size 0.8 0.8) (layers "F.Cu") (net "unconnected-(J1-PadMP)")) '
             '(pad "MP" smd rect (at 10 5) (size 0.8 0.8) (layers "F.Cu") (net "unconnected-(J1-PadMP)_1")))')
    layout = Layout(text.design, text.write(tmp_path), FOUR_LAYERS)
    first = layout.distinct_pads("unconnected-(J1-PadMP)")["J1", "MP"]
    second = layout.distinct_pads("unconnected-(J1-PadMP)_1")["J1", "MP"]
    assert first.center == (5, 5) and second.center == (10, 5)
    assert first.shape.disjoint(second.shape)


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
    assert np.array(result.closed_inductance_h) == pytest.approx(whole, rel=0.01, abs=0)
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
    assert result.closed_inductance_h[0][0] == pytest.approx(reference.wire_inductance(loop), rel=0.01, abs=0)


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
    assert board_findings(design, board) == []
    # KiCad writes new identifiers on every save, so an entry belongs to one saved file.
    with pytest.raises(ValueError, match="extracted from another board"):
        verify(circuit, entry, board, stack)


def test_shunts_at_the_pads_stand_for_the_capacitance_along_the_net():
    """The port model against the same copper with every junction and its capacitance kept."""
    design, board, stack = _example("plane-feed")
    layout, stack = Layout(design, board, checked(stack)), checked(stack)
    network, pins = networks(layout, "V5")[0], PINS["plane-feed"][1]
    tracks = [edge.piece for edge in network.edges if isinstance(edge.piece, Track)]
    plane = find_plane(layout, layout.fills, "GND", tracks)
    charge, _ = to_plane(list(network.edges), list(layout.distinct_pads("V5").values()), stack, plane)
    anchor, *terminals = ports = [network.pads[pin] for pin in pins]
    loops = conductors(network.edges, anchor, dict(zip("ab", terminals)), (), (PLANE,) * 3, stack, plane)
    nodes = [*ports, *dict.fromkeys(node for edge in loops.edges for node in (edge.first, edge.second) if node not in ports)]
    ends = np.array([[float(edge.first == node) - float(edge.second == node) for edge in loops.edges] for node in nodes])
    omega = 2 * math.pi * 10e6
    copper = ends @ np.linalg.inv(np.diag(loops.resistances) + 1j * omega * np.array(loops.partial)) @ ends.T

    def at_ports(admittance):
        own, shared, inner = admittance[:3, :3], admittance[:3, 3:], admittance[3:, 3:]
        return own - shared @ np.linalg.solve(inner, shared.T)

    whole = at_ports(copper + 1j * omega * np.diag([charge.get(node, 0.0) for node in nodes]))
    shunts = at_terminals(charge, loops.edges, anchor, terminals)
    reduced = at_ports(copper) + 1j * omega * np.diag(shunts)
    together = np.ones(3)
    assert np.abs(reduced @ together) == pytest.approx(np.abs(whole @ together), rel=0.07, abs=0)
    assert np.sum(reduced @ together) == pytest.approx(np.sum(whole @ together), rel=1e-3, abs=0)
    # Between two pads, a shunt at either end draws current that the junction between them would not. It is at most what
    # a quarter of the capacitance takes, beside copper of far lower impedance.
    for one, other in ((0, 1), (0, 2), (1, 2)):
        apart = np.zeros(3)
        apart[one], apart[other] = 0.5, -0.5
        through = (whole @ apart)[one]
        extra = np.abs((reduced - whole) @ apart).max()
        assert 0 < extra < 1.05 * omega * sum(shunts) / 4
        assert extra < 2e-4 * abs(through)


def _unfilled(net, x0, y0, x1, y1, more=""):
    corners = f"(xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1})"
    return (f'(zone (net "{net}") (layer "In1.Cu") {more} (hatch edge 0.5) (connect_pads (clearance 0.2)) (min_thickness 0.25) '
            f'(fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3)) (polygon (pts {corners})))')


@pytest.mark.skipif(not os.getenv("KICAD_CLI"), reason="requires native KiCad")
def test_native_fill_keeps_clear_of_everything_the_extractor_checks(tmp_path):
    board = BoardText().part("J1", p1=("GND", 2, 6), p2=("NEXT", 24, 16)).via("GND", 2, 8).track("GND", (2, 6), (2, 8))
    board.raw(_unfilled("GND", 0, 0, 34, 20)).raw(_unfilled("NEXT", 22, 10, 31, 14, "(priority 1)"))
    board.via("NEXT", 24, 12).track("NEXT", (24, 12), (24, 16)).track("NEXT", (11, 14), (11, 16), layer="In1.Cu")
    board.raw('(arc (start 11 10) (mid 12 12) (end 11 14) (width 0.3) (layer "In1.Cu") (net "NEXT"))')
    board.raw('(zone (layers "*.Cu") (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.25) (keepout (tracks allowed) '
              '(vias allowed) (pads allowed) (copperpour not_allowed) (footprints allowed)) (fill (thermal_gap 0.5) '
              '(thermal_bridge_width 0.5)) (polygon (pts (xy 5 9) (xy 9 9) (xy 9 19) (xy 5 19))))')
    for shape in ("(gr_rect (start 0 0) (end 34 20)", "(gr_rect (start 15 10) (end 16 18)", "(gr_circle (center 19 12) (end 20 12)"):
        board.raw(f'{shape} (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts"))')
    pads = ('(pad "" np_thru_hole circle (at 19 16) (size 2 2) (drill 2) (layers "*.Cu"))'
            '(pad "" thru_hole oval (at 13 17 30) (size 1 2) (drill oval 0.6 1.6) (layers "*.Cu"))'
            '(pad "" thru_hole circle (at 32.5 17) (size 1.6 1.6) (drill 0.8) (layers "*.Cu") (remove_unused_layers yes) '
            '(keep_end_layers yes))')
    board.components.append({"ref": "H1", "pins": {}})
    board.raw(f'(footprint "Test:H1" (layer "F.Cu") (at 0 0) (property "Reference" "H1") {pads})')
    path = board.write(tmp_path)
    subprocess.run([os.environ["KICAD_CLI"], "pcb", "drc", "--refill-zones", "--save-board", "--output", str(tmp_path / "drc.rpt"),
                    str(path)], check=True, capture_output=True)
    layout = Layout(board.design, path, checked(FOUR_LAYERS))
    layout.refuse_unknown_copper()
    areas = {fill.net: fill.area for fill in layout.fills}
    assert areas.keys() == {"GND", "NEXT"}
    assert areas["GND"].intersection(box(22, 10, 31, 14)).area == 0
    # KiCad cuts the plane exactly at the rule area and leaves out the ring that nothing uses.
    assert areas["GND"].intersection(box(5, 9, 9, 19)).area == 0
    assert areas["GND"].distance(box(5, 9, 9, 19)) < 1e-3
    assert areas["GND"].distance(Point(32.5, 17)) >= 0.4 - 1e-3
    assert areas["GND"].distance(box(32.5, 17, 32.5001, 17.0001)) < 0.8


@pytest.mark.skipif(not os.getenv("KICAD_CLI") or not os.getenv("KICAD10_FOOTPRINT_DIR"),
                    reason="requires native KiCad and footprint libraries")
def test_native_checks_report_a_network_that_the_board_does_not_give(tmp_path):
    from tracecad.jobs import Jobs
    from tracecad.store import Store

    design, _, _ = _example("plane-feed")
    store = Store(tmp_path / "store")
    jobs, findings = Jobs(store), []
    for factor in (1.0, 1.01):
        design["simulation_spec"]["interconnect"][0]["branches"][0]["resistance_ohm"] *= factor
        project = store.save(design, store.inspect(design["name"])["revision"] if findings else None)
        queued = jobs.submit(project["name"], project["revision"], "checks")
        assert jobs.run_once()
        findings.append([item for item in jobs.get(project["name"], queued["id"])["findings"] if item["code"].startswith("interconnect_")])
    fitting, other = findings
    assert fitting == []
    assert [(item["severity"], item["code"]) for item in other] == [("warning", "interconnect_differs")]
    assert "a network of V5 whose values this board does not give" in other[0]["message"]


FAKE_KICAD = f"#!{sys.executable}" + """
import json, pathlib, sys
arguments = sys.argv[1:]
report = pathlib.Path(arguments[arguments.index("-o") + 1])
if arguments[0] == "sch":
    report.write_text(json.dumps({"sheets": [{"violations": []}]}))
else:
    found = {"severity": "warning", "type": "silk_overlap", "description": "a finding of KiCad"}
    report.write_text(json.dumps({"violations": [found], "unconnected_items": [], "schematic_parity": []}))
    board = pathlib.Path("board.kicad_pcb")
    board.write_text(board.read_text() + "\\n")
"""


def _crash(*arguments):
    raise RuntimeError("anything")


def _job_source(design, board, tmp_path, monkeypatch, program):
    """Folder of a job's source files. The program stands for KiCad."""
    kicad, source = tmp_path / "kicad-cli", tmp_path / "source"
    kicad.write_text(program)
    kicad.chmod(0o755)
    monkeypatch.setenv("KICAD_CLI", str(kicad))
    source.mkdir()
    files = {"design.json": json.dumps(design), "board.kicad_pro": "{}", "board.kicad_sch": "{}", "board.kicad_pcb": board.read_text()}
    for name, text in files.items():
        (source / name).write_text(text)
    return source


@pytest.mark.parametrize("trouble, reason", [
    (lambda patch: None, None),
    (lambda patch: patch.setattr(board_check, "BUDGET_S", 0.01), "took longer than 0.01 s"),
    (lambda patch: patch.setattr(board_check.sys, "executable", "/no/such/python"), "could not run"),
    (lambda patch: patch.setattr(board_check, "_asked", _crash), "anything"),
])
def test_a_job_keeps_its_status_findings_and_files_whatever_the_comparison_does(tmp_path, monkeypatch, trouble, reason):
    design, board, _ = _example("plane-feed")
    source = _job_source(design, board, tmp_path, monkeypatch, FAKE_KICAD)
    results = []
    for name in ("without", "with"):
        with monkeypatch.context() as patch:
            if name == "without":
                patch.setattr(worker, "board_findings", lambda design, board: [])
            else:
                trouble(patch)
            result = worker.run_job(source, tmp_path / name, "checks")
        copper = [item for item in result["findings"] if item["code"].startswith("interconnect_")]
        rest = {**result, "findings": [item for item in result["findings"] if item not in copper]}
        files = {path.name: path.read_bytes() for path in (tmp_path / name).iterdir()}
        results.append((rest, files, copper))
    (plain, files, _), (checked_result, checked_files, copper) = results
    assert checked_result == plain and checked_files == files
    assert plain["status"] == "partial" and {"board.kicad_pcb", "drc.json", "erc.json"} <= files.keys()
    assert [reason in item["message"] and item["severity"] == "warning" for item in copper] == ([True] if reason else [])


def test_a_failed_job_is_not_followed_by_a_comparison(tmp_path, monkeypatch):
    design, board, _ = _example("plane-feed")
    failing = FAKE_KICAD.replace('"severity": "warning"', '"severity": "error"')
    source = _job_source(design, board, tmp_path, monkeypatch, failing)
    monkeypatch.setattr(worker, "board_findings", _crash)
    assert worker.run_job(source, tmp_path / "out", "checks")["status"] == "failed"


def test_a_warning_about_simulated_copper_leaves_a_clean_job_ready(tmp_path, monkeypatch):
    design, board, _ = _example("plane-feed")
    design["simulation_spec"]["interconnect"][0]["branches"][0]["resistance_ohm"] *= 1.01
    source = _job_source(design, board, tmp_path, monkeypatch, FAKE_KICAD.replace("[found]", "[]"))
    result = worker.run_job(source, tmp_path / "out", "checks")
    assert result["status"] == "ready"
    assert [item["code"] for item in result["findings"]] == ["interconnect_differs"]
