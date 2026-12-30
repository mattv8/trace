"""What a member or agent can choose about a calculation, and the layer stack it uses."""

import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from tracecad.lab_runs import checked_limit

if TYPE_CHECKING:
    from tracecad.sim.parasitics.stack import Stackup

DETAILS = ("standard", "fine")
HEIGHTS_MM = (0.5, 1.0, 2.0, 5.0, -0.5, -1.0, -2.0, -5.0)
_FINEST_MM, _COARSEST_MM = 0.02, 5.0
_MOST_HEIGHTS, _MOST_REFINEMENTS, _MOST_PLACEMENTS = 8, 32, 256
_LEAST_HEIGHT_MM = 0.2  # Closer to the copper the slices would need a finer grid than the currents have.
_FIELDS = {"detail", "mesh_mm", "refine", "max_seconds", "stack", "placement", "heights_mm", "nets", "time_window_s"}
_PREPREG_MM, _PERMITTIVITY = 0.2, 4.4
_OUTER_MM, _INNER_MM = 0.035, 0.0175


@dataclass(frozen=True)
class Room:
    """What a calculation may use: threads, resident bytes of its process, and the time that is left.

    `seconds_left` is asked before every step that can be left out, so a limit may be raised while the calculation runs.
    """

    threads: int
    memory_bytes: int
    seconds_left: Callable[[], float]


@dataclass(frozen=True)
class Refinement:
    """A finer mesh for one net, for the copper around one part, or in a box x0, y0, x1, y1."""

    mesh_mm: float
    net: str | None = None
    ref: str | None = None
    box_mm: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class Options:
    detail: str = "standard"
    mesh_mm: float | None = None
    refine: tuple[Refinement, ...] = ()
    max_seconds: float | None = None
    stack: Mapping | None = None
    placement: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    heights_mm: tuple[float, ...] = HEIGHTS_MM
    nets: tuple[str, ...] | None = None
    time_window_s: tuple[float, float] | None = None

    @classmethod
    def from_json(cls, values: Mapping) -> "Options":
        """Options as clients send them. ValueError names the first one that cannot be used."""
        if not isinstance(values, Mapping):
            raise ValueError("options must be an object")  # noqa: TRY004 - clients show every ValueError.
        if not all(map(_is_name, values)):
            raise ValueError("every option must have a name in UTF-8")
        if unknown := sorted(set(values) - _FIELDS):
            raise ValueError(f"unknown option {unknown[0]}; choose from {', '.join(sorted(_FIELDS))}")
        given = {name: value for name, value in values.items() if value is not None}
        detail = given.get("detail", "standard")
        if not isinstance(detail, str) or detail not in DETAILS:
            raise ValueError("detail must be standard or fine")
        heights = tuple(_number("heights_mm", height, -50, 50) for height in _items("heights_mm", given.get("heights_mm", HEIGHTS_MM), _MOST_HEIGHTS))
        if not heights:
            raise ValueError("heights_mm must list at least one height")
        if any(abs(height) < _LEAST_HEIGHT_MM for height in heights):
            raise ValueError(f"heights_mm must be at least {_LEAST_HEIGHT_MM:g} mm above or below the board")
        stack = given.get("stack")
        if stack is not None:
            if isinstance(stack, Mapping) and stack.get("assumed", False) is not False:
                raise ValueError("stack: leave out assumed; a stack that is sent counts as declared, so check its values first")
            if not all(map(_is_name, declared_stack(stack).layers)):
                raise ValueError("stack: every layer must have a name in UTF-8")
        return cls(
            detail=detail, heights_mm=heights, stack=stack,
            mesh_mm=_number("mesh_mm", given["mesh_mm"], _FINEST_MM, _COARSEST_MM) if "mesh_mm" in given else None,
            max_seconds=checked_limit(given["max_seconds"]) if "max_seconds" in given else None,
            refine=tuple(_refinement(item) for item in _items("refine", given.get("refine", ()), _MOST_REFINEMENTS)),
            placement=_placement(given.get("placement", {})),
            nets=_nets(given["nets"]) if "nets" in given else None,
            time_window_s=_time_window(given["time_window_s"]) if "time_window_s" in given else None)


def _nets(value: object) -> tuple[str, ...]:
    nets = _items("nets", value, 16)
    if not nets or not all(map(_is_name, nets)) or len(set(nets)) != len(nets):
        raise ValueError("nets must list 1 to 16 unique names in UTF-8")
    return tuple(nets)


def _time_window(value: object) -> tuple[float, float]:
    values = _items("time_window_s", value, 2)
    if (len(values) != 2 or any(type(v) not in (int, float) or not 0 <= v <= sys.float_info.max for v in values)
            or values[0] >= values[1]):
        raise ValueError("time_window_s must contain finite numbers 0 <= start < stop")
    return float(values[0]), float(values[1])


