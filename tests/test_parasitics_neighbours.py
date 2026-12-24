"""Copper of other nets beside, under and over a route: the declared ranges against current that finds its own place."""

import math
import random
import time
from dataclasses import dataclass, replace

import numpy as np
import parasitics_reference as reference
import pytest
from parasitics_boards import FOUR_LAYERS, BoardText
from shapely.geometry import Point, box
from shapely.ops import unary_union

from tracecad.sim.parasitics.binding import interconnect
from tracecad.sim.parasitics.extraction import Extraction, extract
from tracecad.sim.parasitics.layout import Layout
from tracecad.sim.parasitics.lines import MU0, taken_beside
from tracecad.sim.parasitics.ranges import Limits
from tracecad.sim.parasitics.stack import Stackup

RHO, FASTEST, LONG, MIDDLE = 1.72e-8, 10e6, 150.0, 20.0
OPENED = Limits(FASTEST, 99.0, 99.0, 99.0, 99.0, 99.0)
LAYERS = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


@dataclass(frozen=True)
class Lane:
    """A straight track along the whole board."""

    layer: int
    y: float
    width: float


@dataclass(frozen=True)
class Case:
    """Parallel tracks over a plane: one or two branches of a feed, and copper of another net."""

    depths: tuple[float, ...]
    thickness: float
    plane: int
    own: tuple[Lane, ...]
    others: tuple[Lane, ...]

    @property
    def stack(self) -> Stackup:
        """In air, where capacitance and inductance are each other's inverse."""
        layers = {name: (depth, self.thickness) for name, depth in zip(LAYERS, self.depths)}
        return Stackup(layers, RHO, 20.0, 0.025, 0.1, permittivity=(1.0, 1.0, 1.0))

    def board(self) -> tuple[BoardText, list[tuple[str, str]]]:
        board, pads = BoardText(thickness=self.depths[-1] + self.thickness), [("J1", "1")]
        board.part("J1", p1=("OUT", 4, MIDDLE), p2=("GND", 1, MIDDLE)).via("GND", 1, MIDDLE).part("R9", p1=("NEXT", 80, 45))
        for number, lane in enumerate(self.own, 2):
            board.part(f"J{number}", p1=("OUT", 4 + LONG, lane.y), p2=("GND", 7 + LONG, lane.y)).via("GND", 7 + LONG, lane.y)
            pads.append((f"J{number}", "1"))
            if lane.y != MIDDLE:
                board.track("OUT", (4, MIDDLE), (4, lane.y))
            if lane.layer:
                board.via("OUT", 4, lane.y).via("OUT", 4 + LONG, lane.y)
            board.track("OUT", (4, lane.y), (4 + LONG, lane.y), layer=LAYERS[lane.layer], width=lane.width)
        for lane in self.others:
            start, end = 5.5 + lane.width / 2, 2.5 + LONG - lane.width / 2
            board.track("NEXT", (start, lane.y), (end, lane.y), layer=LAYERS[lane.layer], width=lane.width)
        clear = unary_union([Point(x, lane.y).buffer(0.5) for lane in self.own for x in (4, 4 + LONG)])
        holes = getattr(clear, "geoms", [clear]) if self.own[0].layer else ()
        return board.plane("GND", (-9, -5, 20 + LONG, 50), *holes, layer=LAYERS[self.plane]), pads

    def strips(self) -> list[reference.Strip]:
        heights = [abs(depth - self.depths[self.plane]) for depth in self.depths]
        return [reference.Strip(lane.y - lane.width / 2, lane.y + lane.width / 2, heights[lane.layer] - self.thickness / 2,
                                heights[lane.layer] + self.thickness / 2) for lane in (*self.own, *self.others)]


def _random_case(seed: int) -> Case:
    """Up to four neighbours on any layer of the plane's side, and one or two branches."""
    rng = random.Random(seed)
    thickness, core, gap = rng.choice([0.0175, 0.035]), rng.choice([0.2, 0.5, 1.065]), rng.choice([0.11, 0.19, 0.3])
    depths = (0.0, gap + thickness, gap + core + 2 * thickness, 2 * gap + core + 3 * thickness)
    plane, layer = rng.choice([(1, 3), (1, 0), (2, 0), (2, 0), (3, 0), (3, 1), (3, 2), (3, 0)])
    levels = [k for k in range(4) if (k - plane) * (layer - plane) > 0]
    own = [Lane(layer, MIDDLE, rng.choice([0.1, 0.2, 0.3, 1.0, 3.0]))]
    if rng.random() < 0.5:
        width = rng.choice([0.15, 0.3, 1.0])
        own.append(Lane(layer, MIDDLE + (own[0].width + width) / 2 + rng.choice([0.5, 1.0, 3.0]), width))
    others: list[Lane] = []
    for _ in range(100):
        lane = Lane(rng.choice(levels), MIDDLE + rng.choice([0.0, rng.uniform(-4, 5), rng.uniform(-1, 1.5)]), rng.choice([0.1, 0.2, 0.35, 1.0, 3.0]))
        if all(lane.layer != one.layer or abs(lane.y - one.y) - (lane.width + one.width) / 2 >= 0.1 for one in (*own, *others)):
            others.append(lane)
        if len(others) == 1 + seed % 4:
            break
    return Case(depths, thickness, plane, tuple(own), tuple(others))


