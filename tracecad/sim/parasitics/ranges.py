"""How far extracted loop values can be trusted, and when the board does not fit the model at all."""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from functools import cached_property
from itertools import combinations, repeat

from shapely.geometry import LineString
from shapely.ops import unary_union

from .around import Around
from .charge import cross_section, shared_field, to_copper, to_plane
from .crowding import crowding, tube_radius
from .layout import Layout, Pad, Shape, Track
from .linear import least_ratio, plus
from .lines import MU0, CrossSection, plane_loss
from .loops import Conductors, Matrix, loop_ratios
from .neighbours import Neighbours
from .network import Barrel, Edge, Node
from .pairs import lost_together, placed
from .plates import Plates
from .returns import (
    End,
    Plane,
    ReturnPath,
    refuse_other_planes,
)
from .sheet import sheet_resistance
from .stretches import Room, covered_twice
from .voids import Beside, Line, Route, Voids

# Agreement with the independent solvers in tests/parasitics_reference.py, rounded up.
INDUCTANCE_MARGIN = 0.03
CAPACITANCE_MARGIN = 0.10
MASK_MARGIN = 0.20
# Empirical, for the mesh of the plane alone, from two contacts of 0.05 to 2 mm radius, 0.05 to 30 mm apart, necks of 0.15 to
# 1 mm width, slits, and rows and fields of holes, each at several angles. The resistance came out at most 9 % low, and the
# one that must not be too high never was.
SHEET_MARGIN = 0.12
SHEET_EXCESS = 0.05
# Added share of inductance up to which the loss of the return current was found to cover free currents in cross-section.
KNOWN_LOSS_SHARE = 1.5

_LEAST_SHARE = 1e-6  # Of a track's resistance, so that currents can still divide.
_LIGHT_MM_S = 299_792_458e3
_WAVELENGTH_SHARE = 1 / 20


@dataclass(frozen=True)
class Limits:
    """Bounds beyond which the extractor refuses instead of approximating.

    `highest_hz` is the highest frequency the results must cover. The shares limit what plane holes and edges could
    add to an inductance, what copper beside the route could take from it if every piece were a shorted turn, how
    differently parallel paths may divide current at direct current and at high frequency, how much inductance current
    may shed by gathering within the tracks of a routed loop, and by how much touching copper may shorten a path.
    With any of them above its default, the resistance at high frequency is an estimate and no upper value.
    """

    highest_hz: float = 10e6
    void_share: float = 0.25
    neighbour_share: float = 0.35
    parallel_share: float = 0.10
    crowding_share: float = 0.50
    contact_share: float = 0.25

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) not in (int, float) or not 0 <= value < math.inf:
                raise ValueError(f"the limit {field.name} must be a finite number that is not negative")

    @property
    def opened(self) -> dict[str, float]:
        """Limits above their default."""
        return {field.name: getattr(self, field.name) for field in fields(self) if getattr(self, field.name) > field.default}


@dataclass(frozen=True)
class Bounds:
    """Lowest and highest expected value as ratios of the extracted one, over all terminals."""

    low: float
    high: float


