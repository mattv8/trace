"""Whole nets on small boards against closed forms, brute-force integration and a meshed return plane."""

import math
import random
import re
from collections import Counter
from dataclasses import replace
from itertools import pairwise

import numpy as np
import parasitics_reference as reference
import pytest
import shapely
from parasitics_boards import FOUR_LAYERS, TWO_LAYERS, BoardText
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from tracecad.sim.parasitics import contacts, crowding
from tracecad.sim.parasitics import sheet as sheet_module
from tracecad.sim.parasitics.binding import interconnect
from tracecad.sim.parasitics.contacts import networks
from tracecad.sim.parasitics.extraction import extract
from tracecad.sim.parasitics.kicad import widened
from tracecad.sim.parasitics.layout import Layout
from tracecad.sim.parasitics.lines import EPS0, MU0
from tracecad.sim.parasitics.loops import Conductors
from tracecad.sim.parasitics.network import connect, potentials
from tracecad.sim.parasitics.partial import Piece
from tracecad.sim.parasitics.ranges import Limits
from tracecad.sim.parasitics.sheet import Landing, sheet_resistance
from tracecad.sim.parasitics.stack import checked

RHO = 1.72e-8
TRACK_OHM_PER_MM = RHO / (0.3e-3 * 0.035e-3) * 1e-3
BARREL_OHM_PER_MM = RHO * 1e-3 / (math.pi * ((0.175e-3)**2 - (0.15e-3)**2))
ABOVE, BELOW = 0.5, 1.065  # Middles of the front and back copper from the middle of the In1 plane.
RELAXED = Limits(void_share=1.0, neighbour_share=1.0, contact_share=1.0)


def _plane_board(*holes):
    """Source at x = 2, load at x = 14, each grounded through its own via into a plane."""
    board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 14, 4), pB=("GND", 14, 6))
    for x in (2, 14):
        board.track("GND", (x, 6), (x, 8)).via("GND", x, 8)
    return board.plane("GND", (-3, -1, 19, 12), *holes)


def _wires(*points, current=1.0, width=0.3):
    return [reference.Wire(a, b, 0.1625 if a[2] != b[2] else math.exp(-1.5) * (width + 0.035),
                           0.0 if a[2] != b[2] else width, current) for a, b in pairwise(points)]


def _across(start, end):
    """The strip that stands for a component. It is as wide as the pads."""
    return _wires((*start, ABOVE), (*end, ABOVE), width=0.8)


def _supply():
    """Up the source's ground via, along its ground track and across the source."""
    return _wires((2, 8, 0), (2, 8, ABOVE), (2, 6, ABOVE)) + _across((2, 6), (2, 4))


def _load(x):
    return _across((x, 4), (x, 6)) + _wires((x, 6, ABOVE), (x, 8, ABOVE), (x, 8, 0))


def _meshed(loops, void=None):
    sheet = reference.Sheet((-3.25, 19.25), (-1.25, 12.25), 0.5)
    return reference.sheet_loops(loops, sheet, void)


def _get(board, tmp_path, pads, stack=FOUR_LAYERS, **options):
    options.setdefault("limits", RELAXED)
    return extract(board.design, board.write(tmp_path), "OUT", pads, stack, return_net="GND", **options)


def _track_and_via_ohm(result):
    """Resistance of a single loop without its plane."""
    return sum(element.resistance_ohm for element in result.elements)


def test_straight_track_over_a_plane(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4))
    result = _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    ground = 2 * (2 * TRACK_OHM_PER_MM + 0.5 * BARREL_OHM_PER_MM)
    vias = [Point(x, 8).buffer(0.175) for x in (2, 14)]
    plane = RHO / 35e-6 * reference.sheet_squares(box(-3, -1, 19, 12), *vias, pitch=0.05)
    assert result.net_resistance_ohm[0][0] == pytest.approx(12 * TRACK_OHM_PER_MM, rel=1e-9)
    assert _track_and_via_ohm(result) == pytest.approx(12 * TRACK_OHM_PER_MM + ground, rel=1e-9)
    assert result.resistance_ohm[0][0] == pytest.approx(12 * TRACK_OHM_PER_MM + ground + plane, rel=2e-3)
    assert result.returns == (("J1", "2"), ("U7", "B"))
    expected, = _meshed([_supply() + _wires((2, 4, ABOVE), (14, 4, ABOVE)) + _load(14)])
    assert result.closed_inductance_h[0][0] == pytest.approx(expected[0], rel=0.015, abs=0)
    assert result.inductance_h[0][0] < result.closed_inductance_h[0][0]
    assert result.inductance.low < 1 < result.inductance.high


def test_layer_change_through_the_plane_and_back(tmp_path):
    holes = ((6, 4, 1.0), (10, 4, 1.0))
    board = _plane_board(*holes).track("OUT", (2, 4), (6, 4)).track("OUT", (6, 4), (10, 4), layer="B.Cu")
    board.track("OUT", (10, 4), (14, 4)).via("OUT", 6, 4).via("OUT", 10, 4)
    result = _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    assert result.net_resistance_ohm[0][0] == pytest.approx(12 * TRACK_OHM_PER_MM + 2 * 1.565 * BARREL_OHM_PER_MM, rel=1e-9)
    route = _wires((2, 4, ABOVE), (6, 4, ABOVE), (6, 4, -BELOW), (10, 4, -BELOW), (10, 4, ABOVE), (14, 4, ABOVE))
    loop = [_supply() + route + _load(14)]
    assert result.closed_inductance_h[0][0] == pytest.approx(_meshed(loop)[0, 0], rel=0.015, abs=0)
    # The holes KiCad cuts around the vias only add what the range allows for.
    pierced = _meshed(loop, lambda x, y: any(math.hypot(x - a, y - b) < d / 2 for a, b, d in holes))[0, 0]
    assert result.closed_inductance_h[0][0] < pierced * 1.015
    assert pierced < result.closed_inductance_h[0][0] * result.inductance.high


def test_branch_shares_its_trunk_between_two_loads(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (8, 4), (14, 4)).track("OUT", (8, 4), (8, 1))
    board.part("C3", p1=("OUT", 8, 1), p2=("GND", 10, 1)).track("GND", (10, 1), (12, 1)).via("GND", 12, 1)
    result = _get(board, tmp_path, [("J1", "1"), ("U7", "A"), ("C3", "1")])
    trunk = _supply() + _wires((2, 4, ABOVE), (8, 4, ABOVE))
    far = trunk + _wires((8, 4, ABOVE), (14, 4, ABOVE)) + _load(14)
    near = trunk + _wires((8, 4, ABOVE), (8, 1, ABOVE)) + _across((8, 1), (10, 1)) + _wires((10, 1, ABOVE), (12, 1, ABOVE), (12, 1, 0))
    assert np.array(result.closed_inductance_h) == pytest.approx(_meshed([far, near]), rel=0.015, abs=0)
    assert result.net_resistance_ohm[0][1] == pytest.approx(6 * TRACK_OHM_PER_MM, rel=1e-9)
    assert result.net_resistance_ohm[1][1] == pytest.approx(9 * TRACK_OHM_PER_MM, rel=1e-9)


def test_equal_parallel_paths_split_the_current_evenly(tmp_path):
    board = _plane_board()
    for y in (2, 6):
        board.track("OUT", (4, 4), (4, y), (12, y), (12, 4))
    board.track("OUT", (2, 4), (4, 4)).track("OUT", (12, 4), (14, 4))
    result = _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    assert result.net_resistance_ohm[0][0] == pytest.approx((4 + 6) * TRACK_OHM_PER_MM, rel=1e-9)
    halves = [wire for y in (2, 6) for wire in _wires((4, 4, ABOVE), (4, y, ABOVE), (12, y, ABOVE), (12, 4, ABOVE), current=0.5)]
    loop = _supply() + _wires((2, 4, ABOVE), (4, 4, ABOVE)) + halves + _wires((12, 4, ABOVE), (14, 4, ABOVE)) + _load(14)
    assert result.closed_inductance_h[0][0] == pytest.approx(_meshed([loop])[0, 0], rel=0.015, abs=0)


def test_unequal_parallel_paths_take_the_least_energy_or_are_refused(tmp_path):
    def board(width):
        text = _plane_board().track("OUT", (2, 4), (14, 4))
        return text.track("OUT", (2, 4), (2, 1), (14, 1), (14, 4), width=width)

    pads = [("J1", "1"), ("U7", "A")]
    result = _get(board(0.3), tmp_path, pads)
    # Direct current divides by resistance, 12 mm against 18 mm. Fast current does so by inductance.
    assert result.net_resistance_ohm[0][0] == pytest.approx(12 * 18 / 30 * TRACK_OHM_PER_MM, rel=1e-9)
    straight, detour = _wires((2, 4, ABOVE), (14, 4, ABOVE)), _wires((2, 4, ABOVE), (2, 1, ABOVE), (14, 1, ABOVE), (14, 4, ABOVE))
    ends = _supply() + _load(14)
    matrix = _meshed([ends + straight, ends + detour])
    best = np.linalg.det(matrix) / (matrix[0, 0] + matrix[1, 1] - 2 * matrix[0, 1])
    assert result.closed_inductance_h[0][0] == pytest.approx(best, rel=0.015, abs=0)
    with pytest.raises(ValueError, match=r"loop to U7.A: parallel copper paths divide direct and fast current differently, by \d+%"):
        _get(board(2.0), tmp_path, pads, limits=replace(RELAXED, parallel_share=0.03))