GUARDED = Case((0.0, 0.115, 1.0, 1.565), 0.035, 2, (Lane(0, MIDDLE, 0.3),), (Lane(1, MIDDLE, 0.35),))
FORKED = replace(GUARDED, own=(Lane(0, MIDDLE, 0.3), Lane(0, MIDDLE + 1, 0.3)), others=(Lane(1, MIDDLE + 0.4, 0.35),))
# The guard begins exactly where the track ends.
FLUSH = Case((0.0, 0.145, 1.245, 1.39), 0.035, 2, (Lane(0, MIDDLE, 0.2),), (Lane(1, MIDDLE + 0.2, 0.2),))
# Two wide branches of one net, 0.15 mm apart: opposite currents gather where they face each other.
FACING = Case((0.0, 0.225, 0.87, 1.205), 0.035, 3, (Lane(0, MIDDLE, 1.0), Lane(0, MIDDLE + 1.15, 1.0)), (Lane(2, MIDDLE + 5, 0.1),))


def _extracted(case: Case, folder, limits: Limits = OPENED) -> Extraction:
    board, pads = case.board()
    return extract(board.design, board.write(folder), "OUT", pads, case.stack, return_net="GND", limits=limits)


@pytest.mark.parametrize("case", [GUARDED, FORKED, FLUSH, FACING, *map(_random_case, range(24))],
                         ids=["guarded", "forked", "flush", "facing", *map(str, range(24))])
def test_ranges_hold_for_every_combination_of_currents_beside_closed_copper(tmp_path, case):
    result, metres = _extracted(case, tmp_path), (LONG - 3) * 1e-3
    even, resistance, inductance = reference.closed_neighbours(case.strips(), len(case.own), RHO, FASTEST)
    extracted = np.array(result.inductance_h)
    least, _ = reference.extreme_ratios(extracted - (even - inductance) * metres, extracted)
    assert result.inductance.low <= least
    _, most = reference.extreme_ratios(resistance * metres, np.array(result.resistance_ohm))
    assert most <= result.fast_resistance
    # All branches move together against the plane and the other copper. The loops at their ends add to the extracted value only.
    charge = MU0 * reference.EPS0 * np.linalg.inv(inductance).sum() * metres
    assert charge <= result.capacitance.high * sum(result.capacitance_f)


@pytest.mark.parametrize("wire, level, expected", [
    (1.0, 0.8, math.log(1 / 0.2)), (0.8, 1.0, math.log(math.pi * 0.8 / math.sin(math.pi * 0.8))),
])
def test_copper_all_over_a_level_acts_as_a_second_plane(wire, level, expected):
    assert taken_beside(-60.0, wire, level) == pytest.approx(MU0 / (2 * math.pi) * expected, rel=1e-6, abs=0)


@pytest.mark.parametrize("beside, wire, level", [(0.2, 1.0, 0.9), (0.5, 1.0, 1.0), (0.4, 0.8, 1.0), (1.0, 1.0, 0.3), (0.1, 0.25, 0.25)])
def test_copper_from_some_distance_on_takes_what_the_exact_map_says(beside, wire, level):
    thin = 0.002
    wide = [reference.Strip(x, y, level - thin, level + thin) for x, y in ((beside, beside + 2), (beside + 2, beside + 30))]
    strips = [reference.Strip(-thin, thin, wire - thin, wire + thin), *wide]
    alone, near = (reference.closed_neighbours(some, 1, 1e-12, 1e9)[2][0, 0] for some in (strips[:1], strips))
    assert alone - near == pytest.approx(taken_beside(beside, wire, level), rel=0.04, abs=2e-10)


