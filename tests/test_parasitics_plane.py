"""The return plane where it ends, narrows or has holes, against exact solutions, rasters, filaments and a mesh."""

import math
from dataclasses import replace
from fractions import Fraction
from itertools import combinations

import numpy as np
import parasitics_reference as reference
import pytest
from parasitics_boards import FOUR_LAYERS, BoardText
from shapely import affinity, contains_xy
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from tracecad.sim.parasitics.binding import interconnect
from tracecad.sim.parasitics.extraction import extract
from tracecad.sim.parasitics.linear import least_ratio
from tracecad.sim.parasitics.lines import (
    MU0,
    CrossSection,
    Side,
    mean_log_distance,
    plane_loss,
)
from tracecad.sim.parasitics.ranges import SHEET_EXCESS, SHEET_MARGIN, Limits
from tracecad.sim.parasitics.returns import Plane
from tracecad.sim.parasitics.sheet import Landing, sheet_resistance
from tracecad.sim.parasitics.voids import (
    Line,
    Voids,
    edge_allowance,
    strip_inductance,
    strip_loss,
)

RHO, COPPER = 1.72e-8, 0.035
SHEET_OHM = RHO / 35e-6
ABOVE = 0.5  # Middle of the front copper from the middle of the In1 plane.
OPENED = Limits(10e6, 9.0, 9.0, 9.0, 9.0, 9.0)
PADS = [("J1", "1"), ("U7", "A")]


# --- Ratios of quadratic forms ---

@pytest.mark.parametrize("own", [10.0**-power for power in range(5, 13)])
def test_rounding_only_lowers_the_least_ratio(own):
    """Two currents that share nearly all of their path. Their difference sees what each has of its own."""
    first, second = ([[Fraction(1) + Fraction(part * own), Fraction(1)], [Fraction(1), Fraction(1) + Fraction(part * own)]] for part in (0.895, 1.0))
    rounded = [[[float(value) for value in row] for row in form] for form in (first, second)]
    apart = [Fraction(form[0][0]) + Fraction(form[1][1]) - 2 * Fraction(form[0][1]) for form in rounded]
    exact = apart[0] / apart[1]
    assert 0 <= least_ratio(*rounded) <= exact


def test_least_ratio_of_forms_with_shared_and_vanishing_loops():
    form = [[4.0, 1.0], [1.0, 3.0]]
    assert least_ratio(form, form) == 1
    assert least_ratio([[0.5 * value for value in row] for row in form], form) == pytest.approx(0.5, rel=1e-8)
    # Two terminals behind the same connection, and one whose loop does not use the plane at all.
    shared = [[4.0, 4.0, 0.0], [4.0, 4.0, 0.0], [0.0, 0.0, 0.0]]
    assert least_ratio([[0.9 * value for value in row] for row in shared], shared) == pytest.approx(0.9, rel=1e-8)
    # The first form vanishes for opposite currents, so nothing above zero is right.
    assert least_ratio([[1.0, 1.0], [1.0, 1.0]], [[1.0, 0.0], [0.0, 1.0]]) == 0


def test_least_ratio_agrees_with_eigenvalues_from_below():
    random = np.random.default_rng(4)
    for size in (1, 2, 5, 9):
        one, other = (root @ root.T + 0.1 * np.eye(size) for root in random.normal(size=(2, size, size)))
        inverse = np.linalg.inv(np.linalg.cholesky(other))
        exact = np.linalg.eigvalsh(inverse @ one @ inverse.T)[0]
        assert exact * (1 - 1e-6) < least_ratio(one.tolist(), other.tolist()) <= exact


# --- Direct current in the plane ---

@pytest.mark.parametrize("distance", [1.0, 5.0, 30.0])
def test_two_vias_in_a_wide_plane_have_the_exact_spreading_resistance(distance):
    ends = [Landing((sign * distance / 2, 0.0), 0.175, 0.3) for sign in (-1, 1)]
    (squares,), = sheet_resistance(box(-200, -200, 200, 200), ends, 1.0).most
    # Two equal cylinders in a conducting sheet.
    assert squares == pytest.approx(math.acosh(distance / 0.35) / math.pi, rel=0.045)


