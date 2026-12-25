"""Direct current through the copper of one net: voltages, current densities and the current in every hole.

Pads are ideal contacts, as in the extractor. Planes and large pours conduct on a grid, everything else on triangles, and
plated holes join the layers.
"""

import math
from collections.abc import Iterable, Iterator, Mapping
from copy import copy
from dataclasses import dataclass, field, replace
from itertools import pairwise

import numpy as np
import shapely
from scipy import sparse
from scipy.sparse.csgraph import connected_components
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry

from tracecad.sim.parasitics.outlines import TOUCHING_MM
from tracecad.sim.parasitics.stack import Stackup

from .board import Barrel, Board, Net, Pad, Pin, disc
from .mesh import Mesh, Outline, mesh_of
from .multigrid import voltages
from .raster import Grid, Sheet, sheet
from .sources import along, inside_part

_LEAST_CELLS = 64  # A pour with less area than this many cells becomes triangles.
_LEAST_WIDTH = 3.0  # Cells across the widest part of a pour on the grid.
_CONTACT = 20.0  # Conductance between a hole and the cells it touches, in squares: close to ideal.
_EXACT_NODES = 100_000  # Up to which voltages keep double precision.
_RIM = 32  # Points on the rim of a hole that tell which cells it touches.
_UNBALANCED = 1e-3
_MM_PER_M = 1e3
_HENRY_PER_MM = 2e-10  # mu0 / 2 pi.
_OPEN_MM = 10.0  # Height that stands for a track without a plane.


@dataclass(frozen=True)
class Drive:
    """Amperes into the copper at pads, one column per pattern. Pins in one of `joined` are a single contact."""

    pins: tuple[Pin, ...]
    amperes: np.ndarray
    joined: tuple[tuple[Pin, ...], ...] = ()

    @classmethod
    def between(cls, currents: Mapping[Pin, float]) -> "Drive":
        return cls(tuple(currents), np.array(list(currents.values()), float)[:, None])


@dataclass(frozen=True)
class MeshFlow:
    """`density` is in A per mm of width for every triangle, `volts` for every vertex; the last axis counts patterns."""

    layer: str
    mesh: Mesh
    density: np.ndarray
    volts: np.ndarray


@dataclass(frozen=True)
class PlaneFlow:
    """The cells of one net on one grid layer with their voltages."""

    layer: str
    cells: tuple[np.ndarray, np.ndarray]
    volts: np.ndarray


@dataclass(frozen=True)
class Hole:
    """The part of a barrel between two neighbouring copper layers."""

    at: tuple[float, float]
    drill: float
    upper: str
    lower: str
    ohm: float


@dataclass(frozen=True)
class Entry:
    """Where copper off the grid meets a plane: cells with their shares. Entries of one `wire` hang together off the grid."""

    layer: str
    cells: tuple[np.ndarray, np.ndarray]
    shares: np.ndarray
    at: tuple[float, float]
    reach: float
    wire: int


@dataclass(frozen=True)
class Wires:
    """Copper that joins several places of planes, and the flow for one ampere into it at each entry in turn.

    Each wire's first entry takes the ampere of its others. Column k of the flow holds entry k + 1 of every wire. `ohm` is the
    resistance between entries, with zeros for the first.
    """

    entries: list[Entry]
    ohm: np.ndarray
    column: np.ndarray
    meshes: list[MeshFlow]
    hole_amperes: np.ndarray
    hole_wire: np.ndarray
    triangle_wires: list[np.ndarray]

    def without(self, layers: set[str]) -> "Wires | None":
        """The same without entries on these layers. Currents that add up to zero in every wire flow as before."""
        kept = np.array([entry.layer not in layers for entry in self.entries])
        numbers = np.array([entry.wire for entry in self.entries])
        kept &= np.bincount(numbers[kept], minlength=int(numbers.max()) + 1)[numbers] >= 2
        if not kept.any():
            return None
        return replace(self, entries=[entry for entry, stays in zip(self.entries, kept) if stays], ohm=self.ohm[np.ix_(kept, kept)], column=self.column[kept])