class _Loops:
    """What both kinds of return share."""

    plane: Plane | None = None
    lowest_hz = 0.0
    void_share = 0.0  # What the plane's holes and edges could add to an inductance.

    def __init__(self, layout: Layout, nets: tuple[str, str], conductors: Conductors, shortest: Conductors, limits: Limits):
        self.stack, self.conductors, self.limits = layout.stack, conductors, limits
        self._refuse_long_loops()
        self._parallel = self._parallel_share()
        self._shorter = self._shorter_share(shortest)
        self._shortest = shortest
        self._rooms = [layout.once(Room, net) for net in nets]

    def _refuse_above(self, limit: float, shares: list[float], reason: str) -> float:
        """The largest share of all loops, unless it exceeds the limit. The reason has a place for the share."""
        worst = max(range(len(shares)), key=shares.__getitem__)
        if shares[worst] > limit:
            raise ValueError(f"loop to {self.conductors.terminals[worst]}: {reason.format(f'{shares[worst]:.0%}')}")
        return shares[worst]

    def _parallel_share(self) -> float:
        copper, direct, fast = self.conductors, self.conductors.direct, self.conductors.fast
        inductive = loop_ratios(copper.inductance(direct), copper.inductance(fast))
        resistive = loop_ratios(copper.combined(copper.resistances, fast), copper.combined(copper.resistances, direct))
        return self._refuse_above(self.limits.parallel_share, [max(pair) - 1 for pair in zip(inductive, resistive)],
                                  "parallel copper paths divide direct and fast current differently, by {}")

    def _shorter_share(self, shortest: Conductors) -> float:
        """How much lower a loop could be if copper that merely touches conducted perfectly."""
        longest = self.conductors
        ratios = zip(loop_ratios(shortest.inductance(shortest.fast), longest.inductance(longest.fast)),
                     loop_ratios(shortest.combined(shortest.resistances, shortest.direct),
                                 longest.combined(longest.resistances, longest.direct)))
        return self._refuse_above(self.limits.contact_share, [max(0.0, 1 - min(pair)) for pair in ratios],
                                  "copper that touches away from track ends could shorten it by {}")

    def _refuse_long_loops(self) -> None:
        outward = self.conductors.pieces[:self.conductors.outward]
        longest = max(sum(abs(current) * part.length for current, part in zip(currents, outward))
                      for currents in self.conductors.direct)
        shortest_wave = _LIGHT_MM_S / math.sqrt(max(self.stack.permittivity)) / self.limits.highest_hz
        if longest > shortest_wave * _WAVELENGTH_SHARE:
            raise ValueError(f"a {longest:.0f} mm route is not short against the wavelength at "
                             f"{self.limits.highest_hz / 1e6:g} MHz")

    def direct_resistance(self) -> Matrix:
        """Loop resistance at direct current."""
        return self.conductors.combined(self.conductors.resistances, self.conductors.direct)

    def fast_resistance(self) -> Matrix:
        """Loop resistance at the highest frequency, each loop with the distribution of current that loses most."""
        first, *others = self._fast_losses()
        return [[max([value, *(other[k][k] for other in others)]) if j == k else value for j, value in enumerate(row)]
                for k, row in enumerate(first)]

    def _fast_losses(self) -> list[Matrix]:
        """Loss at the highest frequency for every distribution of current that is possible."""
        copper = self.conductors
        return [copper.combined([self._fast_resistance(index, edge) for index, edge in enumerate(copper.edges)], copper.fast)]

    def resistance_bounds(self) -> Bounds:
        """At direct current, for every combination of currents, with the declared copper tolerance."""
        tolerance, direct = self.stack.relative_uncertainty, self.direct_resistance()
        touching, least, most = self._direct_extremes()
        low = min(least_ratio(touching, direct), (1 - self._shorter) * least_ratio(least, direct))
        return Bounds(low * (1 - tolerance), (1 + tolerance) / least_ratio(direct, most))

    def fast_ratio(self) -> float:
        """Highest expected loss at the highest frequency against direct current, for every combination of currents."""
        direct = self.direct_resistance()
        around = self._loss_around()
        return max(1 / least_ratio(direct, plus(loss, around) if around else loss) for loss in self._fast_losses()) * (
            1 + self.stack.relative_uncertainty)

    def _loss_around(self) -> Matrix | None:
        """Loss at the highest frequency that neighbouring copper could add."""
        return None

    def _direct_extremes(self) -> tuple[Matrix, Matrix, Matrix]:
        """Loop resistance if all copper that touches conducts perfectly, and the least and the most if it does not conduct."""
        copper = self.conductors
        most, currents = self._apart
        return self._ideal_contacts(), copper.combined(copper.resistances, copper.direct), copper.combined(most, currents)

    @cached_property
    def _apart(self) -> tuple[list[float], Matrix]:
        """Resistances and direct currents if copper under several parallel tracks conducts for one of them only."""
        copper = self.conductors
        parallel = [(index, track) for index, track in copper.tracks if any(cycle[index] for cycle in copper.cycles)]
        values = copper.resistances
        for (index, _), factor in zip(parallel, covered_twice([track for _, track in parallel])):
            values[index] *= factor
        return values, copper.divided(values)

    def _ideal_contacts(self) -> Matrix:
        """Loop resistance if pads and rings are ideal, and current uses all copper beside the tracks."""
        copper, values = self._shortest, []
        for index, edge in enumerate(copper.edges):
            room = self._rooms[index >= copper.outward]
            share = room.least_resistance(edge.piece) if isinstance(edge.piece, Track) else 1.0
            values.append(edge.resistance * max(share, _LEAST_SHARE))
        return copper.combined(values, copper.divided(values))

    def _fast_resistance(self, index: int, edge: Edge) -> float:
        if isinstance(edge.piece, Track):
            return self._fast_track(index, edge.resistance, edge.piece)
        return math.hypot(edge.resistance, self._skin_loss(edge.piece))

    def _skin_loss(self, piece: Barrel) -> float:
        """Loss of a plated wall in the skin of its outer face."""
        length = self.stack.middle(piece.lower) - self.stack.middle(piece.upper)
        return self._surface_ohm * length / (2 * math.pi * (piece.drill / 2 + self.stack.via_plating_mm))

    @property
    def _surface_ohm(self) -> float:
        return math.sqrt(math.pi * self.limits.highest_hz * MU0 * self.stack.resistivity_ohm_m)

    def _inductance_bounds(self, least: list[Matrix], more: Matrix | None = None) -> Bounds:
        """For every combination of currents, from what the loops keep in any case to what the surroundings add."""
        own = self.conductors.inductance(self.conductors.fast)
        kept = min(least_ratio(matrix, own) for matrix in least)
        if not kept:
            raise ValueError("copper beside the route could take all inductance between two of the pads; leave one of them out")
        _, slow = self._apart
        most = self.conductors.inductance(slow)
        return Bounds(kept * (1 - INDUCTANCE_MARGIN), (1 + INDUCTANCE_MARGIN) / least_ratio(own, plus(most, more) if more else most))

    def _fast_track(self, index: int, direct_ohm: float, track: Track) -> float:
        raise NotImplementedError

    def assumptions(self) -> list[str]:
        if not self._shorter:
            return []
        return [f"Copper that touches away from track ends could shorten the loops by up to {self._shorter:.1%}."]