@pytest.mark.parametrize("radius, other", [(0.05, 0.05), (0.1, 0.1), (0.175, 0.175), (0.8, 0.8), (0.05, 0.8), (0.5, 2.0)])
@pytest.mark.parametrize("gap", [0.05, 0.15, 0.5, 3.0])
def test_declared_range_covers_small_and_close_contacts(radius, other, gap):
    distance = radius + gap + other
    exact = math.acosh((distance**2 - radius**2 - other**2) / (2 * radius * other)) / (2 * math.pi)
    for angle in (0, 20, 45):
        along = np.array([math.cos(math.radians(angle)), math.sin(math.radians(angle))])
        ends = [Landing(tuple(0.03 + place * along), size, 1.01 * size) for place, size in ((-radius, radius), (gap + other, other))]
        result = sheet_resistance(box(-60, -60, 60, 60), ends, 1.0)
        # The bounds need no margin for what lies outside, only for the mesh.
        assert result.least[0][0] < exact * 1.01 and exact < result.most[0][0] * (1 + SHEET_MARGIN)
        assert 0.9 * result.most[0][0] <= result.least[0][0] <= result.most[0][0]


@pytest.mark.parametrize("radius, gap", [(0.04, 1.0), (0.175, 0.03)])
def test_contacts_that_the_mesh_cannot_resolve_are_refused(radius, gap):
    ends = [Landing((sign * (radius + gap / 2), 0.0), radius, 1.01 * radius) for sign in (-1, 1)]
    with pytest.raises(ValueError, match=r"the connection to the return plane at .* less than 0.05 mm"):
        sheet_resistance(box(-20, -20, 20, 20), ends, 1.0)


def test_contacts_with_common_copper_act_as_one():
    anchor, pad, via = (Landing(at, radius, radius) for at, radius in (((-8.0, 0.0), 0.175), ((8.0, 0.0), 0.8), ((8.7, 0.0), 0.175)))
    matrix = np.array(sheet_resistance(WIDE, [anchor, pad, via], 1.0).most)
    assert np.all(matrix == matrix[0, 0]) and matrix[0, 0] > 0


WIDE = box(-14, -9, 14, 9)
NARROWED = {
    "neck": unary_union([box(-14, -9, -1, 9), box(1, -9, 14, 9), box(-1, -0.25, 1, 0.25)]),
    "short neck": unary_union([box(-14, -9, -0.15, 9), box(0.15, -9, 14, 9), box(-0.15, -0.25, 0.15, 0.25)]),
    "slit": WIDE.difference(box(-0.1, -9, 0.1, 7)),
    "row of clearance holes": WIDE.difference(unary_union([Point(0, 1.27 * k).buffer(0.515) for k in range(-7, 8)])),
}


@pytest.mark.parametrize("copper", NARROWED.values(), ids=NARROWED)
def test_narrow_copper_keeps_its_resistance_when_it_is_turned(copper):
    ends = [Point(x, 2) for x in (-9, 9)]
    exact = reference.sheet_squares(copper, *(end.buffer(0.5) for end in ends), pitch=0.05)
    for angle, shift in ((0, (0.0, 0.0)), (20, (0.13, 0.57)), (45, (0.4, 0.2))):
        turned = [affinity.translate(affinity.rotate(shape, angle, origin=(0, 0)), *shift) for shape in (copper, *ends)]
        (squares,), = sheet_resistance(turned[0], [Landing((end.x, end.y), 0.5, 0.5) for end in turned[1:]], 1.0).most
        # Finite elements come out low, never high.
        assert exact / (1 + SHEET_MARGIN) < squares < exact * 1.01


def test_loops_share_the_plane_between_their_landings():
    anchor, first, second = (Landing(at, 0.175, 0.3) for at in ((-8.0, 0.0), (8.0, 1.0), (3.0, -4.0)))
    matrix = np.array(sheet_resistance(WIDE, [anchor, first, second, anchor, first], 1.0).most)
    assert matrix == pytest.approx(matrix.T, rel=1e-9)
    assert np.all(matrix[2] == 0)  # A return through the anchor's own via uses no plane.
    assert np.array_equal(matrix[0], matrix[3])
    direct, = sheet_resistance(WIDE, [first, second], 1.0).most
    assert matrix[0, 0] + matrix[1, 1] - 2 * matrix[0, 1] == pytest.approx(direct[0], rel=0.02)


