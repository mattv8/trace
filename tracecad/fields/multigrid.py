"""Voltages in resistive networks: elimination for small ones, and for large ones conjugate gradients on ever coarser copies.

Nodes of one piece that lie in the same square and are connected there become one node of the next copy (smoothed
aggregation, P. Vanek, J. Mandel and M. Brezina, Computing 56, 179, 1996). So a gap in the copper stays one at every size.
"""

import numpy as np
from scipy import linalg, sparse
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu

_DIRECT = 60_000  # Nodes up to which elimination is faster and small enough.
_AT_ONCE = 8  # Patterns of current, to bound the memory.
_COARSEST = 600
_GROWTH = 3.0  # Side of a square against that of the copy before.
_SMOOTHINGS = 2
_DAMPING = 1.2  # Against the sum of a row's sizes, for which anything below 2 converges.
_TOLERANCE = 1e-8
_MOST_STEPS = 400
_VANISHING = 1e-10


def voltages(matrix: sparse.csr_array, places: np.ndarray, piece: np.ndarray, currents: np.ndarray) -> np.ndarray:
    """Voltages with matrix @ voltages = currents, which must add up to zero in every connected piece."""
    if matrix.shape[0] > _DIRECT:
        solver, result = Multigrid(matrix, places, piece), np.empty(currents.shape, np.float32)
        for first in range(0, currents.shape[1], _AT_ONCE):
            result[:, first:first + _AT_ONCE] = solver.solve(currents[:, first:first + _AT_ONCE])
        return result
    grounded = np.unique(connected_components(matrix, directed=False)[1], return_index=True)[1]
    free = np.setdiff1d(np.arange(matrix.shape[0]), grounded)
    result = np.zeros(currents.shape)
    if len(free):
        factor = splu(sparse.csc_array(matrix[free][:, free], dtype=float), permc_spec="MMD_AT_PLUS_A", options={"SymmetricMode": True})
        result[free] = factor.solve(currents[free].astype(float))
    return result


class Multigrid:
    """Solves matrix @ voltages = currents for a symmetric matrix whose rows sum to zero."""

    def __init__(self, matrix: sparse.csr_array, places: np.ndarray, piece: np.ndarray):
        self.steps = 0
        self._levels = []
        side = _GROWTH * _spacing(matrix, places)
        while matrix.shape[0] > _COARSEST:
            group, count = _connected_in_squares(matrix, places, piece, side)
            side *= _GROWTH
            if count > 0.8 * matrix.shape[0]:
                if side > 100 * _GROWTH * np.ptp(places, axis=0).max():
                    break
                continue
            inverse = _DAMPING / np.maximum(np.asarray(abs(matrix).sum(axis=1)).ravel(), 1e-300)
            single = sparse.csr_array((np.ones(len(group)), (np.arange(len(group)), group)), shape=(len(group), count))
            up = sparse.csr_array(single - sparse.diags_array(inverse) @ (matrix @ single))
            self._levels.append((matrix, up, up.T.tocsr(), inverse[:, None]))
            matrix = sparse.csr_array(up.T @ matrix @ up)
            sizes = np.bincount(group, minlength=count)
            places = np.stack([np.bincount(group, axis, count) / sizes for axis in places.T], axis=1)
            piece = piece[np.unique(group, return_index=True)[1]]
        self._last = linalg.pinvh(matrix.toarray(), rtol=_VANISHING)

    def solve(self, currents: np.ndarray) -> np.ndarray:
        """Voltages for every column of currents, each of which must add up to zero in every connected piece."""
        matrix = self._levels[0][0] if self._levels else None
        if matrix is None:
            return self._last @ currents
        voltages = np.zeros_like(currents, dtype=float)
        rest = currents.astype(float)
        better = self._cycle(rest)
        direction, energy = better, np.einsum("ij,ij->j", rest, better)
        goal = _TOLERANCE**2 * energy
        self.steps = 0
        while (energy > goal).any():
            self.steps += 1
            if self.steps > _MOST_STEPS:
                raise ValueError("the voltages in the copper could not be calculated")
            image = matrix @ direction
            active = energy > goal
            step = np.where(active, energy / np.where(active, np.einsum("ij,ij->j", direction, image), 1), 0)
            voltages += step * direction
            rest = rest - step * image
            better = self._cycle(rest)
            energy, previous = np.where(active, np.einsum("ij,ij->j", rest, better), energy), energy
            direction = better + energy / np.where(active, previous, 1) * active * direction
        return voltages

    def _cycle(self, rest: np.ndarray, level: int = 0) -> np.ndarray:
        if level == len(self._levels):
            return self._last @ rest
        matrix, up, down, inverse = self._levels[level]
        result = inverse * rest
        for _ in range(_SMOOTHINGS - 1):
            result += inverse * (rest - matrix @ result)
        result += up @ self._cycle(down @ (rest - matrix @ result), level + 1)
        for _ in range(_SMOOTHINGS):
            result += inverse * (rest - matrix @ result)
        return result


def _spacing(matrix: sparse.csr_array, places: np.ndarray) -> float:
    links = sparse.triu(matrix, 1).tocoo()
    lengths = np.linalg.norm(places[links.row] - places[links.col], axis=1)
    lengths = lengths[lengths > 0]
    return float(np.quantile(lengths, 0.1)) if len(lengths) else 1.0


def _connected_in_squares(matrix: sparse.csr_array, places: np.ndarray, piece: np.ndarray, side: float) -> tuple[np.ndarray, int]:
    square = np.floor((places - places.min(axis=0)) / side + 1e-6).astype(np.int64)
    name = (square[:, 0] * (int(square[:, 1].max()) + 1) + square[:, 1]) * (int(piece.max()) + 1) + piece
    links = matrix.tocoo()
    near = (name[links.row] == name[links.col]) & (links.data < 0)
    graph = sparse.coo_array((np.ones(near.sum(), np.int8), (links.row[near], links.col[near])), shape=matrix.shape)
    count, group = connected_components(graph, directed=False)
    return group, count