class PlaneLoops(_Loops):
    """Loops over one filled plane."""

    def __init__(self, layout: Layout, net: str, fills: list[Shape], conductors: Conductors, shortest: Conductors,
                 back: ReturnPath, ends: list[End], limits: Limits):
        super().__init__(layout, (net, back.plane.net), conductors, shortest, limits)
        self.plane = back.plane
        depths = {layer: self.stack.middle(layer) for layer in self.stack.layers}
        self.heights: Mapping[str, float] = {layer: self.plane.depth - depth for layer, depth in depths.items()
                                             if layer != self.plane.layer}
        for _, track, _ in conductors.parts:
            refuse_other_planes(track, self.plane, fills, depths, abs(self.heights[track.layer]))
        thickness = self.stack.layers[self.plane.layer][1]
        self._sheet_ohm = self.stack.resistivity_ohm_m / (thickness * 1e-3)
        self.lowest_hz = self._forming_frequency()
        drops = [*(via.at for via in layout.vias(net)),
                 *(pad.center for pad in layout.distinct_pads(net).values() if pad.drill)]
        voids = Voids(self.plane, drops, thickness)
        for (terminal, _), landing, trail in zip(ends, back.landings, back.trails):
            voids.refuse_gaps(trail, landing, f"the return of {'.'.join(terminal.pin)}")
        drawn, self._lines = ([(index, Line(track.line, self.heights[track.layer], track.width)) for index, track in tracks]
                              for tracks in (conductors.tracks, [(part.edge, part.track) for part in conductors.parts]))
        self._beside = [voids.beside(line) for _, line in self._lines]
        self._drawn = {index: voids.beside(line) for index, line in drawn}
        self._spans = [self._span(pad, back_pad) for pad, back_pad in ends]
        self._across = [voids.beside(span) if span else Beside(0.0, 0.0) for span in self._spans]
        self.void_share = self._void_share(voids)
        self._void_inductance = self._around_voids(voids)
        self._neighbours = Neighbours(layout, net, self.plane, limits.highest_hz)
        self._around = Around(conductors, self.plane, self.heights, self._neighbours)
        self._plates = Plates(layout, net, self.plane, self._neighbours)
        self._taken_share = self._refuse_neighbours()
        self._sheet = sheet_resistance(self.plane.copper, back.landings, self._sheet_ohm)
        self._skin = {(track.layer, track.width): self._section(track).skin_resistance(
            self.stack.resistivity_ohm_m, limits.highest_hz) for _, track in conductors.tracks}

    def _forming_frequency(self) -> float:
        """Twice the frequency at which the plane's reactance equals its resistance: the return has formed there."""
        heights = [abs(self.heights[track.layer]) for _, track in self.conductors.tracks]
        lowest = 2 * self._sheet_ohm / (math.pi * MU0 * min(heights) * 1e-3) if heights else 0.0
        if lowest >= self.limits.highest_hz:
            raise ValueError(f"the return current gathers in the plane only above {lowest / 1e6:.2g} MHz, "
                             f"beyond the requested {self.limits.highest_hz / 1e6:.2g} MHz")
        return lowest

    def _span(self, pad: Pad, back: Pad | None) -> Line | None:
        """Where the current crosses a component from its pad to its return pad."""
        if back is None or back.center == pad.center:
            return None
        # Pads in the plane's own layer count as the copper closest to it.
        height = next((self.heights[layer] for layer in pad.layers if layer in self.heights),
                      min(self.heights.values(), key=abs))
        return Line(LineString([pad.center, back.center]), height, pad.sides[1])

    def _section(self, track: Track) -> CrossSection:
        return cross_section(track.layer, track.width, self.stack, self.plane)

    def _void_share(self, voids: Voids) -> float:
        own = self.conductors.inductance(self.conductors.fast)
        shares = []
        for k, currents in enumerate(self.conductors.fast):
            used = [place for place, (index, _) in enumerate(self._lines) if abs(currents[index]) > 1e-6]
            passed = [span for span in (self._spans[0], self._spans[k + 1]) if span]
            added = (sum(self._beside[place].added for place in used) + self._across[0].added + self._across[k + 1].added
                     + voids.holes([self._lines[place][1] for place in used], passed))
            shares.append(added / own[k][k])
        return self._refuse_above(self.limits.void_share, shares,
                                  f"holes and edges of the {self.plane.layer} plane could add {{}} to its inductance")

    def _around_voids(self, voids: Voids) -> Matrix:
        """What holes and edges of the plane add at most to the inductances, for every combination of currents."""
        loops = range(len(self.conductors.fast))
        routes: dict[tuple[float, ...], Route] = {}
        for (index, line), beside in zip(self._lines, self._beside):
            route = routes.setdefault(_unsigned([currents[index] for currents in self.conductors.fast]), Route())
            route.tracks.append(line)
            route.beside.append((line, beside.added))
        for place, (span, across) in enumerate(zip(self._spans, self._across)):
            if span:
                # The anchor's component carries the current of every loop.
                route = routes.setdefault(tuple(float(place in (0, k + 1)) for k in loops), Route())
                route.spans.append(span)
                route.beside.append((span, across.added))
        shares = list(zip(routes, voids.allowances(list(routes.values()))))
        return [[sum(added * currents[k] * currents[j] for currents, added in shares) for j in loops] for k in loops]

    def _refuse_neighbours(self) -> float:
        copper = self.conductors
        shares = loop_ratios(self._around.taken(), copper.inductance(copper.fast))
        reason = "copper beside the route could take {} of its inductance"
        if max(shares) > self.limits.neighbour_share:
            cause = self._around.cause(max(range(len(shares)), key=shares.__getitem__))
            reason += f", most of all {cause}" if cause else ""
        return self._refuse_above(self.limits.neighbour_share, shares, reason)

    def inductance_bounds(self) -> Bounds:
        """From current crowded on the copper surfaces to the detour around every plane hole, for every combination of currents."""
        networks = [self._around]
        if self._shortest is not self.conductors:
            networks.append(Around(self._shortest, self.plane, self.heights, self._neighbours))
        more = plus(self._void_inductance, self._around.detours())
        return self._inductance_bounds([network.least_inductance() for network in networks], more)

    def direct_resistance(self) -> Matrix:
        return plus(super().direct_resistance(), self._sheet.most)

    def _direct_extremes(self) -> tuple[Matrix, Matrix, Matrix]:
        touching, separate, apart = super()._direct_extremes()
        least, most = 1 - SHEET_EXCESS, 1 + SHEET_MARGIN
        return plus(touching, self._sheet.least, least), plus(separate, self._sheet.least, least), plus(apart, self._sheet.most, most)

    def _fast_losses(self) -> list[Matrix]:
        """Fast return current gathers under the route and the components, or spreads like direct current."""
        copper, terminals = self.conductors, range(len(self.conductors.fast))
        source, *loads = (part.squares * self._sheet_ohm for part in self._across)
        components = [[source + (loads[k] if k == j else 0.0) for j in terminals] for k in terminals]
        gathered, = super()._fast_losses()
        alone = [math.hypot(edge.resistance, self._skin_loss(edge.piece)) for edge in copper.edges]
        return [plus(gathered, components), plus(copper.combined(alone, copper.fast), self._sheet.most, 1 + SHEET_MARGIN)]

    def _loss_around(self) -> Matrix:
        """In other nets' copper, if all of it were closed turns, in the net's own tracks where they run side by side, and in the
        plane from the end of a track to the centre of its pad."""
        copper = self.conductors
        further = [0.0] * len(copper.edges)
        for (index, _), beside in zip(self._lines, self._beside):
            further[index] += beside.squares
        for index, beside in self._drawn.items():
            further[index] = max(0.0, further[index] - beside.squares)
        own = plus(self._around.crowded_squares(), copper.combined(further, copper.fast), 1 + self._sheet_ohm / self._surface_ohm)
        return plus(self._around.added_loss(), own, self._surface_ohm)

    def _skin_loss(self, piece: Track | Barrel) -> float:
        if isinstance(piece, Track):
            return piece.length * 1e-3 * self._skin[piece.layer, piece.width]
        return super()._skin_loss(piece)

    def _fast_track(self, index: int, direct_ohm: float, track: Track) -> float:
        squares = self._drawn[index].squares
        crowded = squares - track.length * 1e-3 * plane_loss(track.width, abs(self.heights[track.layer]), 1.0)
        return math.hypot(direct_ohm + squares * self._sheet_ohm, self._skin_loss(track) + crowded * self._surface_ohm)

    def capacitance(self, edges: Iterable[Edge], pads: list[Pad]) -> tuple[dict[Node, float], Bounds]:
        edges = list(edges)
        nodes, uncertain = to_plane(edges, pads, self.stack, self.plane)
        total, shared = sum(nodes.values()), shared_field(edges, pads, self.stack, self.plane)
        mask = 0.0 if self.stack.solder_mask else MASK_MARGIN
        # Outside the copper, inductance and capacitance vary inversely, so missing plane lowers the capacitance.
        return nodes, Bounds((1 - uncertain / total) * shared * (1 - CAPACITANCE_MARGIN) / (1 + self.void_share),
                             max(1.0, self._plates.most() / total) * (1 + CAPACITANCE_MARGIN + mask))

    def assumptions(self) -> list[str]:
        return [
            (f"Return current flows in the {self.plane.layer} plane, whose resistance is part of every loop. Below "
             f"{self.lowest_hz / 1e3:.0f} kHz it spreads and the loop inductance rises."),
            (f"Plane holes and edges could add up to {self.void_share:.1%} to an inductance. Other copper on the route's side "
             f"of the plane could take up to {self._taken_share:.1%} if all of it formed closed loops."),
            "Only the shortest ground copper from each return pad to the plane counts. More of it lowers the loop.",
            *super().assumptions(),
        ]