@dataclass(frozen=True)
class InsideContacts:
    """Current between the leads in a pad or hole and its rim, as pieces of A mm at places. Ideal contacts have none of their own."""

    layer: str
    at: np.ndarray
    amperes_mm: np.ndarray


@dataclass(frozen=True)
class Flow:
    net: str
    pad_volts: dict[Pin, np.ndarray]
    meshes: list[MeshFlow]
    planes: list[PlaneFlow]
    holes: list[Hole]
    hole_amperes: np.ndarray
    inside: list[InsideContacts]

    def mixed(self, mixing: np.ndarray) -> "Flow":
        """The flows of mixtures [pattern, mixture] of these patterns."""
        return Flow(self.net, {pin: volts @ mixing for pin, volts in self.pad_volts.items()},
                    [MeshFlow(flow.layer, flow.mesh, flow.density @ mixing, flow.volts @ mixing) for flow in self.meshes],
                    [PlaneFlow(flow.layer, flow.cells, flow.volts @ mixing) for flow in self.planes], self.holes, self.hole_amperes @ mixing,
                    [InsideContacts(piece.layer, piece.at, piece.amperes_mm @ mixing) for piece in self.inside])


@dataclass(frozen=True)
class _Meeting:
    """Nodes off the grid and nodes on it that exchange current, with their shares of it."""

    layer: str
    nodes: np.ndarray
    node_shares: np.ndarray
    cells: np.ndarray
    cell_shares: np.ndarray
    reach: float


@dataclass
class _Network:
    """Nodes of one net with their places, pieces and conductances. Ties make two nodes one."""

    places: list[np.ndarray] = field(default_factory=list)
    pieces: list[np.ndarray] = field(default_factory=list)
    links: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = field(default_factory=list)
    ties: list[tuple[np.ndarray, np.ndarray]] = field(default_factory=list)
    count: int = 0

    def __add__(self, other: "_Network") -> "_Network":
        """The same nodes with the connections of both."""
        return _Network(self.places, self.pieces, [*self.links, *other.links], [*self.ties, *other.ties], self.count)

    def add(self, places: np.ndarray, piece: int) -> int:
        """The number of the first of the new nodes."""
        first = self.count
        self.places.append(places)
        self.pieces.append(np.full(len(places), piece))
        self.count += len(places)
        return first

    def link(self, one: np.ndarray, other: np.ndarray, siemens: np.ndarray) -> None:
        self.links.append((one, other, siemens))

    def tie(self, one: np.ndarray, other: np.ndarray) -> None:
        self.ties.append((one, np.broadcast_to(other, np.shape(one))))


class _System:
    """The equations of a network: tied nodes are one, and separate copper has its own zero."""

    def __init__(self, network: _Network):
        ties = [np.concatenate([np.atleast_1d(pair[side]) for pair in network.ties]) if network.ties else np.empty(0, int)
                for side in (0, 1)]
        one, other, siemens = (np.concatenate([link[part] for link in network.links]) if network.links else np.empty(0, int)
                               for part in range(3))
        size = (network.count, network.count)
        self._count, self.name = connected_components(sparse.coo_array((np.ones(len(ties[0]), np.int8), tuple(ties)), shape=size), directed=False)
        one, other = self.name[one], self.name[other]
        kept = one != other
        half = sparse.coo_array((siemens[kept], (one[kept], other[kept])), shape=(self._count, self._count)).tocsr()
        self._links = sparse.csr_array(half + half.T)
        _, self.part = connected_components(self._links, directed=False)
        first = np.unique(self.name, return_index=True)[1]
        self._places, self._pieces = np.concatenate(network.places)[first], np.concatenate(network.pieces)[first]

    def gathered(self, nodes: list[int], amperes: np.ndarray) -> np.ndarray:
        currents = np.zeros((self._count, amperes.shape[1]))
        np.add.at(currents, self.name[nodes], amperes)
        return currents

    def solve(self, currents: np.ndarray) -> np.ndarray:
        """The voltage of every node before ties. Copper without current is left at zero."""
        used = np.isin(self.part, self.part[np.abs(currents).max(axis=1) > 0])
        nodes = np.flatnonzero(used)
        matrix = sparse.csr_array(sparse.diags_array(np.asarray(self._links.sum(axis=1)).ravel()) - self._links)[nodes][:, nodes]
        volts = np.zeros(currents.shape, np.float32 if len(nodes) > _EXACT_NODES else float)
        if len(nodes):
            volts[nodes] = voltages(sparse.csr_array(matrix), self._places[nodes], self._pieces[nodes], currents[nodes])
        return volts[self.name]