def _pair(spacing=2.5, length=36.0):
    """Two tracks on the front of a two-layer board, forward and return."""
    board = BoardText(("F.Cu", "B.Cu")).part("J1", p1=("OUT", 2, 2), p2=("GND", 2, 2 + spacing))
    board.part("C4", p1=("OUT", 2 + length, 2), p2=("GND", 2 + length, 2 + spacing))
    return board.track("OUT", (2, 2), (2 + length, 2)).track("GND", (2, 2 + spacing), (2 + length, 2 + spacing))


def test_routed_return_forms_rosas_rectangle(tmp_path):
    result = _get(_pair(), tmp_path, [("J1", "1"), ("C4", "1")], TWO_LAYERS)
    assert result.resistance_ohm[0][0] == pytest.approx(72 * TRACK_OHM_PER_MM, rel=1e-9)
    assert result.net_resistance_ohm[0][0] == pytest.approx(36 * TRACK_OHM_PER_MM, rel=1e-9)
    # Rosa 1908, equation (25). The strips across the parts are 0.8 mm wide instead of 0.3 mm.
    a, b = 3.6, 0.25
    d, section, wide = math.hypot(a, b), 0.0335, 0.0835
    printed = 4e-9 * (a * math.log(2 * a * b / (section * (a + d))) + b * math.log(2 * a * b / (wide * (b + d)))
                      - (a + b) / 2 + 2 * d + 0.2235 * (section + wide))
    assert result.closed_inductance_h[0][0] == pytest.approx(printed, rel=5e-3, abs=0)
    assert result.lowest_hz == 0


def test_capacitance_and_inductance_of_a_long_pair_are_consistent(tmp_path):
    # Along a uniform line the external inductance and the vacuum capacitance per length obey L'C' = mu0 eps0.
    result = _get(_pair(length=120.0), tmp_path, [("J1", "1"), ("C4", "1")], replace(TWO_LAYERS, permittivity=(1.0,)))
    line = MU0 / math.pi * math.log(2.5 / (0.335 / 4))
    pads = 2 * math.pi * EPS0 * 0.8e-3
    assert sum(result.capacitance_f) == pytest.approx(0.12 * MU0 * EPS0 / line + pads, rel=0.06, abs=0)


def test_shared_routed_return_couples_two_loads(tmp_path):
    board = _pair().part("C5", p1=("OUT", 20, 2), p2=("GND", 20, 4.5))
    result = _get(board, tmp_path, [("J1", "1"), ("C4", "1"), ("C5", "1")], TWO_LAYERS)
    assert result.resistance_ohm[0][1] == pytest.approx(36 * TRACK_OHM_PER_MM, rel=1e-9)

    def loop(x):
        points = [(2, 2, 0), (x, 2, 0), (x, 4.5, 0), (2, 4.5, 0), (2, 2, 0)]
        return list(pairwise(points))

    def apart(one, two):
        radii = [math.exp(-1.5) * (0.835 if a[0] == b[0] else 0.335) for a, b in (one, two)]
        return sum(radii) / 2

    expected = [[sum(reference.neumann(p, q, apart(p, q)) for p in loop(x) for q in loop(y)) for y in (38, 20)] for x in (38, 20)]
    assert np.array(result.closed_inductance_h) == pytest.approx(np.array(expected), rel=0.01, abs=0)


def test_line_capacitance_to_the_plane_counts_tracks_pads_and_no_ground(tmp_path):
    result = _get(_plane_board().track("OUT", (2, 4), (14, 4)), tmp_path, [("J1", "1"), ("U7", "A")])
    slabs = [reference.Slab(0.465, 4.4)]
    track = reference.capacitance(0.3, 0.035, 0.465, slabs) * 11.2e-3
    wide = reference.capacitance(0.8, 0.035, 0.465, slabs) * 0.8e-3
    pad = 2 * wide - 4.4 * EPS0 * 0.8e-3**2 / 0.465e-3
    assert sum(result.capacitance_f) == pytest.approx(track + 2 * pad, rel=0.05, abs=0)
    assert result.capacitance_f[0] == pytest.approx(result.capacitance_f[1], rel=1e-6, abs=0)


def test_through_hole_pads_reach_every_layer_and_the_plane(tmp_path):
    board = BoardText().plane("GND", (-3, -1, 19, 12), (2, 4, 2.0))
    pads = ('(pad "1" thru_hole circle (at 2 4) (size 1.6 1.6) (drill 0.9) (layers "*.Cu" "*.Mask") (net "OUT")) '
            '(pad "2" thru_hole circle (at 2 8) (size 1.6 1.6) (drill 0.9) (layers "*.Cu" "*.Mask") (net "GND"))')
    board.components.append({"ref": "J1", "pins": {"1": "OUT", "2": "GND"}})
    board.raw(f'(footprint "Test:J1" (layer "F.Cu") (at 0 0) (property "Reference" "J1") {pads})')
    board.part("U7", pA=("OUT", 14, 4), pB=("GND", 14, 6)).track("GND", (14, 6), (14, 8)).via("GND", 14, 8)
    board.via("OUT", 12, 4).track("OUT", (12, 4), (14, 4)).track("OUT", (2, 4), (12, 4), layer="B.Cu")
    with pytest.raises(ValueError, match="fill on In1.Cu touches OUT"):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    board.items = [item for item in board.items if not item.startswith("(zone")]
    board.plane("GND", (-3, -1, 19, 12), (2, 4, 2.0), (12, 4, 1.0))
    result = _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    pin = RHO * 1e-3 / (math.pi * ((0.475e-3)**2 - (0.45e-3)**2))
    assert result.net_resistance_ohm[0][0] == pytest.approx(
        12 * TRACK_OHM_PER_MM + 1.565 * (pin + BARREL_OHM_PER_MM), rel=1e-9)
    assert result.returns[0] == ("J1", "2")


def _hole_part(board, ref, x):
    """Two plated holes: the first or A on OUT, the second or B on GND."""
    first, second = ("1", "2") if ref.startswith("J") else ("A", "B")
    pads = "".join(f'(pad "{number}" thru_hole circle (at {x} {y}) (size 1.6 1.6) (drill 0.9) (layers "*.Cu" "*.Mask") (net "{net}"))'
                   for number, net, y in ((first, "OUT", 4), (second, "GND", 6.5)))
    board.components.append({"ref": ref, "pins": {first: "OUT", second: "GND"}})
    return board.raw(f'(footprint "Test:{ref}" (layer "F.Cu") (at 0 0) (property "Reference" "{ref}") {pads})')


def test_a_plane_above_the_route_mirrors_one_below(tmp_path):
    results = []
    for route, plane in (("F.Cu", "B.Cu"), ("B.Cu", "F.Cu")):
        board = _hole_part(_hole_part(BoardText(("F.Cu", "B.Cu")), "J1", 2), "U7", 14)
        board.track("OUT", (2, 4), (14, 4), layer=route).plane("GND", (-3, -1, 19, 12), (2, 4, 2.2), (14, 4, 2.2), layer=plane)
        results.append(_get(board, tmp_path, [("J1", "1"), ("U7", "A")], TWO_LAYERS))
    below, above = results
    assert above.resistance_ohm[0] == pytest.approx(below.resistance_ohm[0], rel=1e-9)
    assert above.inductance_h[0] == pytest.approx(below.inductance_h[0], rel=1e-9, abs=0)
    assert above.capacitance_f == pytest.approx(below.capacitance_f, rel=1e-9, abs=0)
    assert above.inductance.high == pytest.approx(below.inductance.high, rel=1e-9, abs=0)
    # Above, the pin of the net carries the current beside a ground pin, which may be closed. Below, it is the other way round,
    # and the net's own pin ends in the board.
    assert 0.98 * below.inductance.low < above.inductance.low < below.inductance.low


