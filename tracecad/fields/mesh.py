"""Triangles for copper that is no plane: tracks, rings, curves and small pours.

Current in a straight track is even from a little more than its width behind the last bend on, so there two triangles are
exact and each end is one contact. Only what lies between such stretches is divided finely.
"""

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import numpy as np
import shapely
from scipy import sparse
from scipy.sparse.csgraph import connected_components
from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry

from tracecad.sim.parasitics.sheet import _triangles

from .board import Track

EVEN_AFTER = 1.25  # Track widths. An uneven flow fades by exp(-pi) over each of them.
_SHORTEST = 1.0  # Track widths of a stretch worth its own triangles.
_CLEAN_CUT_MM = 1e-3
_ON_EDGE_MM = 1e-4
_VANISHING_MM2 = 1e-7
Finer = Sequence[tuple[BaseGeometry | None, float]]
MOST_CELLS = 3000  # In one connected patch.
_CELLS_ACROSS = 14  # Of copper that no track measures.


@dataclass(frozen=True)
class Outline:
    """Copper of one net on one layer. Pads and holes take or give current; `plane` is what the grid has of the net."""

    tracks: list[Track]
    other: list[BaseGeometry]
    pads: list[BaseGeometry]
    holes: list[BaseGeometry]
    plane: BaseGeometry | None

    @property
    def contacts(self) -> list[BaseGeometry]:
        return [*self.pads, *self.holes]


@dataclass(frozen=True)
class Strip:
    """An even stretch of a track. Its corners are four vertices of their own: two at the start, then two at the end."""

    start: np.ndarray
    end: np.ndarray
    width: float

    @property
    def length(self) -> float:
        return float(math.dist(self.start, self.end))

    @property
    def across(self) -> np.ndarray:
        along = (self.end - self.start) / self.length
        return np.array([-along[1], along[0]]) * self.width / 2

    @property
    def corners(self) -> np.ndarray:
        return np.array([self.start - self.across, self.start + self.across, self.end + self.across, self.end - self.across])


@dataclass(frozen=True)
class Mesh:
    """`touching` pairs vertices with pads and then holes, `joined` with strip ends (twice the strip, plus one at its end).

    The strips' triangles follow each other from `first_strip_triangle` on: the first of every strip, then the second.
    `beside_plane` lists vertices on the border of the plane, the length of that border they stand for, and its connected stretch.
    `widest_mm` is the largest cell used where a smaller one was asked for than a patch may have.
    """

    points: np.ndarray
    triangles: np.ndarray
    strips: list[Strip]
    first_strip_triangle: int
    touching: tuple[np.ndarray, np.ndarray]
    joined: tuple[np.ndarray, np.ndarray]
    beside_plane: tuple[np.ndarray, np.ndarray, np.ndarray]
    widest_mm: float | None = None


def mesh_of(outline: Outline, divisions: int | None, finer: Finer = ()) -> Mesh:
    """`divisions` cells across a track where the current turns, and none larger than `finer` says for an area or everywhere.

    None only draws the copper.
    """
    tracks = np.array([track.area for track in outline.tracks], object)
    obstacles = np.array([*outline.other, *outline.contacts, *([outline.plane] if outline.plane else [])], object)
    strips = _strips(outline.tracks, tracks, obstacles)
    copper = shapely.union_all([*tracks, *outline.other, *outline.pads])
    removed = [*outline.contacts, *(_cut(strip) for strip in strips), *([outline.plane] if outline.plane else [])]
    rest = shapely.difference(copper, shapely.union_all(removed))
    patches = [part for part in shapely.get_parts(rest) if isinstance(part, Polygon) and part.area > _VANISHING_MM2]
    ends = [LineString(pair) for strip in strips for pair in (strip.corners[:2], strip.corners[2:])]
    sizes, widest = _cell_sizes(patches, outline, strips, tracks, ends, divisions, finer) if divisions else (None, None)
    points, triangles = _divided(patches, sizes)
    offset = len(points)
    corners = np.arange(4 * len(strips)).reshape(-1, 4) + offset
    pad_points, pad_triangles = _coarse(outline.pads, offset + 4 * len(strips))
    touching = _near(points, outline.contacts)
    joined = _near(points, ends)
    beside = _border(points, triangles, outline.plane)
    return Mesh(
        np.concatenate([points, *(strip.corners for strip in strips), pad_points[0]]),
        np.concatenate([triangles, corners[:, [0, 1, 2]], corners[:, [0, 2, 3]], pad_triangles]).astype(np.int64),
        strips, len(triangles),
        (np.concatenate([touching[0], pad_points[1]]), np.concatenate([touching[1], pad_points[2]])),
        (np.concatenate([joined[0], corners.ravel()]), np.concatenate([joined[1], (np.arange(2 * len(strips)).repeat(2))])),
        beside, widest)