class Copper:
    """All nets of a board on a common grid. `divisions` is the number of cells across a track where the current turns."""

    def __init__(self, board: Board, pitch: float, divisions: int = 3, refine: Iterable[tuple[str | None, BaseGeometry | None, float]] = ()):
        """`refine` lists nets or areas, None for all, with the largest cell on triangles there."""
        self.board, self.divisions, self._refine = board, divisions, list(refine)
        self.grid = Grid.around(board.bounds, pitch)
        self.planes: dict[tuple[str, str], BaseGeometry] = {}
        self._small: dict[tuple[str, str], list[BaseGeometry]] = {}
        for net in board.nets.values():
            for layer, fill in net.fills.items():
                self._place(net, layer, fill)
        self.sheets: dict[str, Sheet] = {}
        for layer in board.stack.names:
            shapes = [(net, area) for (net, at), area in self.planes.items() if at == layer]
            if shapes:
                self.sheets[layer] = sheet(self.grid, shapes)

    def _place(self, net: Net, layer: str, fill: BaseGeometry) -> None:
        """Large parts go on the grid together with the pads and rings that touch them."""
        pitch, large, small = self.grid.pitch, [], []
        for part in shapely.get_parts(fill):
            wide = part.area >= _LEAST_CELLS * pitch**2 and not part.buffer(-_LEAST_WIDTH / 2 * pitch).is_empty
            (large if wide else small).append(part)
        if small:
            self._small[net.name, layer] = small
        if large:
            area = shapely.union_all(large)
            shapely.prepare(area)
            around = [pad.shape for pad in net.pads.values() if layer in pad.layers]
            around += [disc(barrel.at, barrel.drill / 2) for barrel in net.barrels if layer in barrel.layers]
            around += net.other.get(layer, [])
            self.planes[net.name, layer] = shapely.union_all(
                [area, *(shape for shape in around if shapely.dwithin(area, shape, TOUCHING_MM) and _is_compact(shape))])

    def finer(self, net: str) -> list[tuple[BaseGeometry | None, float]]:
        return [(area, size) for name, area, size in self._refine if name in (None, net)]

    def sheet_ohm(self, layer: str) -> float:
        stack = self.board.stack
        return stack.resistivity_ohm_m * _MM_PER_M / stack.layers[layer][1]

    def conduct(self, net: str, drive: Drive) -> Flow:
        """The flow for every pattern of a drive."""
        return Conductor(self, self.board.nets[net]).flow(drive)

    def drawn(self, net: str, divisions: int) -> dict[str, Mesh]:
        """The copper of a net off the grid, layer by layer, with fewer cells across a track. 0 takes the fewest triangles."""
        coarser = copy(self)
        coarser.divisions, coarser._refine = divisions, []
        return {layer: mesh for layer, mesh, _ in Conductor(coarser, self.board.nets[net], detailed=divisions > 0).meshes}

    def holes(self, net: str) -> list["Hole"]:
        """The barrels of a net between neighbouring layers."""
        stack = self.board.stack
        plating, found = stack.via_plating_mm, []
        for barrel in self.board.nets[net].barrels:
            area = math.pi * ((barrel.drill / 2 + plating) ** 2 - (barrel.drill / 2) ** 2)
            for upper, lower in pairwise(barrel.layers):
                length = stack.layers[lower][0] - stack.layers[upper][0]
                found.append(Hole(barrel.at, barrel.drill, upper, lower, stack.resistivity_ohm_m * length * _MM_PER_M / area))
        return found

    def plane(self, net: str, layer: str) -> BaseGeometry | None:
        return self.planes.get((net, layer))

    def small_fills(self, net: str, layer: str) -> list[BaseGeometry]:
        return self._small.get((net, layer), [])


def _is_compact(shape: BaseGeometry) -> bool:
    """Whether a shape is a pad or ring and not a curved track."""
    return shape.area > 0.6 * shape.minimum_rotated_rectangle.area