def test_blind_vias_conduct_between_their_own_layers_only(tmp_path):
    def board(*ends):
        text = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 14, 4), pB=("GND", 14, 6))
        for x in (2, 14):
            text.track("GND", (x, 6), (x, 8)).via("GND", x, 8, *ends)
        return text

    pads = [("J1", "1"), ("U7", "A")]
    through, blind = (_get(board(*ends).plane("GND", (-3, -1, 19, 12)).track("OUT", (2, 4), (14, 4)), tmp_path, pads)
                      for ends in ((), ("F.Cu", "In1.Cu")))
    # Beyond the plane a through via carries no return current.
    assert blind.resistance_ohm == through.resistance_ohm and blind.inductance_h == through.inductance_h
    lower = board("F.Cu", "In1.Cu").plane("GND", (-3, -1, 19, 12), (5, 4, 1.0), (11, 4, 1.0)).track("OUT", (2, 4), (5, 4))
    lower.track("OUT", (5, 4), (11, 4), layer="In2.Cu").track("OUT", (11, 4), (14, 4))
    for x in (5, 11):
        lower.via("OUT", x, 4, "F.Cu", "In2.Cu")
    result = _get(lower, tmp_path, pads)
    assert result.net_resistance_ohm[0][0] == pytest.approx(12 * TRACK_OHM_PER_MM + 2 * 1.0 * BARREL_OHM_PER_MM, rel=1e-9)
    lower.raw('(segment (start 5 1) (end 5 7) (width 0.3) (layer "B.Cu") (net "NEXT"))').part("R9", p1=("NEXT", 17, 10))
    assert _get(lower, tmp_path, pads).net_resistance_ohm == result.net_resistance_ohm  # Copper below a blind via is clear of it.


@pytest.mark.parametrize("plane, route", [("B.Cu", "F.Cu"), ("F.Cu", "B.Cu")])
def test_a_plated_terminal_without_ground_returns_around_its_own_clearance_hole(tmp_path, plane, route):
    board = _hole_part(BoardText(("F.Cu", "B.Cu")), "J1", 2).track("OUT", (2, 4), (14, 4), layer=route)
    board.components.append({"ref": "L9", "pins": {"1": "OUT", "2": "NEXT"}})
    pads = "".join(f'(pad "{number}" thru_hole circle (at 14 {y}) (size 1.6 1.6) (drill 0.9) (layers "*.Cu") (net "{net}"))'
                   for number, net, y in (("1", "OUT", 4), ("2", "NEXT", 8)))
    board.raw(f'(footprint "Test:L9" (layer "F.Cu") (at 0 0) (property "Reference" "L9") {pads})')
    board.plane("GND", (-3, -1, 19, 12), (2, 4, 2.2), (14, 4, 2.2), (14, 8, 2.2), layer=plane)
    result = _get(board, tmp_path, [("J1", "1"), ("L9", "1")], TWO_LAYERS)
    assert result.returns == (("J1", "2"), None)
    ends = Point(2, 6.5).buffer(0.475), Point(14, 4).buffer(1.5)
    copper = box(-3, -1, 19, 12).difference(unary_union([Point(at).buffer(1.1) for at in ((2, 4), (14, 8))]))
    expected = RHO / 35e-6 * reference.sheet_squares(copper, *ends, pitch=0.05)
    assert result.resistance_ohm[0][0] - _track_and_via_ohm(result) == pytest.approx(expected, rel=0.05)


def test_returns_in_unusual_places(tmp_path):
    pads = [("J1", "1"), ("U7", "A")]
    layers = ("F.Cu", "B.Cu")
    contacts = BoardText(layers).part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).track("GND", (2, 6), (2, 8)).via("GND", 2, 8)
    contacts.components.append({"ref": "U7", "pins": {"A": "OUT", "B": "GND"}})
    faces = "".join(f'(pad "{number}" smd rect (at 14 4) (size 0.8 0.8) (layers "{layer}") (net "{net}"))'
                    for number, layer, net in (("A", "F.Cu", "OUT"), ("B", "B.Cu", "GND")))
    contacts.raw(f'(footprint "Test:U7" (layer "F.Cu") (at 0 0) (property "Reference" "U7") {faces})')
    contacts.track("OUT", (2, 4), (14, 4)).plane("GND", (-3, -1, 19, 12), layer="B.Cu")
    back_to_back = _get(contacts, tmp_path, pads, TWO_LAYERS)
    assert back_to_back.returns == (("J1", "2"), ("U7", "B"))
    assert back_to_back.inductance_h[0][0] < back_to_back.closed_inductance_h[0][0]

    def border(edge):
        board = _plane_board().track("OUT", (2, 4), (14, 4))
        board.items = [item for item in board.items if not item.startswith("(zone")]
        return _get(board.plane("GND", (-3, -1, 19, edge)), tmp_path, pads)

    # Rings that overhang the plane's border still feed it, over less copper.
    assert border(12).resistance_ohm[0][0] < border(7.9).resistance_ohm[0][0] < 1.1 * border(12).resistance_ohm[0][0]
    island = BoardText(layers).part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 14, 4), pB=("GND", 14, 6))
    island.track("OUT", (2, 4), (14, 4), layer="B.Cu").via("OUT", 2, 4).via("OUT", 14, 4).track("GND", (14, 6), (14, 8))
    island.plane("GND", (-3, -1, 19, 12), (2, 4, 1.6), (14, 4, 1.6), (14, 6, 1.6), layer="F.Cu")
    with pytest.raises(ValueError, match="U7.B reaches the GND plane over a track in its own layer"):
        _get(island, tmp_path, pads, TWO_LAYERS)


def test_declared_return_pads_replace_the_nearest_one(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4)).part("R8", p1=("GND", 17, 4), p2=("GND", 17, 8))
    board.track("GND", (17, 4), (16, 4)).via("GND", 16, 4)
    pads = [("J1", "1"), ("U7", "A")]
    nearest = _get(board, tmp_path, pads)
    declared = _get(board, tmp_path, pads, returns={("U7", "A"): ("R8", "1")})
    assert declared.returns == (("J1", "2"), ("R8", "1"))
    assert _track_and_via_ohm(declared) == pytest.approx(_track_and_via_ohm(nearest) - TRACK_OHM_PER_MM, rel=1e-6)
    with pytest.raises(ValueError, match="R8.9 is not a GND pad"):
        _get(board, tmp_path, pads, returns={("U7", "A"): ("R8", "9")})


def test_a_part_without_ground_returns_into_the_plane_beneath_it(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4), (17, 4)).part("L9", p1=("OUT", 17, 4), p2=("NEXT", 17, 8))
    result = _get(board, tmp_path, [("J1", "1"), ("L9", "1")])
    assert result.returns == (("J1", "2"), None)
    assert any("L9.1" in note and "plane beneath" in note for note in result.assumptions)
    assert any("Pads left on the anchor: U7.A" in note for note in result.assumptions)


def test_provenance_and_elements_describe_the_board(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4))
    result = _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    assert result.board_sha256 != result.stack.digest and len(result.board_sha256) == 64
    assert result.stack.digest != _get(board, tmp_path, [("J1", "1"), ("U7", "A")],
                                       replace(FOUR_LAYERS, permittivity=(4.4, 4.6, 4.5))).stack.digest
    tracks = [element for element in result.elements if element.role == "net"]
    assert [(element.start_mm, element.end_mm) for element in tracks] == [((2, 4), (14, 4))]
    assert tracks[0].height_mm == pytest.approx(0.5)
    assert {element.layers for element in result.elements if element.role == "return"} == {("F.Cu",), ("F.Cu", "In1.Cu")}


def _copper(points, width):
    """Outline of a route with round ends, as KiCad draws it."""
    return unary_union([LineString(pair).buffer(width / 2) for pair in pairwise(points)])


# Routes that a grid router leaves at pads and vias: jogs, near misses and tracks whose round ends merely overlap.
TOUCHING = {
    "bend beside a pad": [[(2, 4), (2.3, 4), (2.6, 3.7), (2.6, 2), (14, 2), (14, 4)]],
    "jog beside a pad": [[(2, 4), (2, 4.45), (2.25, 4.55), (8, 4.55), (8, 4), (14, 4)]],
    "track along a pad": [[(2, 4), (2, 5), (0.5, 5), (0.5, 3.5), (8, 3.5), (8, 4), (14, 4)]],
    "overlapping ends": [[(2, 4), (8, 4)], [(8.1, 4.1), (14, 4.1)]],
    "crossing": [[(2, 4), (14, 4)], [(8, 3), (8, 5)]],
    "narrow hairpin": [[(2, 4), (8, 4), (8, 4.25), (7, 4.25), (7, 5), (14, 5), (14, 4)]],
}


@pytest.mark.parametrize("routes", TOUCHING.values(), ids=TOUCHING)
def test_touching_copper_conducts_between_the_longest_and_the_shortest_network(tmp_path, routes):
    board = _plane_board()
    for points in routes:
        board.track("OUT", *points)
    result = _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    longest = result.net_resistance_ohm[0][0] / (RHO / 35e-6)
    pads = [box(x - 0.4, 3.6, x + 0.4, 4.4) for x in (2, 14)]
    exact = reference.sheet_squares(unary_union([_copper(points, 0.3) for points in routes] + pads), *pads, pitch=0.05)
    shortest = longest * result.resistance.low / (1 - FOUR_LAYERS.relative_uncertainty)
    # The model follows centre lines. It counts 0.4 mm within each pad, and up to half a square too much wherever
    # current turns or spreads: a corner has 0.56 squares instead of one.
    turns = sum(len(points) - 2 for points in routes) + 1
    assert shortest - 2 * 0.4 / 0.3 - turns / 2 < exact < longest


