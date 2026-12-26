"""The electric field of all copper at given voltages in a layered board.

Charge sits on the cells that copper covers. In the transformed plane every layer couples only to its neighbours through the
dielectric between them, so the potential of any charge follows from a small matrix per spatial frequency.
"""

import itertools
import math
from collections.abc import Callable, Mapping, Sequence

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

from tracecad.sim.parasitics.lines import EPS0
from tracecad.sim.parasitics.stack import Stackup

from .crew import side_by_side
from .kernels import Space
from .raster import Grid, coverage

_LEAST_SHARE = 0.1  # Of a cell that copper has to cover.
_WALLS = 0.65  # Copper thicknesses by which charge on its walls widens it (E. Hammerstad and O. Jensen, 1980).
_CONCENTRATION = 1.0  # Fitted to `lines.py`: how much closer charge sits together in a partly covered cell.
_TOLERANCE = 5e-3
_MOST_STEPS = 200
_MM_PER_M = 1e3
_REAL, _COMPLEX = 4, 8  # Bytes of a number in single precision.
_TRANSFORMS = 4
_COPPER_BYTES = 28  # The net of every cell of a layer, its share, and how much closer its charge sits.
_ROWS = 64  # Of spatial frequencies whose matrices are made at once.


def bytes_per_cell(layers: int, patterns: int) -> tuple[int, int]:
    """What `Plates` and their `Potentials` hold for every cell, and what one part of the work needs on top: the solution for a
    pattern or the field at a height. The transforms cover four times the board and keep half of it, and the first guess has a
    quarter of that."""
    matrices, copper = _REAL * layers**2 * 5 // 2, _COPPER_BYTES * layers
    return matrices + copper + 2 * _COMPLEX * 2 * patterns, max(_TRANSFORMS * _COMPLEX * layers * 2, 2 * 3 * _REAL * patterns)


class Plates:
    """`copper` lists nets and shapes on every layer."""

    def __init__(self, grid: Grid, stack: Stackup, copper: Mapping[str, Sequence[tuple[str, BaseGeometry]]]):
        self.grid, self._names = grid, stack.names
        self._space = Space(grid.size, grid.pitch)
        self.nets: tuple[str, ...] = tuple(dict.fromkeys(net for shapes in copper.values() for net, _ in shapes))
        numbers, shares = [], []
        for layer in self._names:
            wall = _WALLS * stack.layers[layer][1]
            shapes = [(net, shapely.buffer(area, wall, quad_segs=1)) for net, area in copper.get(layer, ())]
            label, share, nets = coverage(grid, shapes)
            lookup = np.array([0, *(self.nets.index(net) + 1 for net in nets)])
            numbers.append(np.where(share >= _LEAST_SHARE, lookup[label], 0))
            shares.append(share)
        self._net = np.stack(numbers)
        self._kx, self._ky = _frequencies(self._space)
        self._k = _sizes(self._space)
        self._soft = _by_layer(self._space, stack, lambda stiff, evenness: np.linalg.inv(stiff) * evenness)
        # The first guess of every step needs no room beside the board.
        self._close = Space(grid.size, grid.pitch, copies=1)
        self._stiff = _by_layer(self._close, stack, lambda stiff, evenness: stiff / evenness)
        self.covered = np.stack(shares)[0] >= 0.5
        mean = [sum(pair) / 2 for pair in _beside(stack)]
        narrow = (1 / np.clip(np.stack(shares), _LEAST_SHARE, 1) - 1) * _CONCENTRATION * grid.pitch / math.pi
        self._crowded = (narrow / np.array(mean)[:, None, None]).astype(np.float32)

    @property
    def _solving_bytes(self) -> int:
        """What the solution for one pattern holds at once, mostly transforms of all layers."""
        return _TRANSFORMS * _COMPLEX * len(self._names) * self._space.frequencies

    def _solve(self, volts: np.ndarray) -> np.ndarray:
        """Relative charge density, V / mm, that holds every cell of copper at its net's voltage."""
        copper = self._net > 0
        target = np.append(0.0, volts)[self._net].astype(np.float32)

        def apply(charge: np.ndarray) -> np.ndarray:
            return (_through(self._space, self._soft, charge) + self._crowded * charge) * copper

        def precondition(rest: np.ndarray) -> np.ndarray:
            return _through(self._close, self._stiff, rest) * copper
        charge, rest = np.zeros_like(target), target
        better = precondition(rest)
        direction, energy = better, float((rest * better).sum(dtype=float))
        goal = _TOLERANCE**2 * energy
        for _ in range(_MOST_STEPS):
            if energy <= goal:
                break
            image = apply(direction)
            step = energy / float((direction * image).sum(dtype=float))
            charge = charge + step * direction
            rest = rest - step * image
            better = precondition(rest)
            energy, previous = float((rest * better).sum(dtype=float)), energy
            direction = better + energy / previous * direction
        return charge

    def charges(self, volts: Mapping[str, np.ndarray]) -> np.ndarray:
        """Coulomb on every cell [pattern, layer, i, j] for the voltage patterns of each net."""
        patterns = np.stack([volts[net] for net in self.nets])
        area = self.grid.pitch**2 / _MM_PER_M
        return np.stack([self._solve(pattern) for pattern in patterns.T]) * EPS0 * area

    def solved(self, volts: Mapping[str, np.ndarray], progress: Callable[[float], None] = lambda share: None) -> "Potentials":
        """The potential of the outer copper layers for every voltage pattern of the nets."""
        patterns = np.stack([volts[net] for net in self.nets])

        def outer(pattern: np.ndarray) -> np.ndarray:
            spectra = self._space.forward(self._solve(pattern))
            return np.stack([sum(self._soft[layer, other] * spectra[other] for other in range(len(spectra))) for layer in (0, -1)])

        sides = []
        for side in side_by_side(outer, patterns.T, self._solving_bytes):
            sides.append(side)
            progress(len(sides) / patterns.shape[1])
        return Potentials(self, np.stack(sides).astype(np.complex64))


