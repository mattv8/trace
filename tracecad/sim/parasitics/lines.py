"""Cross-section constants of a flat track between layered dielectrics and one or two return planes.

The capacitance comes from the quasi-static spectral method: the layers on each side of the track reduce to one
admittance per spatial frequency, and uniform strips of charge across the width satisfy the constant potential.
Dimensions are in mm; results are per metre.
"""

import cmath
import math
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import pairwise

from .linear import solve

EPS0 = 8.8541878128e-12
MU0 = 4e-7 * math.pi

_STRIPS = 8
_HALVINGS = 45
_DECAY = 18.0  # The integrand beyond the nearest interface has fallen by exp(-2 * 18).
_GAUSS = ((0.1834346424956498, 0.3626837833783620), (0.5255324099163290, 0.3137066458778873),
          (0.7966664774136267, 0.2223810344533745), (0.9602898564975363, 0.1012285362903763))


@dataclass(frozen=True)
class Side:
    """Dielectrics from the track outwards as (thickness, permittivity), ending at a plane or in air."""

    layers: tuple[tuple[float, float], ...]
    plane: bool

    @property
    def depth(self) -> float:
        return sum(thickness for thickness, _ in self.layers)

    @property
    def nearest(self) -> float:
        return self.layers[0][1] if self.layers else 1.0

    def emptied(self) -> "Side":
        return Side(tuple((thickness, 1.0) for thickness, _ in self.layers), self.plane)

    def moved(self, distance: float) -> "Side":
        """The same side with its first dielectric thicker, for receding copper surfaces."""
        (thickness, permittivity), *rest = self.layers
        return Side(((thickness + distance, permittivity), *rest), self.plane)

    def admittance(self, frequency: float) -> float:
        """Relative surface admittance towards this side at a spatial frequency in rad/mm."""
        value = math.inf if self.plane else 1.0
        for thickness, permittivity in reversed(self.layers):
            slope = math.tanh(frequency * thickness)
            if value == math.inf:
                value = permittivity / slope
            else:
                value = permittivity * (value + permittivity * slope) / (permittivity + value * slope)
        return value


@dataclass(frozen=True)
class CrossSection:
    """A track of `width` and `thickness` with what lies below and above its copper."""

    width: float
    thickness: float
    below: Side
    above: Side

    def __post_init__(self):
        if self.width <= 0 or not 0 <= self.thickness <= self.width / 2:
            raise ValueError("track thickness must not exceed half its width")
        if not (self.below.plane or self.above.plane):
            raise ValueError("a line needs a return plane")

    @property
    def height(self) -> float:
        """Dielectric between the copper and its nearest plane."""
        return min(side.depth for side in (self.below, self.above) if side.plane)

    def capacitance(self) -> float:
        """F/m. Copper thickness adds charge on the walls, which see the medium beside the track."""
        bare = _sheet_capacitance(self.width, self.below, self.above)
        if not self.thickness:
            return bare
        beside = self.above.nearest if self.below.plane else self.below.nearest
        emptied = self.below.emptied(), self.above.emptied()
        return bare + beside * (_sheet_capacitance(self.width + self._widening(), *emptied)
                                - _sheet_capacitance(self.width, *emptied))

    def end_extension(self) -> float:
        """Length in mm that has the capacitance of the field at an open end of the track.

        Kirschning, Jansen and Koster, Electronics Letters 17, 123 (1981), as given in the Qucs technical papers.
        """
        plane = self.below if self.below.plane else self.above
        permittivity = plane.depth / sum(thickness / value for thickness, value in plane.layers)
        emptied = replace(self, below=self.below.emptied(), above=self.above.emptied())
        effective, ratio = self.capacitance() / emptied.capacitance(), self.width / self.height
        q1 = (0.434907 * (effective**0.81 + 0.26) / (effective**0.81 - 0.189)
              * (ratio**0.8544 + 0.236) / (ratio**0.8544 + 0.87))
        q2 = 1 + ratio**0.371 / (2.358 * permittivity + 1)
        q3 = 1 + 0.5274 / effective**0.9236 * math.atan(0.084 * ratio ** (1.9413 / q2))
        q4 = 1 + 0.0377 * (6 - 5 * math.exp(0.036 * (1 - permittivity))) * math.atan(0.067 * ratio**1.456)
        q5 = 1 - 0.218 * math.exp(-7.5 * ratio)
        return self.height * q1 * q3 * q5 / q4

    def surface_inductance(self) -> float:
        """H/m when all current flows on the copper surfaces: the high-frequency limit."""
        emptied = self.below.emptied(), self.above.emptied()
        return MU0 * EPS0 / _sheet_capacitance(self.width + self._widening(), *emptied)

    def skin_resistance(self, resistivity_ohm_m: float, frequency_hz: float) -> float:
        """Ohm/m of track and planes together once the skin depth is thin (incremental inductance rule)."""
        surface_ohm = math.sqrt(math.pi * frequency_hz * MU0 * resistivity_ohm_m)
        recession = 1e-3 * min(self.thickness or self.width, self.height)
        sides = [side.moved(2 * recession) if side.plane else side for side in (self.below, self.above)]
        receded = CrossSection(self.width - 2 * recession, self.thickness - 2 * recession, *sides)
        slope = (receded.surface_inductance() - self.surface_inductance()) / (recession * 1e-3)
        return surface_ohm / MU0 * slope

    def _widening(self) -> float:
        # Hammerstad and Jensen, IEEE MTT-S 1980: the width of a sheet with the same charge in air.
        if not self.thickness:
            return 0.0
        thickness, height = self.thickness, self.height
        taper = math.tanh(math.sqrt(6.517 * self.width / height)) ** 2
        return thickness / math.pi * math.log(1 + 4 * math.e * height / thickness * taper)