@pytest.mark.parametrize("level, y, width, length", [(0.75, 0.0, 0.9, 6.0), (0.9, 0.0, 0.3, 2.0), (0.75, 0.6, 0.3, 8.0)])
def test_a_short_closed_turn_takes_less_than_the_range_allows(tmp_path, level, y, width, length):
    """In space, over a meshed plane: every filament of the other copper closes through its own upright ends."""
    def filaments(start, end, y, level, width, count, share):
        fine = width / count
        radius = math.exp(-1.5) * (fine + 0.035)
        lines = [y + fine * (k + 0.5) - width / 2 for k in range(count)]
        return [[reference.Wire(a, b, 0.05 if a[2] != b[2] else radius, 0.0 if a[2] != b[2] else fine, share) for a, b in (
            ((start, v, 0), (start, v, level)), ((start, v, level), (end, v, level)), ((end, v, level), (end, v, 0)))] for v in lines]

    stack = replace(FOUR_LAYERS, layers={"F.Cu": (0.0, 0.035), "In1.Cu": (1 - level, 0.035), "In2.Cu": (1.0, 0.035), "B.Cu": (1.565, 0.035)})
    board = BoardText().part("J1", p1=("OUT", 0, 0), p2=("GND", 0, 2)).part("U7", pA=("OUT", 22, 0), pB=("GND", 22, 2)).part("R9", p1=("NEXT", 30, 9))
    board.via("GND", 0, 2).via("GND", 22, 2).track("OUT", (0, 0), (22, 0)).plane("GND", (-4, -6, 26, 6), layer="In2.Cu")
    board.track("NEXT", (11 - length / 2, y), (11 + length / 2, y), layer="In1.Cu", width=width)
    result = extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], stack, return_net="GND", limits=OPENED)
    route = [wire for line in filaments(0, 22, 0.0, 1.0, 0.3, 3, 1 / 3) for wire in line]
    turns = filaments(11 - length / 2, 11 + length / 2, y, level, width, round(width / 0.1), 1.0)
    coupled = reference.sheet_loops([route, *turns], reference.Sheet((-1.75, 23.75), (-4.25, 4.25), 0.5))
    taken = coupled[0, 1:] @ np.linalg.solve(coupled[1:, 1:], coupled[1:, 0])
    assert 0 < taken < (1 - result.inductance.low) * result.inductance_h[0][0]


@pytest.mark.parametrize("apart, turns", [(0.8, (180,)), (0.8, (90, 180, 270)), (2.0, (60, 120, 180, 240, 300))])
def test_ground_vias_around_a_via_of_the_route_are_part_of_the_range(tmp_path, apart, turns):
    """Closed upright turns share one loop: the exact loss of all of them together, from Neumann's integral with images."""
    def loop(vias):
        board = BoardText().part("J1", p1=("OUT", 4, 4), p2=("GND", 4, 14)).part("U7", pA=("OUT", 12, 4), pB=("GND", 12, 14)).via("GND", 4, 14).via("GND", 12, 14)
        board.via("OUT", 4, 4).via("OUT", 12, 4).track("OUT", (4, 4), (12, 4), layer="B.Cu").plane("GND", (-8, -8, 24, 20), (4, 4, 1.0), (12, 4, 1.0))
        for x, y in vias:
            board.via("GND", x, y)
        return extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], FOUR_LAYERS, return_net="GND", limits=OPENED)

    def coupled(one, other):
        height, radius = 1.565 - 0.5, (0.3 + 0.025) / 2
        offset = radius if one == other else 0.0
        first = ((*one, 0.0), (*one, height))
        return sum(reference.neumann(first, ((*other, low), (*other, low + height)), offset) for low in (0.0, -height))

    around = [(4 + apart * math.cos(math.radians(turn)), 4 + apart * math.sin(math.radians(turn))) for turn in turns]
    near, alone = loop(around), loop([])
    linked = np.array([coupled((4, 4), at) for at in around])
    taken = linked @ np.linalg.solve([[coupled(one, other) for other in around] for one in around], linked)
    assert near.inductance_h == alone.inductance_h
    assert (alone.inductance.low - near.inductance.low) * near.inductance_h[0][0] > 0.9 * taken > 0


def test_copper_that_could_take_too_much_is_refused_with_its_net_layer_and_length(tmp_path):
    with pytest.raises(ValueError, match=(r"loop to J2.1: copper beside the route could take \d\d% of its inductance, "
                                          r"most of all NEXT on In1.Cu within one height of it for 1\d\d\.\d mm")):
        _extracted(GUARDED, tmp_path, Limits())


def test_copper_that_could_take_all_inductance_between_two_pads_is_refused(tmp_path):
    """Opposite currents in two wide branches side by side have little inductance to lose."""
    close = replace(GUARDED, own=(Lane(0, MIDDLE, 1.0), Lane(0, MIDDLE + 1.15, 1.0)), others=(Lane(1, MIDDLE + 0.5, 3.0),))
    with pytest.raises(ValueError, match="could take all inductance between two of the pads; leave one of them out"):
        _extracted(close, tmp_path)


