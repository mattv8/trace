"""Planes and large pours on one common grid.

Every cell is a node. A face between two cells conducts as far as straight lines between their middles stay in the copper of
one net, so a gap narrower than a cell still separates it. Currents without sources are differences of a stream function on
the corners. Corners around the same place without copper share one value, since no current crosses it.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np
import shapely
from scipy import sparse
from scipy.sparse.csgraph import connected_components
from shapely.geometry.base import BaseGeometry

SAMPLES = 4  # Per cell and axis.
_COVER_SAMPLES = 8  # The same where the covered share counts.
OUTSIDE = -1


@dataclass(frozen=True)
class Grid:
    """Square cells of `pitch` mm from the corner `origin` on."""

    origin: tuple[float, float]
    pitch: float
    size: tuple[int, int]

    @classmethod
    def around(cls, bounds: tuple[float, float, float, float], pitch: float) -> "Grid":
        left, top, right, bottom = bounds
        return cls((left, top), pitch, (math.ceil((right - left) / pitch - 1e-9), math.ceil((bottom - top) / pitch - 1e-9)))

    @property
    def cells(self) -> int:
        return self.size[0] * self.size[1]

    @property
    def centres(self) -> tuple[np.ndarray, np.ndarray]:
        return self.fine_centres(1)

    def fine_centres(self, parts: int) -> tuple[np.ndarray, np.ndarray]:
        step = self.pitch / parts
        x, y = (start + (np.arange(count * parts) + 0.5) * step for start, count in zip(self.origin, self.size))
        return x, y

    def locate(self, points: np.ndarray) -> np.ndarray:
        """The cell of every point, moved onto the grid where it lies outside."""
        cells = np.floor((np.asarray(points, float) - self.origin) / self.pitch).astype(int)
        return np.clip(cells, 0, np.array(self.size) - 1)


@dataclass(frozen=True)
class Sheet:
    """One copper layer on the grid. `label` numbers the net of each cell from 1; 0 is no copper."""

    nets: tuple[str, ...]
    label: np.ndarray
    open_x: np.ndarray
    open_y: np.ndarray

    def groups(self) -> np.ndarray:
        """The number of the stream function's value at every corner, or `OUTSIDE` where it is zero."""
        nx, ny = self.label.shape
        corner = np.arange((nx + 1) * (ny + 1)).reshape(nx + 1, ny + 1)
        closed_x, closed_y = self.open_x == 0, self.open_y == 0
        one = np.concatenate([corner[:, :-1][closed_x], corner[:-1][closed_y]])
        other = np.concatenate([corner[:, 1:][closed_x], corner[1:][closed_y]])
        links = sparse.coo_matrix((np.ones(len(one), np.int8), (one, other)), shape=(corner.size, corner.size))
        _, names = connected_components(links, directed=False)
        names = names.reshape(corner.shape)
        outer = names[0, 0]
        return np.where(names == outer, OUTSIDE, names - (names > outer))


def sheet(grid: Grid, shapes: Iterable[tuple[str, BaseGeometry]]) -> Sheet:
    """Copper of several nets on one layer. Every net counts in the cells where it has the most copper."""
    fine, nets = _sampled(grid, shapes, SAMPLES)
    label, _ = _most_common(fine, len(nets), SAMPLES)
    return Sheet(nets, label, _openness(fine, label), _openness(fine.T, label.T).T)


def coverage(grid: Grid, shapes: Iterable[tuple[str, BaseGeometry]]) -> tuple[np.ndarray, np.ndarray, tuple[str, ...]]:
    """The net with the most copper in every cell, numbered from 1, and the share of the cell that it covers."""
    fine, nets = _sampled(grid, shapes, _COVER_SAMPLES)
    label, amount = _most_common(fine, len(nets), _COVER_SAMPLES)
    return label, amount / _COVER_SAMPLES**2, nets


