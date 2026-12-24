"""How fast current gathers within the tracks of a routed loop.

Fast current stores the least magnetic energy instead of spreading evenly. It moves to the edges of every track and,
between close tracks, to the edges that face each other. That lowers a loop's inductance and raises its resistance.
"""

import math
from dataclasses import dataclass, replace
from itertools import pairwise

from .linear import Matrix
from .lines import MU0
from .loops import Conductors, loop_ratios
from .partial import Piece, mutual

_MOST_STRIPS = 10
_MOST_TRACKS = 120
_SETTLED = 1e-10
_MAX_STEPS = 200

Vector = list[float]


@dataclass(frozen=True)
class Crowding:
    """Inductance of the loops for even current, and the lowest one, which gathered current has.

    For every piece, the loss of its gathered current against even current, and against the current of a track alone,
    whose own crowding the usual skin formulas already contain.
    """

    even: Matrix
    gathered: Matrix
    against_even: Vector
    against_alone: Vector

    @property
    def inductance(self) -> Vector:
        """Lowest inductance of each loop as a ratio of its value for even current."""
        return loop_ratios(self.gathered, self.even)


def crowding(loops: Conductors) -> Crowding:
    """Split every track across its width and let the current settle, separately for each loop."""
    if len(loops.tracks) > _MOST_TRACKS:
        raise ValueError(f"a routed loop of more than {_MOST_TRACKS} tracks is unsupported")
    groups = [_strips(part) for part in loops.pieces]
    strips = [strip for group in groups for strip in group]
    owners = [index for index, group in enumerate(groups) for _ in group]
    partial = [[0.0] * len(strips) for _ in strips]
    for i, one in enumerate(strips):
        for j, other in enumerate(strips[:i + 1]):
            partial[i][j] = partial[j][i] = mutual(one, other)
    inner = _inner_flux(loops.pieces, owners, partial)
    spread, settled, against_even, against_alone = [], [], [1.0] * len(groups), [1.0] * len(groups)
    for currents in loops.fast:
        even = [currents[owner] * strip.width / loops.pieces[owner].width if strip.width else currents[owner]
                for strip, owner in zip(strips, owners)]
        alone = [currents[owner] / len(groups[owner]) for owner in owners]
        gathered = _settle(partial, owners, even)
        spread.append(even)
        settled.append(gathered)
        loss, *references = (_losses(strips, owners, division) for division in (gathered, even, alone))
        for highest, reference in zip((against_even, against_alone), references):
            highest[:] = [max(known, one / other) if other else known
                          for known, one, other in zip(highest, loss, reference)]
    # Settling is linear in the currents, so the energies of all their combinations follow from these.
    vanishing = loops.combined(inner, loops.fast)
    gathered = [[value - lost for value, lost in zip(*rows)] for rows in zip(_energies(partial, settled), vanishing)]
    return Crowding(_energies(partial, spread), gathered, against_even, against_alone)


def _strips(part: Piece) -> list[Piece]:
    """Strips that carry equal currents while the track is alone: their edges cut a half circle over it evenly."""
    if part.vertical:
        return [part]
    if part.thickness > part.width / 2:
        raise ValueError("track thickness must not exceed half its width")
    # No strip is narrower than the copper is thick.
    count = min(_MOST_STRIPS, int(math.pi / math.acos(1 - 2 * part.thickness / part.width) + 1e-9))
    edges = [-part.width / 2 * math.cos(math.pi * k / count) for k in range(count + 1)]
    (ax, ay, _), (bx, by, _) = part.start, part.end
    across = (ay - by) / part.length, (bx - ax) / part.length
    result = []
    for left, right in pairwise(edges):
        dx, dy = (direction * (left + right) / 2 for direction in across)
        ends = [(x + dx, y + dy, z) for x, y, z in (part.start, part.end)]
        result.append(replace(part, start=ends[0], end=ends[1], width=right - left))
    return result