def mean_log_distance(lateral: float, vertical: float, first_width: float, second_width: float) -> float:
    """Logarithm of the geometric mean distance between two parallel tapes."""
    def primitive(offset: float) -> float:
        squared = offset * offset + vertical * vertical
        if squared == 0:
            return 0.0
        turn = 2 * vertical * offset * math.atan(offset / vertical) if vertical else 0.0
        return ((offset * offset - vertical * vertical) / 2 * math.log(squared) - 1.5 * offset * offset + turn) / 2

    outer, inner = (first_width + second_width) / 2, (first_width - second_width) / 2
    return (primitive(lateral + outer) + primitive(lateral - outer)
            - primitive(lateral + inner) - primitive(lateral - inner)) / (first_width * second_width)


def shared_over_plane(lateral: float, first_height: float, second_height: float) -> float:
    """H/m of mutual inductance between two thin parallel wires over a plane."""
    squared = lateral**2 + (first_height - second_height) ** 2
    return MU0 / (4 * math.pi) * math.log1p(4 * first_height * second_height / squared)


def taken_beside(distance: float, height: float, level: float) -> float:
    """H/m that closed copper takes from a thin wire over a plane, if it fills one level from `distance` beside the wire on.

    The map z = c (v - ln v - 1) + i level with c = level / pi takes the upper half plane onto the space over the plane
    around this half sheet, whose edge lies at v = 1.
    """
    scale = level / math.pi
    rise, along = (height - level) / scale, 1 - distance / scale
    low, high = max(0.0, -rise), math.pi
    for _ in range(_HALVINGS):
        angle = (low + high) / 2
        radius = (rise + angle) / math.sin(angle)
        low, high = (angle, high) if radius * math.cos(angle) - math.log(radius) > along else (low, angle)
    image = cmath.rect(radius, angle)
    return MU0 / (2 * math.pi) * math.log(height * abs(image) / (image.imag * scale * abs(image - 1)))


def plane_loss(width: float, distance: float, sheet_ohm: float) -> float:
    """Ohm/m of a thin plane carrying the mirrored current of a track `distance` above its middle."""
    ratio = width / (2 * distance)
    spread = 2 / width * math.atan(ratio) - 2 * distance / width**2 * math.log1p(ratio**2)
    return sheet_ohm * spread / math.pi * 1e3


@lru_cache(maxsize=4096)
def _sheet_capacitance(width: float, below: Side, above: Side) -> float:
    image = 2 * min(side.depth for side in (below, above) if side.plane)
    contact = above.nearest + below.nearest
    edges = [width / 2 * math.sin(math.pi * k / 2 / _STRIPS) for k in range(_STRIPS + 1)]
    strips = [((inner + outer) / 2, outer - inner) for inner, outer in pairwise(edges)]
    potential = [[0.0] * _STRIPS for _ in strips]
    for frequency, weight in _frequencies(width, image, below, above):
        # What the layers add to a track in one mean dielectric with its nearest mirror image.
        correction = (1 / (below.admittance(frequency) + above.admittance(frequency))
                      - (1 - math.exp(-frequency * image)) / contact) * weight / frequency
        shape = [math.cos(frequency * centre) * math.sin(frequency * size / 2) / (frequency * size / 2)
                 for centre, size in strips]
        for i in range(_STRIPS):
            for j in range(i + 1):
                potential[i][j] += correction * shape[i] * shape[j]
    for i, (first, first_width) in enumerate(strips):
        for j, (second, second_width) in enumerate(strips[:i + 1]):
            closed = sum(mean_log_distance(offset, image, first_width, second_width)
                         - mean_log_distance(offset, 0.0, first_width, second_width)
                         for offset in (first - second, first + second)) / 2
            potential[i][j] = potential[j][i] = potential[i][j] + closed / contact
    charge, = solve(potential, [[1.0] * _STRIPS])
    return math.pi * EPS0 * sum(charge)


def _frequencies(width: float, image: float, below: Side, above: Side):
    """Quadrature points and weights: fine near zero, then at least two panels per oscillation."""
    nearest = min([side.layers[0][0] for side in (below, above) if side.layers])
    limit = _DECAY / min(nearest, image / 2)
    start, step = 0.0, min(0.5 / image, 0.5 / width)
    while start < limit:
        for node, weight in _GAUSS:
            for sign in (-1, 1):
                yield start + step / 2 * (1 + sign * node), weight * step / 2
        start += step
        step = min(2 * step, math.pi / width, limit / 4)