def test_random_routes_never_get_shorter_paths_longer_than_the_longest(tmp_path):
    """Where every contact is clear, the general network is the strict one of `feed_resistance`."""
    rng = random.Random(20261223)
    outcomes = Counter()
    for _ in range(150):
        board = BoardText(("F.Cu", "B.Cu")).part("J1", p1=("OUT", 0, 0)).part("U7", pA=("OUT", 6, 0))
        x, y, layer = 0.0, 0.0, "F.Cu"
        for _ in range(rng.randint(1, 5)):
            place = round(x + rng.choice((0, 0.1, 0.2, 1.5, 3)), 6), round(y + rng.choice((-1, -0.15, 0, 0.15, 1)), 6)
            if place != (x, y):
                board.track("OUT", (x, y), place, layer=layer)
            x, y = place
            if rng.random() < 0.3:
                board.via("OUT", x, y)
                layer = "B.Cu" if layer == "F.Cu" else "F.Cu"
        if layer == "B.Cu":
            board.via("OUT", x, y)
        if (x, y) != (6.0, 0.0):
            board.track("OUT", (x, y), (6, 0))
        layout = Layout(board.design, board.write(tmp_path), checked(TWO_LAYERS))
        try:
            longest, shortest = networks(layout, "OUT")
            ohms = [_between(network) for network in (longest, shortest)]
        except ValueError:
            outcomes["refused"] += 1
            continue
        assert ohms[1] <= ohms[0] * (1 + 1e-9)
        try:
            assert _between(connect(layout, "OUT", layout.distinct_pads("OUT"))) == pytest.approx(ohms[0], rel=1e-12, abs=0)
            assert ohms[0] == pytest.approx(ohms[1], rel=1e-12)
            outcomes["clear"] += 1
        except ValueError:
            outcomes["enclosed"] += 1
    assert outcomes["clear"] > 20 and outcomes["enclosed"] > 20


def _between(network):
    start, end = network.pads["J1", "1"], network.pads["U7", "A"]
    return 0.0 if start == end else potentials(network.edges, end, [start])[start][0]


def test_ground_copper_that_only_overlaps_still_reaches_the_plane(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4))
    whole = _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    board.items = [item for item in board.items if "(start 14 6) (end 14 8)" not in item]
    broken = _get(board.track("GND", (14, 6), (14, 7)).track("GND", (14, 7.1), (14, 8)), tmp_path, [("J1", "1"), ("U7", "A")])
    # The 0.1 mm between the ends is copper too.
    assert broken.resistance_ohm[0][0] == pytest.approx(whole.resistance_ohm[0][0], rel=1e-9)


def test_two_tracks_side_by_side_between_two_pads_act_as_one_wide_track(tmp_path):
    pads = [("J1", "1"), ("U7", "A")]
    wide = _get(_plane_board().track("OUT", (2, 4), (14, 4), width=0.4), tmp_path, pads)
    pair = _plane_board().track("OUT", (2, 3.9), (14, 3.9), width=0.2).track("OUT", (2, 4.1), (14, 4.1), width=0.2)
    side_by_side = _get(pair, tmp_path, pads)
    assert side_by_side.resistance_ohm[0][0] == pytest.approx(wide.resistance_ohm[0][0], rel=1e-9)
    assert side_by_side.inductance_h[0][0] == pytest.approx(wide.inductance_h[0][0], rel=1e-9, abs=0)


def test_pads_on_the_same_copper_cannot_both_be_terminals(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4)).part("J2", p5=("OUT", 14.2, 4))
    with pytest.raises(ValueError, match="J2.5 shares its copper with U7.A; list one of them"):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A"), ("J2", "5")])


def test_a_contact_that_could_shorten_a_loop_much_is_refused(tmp_path):
    board = _plane_board().track("OUT", *TOUCHING["track along a pad"][0])
    with pytest.raises(ValueError, match=r"loop to U7.A: copper that touches away from track ends could shorten it by \d+%"):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A")], limits=replace(RELAXED, contact_share=0.1))


def _mechanical(content):
    """A part without connections."""
    return f'(footprint "Test:H1" (layer "F.Cu") (at 0 0) (property "Reference" "H1") {content})'


def _pad(kind, x, y, size, layers, more=""):
    return f'(pad "" {kind} (at {x} {y}) {size} (layers "{layers}") {more})'


CUSTOM = "(primitives (gr_poly (pts (xy -0.5 0) (xy 0.5 0) (xy 0 -2.5)) (width 0.1) (fill yes)))"


def _filled(net, layer, corners):
    return (f'(zone (net "{net}") (layer "{layer}") (fill yes) (polygon (pts {corners})) '
            f'(filled_polygon (layer "{layer}") (pts {corners})))')


UNSUPPORTED = {
    "curved track": ('(arc (start 2 4) (mid 8 3) (end 14 4) (width 0.3) (layer "F.Cu") (net "OUT"))', "OUT has curved tracks"),
    "poured net": ('(zone (net "OUT") (layer "F.Cu") (polygon (pts (xy 3 3) (xy 5 3) (xy 5 5))))', "OUT has a copper zone"),
    "teardrop": ('(zone (net "OUT") (layer "F.Cu") (attr (teardrop (type padvia))) (polygon (pts (xy 3 3) (xy 5 3) (xy 5 5))))',
                 "OUT has teardrops"),
    "unfilled zone": ('(zone (net "GND") (layer "B.Cu") (polygon (pts (xy 0 0) (xy 5 0) (xy 5 5))))', "zone is not filled"),
    "hatched zone": (_filled("NEXT", "B.Cu", "(xy 0 9) (xy 5 9) (xy 5 12)").replace("(fill yes)", "(fill yes (mode hatch))"), "the NEXT zone is not a solid fill"),
    "copper drawing": ('(gr_line (start 3 0) (end 5 0) (stroke (width 0.2)) (layer "F.Cu"))', "unassigned copper artwork"),
    "another plane": (_filled("NEXT", "F.Cu", "(xy 4 5) (xy 12 5) (xy 12 7) (xy 4 7)"), "the NEXT zone on F.Cu shares the return"),
    "second return plane": (_filled("GND", "B.Cu", "(xy 0 0) (xy 9 0) (xy 9 3) (xy 0 3)"), "GND fills 2 layers"),
    "fill over a via": ('(via (at 8 9) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "NEXT"))', "fill on In1.Cu touches NEXT"),
    "short to another net": ('(segment (start 8 3) (end 8 9) (width 0.3) (layer "F.Cu") (net "NEXT"))', "OUT touches NEXT on F.Cu"),
    "backdrilled via": ('(via (at 8 4) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (backdrill (size 0.5)) (net "OUT"))',
                        "unsupported via geometry"),
    "countersunk via": ('(via (at 8 4) (size 0.6) (drill 0.3) (front_post_machining countersink) (layers "F.Cu" "B.Cu") (net "OUT"))',
                        "unsupported via geometry"),
    "pad with varying copper": (_mechanical(_pad("thru_hole circle", 8, 9, "(size 1 1) (drill 0.5)", "*.Cu", "(padstack (mode custom))")),
                                "unsupported pad geometry"),
    "via with varying rings": ('(via (at 8 4) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (padstack (mode custom)) (net "OUT"))',
                               "unsupported via geometry"),
    "detached copper": ('(segment (start 2 10) (end 4 10) (width 0.3) (layer "F.Cu") (net "OUT"))', "disconnected route"),
    "curved track of another net": ('(arc (start 8 2) (mid 8.1 4) (end 8 6) (width 0.3) (layer "F.Cu") (net "NEXT"))',
                                    "OUT touches NEXT on F.Cu"),
    "drawn field on copper": (_mechanical('(property "Value" "text" (at 8 4 0) (layer "F.Cu"))'), "unassigned copper artwork"),
    "pad ring of another net": (_mechanical(_pad("thru_hole circle", 8, 4.6, "(size 1.4 1.4) (drill 0.6)", "*.Cu")),
                                "OUT touches a loose pad on F.Cu"),
    "shifted pad": (_mechanical(_pad("smd rect", 8, 6, "(size 1 1) (drill (offset 0 -1.6))", "F.Cu")), "OUT touches a loose pad on F.Cu"),
    "edge contact": (_mechanical(_pad("connect rect", 8, 4, "(size 1 1)", "F.Cu")), "OUT touches a loose pad on F.Cu"),
    "custom pad": (_mechanical(_pad("smd custom", 8, 6, "(size 0.2 0.2)", "F.Cu", CUSTOM)), "outline of pad H1 is not supported"),
    "hole through the route": (_mechanical(_pad("np_thru_hole circle", 8, 4, "(size 1 1) (drill 1)", "*.Cu")),
                               "an unplated hole cuts through OUT"),
    "slot through the route": ('(gr_line (start 8 -1) (end 8 5) (stroke (width 0.05)) (layer "Edge.Cuts"))',
                               "the board edge cuts through OUT"),
}