def test_a_ground_track_can_lose_all_its_inductance_to_more_ground_copper(tmp_path):
    """The network follows one way from a return pad to the plane. Other ground copper that touches it may carry the current."""
    def loop(length):
        board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 22, 4), pB=("GND", 22, 6))
        board.via("GND", 2, 6).track("GND", (22, 6), (22, 6 + length)).via("GND", 22, 6 + length).track("OUT", (2, 4), (22, 4))
        board.plane("GND", (-5, -5, 30, 20))
        return extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], FOUR_LAYERS, return_net="GND", limits=OPENED)

    short, long = loop(0.8), loop(6.0)
    # What six millimetres of ground track add to the loop may vanish again.
    assert long.inductance_h[0][0] * long.inductance.low < short.inductance_h[0][0] < 0.85 * long.inductance_h[0][0]
    with pytest.raises(ValueError, match="most of all GND on F.Cu within one height of it"):
        board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 4, 4), pB=("GND", 4, 6))
        board.via("GND", 2, 6).track("GND", (4, 6), (4, 12)).via("GND", 4, 12).track("OUT", (2, 4), (4, 4)).plane("GND", (-5, -5, 30, 20))
        extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], FOUR_LAYERS, return_net="GND")


def test_copper_nearby_widens_the_ranges_and_leaves_the_circuit_alone(tmp_path):
    near, alone = (interconnect(_extracted(case, tmp_path), "feed") for case in (GUARDED, replace(GUARDED, others=())))
    for part in ("branches", "couplings", "shunts"):
        assert near[part] == alone[part]
    ranges, before = near["provenance"], alone["provenance"]
    assert ranges["inductance"]["low"] < 0.7 * before["inductance"]["low"]
    assert ranges["capacitance"]["high"] > 1.5 * before["capacitance"]["high"]
    assert ranges["fast_resistance"] > 1.2 * before["fast_resistance"]
    assert ranges["resistance"] == before["resistance"] and ranges["inductance"]["high"] == before["inductance"]["high"]


def _plates(board: BoardText, path, stack: Stackup, net: str, plane: str) -> float:
    """The field between overlapping copper alone, in F: a strict lower bound of the capacitance with all other copper grounded.

    Areas come from the board's own polygons, for the first other copper above and below every spot.
    """
    layout, names = Layout(board.design, path, stack), stack.names
    copper = {name: unary_union([shape.area for shape in (*layout.copper, *layout.fills) if shape.layer == name and shape.net != net]) for name in names}
    total = 0.0
    for level, name in enumerate(names):
        own = unary_union([shape.area for shape in layout.copper if (shape.layer, shape.net) == (name, net)])
        for others in (range(level - 1, -1, -1), range(level + 1, len(names))):
            left = own
            for other in others:
                (upper, thick), (lower, _) = (stack.layers[names[k]] for k in sorted((level, other)))
                met = left.intersection(copper[names[other]])
                # The lowest permittivity on the way gives the least field.
                total += min(stack.permittivity) * reference.EPS0 * met.area * 1e-3 / (lower - upper - thick)
                left = left.difference(copper[names[other]])
    return total


def _overlapped(kind: str) -> tuple[BoardText, Stackup]:
    """A feed with a wide stub, pad or plated pad that grounded copper covers in part."""
    stack = replace(FOUR_LAYERS, layers={"F.Cu": (0.0, 0.035), "In1.Cu": (0.1, 0.035), "In2.Cu": (1.0, 0.035), "B.Cu": (1.565, 0.035)})
    board = BoardText().part("J1", p1=("OUT", 4, 4), p2=("GND", 4, 2)).part("U7", pA=("OUT", 12, 4), pB=("GND", 12, 2)).via("GND", 4, 2).via("GND", 12, 2)
    board.track("OUT", (4, 4), (8, 4), (12, 4)).track("OUT", (8, 4), (8, 10)).plane("GND", (-6, -6, 26, 30), layer="In2.Cu")
    board.part("D1", p1=("OUT", 8, 10)).part("R9", p1=("NEXT", 20, 20))
    if kind == "free end":
        board.items[-2] = board.items[-2].replace("(size 0.8 0.8)", "(size 4 4)")
        board.track("OUT", (8, 10), (8, 13.5), width=4.0).track("GND", (4, 14), (12, 14), layer="In1.Cu", width=3.0)
    elif kind == "inside the pad":
        board.items[-2] = board.items[-2].replace("(size 0.8 0.8)", "(size 4 4)")
        board.track("NEXT", (4, 9.2), (12, 9.2), layer="In1.Cu", width=1.5)
    elif kind == "many narrow ones":
        board.items[-2] = board.items[-2].replace("(size 0.8 0.8)", "(size 5 3)")
        for index in range(9):
            board.track("NEXT", (5.7 + 0.55 * index, 6), (5.7 + 0.55 * index, 14), layer="In1.Cu", width=0.15)
    elif kind == "zone under a stub":
        board.track("OUT", (8, 10), (20, 10), width=1.0).track("NEXT", (20, 14), (20, 20), layer="In1.Cu").pour("NEXT", box(14, 8, 19, 16), "In1.Cu")
    elif kind == "both faces":
        board.via("OUT", 8, 12, "F.Cu", "In1.Cu").track("OUT", (8, 10), (8, 12)).track("OUT", (8, 12), (16, 12), layer="In1.Cu", width=1.0)
        board.track("NEXT", (10, 12), (18, 12), width=0.5)
    return board, stack


