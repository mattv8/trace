"""What the methods of a plan run before any result is known: the same inputs every time they are asked for."""

from ..study_contracts import Search
from . import designs
from .space import Position, Space, Vector

Drawn = tuple[Vector, Position | None]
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


def samples(space: Space) -> list[Drawn]:
    """The seeded draws that the orderings allow. A draw from declared distributions has no position on the axes."""
    sampling = space.plan.sampling
    if not sampling:
        return []
    points = designs.SAMPLERS[sampling.kind](space.axes, sampling.samples, sampling.seed)
    if space.undistributed:
        positions = [designs.spread(space.axes, point) for point in points]
        drawn = [(space.vector(position), position) for position in positions]
    else:
        drawn = [(space.vector_at_shares(point), None) for point in points]
    return [(vector, position) for vector, position in drawn if not space.violated(space.values(vector))]


def is_chosen(space: Space, stage: str, vector: Vector, position: Position | None) -> bool:
    """Whether the plan runs these inputs under the name of this stage.

    Which way a search or an explanation takes depends on results, so any allowed position can belong to them.
    """
    plan = space.plan
    if stage == "sampling":
        return (vector, position) in samples(space)
    if position is None or not space.contains(position) or space.vector(position) != vector:
        return False
    if stage == "nominal":
        return position == space.nominal
    if stage == "one-at-a-time":
        return any(position in found for found in single_changes(space).values())
    if stage == "extremes":
        # The corner that a screening design predicts depends on its results as well.
        is_corner = all(coordinate in (axis.low, axis.high) for axis, coordinate in zip(space.axes, position, strict=True))
        return bool(plan.extremes) and (is_corner or any(position in space.admit(corner) for corner in corners(space)))
    if stage == "attribution":
        return any((plan.extremes, plan.sampling, plan.search))
    return stage == "search" and plan.search is not None


def batch(search: Search) -> int:
    """How many points a search looks at before it follows anything, and again where it finds nothing to follow."""
    return max(2, search.max_runs // _EXPLORATION_SHARE)


def scattered(space: Space, count: int, seed: int) -> list[Position]:
    """Allowed positions at or next to seeded points that are spread over the whole box."""
    spread = (designs.spread(space.axes, point) for point in designs.latin_hypercube(space.axes, count, seed))
    return [found for position in spread for found in space.admit(position)]
