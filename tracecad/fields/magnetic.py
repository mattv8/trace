"""The magnetic flux density of all copper currents at heights beside the board, by the law of Biot and Savart.

Components lie along the board's x, KiCad's y, which points down on the page, and the height above the board. That frame is
left-handed, so the cross product has the other sign in it.
"""

import math
from collections.abc import Sequence

import numpy as np

from .crew import side_by_side
from .induction import MU0_PER_MM
from .raster import Grid
from .sources import Moments, Nodes, Upright

STEP_SHARE = 0.3  # Distance of the points against the height: cubic interpolation between them is then exact to 1 %.
_CHUNK = 1  # Patterns that one thread holds in its transforms at once, to bound the memory.
_REAL = 4  # Bytes of a number in single precision.
_WORK = 4  # Transforms that one part of the work holds beside its results.
_TESLA = MU0_PER_MM * 1e6 / (4 * math.pi)  # From A mm / mm^2 with lengths in mm.


class Level:
    """The field of some sources at one depth, on points `step` mm apart from the corner of the board on."""

    def __init__(self, nodes: Nodes, field: np.ndarray):
        self.nodes, self.step, self._field = nodes, nodes.step, field
        self.size = tuple(2 * count for count in nodes.grid.size)

    def everywhere(self) -> np.ndarray:
        """Tesla [pattern, i, j, component] at all points of the board."""
        inside = tuple(slice(self.nodes.margin, self.nodes.margin + count) for count in self.size)
        return np.moveaxis(self._field[(..., *inside)], 1, -1)

    def at(self, points: np.ndarray) -> np.ndarray:
        """Tesla [pattern, point, component] anywhere above the board."""
        return np.moveaxis(self.nodes.read(points, self._field), 1, -1).astype(np.float32)


def level_bytes(bounds: tuple[float, float, float, float], step: float, depths: int, pieces: Sequence[Moments], uprights: Upright) -> tuple[int, int]:
    """What `levels` holds for so many depths, and what each of its parts needs on top. `pieces` are together by depth."""
    nodes = Nodes(Grid.around(bounds, 2 * step))
    patterns, spans = uprights.amperes.shape[1], len(np.unique(uprights.depths, axis=0))
    held = depths * (_REAL * patterns * 3 * math.prod(nodes.shape) + _REAL * (3 * len(pieces) + 2 * spans) * nodes.space.frequencies)
    return held, 2 * _REAL * (3 * depths + _WORK) * nodes.space.frequencies


def levels(bounds: tuple[float, float, float, float], step: float, depths: Sequence[float], pieces: Sequence[Moments], uprights: Upright) -> list[Level]:
    """The field at several depths, which share their points."""
    nodes, patterns = Nodes(Grid.around(bounds, 2 * step)), uprights.amperes.shape[1]
    fields = [np.zeros((patterns, 3, *nodes.shape), np.float32) for _ in depths]
    flat, upright = by_depth(pieces), _by_span(uprights)
    kernels = [([_flat_kernels(nodes, piece.depth - depth) for piece in flat], [_upright_kernels(nodes, span, depth) for span, _, _ in upright])
               for depth in depths]

    def add(first: int) -> None:
        chunk = slice(first, first + _CHUNK)
        totals = [np.zeros((3, len(range(patterns)[chunk]), *nodes.space.spectrum), np.complex64) for _ in depths]
        for index, piece in enumerate(flat):
            x, y = _spectra(nodes, piece, chunk)
            for total, (across, _) in zip(totals, kernels):
                along_x, along_y, upwards = across[index]
                total[0] -= y * upwards
                total[1] += x * upwards
                total[2] += 1j * (y * along_x - x * along_y)
        for index, (_, at, amperes) in enumerate(upright):
            fall = nodes.space.forward(nodes.spread(at, amperes[:, chunk]))
            for total, (_, around) in zip(totals, kernels):
                along_x, along_y = around[index]
                total[0] -= 1j * fall * along_y
                total[1] += 1j * fall * along_x
        for field in fields:
            total = totals.pop(0)
            for component in range(3):
                field[chunk, component] = nodes.space.back(total[component])

    list(side_by_side(add, range(0, patterns, _CHUNK), level_bytes(bounds, step, len(depths), flat, uprights)[1]))
    return [Level(nodes, field) for field in fields]


def by_depth(pieces: Sequence[Moments]) -> list[Moments]:
    """All pieces of one depth together."""
    groups: dict[float, list[Moments]] = {}
    for piece in pieces:
        if len(piece.at):
            groups.setdefault(piece.depth, []).append(piece)
    return [group[0] if len(group) == 1 else Moments(depth, np.concatenate([piece.at for piece in group]), np.concatenate([piece.amperes_mm for piece in group]).astype(np.float32))
            for depth, group in groups.items()]


def _by_span(uprights: Upright) -> list[tuple[tuple[float, float], np.ndarray, np.ndarray]]:
    """Vertical currents between the same two depths, with their places and amperes."""
    if not len(uprights.at):
        return []
    spans, group = np.unique(uprights.depths, axis=0, return_inverse=True)
    return [(tuple(span), uprights.at[group.ravel() == index], uprights.amperes[group.ravel() == index]) for index, span in enumerate(spans)]


def depth_of(height: float, thickness: float) -> float:
    """Heights are positive above the upper side of the board and negative below the lower one."""
    return -height if height > 0 else thickness - height


def _spectra(nodes: Nodes, piece: Moments, chunk: slice) -> np.ndarray:
    values = piece.amperes_mm[:, :, chunk]
    spread = nodes.spread(piece.at, values.reshape(len(values), 2 * values.shape[2]))
    return nodes.space.forward(spread.reshape(2, -1, *nodes.shape))


def _flat_kernels(nodes: Nodes, up: float) -> list[np.ndarray]:
    """The way from source to target over the cube of its length, for all three components. The first two are imaginary."""
    def share(way: str):
        def kernel(x: np.ndarray, y: np.ndarray) -> np.ndarray:
            return _TESLA * {"x": x, "y": y, "up": up}[way] / (x**2 + y**2 + up**2) ** 1.5
        return kernel
    return [nodes.space.transform(share("x"), (-1, 1)), nodes.space.transform(share("y"), (1, -1)), nodes.space.transform(share("up"))]


def _upright_kernels(nodes: Nodes, span: tuple[float, float], depth: float) -> list[np.ndarray]:
    """The first two for a straight wire down from one depth to another, in closed form."""
    def share(axis: int):
        def kernel(x: np.ndarray, y: np.ndarray) -> np.ndarray:
            squared = np.maximum(x**2 + y**2, 1e-12)
            upper, lower = ((level - depth) / np.sqrt(squared + (level - depth) ** 2) for level in span)
            return _TESLA * (lower - upper) / squared * (x, y)[axis]
        return kernel
    return [nodes.space.transform(share(0), (-1, 1)), nodes.space.transform(share(1), (1, -1))]
