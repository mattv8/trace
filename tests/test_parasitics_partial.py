"""Partial inductances against printed examples, brute-force integration and a meshed return sheet."""

import math
import random
from itertools import pairwise

import numpy as np
import parasitics_reference as reference
import pytest
from parasitics_boards import TWO_LAYERS, BoardText

from tracecad.sim.parasitics.crowding import crowding
from tracecad.sim.parasitics.extraction import extract
from tracecad.sim.parasitics.layout import Track
from tracecad.sim.parasitics.linear import least_ratio
from tracecad.sim.parasitics.loops import Conductors
from tracecad.sim.parasitics.network import Edge
from tracecad.sim.parasitics.partial import Piece, mutual
from tracecad.sim.parasitics.voids import edge_allowance


def _bar(length, width, thickness, shift=0.0, depth=0.0):
    return Piece((0.0, shift, depth), (length, shift, depth), width, thickness)


def _loop(points, width, thickness):
    pieces = [Piece(a, b, width, thickness) for a, b in pairwise([*points, points[0]])]
    return sum(mutual(one, other) for one in pieces for other in pieces)


@pytest.mark.parametrize("width, thickness, printed", [(10, 10, 14.816), (40, 10, 12.983), (4, 1, 17.588)])
def test_straight_bars_match_rosas_printed_values(width, thickness, printed):
    # E. B. Rosa, Bulletin of the Bureau of Standards 4, 301 (1908), page 315: bars of 10 m, in microhenry.
    bar = _bar(10_000, width, thickness)
    assert mutual(bar, bar) * 1e6 == pytest.approx(printed, rel=3e-4)


def test_square_loop_of_bar_matches_rosas_printed_value():
    # Page 320: a square of 10 m sides made of a 1 cm square bar has 55.53 uH.
    side = 10_000
    points = [(0, 0, 0), (side, 0, 0), (side, side, 0), (0, side, 0)]
    assert _loop(points, 10, 10) * 1e6 == pytest.approx(55.53, rel=1e-4)


def test_rectangular_loop_of_track_matches_rosas_formula():
    # Page 320, equation (25), in nanohenry with lengths in cm: a 36 mm by 2.5 mm loop of 0.3 mm track.
    a, b, section = 3.6, 0.25, 0.03 + 0.0035
    d = math.hypot(a, b)
    printed = 4 * ((a + b) * math.log(2 * a * b / section) - a * math.log(a + d) - b * math.log(b + d)
                   - (a + b) / 2 + 2 * d + 0.447 * section)
    assert _loop([(0, 0, 0), (36, 0, 0), (36, 2.5, 0), (0, 2.5, 0)], 0.3, 0.035) * 1e9 == pytest.approx(printed, rel=2e-3)


def test_any_two_straight_pieces_match_brute_force_integration():
    rng = random.Random(7)
    for _ in range(40):
        depths = rng.choice([(0.0, 0.0), (0.0, 0.5), (0.2, 1.6)])
        ends = [(rng.uniform(0, 10), rng.uniform(0, 10)) for _ in range(4)]
        one = Piece((*ends[0], depths[0]), (*ends[1], depths[0]), 0.3, 0.035)
        other = Piece((*ends[2], depths[1]), (*ends[3], depths[1]), 0.3, 0.035)
        gap = one.own_distance if depths[0] == depths[1] else 0.0
        expected = reference.neumann((one.start, one.end), (other.start, other.end), gap)
        assert mutual(one, other) == pytest.approx(expected, rel=1e-6, abs=1e-16)


@pytest.mark.parametrize("degrees", [90, 45, 10, 1, 0.01, 0])
def test_pieces_that_meet_at_a_bend_stay_continuous_down_to_a_straight_line(degrees):
    angle = math.radians(degrees)
    one = Piece((0, 0, 0), (5, 0, 0), 0.3, 0.035)
    other = Piece((5, 0, 0), (5 + 4 * math.cos(angle), 4 * math.sin(angle), 0), 0.3, 0.035)
    expected = reference.neumann((one.start, one.end), (other.start, other.end), one.own_distance, 1600)
    assert mutual(one, other) == pytest.approx(expected, rel=1e-5, abs=1e-15)


def test_cutting_a_track_changes_nothing():
    whole, first, second = _bar(9, 0.3, 0.035), _bar(5, 0.3, 0.035), Piece((5, 0, 0), (9, 0, 0), 0.3, 0.035)
    assert mutual(first, first) + mutual(second, second) + 2 * mutual(first, second) == pytest.approx(
        mutual(whole, whole), rel=1e-12, abs=0)