@pytest.mark.parametrize("extra, reason", UNSUPPORTED.values(), ids=UNSUPPORTED)
def test_copper_outside_the_model_is_refused(tmp_path, extra, reason):
    board = _plane_board().track("OUT", (2, 4), (14, 4)).part("R9", p1=("NEXT", 17, 10))
    assert _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    if '"H1"' in extra:
        board.components.append({"ref": "H1", "pins": {}})
    with pytest.raises(ValueError, match=reason):
        _get(board.raw(extra), tmp_path, [("J1", "1"), ("U7", "A")])


ACROSS = "(xy 7 -1) (xy 9 -1) (xy 9 12) (xy 7 12)"  # A band across the plane of _plane_board.


def _rule_area(corners, pour="not_allowed", layers="*.Cu"):
    return (f'(zone (layers "{layers}") (keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour {pour}) '
            f'(footprints allowed)) (polygon (pts {corners})))')


# Whatever the fill of a plane has to keep clear of in its own file.
CONTRADICTIONS = {
    "rule area": (_rule_area(ACROSS), "covers a rule area without copper"),
    "fill of another net": (_filled("NEXT", "In1.Cu", ACROSS).replace("(fill yes)", "(priority 1) (fill yes)"), "touches NEXT"),
    "curved track": ('(arc (start 8 9) (mid 9 10) (end 10 9) (width 0.3) (layer "In1.Cu") (net "NEXT"))', "touches NEXT"),
    "almost straight track": ('(arc (start 8 9) (mid 9 9.000001) (end 10 9) (width 0.3) (layer "In1.Cu") (net "NEXT"))', "touches NEXT"),
    "milled slot": ('(gr_rect (start 7 -3) (end 9 3) (stroke (width 0.1)) (layer "Edge.Cuts"))', "covers the board edge"),
    "round cut-out": ('(gr_circle (center 8 9) (end 9 9) (stroke (width 0.1)) (layer "Edge.Cuts"))', "covers the board edge"),
    "cut-out in a part": (_mechanical('(fp_line (start 8 6) (end 8 8) (stroke (width 0.1)) (layer "Edge.Cuts"))'),
                          "covers the board edge"),
    "unplated hole": (_mechanical(_pad("np_thru_hole circle", 8, 8, "(size 3 3) (drill 3)", "*.Cu")), "covers an unplated hole"),
    "ring of a loose pad": (_mechanical(_pad("thru_hole oval", 8, 8, "(size 1 2) (drill oval 0.6 1.6)", "*.Cu")),
                            "touches a loose pad"),
}


@pytest.mark.parametrize("extra, reason", CONTRADICTIONS.values(), ids=CONTRADICTIONS)
def test_a_fill_that_ignores_its_surroundings_is_refused(tmp_path, extra, reason):
    board = _plane_board().track("OUT", (2, 4), (14, 4)).part("R9", p1=("NEXT", 17, 10))
    if '"H1"' in extra:
        board.components.append({"ref": "H1", "pins": {}})
    with pytest.raises(ValueError, match=f"the GND fill on In1.Cu {reason}"):
        _get(board.raw(extra), tmp_path, [("J1", "1"), ("U7", "A")])


def test_zones_that_fill_first_keep_others_out_of_their_outline(tmp_path):
    def get(priority):
        board = _plane_board((8, 9, 2.0)).track("OUT", (2, 4), (14, 4)).part("R9", p1=("NEXT", 17, 10))
        island = _filled("NEXT", "In1.Cu", "(xy 7.8 8.8) (xy 8.2 8.8) (xy 8.2 9.2) (xy 7.8 9.2)")
        outline = "(polygon (pts (xy 6 7) (xy 10 7) (xy 10 11) (xy 6 11)))"
        return _get(board.raw(re.sub(r"\(polygon .*?\)\)\)", f"{priority} {outline}", island)), tmp_path, [("J1", "1"), ("U7", "A")])

    # The plane reaches into the outline of a zone that is almost empty.
    with pytest.raises(ValueError, match="the GND fill on In1.Cu enters the NEXT zone, which comes first"):
        get("(priority 1)")
    with pytest.raises(ValueError, match="the GND and NEXT zones overlap on In1.Cu with the same priority"):
        get("")


@pytest.mark.parametrize("clearance, neighbour, owner", [
    (0.3, '(via (at 8 9) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "NEXT"))', None),
    (0.6, '(via (at 8 9) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "NEXT"))', "NEXT"),
    (0.6, '(segment (start 7.8 9) (end 8.2 9) (width 0.6) (layer "In1.Cu") (net "NEXT"))', "NEXT"),
    (0.6, _mechanical(_pad("thru_hole circle", 8, 9, "(size 0.6 0.6) (drill 0.3)", "*.Cu")), "a loose pad"),
    # KiCad lets a pad or its part ask for less than the zone does.
    (0.6, _mechanical(_pad("thru_hole circle", 8, 9, "(size 0.6 0.6) (drill 0.3)", "*.Cu", "(clearance 0.1)")), None),
    (0.6, _mechanical("(clearance 0.1)" + _pad("thru_hole circle", 8, 9, "(size 0.6 0.6) (drill 0.3)", "*.Cu")), None),
    (0.6, _mechanical(_pad("thru_hole roundrect", 8, 9, "(size 0.6 0.6) (drill 0.3)", "*.Cu",
                           "(roundrect_rratio 0.2) (chamfer_ratio 0.2) (chamfer top_left)")), "a loose pad"),
    # Without its ratio, the outline of a cut corner is unknown.
    (0.6, _mechanical(_pad("thru_hole roundrect", 8, 9, "(size 0.6 0.6) (drill 0.3)", "*.Cu", "(roundrect_rratio 0.2) (chamfer top_left)")),
     None),
])
def test_a_fill_closer_than_its_own_zone_asks_is_a_doubt_and_no_refusal(tmp_path, clearance, neighbour, owner):
    """The plane's hole of 0.7 mm radius leaves at most 0.4 mm around these neighbours. A board rule may allow that."""
    board = _plane_board((8, 9, 1.4)).track("OUT", (2, 4), (14, 4)).part("R9", p1=("NEXT", 17, 10)).raw(neighbour)
    board.items = [item.replace("(fill yes)", f"(connect_pads (clearance {clearance})) (fill yes)", 1) for item in board.items]
    if '"H1"' in neighbour:
        board.components.append({"ref": "H1", "pins": {}})
    doubts = _get(board, tmp_path, [("J1", "1"), ("U7", "A")]).doubts
    if owner is None:
        assert doubts == ()
    else:
        assert re.match(rf"The GND fill on In1\.Cu keeps 0\.\d{{3}} mm to {owner}, less than the 0\.6 mm of its own zone\.", *doubts)


@pytest.mark.parametrize("gap", [-0.002, -0.0005, 0.0, 0.004, 0.006])
def test_a_fill_that_all_but_touches_other_copper_is_a_short(tmp_path, gap):
    """No rule of a board allows less than 5 µm between two nets."""
    board = _plane_board(box(7, 8, 9, 10)).track("OUT", (2, 4), (14, 4)).part("R9", p1=("NEXT", 17, 10))
    board.track("NEXT", (7.6, 8.15 + gap), (8.4, 8.15 + gap), layer="In1.Cu")
    board.items = [item.replace("(fill yes)", "(connect_pads (clearance 0.6)) (fill yes)", 1) for item in board.items]
    pads = [("J1", "1"), ("U7", "A")]
    if gap > 0.005:
        assert "keeps 0.006 mm to NEXT" in _get(board, tmp_path, pads).doubts[0]
    else:
        with pytest.raises(ValueError, match="the GND fill on In1.Cu touches NEXT"):
            _get(board, tmp_path, pads)


@pytest.mark.parametrize("overlap", [0.0005, 0.0])
def test_a_short_shows_where_curves_are_drawn_as_straight_lines(tmp_path, overlap):
    """The round end of a wide track, whose polygon stays up to 1 µm inside the curve between its corners."""
    board = _plane_board().track("OUT", (2, 4), (14, 4)).part("R9", p1=("NEXT", 17, 10))
    end = 4 + 0.15 + 1.5 - overlap
    slant = math.tan(math.radians(180 / 64))  # Turns the middle between two corners towards the other track.
    board.track("NEXT", (8, end), (8 + 4 * slant, end + 4), width=3.0)
    with pytest.raises(ValueError, match="OUT touches NEXT on F.Cu"):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A")])


@pytest.mark.parametrize("diameter", [0.5, 12.0, 200.0])
def test_a_curve_is_drawn_within_a_micrometre_whatever_its_radius(diameter):
    circle = widened(Point(0, 0), diameter / 2)
    assert diameter / 2 - 1e-3 <= circle.exterior.distance(Point(0, 0)) <= diameter / 2


