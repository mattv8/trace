"""Loops of current through stitching vias and tracks that lie parallel to a plane.

At direct current the resistive solution already splits the current among them. A changing current adds one unknown per
independent loop: up one connection, along one plane, down another and back. On the planes each loop starts from a short
resistive path between both connections; the stream function corrects its spread.
"""

import itertools
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from scipy import sparse
from scipy.sparse import linalg
from scipy.sparse.csgraph import (
    breadth_first_order,
    connected_components,
    minimum_spanning_tree,
)

from .conduction import Entry, Hole, Wires
from .induction import MU0_PER_MM, Loops, Plane
from .raster import Grid, Sheet

_WINDOW_MM = 1.5  # Least copper around both connections in which their path spreads.
_FAR = 4.0  # Board diagonals that stand for a far return in the estimate.
_OWN_H_PER_MM = 5e-10  # Of a track, for the estimate.


@dataclass(frozen=True)
class _Link:
    """Two entries that one wire joins, and the pieces of planes they lie on."""

    first: int
    second: int
    islands: tuple[int, int]
    at: tuple[float, float]


@dataclass(frozen=True)
class WiresOnGrid:
    """`moments` holds the amperes that one ampere through each entry sends through the faces, off the planes' own copper."""

    wires: Wires
    holes: list[Hole]
    moments: sparse.csr_array


def loops_through(grid: Grid, planes: Sequence[Plane], layers: Sequence[str], depths: Mapping[str, float],
                  nets: list[WiresOnGrid]) -> tuple[Loops, sparse.csr_array] | None:
    """All independent loops, and the current into the wire at every entry for one ampere in each loop."""
    entries = [entry for net in nets for entry in net.wires.entries]
    if not entries:
        return None
    islands = _Islands(grid, planes, layers)
    place = np.array([islands.of(entry) for entry in entries])
    links = [link for wire in _by_wire(nets) for link in _links(wire, entries, place, layers)]
    cycles = list(_cycles(links))
    if not cycles:
        return None
    into_wire = np.zeros((len(entries), len(cycles)))
    through_link = np.zeros((len(links), len(cycles)))
    columns = []
    for number, cycle in enumerate(cycles):
        parts = []
        for step, (link, sign) in enumerate(cycle):
            enter, leave = (links[link].first, links[link].second)[::sign]
            into_wire[enter, number] += 1
            into_wire[leave, number] -= 1
            through_link[link, number] += sign
            following, turn = cycle[(step + 1) % len(cycle)]
            parts.append(islands.path(entries[leave], entries[(links[following].first, links[following].second)[::turn][0]]))
        faces, amperes = (np.concatenate(values) for values in zip(*parts))
        columns.append(sparse.csc_array((amperes, (faces, np.zeros(len(faces), int))), shape=(islands.faces, 1)))
    paths = sparse.csr_array(sparse.hstack(columns), dtype=np.float32)
    into_wire = sparse.csr_array(into_wire)
    ohm = sparse.block_diag([sparse.coo_array(net.wires.ohm) for net in nets])
    resistance = (into_wire.T @ ohm @ into_wire).toarray()
    moments = sparse.csr_array(sparse.hstack([net.moments for net in nets]) @ into_wire, dtype=np.float32)
    upright = sparse.block_diag([sparse.coo_array(_through_holes(net.wires)) for net in nets]) @ into_wire.toarray()
    holes = [hole for net in nets for hole in net.holes]
    inductance = upright.T @ between_holes(holes, depths) @ upright
    estimate = _estimate(grid, planes, layers, entries, links, into_wire.toarray(), through_link, resistance)
    return Loops(paths, moments, upright, resistance, inductance, estimate), into_wire


def _by_wire(nets: list[WiresOnGrid]) -> Iterator[list[int]]:
    first = 0
    for net in nets:
        numbers = np.array([entry.wire for entry in net.wires.entries])
        for wire in np.unique(numbers):
            yield [int(index) + first for index in np.flatnonzero(numbers == wire)]
        first += len(numbers)


def _through_holes(wires: Wires) -> np.ndarray:
    """Amperes in every hole for one ampere into each entry."""
    result = np.zeros((len(wires.hole_wire), len(wires.entries)))
    for index, entry in enumerate(wires.entries):
        if wires.column[index] >= 0:
            own = wires.hole_wire == entry.wire
            result[own, index] = wires.hole_amperes[own, wires.column[index]]
    return result


def _links(wire: list[int], entries: list[Entry], place: np.ndarray, layers: Sequence[str]) -> list[_Link]:
    """The shortest tree over a wire's entries."""
    at = np.array([(*entries[index].at, 0.01 * layers.index(entries[index].layer)) for index in wire])
    return [_Link(wire[one], wire[other], (int(place[wire[one]]), int(place[wire[other]])),
                  tuple((at[one] + at[other])[:2] / 2)) for one, other in _tree(at)]


def _tree(at: np.ndarray) -> list[tuple[int, int]]:
    if len(at) < 2:
        return []
    distance = np.linalg.norm(at[:, None] - at[None], axis=2) + 1e-6
    tree = minimum_spanning_tree(sparse.csr_array(np.triu(distance, 1))).tocoo()
    return list(zip(tree.row.tolist(), tree.col.tolist()))