class CopperLoops(_Loops):
    """Loops between two routed nets on a board area without planes."""

    heights: Mapping[str, float] = {}

    def __init__(self, layout: Layout, fills: list[Shape], conductors: Conductors, shortest: Conductors, back: ReturnPath,
                 back_pads: list[Pad], nets: tuple[str, str], limits: Limits):
        super().__init__(layout, nets, conductors, shortest, limits)
        self._back, self._back_pads = back, back_pads
        area = unary_union([track.line for _, track in conductors.tracks]).convex_hull
        for fill in fills:
            if fill.area.intersects(area):
                raise ValueError(f"the {fill.net} zone on {fill.layer} lies in the loop without being its return")
        self._crowding = crowding(conductors)
        self._refuse_above(limits.crowding_share, [1 - ratio for ratio in self._crowding.inductance],
                           "current gathering between its close tracks could take {} of its inductance")

    def inductance_bounds(self) -> Bounds:
        """From current that gathers in the tracks, spreads over the copper beside them and takes every shorter way."""
        longest, shortest = (copper.inductance(copper.fast) for copper in (self.conductors, self._shortest))
        lost = plus(self._spread(), plus(longest, shortest, -1.0))
        return self._inductance_bounds([plus(self._crowding.gathered, lost, -1.0)])

    def _spread(self) -> Matrix:
        """H that the loops lose if current spreads over all copper of both nets."""
        copper, parts, lost = self.conductors, self.conductors.parts, []
        for index, track, scale in parts:
            thickness = self.stack.layers[track.layer][1]
            lost.append(MU0 / (2 * math.pi) * 1e-3 * scale * sum(
                part.length * math.log(tube_radius(part.width, thickness) / tube_radius(track.width, thickness))
                for part, _ in self._rooms[index >= copper.outward].stretches(track)))
        currents = [[row[part.edge] for part in parts] for row in copper.fast]
        pairs = [(i, j, place[2]) for (i, one), (j, other) in combinations(enumerate(part.track for part in parts), 2)
                 if one.layer == other.layer and (place := placed(one, other))]
        return plus(copper.combined(lost, currents), lost_together(lost, currents, pairs, repeat(math.inf)))

    def _fast_track(self, index: int, direct_ohm: float, track: Track) -> float:
        # Skin loss of a strip alone: Collin, Foundations for Microwave Engineering, on microstrip conductor loss.
        thickness = self.stack.layers[track.layer][1]
        alone = (1 / math.pi + math.log(4 * math.pi * track.width / thickness) / math.pi**2) / track.width
        skin = self._surface_ohm * alone * track.length * self._crowding.against_alone[index]
        # Copper thinner than the skin still loses more where current gathers across its width.
        return max(math.hypot(direct_ohm, skin), direct_ohm * self._crowding.against_even[index])

    def capacitance(self, edges: Iterable[Edge], pads: list[Pad]) -> tuple[dict[Node, float], Bounds]:
        nodes = to_copper(list(edges), pads, list(self._back.edges), self._back_pads, self.stack)
        # The field lies partly in air and partly in the board.
        highest = max(self.stack.permittivity)
        mean = (1 + highest) / 2
        # Charge gathers like fast current: outside the copper, inductance and capacitance vary inversely.
        gathered = 1 / min(self._crowding.inductance)
        return ({node: value * mean for node, value in nodes.items()},
                Bounds((1 - CAPACITANCE_MARGIN) / mean, (1 + CAPACITANCE_MARGIN) * highest / mean * gathered))

    def assumptions(self) -> list[str]:
        return ["The return is routed copper. Its resistance and inductance are part of every loop.",
                "Other nets count as open circuits. Closed loops beside the route would lower its inductance.",
                *super().assumptions()]


def _unsigned(currents: list[float]) -> tuple[float, ...]:
    """The same for a current and its opposite, so that pieces in series agree whatever their direction."""
    rounded = [round(current, 9) for current in currents]
    leading = next(filter(None, rounded), 1.0)
    return tuple(math.copysign(1.0, leading) * current for current in rounded)