@pytest.mark.parametrize("kind", ["free end", "inside the pad", "many narrow ones", "zone under a stub", "both faces"])
def test_capacitance_covers_the_field_between_overlapping_copper(tmp_path, kind):
    board, stack = _overlapped(kind)
    path = board.write(tmp_path)
    result = extract(board.design, path, "OUT", [("J1", "1"), ("U7", "A")], stack, return_net="GND", limits=OPENED)
    plates = _plates(board, path, stack, "OUT", "In2.Cu")
    assert sum(result.capacitance_f) < plates < result.capacitance.high * sum(result.capacitance_f)


def test_narrow_copper_under_a_wide_pad_holds_more_than_its_plates(tmp_path):
    """In air, across many equal grounded tracks: current filaments give the capacitance as the inverse of the inductance."""
    stack = replace(GUARDED.stack, layers={"F.Cu": (0.0, 0.035), "In1.Cu": (0.2, 0.035), "In2.Cu": (1.0, 0.035), "B.Cu": (1.565, 0.035)})
    board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 7)).part("U7", pA=("OUT", 42, 4), pB=("GND", 42, 7)).part("R9", p1=("NEXT", 50, 20))
    board.via("GND", 2, 7).via("GND", 42, 7).track("OUT", (2, 4), (42, 4), width=4.0).plane("GND", (-6, -6, 60, 30), layer="In2.Cu")
    lanes = [2.6 + 0.7 * index for index in range(5)]
    for y in lanes:
        board.track("NEXT", (0, y), (44, y), layer="In1.Cu", width=0.15)
    result = extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], stack, return_net="GND", limits=OPENED)
    strips = [reference.Strip(2, 6, 0.9825, 1.0175), *(reference.Strip(y - 0.075, y + 0.075, 0.7825, 0.8175) for y in lanes)]
    _, _, inductance = reference.closed_neighbours(strips, 1, RHO, 1e9)
    exact = MU0 * reference.EPS0 / inductance[0, 0] * 40e-3
    plates = reference.EPS0 * (0.15 * 5 / 0.165 + (4 - 0.75) / 0.965) * 40e-3
    assert 1.2 * plates < exact < result.capacitance.high * sum(result.capacitance_f) < 2.2 * exact


def _between_pads(size: float, gap: float, width: float, inside: float, height: float | None, aside: float) -> tuple[BoardText, Stackup]:
    """Two square pads and a track that ends some way inside them, over a plane or beside the same copper as its return."""
    depth = height or 1.0
    stack = replace(FOUR_LAYERS, layers={"F.Cu": (0.0, 0.035), "In1.Cu": (depth, 0.035), "In2.Cu": (depth + 0.3, 0.035), "B.Cu": (depth + 0.6, 0.035)})
    left, right, back = 6.0, 6.0 + size + gap, 4.0 + 1.5 * size
    board = BoardText(thickness=depth + 0.635)
    for ref, names, x in (("J1", "12", left), ("U7", "AB", right)):
        pads = {names[0]: ("OUT", x, 4.0), names[1]: ("GND", x, back)}
        board.part(ref, **{f"p{name}": place for name, place in pads.items()})
        board.items[-1] = board.items[-1].replace("(size 0.8 0.8)", f"(size {size} {size})")
    for net, y in (("OUT", 4.0), *([] if height else [("GND", back)])):
        board.track(net, (left + size / 2 - inside, y - aside), (right - size / 2 + inside, y - aside), width=width)
    if height:
        board.via("GND", left, back).via("GND", right, back).plane("GND", (-20, -20, 60, 60))
    return board, stack


