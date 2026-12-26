"""Free-space integrals of 1 / (4 pi R) between flat square cells, and convolutions with them on a grid.

Fields decay slowly, so the transforms cover twice the board: every pair of cells then meets once and no copy of the board
shows up beside it. All lengths of one call share a unit.
"""

import math
from collections.abc import Callable

import numpy as np
from scipy import fft

_FAR = 40.0  # Cells from which on two of them act like points.
_TINY = 1e-300


def between_cells(dx: np.ndarray, dy: np.ndarray, z: float, pitch: float) -> np.ndarray:
    """The integral over both of two parallel square cells, divided by the area of one."""
    dx, dy = np.abs(dx), np.abs(dy)
    distance = np.sqrt(dx**2 + dy**2 + z**2)
    result = pitch**2 / (4 * math.pi * np.maximum(distance, _TINY))
    near = distance < _FAR * pitch
    x, y, total = dx[near], dy[near], 0.0
    for i, first in ((-1, 1), (0, -2), (1, 1)):
        for j, second in ((-1, 1), (0, -2), (1, 1)):
            total = total + first * second * _fourfold(x + i * pitch, y + j * pitch, z)
    result[near] = total / (4 * math.pi * pitch**2)
    return result


def _fourfold(a: np.ndarray, b: np.ndarray, z: float) -> np.ndarray:
    """1 / R integrated twice along either axis (A. E. Ruehli and P. A. Brennan, IEEE Trans. MTT-21, 76, 1973)."""
    r = np.sqrt(a**2 + b**2 + z**2)
    turn = b * z * a * np.arctan(a * b / (r * z + _TINY)) if z else 0.0
    return ((b**2 - z**2) / 2 * _logarithm(a, b, z) + (a**2 - z**2) / 2 * _logarithm(b, a, z)
            - (b**2 - 2 * z**2 + a**2) * r / 6 - turn)


def _logarithm(along: np.ndarray, across: np.ndarray, z: float) -> np.ndarray:
    return along * np.arcsinh(along / np.maximum(np.hypot(across, z), _TINY))


def point_to_cell(dx: np.ndarray, dy: np.ndarray, z: float, pitch: float) -> np.ndarray:
    """The mean over a square cell, seen from a point."""
    distance = np.sqrt(dx**2 + dy**2 + z**2)
    result = 1 / (4 * math.pi * np.maximum(distance, _TINY))
    near = distance < _FAR * pitch
    x, y, half, total = dx[near], dy[near], pitch / 2, 0.0
    for i in (-1, 1):
        for j in (-1, 1):
            total = total + i * j * _twofold(x + i * half, y + j * half, z)
    result[near] = total / (4 * math.pi * pitch**2)
    return result


def _twofold(a: np.ndarray, b: np.ndarray, z: float) -> np.ndarray:
    r = np.sqrt(a**2 + b**2 + z**2)
    turn = z * np.arctan(a * b / (r * z + _TINY)) if z else 0.0
    return a * np.arcsinh(b / np.maximum(np.hypot(a, z), _TINY)) + b * np.arcsinh(a / np.maximum(np.hypot(b, z), _TINY)) - turn


class Space:
    """Convolutions between arrays of one size. With `copies` = 1 the board is its own neighbour on all sides."""

    def __init__(self, size: tuple[int, int], pitch: float, copies: int = 2):
        self.size, self.pitch = size, pitch
        self.padded = tuple(fft.next_fast_len(copies * count, real=True) for count in size)
        self.spectrum = self.padded[0], self.padded[1] // 2 + 1

    @property
    def frequencies(self) -> int:
        return math.prod(self.spectrum)

    def transform(self, kernel: Callable[[np.ndarray, np.ndarray], np.ndarray], odd: tuple[int, int] = (1, 1)) -> np.ndarray:
        """A kernel of the way from source to target in its transformed form. `odd` is -1 along the axis that flips its sign.

        The transform of an even kernel is real, that of an odd one imaginary: only its imaginary part comes back.
        """
        nx, ny = self.size
        x, y = np.arange(nx) * self.pitch, np.arange(ny) * self.pitch
        quarter = kernel(*np.meshgrid(x, y, indexing="ij"))
        full = np.zeros(self.padded, np.float32)
        full[:nx, :ny] = quarter
        full[-nx + 1:, :ny] = odd[0] * quarter[:0:-1]
        full[:nx, -ny + 1:] = odd[1] * quarter[:, :0:-1]
        full[-nx + 1:, -ny + 1:] = odd[0] * odd[1] * quarter[:0:-1, :0:-1]
        spectrum = fft.rfft2(full)
        return (spectrum.real if odd == (1, 1) else spectrum.imag).astype(np.float32)

    def forward(self, values: np.ndarray) -> np.ndarray:
        return fft.rfft2(np.asarray(values, np.float32), self.padded)

    def back(self, spectrum: np.ndarray) -> np.ndarray:
        return fft.irfft2(spectrum, self.padded, overwrite_x=True)[..., :self.size[0], :self.size[1]]