class Potentials:
    """The solved potentials, from which the field at any height follows by itself."""

    def __init__(self, plates: Plates, sides: np.ndarray):
        self._plates, self._sides = plates, sides

    @property
    def level_bytes(self) -> int:
        """What the field at one height needs, with the copy in which its strongest points are looked for."""
        return 2 * 3 * _REAL * len(self._sides) * self._plates.grid.cells

    def at_height(self, height: float) -> np.ndarray:
        """V / mm [pattern, i, j, x y up] in the middle of all cells: above the upper copper, or below the lower one if negative."""
        plates, fade = self._plates, np.exp(-self._plates._k * abs(height))
        parts = [(way * fade).astype(np.complex64) for way in (-1j * plates._kx, -1j * plates._ky, math.copysign(1, height) * plates._k)]
        field = np.empty((len(self._sides), *plates.grid.size, 3), np.float32)
        for pattern, sides in enumerate(self._sides):
            for component, part in enumerate(parts):
                field[pattern, ..., component] = plates._space.back(sides[int(height < 0)] * part)
        return field

    def along_the_surface(self) -> np.ndarray:
        """V / mm [pattern, i, j, x y up] beside the upper copper and along the board. Copper itself has none."""
        plates = self._plates
        potential = plates._space.back(self._sides[:, 0].copy())
        field = np.zeros((*potential.shape, 3), np.float32)
        for axis in (0, 1):
            field[..., axis] = -np.gradient(potential, plates.grid.pitch, axis=axis + 1)
        field[:, plates.covered] = 0.0
        return field


def _through(space: Space, matrix: np.ndarray, values: np.ndarray) -> np.ndarray:
    spectra = space.forward(values)
    return space.back(np.stack([sum(factor * spectrum for factor, spectrum in zip(row, spectra)) for row in matrix]))


def _by_layer(space: Space, stack: Stackup, made: Callable[[np.ndarray, np.ndarray], np.ndarray]) -> np.ndarray:
    """A matrix made of the stiffness and the evenness at every spatial frequency, the two layers first, so that every product
    runs through memory in one go. It comes in portions, because the steps on the way need several times its room."""
    size, evenness, count = _sizes(space), _evenness(space), len(stack.names)
    result = np.empty((count, count, *size.shape), np.float32)
    for first in range(0, len(size), _ROWS):
        rows = slice(first, first + _ROWS)
        result[:, :, rows] = np.moveaxis(made(_stiffness(size[rows], stack), evenness[rows, :, None, None]), (2, 3), (0, 1))
    return result


def _sizes(space: Space) -> np.ndarray:
    # The lowest frequencies stand for the copies of the board that a transform implies.
    return np.maximum(np.hypot(*_frequencies(space)), math.pi / (2 * max(space.size) * space.pitch))


def _stiffness(size: np.ndarray, stack: Stackup) -> np.ndarray:
    """The charge that potentials on the layers need at spatial frequencies of this size, without the vacuum's constant."""
    names, k = stack.names, size.astype(np.float32)
    stiff = np.zeros((*k.shape, len(names), len(names)), np.float32)
    stiff[..., 0, 0] += k
    stiff[..., -1, -1] += k
    for index, (upper, lower) in enumerate(itertools.pairwise(names)):
        gap = stack.middle(lower) - stack.middle(upper) - (stack.layers[lower][1] + stack.layers[upper][1]) / 2
        reach = np.minimum(k * gap, 40)
        own, across = stack.permittivity[index] * k / np.tanh(reach), stack.permittivity[index] * k / np.sinh(reach)
        stiff[..., index, index] += own
        stiff[..., index + 1, index + 1] += own
        stiff[..., index, index + 1] -= across
        stiff[..., index + 1, index] -= across
    return stiff


def _frequencies(space: Space) -> tuple[np.ndarray, np.ndarray]:
    rows, columns = space.padded
    return 2 * math.pi * np.fft.fftfreq(rows, space.pitch)[:, None], 2 * math.pi * np.fft.rfftfreq(columns, space.pitch)[None, :]


def _evenness(space: Space) -> np.ndarray:
    """What charge spread evenly over a cell keeps of a point's."""
    return np.multiply(*(np.sinc(k * space.pitch / 2 / math.pi) for k in _frequencies(space)))


def _beside(stack: Stackup) -> list[tuple[float, float]]:
    """Permittivities above and below every layer."""
    inner = list(stack.permittivity)
    return list(zip([1.0, *inner], [*inner, 1.0]))
