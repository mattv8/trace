"""The copper off the grid as the data set stores it: triangles with values at their corners.

The calculation has one density per triangle, and more triangles than a file has room for. A picture gets the corner values that
come closest to the calculation over all of its area, without leaving the range of the calculation around any corner. If the
calculation's own triangles do not fit, every net gets on every layer as many as its current needs: the fewest at first, and more
where the picture is furthest off.
"""

import heapq
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import cached_property

import numpy as np
import shapely
from scipy import sparse
from scipy.sparse.linalg import splu
from scipy.spatial import cKDTree

from .conduction import twice_areas
from .crew import side_by_side
from .dataset import as_stored
from .mesh import Mesh

GOOD = 0.05  # Difference from the calculation from which on more triangles are not worth their room.
_ANCHOR = 1e-3  # Weight of the mean around every corner in the fit, against that of a usual triangle.
_FLAT_MM2 = 1e-9
_SOON = 4  # Pieces whose next mesh is drawn side by side.
_AT_ONCE = 32  # Moments, to bound the memory.
_TINY = 1e-30
# Places in a triangle that fit integrals of the fourth degree, with their shares of the area (D. A. Dunavant, 1985).
_NEAR, _FAR = 0.445948490915965, 0.091576213509771
_FITTED = np.array([(a, a, 1 - 2 * a) for a in (_NEAR, _FAR)] + [(a, 1 - 2 * a, a) for a in (_NEAR, _FAR)] + [(1 - 2 * a, a, a) for a in (_NEAR, _FAR)])
_FITTED_SHARES = np.tile([0.223381589678011, 0.109951743655322], 3)
_SIDES = np.array([(1, 1, 0), (0, 1, 1), (1, 0, 1)]) / 2  # Their middles, with a third of the area each, fit integrals of squares.
_ROUNDING = 0.01  # Share of a net's drop that 16 bits may miss.
_TRIANGLE_BYTES, _PLACE_BYTES = 6, 4


@dataclass(frozen=True)
class Piece:
    """The copper of one net on one layer.

    `density` [triangle, x or y, pattern] and `volts` [vertex, pattern] belong to the calculation's mesh. No corner may leave the
    range around it at the moments of `course` [pattern, moment], and none may exceed `highest` at those of `counted`.
    `strongest` weighs the patterns for the moment that counts, or is None if the current does not matter. `volt_course` does so
    for voltages at some moments, and `drop` is what their errors are measured against.
    """

    net: str
    layer: str
    mesh: Mesh
    density: np.ndarray | None
    volts: np.ndarray
    course: np.ndarray
    counted: np.ndarray
    highest: float
    strongest: np.ndarray | None
    volt_course: np.ndarray
    drop: float

    @cached_property
    def is_precise(self) -> bool:
        """Whether its voltages need 32 bits: 16 would round away too much of the drop."""
        return float(rounding(self.volts, self.volt_course).max(initial=0.0)) > _ROUNDING * self.drop


def rounding(values: np.ndarray, course: np.ndarray) -> np.ndarray:
    """The most that 16 bits per pattern can change values [place, pattern] at every moment of a course."""
    return np.abs(values).max(axis=0, initial=0.0) / 32767 / 2 @ np.abs(course)


@dataclass(frozen=True)
class Drawn:
    """A piece on some mesh, with values at its vertices, and how far it is off: the density as painted, as a root mean square over
    the area, or the voltage at its worst place and moment, whichever is worse."""

    mesh: Mesh
    density: np.ndarray | None
    volts: np.ndarray
    error: float