@pytest.mark.parametrize("width, thickness, shift, depth", [
    (0.3, 0.035, 0.5, 0.0), (1.0, 0.035, 0.0, 0.47), (3.0, 0.035, 0.0, 0.25), (0.3, 0.15, 0.5, 0.0), (0.3, 0.3, 0.6, 0.0)])
def test_separate_bars_match_bundles_of_filaments(width, thickness, shift, depth):
    # One mean distance for the whole cross-section costs a few tenths of a percent once a bar is a tenth as wide as long.
    y, z = np.meshgrid((np.arange(40) + 0.5) / 40 * width, (np.arange(8) + 0.5) / 8 * thickness)
    distance = np.hypot(y.reshape(-1, 1) - y.reshape(1, -1) - shift, z.reshape(-1, 1) - z.reshape(1, -1) - depth)
    length = np.full(distance.shape, 30.0)
    expected = reference._parallel_filaments(length, length, np.zeros(distance.shape), distance).mean()
    assert mutual(_bar(30, width, thickness), _bar(30, width, thickness, shift, depth)) == pytest.approx(expected, rel=5e-3, abs=0)


@pytest.mark.parametrize("height", [0.5, 1.0, 1.5])
def test_images_match_a_meshed_plane_for_a_closed_loop_with_a_bend(height):
    corners = [(0, 0, 0), (0, 0, height), (9, 0, height), (9, 4, height), (9, 4, 0)]
    pieces = [Piece(a, b, radius=0.15) if a[2] != b[2] else Piece(a, b, 0.3, 0.035) for a, b in pairwise(corners)]
    images = sum(mutual(one, other) + mutual(one, other.mirrored(0.0)) for one in pieces for other in pieces)
    wires = [reference.Wire(a, b, 0.15 if a[2] != b[2] else math.exp(-1.5) * 0.335, 0.0 if a[2] != b[2] else 0.3)
             for a, b in pairwise(corners)]
    sheet = reference.Sheet((-4.25, 13.25), (-4.25, 8.25), 0.5)
    assert images == pytest.approx(reference.sheet_loop(wires, sheet), rel=0.01, abs=0)


@pytest.mark.parametrize("height, extent, crossing", [
    (0.5, 1.0, True), (0.5, 2.5, True), (1.0, 2.0, True), (1.0, 4.0, True), (0.5, 2.5, False), (1.0, 2.0, False)])
def test_plane_holes_add_less_than_their_allowance(height, extent, crossing):
    centre = 0.0 if crossing else extent / 2
    wires = reference.polyline([(0, 0, 0), (0, 0, height), (10, 0, height), (10, 0, 0)], math.exp(-1.5) * 0.335, 0.3)
    sheet = reference.Sheet((-3.25, 13.25), (-3.25, 3.25), 0.5)
    hole = reference.sheet_loop(wires, sheet, lambda x, y: math.hypot(x - 5, y - centre) < extent / 2)
    added = hole - reference.sheet_loop(wires, sheet)
    assert 0 < added < edge_allowance(height, -extent / 2 if crossing else 0.0, extent)


def test_a_slot_across_the_return_adds_less_than_its_allowance():
    wires = reference.polyline([(0, 0, 0), (0, 0, 0.5), (10, 0, 0.5), (10, 0, 0)], math.exp(-1.5) * 0.335, 0.3)
    sheet = reference.Sheet((-3.25, 13.25), (-5.25, 5.25), 0.5)
    slot = reference.sheet_loop(wires, sheet, lambda x, y: abs(x - 5) < 0.6 and abs(y) < 3.1)
    added = slot - reference.sheet_loop(wires, sheet)
    extent = math.hypot(1.0, 6.5)
    assert 0.5e-9 < added < edge_allowance(0.5, -extent / 2, extent)


COPPER_OHM_M = 1.72e-8


def _pair(widths, lateral, depth, thickness, length=400.0):
    """Long go and return tracks, with the inductance per metre of evenly spread current."""
    pieces = (Piece((0, 0, 0), (length, 0, 0), widths[0], thickness),
              Piece((length, lateral, depth), (0, lateral, depth), widths[1], thickness))
    partial = [[mutual(one, other) for other in pieces] for one in pieces]
    edges = tuple(Edge(0, 1, Track(part.start[:2], part.end[:2], "F.Cu", part.width), 1.0) for part in pieces)
    loops = Conductors(("far end",), edges, pieces, 1, [[1.0, 1.0]], [[1.0, 1.0]], partial)
    return crowding(loops), sum(map(sum, partial)) / length * 1e3


def _elliptic(modulus):
    a, b = 1.0, math.sqrt(1 - modulus**2)
    for _ in range(60):
        a, b = (a + b) / 2, math.sqrt(a * b)
    return math.pi / 2 / a