def _cut(strip: Strip) -> Polygon:
    """The strip, a little wider so that nothing of it is left at its sides."""
    wider = strip.across * (1 + 2 * _CLEAN_CUT_MM / strip.width)
    return Polygon([strip.start - wider, strip.start + wider, strip.end + wider, strip.end - wider])


def _strips(tracks: list[Track], shapes: np.ndarray, obstacles: np.ndarray) -> list[Strip]:
    if not tracks:
        return []
    others = np.concatenate([shapes, obstacles])
    one, other = shapely.STRtree(others).query(shapes, "intersects")
    different = one != other
    one, other = one[different], other[different]
    shared = shapely.intersection(shapes[one], others[other])
    points, pair = shapely.get_coordinates(shared, return_index=True)
    ends = np.array([track.line.coords for track in tracks])
    lengths = np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1)
    along = (ends[:, 1] - ends[:, 0]) / lengths[:, None]
    owner = one[pair]
    position = np.einsum("ij,ij->i", points - ends[owner, 0], along[owner])
    low, high = np.full(len(one), np.inf), np.full(len(one), -np.inf)
    np.minimum.at(low, pair, position)
    np.maximum.at(high, pair, position)
    blocked: dict[int, list[tuple[float, float]]] = {}
    for index, start, end in zip(one, low, high):
        blocked.setdefault(int(index), []).append((start, end))
    result = []
    for index, track in enumerate(tracks):
        margin = EVEN_AFTER * track.width
        for start, end in _free(lengths[index], margin, sorted(blocked.get(index, []))):
            if end - start >= _SHORTEST * track.width:
                result.append(Strip(ends[index, 0] + start * along[index], ends[index, 0] + end * along[index], track.width))
    return result


def _free(length: float, margin: float, blocked: list[tuple[float, float]]) -> Iterator[tuple[float, float]]:
    position = margin
    for start, end in blocked:
        if start - margin > position:
            yield position, min(start - margin, length - margin)
        position = max(position, end + margin)
    if length - margin > position:
        yield position, length - margin


def _cell_sizes(patches: list[Polygon], outline: Outline, strips: list[Strip], tracks: np.ndarray, ends: list[LineString],
                divisions: int, finer: Finer) -> tuple[list[float | None], float | None]:
    """The side of the squares that divide every patch, or None where no current can pass, and the largest that is wider than asked."""
    if not patches:
        return [], None
    shapes = np.array(patches, object)
    leads = np.array([*outline.contacts, *ends, *([outline.plane.boundary] if outline.plane else [])], object)
    count = np.zeros(len(shapes), int)
    if len(leads):
        found, _ = shapely.STRtree(leads).query(shapes, "dwithin", _ON_EDGE_MM)
        count = np.bincount(found, minlength=len(shapes))
    if outline.plane:
        count += shapely.dwithin(shapes, outline.plane.boundary, _ON_EDGE_MM)  # Two places on a plane differ in voltage.
    narrowest = np.full(len(shapes), np.inf)
    if len(tracks):
        patch, track = shapely.STRtree(tracks).query(shapes, "intersects")
        np.minimum.at(narrowest, patch, np.array([item.width for item in outline.tracks])[track])
    areas, lengths = shapely.area(shapes), shapely.length(shapes)
    sizes, wider = [], []
    for index in range(len(shapes)):
        width = narrowest[index] if np.isfinite(narrowest[index]) else 2 * areas[index] / lengths[index] * _CELLS_ACROSS / 4
        asked = [cell for area, cell in finer if area is None or area.intersects(shapes[index])]
        size, least = min([width / divisions, *asked]), math.sqrt(areas[index] / MOST_CELLS)
        sizes.append(max(size, least) if count[index] >= 2 else None)
        if count[index] >= 2 and least > min(asked, default=math.inf):
            wider.append(least)
    return sizes, max(wider, default=None)


