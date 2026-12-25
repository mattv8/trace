"""Refuse inputs that a study declares but that changed nothing about its circuit at any level that was tried."""

from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import cache, partial
from itertools import islice, pairwise

from . import planned
from .designs import screening
from .space import Position, Space, Vector, replaced

Levels = tuple[float, ...]
Move = tuple[int, Vector, Vector]
_MOST_POINTS = 64  # Of a sample or a search, which can have thousands.
_SHOWN_LEVELS = 12
_BISECTIONS = 48


@dataclass(eq=False)
class _Suspect:
    """An axis, a member of a group or a target that has not changed the circuit yet.

    `alone` turns the vectors before and after a move into pairs of levels that differ only by its own share of it.
    """

    name: str
    axes: set[int]
    alone: Callable[[Vector, Vector], Iterable[tuple[Levels, Levels]]]
    level: Callable[[Vector], Levels]
    members: tuple[str, ...] = ()
    through: str = ""
    tried: set[Levels] = field(default_factory=set)

    def __str__(self) -> str:
        subject = f"{self.name} changed nothing{self.through}"
        if not self.tried:
            return f"{subject}, because no input moved it"
        shown = [*dict.fromkeys(" with ".join(f"{member} {value:g}".strip() for member, value in zip(self.members or ("",), level, strict=True))
                                for level in sorted(self.tried))]
        hidden = len(shown) - _SHOWN_LEVELS
        return (f"{subject} at {f'any of the {len(shown)} levels' if len(shown) > 1 else 'the only level'} tried: "
                f"{', '.join(shown[:_SHOWN_LEVELS])}{f' and {hidden} more' if hidden > 0 else ''}")


def refuse_idle(space: Space, targets: Sequence[tuple[str, str]], circuit: Callable[[Levels], Hashable]) -> None:
    """Raise if an axis, or one target of an input or derived value, changes nothing wherever the study looks.

    `targets` lists what a case sets, as the name of the value and a description. `circuit` builds what the
    solver would get for one level per target, without solving it. The members of an axis move together, as in
    the study, so they may not cancel each other. Every member and every target also has to change the circuit
    alone, so that one with an effect cannot hide another one without.
    """
    build, nominal = cache(circuit), space.vector(space.nominal)
    suspects = _suspects(space, targets)

    def is_open(axis: int) -> bool:
        return any(axis in suspect.axes for suspect in suspects)

    for axis, before, after in _moves(space, is_open):
        for suspect in [suspect for suspect in suspects if axis in suspect.axes]:
            pairs = [(first, second) for first, second in suspect.alone(before, after) if first != second]
            if any(build(first) != build(second) for first, second in pairs):
                suspects.remove(suspect)
            elif pairs or not suspect.through:  # A curve can leave a target where it was. Then nothing was tried.
                suspect.tried |= {suspect.level(before), suspect.level(after)} - {suspect.level(nominal)}
        if not suspects:
            return
    explained = set().union(*(suspect.axes for suspect in suspects if suspect.through))
    idle = [str(suspect) for suspect in suspects if suspect.through or not suspect.axes & explained]
    raise ValueError(f"the study varies something without an effect on its circuit: {'; '.join(idle)}")


def _suspects(space: Space, targets: Sequence[tuple[str, str]]) -> list[_Suspect]:
    def levels(vector: Vector) -> Levels:
        values = space.values(vector)
        return tuple(values[name] for name, _ in targets)

    def together(before: Vector, after: Vector) -> Iterator[tuple[Levels, Levels]]:
        yield levels(before), levels(after)

    def member(name: str, before: Vector, after: Vector) -> Iterator[tuple[Levels, Levels]]:
        yield levels(before), levels({**before, name: after[name]})
        yield levels(after), levels({**after, name: before[name]})

    def target(index: int, before: Vector, after: Vector) -> Iterator[tuple[Levels, Levels]]:
        first, second = levels(before), levels(after)
        yield first, replaced(first, index, second[index])
        yield second, replaced(second, index, first[index])

    def values(names: Sequence[str], vector: Vector) -> Levels:
        return tuple(vector[name] for name in names)

    found = [_Suspect(name, space.axes_behind(name), partial(target, index), lambda vector, index=index: (levels(vector)[index],),
                      through=f" through {description}") for index, (name, description) in enumerate(targets)]
    for index, axis in enumerate(space.axes):
        names = tuple(parameter.id for parameter, _ in axis.members)
        found.append(_Suspect(axis.id, {index}, together, partial(values, names), names if len(names) > 1 else ()))
        if len(names) > 1:
            found += [_Suspect(name, {index}, partial(member, name), partial(values, (name,))) for name in names]
    return found


