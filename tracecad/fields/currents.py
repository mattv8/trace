"""All currents of a board: the resistive flow of every net, the parts that close the circuits, and the eddies in the planes."""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np
from scipy import sparse

from tracecad.sim.parasitics.stack import Stackup

from .board import Pin
from .conduction import Conductor, Copper, Drive, Flow, MeshFlow, Wires, twice_areas
from .induction import Eddies, Plane
from .loops import WiresOnGrid, between_holes, loops_through
from .raster import Grid, Sheet
from .response import Response, respond
from .sources import Moments, Nodes, Upright, along, inside_part, on_faces

_SMALL = 1e-4  # Share of a net's largest current that its patterns may miss.
_SMALL_EDDY = 1e-3  # The same for all currents together, where they drive eddies.
_MOST_EDDY = 16  # Patterns of current that drive eddies: as many as the data set holds.
_BROKEN = 0.5  # Share of a pour that lies deeper than 1 mm in it, below which it counts as broken up.
_MANY_ENTRIES = 128  # Connections between planes from which on broken pours take no part in the eddies.
_LEAST_PATH_MM = 1.0  # Way of a current in tracks between planes that matters for eddies.
_SLOWEST, _FASTEST = 2e3, 2 * math.pi * 1e9  # Rates in 1 / s between which eddies differ from their limits.


@dataclass(frozen=True)
class NetCurrents:
    """One net's patterns with their columns among all patterns."""

    net: str
    drive: Drive
    flow: Flow
    columns: slice


@dataclass
class Currents:
    """Patterns of current and how much of each flows at every sample.

    The first columns are the resistive flows of the nets, the others the eddies, which follow `eddy_course`. `into_wire` holds the current of each eddy
    loop at the entries of `wires`.
    """

    copper: Copper
    layers: list[str]
    planes: list[Plane]
    nets: list[NetCurrents]
    refused: dict[str, str]
    coefficients: np.ndarray
    parts: list[Moments]
    leads: Upright
    eddies: Eddies | None = None
    response: Response | None = None
    eddy_course: np.ndarray | None = None
    undriven: float = 0.0
    resistive_pours: list[str] = field(default_factory=list)
    into_wire: sparse.csr_array | None = None
    wires: dict[str, Wires] = field(default_factory=dict)
    on_grid: list[WiresOnGrid] = field(default_factory=list)

    @property
    def resistive(self) -> int:
        """The number of patterns that are resistive flows."""
        return sum(net.columns.stop - net.columns.start for net in self.nets)

    def on_planes(self, mixing: np.ndarray) -> np.ndarray:
        """Amperes through the faces [mixture, x or y, plane, i, j] for mixtures [pattern, mixture] of all patterns."""
        nx, ny = self.copper.grid.size
        result = np.zeros((mixing.shape[1], 2, len(self.planes), nx + 1, ny + 1), np.float32)
        for net in self.nets:
            for flow in net.flow.planes:
                volts = np.zeros((mixing.shape[1], nx, ny), np.float32)
                volts[:, flow.cells[0], flow.cells[1]] = (flow.volts @ mixing[net.columns]).T
                index = self.layers.index(flow.layer)
                own = np.zeros((nx, ny), bool)
                own[flow.cells] = True
                self._add_faces(result[:, :, index], volts, own, self.planes[index])
        if self.eddies and mixing.shape[0] > self.resistive:
            shapes = self.response.shapes @ mixing[self.resistive:]
            for number, shape in enumerate(shapes.T):
                result[number] += self.eddies.currents(shape)
        return result

    @staticmethod
    def _add_faces(faces: np.ndarray, volts: np.ndarray, own: np.ndarray, plane: Plane) -> None:
        siemens = 1 / plane.sheet_ohm
        x, y = plane.copper.open_x[1:-1] * (own[:-1] & own[1:]), plane.copper.open_y[:, 1:-1] * (own[:, :-1] & own[:, 1:])
        faces[:, 0, 1:-1, :-1] += (volts[:, :-1] - volts[:, 1:]) * x * siemens
        faces[:, 1, :-1, 1:-1] += (volts[:, :, :-1] - volts[:, :, 1:]) * y * siemens

    def off_planes(self, net: NetCurrents, mixing: np.ndarray) -> tuple[list[np.ndarray], np.ndarray]:
        """Densities in A / mm for every mesh of a net [triangle, x or y, mixture], and amperes in its holes [hole, mixture]."""
        densities = [mesh.density @ mixing[net.columns] for mesh in net.flow.meshes]
        holes = net.flow.hole_amperes @ mixing[net.columns]
        if net.net in self.wires and mixing.shape[0] > self.resistive:
            wires = self.wires[net.net]
            loops = self.response.shapes[-self.into_wire.shape[1]:] @ mixing[self.resistive:]
            entries = (self.into_wire @ loops)[self._entries_of(net.net)]
            for index, entry in enumerate(wires.entries):
                column = wires.column[index]
                if column < 0:
                    continue
                own = wires.hole_wire == entry.wire
                holes[own] += wires.hole_amperes[own, column][:, None] * entries[index]
                for mesh, density, wire in zip(wires.meshes, densities, wires.triangle_wires):
                    density[wire == entry.wire] += mesh.density[wire == entry.wire][:, :, column, None] * entries[index]
        return densities, holes

    def sources(self, mixing: np.ndarray) -> tuple[list[Moments], Upright]:
        """Everything that carries current, for mixtures [pattern, mixture] of all patterns."""
        grid, stack, resistive = self.copper.grid, self.copper.board.stack, mixing[:self.resistive]
        meshes, at, spans, amperes = [], [self.leads.at], [self.leads.depths], [self.leads.amperes @ resistive]
        for net in self.nets:
            densities, holes = self.off_planes(net, mixing)
            meshes += list(zip(net.flow.meshes, densities))
            if net.flow.holes:
                at.append(np.array([hole.at for hole in net.flow.holes]))
                spans.append(np.array([(stack.middle(hole.upper), stack.middle(hole.lower)) for hole in net.flow.holes]))
                amperes.append(holes)
        pieces = mesh_moments(self.copper, meshes, grid.pitch / 2)
        pieces += [Moments(part.depth, part.at, part.amperes_mm @ resistive.astype(np.float32)) for part in self.parts]
        pieces += _inside_contacts(self.nets, stack, mixing)
        faces = self.on_planes(mixing) if self.planes else np.empty((0,))
        for index, plane in enumerate(self.planes):
            pieces.append(_face_moments(grid, plane.depth, faces[:, :, index]))
        return pieces, Upright(np.concatenate(at), np.concatenate(spans), np.concatenate(amperes))

    def _entries_of(self, net: str) -> slice:
        first = 0
        for name, wires in self.wires.items():
            if name == net:
                return slice(first, first + len(wires.entries))
            first += len(wires.entries)
        raise KeyError(net)