def test_a_large_round_pad_that_overlaps_a_track_by_a_micrometre_is_a_short(tmp_path):
    """The track's bend points at the middle of a line that stands for the pad's edge."""
    board = BoardText().part("J1", p1=("OUT", 9, 1), p2=("GND", 10, 1)).part("U7", pA=("OUT", 9, -1), pB=("GND", 10, -1))
    reach = 6 + 0.15 - 0.001
    board.via("GND", 10, 1).via("GND", 10, -1).track("OUT", (9, 1), (reach * math.cos(math.pi / 64), reach * math.sin(math.pi / 64)), (9, -1))
    board.raw(_mechanical(_pad("smd circle", 0, 0, "(size 12 12)", "F.Cu"))).components.append({"ref": "H1", "pins": {}})
    with pytest.raises(ValueError, match="OUT touches a loose pad on F.Cu"):
        _get(board.plane("GND", (-9, -9, 15, 9)), tmp_path, [("J1", "1"), ("U7", "A")])


@pytest.mark.parametrize("corner, refused", [("top_left", False), ("top_right", True)])
def test_a_chamfered_pad_has_its_real_outline(tmp_path, corner, refused):
    """A bend 0.35 mm from the cut corner lies within the rectangle around the pad."""
    board = BoardText().part("J1", p1=("OUT", 2, 3), p2=("GND", 2, 5)).part("U7", pA=("OUT", 4, 5), pB=("GND", 4, 7))
    board.via("GND", 2, 5).via("GND", 4, 7).track("OUT", (2, 3), (6.893, 3.893), (4, 5)).plane("GND", (-3, -1, 19, 12))
    chamfered = f"(roundrect_rratio 0) (chamfer_ratio 0.25) (chamfer {corner} bottom_right)"
    board.raw(_mechanical(_pad("smd roundrect", 8, 5, "(size 2 2)", "F.Cu", chamfered))).components.append({"ref": "H1", "pins": {}})
    if refused:
        with pytest.raises(ValueError, match="OUT touches a loose pad on F.Cu"):
            _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    else:
        assert _get(board, tmp_path, [("J1", "1"), ("U7", "A")])


def test_a_pad_with_an_unknown_outline_matters_only_where_it_decides(tmp_path):
    def board(y):
        text = _plane_board().track("OUT", (2, 4), (14, 4))
        text.components.append({"ref": "H1", "pins": {}})
        return text.raw(_mechanical(_pad("smd trapezoid", 8, y, "(size 1 1) (rect_delta 0 0.4)", "F.Cu")))

    assert _get(board(6.5), tmp_path, [("J1", "1"), ("U7", "A")])
    with pytest.raises(ValueError, match=r"the outline of pad H1 is not supported, and the rectangle around it touches OUT"):
        _get(board(4.8), tmp_path, [("J1", "1"), ("U7", "A")])


def test_a_net_that_crosses_itself_everywhere_is_refused_before_it_is_cut(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4))
    for index in range(32):
        board.track("OUT", (3 + 0.3 * index, 4), (3 + 0.3 * index, 11), width=0.1).track("OUT", (2.5, 5 + 0.18 * index), (13, 5 + 0.18 * index), width=0.1)
    with pytest.raises(ValueError, match="OUT touches or crosses itself in more than 300 places, too many to trace"):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A")])


def test_many_warnings_of_the_board_fit_an_entry(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4))
    for index in range(40):
        board.components.append({"ref": f"H{index}", "pins": {}})
        board.raw(f'(footprint "Test:H" (layer "F.Cu") (at {30 + index} 30) (property "Reference" "H{index}") '
                  '(pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu")))')
    result = _get(board, tmp_path, [("J1", "1"), ("U7", "A")])
    assert result.assumptions[-1] == "32 more parity warnings."
    assert len(interconnect(result, "feed")["provenance"]["assumptions"]) == len(result.assumptions) < 32


def test_a_file_nested_beyond_reading_is_refused_by_name(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4)).raw("(a " * 100_000 + ")" * 100_000)
    with pytest.raises(ValueError, match="the board file is nested too deeply"):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A")])


def test_a_net_with_too_much_copper_to_search_is_refused_by_name(tmp_path, monkeypatch):
    monkeypatch.setattr(contacts, "_MOST_PIECES", 4)
    with pytest.raises(ValueError, match="GND has more than 4 tracks, vias and pads"):
        _get(_plane_board().track("OUT", (2, 4), (14, 4)), tmp_path, [("J1", "1"), ("U7", "A")])


def test_more_copper_than_the_field_between_two_nets_can_take_is_refused(tmp_path):
    """Without a plane. Every track is at least one piece, however coarse the division."""
    board = BoardText(("F.Cu", "B.Cu")).part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 60, 4), pB=("GND", 60, 6))
    board.track("OUT", (2, 4), (60, 4)).track("GND", (2, 6), (60, 6))
    for index in range(90):
        x = 4 + 0.6 * index
        board.track("OUT", (x, 4), (x, 3))
    with pytest.raises(ValueError, match="both nets together have more than 160 pieces of copper"):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A")], TWO_LAYERS)


def test_current_that_does_not_settle_is_refused(monkeypatch):
    monkeypatch.setattr(crowding, "_MAX_STEPS", 1)
    close = [Piece((0, y, 0), (20, y, 0), width=1.0, thickness=0.035) for y in (0.0, 1.2)]
    loops = Conductors(("U1.1",), (), tuple(close), 1, [[1.0, -1.0]], [[1.0, -1.0]], [])
    with pytest.raises(ValueError, match="the current in the tracks does not settle"):
        crowding.crowding(loops)


def test_a_loop_of_very_many_tracks_without_a_plane_is_refused(tmp_path):
    board = BoardText(("F.Cu", "B.Cu")).part("J1", p1=("OUT", 2, 2), p2=("GND", 2, 8)).part("C4", p1=("OUT", 40, 2), p2=("GND", 40, 8))
    for net, y in (("OUT", 2), ("GND", 8)):
        board.track(net, *((2 + 38 * step / 61, y + 0.2 * (step % 2 if step < 61 else 0)) for step in range(62)))
    with pytest.raises(ValueError, match="a routed loop of more than 120 tracks is unsupported"):
        _get(board, tmp_path, [("J1", "1"), ("C4", "1")], TWO_LAYERS)


def _beside_track(pours):
    """Fills of the return net at growing distances from a track of another net."""
    board = _plane_board().track("OUT", (2, 4), (14, 4)).part("X", p1=("NEXT", 8, 14)).track("NEXT", (-30, 12.45), (40, 12.45), layer="In1.Cu")
    for index, gap in enumerate(pours):
        board.pour("GND", box(-28 + 4 * index, 12.6 + gap, -26 + 4 * index, 16))
    board.items = [item.replace("(fill yes)", "(connect_pads (clearance 0.6)) (fill yes)", 1) if item.startswith("(zone") else item
                   for item in board.items]
    return board


def test_equal_doubts_count_once_and_many_are_summed_up(tmp_path):
    pads = [("J1", "1"), ("U7", "A")]
    doubt, = _get(_beside_track([0.3] * 9), tmp_path, pads).doubts
    assert "keeps 0.300 mm to NEXT" in doubt
    result = _get(_beside_track([0.1 + 0.02 * index for index in range(12)]), tmp_path, pads)
    assert len(result.doubts) == 9
    assert [f"{0.1 + 0.02 * index:.3f}" in doubt for index, doubt in enumerate(result.doubts[:8])] == [True] * 8
    assert result.doubts[8] == "4 more places of the GND fill on In1.Cu keep less than their zone asks for, 0.260 mm or more."
    assert interconnect(result, "feed")["provenance"]["doubts"] == list(result.doubts)


def test_only_the_return_plane_of_a_network_raises_doubts(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (14, 4)).part("R9", p1=("NEXT", 17, 10)).part("R8", p1=("AUX", 17, 8))
    island = _filled("NEXT", "In2.Cu", "(xy 6 7) (xy 10 7) (xy 10 11) (xy 6 11)").replace("(fill yes)", "(connect_pads (clearance 0.6)) (fill yes)", 1)
    board.raw(island).track("AUX", (10.5, 9), (12, 9), layer="In2.Cu")
    assert _get(board, tmp_path, [("J1", "1"), ("U7", "A")]).doubts == ()


def test_values_describe_the_copper_as_saved(tmp_path):
    result = _get(_plane_board().track("OUT", (2, 4), (14, 4)), tmp_path, [("J1", "1"), ("U7", "A")])
    assert "as saved in the board file" in result.assumptions[0] and "refill" in result.assumptions[0]


@pytest.mark.parametrize("name", ["highest_hz", "void_share", "neighbour_share", "parallel_share", "crowding_share", "contact_share"])
@pytest.mark.parametrize("value", [math.nan, math.inf, -0.1])
def test_limits_that_compare_with_nothing_are_refused(name, value):
    with pytest.raises(ValueError, match=f"{name} must be a finite number that is not negative"):
        Limits(**{name: value})