# Two halves with a thin bridge between the landings and a wide one 6 mm behind them, outside of the first area.
BRIDGES = unary_union([box(-5, -3, -1, 12), box(1, -3, 5, 12), box(-1, -0.125, 1, 0.125), box(-1, 6, 1, 11)])
ON_BRIDGES = [Landing(at, radius, radius) for at, radius in (((-1.3, 0.0), 0.2), ((1.3, 0.0), 0.2), ((1.9, 0.6), 0.25), ((-2.0, -0.6), 0.2))]


@pytest.mark.parametrize("count", [2, 3, 4])
def test_copper_outside_the_area_of_calculation_stays_within_the_bounds(count):
    """For every combination of currents, which the smallest ratio of two quadratic forms covers."""
    landings = ON_BRIDGES[:count]
    result = sheet_resistance(BRIDGES, landings, 1.0)
    exact = reference.raster_loops(BRIDGES, [Point(landing.at).buffer(landing.radius) for landing in landings], 0.025).tolist()
    assert least_ratio(exact, result.least) > 0.98
    assert least_ratio(result.most, exact) > 1 / (1 + SHEET_MARGIN)
    assert least_ratio(result.least, result.most) >= 0.9


def test_a_plane_with_nothing_outside_has_one_resistance():
    result = sheet_resistance(box(-4, -4, 4, 4), ON_BRIDGES[:3], 1.0)
    assert result.least == result.most


def _slotted(x0, y0, x1, y1):
    """Copper with a slot every 0.28 mm, as a plane in a dense field of tracks."""
    slots = [box(x0 + 0.28 * k, y0 + 0.5, x0 + 0.28 * k + 0.15, y1 - 0.5) for k in range(1, int((x1 - x0) / 0.28))]
    return box(x0, y0, x1, y1).difference(unary_union(slots))


def test_a_plane_too_intricate_to_calculate_is_refused():
    """In the first area, and where copper outside of it matters."""
    first = [Landing((x, 0.0), 0.175, 0.3) for x in (-9, 9)]
    with pytest.raises(ValueError, match="the return plane is too intricate to calculate up to 36 mm from its connections"):
        sheet_resistance(_slotted(-20, -18, 20, 18), first, 1.0)
    halves = [box(-18, -12, -1, 8), box(1, -12, 18, 8), _slotted(-18, 8, -1, 25), _slotted(1, 8, 18, 25), box(-1, 18, 1, 22)]
    with pytest.raises(ValueError, match="too intricate to calculate up to 1[0-9] mm from its connections"):
        sheet_resistance(unary_union(halves), [Landing((x, 0.0), 0.175, 0.3) for x in (-2, 2)], 1.0)


def test_a_landing_as_wide_as_its_copper_connects_both_sides():
    strip = box(-14, -0.4, 14, 0.4)
    (first, shared), (_, second) = sheet_resistance(strip, [Landing((x, 0.0), 0.4, 0.4) for x in (-6.0, 0.0, 6.0)], 1.0).most
    assert first == pytest.approx(shared) and second == pytest.approx(2 * first, rel=0.01)


def test_landings_without_common_copper_are_refused():
    apart = unary_union([box(-14, -9, -1, 9), box(1, -9, 14, 9)])
    with pytest.raises(ValueError, match="no copper between two of its connections"):
        sheet_resistance(apart, [Landing((x, 0.0), 0.175, 0.3) for x in (-5.0, 5.0)], 1.0)


# --- Fast current beside the ends of a plane ---