def _moves(space: Space, is_open: Callable[[int], bool]) -> Iterator[Move]:
    """The vectors before and after an axis that is still open moves alone, both allowed by the orderings.

    It moves to its bounds first, and then to the bends of the curves that follow it. Last it moves to the levels that
    the study visits, from nominal and from both bounds, or from as near to these as the orderings allow.
    """
    for before in _surroundings(space):
        for index, axis in enumerate(space.axes):
            if is_open(index):
                yield from _moves_of(space, index, before, (axis.low, axis.high))
    for index in range(len(space.axes)):
        if is_open(index):
            bends = _bends(space, index)
            for before in _surroundings(space):
                if is_open(index):
                    yield from _moves_of(space, index, before, bends)
    for produce, point, ends in _visited(space):
        for index, coordinates in enumerate(ends):
            for end in coordinates:
                if is_open(index) and (moved := _toward(space, produce, point, index, end)) != point:
                    yield index, produce(moved), produce(point)


def _surroundings(space: Space) -> Iterator[Position]:
    """Where the other inputs stand: at nominal, and then at the corners of a design that holds every pair of bounds.

    Some inputs act only together, such as a temperature coefficient, which does nothing at 25 °C.
    """
    for position in (space.nominal, *screening(space.axes)):
        yield from space.admit(position)


def _moves_of(space: Space, index: int, before: Position, coordinates: Iterable[float]) -> Iterator[Move]:
    for coordinate in coordinates:
        for after in space.admit(replaced(before, index, coordinate)):
            if after != before and after == replaced(before, index, after[index]):
                yield index, space.vector(before), space.vector(after)


def _toward(space: Space, produce: planned.Produce, point: Position, index: int, end: float) -> Position:
    """An allowed point with one axis moved to this end, or as far toward it as the orderings allow.

    Only the coordinate of the axis moves, so that its members stay together as they do in the study.
    """
    def is_allowed(coordinate: float) -> bool:
        return not space.violated(space.values(produce(replaced(point, index, coordinate))))

    return replaced(point, index, end if is_allowed(end) else _crossing(is_allowed, True, end, point[index]))


def _bends(space: Space, index: int) -> list[float]:
    """The coordinates of an axis at which a curve that follows it has a point, with the other axes at nominal."""
    def value(name: str, coordinate: float) -> float:
        return space.values(space.vector(replaced(space.nominal, index, coordinate)))[name]

    axis = space.axes[index]
    ends = {axis.low, 0.0, axis.high}
    bends = set(ends)
    for derived in space.plan.derived:
        if index in space.axes_behind(derived.of):
            followed = partial(value, derived.of)
            bends |= {_crossing(followed, condition, left, right) for left, right in pairwise(sorted(bends))
                      for condition, _ in derived.curve if (followed(left) < condition) != (followed(right) < condition)}
    return sorted(bends - ends)


def _crossing(function: Callable[[float], float], level: float, left: float, right: float) -> float:
    is_rising = function(left) < level
    for _ in range(_BISECTIONS):
        middle = (left + right) / 2
        left, right = (middle, right) if (function(middle) < level) == is_rising else (left, middle)
    return right


def _visited(space: Space) -> Iterator[tuple[planned.Produce, Position, list[tuple[float, ...]]]]:
    """Points between the bounds that the study runs itself, or some of them where there are many.

    Each comes with what makes inputs of it and with the ends of every axis: nominal and both bounds, or the lowest and
    the highest share that the samples draw from the distributions.
    """
    bounds = [(0.0, axis.low, axis.high) for axis in space.axes]
    for found in planned.single_changes(space).values():
        yield from ((space.vector, position, bounds) for position in found)
    produce, drawn = planned.draws(space)
    ends = bounds if space.undistributed else [(min(shares), max(shares)) for shares in zip(*drawn, strict=True)]
    yield from ((produce, point, ends) for point in islice(drawn, _MOST_POINTS))
    if search := space.plan.search:
        scattered = planned.scattered(space, planned.batch(search), search.seed)
        yield from ((space.vector, position, bounds) for position in islice(scattered, _MOST_POINTS))
