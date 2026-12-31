"""Every end of every declared range against the board's own copper on a raster, which knows nothing of tracks and networks."""

import math
import random
from dataclasses import dataclass, replace
from itertools import pairwise
from types import SimpleNamespace

import numpy as np
import parasitics_reference as reference
import pytest
from parasitics_boards import FOUR_LAYERS, BoardText
from parasitics_raster import Raster, contact, without_pitch
from shapely.geometry import LineString
from shapely.ops import unary_union

from tracecad.sim.parasitics.extraction import Extraction, extract_from
from tracecad.sim.parasitics.layout import Layout, Track
from tracecad.sim.parasitics.ranges import Limits
from tracecad.sim.parasitics.stack import Stackup
from tracecad.sim.parasitics.stretches import Room

LAYERS = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
COPPER, PITCH = 0.035, 0.2
OPENED = Limits(10e6, 99.0, 99.0, 99.0, 99.0, 99.0)

Point = tuple[float, float]


@dataclass(frozen=True)
class Drawn:
    """A net on the front, on a lattice of 0.2 mm: pads as x, y, width, height, and tracks as points with a width. Other copper
    comes as layer, start, end and width."""

    pads: tuple[tuple[float, float, float, float], ...]
    tracks: tuple[tuple[tuple[Point, ...], float], ...]
    others: tuple[tuple[int, Point, Point, float], ...] = ()
    gaps: tuple[float, float, float] = (0.3, 0.5, 0.3)
    plane: int = 2

    @property
    def stack(self) -> Stackup:
        """In air, where the raster gives the capacitance."""
        one, two, three = self.gaps
        depths = (0.0, one + COPPER, one + two + 2 * COPPER, one + two + three + 3 * COPPER)
        return replace(FOUR_LAYERS, layers={name: (depth, COPPER) for name, depth in zip(LAYERS, depths)}, permittivity=(1.0, 1.0, 1.0))

    def layout(self, folder) -> Layout:
        board = BoardText(thickness=sum(self.gaps) + 4 * COPPER).part("R9", p1=("NEXT", 60, 60))
        for index, (x, y, width, height) in enumerate(self.pads):
            # The return pad keeps away from the net.
            back = round(y + math.copysign(height / 2 + 1.6, y - 10.1), 6)
            board.part(f"U{index}", p1=("OUT", x, y), p2=("GND", x, back)).via("GND", x, back)
            board.items[-2] = board.items[-2].replace("(size 0.8 0.8)", f"(size {width} {height})", 1)
        for points, width in self.tracks:
            board.track("OUT", *points, width=width)
        for layer, start, end, width in self.others:
            board.track("NEXT", start, end, layer=LAYERS[layer], width=width)
        board.plane("GND", (-10, -10, 65, 65), layer=LAYERS[self.plane])
        return Layout(board.design, board.write(folder), self.stack)

    @property
    def pins(self) -> list[tuple[str, str]]:
        return [(f"U{index}", "1") for index in range(len(self.pads))]


BOARDS = {
    "short track between wide pads": Drawn(((10, 10, 4, 2.4), (14.8, 10, 4, 2.4)), ((((10, 10), (14.8, 10)), 0.4),)),
    "wide track that narrows": Drawn(((10, 10, 0.8, 0.8), (17.6, 10, 0.8, 0.8)), ((((10, 10), (12.8, 10)), 1.6), (((12.8, 10), (14.8, 10)), 0.4), (((14.8, 10), (17.6, 10)), 1.6))),
    "many turns": Drawn(((10, 10, 0.8, 0.8), (16, 13, 0.8, 0.8)), ((((10, 10), (11.6, 10), (11.6, 12), (13.2, 12), (13.2, 10), (14.8, 10), (14.8, 13), (16, 13)), 0.4),)),
    "tracks on each other": Drawn(((10, 10, 1.6, 1.2), (18, 10, 1.6, 1.2)), ((((10, 10), (18, 10)), 1.2), (((10, 10.2), (18, 10.2)), 0.4))),
    "three pads and a stub": Drawn(((10, 10, 1.6, 0.8), (17, 10, 2.4, 1.6), (13, 14, 0.8, 0.8)), ((((10, 10), (13, 10), (17, 10)), 0.4), (((13, 10), (13, 14)), 0.4), (((13, 10), (13, 7.6)), 1.2))),
    "far from the middle of the pads": Drawn(((10, 10, 1.2, 4), (12.4, 10, 1.2, 3.2)), ((((10.2, 11.4), (12.2, 11.4)), 0.4),)),
    "close pads high above the plane": Drawn(((10, 10, 1.2, 0.8), (12.4, 10, 2.4, 1.2)), ((((10, 10), (12.4, 10)), 0.4),), gaps=(0.5, 1.0, 0.3)),
    "track along the edge of a pad": Drawn(((10, 10, 1.2, 0.8), (17, 10, 1.2, 2.4), (22, 11.8, 2.4, 1.6)), ((((10, 10), (12.4, 10), (17, 10)), 0.4), (((12.4, 10), (12.4, 11.4), (22, 11.4)), 0.4))),
    "copper below and beside": Drawn(((10, 10, 1.2, 1.2), (18, 10, 1.6, 1.2)), ((((10, 10), (18, 10)), 0.4),), others=((1, (12, 10), (17, 10), 1.2), (0, (11.6, 11.2), (16.4, 11.2), 0.4))),
}


