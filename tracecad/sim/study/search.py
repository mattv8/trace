"""Pattern search for the lowest margin inside the box of admissible inputs."""

from collections.abc import Generator, Mapping, Sequence

from .space import Position, Space

Margins = Mapping[Position, float]
_FIRST_STEP = 0.5
_SHRINK = 4.0
_START_DISTANCE = 0.5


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
    """One descent towards a local minimum; `wanted` lists the positions it needs next.

    Each round polls both directions of every axis, then tries the combined moves that the poll
    suggests. The step shrinks when neither lowers the margin by more than `resolution`.
    """

    def __init__(self, space: Space, start: Position, margin: float, *, finest_step: float, resolution: float):
        self.position, self.margin, self.converged = start, margin, False
        self._space, self._finest_step, self._resolution = space, finest_step, resolution
        self._rounds = self._run()
        self.wanted = next(self._rounds, [])

    def learn(self, margins: Margins) -> None:
        """Take the margins of the wanted positions; a missing one could not be observed."""
        try:
            self.wanted = self._rounds.send(margins)
        except StopIteration:
            self.wanted, self.converged = [], True

    def _run(self) -> Generator[list[Position], Margins, None]:
        step, previous = _FIRST_STEP, None
        while step >= self._finest_step:
            polled = yield [position for index in range(len(self.position)) for position in self._around(index, step)]
            tried = yield self._combined(polled, step, previous)
            found = {**polled, **tried}
            best = min(found, key=lambda item: (found[item], item), default=None)
            if best is not None and found[best] < self.margin - self._resolution:
                previous, self.position, self.margin = self.position, best, found[best]
            else:
                step /= _SHRINK

    def _shifted(self, moves: Sequence[float]) -> Position:
        return tuple(axis.clip(coordinate + move)
                     for axis, coordinate, move in zip(self._space.axes, self.position, moves, strict=True))

    def _alone(self, index: int, move: float) -> Position:
        return self._shifted([move if axis == index else 0.0 for axis in range(len(self.position))])

    def _around(self, index: int, step: float) -> list[Position]:
        moved = (self._alone(index, direction * step) for direction in (-1, 1))
        return [admitted for position in moved if position != self.position for admitted in self._space.admit(position)]

    def _combined(self, polled: Margins, step: float, previous: Position | None) -> list[Position]:
        """Join the best move of each axis, and extend the last successful move."""
        moves = [_best_move(self._profile(index, step, polled)) for index in range(len(self.position))]
        trials = [self._shifted(moves)]
        if previous is not None:
            trials.append(self._shifted([now - before for now, before in zip(self.position, previous, strict=True)]))
        admitted = [position for trial in trials for position in self._space.admit(trial)]
        return [position for position in dict.fromkeys(admitted) if position != self.position and position not in polled]

    def _profile(self, index: int, step: float, polled: Margins) -> list[tuple[float, float]]:
        """The observed changes of the margin along one axis, as (move, change)."""
        neighbours = (self._alone(index, direction * step) for direction in (-1, 1))
        return [(neighbour[index] - self.position[index], polled[neighbour] - self.margin)
                for neighbour in neighbours if neighbour in polled and neighbour != self.position]


def _best_move(profile: Sequence[tuple[float, float]]) -> float:
    """The lowest point of the parabola through both neighbours, or the better neighbour if it has none inside."""
    if len(profile) == 2:
        (left, below), (right, above) = profile
        curvature = (above / right - below / left) / (right - left)
        if curvature > 0:
            return min(max(-(above / right - curvature * right) / (2 * curvature), left), right)
    move, change = min(profile, key=lambda item: item[1], default=(0.0, 0.0))
    return move if change < 0 else 0.0
