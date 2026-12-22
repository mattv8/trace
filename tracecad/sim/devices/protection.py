"""Exploratory diode, TVS and fuse approximations."""

import math
from typing import ClassVar

from ..connectivity import Element


class _Protection:
    CURRENTS = ("junction",)
    FAULTS = ()
    TERMINALS = ("a", "k")

    @classmethod
    def validate(cls, parameters: dict) -> None:
        if set(parameters) != set(cls.DEFAULTS):
            raise ValueError("invalid protection parameters")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
               or not 1e-12 <= v <= 1e12 for v in parameters.values()):
            raise ValueError("protection parameters must be finite, positive and bounded")


class SS110(_Protection):
    DEFAULTS: ClassVar[dict[str, float]] = {"saturation_current": 17.007e-6, "emission_coefficient": 2.0865,
                                           "series_resistance": 0.088792, "reverse_voltage": 100.0}
    LIMITATIONS: ClassVar[list[str]] = ["Typical diode model; reverse breakdown current and thermal effects are approximate."]

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None) -> list[str]:
        cls.validate(part.parameters)
        if fault is not None:
            raise ValueError("unsupported SS110 fault")
        p = part.parameters
        a, k = part.nodes
        return [
            f"vjunctionz{index} {a} junctionz{index} 0",
            (f".model diodez{index} d(is={p['saturation_current']:.17g} "
             f"n={p['emission_coefficient']:.17g} rs={p['series_resistance']:.17g} "
             f"bv={p['reverse_voltage']:.17g} ibv=0.001)"),
            f"ddiodez{index} junctionz{index} {k} diodez{index}",
        ]


class SMAJ33A(_Protection):
    DEFAULTS: ClassVar[dict[str, float]] = {"breakdown_voltage": 38.65, "dynamic_resistance": 1.95}
    LIMITATIONS: ClassVar[list[str]] = ["Piecewise linear reverse clamp; surge waveform, capacitance and heating not modeled."]

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None) -> list[str]:
        cls.validate(part.parameters)
        if fault is not None:
            raise ValueError("unsupported SMAJ33A fault")
        a, k = part.nodes
        p = part.parameters
        return [
            f"vjunctionz{index} {a} junctionz{index} 0",
            f".model tvsforwardz{index} d(is=1e-12 n=1.5)",
            f"dforwardz{index} junctionz{index} {k} tvsforwardz{index}",
            (f"bclampz{index} junctionz{index} {k} "
             f"i=-max(0,(-v(junctionz{index},{k})-{p['breakdown_voltage']:.17g})"
             f"/{p['dynamic_resistance']:.17g})"),
        ]


class FUSE0466(_Protection):
    TERMINALS = ("p", "n")
    CURRENTS = ("fuse",)
    FAULTS = ("open", "short")
    DEFAULTS: ClassVar[dict[str, float]] = {"cold_resistance": 0.106}
    LIMITATIONS: ClassVar[list[str]] = ["Fixed cold resistance; no automatic melting or thermal dynamics."]

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None) -> list[str]:
        cls.validate(part.parameters)
        if fault is not None and fault not in cls.FAULTS:
            raise ValueError("unsupported fuse fault")
        p, n = part.nodes
        lines = [f"vfusez{index} {p} fusez{index} 0"]
        if fault != "open":
            resistance = 1e-6 if fault == "short" else part.parameters["cold_resistance"]
            lines.append(f"rfusez{index} fusez{index} {n} {resistance:.17g}")
        return lines