def _divided(patches: list[Polygon], sizes: list[float | None] | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Vertices and triangles of all patches. Patches share no vertex."""
    points, triangles, count = [np.empty((0, 2))], [np.empty((0, 3), int)], 0
    for patch, size in zip(patches, sizes or [None] * len(patches)):
        corners = np.array(list(_triangles(_squares(patch, size) if size else [patch])))
        if not len(corners):
            continue
        unique, index = np.unique(corners.reshape(-1, 2).round(6), axis=0, return_inverse=True)
        points.append(unique)
        triangles.append(index.reshape(-1, 3) + count)
        count += len(unique)
    return np.concatenate(points), np.concatenate(triangles)


_BOX_BATCH = 4096


def _squares(patch: Polygon, size: float) -> list[Polygon]:
    left, top, right, bottom = patch.bounds
    # Neighbours share their sides exactly, so every line of the lattice is rounded once.
    x, y = (np.round(start + size * np.arange(math.ceil((end - start) / size) + 1), 6) for start, end in ((left, right), (top, bottom)))
    shapely.prepare(patch)
    inside_parts, cut_parts = [], []
    columns = len(x) - 1
    for start in range(0, columns * (len(y) - 1), _BOX_BATCH):
        indices = np.arange(start, min(start + _BOX_BATCH, columns * (len(y) - 1)))
        rows, cols = divmod(indices, columns)
        boxes = shapely.box(x[cols], y[rows], x[cols + 1], y[rows + 1])
        boxes = boxes[shapely.intersects(patch, boxes)]
        inside = shapely.contains(patch, boxes)
        inside_parts.extend(boxes[inside])
        cut = shapely.get_parts(shapely.intersection(patch, boxes[~inside]))
        cut_parts.extend(part for part in cut if isinstance(part, Polygon) and part.area > _VANISHING_MM2 / 100)
    return [*inside_parts, *cut_parts]


def _coarse(pads: list[BaseGeometry], offset: int) -> tuple[tuple[np.ndarray, np.ndarray, np.ndarray], np.ndarray]:
    """Pads as they are, for drawing: vertices, their index, the pad of each, and triangles."""
    points, triangles, owner, count = [np.empty((0, 2))], [np.empty((0, 3), int)], [np.empty(0, int)], offset
    for number, pad in enumerate(pads):
        own, index = _divided([part for part in shapely.get_parts(pad) if isinstance(part, Polygon)])
        points.append(own)
        triangles.append(index + count)
        owner.append(np.full(len(own), number))
        count += len(own)
    return (np.concatenate(points), np.arange(offset, count), np.concatenate(owner)), np.concatenate(triangles)


def _near(points: np.ndarray, shapes: list[BaseGeometry]) -> tuple[np.ndarray, np.ndarray]:
    if not len(points) or not len(shapes):
        return np.empty(0, int), np.empty(0, int)
    vertex, shape = shapely.STRtree(shapes).query(shapely.points(points), "dwithin", _ON_EDGE_MM)
    return vertex, shape


def _border(points: np.ndarray, triangles: np.ndarray, plane: BaseGeometry | None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if plane is None or not len(points):
        return np.empty(0, int), np.empty(0), np.empty(0, int)
    on_border = shapely.dwithin(shapely.points(points), plane.boundary, _ON_EDGE_MM)
    sides = np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]])
    sides, uses = np.unique(np.sort(sides, axis=1), axis=0, return_counts=True)
    sides = sides[(uses == 1) & on_border[sides].all(axis=1)]
    lengths = np.linalg.norm(points[sides[:, 0]] - points[sides[:, 1]], axis=1)
    share = np.bincount(sides.ravel(), np.repeat(lengths / 2, 2), len(points))
    vertices = np.flatnonzero(share)
    links = sparse.coo_array((np.ones(len(sides), np.int8), tuple(sides.T)), shape=(len(points),) * 2)
    return vertices, share[vertices], connected_components(links, directed=False)[1][vertices]
