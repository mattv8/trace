"""What the methods of a plan run before any result is known: the same inputs every time they are asked for."""

from collections.abc import Callable, Iterable, Mapping
from itertools import chain
from math import inf
from typing import Literal

from ..study_contracts import Search
from . import designs
from .space import Position, Space, Vector

Drawn = tuple[Vector, Position | None]
Produce = Callable[[Position], Vector]
Choice = Literal["listed", "possible", "impossible"]
_EXPLORATION_SHARE = 4


def corners(space: Space) -> list[Position]:
    """Every combination of the bounds, or a screening design if they do not fit the budget."""
    if not space.plan.extremes:
        return []
    axes, budget = space.axes, space.plan.extremes.max_runs
    if 2 ** len(axes) <= budget:
        return designs.vertices(axes)
    if designs.screening_runs(len(axes)) > budget:
        raise ValueError(f"screening {len(axes)} axes takes {designs.screening_runs(len(axes))} runs")
    return designs.screening(axes)


def single_changes(space: Space) -> dict[Position, list[Position]]:
    """Each axis moved alone, with what the orderings leave of the move.

    They may end the move of an input early, but it never takes a second one along.
    """
    if not space.plan.one_at_a_time:
        return {}
    moves = designs.one_at_a_time(space.axes, space.plan.one_at_a_time.levels_per_side)
    return {position: [found for found in space.admit(position) if sum(map(bool, found)) == 1] for position in moves}


def draws(space: Space) -> tuple[Produce, list[Position]]:
    """The seeded draws that the orderings allow, one coordinate per axis, and what makes inputs of them.

    With declared distributions a coordinate is a share of these, and otherwise a position on the axis.
    """
    sampling = space.plan.sampling
    points = designs.SAMPLERS[sampling.kind](space.axes, sampling.samples, sampling.seed) if sampling else []
    if space.undistributed:
        points, produce = [designs.spread(space.axes, point) for point in points], space.vector
    else:
        produce = space.vector_at_shares
    return produce, [point for point in points if not space.violated(space.values(produce(point)))]


def samples(space: Space) -> list[Drawn]:
    """The inputs of all samples. Those from declared distributions have no position on the axes."""
    produce, points = draws(space)
    return [(produce(point), point if space.undistributed else None) for point in points]


def in_order(allowed: Mapping[Position, list[Position]]) -> list[Position]:
    """The planned positions that are allowed, and then the allowed ones next to the others."""
    as_planned = [position for position, found in allowed.items() if found == [position]]
    return list(dict.fromkeys(chain(as_planned, *allowed.values())))


def fixed_cases(space: Space) -> dict[str, Drawn]:
    """The cases that depend on no result, by the names under which a study runs them."""
    def placed(positions: Iterable[Position]) -> list[Drawn]:
        return [(space.vector(position), position) for position in positions]

    nominal = tuple(space.vector(space.nominal).values())
    cases, known = {"nominal-0001": (space.vector(space.nominal), space.nominal)}, {nominal}
    rows = in_order({corner: space.admit(corner) for corner in corners(space)})
    for stage, drawn, budget in (("one-at-a-time", placed(in_order(single_changes(space))), None), ("sampling", samples(space), None),
                                 ("extremes", placed(rows), space.plan.extremes and space.plan.extremes.max_runs)):
        wanted = {tuple(vector.values()): (vector, position) for vector, position in drawn}
        asked = [key for key in wanted if key != nominal][:budget]
        fresh = [key for key in asked if key not in known]
        cases |= {f"{stage}-{number:04d}": wanted[key] for number, key in enumerate(fresh, 1)}
        known.update(fresh)
    return cases


def choice(space: Space, name: str, drawn: Drawn, bounds: int) -> Choice:
    """Whether a study with this many bounds runs these inputs as the case of this name.

    `possible` is all that can be said where that depends on the results of other cases: on the way of a search, in
    an explanation, and at the corner that a screening design predicts for each bound.
    """
    fixed, plan, (vector, position) = fixed_cases(space), space.plan, drawn
    if name in fixed:
        return "listed" if fixed[name] == drawn else "impossible"
    if (position is None or not space.contains(position) or space.vector(position) != vector
            or any(vector == known for known, _ in fixed.values())):
        return "impossible"
    is_corner = all(coordinate in (axis.low, axis.high) for axis, coordinate in zip(space.axes, position, strict=True))
    rows = sum(known.startswith("extremes-") for known in fixed)
    most = {"extremes": min(rows + bounds, plan.extremes.max_runs) if plan.extremes and is_corner else 0,
            "search": plan.search.max_runs if plan.search else 0,
            "attribution": inf if plan.extremes or plan.sampling or plan.search else 0}
    stage, _, number = name.rpartition("-")
    is_numbered = number.isdecimal() and number == f"{int(number):04d}" and 1 <= int(number) <= most.get(stage, 0)
    return "possible" if is_numbered else "impossible"


def batch(search: Search) -> int:
    """How many points a search looks at before it follows anything, and again where it finds nothing to follow."""
    return max(2, search.max_runs // _EXPLORATION_SHARE)


def scattered(space: Space, count: int, seed: int) -> list[Position]:
    """Allowed positions at or next to seeded points that are spread over the whole box."""
    spread = (designs.spread(space.axes, point) for point in designs.latin_hypercube(space.axes, count, seed))
    return [found for position in spread for found in space.admit(position)]