def _cycles(links: list[_Link]) -> Iterator[list[tuple[int, int]]]:
    """Independent cycles as links with the direction in which each is passed."""
    pairs: dict[tuple[int, int], list[int]] = {}
    for index, link in enumerate(links):
        if link.islands[0] == link.islands[1]:
            yield [(index, 1)]
        else:
            pairs.setdefault(tuple(sorted(link.islands)), []).append(index)

    def passed(index: int, start: int) -> tuple[int, int]:
        return index, 1 if links[index].islands[0] == start else -1

    for (start, end), parallel in pairs.items():
        for one, other in _tree(np.array([links[index].at for index in parallel])):
            yield [passed(parallel[one], start), passed(parallel[other], end)]
    names = sorted({island for pair in pairs for island in pair})
    ends = np.array([[names.index(island) for island in pair] for pair in pairs], int).reshape(-1, 2)
    graph = sparse.csr_array((np.ones(len(ends)), tuple(ends.T)), shape=(len(names),) * 2)
    tree = minimum_spanning_tree(graph).tocoo()
    kept = {(int(one), int(other)) for one, other in zip(tree.row, tree.col)}
    parent = np.full(len(names), -1)
    for part in range(connected_components(graph, directed=False)[0]):
        root = int(np.flatnonzero(connected_components(graph, directed=False)[1] == part)[0])
        order, before = breadth_first_order(tree.tocsr(), root, directed=False)
        parent[order[1:]] = before[order[1:]]

    def to_root(node: int) -> list[int]:
        way = [node]
        while parent[way[-1]] >= 0:
            way.append(int(parent[way[-1]]))
        return way

    for (one, other), pair in zip(ends.tolist(), pairs):
        if (one, other) in kept:
            continue
        there, back = to_root(other), to_root(one)
        while len(there) > 1 and len(back) > 1 and there[-2] == back[-2]:
            there.pop()
            back.pop()
        way = [*there, *back[-2::-1]]
        steps = [(names[a], names[b]) for a, b in itertools.pairwise(way)]
        yield [passed(pairs[pair][0], names[one]), *(passed(pairs[tuple(sorted(step))][0], step[0]) for step in steps)]


class _Islands:
    """Connected copper on each plane, and short resistive paths in it."""

    def __init__(self, grid: Grid, planes: Sequence[Plane], layers: Sequence[str]):
        nx, ny = grid.size
        self._grid, self._sheets, self._layers = grid, [plane.copper for plane in planes], list(layers)
        self.faces = 2 * len(planes) * (nx + 1) * (ny + 1)
        self._number, count = [], 0
        for copper in self._sheets:
            names = _connected(copper)
            self._number.append(np.where(copper.label > 0, names + count, -1))
            count += int(names.max()) + 1

    def of(self, entry: Entry) -> int:
        """The island with most of an entry's current."""
        numbers = self._number[self._layers.index(entry.layer)][entry.cells]
        return int(numbers[np.argmax(entry.shares)])

    def path(self, source: Entry, sink: Entry) -> tuple[np.ndarray, np.ndarray]:
        """Faces and amperes of one ampere from one entry to another in the same plane."""
        index = self._layers.index(source.layer)
        copper, number, island = self._sheets[index], self._number[index], self.of(source)
        if source is sink:
            return np.empty(0, int), np.empty(0)
        ends = [(tuple(axis[number[entry.cells] == island] for axis in entry.cells), entry.shares[number[entry.cells] == island])
                for entry in (source, sink)]
        margin = math.ceil(max(_WINDOW_MM, math.dist(source.at, sink.at) / 2) / self._grid.pitch)
        while True:
            low = [max(0, min(cells[axis].min() for cells, _ in ends) - margin) for axis in (0, 1)]
            high = [min(self._grid.size[axis], max(cells[axis].max() for cells, _ in ends) + margin + 1) for axis in (0, 1)]
            if (found := self._within(copper, number == island, low, high, ends)) is not None:
                faces, axis, i, j, amperes = found
                nx, ny = self._grid.size
                return np.ravel_multi_index((axis, np.full(faces, index), i, j), (2, len(self._sheets), nx + 1, ny + 1)), amperes
            margin *= 3

    @staticmethod
    def _within(copper: Sheet, own: np.ndarray, low: list[int], high: list[int], ends: list) -> tuple | None:
        window = np.s_[low[0]:high[0], low[1]:high[1]]
        kept = own[window]
        name = np.where(kept, np.cumsum(kept).reshape(kept.shape) - 1, -1)
        sides = [(name[:-1], name[1:], copper.open_x[low[0] + 1:high[0], low[1]:high[1]], (low[0] + 1, low[1])),
                 (name[:, :-1], name[:, 1:], copper.open_y[low[0]:high[0], low[1] + 1:high[1]], (low[0], low[1] + 1))]
        links = []
        for axis, (one, other, share, start) in enumerate(sides):
            i, j = np.nonzero((share > 0) & (one >= 0) & (other >= 0))
            links.append((np.full(len(i), axis), i + start[0], j + start[1], one[i, j], other[i, j], share[i, j]))
        axis, i, j, one, other, share = (np.concatenate(parts) for parts in zip(*links))
        count = int(kept.sum())
        half = sparse.coo_array((share.astype(float), (one, other)), shape=(count, count)).tocsr()
        joined = sparse.csr_array(half + half.T)
        _, part = connected_components(joined, directed=False)
        nodes = [name[cells[0] - low[0], cells[1] - low[1]] for cells, _ in ends]
        reached = part[np.concatenate(nodes)]
        if (reached != reached[0]).any():
            return None
        currents = np.zeros(count)
        for node, (_, shares), sign in zip(nodes, ends, (1, -1)):
            np.add.at(currents, node, sign * shares / shares.sum())
        used = np.flatnonzero(part == reached[0])[1:]
        matrix = sparse.csr_array(sparse.diags_array(np.asarray(joined.sum(axis=1)).ravel()) - joined)
        volts = np.zeros(count)
        volts[used] = linalg.spsolve(sparse.csc_array(matrix[used][:, used]), currents[used], permc_spec="MMD_AT_PLUS_A")
        amperes = (volts[one] - volts[other]) * share
        flows = np.abs(amperes) > 1e-9
        return int(flows.sum()), axis[flows], i[flows], j[flows], amperes[flows]