def _random_board(seed: int) -> Drawn:
    """Two or three pads, tracks of several widths that turn, branch or lie beside each other, and up to two pieces of other copper."""
    rng = random.Random(seed)

    def lattice(value: float) -> float:
        return round(round(value / 0.2) * 0.2, 6)

    sides, widths = (0.8, 0.8, 1.2, 1.6, 2.4), (0.4, 0.4, 0.8, 1.2)
    first = (10.0, 10.0, rng.choice(sides), rng.choice(sides))
    second = (lattice(10 + rng.uniform(3.2, 6)), lattice(10 + rng.choice((0.0, rng.uniform(-2, 2)))), rng.choice(sides), rng.choice(sides))
    turn = lattice((first[0] + first[2] / 2 + second[0] - second[2] / 2) / 2)
    points = [(10.0, 10.0), (turn, 10.0), *([(turn, second[1])] if second[1] != 10 else []), second[:2]]
    pads, tracks = [first, second], [(pair, rng.choice(widths)) for pair in pairwise(points)]
    if rng.random() < 0.5:
        third = (turn, lattice(10 + rng.uniform(3, 4.4)), rng.choice(sides), 0.8)
        pads.append(third)
        tracks.append((((turn, 10.0), third[:2]), rng.choice(widths)))
    others = tuple((1, (x, y), (lattice(x + rng.uniform(1, 5)), y), rng.choice((0.4, 0.8, 2.0)))
                   for x, y in ((lattice(rng.uniform(9, 14)), lattice(rng.uniform(8, 13))) for _ in range(rng.choice((0, 1, 2)))))
    return Drawn(tuple(pads), tuple(tracks), others, (rng.choice((0.1, 0.2, 0.3)), rng.choice((0.2, 0.5, 1.0)), 0.3))


def _upright(layout: Layout, listed: list, height: float) -> np.ndarray:
    """H of the return vias, from one height over the plane, with their images. They link nothing with the flat copper."""
    places = [layout.nearest_pad("GND", pad.pin[0], pad.center).center for pad in listed]
    radius = (0.3 + layout.stack.via_plating_mm) / 2

    def linked(one: Point, other: Point) -> float:
        return sum(reference.neumann(((*one, 0.0), (*one, height)), ((*other, low), (*other, low + height)), radius if one == other else 0.0)
                   for low in (0.0, -height))

    table = np.array([[linked(one, other) for other in places] for one in places])
    return table[1:, 1:] - table[1:, :1] - table[:1, 1:] + table[0, 0]


def _raster(layout: Layout, plane: str, pitch: float) -> Raster:
    return Raster(layout, "OUT", "F.Cu", plane, pitch)


def _reserves(layout: Layout, plane: str, result: Extraction, pins: list[tuple[str, str]]) -> dict[str, float]:
    """How far every end of every range lies beyond the raster, for the combination of currents that comes closest. Above 1 it holds."""
    stack, placed = layout.stack, layout.distinct_pads("OUT")
    listed, thickness = [placed[pin] for pin in pins], stack.layers[plane][1]
    touched = [contact(pad) for pad in listed]
    loop, tolerance = np.array(result.resistance_ohm), stack.relative_uncertainty
    back = loop - np.array(result.net_resistance_ohm)
    outline, sheet = _raster(layout, plane, PITCH).outline, stack.resistivity_ohm_m / (COPPER * 1e-3)
    ideal, touching = (reference.raster_loops(outline, areas, PITCH / 4) * sheet + back for areas in ([pad.shape for pad in listed], touched))

    def loops(settled: bool, lift: float) -> np.ndarray:
        """Direct current runs in the middle of the plane, fast current at its surface."""
        height = stack.layers[plane][0] - COPPER / 2
        flat = without_pitch(lambda pitch: _raster(layout, plane, pitch).inductance(touched, settled), PITCH)
        return flat * (1 + lift / height) + _upright(layout, listed, height + lift)

    grounded, alone = (without_pitch(lambda pitch, kind=kind: _raster(layout, plane, pitch).capacitance(kind), PITCH) for kind in (True, False))
    total, counted = sum(result.capacitance_f), np.array(result.inductance_h)
    return {
        "least resistance": reference.extreme_ratios(ideal, loop)[0] / (result.resistance.low / (1 - tolerance)),
        "most resistance": result.resistance.high / (1 + tolerance) / reference.extreme_ratios(touching, loop)[1],
        "least inductance": reference.extreme_ratios(loops(True, 0.0), counted)[0] / result.inductance.low,
        "most inductance": result.inductance.high / reference.extreme_ratios(loops(False, thickness / 2), counted)[1],
        "least capacitance": alone / (result.capacitance.low * total),
        "most capacitance": result.capacitance.high * total / grounded,
    }