@pytest.mark.parametrize("width, height, left, right", [
    (0.2, 0.2, 0.25, 0.25), (0.2, 0.5, 0.5, 0.5), (0.2, 1.5, 0.05, 3.0), (0.2, 0.2, 0.05, 3.0), (1.0, 0.2, 0.5, 0.5),
    (1.0, 0.5, 0.25, 3.0), (1.0, 1.5, 1.0, 1.0), (3.0, 0.5, 1.0, 6.0), (3.0, 1.5, 2.0, 2.0), (3.0, 0.2, 2.0, 2.0),
])
def test_strip_solution_encloses_a_line_over_a_plane_that_ends(width, height, left, right):
    """Two-dimensional filaments whose current divides freely within the track and the plane."""
    track = reference._split(reference.Strip(-width / 2, width / 2, height - COPPER / 2, height + COPPER / 2), 50, 3)
    plane = reference._split(reference.Strip(-left, right, -COPPER / 2, COPPER / 2), 90, 3)
    (resistance, inductance), = reference.line_impedance([track], [plane], RHO, [10e6])
    line = Line(LineString([(0, 0), (1, 0)]), height, width)
    sides = [(left + offset, right - offset) for offset, _ in line.offsets]
    own = mean_log_distance(0.0, 0.0, width + COPPER, width + COPPER)
    even = MU0 / (2 * math.pi) * (mean_log_distance(0.0, 2 * height, width, width) - own)
    highest = even + line.shared(strip_inductance(*side, height) for side in sides)
    assert inductance < highest < 1.10 * inductance
    assert even < 1.10 * inductance  # The even current of a wide plane is no upper bound here.
    crowded = line.shared(strip_loss(*side, height, COPPER / 10) - 1 / (2 * math.pi * height) for side in sides)
    squares = max(plane_loss(width, height, 1.0) * 1e-3 + crowded, 1 / (left + right)) * 1e3
    section = CrossSection(width, COPPER, Side(((height - COPPER, 1.0),), True), Side((), False))
    surface = math.sqrt(math.pi * 10e6 * MU0 * RHO)
    fast = math.hypot(RHO / (width * COPPER) * 1e6 + squares * SHEET_OHM,
                      section.skin_resistance(RHO, 10e6) + (squares - plane_loss(width, height, 1.0)) * surface)
    assert resistance < fast < 1.40 * resistance


def test_strip_solution_has_the_known_limits():
    # One far edge leaves the half plane. Two edges in the middle leave mu0 / (4 pi) ln(1 + (h / a)^2).
    assert strip_inductance(0.3, 1e6, 0.5) == pytest.approx(edge_allowance(0.5, 0.3, 1e3), rel=1e-5, abs=0)
    assert strip_inductance(-0.3, 1e6, 0.5) == pytest.approx(edge_allowance(0.5, -0.3, 1e3), rel=1e-5, abs=0)
    assert strip_inductance(0.4, 0.4, 0.5) == pytest.approx(MU0 / (4 * math.pi) * math.log(1 + (0.5 / 0.4)**2), rel=1e-9, abs=0)
    # Far from every edge the return spreads over pi times the height, with a loss of 1 / (2 pi h).
    assert strip_loss(400.0, 400.0, 0.5, 0.0035) == pytest.approx(1 / (2 * math.pi * 0.5), rel=1e-3)
    # The density squared, summed over the strip by brute force.
    half, place = 1.75, complex(-1.25, 0.8)
    x = np.linspace(-(half - 0.0035), half - 0.0035, 2_000_001)
    root = np.sqrt(place**2 - half**2)
    density = np.real(root / (place - x)) / (math.pi * np.sqrt(half**2 - x**2))
    assert strip_loss(0.5, 3.0, 0.8, 0.0035) == pytest.approx(float(np.trapezoid(density**2, x)), rel=1e-3)


GRID = reference.Sheet((-10.25, 10.25), (-7.25, 7.25), 0.5)