@pytest.mark.parametrize("widths, gap", [((1.0, 1.0), 0.2), ((3.0, 3.0), 0.5), ((3.0, 0.5), 0.5), ((1.0, 0.2), 1.0)])
def test_current_gathers_like_the_exact_solution_of_two_coplanar_strips(widths, gap):
    # Conformal map of the half plane above both strips onto a rectangle; its modulus is a cross-ratio of their edges.
    first, second = widths
    modulus = math.sqrt(gap * (first + gap + second) / ((first + gap) * (second + gap)))
    exact = reference.MU0 / 2 * _elliptic(modulus) / _elliptic(math.sqrt(1 - modulus**2))
    gathered, even = _pair(widths, sum(widths) / 2 + gap, 0.0, 1e-3)
    assert gathered.inductance[0] * even == pytest.approx(exact, rel=0.01, abs=0)


CLOSE_PAIRS = [((0.15, 0.15), 0.35, 0.0), ((0.3, 0.3), 0.5, 0.0), ((0.3, 0.3), 2.8, 0.0), ((1.0, 1.0), 1.2, 0.0),
               ((3.0, 3.0), 3.2, 0.0), ((3.0, 3.0), 5.5, 0.0), ((3.0, 0.3), 2.0, 0.0), ((1.0, 1.0), 0.0, 1.565),
               ((3.0, 3.0), 1.5, 1.565), ((1.0, 1.0), 0.0, 0.2), ((1.0, 1.0), 0.8, 0.2)]


@pytest.mark.parametrize("thickness", [0.0175, 0.035, 0.07])
@pytest.mark.parametrize("widths, lateral, depth", CLOSE_PAIRS)
def test_gathered_current_bounds_inductance_of_close_tracks(widths, lateral, depth, thickness):
    """Against copper divided into resistive filaments, whose current finds its own place at every frequency."""
    bars = [reference._split(reference.Strip(x - width / 2, x + width / 2, y, y + thickness), 30, 6)
            for width, x, y in zip(widths, (0.0, lateral), (0.0, depth))]
    (_, slow), (_, middle), (_, fast) = reference.line_impedance(bars[:1], bars[1:], COPPER_OHM_M, [1e3, 1e7, 1e8])
    gathered, even = _pair(widths, lateral, depth, thickness)
    assert even == pytest.approx(slow, rel=0.01, abs=0)
    assert gathered.inductance[0] * 0.97 * even < min(middle, fast)


def test_extracted_routed_pair_loss_matches_filaments(tmp_path):
    width, thickness, spacing, length = 0.3, 0.035, 2.5, 36.0
    board = BoardText(("F.Cu", "B.Cu")).part("J1", p1=("OUT", 2, 2), p2=("GND", 2, 2 + spacing))
    board.part("C4", p1=("OUT", 2 + length, 2), p2=("GND", 2 + length, 2 + spacing))
    board.track("OUT", (2, 2), (2 + length, 2), width=width)
    board.track("GND", (2, 2 + spacing), (2 + length, 2 + spacing), width=width)
    result = extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("C4", "1")],
                     TWO_LAYERS, return_net="GND")
    strips = [reference._split(reference.Strip(y - width / 2, y + width / 2, 0, thickness), 30, 6)
              for y in (0, spacing)]
    (ohm, _), = reference.line_impedance(strips[:1], strips[1:], COPPER_OHM_M, [result.highest_hz])
    actual = result.fast_resistance_ohm[0][0] / (length * 1e-3)
    assert 0.95 * ohm < actual < 1.7 * ohm


def test_gathered_current_of_two_loops_follows_from_each_alone():
    """The strips settle in proportion to the currents, so one matrix holds every combination of them."""
    tracks = tuple(Piece((0, y, 0), (30, y, 0), width=1.0, thickness=0.035) for y in (0.0, 1.3, 3.0))
    both = crowding(Conductors(("U1.1", "U2.1"), (), tracks, 2, [], [[1.0, 0.0, -1.0], [0.0, 1.0, -1.0]], []))
    for currents in ((1.0, -1.0), (1.0, 1.0), (0.3, -2.0)):
        alone = crowding(Conductors(("U1.1",), (), tracks, 2, [], [[*currents, -sum(currents)]], []))
        for matrix, expected in ((both.gathered, alone.gathered), (both.even, alone.even)):
            assert np.array(currents) @ np.array(matrix) @ currents == pytest.approx(expected[0][0], rel=1e-6, abs=0)
    # Opposing currents in neighbouring tracks gather most.
    assert least_ratio(both.gathered, both.even) < 0.95 * min(both.inductance)


def test_copper_as_thick_as_the_track_is_wide_is_refused():
    with pytest.raises(ValueError, match="half its width"):
        _pair((0.1, 0.1), 0.4, 0.0, 0.07)