@pytest.mark.parametrize("change, reason", [
    ({"resistivity_ohm_m": 5e-324}, "resistivity of 4.94066e-324 ohm m"), ({"resistivity_ohm_m": 1.0}, "resistivity of 1 ohm m"),
    ({"via_plating_mm": 1e-9}, "plating of 1e-09 mm"), ({"via_plating_mm": 3.0}, "plating of 3 mm"),
    ({"temperature_c": -234.4}, "temperature of -234.4 °C"),
    ({"layers": {**FOUR_LAYERS.layers, "F.Cu": (0.0, 1e-300)}}, "copper thickness of 1e-300 mm"),
    ({"layers": {**FOUR_LAYERS.layers, "B.Cu": (900.0, 0.035)}}, "depth of 900 mm"),
    ({"permittivity": (4.4, 1e9, 4.4)}, "permittivity of 1e\\+09"), ({"solder_mask": (30.0, 3.5)}, "solder mask of 30 mm"),
])
def test_a_stack_that_no_board_has_is_refused_by_name(tmp_path, change, reason):
    board = _plane_board().track("OUT", (2, 4), (14, 4))
    with pytest.raises(ValueError, match=f"no board has a {reason}"):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A")], replace(FOUR_LAYERS, **change))


def test_surroundings_that_a_saved_fill_respects_are_accepted(tmp_path):
    pads = [("J1", "1"), ("U7", "A")]
    board = _plane_board((8, 8, 3.4), (12, 10, 1.4)).track("OUT", (2, 4), (14, 4))
    plain = _get(board, tmp_path, pads)
    board.components.append({"ref": "H1", "pins": {}})
    slot = _pad("np_thru_hole oval", 8, 8, "(size 1 3) (drill oval 1 3)", "*.Cu").replace("(at 8 8)", "(at 8 8 30)")
    ringless = _pad("thru_hole circle", 12, 10, "(size 1.8 1.8) (drill 1)", "*.Cu", "(remove_unused_layers yes) (keep_end_layers yes)")
    board.raw(_mechanical(slot + ringless + '(property "Value" "text" (at 8 4 0) (layer "F.Cu") (hide yes))'))
    board.raw(_rule_area(ACROSS, pour="allowed")).raw(_rule_area(ACROSS, layers="B.Cu"))
    board.raw('(gr_rect (start -4 -2) (end 20 13) (stroke (width 0.1)) (layer "Edge.Cuts"))')
    crowded = _get(board, tmp_path, pads)
    assert (crowded.resistance_ohm, crowded.inductance) == (plain.resistance_ohm, plain.inductance)


def test_a_plane_that_does_not_carry_the_return_is_refused(tmp_path):
    pads = [("J1", "1"), ("U7", "A")]

    def board(*fills):
        text = _plane_board()
        text.items = [item for item in text.items if not item.startswith("(zone")]
        for corners in fills:
            text.plane("GND", corners)
        return text.track("OUT", (2, 4), (14, 4))

    with pytest.raises(ValueError, match=r"GND plane on In1.Cu ends under the route on F.Cu near \(2, 4\)"):
        _get(board((-3, -1, 10, 12)), tmp_path, pads)
    with pytest.raises(ValueError, match="ends under the route"):
        _get(board((-3, -1, 8, 12), (8.5, -1, 19, 12)), tmp_path, pads)
    with pytest.raises(ValueError, match="J1.2 has no routed connection to the GND plane"):
        _get(board((-3, -1, 19, 7)), tmp_path, pads)
    # Without any plane the ground tracks alone do not connect both parts.
    with pytest.raises(ValueError, match="disconnected route"):
        _get(board(), tmp_path, pads)


def test_a_wide_gap_in_the_plane_is_refused_with_its_share(tmp_path):
    pads = [("J1", "1"), ("U7", "A")]
    slotted = _plane_board((8, 4, 5.0)).track("OUT", (2, 4), (14, 4))
    with pytest.raises(ValueError, match=r"loop to U7.A: holes and edges of the In1.Cu plane could add \d+% to its inductance"):
        _get(slotted, tmp_path, pads, limits=Limits())
    wires = _supply() + _wires((2, 4, ABOVE), (14, 4, ABOVE)) + _load(14)
    whole, open_ = (_meshed([wires], void)[0, 0] for void in (None, lambda x, y: math.hypot(x - 8, y - 4) < 2.5))
    assert open_ > whole * (1 + Limits().void_share / 2)


def test_copper_that_crowds_the_route_is_refused_with_its_share(tmp_path):
    pads = [("J1", "1"), ("U7", "A")]
    board = _plane_board().track("OUT", (2, 4), (14, 4)).part("R9", p1=("NEXT", 17, 3.4))
    beside = _get(board.track("NEXT", (3, 3.4), (17, 3.4)), tmp_path, pads)
    assert beside.inductance.low < _get(_plane_board().track("OUT", (2, 4), (14, 4)), tmp_path, pads).inductance.low
    crowded = board.track("NEXT", (17, 3.4), (17, 4.6), (13, 4.6)).track("NEXT", (13, 4.6), (3, 4.6))
    with pytest.raises(ValueError, match=r"loop to U7.A: copper beside the route could take \d+% of its inductance"):
        _get(crowded, tmp_path, pads, limits=Limits(neighbour_share=0.2))


def test_a_routed_return_needs_pads_and_open_space(tmp_path):
    board = _pair().part("L9", p1=("OUT", 20, 2), p2=("NEXT", 20, 6))
    with pytest.raises(ValueError, match="L9.1 needs a declared GND pad"):
        _get(board, tmp_path, [("J1", "1"), ("L9", "1")], TWO_LAYERS)
    assert _get(board, tmp_path, [("J1", "1"), ("L9", "1")], TWO_LAYERS, returns={("L9", "1"): ("C4", "2")})
    poured = _pair().part("R9", p1=("NEXT", 30, 8)).plane("NEXT", (10, 0, 30, 9), layer="B.Cu")
    with pytest.raises(ValueError, match="the NEXT zone on B.Cu lies in the loop without being its return"):
        _get(poured, tmp_path, [("J1", "1"), ("C4", "1")], TWO_LAYERS)


@pytest.mark.parametrize("change, reason", [
    ({"permittivity": None}, "declare a permittivity"),
    ({"permittivity": (4.4, 4.6)}, "invalid dielectric data"),
    ({"permittivity": (4.4, 0.5, 4.4)}, "invalid dielectric data"),
    ({"solder_mask": (0.0, 3.5)}, "invalid dielectric data"),
    ({"layers": {"F.Cu": (0.0, 0.035), "B.Cu": (1.565, 0.035)}, "permittivity": (4.5,)}, "layer table differs"),
    ({"layers": {"F.Cu": (0.0, 0.035), "In1.Cu": (0.02, 0.035), "In2.Cu": (1.0, 0.035), "B.Cu": (1.565, 0.035)}},
     "no room for a dielectric"),
    ({"layers": {"F.Cu": (0.0, 0.035), "In1.Cu": (0.2, 0.035), "In2.Cu": (0.5, 0.035), "B.Cu": (0.765, 0.035)}},
     "stack thickness differs from the board"),
])
def test_a_stack_that_does_not_fit_the_board_is_refused(tmp_path, change, reason):
    board = _plane_board().track("OUT", (2, 4), (14, 4))
    with pytest.raises(ValueError, match=reason):
        _get(board, tmp_path, [("J1", "1"), ("U7", "A")], replace(FOUR_LAYERS, **change))


def test_the_boards_own_physical_stack_must_agree(tmp_path):
    def layers(permittivity):
        copper = '(layer "{}" (type "copper") (thickness 0.035))'
        core = '(layer "dielectric {}" (type "core") (thickness {}) (epsilon_r {}))'
        items = [copper.format("F.Cu"), core.format(1, 0.465, permittivity), copper.format("In1.Cu"), core.format(2, 0.465, 4.6),
                 copper.format("In2.Cu"), core.format(3, 0.53, 4.4), copper.format("B.Cu")]
        return f"(setup (stackup {' '.join(items)}))"

    board = _plane_board().track("OUT", (2, 4), (14, 4))
    path = board.write(tmp_path)
    text = path.read_text()
    for permittivity, accepted in ((4.4, True), (3.9, False)):
        path.write_text(text.replace("(setup)", layers(permittivity)))
        arguments = (board.design, path, "OUT", [("J1", "1"), ("U7", "A")], FOUR_LAYERS)
        if accepted:
            assert extract(*arguments, return_net="GND", limits=RELAXED).terminals == (("U7", "A"),)
        else:
            with pytest.raises(ValueError, match="permittivity mismatch"):
                extract(*arguments, return_net="GND", limits=RELAXED)


