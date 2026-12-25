"""Tracks of one net that run side by side over a plane: what they share, and how each draws the other's current to its edges."""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations, pairwise

from .layout import Track
from .linear import Matrix, plus, solve
from .lines import MU0, mean_log_distance, shared_over_plane

_STRIPS = 8
_CLOSEST_MM = 1e-3  # Tracks of one net may lie on each other.
_FAR = 3.0  # Widths of the wider track. Beyond, gathering changes an inductance by less than 0.2 %.


@dataclass(frozen=True)
class Pair:
    """Two tracks by index with the length in m they run side by side.

    `alignment` is the cosine between their directions, `mutual` their mutual inductance in H/m. For currents that both follow
    the first track, `eased` tells in H/m what their inductances lose when current gathers where the tracks face each other,
    and `squares` how many squares of copper per metre that adds to their loss.
    """

    first: int
    second: int
    length: float
    alignment: float
    mutual: float
    eased: Matrix
    squares: Matrix


def side_by_side(tracks: list[tuple[int, Track]], heights: Mapping[str, float]) -> list[Pair]:
    """All pairs of tracks on one side of a plane, whose signed height over each layer is given."""
    result = []
    for (i, one), (j, other) in combinations(tracks, 2):
        levels = heights[one.layer], heights[other.layer]
        if levels[0] * levels[1] > 0 and (place := placed(one, other)):
            together, apart, alignment = place
            lateral = max(apart, _CLOSEST_MM)
            result.append(Pair(i, j, together * 1e-3, alignment, shared_over_plane(lateral, *levels),
                               *_gathered((one.width, other.width), lateral, (abs(levels[0]), abs(levels[1])))))
    return result


def placed(one: Track, other: Track) -> tuple[float, float, float] | None:
    """Length side by side, least distance between the middle lines there, and the cosine between the directions."""
    (ax, ay), (bx, by) = one.start, one.end
    cosine, sine = (bx - ax) / one.length, (by - ay) / one.length
    along, aside = zip(*(((x - ax) * cosine + (y - ay) * sine, (y - ay) * cosine - (x - ax) * sine)
                         for x, y in (other.start, other.end)))
    together = min(one.length, max(along)) - max(0.0, min(along))
    if together <= 0:
        return None
    apart = 0.0 if aside[0] * aside[1] < 0 else min(map(abs, aside))
    return together, apart, (along[1] - along[0]) / other.length


def between(currents: Matrix, pair: tuple[int, int, float], form: Matrix) -> Matrix:
    """A quadratic form of the currents in two tracks, for the currents at the terminals. The pair has both indices and the
    cosine between the directions."""
    first, second, alignment = pair
    sign = math.copysign(1.0, alignment)
    both = [(row[first], sign * row[second]) for row in currents]
    return [[sum(a * form[i][j] * b for i, a in enumerate(one) for j, b in enumerate(other)) for other in both] for one in both]


def lost_together(losses: list[float], currents: Matrix, pairs: Iterable[tuple[int, int, float]], most: Iterable[float]) -> Matrix:
    """What tracks side by side lose more together than each alone, for currents in the same direction: at most what they
    share."""
    result = [[0.0] * len(currents) for _ in currents]
    for pair, shared in zip(pairs, most):
        lost = min(shared, math.sqrt(losses[pair[0]] * losses[pair[1]]))
        result = plus(result, between(currents, pair, [[1.0, 1.0], [1.0, 1.0]]), lost / 2)
    return result


def loss_beside_turn(width: float, turn_width: float, lateral: float, height: float, turn_height: float) -> float:
    """Squares of copper per metre that a closed turn beside a track adds to its loss, in the turn and in the crowded track."""
    alone, together, linked, strips = _divisions((width, turn_width), lateral, (height, turn_height))
    induced = -_dot(together[0], linked[1]) / _dot(together[1], linked[1])
    crowded = [one + induced * other for one, other in zip(*together)]
    return sum((after**2 - before**2) / size for after, before, size in zip(crowded, alone[0], strips)) * 1e3


def _gathered(widths: tuple[float, float], lateral: float, heights: tuple[float, float]) -> tuple[Matrix, Matrix]:
    """From the division of current in each track alone to the one that stores the least energy in both together."""
    one_piece = heights[0] == heights[1] and lateral <= sum(widths) / 2
    if one_piece or math.hypot(lateral, heights[0] - heights[1]) > _FAR * max(widths):
        return [[0.0, 0.0], [0.0, 0.0]], [[0.0, 0.0], [0.0, 0.0]]
    alone, together, linked, strips = _divisions(widths, lateral, heights)
    eased = [[_dot(alone[i], linked[2 + j]) - _dot(together[i], linked[j]) for j in (0, 1)] for i in (0, 1)]
    squares = [[sum((a * b - c * d) / size for a, b, c, d, size in zip(together[i], together[j], alone[i], alone[j], strips)) * 1e3
                for j in (0, 1)] for i in (0, 1)]
    return eased, squares


@lru_cache(maxsize=4096)
def _divisions(widths: tuple[float, float], lateral: float, heights: tuple[float, float]) -> tuple[Matrix, Matrix, Matrix, list[float]]:
    """One ampere in the first or the second of two tracks, over strips of both: with each track alone, and as it settles
    beside the other. Then the flux in H/m that the settled and the separate currents link with every strip, and the width
    of the strips in mm."""
    strips = [(place + (left + right) / 2, height, right - left)
              for place, height, width in zip((0.0, lateral), heights, widths)
              for left, right in pairwise(-width / 2 * math.cos(math.pi * k / _STRIPS) for k in range(_STRIPS + 1))]
    flux = [[MU0 / (2 * math.pi) * (mean_log_distance(x - u, h + g, w, v) - mean_log_distance(x - u, h - g, w, v))
             for u, g, v in strips] for x, h, w in strips]
    owners = [[float(index // _STRIPS == track) for index in range(len(strips))] for track in (0, 1)]
    alone = []
    for part in (range(_STRIPS), range(_STRIPS, 2 * _STRIPS)):
        shares, = solve([[flux[i][j] for j in part] for i in part], [[1.0] * _STRIPS])
        alone.append([shares[index - part.start] / sum(shares) if index in part else 0.0 for index in range(len(strips))])
    raised = solve(flux, owners)
    ports = solve([[_dot(owner, column) for owner in owners] for column in raised], [[1.0, 0.0], [0.0, 1.0]])
    together = [[_dot(port, values) for values in zip(*raised)] for port in ports]
    linked = [[_dot(row, division) for row in flux] for division in (*together, *alone)]
    return alone, together, linked, [width for _, _, width in strips]


def _dot(first: Iterable[float], second: Iterable[float]) -> float:
    return sum(a * b for a, b in zip(first, second))