@dataclass
class Drawing:
    """`meshes` gives the triangles of a net by layer, from the coarsest level on. The last level is the calculation's own."""

    pieces: Sequence[Piece]
    meshes: Callable[[str, int], dict[str, Mesh]]
    levels: int

    def size(self, piece: Piece, mesh: Mesh, patterns: int | None = None) -> int:
        """Bytes of a piece on a mesh, with no more than so many patterns."""
        currents, volts = (min(count, patterns or count) for count in (len(piece.course), piece.volts.shape[1]))
        return (4 * currents + (4 if piece.is_precise else 2) * volts + _PLACE_BYTES) * len(mesh.points) + _TRIANGLE_BYTES * len(mesh.triangles)

    def least_bytes(self, patterns: int | None = None) -> int:
        """Room for the fewest triangles that draw all copper."""
        return sum(self.size(piece, self._mesh(index, 0), patterns) for index, piece in enumerate(self.pieces))

    def within(self, most_bytes: float) -> tuple[list[Drawn], bool]:
        """All pieces, and whether some have fewer triangles than the calculation."""
        last = self.levels - 1
        if sum(self.size(piece, piece.mesh) for piece in self.pieces) <= most_bytes:
            return list(side_by_side(lambda index: self._drawn(index, last), range(len(self.pieces)))), False
        chosen = list(side_by_side(lambda index: self._drawn(index, 0), range(len(self.pieces))))
        left = most_bytes - sum(self.size(piece, drawn.mesh) for piece, drawn in zip(self.pieces, chosen))
        worst = [(-drawn.error, index, 0) for index, drawn in enumerate(chosen)]
        heapq.heapify(worst)
        ready: dict[tuple[int, int], Drawn] = {}
        while worst and -worst[0][0] > GOOD:
            if worst[0][1:] not in ready and worst[0][2] < last:
                # The next in line come next in most cases. Drawing them side by side changes no choice.
                soon = [(index, level) for error, index, level in heapq.nsmallest(_SOON, worst)
                        if -error > GOOD and level < last and (index, level) not in ready]
                ready |= zip(soon, side_by_side(lambda at: self._drawn(at[0], at[1] + 1), soon))
            _, index, level = heapq.heappop(worst)
            if level == last:
                continue
            piece, better = self.pieces[index], ready.pop((index, level))
            more = self.size(piece, better.mesh) - self.size(piece, chosen[index].mesh)
            if more > left:
                continue
            if better.error < chosen[index].error:
                chosen[index], left = better, left - more
            heapq.heappush(worst, (-chosen[index].error, index, level + 1))
        return chosen, True

    @cached_property
    def _known(self) -> dict[tuple[str, int], dict[str, Mesh]]:
        return {}

    def _mesh(self, index: int, level: int) -> Mesh:
        piece = self.pieces[index]
        if level == self.levels - 1:
            return piece.mesh
        if (piece.net, level) not in self._known:
            self._known[piece.net, level] = self.meshes(piece.net, level)
        return self._known[piece.net, level][piece.layer]

    def _drawn(self, index: int, level: int) -> Drawn:
        return drawn_on(self.pieces[index], self._mesh(index, level))


def drawn_on(piece: Piece, mesh: Mesh) -> Drawn:
    """The values of a piece at the vertices of a mesh of the same copper."""
    own = piece.mesh
    nearest = None if mesh is own else cKDTree(own.points).query(mesh.points)[1]
    volts, error = piece.volts if nearest is None else piece.volts[nearest], 0.0
    if nearest is not None:
        between, place = _between(mesh, own.points)
        missed = between @ (volts @ piece.volt_course) - (piece.volts @ piece.volt_course)[place]
        error = float(np.abs(missed).max(initial=0.0)) / piece.drop
    if piece.density is None:
        return Drawn(mesh, None, volts, error)
    real = np.flatnonzero(twice_areas(own.points[own.triangles]) > 2 * _FLAT_MM2)
    if not len(real):
        return Drawn(mesh, np.zeros((len(mesh.points), *piece.density.shape[1:])), volts, error)
    density = _corner_values(piece, mesh, _fit_places(mesh, own, real), nearest)
    if piece.strongest is not None:
        error = max(error, _painted_error(piece, density, _checked_places(replace(mesh, points=as_stored(mesh.points)), own, real)))
    return Drawn(mesh, density, volts, error)


@dataclass(frozen=True)
class _Places:
    """Places all over the calculation's triangles: the way there from the vertices of a mesh, the triangle, and the area of each."""

    between: sparse.csr_array
    triangle: np.ndarray
    area: np.ndarray