def patterns_of(amperes: np.ndarray, share: float, most: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Rows of currents as a few columns times their course, the strongest first. Complex ones share real columns."""
    real = np.concatenate([amperes.real, amperes.imag], axis=1) if np.iscomplexobj(amperes) else amperes
    left, _sizes, _ = np.linalg.svd(real, full_matrices=False)
    # Every sample of what is left out stays below this share of the largest current.
    course = left.T @ amperes
    peak = np.abs(amperes).max(initial=0.0)
    kept = np.flatnonzero(np.abs(course).max(axis=1, initial=0.0) > share * peak) if peak else np.empty(0, int)
    count = min(int(kept.max()) + 1 if len(kept) else 0, len(course) if most is None else most)
    return left[:, :count], course[:count]


def resistive_flows(copper: Copper, amperes: Mapping[str, Mapping[Pin, np.ndarray]], joined: Sequence[tuple[Pin, ...]],
                    progress: Callable[[float], None] = lambda share: None) -> tuple[list[NetCurrents], np.ndarray, dict[str, str]]:
    """The flow of every net from the current at its pads. A net without a solution is named with the reason."""
    nets, courses, refused, count = [], [], {}, 0
    for number, (name, currents) in enumerate(amperes.items()):
        progress(number / len(amperes))
        pins = tuple(currents)
        columns, course = patterns_of(np.stack(list(currents.values())), _SMALL)
        if not len(course):
            continue
        drive = Drive(pins, columns, tuple(group for group in joined if len(group) > 1 and set(group) <= set(pins)))
        try:
            flow = copper.conduct(name, drive)
        except ValueError as problem:
            refused[name] = str(problem)
            continue
        nets.append(NetCurrents(name, drive, flow, slice(count, count + len(course))))
        courses.append(course)
        count += len(course)
    samples = len(next(iter(next(iter(amperes.values())).values()))) if amperes else 0
    return nets, np.concatenate(courses) if courses else np.zeros((0, samples)), refused


def closing_parts(copper: Copper, nets: Sequence[NetCurrents], step: float, count: int) -> tuple[list[Moments], Upright]:
    """Current inside every part for `count` patterns, as flat connections between its pads at the height of their copper."""
    pads: dict[str, list[tuple[np.ndarray, str, np.ndarray]]] = {}
    for net in nets:
        for index, pin in enumerate(net.drive.pins):
            pad, amperes = copper.board.nets[net.net].pads[pin], np.zeros(count)
            amperes[net.columns] = net.drive.amperes[index]
            pads.setdefault(pin[0], []).append((np.array(pad.at), pad.layers[0], amperes))
    depth_of = copper.board.stack.middle
    by_depth: dict[float, list[tuple[np.ndarray, np.ndarray, np.ndarray]]] = {}
    at, spans, leads = [], [], []
    for part in pads.values():
        side, middle = depth_of(part[0][1]), np.mean([place for place, _, _ in part], axis=0)
        for place, layer, current in part:
            # Current into the copper leaves the part.
            by_depth.setdefault(side, []).append((middle, place, current))
            if depth_of(layer) != side:
                at.append(place)
                spans.append((side, depth_of(layer)))
                leads.append(current)
    moments = [inside_part(np.array(starts), np.array(ends), np.array(amperes), step, side)
               for side, ways in by_depth.items() for starts, ends, amperes in [zip(*ways)]]
    return moments, Upright(np.array(at).reshape(-1, 2), np.array(spans).reshape(-1, 2), np.array(leads).reshape(len(leads), count))


def mesh_moments(copper: Copper, meshes: Sequence[tuple[MeshFlow, np.ndarray]], step: float) -> list[Moments]:
    """Currents on triangles as pieces, layer by layer. Even stretches are divided along their length."""
    by_layer: dict[str, list[tuple[np.ndarray, np.ndarray]]] = {}
    for flow, density in meshes:
        mesh, first = flow.mesh, flow.mesh.first_strip_triangle
        stretched = np.zeros(len(mesh.triangles), bool)
        stretched[first:first + 2 * len(mesh.strips)] = True
        corners = mesh.points[mesh.triangles[~stretched]]
        area = twice_areas(corners) / 2
        flowing = np.abs(density[~stretched]).max(axis=(1, 2)) > 0
        pieces = by_layer.setdefault(flow.layer, [])
        pieces.append((corners.mean(axis=1)[flowing], (density[~stretched] * area[:, None, None])[flowing]))
        if mesh.strips:
            on_strip = density[first:first + len(mesh.strips)]
            along_strip = np.array([(strip.end - strip.start) / strip.length for strip in mesh.strips])
            widths = np.array([strip.width for strip in mesh.strips])
            amperes = np.einsum("nij,ni->nj", on_strip, along_strip) * widths[:, None]
            strips = along(np.array([strip.start for strip in mesh.strips]), np.array([strip.end for strip in mesh.strips]), widths, amperes, step, 0.0)
            pieces.append((strips.at, strips.amperes_mm))
    return [Moments(copper.board.stack.middle(layer), *(np.concatenate(parts) for parts in zip(*pieces))) for layer, pieces in by_layer.items()]


def currents_of(copper: Copper, amperes: Mapping[str, Mapping[Pin, np.ndarray]], joined: Sequence[tuple[Pin, ...]],
                rates: tuple[float, float] | None, progress: Callable[[str, float], None]) -> Currents:
    """Every current for given ones at the pads of each net. Without `rates` the currents are steady and cause no eddies."""
    nets, courses, refused = resistive_flows(copper, amperes, joined, lambda share: progress("Current in tracks and planes", share))
    parts, leads = closing_parts(copper, nets, copper.grid.pitch / 2, len(courses))
    result = Currents(copper, list(copper.sheets), [], nets, refused, courses, parts, leads)
    result.planes = [_plane(copper, layer) for layer in result.layers]
    if rates and copper.sheets and nets:
        _add_eddies(result, rates, lambda share: progress("Return current under the tracks", share))
    return result


def _inside_contacts(nets: Sequence[NetCurrents], stack: Stackup, mixing: np.ndarray) -> list[Moments]:
    by_layer: dict[str, list[tuple[np.ndarray, np.ndarray]]] = {}
    for net in nets:
        for piece in net.flow.inside:
            by_layer.setdefault(piece.layer, []).append((piece.at, piece.amperes_mm.astype(np.float32) @ mixing[net.columns].astype(np.float32)))
    return [Moments(stack.middle(layer), *(np.concatenate(parts) for parts in zip(*pieces))) for layer, pieces in by_layer.items()]


def _face_moments(grid: Grid, depth: float, faces: np.ndarray) -> Moments:
    """Amperes through faces [pattern, x or y, i, j] as pieces of current at their middles."""
    places, values = [], []
    for axis in (0, 1):
        i, j = np.nonzero(np.abs(faces[:, axis]).max(axis=0) > 0)
        places.append(np.stack([i + 0.5 * axis, j + 0.5 * (1 - axis)], axis=1) * grid.pitch + grid.origin)
        vectors = np.zeros((len(i), 2, len(faces)), np.float32)
        vectors[:, axis] = faces[:, axis, i, j].T * grid.pitch
        values.append(vectors)
    return Moments(depth, np.concatenate(places), np.concatenate(values))


def depths_of(copper: Copper) -> dict[str, float]:
    stack = copper.board.stack
    return {name: stack.middle(name) for name in stack.names}


def _plane(copper: Copper, layer: str) -> Plane:
    nx, ny = copper.grid.size
    empty = Sheet((), np.zeros((nx, ny), np.int16), np.zeros((nx + 1, ny), np.float32), np.zeros((nx, ny + 1), np.float32))
    stack = copper.board.stack
    return Plane(copper.sheets.get(layer, empty), stack.middle(layer), stack.layers[layer][1], copper.sheet_ohm(layer))


def _add_eddies(currents: Currents, rates: tuple[float, float], progress: Callable[[float], None]) -> None:
    copper, grid = currents.copper, currents.copper.grid
    found = {}
    for name in dict.fromkeys(name for name, _ in copper.planes):
        if (wires := Conductor(copper, copper.board.nets[name]).wires()) is not None:
            found[name] = wires
    if sum(len(wires.entries) for wires in found.values()) > _MANY_ENTRIES:
        currents.resistive_pours = _broken_pours(copper)
        found = {name: rest for name, wires in found.items() if (rest := wires.without(set(currents.resistive_pours)))}
    used = {*copper.sheets, *(mesh.layer for wires in found.values() for mesh in wires.meshes if _reach(mesh) > _LEAST_PATH_MM)}
    currents.layers = [layer for layer in copper.board.stack.names if layer in used]
    currents.planes = [_plane(copper, layer) for layer in currents.layers]
    on_grid = [WiresOnGrid(wires, copper.holes(name), _on_grid(currents, wires)) for name, wires in found.items()]
    loops = loops_through(grid, currents.planes, currents.layers, depths_of(copper), on_grid)
    if loops:
        currents.wires, currents.into_wire, currents.on_grid = found, loops[1], on_grid
    eddies = Eddies(grid, currents.planes, loops[0] if loops else None, {currents.layers.index(layer) for layer in currents.resistive_pours})
    turn, currents.eddy_course = patterns_of(currents.coefficients, _SMALL_EDDY, _MOST_EDDY)
    left = currents.coefficients - turn @ currents.eddy_course
    currents.undriven = float(np.abs(left).max(initial=0.0) / np.abs(currents.coefficients).max())
    linked = linked_by(currents, eddies, turn)
    lowest, highest = max(rates[0], _SLOWEST), min(max(rates[1], 10 * _SLOWEST), _FASTEST)
    currents.eddies, currents.response = eddies, respond(eddies, linked, min(lowest, highest / 10), highest, progress)


def _broken_pours(copper: Copper) -> list[str]:
    """Layers whose pours are cut into strips and islands, if other layers have whole planes."""
    whole = {}
    for layer in copper.sheets:
        areas = [area for (_, at), area in copper.planes.items() if at == layer]
        whole[layer] = sum(area.buffer(-1.0).area for area in areas) / sum(area.area for area in areas) >= _BROKEN
    return [layer for layer, is_whole in whole.items() if not is_whole] if any(whole.values()) else []


def _reach(mesh: MeshFlow) -> float:
    """The longest way in mm that a wire's current takes on one layer."""
    corners = mesh.mesh.points[mesh.mesh.triangles]
    return float(np.einsum("nij,n->ij", np.abs(mesh.density), twice_areas(corners) / 2).max(initial=0.0))


def _on_grid(currents: Currents, wires: Wires) -> sparse.csr_array:
    """The flow in tracks and small pours for one ampere into every entry, through the faces of the grid."""
    copper, parts = currents.copper, []
    for mesh, wire_of in zip(wires.meshes, wires.triangle_wires):
        if mesh.layer not in currents.layers:
            continue
        corners = mesh.mesh.points[mesh.mesh.triangles]
        area = twice_areas(corners) / 2
        for index, entry in enumerate(wires.entries):
            own = np.flatnonzero(wire_of == entry.wire)
            if wires.column[index] >= 0 and len(own):
                parts.append((currents.layers.index(mesh.layer), index, *_divided(corners[own], mesh.density[own, :, wires.column[index]] * area[own, None], copper.grid.pitch)))
    planes, columns, at, vectors = zip(*parts) if parts else ((), (), (), ())
    sizes = [len(places) for places in at]
    return on_faces(copper.grid, len(currents.planes), np.repeat(planes, sizes).astype(int), np.concatenate([np.empty((0, 2)), *at]),
                    np.concatenate([np.empty((0, 2)), *vectors]), np.repeat(columns, sizes).astype(int), len(wires.entries))


def _divided(corners: np.ndarray, vectors: np.ndarray, step: float) -> tuple[np.ndarray, np.ndarray]:
    """Long triangles as several points of equal area."""
    length = np.linalg.norm(corners - np.roll(corners, 1, axis=1), axis=2).max(axis=1)
    parts = np.maximum(np.ceil(length / step), 1).astype(int)
    owner = np.repeat(np.arange(len(corners)), parts**2)
    number = np.arange(len(owner)) - np.repeat(np.cumsum(parts**2) - parts**2, parts**2)
    # Uniform points of a square, folded onto the triangle.
    u, v = (number // parts[owner] + 0.5) / parts[owner], (number % parts[owner] + 0.5) / parts[owner]
    folded = u + v > 1
    u, v = np.where(folded, 1 - u, u), np.where(folded, 1 - v, v)
    a, b, c = (corners[owner, k] for k in range(3))
    return a + u[:, None] * (b - a) + v[:, None] * (c - a), vectors[owner] / (parts[owner] ** 2)[:, None]


def linked_by(currents: Currents, eddies: Eddies, turn: np.ndarray) -> np.ndarray:
    """Flux through the unknown currents from the resistive flows, for each column of `turn`."""
    copper, nodes = currents.copper, Nodes(currents.copper.grid)
    meshes = [(mesh, mesh.density @ turn[net.columns]) for net in currents.nets for mesh in net.flow.meshes]
    pieces = mesh_moments(copper, meshes, copper.grid.pitch / 2)
    pieces += [Moments(part.depth, part.at, part.amperes_mm @ turn.astype(np.float32)) for part in currents.parts]
    pieces += _inside_contacts(currents.nets, copper.board.stack, turn)
    outer = nodes.flux(pieces, [plane.depth for plane in currents.planes]) if pieces else [0.0] * turn.shape[1]
    linked = np.stack([eddies.linked(eddies.flux(own) + other) for own, other in zip(currents.on_planes(turn), outer)], axis=1)
    if on_grid := currents.on_grid:
        holes = [hole for net in on_grid for hole in net.holes]
        names = [name for name in currents.wires for _ in copper.holes(name)]
        amperes = np.zeros((len(holes), turn.shape[1]))
        for net in currents.nets:
            own = [index for index, name in enumerate(names) if name == net.net]
            if own:
                amperes[own] = net.flow.hole_amperes @ turn[net.columns]
        inductance = between_holes(holes, depths_of(copper))
        through = eddies.loops.through_holes
        linked[-through.shape[1]:] += through.T @ inductance @ amperes
    return linked