@pytest.mark.parametrize("size, gap, width, height, aside", [
    (4.0, 1.0, 0.4, 1.0, 0.0), (2.0, 1.0, 0.4, 0.25, 0.0), (1.2, 0.4, 0.4, 0.25, 0.0), (4.0, 1.0, 0.4, 1.0, 1.6), (4.0, 6.0, 0.4, 0.5, 1.6),
    (4.0, 1.2, 0.4, None, 0.0), (2.0, 3.2, 0.4, None, 0.0),
])
def test_current_that_spreads_over_wide_pads_stays_within_the_inductance_range(tmp_path, size, gap, width, height, aside):
    """However far the track is drawn into the pads: they are the same copper."""
    spread, straight = reference.pads_and_track(size, gap, width, 0.75 * size, 0.035, 0.2, height=height, apart=None if height else 1.5 * size, aside=aside)
    lost = (straight - spread) * (1 if height else 2)
    lows = []
    for inside in (0.1, size / 2):
        board, stack = _between_pads(size, gap, width, inside, height, aside)
        result = extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], stack, return_net="GND", limits=OPENED)
        lows.append(result.inductance.low)
        assert 0.15 * result.inductance_h[0][0] < lost < (1 - lows[-1]) * result.inductance_h[0][0]
    # Far from the middle, the two drawings lead through the pads on different straight lines.
    assert lows[0] == pytest.approx(lows[1], abs=0.05 if aside else 1e-9)


@pytest.mark.parametrize("apart, width", [(0.6, 0.3), (1.5, 0.3), (3.0, 0.3), (2.0, 1.0)])
def test_two_tracks_between_the_same_two_pads_keep_their_places(tmp_path, apart, width):
    """Against current filaments of both. In the pads, their inductance lies between none and that of the tracks."""
    long, size = 100.0, 4.0
    board = BoardText().part("J1", p1=("OUT", 4, 4), p2=("GND", 4, 12)).part("U7", pA=("OUT", 4 + size + long, 4), pB=("GND", 4 + size + long, 12))
    board.items[:] = [item.replace(f"(at {x} 4.0) (size 0.8 0.8)", f"(at {x} 4.0) (size {size} {size})").replace(f"(at {x} 4) (size 0.8 0.8)", f"(at {x} 4) (size {size} {size})")
                      for item in board.items for x in [4 if "J1" in item else 4 + size + long]]
    board.via("GND", 4, 12).via("GND", 4 + size + long, 12).plane("GND", (-20, -20, 130, 50), layer="In1.Cu")
    for y in (4 - apart / 2, 4 + apart / 2):
        board.track("OUT", (4, y), (4 + size + long, y), width=width)
    result = extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], FOUR_LAYERS, return_net="GND", limits=OPENED)
    strips = [reference.Strip(y - width / 2, y + width / 2, 0.4825, 0.5175) for y in (0.0, apart)]
    even, _, gathered = reference.closed_neighbours(strips, 2, RHO, 1e9)
    alone, both = (form.sum() / 4 for form in (even, gathered))
    counted = result.inductance_h[0][0]
    assert counted * result.inductance.low < both * long * 1e-3 and both * (long + size) * 1e-3 < counted * result.inductance.high
    assert counted == pytest.approx(alone * (long + size) * 1e-3, rel=0.05, abs=0)
    assert result.net_resistance_ohm[0][0] == pytest.approx(1.72e-8 * (long + size) / (2 * width * 0.035) * 1e3, rel=1e-3)


def test_copper_under_the_end_of_a_stub_changes_the_capacitance_alone(tmp_path):
    """No current flows there, so neither inductance nor loss may count it, nor may they spread it over the whole stub."""
    ranges = []
    for covered in (True, False):
        board, stack = _overlapped("free end")
        if not covered:
            board.items.remove(next(item for item in board.items if "In1.Cu" in item and "segment" in item))
        ranges.append(extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], stack, return_net="GND", limits=OPENED))
    near, alone = ranges
    assert (near.inductance, near.fast_resistance, near.resistance) == (alone.inductance, alone.fast_resistance, alone.resistance)
    assert near.capacitance.high > 1.5 * alone.capacitance.high


def test_a_long_opening_beside_a_track_stays_quick_to_calculate(tmp_path):
    """A stub that touches the route for 12 mm. Its opening is 40 times as long as the track is wide."""
    stack = replace(FOUR_LAYERS, layers={"F.Cu": (0.0, 0.035), "In1.Cu": (0.1, 0.035), "In2.Cu": (1.0, 0.035), "B.Cu": (1.565, 0.035)})
    board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 14)).part("U7", pA=("OUT", 32, 4), pB=("GND", 32, 14)).via("GND", 2, 14).via("GND", 32, 14)
    board.track("OUT", (2, 4), (10, 4), (32, 4)).track("OUT", (10, 4), (10, 4.3), (22, 4.3)).plane("GND", (-6, -6, 45, 24))
    began = time.process_time()
    result = extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], stack, return_net="GND", limits=OPENED)
    # Without a limit to the width, this took 33 s.
    assert time.process_time() - began < 10
    # A raster of this copper gives 0.781 of the counted resistance.
    assert 0.76 < result.resistance.low / (1 - FOUR_LAYERS.relative_uncertainty) < 0.781