def _sampled(grid: Grid, shapes: Iterable[tuple[str, BaseGeometry]], parts: int) -> tuple[np.ndarray, tuple[str, ...]]:
    xs, ys = grid.fine_centres(parts)
    nets: dict[str, int] = {}
    fine = np.zeros((len(xs), len(ys)), np.int16)
    for net, shape in shapes:
        number = nets.setdefault(net, len(nets) + 1)
        for part in shapely.get_parts(shape):
            window = _window(part, xs, ys)
            if window:
                fine[window][filled(part, xs[window[0]], ys[window[1]])] = number
    return fine, tuple(nets)


def _window(shape: BaseGeometry, xs: np.ndarray, ys: np.ndarray) -> tuple[slice, slice] | None:
    """The samples around a shape: at least two along each axis, or None outside the grid."""
    left, top, right, bottom = shape.bounds
    window = []
    for samples, low, high in ((xs, left, right), (ys, top, bottom)):
        first, last = np.searchsorted(samples, low), np.searchsorted(samples, high, side="right")
        if first >= last:
            return None
        first = min(first, len(samples) - 2)
        window.append(slice(int(first), int(max(last, first + 2))))
    return window[0], window[1]


def filled(shape: BaseGeometry, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    """Whether evenly spaced points lie inside, by counting the outline's crossings along x."""
    toggles = np.zeros((len(xs) + 1, len(ys)), np.uint8)
    step_x, step_y = xs[1] - xs[0], ys[1] - ys[0]
    rings = shapely.get_rings(shapely.get_parts(shape))
    points, ring = shapely.get_coordinates(rings, return_index=True)
    joined = ring[1:] == ring[:-1]
    start, end = points[:-1][joined], points[1:][joined]
    low, high = np.minimum(start[:, 1], end[:, 1]), np.maximum(start[:, 1], end[:, 1])
    first = np.clip(np.ceil((low - ys[0]) / step_y), 0, len(ys)).astype(int)
    last = np.clip(np.ceil((high - ys[0]) / step_y), 0, len(ys)).astype(int)
    count = last - first
    edge = np.repeat(np.arange(len(count)), count)
    row = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + first[edge]
    share = (ys[row] - start[edge, 1]) / (end[edge, 1] - start[edge, 1])
    crossing = start[edge, 0] + share * (end[edge, 0] - start[edge, 0])
    column = np.clip(np.ceil((crossing - xs[0]) / step_x), 0, len(xs)).astype(int)
    np.add.at(toggles, (column, row), 1)
    return (np.cumsum(toggles[:-1], axis=0, dtype=np.uint8) & 1).astype(bool)


def _most_common(fine: np.ndarray, count: int, parts: int) -> tuple[np.ndarray, np.ndarray]:
    """The number with the most samples in every cell, apart from 0, and how many it has."""
    nx, ny = (length // parts for length in fine.shape)
    blocks = fine.reshape(nx, parts, ny, parts)
    low, high = blocks.min(axis=(1, 3)), blocks.max(axis=(1, 3))
    if not count:
        return low, np.zeros((nx, ny), int)
    label, amount = low.copy(), np.where(low > 0, parts**2, 0)
    mixed = np.nonzero(low != high)
    samples = blocks.transpose(0, 2, 1, 3)[mixed].reshape(len(mixed[0]), parts**2)
    cell = np.arange(len(samples))
    uses = np.bincount((cell[:, None] * (count + 1) + samples).ravel(), minlength=len(samples) * (count + 1)).reshape(-1, count + 1)
    best = uses[:, 1:].argmax(axis=1) + 1
    label[mixed], amount[mixed] = best, uses[cell, best]
    return label, amount


def _openness(fine: np.ndarray, label: np.ndarray) -> np.ndarray:
    """Share of the lines between the middles of neighbours along the first axis that stay in one net."""
    nx, ny = label.shape
    half = SAMPLES // 2
    between = fine[half:-half].reshape(nx - 1, SAMPLES, ny, SAMPLES)
    low, high = between.min(axis=1), between.max(axis=1)
    own = label[:-1, :, None]
    lines = (low == high) & (low == own) & (own > 0) & (label[1:, :, None] == own)
    result = np.zeros((nx + 1, ny), np.float32)
    result[1:-1] = lines.mean(axis=2)
    return result