def _fit_places(mesh: Mesh, own: Mesh, real: np.ndarray) -> _Places:
    """Places for the fit in these triangles of the calculation."""
    corners, count = own.points[own.triangles[real]], len(_FITTED)
    area = np.outer(twice_areas(corners) / 2, _FITTED_SHARES).ravel()
    if mesh is own:
        rows, vertices = np.arange(len(area)), np.repeat(own.triangles[real], count, axis=0)
        weights = np.tile(_FITTED, (len(real), 1))
        between = sparse.csr_array((weights.ravel(), (np.repeat(rows, 3), vertices.ravel())), shape=(len(rows), len(own.points)))
        return _Places(between, np.repeat(real, count), area)
    between, place = _between(mesh, (_FITTED @ corners).reshape(-1, 2))
    return _Places(between, real[place // count], area[place])


def _checked_places(mesh: Mesh, own: Mesh, real: np.ndarray) -> _Places:
    """Places at which the squared difference between a picture and the calculation adds up to its exact integral.

    Both meshes cut the copper into pieces over which the picture is linear and the calculation constant, so the square of their
    difference has the degree two.
    """
    corners, drawn = own.points[own.triangles[real]], mesh.points[mesh.triangles]
    over = np.flatnonzero(twice_areas(drawn) > _FLAT_MM2)
    drawn_shapes, own_shapes = shapely.polygons(drawn[over]), shapely.polygons(corners)
    triangle, covering = shapely.STRtree(drawn_shapes).query(own_shapes, "intersects")
    pieces, piece = _fans(shapely.intersection(own_shapes[triangle], drawn_shapes[covering]))
    places, piece = (_SIDES @ pieces).reshape(-1, 2), np.repeat(piece, len(_SIDES))
    return _Places(_from_corners(mesh, places, over[covering[piece]]), real[triangle[piece]],
                   np.repeat(twice_areas(pieces) / 2 / len(_SIDES), len(_SIDES)))


def _fans(shapes: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Convex shapes as triangles around their first corner, and the shape of each. Lines and points have none."""
    whole = np.flatnonzero(shapely.get_type_id(shapes) == shapely.GeometryType.POLYGON)
    points, ring = shapely.get_coordinates(shapely.get_exterior_ring(shapes[whole]), return_index=True)
    first = np.flatnonzero(np.diff(ring, prepend=-1))
    count = np.diff(np.append(first, len(points))) - 3  # Rings repeat their first point.
    shape = np.repeat(np.arange(len(whole)), count)
    second = np.arange(len(shape)) - np.repeat(np.cumsum(count) - count, count) + 1 + first[shape]
    return np.stack([points[first[shape]], points[second], points[second + 1]], axis=1), whole[shape]


def _corner_values(piece: Piece, mesh: Mesh, places: _Places, nearest: np.ndarray | None) -> np.ndarray:
    """The closest fit over the area, drawn back towards the mean around a corner as far as its range asks for."""
    patterns = piece.density.shape[2]
    weighted = sparse.csr_array(places.between.T @ sparse.diags_array(places.area))
    around, target = weighted.sum(axis=1), weighted @ piece.density[places.triangle].reshape(len(places.triangle), 2 * patterns)
    seen = around > _TINY
    mean = np.divide(target, around[:, None], out=np.zeros_like(target), where=seen[:, None])
    if not seen.all():
        beside = _at_vertices(piece.mesh, piece.density).reshape(len(piece.mesh.points), -1)
        mean[~seen] = (beside if nearest is None else beside[nearest])[~seen]
    values = mean
    if piece.strongest is not None:
        anchor = _ANCHOR * float(np.median(places.area))
        matrix = sparse.csc_array(weighted @ places.between + anchor * sparse.eye_array(len(mean)))
        step = splu(matrix).solve(target + anchor * mean) - mean
        touching = sparse.csr_array((np.ones(len(places.triangle), np.int8), (np.arange(len(places.triangle)), places.triangle)),
                                    shape=(len(places.triangle), len(piece.density)))
        beside = sparse.csr_array((places.between.T > _TINY).astype(np.int8) @ touching)
        values = mean + _within_range(mean, step, piece.density, beside, piece.course)[:, None] * step
    values = values.reshape(len(mean), 2, patterns)
    return values * np.minimum(1, piece.highest / np.maximum(_largest(values, piece.counted), _TINY))[:, None, None]


def _within_range(mean: np.ndarray, step: np.ndarray, density: np.ndarray, beside: sparse.csr_array, course: np.ndarray) -> np.ndarray:
    """The largest share of a step from the mean with which every corner stays, at all moments, within the smallest and largest
    value of either component, and the largest length, in the triangles of the calculation beside it."""
    moments = np.concatenate([course.real, course.imag], axis=1) if np.iscomplexobj(course) else course
    share = np.where(np.diff(beside.indptr) > 0, 1.0, 0.0)
    corners = np.flatnonzero(share)
    triangles, first = beside.indices, beside.indptr[corners]
    patterns = course.shape[0]

    def at(vectors: np.ndarray, part: np.ndarray) -> np.ndarray:
        return (vectors.reshape(-1, patterns) @ part).reshape(-1, 2, part.shape[1])

    for start in range(0, moments.shape[1], _AT_ONCE):
        part = moments[:, start:start + _AT_ONCE].astype(np.float32)
        own = at(density.astype(np.float32), part)
        length = np.maximum.reduceat((own**2).sum(axis=1)[triangles], first)
        low, high = (extreme.reduceat(own[triangles], first) for extreme in (np.minimum, np.maximum))
        base, way = at(mean[corners].astype(np.float32), part), at(step[corners].astype(np.float32), part)
        room = np.where(way > 0, high - base, base - low)
        allowed = np.divide(np.maximum(room, 0), np.abs(way), out=np.ones_like(room), where=np.abs(way) > _TINY).min(axis=(1, 2))
        # |base + share way| = length, whose larger root is the share at which a corner gets too long.
        square, half, rest = (way**2).sum(axis=1), (base * way).sum(axis=1), np.minimum((base**2).sum(axis=1) - length, 0)
        root = np.divide(np.sqrt(np.maximum(half**2 - square * rest, 0)) - half, square, out=np.ones_like(square), where=square > _TINY)
        share[corners] = np.minimum(share[corners], np.minimum(allowed, root.min(axis=1)))
    return np.clip(share, 0, 1)


def _largest(values: np.ndarray, course: np.ndarray) -> np.ndarray:
    """The largest length of vectors [place, x or y, pattern] over the moments."""
    best = np.zeros(len(values))
    for start in range(0, course.shape[1], _AT_ONCE):
        best = np.maximum(best, (np.abs(values @ course[:, start:start + _AT_ONCE]) ** 2).sum(axis=1).max(axis=1, initial=0.0))
    return np.sqrt(best)


def _painted_error(piece: Piece, density: np.ndarray, places: _Places) -> float:
    """What the picture misses, as a page paints it: the length mixed from the lengths at the corners of a triangle."""
    painted = places.between @ np.linalg.norm(density @ piece.strongest, axis=1)
    calculated = np.linalg.norm(piece.density @ piece.strongest, axis=1)
    whole = float(twice_areas(piece.mesh.points[piece.mesh.triangles]) / 2 @ calculated**2)
    return math.sqrt(float(places.area @ (painted - calculated[places.triangle]) ** 2) / whole) if whole else 0.0


def _between(mesh: Mesh, places: np.ndarray) -> tuple[sparse.csr_array, np.ndarray]:
    """Values at places from those at vertices, linear over each triangle, and the place of every row.

    Copper can be drawn twice, one triangle over the other. A place then has a row for each, so that both show the same.
    """
    corners = mesh.points[mesh.triangles]
    real = np.flatnonzero(twice_areas(corners) > _FLAT_MM2)
    tree, points = shapely.STRtree(shapely.polygons(corners[real])), shapely.points(places)
    place, triangle = tree.query(points, "intersects")
    beside = np.setdiff1d(np.arange(len(places)), place)
    if len(beside):
        place, triangle = np.concatenate([place, beside]), np.concatenate([triangle, tree.query_nearest(points[beside], all_matches=False)[1]])
    return _from_corners(mesh, places[place], real[triangle]), place


def _from_corners(mesh: Mesh, places: np.ndarray, triangle: np.ndarray) -> sparse.csr_array:
    """Values at places from those at the corners of the triangle that each lies in."""
    vertices = mesh.triangles[triangle].T
    a, b, c = mesh.points[vertices]
    (bx, by), (cx, cy), (x, y) = (b - a).T, (c - a).T, (places - a).T
    whole = bx * cy - by * cx
    second, third = (x * cy - y * cx) / whole, (bx * y - by * x) / whole
    shares, rows = np.stack([1 - second - third, second, third]), np.tile(np.arange(len(places)), 3)
    return sparse.csr_array((shares.ravel(), (rows, vertices.ravel())), shape=(len(places), len(mesh.points)))


def _at_vertices(mesh: Mesh, density: np.ndarray) -> np.ndarray:
    """Triangle densities as means at the vertices, weighted by area."""
    area = twice_areas(mesh.points[mesh.triangles]) + 1e-12
    total, weight = np.zeros((len(mesh.points), *density.shape[1:])), np.zeros(len(mesh.points))
    for corner in mesh.triangles.T:
        np.add.at(total, corner, density * area[:, None, None])
        np.add.at(weight, corner, area)
    return total / np.maximum(weight, 1e-12)[:, None, None]