def test_shorter_ways_and_closed_copper_add_up(tmp_path):
    """Closed copper lies only where the shorter way through touching copper runs too. Multiplied shares would allow too little."""
    def low(touching, closed):
        stack = replace(FOUR_LAYERS, layers={"F.Cu": (0.0, 0.035), "In1.Cu": (0.115, 0.035), "In2.Cu": (1.0, 0.035), "B.Cu": (1.565, 0.035)})
        board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 14)).part("U7", pA=("OUT", 32, 4), pB=("GND", 32, 14)).via("GND", 2, 14).via("GND", 32, 14)
        # A stub across the open side of a detour ends in the copper of its other side, or shortly before.
        board.track("OUT", (2, 4), (14, 4), (14, 7), (20, 7), (20, 4), (32, 4)).track("OUT", (14, 4), (19.8 if touching else 19.5, 4))
        board.part("R9", p1=("NEXT", 40, 20)).plane("GND", (-6, -6, 45, 24), layer="In2.Cu")
        if closed:
            board.track("NEXT", (4, 4), (12, 4), layer="In1.Cu", width=0.4).track("NEXT", (22, 4), (30, 4), layer="In1.Cu", width=0.4)
        result = extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], stack, return_net="GND", limits=OPENED)
        return result.inductance.low / 0.97

    alone, shorter, taken, both = (low(*kind) for kind in ((False, False), (True, False), (False, True), (True, True)))
    assert shorter < alone - 0.1 and taken < alone - 0.1
    assert both == pytest.approx(shorter + taken - alone, abs=0.01) and both < shorter * taken / alone - 0.02


@pytest.mark.parametrize("plane", ["F.Cu", "In1.Cu", "B.Cu"])
def test_plated_pads_count_on_both_outer_layers(tmp_path, plane):
    """Their rings see a hole in the plane, so the range reaches from nothing to rings over an unbroken one."""
    route = "B.Cu" if plane == "F.Cu" else "F.Cu"
    board = BoardText().plane("GND", (-6, -6, 26, 16), *((x, y, 2.4) for x in (4, 16) for y in (4,)), layer=plane)
    for ref, names, x in (("J1", "12", 4), ("U7", "AB", 16)):
        pads = "".join(f'(pad "{name}" thru_hole circle (at {x} {y}) (size 1.8 1.8) (drill 1) (layers "*.Cu" "*.Mask") (net "{net}"))'
                       for name, net, y in zip(names, ("OUT", "GND"), (4, 7.5)))
        board.components.append({"ref": ref, "pins": dict(zip(names, ("OUT", "GND")))})
        board.raw(f'(footprint "Test:{ref}" (layer "F.Cu") (at 0 0) (property "Reference" "{ref}") {pads})')
    board.track("OUT", (4, 4), (16, 4), layer=route)
    result = extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], FOUR_LAYERS, return_net="GND", limits=OPENED)
    side, depth = 1.8 * math.sqrt(math.pi) / 2, dict(zip(LAYERS, (0.0, 0.5, 1.0, 1.565)))
    rings = 2 * sum(reference.plate_capacitance(side, side, abs(depth[plane] - depth[layer]) - 0.035, 4.4) for layer in {"F.Cu", "B.Cu"} - {plane})
    total = sum(result.capacitance_f)
    assert rings / 2 * 0.9 < total and rings < result.capacitance.high * total
    assert result.capacitance.low * total < total - rings / 2 * 0.9


@pytest.mark.parametrize("ends, counts", [(("In2.Cu", "B.Cu"), False), (("F.Cu", "In1.Cu"), True), (("F.Cu", "B.Cu"), True)])
def test_vias_count_only_with_their_part_on_the_side_of_the_route(tmp_path, ends, counts):
    def low(*holes):
        board = BoardText().part("J1", p1=("OUT", 4, 4), p2=("GND", 4, 14)).part("U7", pA=("OUT", 12, 4), pB=("GND", 12, 14))
        board.via("GND", 4, 14, "F.Cu", "In2.Cu").via("GND", 12, 14, "F.Cu", "In2.Cu").track("OUT", (4, 4), (6, 4)).track("OUT", (10, 4), (12, 4))
        board.via("OUT", 6, 4, "F.Cu", "In1.Cu").via("OUT", 10, 4, "F.Cu", "In1.Cu").track("OUT", (6, 4), (10, 4), layer="In1.Cu")
        for x, y in holes:
            board.via("GND", x, y, *ends)
        board.plane("GND", (-8, -8, 24, 20), layer="In2.Cu")
        return extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], FOUR_LAYERS, return_net="GND", limits=OPENED).inductance.low

    near, alone = low((6, 4.8), (10, 4.8)), low()
    assert near < alone - 1e-4 if counts else near == alone


