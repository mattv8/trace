"""Search for the lowest margin inside the box of admissible inputs."""

from collections.abc import Generator, Mapping, Sequence
from math import inf
from statistics import fmean

from .space import Position, Space

Margins = Mapping[Position, float]
Rated = tuple[float, Position]
_START_DISTANCE = 0.5
_SIMPLEX_SIZES = (0.5, 0.25)
_POLISHING_STEPS = 4


def starting_points(margins: Margins, count: int) -> list[Position]:
    """The positions with the lowest margins that are not neighbours of each other."""
    chosen: list[Position] = []
    for position in sorted(margins, key=lambda item: (margins[item], item)):
        if len(chosen) == count:
            break
        if all(max(abs(a - b) for a, b in zip(position, other, strict=True)) >= _START_DISTANCE for other in chosen):
            chosen.append(position)
    return chosen


class Descent:
    """One descent to a local minimum; `wanted` lists the positions whose margins it needs next.

    Moving inputs from bound to bound finds the worst corner of a monotone circuit. Nelder and
    Mead's simplex then follows minima between the bounds, including ridges on which one input makes
    up for another. The descent has converged when no input alone, moved from `position` by `finest_step`,
    lowers the margin by more than `resolution`. It is `blind` if one of these last neighbours had no margin.
    `margin` is the lowest one on the way, which a neighbour can have by less than that.
    """

    def __init__(self, space: Space, start: Position, margin: float, *, finest_step: float, resolution: float):
        self.position, self.margin, self.converged, self.blind = start, margin, False, False
        self._space, self._finest_step, self._resolution = space, finest_step, resolution
        self._inside = False  # Whether an input is worst between its bounds.
        self._steps = self._run()
        self.wanted = next(self._steps, [])

    def learn(self, margins: Margins) -> None:
        """Take the margins of the wanted positions; a missing one could not be observed."""
        try:
            self.wanted = self._steps.send(margins)
        except StopIteration:
            self.wanted, self.converged = [], True

    def _run(self) -> Generator[list[Position], Margins, None]:
        while (yield from self._improves(self._move_between_bounds())):
            pass
        if not self._inside and not (yield from self._neighbour_improves()):
            return
        for size in _SIMPLEX_SIZES:
            yield from self._shrink_simplex(size)
        while (yield from self._neighbour_improves()):
            yield from self._shrink_simplex(_POLISHING_STEPS * self._finest_step)

    def _improves(self, stage: Generator) -> Generator[list[Position], Margins, bool]:
        before = self.margin
        yield from stage
        return self.margin < before - self._resolution

    def _neighbour_improves(self) -> Generator[list[Position], Margins, bool]:
        centre = self.position
        moved = (self._with({index: coordinate + direction * self._finest_step})
                 for index, coordinate in enumerate(centre) for direction in (-1, 1))
        improves = yield from self._improves(self._rate([position for position in moved if position != centre]))
        if not improves:
            self.position = centre  # Nobody has looked around the neighbour.
        return improves

    def _rate(self, positions: Sequence[Position]) -> Generator[list[Position], Margins, list[Rated]]:
        """Ask for margins, keep the lowest and return the best allowed substitute of each position with its margin."""
        substitutes = [self._space.admit(position) for position in positions]
        asked = list(dict.fromkeys(position for found in substitutes for position in found))
        margins = (yield asked) if asked else {}
        self.blind = any(position not in margins for position in asked)
        rated = [min(((margins.get(position, inf), position) for position in found), default=(inf, self.position))
                 for found in substitutes]
        lowest = min(rated, default=(inf, self.position))
        if lowest[0] < self.margin:
            self.margin, self.position = lowest
        return rated

    def _with(self, moves: Mapping[int, float]) -> Position:
        return tuple(axis.clip(moves.get(index, coordinate))
                     for index, (axis, coordinate) in enumerate(zip(self._space.axes, self.position, strict=True)))

    def _move_between_bounds(self) -> Generator[list[Position], Margins, None]:
        """Try both bounds of every axis, then all moves together that helped alone."""
        start, margin = self.position, self.margin
        ends = [(index, end) for index, axis in enumerate(self._space.axes) for end in (axis.low, axis.high)
                if end != start[index]]
        rated = yield from self._rate([self._with({index: end}) for index, end in ends])
        better: dict[int, tuple[float, float]] = {}
        for (index, end), (rating, _) in zip(ends, rated, strict=True):
            better[index] = min(better.get(index, (inf, 0.0)), (rating, end))
        self._inside = any(rating > margin + self._resolution and axis.low < start[index] < axis.high
                           for (index, (rating, _)), axis in zip(better.items(), self._space.axes, strict=True))
        helpful = {index: end for index, (rating, end) in better.items() if rating < margin}
        if len(helpful) > 1:
            yield from self._rate([tuple(helpful.get(index, coordinate) for index, coordinate in enumerate(start))])

    def _shrink_simplex(self, size: float) -> Generator[list[Position], Margins, None]:
        """Replace the worst of k + 1 points until they lie within the finest step of each other."""
        away = {index: coordinate + (size if coordinate + size <= axis.high else -size)
                for index, (axis, coordinate) in enumerate(zip(self._space.axes, self.position, strict=True))}
        points = [(self.margin, self.position)]
        points += yield from self._rate([self._with({index: end}) for index, end in away.items()])
        seen = set()
        while self._extent(points) > self._finest_step:
            points.sort()
            if tuple(points) in seen:
                return  # It would go on in circles, because rounding keeps the points apart.
            seen.add(tuple(points))
            best, (margin, worst) = points[0], points[-1]
            if margin - best[0] <= self._resolution:
                return
            centre = [fmean(column) for column in zip(*(position for _, position in points[:-1]), strict=True)]
            reflected = yield from self._beyond(centre, worst, 1.0)
            if reflected < best:
                points[-1] = min(reflected, (yield from self._beyond(centre, worst, 2.0)))
            elif reflected < points[-2]:
                points[-1] = reflected
            else:
                contracted = yield from self._beyond(centre, worst, 0.5 if reflected[0] < margin else -0.5)
                if contracted < min(reflected, points[-1]):
                    points[-1] = contracted
                else:
                    halved = [tuple(fmean(pair) for pair in zip(position, best[1], strict=True)) for _, position in points[1:]]
                    points[1:] = yield from self._rate(halved)

    def _beyond(self, centre: Sequence[float], worst: Position, factor: float) -> Generator[list[Position], Margins, Rated]:
        moves = {index: middle + factor * (middle - coordinate)
                 for index, (middle, coordinate) in enumerate(zip(centre, worst, strict=True))}
        [rated] = yield from self._rate([self._with(moves)])
        return rated

    @staticmethod
    def _extent(points: Sequence[Rated]) -> float:
        [_, best], *others = points
        return max(abs(a - b) for _, position in others for a, b in zip(position, best, strict=True))