class Conductor:
    """The network of one net."""

    def __init__(self, copper: Copper, net: Net, *, inductive: bool = False, detailed: bool = True):
        """`inductive` replaces every resistance by an inductance, for the voltage while currents change.

        Without `detailed` the copper is only drawn.
        """
        self._copper, self._net, self._inductive = copper, net, inductive
        self._divisions = copper.divisions if detailed else None
        self._network, self._on_grid = _Network(), _Network()  # Both number the nodes of the first.
        self._stack = copper.board.stack
        self._cells: dict[str, np.ndarray] = {}
        self._cell_lists: dict[str, tuple[tuple[np.ndarray, np.ndarray], int]] = {}
        self._pads: dict[tuple[Pin, str], int] = {}
        self._barrels: dict[tuple[int, str], int] = {}
        self.meshes: list[tuple[str, Mesh, int]] = []
        self._middles: list[list[np.ndarray]] = []
        self._in_plane: list[tuple[str, np.ndarray, np.ndarray]] = []
        self._holes: list[Hole] = []
        self._hole_ends: list[tuple[int, int]] = []
        self._entries: list[_Meeting] = []
        for piece, layer in enumerate(self._stack.names):
            if copper.plane(net.name, layer) is not None:
                self._add_plane(layer, 2 * piece)
            self._add_mesh(layer, 2 * piece + 1)
        self._add_holes()

    def _sheet(self, layer: str) -> float:
        """Ohm or henry of a square of copper."""
        if not self._inductive:
            return self._copper.sheet_ohm(layer)
        widths = [track.width for track in self._net.tracks if track.layer == layer] or [1.0]
        heights = [abs(self._stack.middle(layer) - self._stack.middle(other)) for other in self._copper.sheets if other != layer]
        width = float(np.median(widths))
        return track_henry(width, min(heights, default=_OPEN_MM)) * width

    def _add_plane(self, layer: str, piece: int) -> None:
        copper = self._copper.sheets[layer]
        own = copper.label == copper.nets.index(self._net.name) + 1
        conducts = np.zeros_like(own)
        for axis, share in enumerate((copper.open_x, copper.open_y)):
            low, high = (np.take(share, range(*ends), axis) > 0 for ends in ((0, own.shape[axis]), (1, own.shape[axis] + 1)))
            conducts |= low | high
        cells = np.nonzero(own & conducts)
        x, y = self._copper.grid.centres
        first = self._network.add(np.stack([x[cells[0]], y[cells[1]]], axis=1), piece)
        number = np.full(own.shape, -1)
        number[cells] = np.arange(len(cells[0])) + first
        self._cells[layer], self._cell_lists[layer] = number, (cells, first)
        siemens = 1 / self._sheet(layer)
        for one, other, share in ((number[:-1], number[1:], copper.open_x[1:-1]), (number[:, :-1], number[:, 1:], copper.open_y[:, 1:-1])):
            joined = (share > 0) & (one >= 0) & (other >= 0)
            self._on_grid.link(one[joined], other[joined], siemens * share[joined])

    def _add_mesh(self, layer: str, piece: int) -> None:
        net, plane = self._net, self._copper.plane(self._net.name, layer)
        pads = [pad for pad in net.pads.values() if layer in pad.layers]
        for pad in pads:
            self._pads[pad.pin, layer] = self._network.add(np.array([pad.at]), piece)
        self._tie_touching([(self._pads[pad.pin, layer], pad.shape) for pad in pads])
        holes = [(index, barrel) for index, barrel in enumerate(net.barrels) if layer in barrel.layers]
        for index, barrel in holes:
            self._barrels[index, layer] = self._network.add(np.array([barrel.at]), piece)
        for index, barrel in holes:
            for pad in pads:
                if pad.shape.distance(Location(barrel.at)) < barrel.drill / 2:
                    self._network.tie(np.array([self._barrels[index, layer]]), self._pads[pad.pin, layer])
        if plane is not None:
            self._join_plane(layer, pads, [(index, barrel) for index, barrel in holes if not any(
                pad.shape.distance(Location(barrel.at)) < barrel.drill / 2 for pad in pads)])
        # What lies in the plane is on the grid.
        free = [pad for pad in pads if plane is None or not plane.covers(pad.shape)]
        open_holes = [(index, barrel, disc(barrel.at, barrel.drill / 2)) for index, barrel in holes
                      if plane is None or not plane.intersects(Location(barrel.at))]
        outline = Outline([track for track in net.tracks if track.layer == layer],
                          [*net.other.get(layer, []), *self._copper.small_fills(net.name, layer)],
                          [pad.shape for pad in free], [hole for _, _, hole in open_holes], plane)
        if not (outline.tracks or outline.other or outline.pads):
            return
        mesh = mesh_of(outline, self._divisions, self._copper.finer(net.name))
        first = self._network.add(mesh.points, piece)
        self.meshes.append((layer, mesh, first))
        self._middles.append([*(self._leads(pad) for pad in free), *(np.array([barrel.at]) for _, barrel, _ in open_holes)])
        contacts = np.array([*(self._pads[pad.pin, layer] for pad in free), *(self._barrels[index, layer] for index, _, _ in open_holes)], int)
        self._network.tie(mesh.touching[0] + first, contacts[mesh.touching[1]])
        ends = self._network.add(np.array([end for strip in mesh.strips for end in (strip.start, strip.end)]).reshape(-1, 2), piece)
        self._network.tie(mesh.joined[0] + first, mesh.joined[1] + ends)
        self._link_triangles(mesh, first, 1 / self._sheet(layer))
        if plane is not None:
            self._join_border(layer, mesh, first)

    def _leads(self, pad: Pad) -> np.ndarray:
        """Where a part's current reaches a pad, its own place first. A number with several pieces of copper has a lead in each."""
        found = [pad.at]
        for piece in shapely.get_parts(pad.shape):
            holes = [barrel.at for barrel in self._net.barrels if piece.distance(Location(barrel.at)) == 0]
            if piece.distance(Location(pad.at)) > 0:
                found += holes or [piece.representative_point().coords[0]]
        return np.array(found)

    def _tie_touching(self, contacts: list[tuple[int, BaseGeometry]]) -> None:
        if len(contacts) < 2:
            return
        shapes = np.array([shape for _, shape in contacts], object)
        one, other = shapely.STRtree(shapes).query(shapes, "dwithin", TOUCHING_MM)
        numbers = np.array([number for number, _ in contacts])
        self._network.tie(numbers[one], numbers[other])

    def _link_triangles(self, mesh: Mesh, first: int, siemens: float) -> None:
        corners = mesh.points[mesh.triangles]
        area = twice_areas(corners)
        good = area > 1e-12
        for turn in range(3):
            facing, one, other = (corners[:, (turn + step) % 3] for step in range(3))
            cotangent = np.einsum("ij,ij->i", one - facing, other - facing)[good] / area[good]
            ends = mesh.triangles[good] + first
            self._network.link(ends[:, (turn + 1) % 3], ends[:, (turn + 2) % 3], siemens * cotangent / 2)

    def _join_plane(self, layer: str, pads: Iterable, holes: list[tuple[int, Barrel]]) -> None:
        grid, number = self._copper.grid, self._cells[layer]
        siemens = _CONTACT / self._sheet(layer)
        x, y = grid.centres
        for pad in pads:
            low, high = grid.locate(np.array(pad.shape.bounds).reshape(2, 2))
            block = np.s_[low[0]:high[0] + 1, low[1]:high[1] + 1]
            inside = shapely.contains_xy(pad.shape, *np.meshgrid(x[block[0]], y[block[1]], indexing="ij")) & (number[block] >= 0)
            node, reach = self._pads[pad.pin, layer], math.sqrt(pad.shape.area / math.pi)
            if inside.any():
                cells = number[block][inside]
                self._on_grid.tie(cells, node)
                self._in_plane.append((layer, cells, self._leads(pad)))
                self._entries.append(_Meeting(layer, np.array([node]), np.ones(1), cells, np.full(len(cells), 1 / len(cells)), reach))
            else:
                self._join_cells(layer, np.array([pad.at]), node, siemens, reach)
        turns = np.arange(_RIM) * 2 * math.pi / _RIM
        for index, barrel in holes:
            rim = np.array(barrel.at) + barrel.drill / 2 * np.stack([np.cos(turns), np.sin(turns)], axis=1)
            points = np.concatenate([rim, np.array([barrel.at])])
            self._join_cells(layer, points, self._barrels[index, layer], siemens, barrel.drill / 2)

    def _join_cells(self, layer: str, points: np.ndarray, node: int, siemens: float, reach: float) -> None:
        cells = self._cells[layer][tuple(self._copper.grid.locate(points).T)]
        found, uses = np.unique(cells[cells >= 0], return_counts=True)
        if len(found):
            self._on_grid.link(np.full(len(found), node), found, siemens * uses / len(points))
            self._entries.append(_Meeting(layer, np.array([node]), np.ones(1), found, uses / uses.sum(), reach))

    def _join_border(self, layer: str, mesh: Mesh, first: int) -> None:
        """Every vertex on the border of a plane meets the nearest cell of the net."""
        vertices, lengths, stretch = mesh.beside_plane
        if not len(vertices):
            return
        grid, number = self._copper.grid, self._cells[layer]
        points = mesh.points[vertices]
        cells = grid.locate(points)
        best, nearest = np.full(len(points), np.inf), np.full(len(points), -1)
        x, y = grid.centres
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                place = np.clip(cells + (i, j), 0, np.array(grid.size) - 1)
                distance = np.hypot(x[place[:, 0]] - points[:, 0], y[place[:, 1]] - points[:, 1])
                candidate = number[tuple(place.T)]
                better = (candidate >= 0) & (distance < best)
                best[better], nearest[better] = distance[better], candidate[better]
        found = nearest >= 0
        way = np.maximum(best[found], grid.pitch / 4)
        self._on_grid.link(vertices[found] + first, nearest[found], lengths[found] / way / self._sheet(layer))
        for number in np.unique(stretch[found]):
            own = found & (stretch == number)
            shares = lengths[own] / lengths[own].sum()
            self._entries.append(_Meeting(layer, vertices[own] + first, shares, nearest[own], shares, lengths[own].sum() / 4))

    def _add_holes(self) -> None:
        self._holes = self._copper.holes(self._net.name)
        self._hole_ends = [(self._barrels[index, upper], self._barrels[index, lower])
                           for index, barrel in enumerate(self._net.barrels) for upper, lower in pairwise(barrel.layers)]
        if self._holes:
            ends = np.array(self._hole_ends)
            self._network.link(ends[:, 0], ends[:, 1], np.array([1 / (_hole_henry(hole, self._stack) if self._inductive else hole.ohm) for hole in self._holes]))

    def flow(self, drive: Drive) -> Flow:
        for pin in drive.pins:
            if pin not in self._net.pads:
                raise ValueError(f"{'.'.join(pin)} is not on the copper of {self._net.name}")
        nodes = {pin: self._pads[pin, self._net.pads[pin].layers[0]] for pin in drive.pins}
        if not drive.pins:
            return self._flow(np.zeros((self._network.count, 0)))
        for first, *others in drive.joined:
            self._network.tie(np.array([nodes[pin] for pin in others], int), nodes[first])
        system = _System(self._network + self._on_grid)
        currents = system.gathered([nodes[pin] for pin in drive.pins], drive.amperes)
        self._refuse_open(drive, system.part[system.name[[nodes[pin] for pin in drive.pins]]])
        return self._flow(system.solve(currents))

    def _flow(self, volts: np.ndarray) -> Flow:
        meshes = [self._mesh_flow(layer, mesh, volts[first:first + len(mesh.points)]) for layer, mesh, first in self.meshes]
        planes = [PlaneFlow(layer, cells, volts[first:first + len(cells[0])]) for layer, (cells, first) in self._cell_lists.items()]
        return Flow(self._net.name, {pin: volts[self._pads[pin, pad.layers[0]]] for pin, pad in self._net.pads.items()},
                    meshes, planes, self._holes, self._through_holes(volts), [*self._inside_meshes(meshes), *self._inside_planes(volts)])

    def _inside_meshes(self, meshes: list[MeshFlow]) -> Iterator[InsideContacts]:
        for flow, middles in zip(meshes, self._middles):
            vertices, contacts = flow.mesh.touching
            corners = flow.mesh.points[flow.mesh.triangles]
            entering = np.zeros((len(flow.mesh.points), flow.density.shape[2]))
            for turn in range(3):
                # A vertex takes in what the density carries across the side that faces it.
                side = corners[:, (turn + 2) % 3] - corners[:, (turn + 1) % 3]
                outwards = np.stack([side[:, 1], -side[:, 0]], axis=1) * np.sign(_cross(corners))[:, None]
                np.add.at(entering, flow.mesh.triangles[:, turn], np.einsum("ni,nij->nj", outwards, flow.density) / 2)
            for contact in np.unique(contacts):
                rim = vertices[contacts == contact]
                yield self._to_the_rim(flow.layer, middles[contact], flow.mesh.points[rim], entering[rim])

    def _inside_planes(self, volts: np.ndarray) -> Iterator[InsideContacts]:
        for layer, cells, middle in self._in_plane:
            (columns, rows), first = self._cell_lists[layer]
            copper, number = self._copper.sheets[layer], self._cells[layer]
            i, j = columns[cells - first], rows[cells - first]
            leaving = np.zeros((len(cells), volts.shape[1]))
            for di, dj, share in ((1, 0, copper.open_x[i + 1, j]), (-1, 0, copper.open_x[i, j]), (0, 1, copper.open_y[i, j + 1]), (0, -1, copper.open_y[i, j])):
                open_side = np.flatnonzero(share > 0)
                other = number[i[open_side] + di, j[open_side] + dj]
                linked = other >= 0
                open_side, other = open_side[linked], other[linked]
                leaving[open_side] += (volts[cells[open_side]] - volts[other]) * share[open_side, None] / self._copper.sheet_ohm(layer)
            x, y = self._copper.grid.centres
            yield self._to_the_rim(layer, middle, np.stack([x[i], y[j]], axis=1), leaving)

    def _to_the_rim(self, layer: str, leads: np.ndarray, rim: np.ndarray, amperes: np.ndarray) -> InsideContacts:
        """Current from a pad's first lead, flat to its other leads, and from the nearest one straight to each place on the rim."""
        step, depth = self._copper.grid.pitch / 2, self._stack.middle(layer)
        nearest = np.linalg.norm(rim[:, None] - leads[None], axis=2).argmin(axis=1)
        ways = [along(leads[nearest], rim, np.zeros(len(rim)), amperes, step, depth)]
        if len(leads) > 1:
            through = np.stack([amperes[nearest == lead].sum(axis=0) for lead in range(1, len(leads))])
            ways.append(inside_part(np.repeat(leads[:1], len(through), axis=0), leads[1:], through, step, depth))
        return InsideContacts(layer, np.concatenate([way.at for way in ways]), np.concatenate([way.amperes_mm for way in ways]))

    def _through_holes(self, volts: np.ndarray) -> np.ndarray:
        ends = np.array(self._hole_ends, int).reshape(-1, 2)
        return (volts[ends[:, 0]] - volts[ends[:, 1]]) / np.array([hole.ohm for hole in self._holes])[:, None]

    def wires(self) -> Wires | None:
        """Everything off the grid that joins at least two places of planes."""
        system = _System(self._network)
        parts = np.array([system.part[system.name[entry.nodes[0]]] for entry in self._entries], int)
        order = np.argsort(parts, kind="stable")
        first_of = np.unique(parts[order], return_index=True)[1]
        rank = np.arange(len(order)) - np.repeat(first_of, np.diff(np.append(first_of, len(order))))
        kept = np.bincount(parts, minlength=1)[parts[order]] >= 2 if len(parts) else np.empty(0, bool)
        order, rank = order[kept], rank[kept]
        if not len(order):
            return None
        meetings = [self._entries[index] for index in order]
        wire = np.unique(parts[order], return_inverse=True)[1]
        currents = np.zeros((len(system.part), int(rank.max())))
        leads = np.flatnonzero(rank == 0)[wire]
        for index, meeting in enumerate(meetings):
            if rank[index]:
                for other, sign in ((meeting, 1.0), (meetings[leads[index]], -1.0)):
                    np.add.at(currents[:, rank[index] - 1], system.name[other.nodes], sign * other.node_shares)
        volts = system.solve(currents)
        at_entry = np.stack([meeting.node_shares @ volts[meeting.nodes] for meeting in meetings])
        at_entry -= at_entry[leads]
        ohm = np.zeros((len(meetings), len(meetings)))
        for index in np.flatnonzero(rank):
            same = np.flatnonzero((wire == wire[index]) & (rank > 0))
            ohm[same, index] = at_entry[same, rank[index] - 1]
        part_wire = np.full(int(system.part.max()) + 1, -1)
        part_wire[parts[order]] = wire
        of_node = part_wire[system.part[system.name]]
        meshes = [self._mesh_flow(layer, mesh, volts[first:first + len(mesh.points)]) for layer, mesh, first in self.meshes]
        return Wires([self._entry(meeting, number) for meeting, number in zip(meetings, wire)], (ohm + ohm.T) / 2, rank - 1, meshes,
                     self._through_holes(volts), of_node[np.array(self._hole_ends, int).reshape(-1, 2)[:, 0]],
                     [of_node[mesh.triangles[:, 0] + first] for _, mesh, first in self.meshes])

    def _entry(self, meeting: _Meeting, wire: int) -> Entry:
        (columns, rows), first = self._cell_lists[meeting.layer]
        cells = columns[meeting.cells - first], rows[meeting.cells - first]
        x, y = self._copper.grid.centres
        at = float(meeting.cell_shares @ x[cells[0]]), float(meeting.cell_shares @ y[cells[1]])
        return Entry(meeting.layer, cells, meeting.cell_shares, at, meeting.reach, int(wire))

    def _refuse_open(self, drive: Drive, parts: np.ndarray) -> None:
        most = np.abs(drive.amperes).max(initial=0.0)
        groups = [np.flatnonzero(parts == part) for part in np.unique(parts)]
        if all(np.abs(drive.amperes[group].sum(axis=0)).max() <= _UNBALANCED * most for group in groups):
            return
        if len(groups) == 1:
            raise ValueError(f"the currents at the pads of {self._net.name} do not add up to zero")
        lone, other = sorted(groups, key=len)[:2]
        names = ", ".join(".".join(drive.pins[index]) for index in lone[:5])
        raise ValueError(f"the copper of {self._net.name} is open between {names} and {'.'.join(drive.pins[other[0]])}")

    def _mesh_flow(self, layer: str, mesh: Mesh, volts: np.ndarray) -> MeshFlow:
        corners = mesh.points[mesh.triangles]
        area = np.maximum(twice_areas(corners), 1e-12)
        signed = np.where(_cross(corners) < 0, -area, area)
        density = np.zeros((len(corners), 2, volts.shape[1]))
        for turn in range(3):
            one, other = corners[:, (turn + 1) % 3], corners[:, (turn + 2) % 3]
            slope = np.stack([one[:, 1] - other[:, 1], other[:, 0] - one[:, 0]], axis=1) / signed[:, None]
            density -= slope[:, :, None] * volts[mesh.triangles[:, turn]][:, None, :]
        return MeshFlow(layer, mesh, density / self._copper.sheet_ohm(layer), volts)


def track_henry(width: float, height: float) -> float:
    """Henry per mm of a track over a plane (E. Hammerstad and O. Jensen, IEEE MTT-S 1980, eq. 1)."""
    ratio = width / height
    factor = 6 + (2 * math.pi - 6) * math.exp(-((30.666 / ratio) ** 0.7528))
    return _HENRY_PER_MM * math.log(factor / ratio + math.hypot(1, 2 / ratio))


def _hole_henry(hole: Hole, stack: Stackup) -> float:
    """A straight tube on its own."""
    length = stack.layers[hole.lower][0] - stack.layers[hole.upper][0]
    return _HENRY_PER_MM * length * math.asinh(2 * length / hole.drill)


def _cross(corners: np.ndarray) -> np.ndarray:
    first, second = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
    return first[:, 0] * second[:, 1] - first[:, 1] * second[:, 0]


def twice_areas(corners: np.ndarray) -> np.ndarray:
    return np.abs(_cross(corners))