def test_a_refusal_that_vias_decide_names_their_net_and_places(tmp_path):
    board = BoardText().part("J1", p1=("OUT", 4, 4), p2=("GND", 4, 14)).part("U7", pA=("OUT", 5.6, 4), pB=("GND", 5.6, 14)).via("GND", 4, 14).via("GND", 5.6, 14)
    board.via("OUT", 4, 4).via("OUT", 5.6, 4).track("OUT", (4, 4), (5.6, 4), layer="B.Cu").plane("GND", (-8, -8, 24, 20), (4, 4, 1.0), (5.6, 4, 1.0))
    for x, y in ((4, 4.8), (4, 3.2), (3.2, 4), (5.6, 4.8), (5.6, 3.2), (6.4, 4)):
        board.via("GND", x, y)
    with pytest.raises(ValueError, match=(r"could take \d\d% of its inductance, most of all plated holes beside its vias: "
                                          r"GND at \([\d.]+, [\d.]+\), GND at \([\d.]+, [\d.]+\), GND at \([\d.]+, [\d.]+\) and 3 more")):
        extract(board.design, board.write(tmp_path), "OUT", [("J1", "1"), ("U7", "A")], FOUR_LAYERS, return_net="GND", limits=Limits(neighbour_share=0.05))


def test_copper_under_a_part_of_a_track_takes_that_part_and_no_more(tmp_path):
    """Every stretch of a track has its own surroundings, over the length for which its inductance counts."""
    long, half = (replace(GUARDED, others=()), GUARDED)
    whole, alone = (_extracted(case, tmp_path) for case in (half, long))
    board, pads = replace(GUARDED, others=()).board()
    middle = 4 + LONG / 2
    board.track("NEXT", (5.5 + 0.175, MIDDLE), (middle, MIDDLE), layer="In1.Cu", width=0.35)
    partly = extract(board.design, board.write(tmp_path), "OUT", pads, GUARDED.stack, return_net="GND", limits=OPENED)
    share = (alone.inductance.low - partly.inductance.low) / (alone.inductance.low - whole.inductance.low)
    assert share == pytest.approx((middle + 0.175 - 5.5) / (LONG - 3), abs=0.01)
    losses = [result.fast_resistance for result in (alone, partly, whole)]
    assert (losses[1] - losses[0]) / (losses[2] - losses[0]) == pytest.approx(share, abs=0.02)


def test_copper_under_a_stub_raises_the_capacitance_only(tmp_path):
    """A stub carries no current between the pads, but its charge counts."""
    stack = replace(GUARDED.stack, layers={name: (depth, 0.035) for name, depth in zip(LAYERS, GUARDED.depths)})
    board = BoardText().part("J1", p1=("OUT", 2, 4), p2=("GND", 2, 6)).part("U7", pA=("OUT", 14, 4), pB=("GND", 14, 6)).part("R9", p1=("NEXT", 30, 30))
    board.track("OUT", (2, 4), (14, 4)).track("OUT", (8, 4), (8, 40)).via("GND", 2, 6).via("GND", 14, 6).plane("GND", (-9, -9, 40, 50), layer="In2.Cu")
    pads = [("J1", "1"), ("U7", "A")]
    alone = extract(board.design, board.write(tmp_path), "OUT", pads, stack, return_net="GND", limits=OPENED)
    board.track("NEXT", (8, 9), (8, 40), layer="In1.Cu", width=3.0)
    near = extract(board.design, board.write(tmp_path), "OUT", pads, stack, return_net="GND", limits=OPENED)
    assert near.inductance == alone.inductance and near.capacitance_f == alone.capacitance_f
    strips = [reference.Strip(-0.15, 0.15, 0.9825, 1.0175), reference.Strip(-1.5, 1.5, 0.8675, 0.9025)]
    _, _, before = reference.closed_neighbours(strips[:1], 1, RHO, 1e9)
    _, _, after = reference.closed_neighbours(strips, 1, RHO, 1e9)
    added = MU0 * reference.EPS0 * (1 / after[0, 0] - 1 / before[0, 0]) * 31e-3
    assert sum(near.capacitance_f) + added < near.capacitance.high * sum(near.capacitance_f)