def _allowance_over_effect(width, height, void):
    """What the range allows for a void in the plane, against what it adds to a track over a meshed one."""
    wires = [reference.Wire((-8, 0, 0), (-8, 0, height), 0.15),
             reference.Wire((-8, 0, height), (8, 0, height), math.exp(-1.5) * (width + COPPER), width),
             reference.Wire((8, 0, height), (8, 0, 0), 0.15)]
    cells = [box(x - 0.25, y - 0.25, x + 0.25, y + 0.25) for x in GRID.cells()[0] for y in GRID.cells()[1] if void(x, y)]
    whole = box(-10.25, -7.25, 10.25, 7.25)
    line = Line(LineString([(-8, 0), (8, 0)]), height, width)
    voids = Voids(Plane("GND", "In1.Cu", 0.0, whole.difference(unary_union(cells))), [], COPPER)
    border = Voids(Plane("GND", "In1.Cu", 0.0, whole), [], COPPER).beside(line).added
    allowed = voids.holes([line], []) + voids.beside(line).added - border
    return allowed / (reference.sheet_loop(wires, GRID, void) - reference.sheet_loop(wires, GRID))


@pytest.mark.parametrize("width, height, diameter, offset", [
    (0.3, 0.5, 3.0, 0.0), (0.3, 0.5, 3.0, 2.0), (3.0, 0.5, 1.5, 0.0), (3.0, 0.5, 1.5, 1.5), (3.0, 1.0, 3.0, 1.5),
])
def test_holes_beside_and_under_a_wide_track_stay_within_their_allowance(width, height, diameter, offset):
    assert 1.2 < _allowance_over_effect(width, height, lambda x, y: math.hypot(x, y - offset) < diameter / 2) < 4


@pytest.mark.parametrize("wide, long", [(1.0, 6.0), (0.5, 6.0), (0.5, 3.0), (1.0, 3.0), (0.5, 8.0)])
def test_slots_across_a_track_stay_within_their_allowance(wide, long):
    assert 1.5 < _allowance_over_effect(0.3, 0.5, lambda x, y: abs(x) < wide / 2 + 0.1 and abs(y) < long / 2 + 0.1) < 5


# --- Whole boards ---

def _narrow_board(neck, length=20.0, track=0.3):
    """A feed over a plane that narrows between its two parts."""
    board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 30, 4), pB=("GND", 30, 6))
    board.track("OUT", (2, 4), (30, 4), width=track)
    for x in (2, 30):
        board.track("GND", (x, 6), (x, 8), width=1.0).via("GND", x, 8)
    copper = unary_union([box(-2, 0, 16 - length / 2, 10), box(16 + length / 2, 0, 34, 10),
                          box(16 - length / 2, 4 - neck / 2, 16 + length / 2, 4 + neck / 2)])
    return board.pour("GND", copper), copper


def _wire(start, end, width=0.3):
    upright = start[2] != end[2]
    return reference.Wire(start, end, 0.1625 if upright else math.exp(-1.5) * (width + COPPER), 0.0 if upright else width)


def _closed(points, widths):
    return [_wire(start, end, width) for start, end, width in zip(points, points[1:], widths)]


def _extracted(board, tmp_path, limits=OPENED):
    return extract(board.design, board.write(tmp_path), "OUT", PADS, FOUR_LAYERS, return_net="GND", limits=limits)


@pytest.mark.parametrize("neck", [0.5, 2.0])
def test_a_narrow_plane_confines_the_return_current(tmp_path, neck):
    board, copper = _narrow_board(neck)
    result = _extracted(board, tmp_path)
    vias = [Point(x, 8) for x in (2, 30)]
    around = unary_union([copper, *(via.buffer(0.3) for via in vias)])
    exact = SHEET_OHM * reference.sheet_squares(around, *(via.buffer(0.175) for via in vias), pitch=0.05)
    tracks = sum(element.resistance_ohm for element in result.elements)
    assert result.resistance_ohm[0][0] - tracks == pytest.approx(exact, rel=0.03)
    # The meshed plane has copper's resistance at 10 MHz. Its current finds its own way through the neck.
    points = [(2, 8, 0), (2, 8, ABOVE), (2, 6, ABOVE), (2, 4, ABOVE), (30, 4, ABOVE), (30, 6, ABOVE), (30, 8, ABOVE), (30, 8, 0)]
    loop = _closed(points, [0.3, 1.0, 0.8, 0.3, 0.8, 1.0, 0.3])
    sheet = reference.Sheet((-2.25, 34.25), (-0.25, 10.25), 0.5, SHEET_OHM)
    inside = copper.buffer(1e-9)
    meshed = reference.sheet_loop(loop, sheet, lambda x, y: not contains_xy(inside, x, y), 10e6)
    inductance = meshed.imag / (2 * math.pi * 10e6)
    widened = result.inductance_h[0][0] * (result.inductance.high - 1)
    assert result.closed_inductance_h[0][0] < inductance < result.closed_inductance_h[0][0] + widened
    assert result.fast_resistance_ohm[0][0] > tracks + meshed.real
    highest = result.resistance_ohm[0][0] * result.fast_resistance
    assert highest >= result.fast_resistance_ohm[0][0] * (1 + FOUR_LAYERS.relative_uncertainty) * (1 - 1e-9)