def _connected(copper: Sheet) -> np.ndarray:
    nx, ny = copper.label.shape
    cell = np.arange(nx * ny).reshape(nx, ny)
    x, y = copper.open_x[1:-1] > 0, copper.open_y[:, 1:-1] > 0
    one = np.concatenate([cell[:-1][x], cell[:, :-1][y]])
    other = np.concatenate([cell[1:][x], cell[:, 1:][y]])
    links = sparse.coo_array((np.ones(len(one), np.int8), (one, other)), shape=(cell.size, cell.size))
    return connected_components(links, directed=False)[1].reshape(nx, ny)


def between_holes(holes: list[Hole], depths: Mapping[str, float]) -> np.ndarray:
    """Henry between the barrels of holes, as thin tubes. `depths` holds the middle of every copper layer."""
    at = np.array([hole.at for hole in holes]).reshape(-1, 2)
    span = np.array([[depths[hole.upper], depths[hole.lower]] for hole in holes]).reshape(-1, 2)
    radius = np.array([hole.drill / 2 for hole in holes])
    distance = np.linalg.norm(at[:, None] - at[None], axis=2)
    distance = np.maximum(distance, np.maximum(radius[:, None], radius[None]))

    def twice(offset: np.ndarray) -> np.ndarray:
        return offset * np.arcsinh(offset / distance) - np.sqrt(offset**2 + distance**2)

    (a, b), (c, d) = span.T[:, :, None], span.T[:, None, :]
    return MU0_PER_MM / (4 * math.pi) * (twice(b - c) - twice(b - d) - twice(a - c) + twice(a - d))


def _estimate(grid: Grid, planes: Sequence[Plane], layers: Sequence[str], entries: list[Entry], links: list[_Link],
              into_wire: np.ndarray, through_link: np.ndarray, resistance: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Loops between wide planes: the current spreads evenly around every connection, and the field stays between them."""
    far = _FAR * grid.pitch * math.hypot(*grid.size)

    def spread(at: np.ndarray, reach: np.ndarray, same: np.ndarray) -> np.ndarray:
        distance = np.linalg.norm(at[:, None] - at[None], axis=2)
        distance = np.maximum(distance, np.sqrt(reach[:, None] * reach[None]))
        return np.where(same, np.log(far / distance), 0.0) / (2 * math.pi)

    layer = np.array([layers.index(entry.layer) for entry in entries])
    reach = np.array([max(entry.reach, grid.pitch / 4) for entry in entries])
    sheet_ohm = np.array([planes[index].sheet_ohm for index in layer])
    at_entries = np.array([entry.at for entry in entries])
    ohm = resistance + into_wire.T @ (sheet_ohm[:, None] * spread(at_entries, reach, layer[:, None] == layer[None])) @ into_wire
    depth = np.array([plane.depth for plane in planes])
    pair = np.array([link.islands for link in links])
    pair.sort(axis=1)
    height = np.array([abs(depth[layer[link.first]] - depth[layer[link.second]]) for link in links])
    same = (pair[:, None] == pair[None]).all(axis=2) & (height > 0)[:, None]
    link_reach = np.array([(reach[link.first] + reach[link.second]) / 2 for link in links])
    henry = MU0_PER_MM * np.sqrt(height[:, None] * height[None]) * spread(np.array([link.at for link in links]), link_reach, same)
    henry += np.diag([_OWN_H_PER_MM * math.dist(entries[link.first].at, entries[link.second].at) + 1e-14 for link in links])
    henry = through_link.T @ henry @ through_link
    return ohm + 1e-9 * np.eye(len(ohm)) * np.trace(ohm) / len(ohm), henry