@pytest.mark.parametrize("pads, options, reason", [
    ([("J1", "1")], {}, "an anchor and at least one other pad"),
    ([("J1", "1"), ("J1", "1")], {}, "each once"),
    ([("J1", "1"), ("U7", "B")], {}, "U7.B is not on OUT"),
    ([("J1", "1"), ("U9", "A")], {}, "U9.A is not on OUT"),
    ([("J1", "1"), ("U7", "A")], {"returns": {("J1", "2"): ("U7", "B")}}, "not a listed terminal"),
    ([("J1", "1"), ("U7", "A")], {"limits": Limits(highest_hz=5e9)}, "not short against the wavelength"),
    ([("J1", "1"), ("U7", "A")], {"limits": Limits(highest_hz=0)}, "highest frequency must be at least 1 Hz"),
    ([("J1", "1"), ("U7", "A")], {"limits": Limits(highest_hz=4e5)}, "gathers in the plane only above 0.5 MHz"),
])
def test_requests_the_board_cannot_answer_are_refused(tmp_path, pads, options, reason):
    with pytest.raises(ValueError, match=reason):
        _get(_plane_board().track("OUT", (2, 4), (14, 4)), tmp_path, pads, **options)


def test_range_covers_the_resistive_plane_from_its_lowest_to_its_highest_frequency(tmp_path):
    """The declared band against a sheet with copper's own resistance."""
    result = _get(_plane_board().track("OUT", (2, 4), (14, 4)), tmp_path, [("J1", "1"), ("U7", "A")])
    loop = [_supply() + _wires((2, 4, ABOVE), (14, 4, ABOVE)) + _load(14)]
    sheet = reference.Sheet((-3.25, 19.25), (-1.25, 12.25), 0.5, sheet_ohm=RHO / 35e-6)
    middle = result.closed_inductance_h[0][0]
    assert result.highest_hz == result.limits.highest_hz
    formed, slow, fast = (reference.sheet_loops(loop, sheet, frequency=frequency)[0, 0].imag / (2 * math.pi * frequency)
                          for frequency in (result.lowest_hz, 1e3, result.highest_hz))
    assert formed == pytest.approx(middle, rel=0.03)
    assert slow > 1.2 * middle
    assert result.inductance.low * middle < fast < result.inductance.high * middle


@pytest.mark.parametrize("radius", [0.05, 0.1, 0.2])
def test_sheet_mesh_preserves_geos_double_coordinates_and_scalar_fallbacks(radius):
    plane_area = box(-2, -4, 3, 4)
    native = sheet_resistance(plane_area, [Landing((float(x), 0.0), radius, radius + 0.075) for x in (0, 1)], 1.0)
    for scalar in (np.float64, np.float32, np.int64):
        typed = sheet_resistance(plane_area, [Landing((scalar(x), scalar(0)), radius, radius + 0.075) for x in (0, 1)], 1.0)
        assert typed == native
    if radius == 0.1:
        assert native.most[0][0] == 0.7249982975715397
    non_native_radius = sheet_resistance(
        plane_area,
        [Landing((np.float32(x), np.float32(0)), np.float32(0.25), np.float32(0.325)) for x in (0, 1)],
        1.0,
    )
    assert non_native_radius == sheet_resistance(plane_area, [Landing((float(x), 0.0), 0.25, 0.325) for x in (0, 1)], 1.0)


@pytest.mark.parametrize("displacement", [-200.0, 0.0, 200.0])
def test_sheet_mesh_quadtree_matches_geos_at_cell_boundaries(displacement):
    area = box(displacement - 2.0, -1.25, displacement + 2.0, 1.25)
    radius = 0.125
    boundary = displacement + radius + 0.1
    part_counts = []
    for offset in (
        math.nextafter(boundary, -math.inf),
        boundary,
        math.nextafter(boundary, math.inf),
    ):
        native_parts = list(sheet_module._Squares(area, {Landing((offset, 0.0), radius, radius + 0.075): radius}).parts())
        fallback_landing = Landing((offset, 0.0), np.float64(radius), radius + 0.075)
        geos_parts = list(sheet_module._Squares(area, {fallback_landing: np.float64(radius)}).parts())
        assert shapely.to_wkb(native_parts).tolist() == shapely.to_wkb(geos_parts).tolist()
        part_counts.append(len(native_parts))
    assert part_counts[0] > part_counts[-1]
    empty_landing = Landing((math.nan, 0.0), radius, radius + 0.075)
    assert list(sheet_module._Squares(area, {empty_landing: radius}).parts())


def test_sheet_mesh_reduction_order_and_joined_cuts(monkeypatch):
    copper = box(-40, -40, 40, 40).difference(box(-1, -6, 1, 6))
    landings = [
        Landing((-4.0, 0.0), 0.25, 0.45),
        Landing((-3.7, 0.0), 0.25, 0.45),
        Landing((4.0, 0.0), 0.25, 0.45),
        Landing((0.0, 9.0), 0.25, 0.45),
    ]
    popped = []
    interior = []
    equal_degree_ties = 0
    groups_count = len(sheet_module._joined(landings))
    original_build = sheet_module._build_mesh
    original_pop = sheet_module.heapq.heappop

    def point_for(node: int) -> tuple[float, float]:
        index = node - groups_count
        return interior[index] if index < len(interior) else (math.inf, math.inf)

    def record_build(triangles, groups):
        mesh = original_build(triangles, groups)
        assert mesh.interior == sorted(mesh.interior)
        interior[:] = mesh.interior
        return mesh

    def record_pop(queue):
        nonlocal equal_degree_ties
        degree, node = event = original_pop(queue)
        point = point_for(node)
        if queue and queue[0][0] == degree and queue[0][1] != node:
            assert point < point_for(queue[0][1])
            equal_degree_ties += 1
        popped.append((degree, point))
        return event

    monkeypatch.setattr(sheet_module, "_build_mesh", record_build)
    monkeypatch.setattr(sheet_module.heapq, "heappop", record_pop)
    first = sheet_resistance(copper, landings, 0.5e-3)
    first_trace = list(popped)
    assert equal_degree_ties > 0
    popped.clear()
    second = sheet_resistance(copper, landings, 0.5e-3)
    assert first == second
    assert first_trace == popped
    assert any(node == (math.inf, math.inf) for _, node in first_trace)
    assert first.least[0] == [0.0, 0.0, 0.0]
    assert first.most[0] == [0.0, 0.0, 0.0]
    assert 0.0 < first.least[1][1] < first.most[1][1]
    assert 0.0 < first.least[2][2] < first.most[2][2]


def test_sheet_mesh_extraction_is_symmetric_under_terminal_permutation(tmp_path):
    board = _plane_board().track("OUT", (2, 4), (8, 4), (14, 4)).track("OUT", (8, 4), (8, 1))
    board.part("C3", p1=("OUT", 8, 1), p2=("GND", 10, 1)).track("GND", (10, 1), (12, 1)).via("GND", 12, 1)
    pcb_path = board.write(tmp_path, "permuted_branch.kicad_pcb")
    forward = extract(board.design, pcb_path, "OUT", [("J1", "1"), ("U7", "A"), ("C3", "1")], FOUR_LAYERS, return_net="GND", limits=RELAXED)
    swapped = extract(board.design, pcb_path, "OUT", [("J1", "1"), ("C3", "1"), ("U7", "A")], FOUR_LAYERS, return_net="GND", limits=RELAXED)
    assert forward.resistance_ohm[0][0] == swapped.resistance_ohm[1][1]
    assert forward.resistance_ohm[1][1] == swapped.resistance_ohm[0][0]
    assert forward.resistance_ohm[0][1] == swapped.resistance_ohm[1][0]
def test_sparse_junctions_and_ambiguous_pairs_keep_order(monkeypatch):
    from itertools import islice

    from tracecad.sim.parasitics import network
    from tracecad.sim.parasitics.layout import Track

    tracks = [
        Track((0, 0), (2, 0), "F.Cu", 0.2),
        Track((1, 0), (1, 1), "F.Cu", 0.2),
        Track((0, 0.1), (2, 0.1), "F.Cu", 0.2),
        *[Track((100 + i * 3, 0), (101 + i * 3, 0), "F.Cu", 0.2) for i in range(100)],
    ]
    original = network._distance
    calls = []

    def counted(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(network, "_distance", counted)
    pieces, grazed = network.split_at_junctions(tracks, [])
    nodes = network.nodes_of(tracks, [])
    pairs = list(network.unclear_tracks(tracks, nodes))
    assert pieces == [
        Track((0, 0), (1, 0), "F.Cu", 0.2),
        Track((1, 0), (2, 0), "F.Cu", 0.2),
        *tracks[1:],
    ]
    assert grazed == []
    assert pairs == [
        ("ambiguous segment intersection", tracks[0], tracks[1]),
        ("ambiguous segment intersection", tracks[0], tracks[2]),
        ("ambiguous segment intersection", tracks[1], tracks[2]),
    ]
    assert list(islice(network.unclear_tracks(tracks, nodes), 2)) == pairs[:2]
    assert len(calls) < 100