def _number(name: str, value: object, low: float, high: float) -> float:
    if type(value) not in (int, float) or not low <= value <= high:  # Not a number lies in no range.
        raise ValueError(f"{name} must be a number from {low:g} to {high:g}")
    return float(value)


def _items(name: str, values: object, most: int) -> Sequence:
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{name} must be a list")  # noqa: TRY004 - as above.
    if len(values) > most:
        raise ValueError(f"{name} must have at most {most} entries")
    return values


def _is_name(value: object) -> bool:
    """A text that can also be sent back: JSON can carry half of a Unicode pair, UTF-8 cannot."""
    return isinstance(value, str) and bool(value) and not any("\ud800" <= sign <= "\udfff" for sign in value)


def _placement(values: object) -> dict[str, tuple[str, str]]:
    if not isinstance(values, Mapping):
        raise ValueError("placement must be an object")  # noqa: TRY004 - as above.
    if len(values) > _MOST_PLACEMENTS:
        raise ValueError(f"placement must have at most {_MOST_PLACEMENTS} entries")
    for name, pin in values.items():
        if not _is_name(name) or not isinstance(pin, (list, tuple)) or len(pin) != 2 or not all(map(_is_name, pin)):
            raise ValueError("placement must give a part and a pad for every connection, as in {\"load:1\": [\"J2\", \"1\"]}")
    return {name: tuple(pin) for name, pin in values.items()}


def _refinement(item: object) -> Refinement:
    given = {name: value for name, value in item.items() if value is not None} if isinstance(item, Mapping) else {}
    targets = {name: value for name, value in given.items() if name != "mesh_mm"}
    if "mesh_mm" not in given or len(targets) != 1 or not targets.keys() <= {"net", "ref", "box_mm"}:
        raise ValueError("every entry of refine needs mesh_mm and exactly one of net, ref and box_mm")
    (name, target), = targets.items()
    if name != "box_mm":
        if not _is_name(target):
            raise ValueError(f"refine: {name} must be a name")
        return Refinement(_number("refine: mesh_mm", given["mesh_mm"], _FINEST_MM, _COARSEST_MM), **targets)
    if not isinstance(target, (list, tuple)) or len(target) != 4:
        raise ValueError("refine: box_mm must be four numbers: x0, y0, x1, y1")
    x0, y0, x1, y1 = (_number("refine: box_mm", value, -1e4, 1e4) for value in target)
    if x1 <= x0 or y1 <= y0:
        raise ValueError("refine: box_mm must have x1 above x0 and y1 above y0")
    return Refinement(_number("refine: mesh_mm", given["mesh_mm"], _FINEST_MM, _COARSEST_MM), box_mm=(x0, y0, x1, y1))


def declared_stack(values: object) -> "Stackup":
    """A stack from its JSON form. ValueError says what no board has."""
    from tracecad.sim.parasitics.stack import Stackup, checked, refuse_impossible

    try:
        given = {name: value for name, value in values.items() if name != "assumed"}
        stack = checked(Stackup(**given))
        refuse_impossible(stack)
    except (TypeError, AttributeError, OverflowError):
        raise ValueError("stack: must have the fields of a layer stack") from None
    except ValueError as problem:
        raise ValueError(f"stack: {problem}") from None
    if stack.permittivity is None:
        raise ValueError("stack: must declare a permittivity between copper layers")
    return stack


def stack_of(design: Mapping, options: Options, layers: list[str], thickness_mm: float):
    """The stack to use and whether it is assumed: the chosen one, then one from extracted copper, then a usual one."""
    if options.stack is not None:
        return declared_stack(options.stack), False
    for entry in (design.get("simulation_spec") or {}).get("interconnect") or ():
        if stack := entry["provenance"].get("stack"):
            return declared_stack(stack), False
    return declared_stack(_usual(layers, thickness_mm)), True


def _usual(layers: list[str], thickness_mm: float) -> dict:
    """1 oz outside and half an ounce inside, with prepreg of 0.2 mm below the outer layers and equal cores."""
    count = len(layers)
    copper = [_OUTER_MM if index in (0, count - 1) else _INNER_MM for index in range(count)]
    dielectric = thickness_mm - sum(copper)
    if count >= 4:
        core = (dielectric - 2 * _PREPREG_MM) / (count - 3)
        gaps = [_PREPREG_MM, *[core] * (count - 3), _PREPREG_MM]
    else:
        gaps = [dielectric / max(count - 1, 1)] * (count - 1)
    depths, depth = [], 0.0
    for index in range(count):
        depths.append(round(depth, 6))
        depth += copper[index] + (gaps[index] if index < count - 1 else 0.0)
    return {"layers": {name: [at, thick] for name, at, thick in zip(layers, depths, copper)}, "resistivity_ohm_m": 1.72e-8,
            "temperature_c": 20.0, "via_plating_mm": 0.025, "relative_uncertainty": 0.25, "permittivity": [_PERMITTIVITY] * (count - 1)}