@pytest.mark.parametrize("drawn", [*BOARDS.values(), *map(_random_board, range(1, 10))], ids=[*BOARDS, *map(str, range(1, 10))])
def test_every_end_of_every_range_holds_on_the_real_copper(tmp_path, drawn):
    layout = drawn.layout(tmp_path)
    result = extract_from(layout, "OUT", drawn.pins, return_net="GND", limits=OPENED)
    reserves = _reserves(layout, LAYERS[drawn.plane], result, drawn.pins)
    print({name: round(value, 3) for name, value in reserves.items()})
    for name, reserve in reserves.items():
        assert math.isfinite(reserve) and reserve > 1, (name, reserve)


def _end(angle: float, long: float) -> Point:
    return long * math.cos(math.radians(angle)), long * math.sin(math.radians(angle))


@pytest.mark.parametrize("angles, widths", [
    ((0, 165), (1.0, 1.0)), ((0, 135), (1.0, 1.0)), ((0, 90), (1.0, 1.0)), ((0, 60), (1.0, 1.0)), ((0, 30), (1.0, 1.0)), ((0, 90), (1.0, 2.4)),
    ((0, 180, 90), (1.0, 1.0, 1.0)), ((0, 90, 180), (1.0, 1.0, 1.0)), ((0, 90, 180, 270), (1.0, 1.0, 1.0, 1.0)), ((0, 180, 45), (1.0, 1.0, 1.0)),
    ((0, 180, 270), (0.6, 0.6, 2.4)), ((0, 180), (0.6, 2.4)), ((0, 324, 180), (2.4, 1.6, 1.6)),
])
def test_tracks_that_meet_keep_at_least_the_resistance_with_room_to_spread(angles, widths):
    """From the end of the first to the end of the second of several tracks that start in one place."""
    long = 5.0
    tracks = [Track((0.0, 0.0), _end(angle, long), "F.Cu", width) for angle, width in zip(angles, widths)]
    copper = unary_union([track.line.buffer(track.width / 2, quad_segs=16) for track in tracks])
    room = Room(SimpleNamespace(lands=lambda net: {}, joined=lambda net: {"F.Cu": copper}, tracks=lambda net: tracks), "OUT")
    least, counted = (sum(track.length / track.width * share(track) for track in tracks[:2]) for share in (room.least_resistance, lambda track: 1.0))
    # The areas between which current flows lie straight across the far ends.
    ends = [LineString([_end(angle, long), _end(angle, long + 2)]).buffer(width / 2 + 0.1, cap_style="flat") for angle, width in zip(angles[:2], widths)]
    true = reference.sheet_squares(copper, *ends, 0.04)
    assert 0.8 * true < least < true < 1.02 * counted


def _line(folder, long: float, width: float, height: float) -> np.ndarray:
    """L and C of a straight strip with small pads."""
    drawn = Drawn(((10, 10, 0.8, 0.4), (10 + long, 10, 0.8, 0.4)), ((((10, 10), (10 + long, 10)), width),), gaps=(height, 0.5, 0.3), plane=1)
    layout = drawn.layout(folder)
    touched = [contact(layout.distinct_pads("OUT")[pin]) for pin in drawn.pins]
    return np.array([without_pitch(lambda pitch: _raster(layout, "In1.Cu", pitch).inductance(touched, True)[0, 0], PITCH),
                     without_pitch(lambda pitch: _raster(layout, "In1.Cu", pitch).capacitance(False), PITCH)])


@pytest.mark.parametrize("width, height", [(0.4, 0.3), (0.8, 1.0), (1.6, 0.3)])
def test_the_raster_knows_a_long_straight_line(tmp_path, width, height):
    """Against boundary elements for the same strip: what two lines of different length differ by belongs to the line alone."""
    inductance, capacitance = (_line(tmp_path, 7.0, width, height) - _line(tmp_path, 4.0, width, height)) / 3e-3
    exact = reference.external_inductance(width, COPPER, height)
    # The bars lie in the middle of the copper, and fast current runs on its lower face.
    assert 1.0 <= inductance / exact < 1.05
    assert capacitance == pytest.approx(reference.MU0 * reference.EPS0 / exact, rel=0.03, abs=0)
