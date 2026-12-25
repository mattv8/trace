"""Where a study evaluates its axes: single moves, vertices, screening designs and samples."""

import itertools
import random
from collections.abc import Sequence

from .space import Axis, Position


def one_at_a_time(axes: Sequence[Axis], levels_per_side: int) -> list[Position]:
    """Move each axis alone, from its low to its high end, without repeating nominal."""
    steps = [step / levels_per_side for step in range(-levels_per_side, levels_per_side + 1) if step]
    return [tuple(step if index == moved else 0.0 for index in range(len(axes)))
            for moved, axis in enumerate(axes) for step in steps if axis.low <= step <= axis.high]


def vertices(axes: Sequence[Axis]) -> list[Position]:
    return list(itertools.product(*((axis.low, axis.high) for axis in axes)))


def _is_prime(number: int) -> bool:
    return number > 1 and all(number % divisor for divisor in range(2, int(number ** 0.5) + 1))


def _hadamard(order: int) -> list[list[int]] | None:
    """A Hadamard matrix of this order from Paley's or Sylvester's construction, if they reach it."""
    if order == 1:
        return [[1]]
    prime = order - 1
    if order % 4 == 0 and _is_prime(prime):
        squares = {value * value % prime for value in range(1, prime)}
        core = [[1 if row == column else 1 if (row - column) % prime in squares else -1
                 for column in range(prime)] for row in range(prime)]
        return [[1] * order, *([-1, *row] for row in core)]
    half = _hadamard(order // 2) if order % 2 == 0 else None
    return half and [[*row, *row] for row in half] + [[*row, *(-value for value in row)] for row in half]


def screening_runs(factors: int) -> int:
    """How many runs the folded two-level design for this many axes takes."""
    order = next(order for order in itertools.count(factors + 1) if _hadamard(order))
    return 2 * order


def screening(axes: Sequence[Axis]) -> list[Position]:
    """A Plackett-Burman design followed by its mirror image (fold-over)."""
    matrix = _hadamard(screening_runs(len(axes)) // 2)
    signs = [[row[0] * value for value in row[1:len(axes) + 1]] for row in matrix]
    mirrored = [[-value for value in row] for row in signs]
    return [tuple(axis.high if value > 0 else axis.low for axis, value in zip(axes, row, strict=True))
            for row in (*signs, *mirrored)]


def _stream(axis: Axis, seed: int) -> random.Random:
    """A generator per axis, so that adding an axis leaves the draws of the others unchanged."""
    return random.Random(f"{seed}:{axis.id}")


def monte_carlo(axes: Sequence[Axis], count: int, seed: int) -> list[tuple[float, ...]]:
    """Independent points in the unit cube."""
    streams = [_stream(axis, seed) for axis in axes]
    return [tuple(stream.random() for stream in streams) for _ in range(count)]


def latin_hypercube(axes: Sequence[Axis], count: int, seed: int) -> list[tuple[float, ...]]:
    """Points in the unit cube that use each of `count` equal slices of every axis exactly once."""
    columns = []
    for axis in axes:
        stream = _stream(axis, seed)
        keys = [stream.random() for _ in range(count)]
        slices = sorted(range(count), key=keys.__getitem__)
        columns.append([(index + stream.random()) / count for index in slices])
    return list(zip(*columns, strict=True))


SAMPLERS = {"latin_hypercube": latin_hypercube, "monte_carlo": monte_carlo}


def spread(axes: Sequence[Axis], point: Sequence[float]) -> Position:
    """Place a point of the unit cube in the box of the axes."""
    return tuple(axis.low + share * (axis.high - axis.low) for axis, share in zip(axes, point, strict=True))
