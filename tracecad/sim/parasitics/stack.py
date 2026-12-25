"""Declared layer stack of a board: copper depths, conductor data and the dielectrics between."""

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from itertools import pairwise
from types import MappingProxyType

from .lines import Side

# NBS Handbook 100, Copper Wire Tables (1966), section 1.2 b: the resistance of copper is linear in temperature "up to
# 200 °C, and probably in the interval -100 to +300 °C to the accuracy to which the use of tables is justified".
COPPER_LINEAR_C = (-100.0, 300.0)


@dataclass(frozen=True)
class Stackup:
    """Layer name to (depth, copper thickness) in mm; resistivity at temperature.

    `permittivity` lists the relative permittivity between neighbouring copper layers from the top down.
    `solder_mask` is the (thickness, permittivity) of the coat above the outer copper.
    """

    layers: Mapping[str, tuple[float, float]]
    resistivity_ohm_m: float
    temperature_c: float
    via_plating_mm: float
    relative_uncertainty: float
    permittivity: tuple[float, ...] | None = None
    solder_mask: tuple[float, float] | None = None

    def __post_init__(self):
        object.__setattr__(self, "layers", MappingProxyType({k: tuple(v) for k, v in self.layers.items()}))

    @property
    def digest(self) -> str:
        """SHA-256 of the declared values, so results stay bound to their stack."""
        values = {**vars(self), "layers": sorted((name, *values) for name, values in self.layers.items())}
        return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @property
    def names(self) -> list[str]:
        return sorted(self.layers, key=lambda name: self.layers[name][0])

    def middle(self, layer: str) -> float:
        depth, thickness = self.layers[layer]
        return depth + thickness / 2

    def between(self, upper: float, lower: float) -> list[str]:
        """Copper layers whose depths lie in this range, from the top down."""
        return [name for name in self.names if upper <= self.layers[name][0] <= lower]

    def side(self, layer: str, downwards: bool, plane: str | None) -> Side:
        """Dielectrics from the copper of a layer to a plane, or out of the board when there is none."""
        if self.permittivity is None:
            raise ValueError("the stack must declare a permittivity between copper layers")
        names, step = self.names, 1 if downwards else -1
        index, layers = names.index(layer), []
        while names[index] != plane and 0 <= index + step < len(names):
            upper, lower = sorted((index, index + step))
            faces = self.layers[names[upper]], self.layers[names[lower]]
            gap = faces[1][0] - faces[0][0] - faces[0][1]
            # Resin fills the etched parts of a copper layer that the line passes.
            passed = 0.0 if not layers else self.layers[names[index]][1]
            layers.append((gap + passed, self.permittivity[upper]))
            index += step
        if plane is None and not layers and self.solder_mask:
            layers.append(self.solder_mask)
        return Side(tuple(layers), plane is not None)


def number(value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid numeric geometry")
    return float(value)


def checked(stack: Stackup) -> Stackup:
    """Validate a declared stack and return it with plain float values."""
    if not isinstance(stack, Stackup) or not isinstance(stack.layers, Mapping) or not stack.layers:
        raise ValueError("stackup required")
    layers = {}
    for name, values in stack.layers.items():
        if not isinstance(name, str) or not name.endswith(".Cu") or len(values) != 2:
            raise ValueError("invalid stack layer")
        depth, thickness = map(number, values)
        if depth < 0 or thickness <= 0:
            raise ValueError("invalid stack dimensions")
        layers[name] = (depth, thickness)
    if len({depth for depth, _ in layers.values()}) != len(layers):
        raise ValueError("duplicate stack depths")
    resistivity, temperature, plating, uncertainty = map(number, (
        stack.resistivity_ohm_m, stack.temperature_c, stack.via_plating_mm, stack.relative_uncertainty))
    if resistivity <= 0 or temperature <= -273.15 or plating <= 0 or not 0 <= uncertainty < 1:
        raise ValueError("invalid material data")
    return replace(stack, layers=layers, resistivity_ohm_m=resistivity, temperature_c=temperature,
                   via_plating_mm=plating, relative_uncertainty=uncertainty, **_dielectrics(stack, layers))


def refuse_impossible(stack: Stackup) -> None:
    """Name a value that no printed board has. Calculations with it would fail or mean nothing."""
    values = [("resistivity", stack.resistivity_ohm_m, 1e-9, 1e-4, "ohm m"), ("plating", stack.via_plating_mm, 1e-3, 1.0, "mm"),
              ("temperature", stack.temperature_c, *COPPER_LINEAR_C, "°C")]
    values += [("copper thickness", thickness, 1e-3, 2.0, "mm") for _, thickness in stack.layers.values()]
    values += [("depth", depth, 0.0, 50.0, "mm") for depth, _ in stack.layers.values()]
    values += [("permittivity", value, 1.0, 1e4, "") for value in stack.permittivity or ()]
    if stack.solder_mask:
        values += [("solder mask", stack.solder_mask[0], 1e-3, 1.0, "mm"), ("permittivity", stack.solder_mask[1], 1.0, 1e4, "")]
    for name, value, lowest, highest, unit in values:
        if not lowest <= value <= highest:
            raise ValueError(f"no board has a {name} of {value:g} {unit}".rstrip())


def _dielectrics(stack: Stackup, layers: dict) -> dict:
    if stack.permittivity is None and stack.solder_mask is None:
        return {}
    permittivity = tuple(map(number, stack.permittivity or ()))
    mask = tuple(map(number, stack.solder_mask)) if stack.solder_mask else None
    faces = sorted(layers.values())
    if (len(permittivity) != len(layers) - 1 or any(value < 1 for value in permittivity)
            or (mask and (len(mask) != 2 or mask[0] <= 0 or mask[1] < 1))):
        raise ValueError("invalid dielectric data")
    if any(lower[0] - upper[0] - upper[1] <= 0 for upper, lower in pairwise(faces)):
        raise ValueError("copper layers leave no room for a dielectric")
    return {"permittivity": permittivity, "solder_mask": mask}
