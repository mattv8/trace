"""Partial inductances of straight conductor pieces, alone or above a return plane.

Each piece carries a uniform current. Parallel pieces act at the geometric mean distance of their cross-sections
(Rosa, Bulletin of the Bureau of Standards 4, 1908); others act along their centre lines (Grover, Inductance
Calculations, chapter 7). Dimensions are in mm.
"""

import math
from dataclasses import dataclass, replace

from .lines import mean_log_distance

HENRY_PER_MM = 1e-10  # mu0 / (4 pi)
_PARALLEL = 1e-10  # Squared sine below which two directions count as parallel.
_SLIMMEST = 0.05  # A square bar looks like a filament, which the sheet formula only approaches.

Vector = tuple[float, float, float]


@dataclass(frozen=True)
class Piece:
    """A straight track, or a plated barrel when `radius` is set."""

    start: Vector
    end: Vector
    width: float = 0.0
    thickness: float = 0.0
    radius: float = 0.0

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end)

    @property
    def vertical(self) -> bool:
        return self.radius > 0

    @property
    def own_distance(self) -> float:
        """Geometric mean distance of the cross-section from itself."""
        if self.vertical:
            return self.radius
        # A bar acts like a sheet as wide as its width and thickness together.
        return math.exp(-1.5) * (self.width + self.thickness)

    @property
    def apparent_width(self) -> float:
        """Width of the sheet that looks the same from a distance: thickness cancels part of the bar's width."""
        return self.width * math.sqrt(max(1 - (self.thickness / self.width) ** 2, _SLIMMEST**2))

    def mirrored(self, plane: float) -> "Piece":
        """The image in a plane at this depth. It carries the current backwards along the plane."""
        flip = [(x, y, 2 * plane - z) for x, y, z in (self.start, self.end)]
        return replace(self, start=flip[1], end=flip[0])


def mutual(first: Piece, second: Piece) -> float:
    """Partial mutual inductance in H; the self inductance when both are the same piece."""
    if not first.length or not second.length:
        return 0.0
    along = _difference(first.end, first.start), _difference(second.end, second.start)
    cosine = _dot(*along) / (first.length * second.length)
    if abs(cosine) < 1e-12:
        return 0.0
    return HENRY_PER_MM * cosine * reciprocal_distance(first, second)


def reciprocal_distance(first: Piece, second: Piece) -> float:
    """Double integral of 1/r along both pieces, in mm."""
    a, b = _difference(first.end, first.start), _difference(second.end, second.start)
    cosine = max(-1.0, min(1.0, _dot(a, b) / (first.length * second.length)))
    if 1 - cosine * cosine < _PARALLEL:
        return _parallel(first, second, math.copysign(1.0, cosine))
    return _skew(first, second, cosine)


def _parallel(first: Piece, second: Piece, sense: float) -> float:
    length, other = first.length, second.length
    axis = tuple(value / length for value in _difference(first.end, first.start))
    near = _difference(second.start if sense > 0 else second.end, first.start)
    start = _dot(near, axis)
    aside = tuple(value - start * part for value, part in zip(near, axis))
    distance = _mean_distance(first, second, aside)

    def primitive(offset: float) -> float:
        return offset * math.asinh(offset / distance) - math.hypot(offset, distance)

    return primitive(start + other) - primitive(start) - primitive(start + other - length) + primitive(start - length)


def _mean_distance(first: Piece, second: Piece, aside: Vector) -> float:
    lateral, depth = math.hypot(aside[0], aside[1]), abs(aside[2])
    if first.vertical:
        return max(lateral, (first.radius + second.radius) / 2)
    if lateral < 1e-9 and depth < 1e-9:
        widths = first.width + first.thickness, second.width + second.thickness
        return math.exp(mean_log_distance(0.0, 0.0, *widths))
    return math.exp(mean_log_distance(lateral, depth, first.apparent_width, second.apparent_width))


def _skew(first: Piece, second: Piece, cosine: float) -> float:
    a, b, c, d = first.start, first.end, second.start, second.end
    length, other = first.length, second.length
    # Pieces that can touch act at the distance of their cross-sections, as collinear ones do.
    apart_in_depth = not first.vertical and not second.vertical and abs(a[2] - c[2]) > 1e-9
    gap = 0.0 if apart_in_depth else (first.own_distance + second.own_distance) / 2
    r1, r2, r3, r4 = (math.hypot(math.dist(p, q), gap) for p, q in ((b, d), (b, c), (a, c), (a, d)))
    sine_squared = 1 - cosine * cosine
    sine = math.sqrt(sine_squared)
    alpha = 2 * length * other * cosine
    denominator = 4 * length**2 * other**2 * sine_squared
    toward = r2**2 - r3**2 - length**2
    across = r4**2 - r3**2 - other**2
    u = length * (2 * other**2 * toward + alpha * across) / denominator
    v = other * (2 * length**2 * across + alpha * toward) / denominator
    apart = math.sqrt(max(r3**2 - u * u - v * v + 2 * u * v * cosine, 0.0))
    total = 2 * ((u + length) * math.atanh(other / (r1 + r2)) + (v + other) * math.atanh(length / (r1 + r4))
                 - u * math.atanh(other / (r3 + r4)) - v * math.atanh(length / (r2 + r3)))
    if apart < 1e-9:
        return total

    def corner(first_end: float, second_end: float, distance: float) -> float:
        return math.atan((apart**2 * cosine + first_end * second_end * sine_squared) / (apart * distance * sine))

    solid = corner(u + length, v + other, r1) - corner(u + length, v, r2) + corner(u, v, r3) - corner(u, v + other, r4)
    return total - solid * apart / sine


def _difference(first: Vector, second: Vector) -> Vector:
    return first[0] - second[0], first[1] - second[1], first[2] - second[2]


def _dot(first: Vector, second: Vector) -> float:
    return first[0] * second[0] + first[1] * second[1] + first[2] * second[2]