def _inner_flux(pieces: tuple[Piece, ...], owners: list[int], partial: list[Vector]) -> Vector:
    """Inductance in H of the field inside each track, which strips of even current keep and a thin skin does not."""
    return [0.0 if part.vertical else _within_strips(part, [i for i, owner in enumerate(owners) if owner == index], partial)
            + _between_faces(part, pieces) for index, part in enumerate(pieces)]


def _within_strips(part: Piece, own: list[int], partial: list[Vector]) -> float:
    """Of a track alone: its strips against the tube that has the same field outside."""
    tube = Piece(part.start, part.end, radius=tube_radius(part.width, part.thickness))
    return sum(partial[i][j] for i in own for j in own) / len(own) ** 2 - mutual(tube, tube)


def tube_radius(width: float, thickness: float) -> float:
    """Radius of the tube with the same field outside: the logarithmic capacity of a thin rectangle."""
    return (width + thickness / math.pi * (1 + math.log(4 * math.pi * width / thickness))) / 4


def _between_faces(part: Piece, pieces: tuple[Piece, ...]) -> float:
    """Added where a track on another layer draws the field to one face, from the field's square over the thickness."""
    covering = [abs(other.start[2] - part.start[2]) for other in pieces
                if not other.vertical and other.start[2] != part.start[2] and _overlap(part, other)]
    if not covering:
        return 0.0
    one_sided = min(1.0, part.width / (math.pi * min(covering)))
    return MU0 * part.length * 1e-3 * part.thickness / (4 * part.width) * one_sided**2


def _overlap(one: Piece, other: Piece) -> bool:
    """Whether two tracks lie over each other, judged by the middle of the shorter one."""
    short, long = sorted((one, other), key=lambda part: part.length)
    x, y = ((a + b) / 2 for a, b in zip(short.start[:2], short.end[:2]))
    (ax, ay, _), (bx, by, _) = long.start, long.end
    along = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / long.length**2
    aside = abs((x - ax) * (by - ay) - (y - ay) * (bx - ax)) / long.length
    return 0 <= along <= 1 and aside < (one.width + other.width) / 2


def _settle(partial: list[Vector], owners: list[int], currents: Vector) -> Vector:
    """Least energy with a fixed total in every track, by conjugate gradients."""
    result, slope = list(currents), _balanced(_product(partial, currents), owners)
    direction = [-value for value in slope]
    size = start = _dot(slope, slope)
    for _ in range(_MAX_STEPS):
        if size <= _SETTLED * start:
            break
        change = _balanced(_product(partial, direction), owners)
        curvature = _dot(direction, change)
        if curvature <= 0:
            raise ValueError("tracks of the loop overlap")
        step = size / curvature
        result = [value + step * move for value, move in zip(result, direction)]
        slope = [value + step * move for value, move in zip(slope, change)]
        previous, size = size, _dot(slope, slope)
        direction = [size / previous * old - value for value, old in zip(slope, direction)]
    else:
        raise ValueError("the current in the tracks does not settle")
    return result


def _balanced(values: Vector, owners: list[int]) -> Vector:
    """Without the mean of each track, which only a change of its total current could use."""
    totals: dict[int, float] = {}
    counts: dict[int, int] = {}
    for value, owner in zip(values, owners):
        totals[owner] = totals.get(owner, 0.0) + value
        counts[owner] = counts.get(owner, 0) + 1
    return [value - totals[owner] / counts[owner] for value, owner in zip(values, owners)]


def _losses(strips: list[Piece], owners: list[int], currents: Vector) -> Vector:
    """Relative loss in the strips of each track."""
    result = [0.0] * (owners[-1] + 1)
    for strip, owner, current in zip(strips, owners, currents):
        if not strip.vertical:
            result[owner] += current**2 / strip.width
    return result


def _energies(partial: Matrix, divisions: Matrix) -> Matrix:
    """Inductance between loops from their currents in all strips."""
    linked = [_product(partial, division) for division in divisions]
    return [[_dot(one, flux) for flux in linked] for one in divisions]


def _product(matrix: list[Vector], values: Vector) -> Vector:
    return [_dot(row, values) for row in matrix]


def _dot(first: Vector, second: Vector) -> float:
    return sum(a * b for a, b in zip(first, second))