def test_the_range_at_direct_current_allows_for_the_mesh_of_the_plane(tmp_path):
    board, _ = _narrow_board(1.0, track=2.6)
    exact_stack = replace(FOUR_LAYERS, relative_uncertainty=0.0)
    result = extract(board.design, board.write(tmp_path), "OUT", PADS, exact_stack, return_net="GND", limits=OPENED)
    total, tracks = result.resistance_ohm[0][0], [element for element in result.elements if len(element.layers) == 1]
    plane = 1 - sum(element.resistance_ohm for element in result.elements) / total
    assert plane > 0.3
    # At the low end, pads and rings are ideal: 0.4 mm at both ends of the route, 0.4 and 0.3 mm of each 2 mm to a via.
    ideal = sum(element.resistance_ohm * {"net": 0.8 / 28, "return": 0.7 / 2}[element.role] for element in tracks) / total
    assert result.resistance.low == pytest.approx(1 - ideal - SHEET_EXCESS * plane, abs=1e-3)
    assert result.resistance.high == pytest.approx(1 + SHEET_MARGIN * plane, abs=1e-3)


def test_a_wide_detour_far_from_the_route_stays_within_the_range(tmp_path):
    """A bridge of 1 mm under the track, and one of 5 mm beyond the area that is calculated first."""
    board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 4.6, 4), pB=("GND", 4.6, 6))
    board.track("OUT", (2, 4), (4.6, 4)).via("GND", 2, 6).via("GND", 4.6, 6)
    copper = unary_union([box(-3, 2, 2.3, 17), box(4.3, 2, 10, 17), box(2.3, 3.5, 4.3, 4.5), box(2.3, 12, 4.3, 17)])
    result = extract(board.pour("GND", copper).design, board.write(tmp_path), "OUT", PADS, FOUR_LAYERS, return_net="GND")
    contacts = [Point(x, 6) for x in (2, 4.6)]
    around = unary_union([copper, *(contact.buffer(0.3) for contact in contacts)])
    plane = SHEET_OHM * reference.sheet_squares(around, *(contact.buffer(0.175) for contact in contacts), pitch=0.05)
    exact = sum(element.resistance_ohm for element in result.elements) + plane
    tolerance, extracted = FOUR_LAYERS.relative_uncertainty, result.resistance_ohm[0][0]
    assert extracted * result.resistance.low / (1 - tolerance) < exact < extracted * result.resistance.high / (1 + tolerance)


def test_a_resistive_entry_stands_for_its_loop_up_to_the_frequency_it_states(tmp_path):
    """There the return still spreads in the plane, so the real inductance is several times the extracted one."""
    height, width = 0.1, 2.5
    board = BoardText().part("J1", p1=("OUT", 2, 8), p2=("GND", 2, 11)).part("U7", pA=("OUT", 32, 8), pB=("GND", 32, 11))
    board.track("OUT", (2, 8), (32, 8), width=width).plane("GND", (-4, 0, 38, 24))
    for x in (2, 32):
        board.track("GND", (x, 11), (x, 13), width=1.0).via("GND", x, 13)
    stack = replace(FOUR_LAYERS, layers={**FOUR_LAYERS.layers, "In1.Cu": (height, COPPER)})
    result = extract(board.design, board.write(tmp_path), "OUT", PADS, stack, return_net="GND")
    limit = interconnect(result, "feed", resistive=True)["provenance"]["resistive_to_hz"]
    points = [(2, 13, 0), (2, 13, height), (2, 11, height), (2, 8, height), (32, 8, height), (32, 11, height), (32, 13, height), (32, 13, 0)]
    sheet = reference.Sheet((-4.5, 38.5), (-0.5, 24.5), 1.0, SHEET_OHM)
    plane = reference.sheet_loop(_closed(points, [0.3, 1.0, 0.8, width, 0.8, 1.0, 0.3]), sheet, None, limit)
    impedance = sum(element.resistance_ohm for element in result.elements) + plane
    assert plane.imag / (2 * math.pi * limit) > 5 * result.inductance_h[0][0]
    assert abs(impedance) == pytest.approx(result.resistance_ohm[0][0], rel=0.07)


