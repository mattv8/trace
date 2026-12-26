"""Known currents that lie between the points of the grid: tracks, small pours and the parts that close every circuit.

A piece of current counts as ampere times millimetre at its middle. It is spread onto a grid twice as fine as the planes with
the weights of cubic interpolation, which keep its place and width (R. G. Keys, IEEE Trans. ASSP-29, 1153, 1981).
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from scipy import sparse

from .crew import side_by_side
from .induction import MU0_PER_MM
from .kernels import Space, point_to_cell
from .raster import Grid

_PART_WIDTH_MM = 1.5  # Assumed width of the current inside a part.
_AT_ONCE = 50_000  # Pieces of current whose weights exist at the same time.
_MARGIN = 2  # Nodes beside the board that the interpolation reaches.


@dataclass(frozen=True)
class Moments:
    """Pieces of horizontal current at one depth: places [n, 2] and ampere millimetres [n, x or y, pattern]."""

    depth: float
    at: np.ndarray
    amperes_mm: np.ndarray


@dataclass(frozen=True)
class Upright:
    """Vertical currents between two depths, positive downwards: places [n, 2], depths [n, 2] and amperes [n, pattern]."""

    at: np.ndarray
    depths: np.ndarray
    amperes: np.ndarray


def _even(across: np.ndarray) -> np.ndarray:
    return np.ones_like(across)


def _fading(across: np.ndarray) -> np.ndarray:
    return 1 + np.cos(2 * math.pi * across)


def inside_part(starts: np.ndarray, ends: np.ndarray, amperes: np.ndarray, step: float, depth: float) -> Moments:
    """Flat ways through a part. Their current fades to both sides: a plane at the same depth mirrors it, and at a sharp side
    the mirrored current would have no finite highest value."""
    return along(starts, ends, np.full(len(starts), _PART_WIDTH_MM), amperes, step, depth, _fading)


def along(starts: np.ndarray, ends: np.ndarray, widths: np.ndarray, amperes: np.ndarray, step: float, depth: float,
          profile: Callable[[np.ndarray], np.ndarray] = _even) -> Moments:
    """Straight strips as pieces no longer or wider than `step`. `amperes` counts strips and patterns.

    `profile` gives the relative current at places from -0.5 to 0.5 of the width.
    """
    lengths = np.linalg.norm(ends - starts, axis=1)
    pieces = np.maximum(np.ceil(lengths / step), 1).astype(int)
    lines = np.maximum(np.ceil(widths / step), 2).astype(int)
    counts = pieces * lines
    strip = np.repeat(np.arange(len(starts)), counts)
    number = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts)
    piece, line = number // lines[strip], number % lines[strip]
    way = (ends - starts) / np.maximum(lengths, 1e-12)[:, None]
    # Two lines at 0.289 of the width beside the middle spread as far as the strip does.
    reach = np.sqrt((lines**2) / np.maximum(lines**2 - 1, 1))
    across = (line + 0.5) / lines[strip] - 0.5
    beside = across * widths[strip] * reach[strip]
    weight = profile(across)
    weight /= np.bincount(strip, weight, len(starts))[strip]
    at = starts[strip] + (ends - starts)[strip] * ((piece + 0.5) / pieces[strip])[:, None]
    at = at + beside[:, None] * np.stack([-way[:, 1], way[:, 0]], axis=1)[strip]
    vectors = (ends - starts)[strip] * weight[:, None]
    return Moments(depth, at, vectors.astype(np.float32)[:, :, None] * amperes.astype(np.float32)[strip][:, None, :])


class Nodes:
    """The fine grid. Every face of the planes' grid lies on one of its nodes."""

    def __init__(self, grid: Grid):
        self.grid, self.step = grid, grid.pitch / 2
        self.shape = tuple(2 * count + 1 + 2 * _MARGIN for count in grid.size)
        self.space = Space(self.shape, self.step)
        self.margin = _MARGIN
        self._origin = np.array(grid.origin) - _MARGIN * self.step

    def spread(self, at: np.ndarray, values: np.ndarray) -> np.ndarray:
        """Values [n, k] at places as arrays [k, i, j] on the nodes."""
        total = np.zeros((math.prod(self.shape), values.shape[1]), np.float32)
        for first in range(0, len(at), _AT_ONCE):
            portion = slice(first, first + _AT_ONCE)
            node, weight = self._weights(at[portion])
            shape = len(total), len(weight)
            weights = sparse.csc_array((weight.ravel(), np.ravel_multi_index(tuple(node), self.shape).ravel(), np.arange(len(weight) + 1) * 16), shape=shape)
            total += weights @ values[portion]
        return total.T.reshape(-1, *self.shape)

    def read(self, at: np.ndarray, values: np.ndarray) -> np.ndarray:
        """Arrays [..., i, j] on the nodes at places, by cubic interpolation: [..., place]."""
        node, weight = self._weights(at)
        return (values[..., node[0], node[1]] * weight).sum(axis=-1)

    def _weights(self, at: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        place = (at - self._origin) / self.step
        first = np.floor(place).astype(int) - 1
        along_axis = [_cubic(place[:, axis, None] - first[:, axis, None] - np.arange(4)) for axis in (0, 1)]
        nodes = [np.clip(first[:, axis, None] + np.arange(4), 0, self.shape[axis] - 1) for axis in (0, 1)]
        weight = along_axis[0][:, :, None] * along_axis[1][:, None, :]
        i, j = np.broadcast_arrays(nodes[0][:, :, None], nodes[1][:, None, :])
        return np.stack([i.reshape(-1, 16), j.reshape(-1, 16)]), weight.reshape(-1, 16)

    def _kernel(self, gap: float) -> np.ndarray:
        return MU0_PER_MM * self.grid.pitch * self.space.transform(lambda x, y: point_to_cell(x, y, gap, self.grid.pitch))

    def flux(self, sources: Sequence[Moments], depths: Sequence[float]) -> list[np.ndarray]:
        """For every pattern, volt seconds along the faces [x or y, plane, i, j] at these depths."""
        patterns = sources[0].amperes_mm.shape[2]
        nx, ny = self.grid.size
        kernels = {gap: self._kernel(gap) for gap in {abs(source.depth - depth) for source in sources for depth in depths}}
        start = _MARGIN
        faces = np.s_[start:start + 2 * nx + 1:2, start + 1:start + 2 * ny:2], np.s_[start + 1:start + 2 * nx:2, start:start + 2 * ny + 1:2]

        def of(pattern: int) -> np.ndarray:
            spectra = {}
            for depth in {source.depth for source in sources}:
                spectra[depth] = self.space.forward(sum(self.spread(source.at, source.amperes_mm[:, :, pattern])
                                                        for source in sources if source.depth == depth))
            flux = np.zeros((2, len(depths), nx + 1, ny + 1), np.float32)
            for index, depth in enumerate(depths):
                total = self.space.back(sum(kernels[abs(origin - depth)] * spectrum for origin, spectrum in spectra.items()))
                flux[0, index, :, :ny] = total[0][faces[0]]
                flux[1, index, :nx, :] = total[1][faces[1]]
            return flux

        part_bytes = 2 * 8 * (len({source.depth for source in sources}) + 1) * self.space.frequencies  # Transforms of both components.
        return list(side_by_side(of, range(patterns), part_bytes))


def _cubic(distance: np.ndarray) -> np.ndarray:
    d = np.abs(distance)
    return np.where(d < 1, (1.5 * d - 2.5) * d**2 + 1, np.where(d < 2, ((-0.5 * d + 2.5) * d - 4) * d + 2, 0.0))


def on_faces(grid: Grid, planes: int, index: np.ndarray, at: np.ndarray, vectors: np.ndarray, column: np.ndarray, columns: int) -> sparse.csr_array:
    """Pieces of current as amperes through the faces of the planes' grid, by linear interpolation. `index` is each piece's plane."""
    nx, ny = grid.size
    shape, rows, values, owners = (2, planes, nx + 1, ny + 1), [], [], []
    place = (at - np.array(grid.origin)) / grid.pitch
    for axis in (0, 1):
        shifted = place - (0.5 * axis, 0.5 * (1 - axis))
        first = np.floor(shifted).astype(int)
        part = shifted - first
        for i in (0, 1):
            for j in (0, 1):
                weight = np.abs(1 - i - part[:, 0]) * np.abs(1 - j - part[:, 1]) * vectors[:, axis] / grid.pitch
                x = np.clip(first[:, 0] + i, 0, nx - axis)
                y = np.clip(first[:, 1] + j, 0, ny - 1 + axis)
                rows.append(np.ravel_multi_index((np.full(len(x), axis), index, x, y), shape))
                values.append(weight)
                owners.append(column)
    return sparse.csr_array((np.concatenate(values), (np.concatenate(rows), np.concatenate(owners))), shape=(math.prod(shape), columns))