def test_a_neck_that_dominates_a_feed_is_refused_or_counted(tmp_path):
    board, _ = _narrow_board(0.15, track=1.0)
    with pytest.raises(ValueError, match=r"loop to U7.A: holes and edges of the In1.Cu plane could add \d+% to its inductance"):
        _extracted(board, tmp_path, Limits())
    result = _extracted(board, tmp_path)
    tracks = sum(element.resistance_ohm for element in result.elements)
    neck = SHEET_OHM * 20 / 0.15
    assert neck < result.resistance_ohm[0][0] - tracks < 1.05 * neck


def test_loss_at_high_frequency_is_refused_where_nothing_bounds_it(tmp_path):
    """Beyond 150 % of added inductance the strip solution came out too low against free currents."""
    wide_over_neck, estimate = _extracted(_narrow_board(0.15, track=2.6)[0], tmp_path), _extracted(_narrow_board(0.25)[0], tmp_path)
    assert wide_over_neck.void_share > 1.5 > estimate.void_share > Limits().void_share
    with pytest.raises(ValueError, match=r"plane could add \d+% to an inductance.*unknown above 150%.*resistive=True"):
        interconnect(wide_over_neck, "feed")
    for entry in (interconnect(wide_over_neck, "feed", resistive=True), interconnect(estimate, "feed")):
        assert entry["provenance"]["opened_limits"]["void_share"] == 9.0
        assert any("all ranges are estimates" in note for note in entry["provenance"]["assumptions"])


def _forked_board(spread, corners=(0, 0, 25, 12), holes=()):
    """A feed that splits into two branches, whose returns enter the plane behind their loads."""
    board = BoardText().part("J1", p1=("OUT", 2, 6), p2=("GND", 2, 8)).track("OUT", (2, 6), (8, 6)).via("GND", 2, 8)
    for ref, y in (("U1", 6 + spread), ("U2", 6 - spread)):
        board.part(ref, p1=("OUT", 21, y), p2=("GND", 23, y)).track("OUT", (8, 6), (8, y), (21, y)).via("GND", 23, y)
    return board.plane("GND", corners, *holes)


@pytest.mark.parametrize("spread, corners, holes", [
    (0.5, (0, 5, 25, 12), ()), (1.0, (0, 4.25, 25, 12), ()), (1.0, (0, 0, 25, 12), ((14, 7, 1.6),)),
    (0.75, (0, 0, 25, 12), ((11, 6, 1.05), (14, 6, 1.05), (17, 6, 1.05))),
])
def test_what_voids_add_is_covered_for_every_combination_of_currents(tmp_path, spread, corners, holes):
    """Edges and holes beside, under and between two branches, for currents in the same direction and against each other."""
    board = _forked_board(spread, corners, holes)
    pads = [("J1", "1"), ("U1", "1"), ("U2", "1")]
    result = extract(board.design, board.write(tmp_path), "OUT", pads, FOUR_LAYERS, return_net="GND", limits=OPENED)
    loops = [_closed([(2, 8, 0), (2, 8, ABOVE), (2, 6, ABOVE), (8, 6, ABOVE), (8, y, ABOVE), (21, y, ABOVE), (23, y, ABOVE), (23, y, 0)],
                     [0.3, 0.8, 0.3, 0.3, 0.3, 0.8, 0.3]) for y in (6 + spread, 6 - spread)]
    x0, y0, x1, y1 = corners

    def void(x, y):
        return (x < x0) | (x > x1) | (y < y0) | (y > y1) | np.logical_or.reduce([np.hypot(x - a, y - b) < d / 2 for a, b, d in holes or [(0, 0, 0)]])

    sheet = reference.Sheet((-1, 27), (-2, 14), 0.5)
    added = reference.sheet_loops(loops, sheet, void) - reference.sheet_loops(loops, sheet)
    own = np.array(result.inductance_h)
    assert least_ratio((result.inductance.high / 1.03 * own).tolist(), (own + added).tolist()) >= 1


def _pairs_and_network(board, folder, pads, stack, **options):
    path = board.write(folder)
    network = extract(board.design, path, "OUT", pads, stack, return_net="GND", limits=OPENED, **options)
    return network, [(one, other, extract(board.design, path, "OUT", [one, other], stack, return_net="GND", limits=OPENED, **options))
                     for one, other in combinations(pads, 2)]


def test_the_range_holds_for_current_between_any_two_pads(tmp_path):
    """Such a current is a loop of its own. Extracted alone, it has its own range, which must lie within that of the network."""
    board = _forked_board(1.0, holes=((14, 7, 1.6),)).part("R9", p1=("NEXT", 21, 11))
    board.track("NEXT", (9, 5.45), (20, 5.45))  # Beside one branch only.
    network, pairs = _pairs_and_network(board, tmp_path, [("J1", "1"), ("U1", "1"), ("U2", "1")], FOUR_LAYERS)
    inductance = np.array(network.inductance_h)
    for one, other, alone in pairs:
        currents = np.array([float(pin == other) - float(pin == one) for pin in network.terminals])
        value = currents @ inductance @ currents
        assert alone.inductance_h[0][0] == pytest.approx(value, rel=0.02, abs=0)
        assert network.inductance.low * value <= alone.inductance.low * alone.inductance_h[0][0] * 1.001
        assert network.inductance.high * value >= alone.inductance.high * alone.inductance_h[0][0] * 0.999
        assert network.resistance.low <= alone.resistance.low * 1.001 and network.resistance.high >= alone.resistance.high * 0.999


def test_a_gap_between_the_pads_of_a_part_is_refused_and_a_slot_widens_the_range(tmp_path):
    def board(*cuts):
        text = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 14, 4), pB=("GND", 14, 6))
        for x in (2, 14):
            text.track("GND", (x, 6), (x, 8)).via("GND", x, 8)
        return text.track("OUT", (2, 4), (14, 4)).pour("GND", box(-3, -1, 19, 12).difference(unary_union(cuts)))

    with pytest.raises(ValueError, match=r"the return plane has a gap under the return of U7.A near \(14, 5"):
        _extracted(board(box(10, 4.75, 19, 5.25)), tmp_path)
    slot = box(10, 4.75, 17, 5.25)
    whole, slotted = (_extracted(board(*cuts), tmp_path) for cuts in ((), (slot,)))
    assert slotted.inductance_h == whole.inductance_h and slotted.inductance.high > whole.inductance.high + 0.1
    points = [(2, 8, 0), (2, 8, ABOVE), (2, 6, ABOVE), (2, 4, ABOVE), (14, 4, ABOVE), (14, 6, ABOVE), (14, 8, ABOVE), (14, 8, 0)]
    loop = _closed(points, [0.3, 0.3, 0.8, 0.3, 0.8, 0.3, 0.3])
    meshed = reference.sheet_loop(loop, reference.Sheet((-3.25, 19.25), (-1.25, 12.25), 0.5),
                                  lambda x, y: 10 < x < 17 and 4.75 < y < 5.25)
    closed = slotted.closed_inductance_h[0][0]
    assert closed * 1.03 < meshed < closed + slotted.inductance_h[0][0] * (slotted.inductance.high - 1)


def test_missing_plane_lowers_the_least_capacitance(tmp_path):
    wide, narrow = (_extracted(_narrow_board(neck)[0], tmp_path) for neck in (9.0, 0.5))
    assert narrow.capacitance_f == wide.capacitance_f
    assert narrow.capacitance.low < 0.85 * wide.capacitance.low
