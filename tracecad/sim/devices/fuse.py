"""Electro-thermal fuses: an element that heats, cools into its surroundings and opens once.

The melting fraction is 0 at 25 °C and 1 where the published average curve melts the element. The model opens it a
little later, by the numerical error of the heat. Heat leaves the element through its body and the board, each with a
share of the final temperature rise and a time constant.
"""

import math
from typing import ClassVar

from ..characterization.records import Assumption, Limit
from ..connectivity import Element
from .thermal import PEAK_ERROR, RELTOL, heat_path, heat_source, short_memories

REFERENCE_C = 25.0
_OPENS_AT = 1 + PEAK_ERROR  # The numerical error alone never opens the element.
_INTACT_BELOW = 1 - PEAK_ERROR  # A run that ends between the two without an opening has decided nothing.
_MOLTEN_FOR_SURE = 2  # The peak memory needs no larger values, and the rounding of a huge one would disturb it.
_OPENING_RAMP = 1e-4  # The opening rate rises over this much melting. A jump would leave some steps without a solution.
_SHORT_OHM = 1e-6
_OPENED = 0.99  # The opening state counts as complete from here on, and it takes `opening_time` to get here.
_SETTLED = math.log(1 / (1 - _OPENED))
_PEAK_LAG = 20  # The peak memory follows the element this much faster than the element opens.
_LITTELFUSE = ("Littelfuse 466 series datasheet, rev. GD 12/16/20, "
               "https://www.littelfuse.com/assetdocs/fuse-466-datasheet?assetguid=dbe9bcd7-6072-4adf-bf5b-d33e52a6b90f")
_FUSEOLOGY = ("Littelfuse Fuseology Selection Guide, "
              "https://www.littelfuse.com/assetdocs/fuseology-selection-guide?assetguid=d812dff2-1c47-4dc3-bce7-07a4001ddc32")

_BOUNDS = {
    "cold_resistance": (1e-6, 1e4),
    "hot_ratio": (1.001, 100),
    "melting_i2t": (1e-9, 1e9),
    "fusing_current": (1e-5, 1e5),
    "melting_rise": (1, 4000),
    "body_share": (1e-9, 0.999),
    "body_time": (1e-6, 1e5),
    "board_share": (1e-9, 0.999),
    "board_time": (1e-6, 1e5),
    "open_resistance": (1, 1e12),
    "opening_time": (1e-7, 1),
}


def _stages(parameters: dict) -> tuple[tuple[float, float], ...]:
    """Share and time constant of the element, the body and the board.

    A pulse too short to lose heat melts the element at `melting_i2t`. That fixes how fast it warms, and the
    element's own time constant is what the two slower stages leave of that rate.
    """
    p = parameters
    slow = ((p["body_share"], p["body_time"]), (p["board_share"], p["board_time"]))
    share = 1 - sum(share for share, _ in slow)
    warming = (p["fusing_current"]**2 * p["hot_ratio"] * math.log(p["hot_ratio"])
               / ((p["hot_ratio"] - 1) * p["melting_i2t"]))
    rate = warming - sum(share / time for share, time in slow)
    if share <= 0 or rate <= 0:
        raise ValueError("fuse stages leave no share or time for the element itself")
    return ((share, share / rate), *slow)


class ThermalFuse:
    """A fuse of any make, from its declared resistance, melting energy and time-current behavior."""

    TERMINALS = ("p", "n")
    CURRENTS = ("fuse",)
    FAULTS = ("open", "short")
    STATES: ClassVar[dict[str, str]] = {"melting": "", "temperature": "°C", "opened": ""}
    RELTOL = RELTOL
    DEFAULTS: ClassVar[dict[str, float]] = {
        "cold_resistance": 0.106, "hot_ratio": 1.9, "melting_i2t": 0.0276, "fusing_current": 1.17,
        "melting_rise": 230.0, "body_share": 0.53, "body_time": 0.048, "board_share": 0.29, "board_time": 15.0,
        "open_resistance": 1e4, "opening_time": 1e-5,
    }
    LIMITATIONS: ClassVar[list[str]] = [
        "The defaults describe a Littelfuse 0466.750. Declare every parameter for another fuse.",
        ("Heat balance with constant thermal parameters; the board stage depends on the copper around the fuse. "
         "Real fuses spread around their average curve."),
        "Arcing, clearing I²t and pulse fatigue are not modelled: the current falls within the declared opening time.",
    ]
    VERSIONS: ClassVar[dict[str, dict]] = {"1": {
        "states": STATES,
        "characterization": {"part": None, "facts": {}, "assumptions": {}},
    }}

    @staticmethod
    def validate(parameters: dict) -> None:
        if set(parameters) != set(_BOUNDS):
            raise ValueError("invalid fuse parameters")
        for name, (low, high) in _BOUNDS.items():
            value = parameters[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise ValueError(f"invalid fuse parameter: {name}")
        _stages(parameters)

    @staticmethod
    def context(part: Element, parts: list[Element], corner: dict) -> dict:
        return {"ambient_c": corner.get("temperature_c", REFERENCE_C), "starts_cold": corner.get("starts_cold", False)}

    @staticmethod
    def guards(part: Element, index: int) -> list[dict]:
        """Refuse a run whose end leaves open whether the element melted."""
        if "states" not in part.manifest:
            return []
        return [{"quantity": f"v(undecidedz{index})", "limit": _INTACT_BELOW, "final": True, "message": (
            f"FUSE: {part.ref} has reached {_INTACT_BELOW * 100:g} % of its melting heat or more and has not opened completely "
            f"when the run ends. The error of the solver is up to {PEAK_ERROR * 100:g} %, so nothing in this run decides "
            "whether the fuse holds. Let it run longer, or change the surge")}]

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None, *, ambient_c: float = REFERENCE_C,
             starts_cold: bool = False) -> list[str]:
        cls.validate(part.parameters)
        if fault is not None and fault not in cls.FAULTS:
            raise ValueError("unsupported fuse fault")
        p, z = part.parameters, f"z{index}"
        ambient = (ambient_c - REFERENCE_C) / p["melting_rise"]
        if ambient >= 1 or 1 + (p["hot_ratio"] - 1) * ambient <= 0:
            raise ValueError("ambient temperature is outside the fuse model")
        first, second = part.nodes
        lines = [f"vfuse{z} {first} fuse{z} 0",
                 f"btemperature{z} temperature{z} 0 v={REFERENCE_C:.17g}+{p['melting_rise']:.17g}*v(melting{z})"]
        if fault is not None:
            bridge = [f"rfuse{z} fuse{z} {second} {_SHORT_OHM:.17g}"] if fault == "short" else []
            return [*lines, *bridge, f"vmelting{z} melting{z} 0 {ambient:.17g}",
                    f"vopened{z} opened{z} 0 {int(fault == 'open')}"]
        # The heat of the solid element, as a share of what melts it in the long run. The gap adds none: its arc is not
        # modelled, and within a long solver step a gap that heated the element would melt it and so justify itself. At an
        # operating point there is no gap. The solver then finds the balance more easily from the voltage.
        warm, full = _warm(p, z, ambient), p["fusing_current"]**2 * p["hot_ratio"]
        power = f"((time>0) ? i(vfuse{z})^2*{warm}/{full:.17g} : v(fuse{z},{second})^2/{warm}/{p['cold_resistance']**2 * full:.17g})"
        stages = _stages(p)
        return [*lines, *_element(p, z, second, ambient),
                f"bmelting{z} melting{z} 0 v=v(rise{z})+{ambient:.17g}",
                heat_source(f"rise{z}", power, z, starts_cold=starts_cold), *heat_path(f"rise{z}", stages, z),
                *short_memories(power, stages[0][1], z)]


def _warm(p: dict, z: str, ambient: float) -> str:
    """The resistance of the solid element relative to the cold one. It is never colder than its surroundings."""
    return f"(1+{p['hot_ratio'] - 1:.17g}*min(max(v(melting{z}),{ambient:.17g}),1))"


def _element(p: dict, z: str, second: str, ambient: float) -> list[str]:
    """The resistance of the element, and the states that open it for good once it has melted."""
    hot = f"({p['cold_resistance']:.17g}*{_warm(p, z, ambient)})"
    opening = p["opening_time"] / _SETTLED
    molten = f"min(max((v(peak{z})-{1 + _OPENS_AT:.17g})/{_OPENING_RAMP:.17g},0),1)"
    heat = f"min(v(melting{z}),{_MOLTEN_FOR_SURE})"
    return [
        # The resistance rises exponentially from the hot element to the open gap while the state runs from 0 to 1. The
        # limits hold for the guesses of the solver alone: far outside, the exponential would overflow and end the run.
        (f"bfuse{z} fuse{z} {second} i=v(fuse{z},{second})/{hot}"
         f"*exp(-((time>0) ? min(max(v(opened{z}),0),1) : 0)*ln({p['open_resistance']:.17g}/{hot}))"),
        # The highest melting fraction so far opens the element. A state that held itself open would also be a
        # solution of a long solver step in which the element never melts. An operating point has no memory, so
        # it shows the heated element, with a melting fraction above 1 when the fuse would open. There the peak is
        # the present value: a one-way law would put the solution on its own switching edge.
        *_state(f"peak{z}", f"max({heat}+1-v(peak{z}),0)", opening / _PEAK_LAG, start=heat),
        *_state(f"gap{z}", f"{molten}*(2-v(gap{z}))", opening, start="0"),
        f"bopened{z} opened{z} 0 v=v(gap{z})-1",
        # The highest heat of an element that has not opened completely, for the guard. The memory lags behind a fast
        # surge, so the present heat counts as well. An operating point has no error of this kind.
        f"bundecided{z} undecided{z} 0 v=(time>0 && v(opened{z})<{_OPENED}) ? max(v(peak{z})-1,v(melting{z})) : 0",
    ]


def _state(node: str, rate: str, time: float, *, start: str) -> list[str]:
    """A node that starts at one more than a value, then integrates its rate over the time constant.

    The solver allows a state an error in proportion to its charge. One that starts without charge could not begin to
    move within the shortest step, hence the one volt more. No leak may drain it: a fuse has to hold for hours. The
    capacitance is small, because the solver accepts a current near zero only when it is exact to 1 pA. In a settled
    circuit the memory of the highest heat rests on the kink of its law, where every iteration changes that current.
    """
    return [f"c{node} {node} 0 1n",
            f"b{node} 0 {node} i=(time>0) ? ({rate})*{1e-9 / time:.17g} : (1+{start}-v({node}))*1m"]


class FUSE0466(ThermalFuse):
    """Littelfuse 0466.750. Version 1 is a fixed resistor that never heats or opens."""

    LIMITATIONS: ClassVar[list[str]] = [
        ("Typical heat balance fitted to the average time-current curve, within 2.5 % of current from 1 ms to 100 s. "
         "Real fuses spread more; the datasheet bounds only 200 % and 300 % of the rating."),
        ("The curve ends at 100 s and 1.17 A. At 25 °C the model never opens below that, although the datasheet "
         "guarantees only 0.75 A for four hours."),
        ("Ambient temperature acts through the heat balance alone. The published rerating is stricter above 40 °C "
         "(69 % against 85 % at 90 °C); apply it to continuous loading."),
        "Arcing and clearing I²t are not modelled: the current falls within an assumed 10 µs of melting.",
        "An opened fuse leaks through 10 kΩ, the guaranteed minimum; most leak less.",
        ("Pulse fatigue is not modelled. Littelfuse allows 48 % of the melting I²t for 100 pulses and 22 % for "
         "100 000, at least 10 s apart."),
    ]
    VERSIONS: ClassVar[dict[str, dict]] = {
        "1": {
            "digest": "b1dba01ac8b25d402faa2190219af834dae6bb162e2b5392f0381eb6a468489b",
            "known_fault": "It is a fixed resistor: it never heats up and never opens, whatever current flows.",
            "cured_by": "2",
            "parameters": {"cold_resistance": 0.106},
            "limitations": ["Fixed cold resistance; no automatic melting or thermal dynamics."],
        },
        "2": {
            "states": ThermalFuse.STATES,
            "characterization": {
                "part": "0466.750NR",
                "facts": {name: limit._asdict() for name, limit in {
                    "rated_current": Limit(None, None, 0.75, "A", _LITTELFUSE),
                    "cold_resistance": Limit(None, 0.106, None, "ohm", _LITTELFUSE),
                    "voltage_drop": Limit(None, 0.09865, None, "V", f"{_LITTELFUSE}, at rated current"),
                    "melting_i2t": Limit(None, 0.0276, None, "A2s",
                                         f"{_LITTELFUSE}; constant for pulses up to 1 ms ({_FUSEOLOGY})"),
                    "current_opening_after_100s": Limit(None, 1.173, None, "A", f"{_LITTELFUSE}, average curve"),
                    "opening_time_200_percent": Limit(None, None, 5.0, "s", _LITTELFUSE),
                    "opening_time_300_percent": Limit(None, None, 0.2, "s", _LITTELFUSE),
                    "opening_time_100_percent": Limit(14400.0, None, None, "s", _LITTELFUSE),
                    "open_resistance": Limit(1e4, None, None, "ohm", _LITTELFUSE),
                    "voltage_rating": Limit(None, None, 63.0, "V", _LITTELFUSE),
                }.items()},
                "assumptions": {name: assumption._asdict() for name, assumption in {
                    "heat_path": Assumption(0.975, 1.0, 1.025, "ratio of current", (
                        "Body and board stages fitted to eight points of the average time-current curve; the eight points "
                        "between them agree within 2.5 %. This is the error of the fit. The datasheet gives no spread of "
                        "real fuses along the curve.")),
                    "melting_rise": Assumption(200.0, 230.0, 270.0, "K", (
                        "Follows from the hot resistance with the 0.39 %/K of copper. It scales only the reported "
                        "temperature and the effect of the ambient.")),
                    "opening_time": Assumption(1e-6, 1e-5, 1e-4, "s",
                                               "No clearing data are published; matters for I²t above about 20 A."),
                }.items()},
            },
        },
    }

    @staticmethod
    def validate(parameters: dict) -> None:
        if set(parameters) != set(FUSE0466.VERSIONS["1"]["parameters"]):
            ThermalFuse.validate(parameters)
            return
        resistance = parameters["cold_resistance"]
        if isinstance(resistance, bool) or not isinstance(resistance, (int, float)) or not 1e-12 <= resistance <= 1e12:
            raise ValueError("invalid fuse parameter: cold_resistance")

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None, *, ambient_c: float = REFERENCE_C,
             starts_cold: bool = False) -> list[str]:
        if part.manifest.get("version") != "1":
            return super().emit(part, index, fault, ambient_c=ambient_c, starts_cold=starts_cold)
        cls.validate(part.parameters)
        if fault is not None and fault not in cls.FAULTS:
            raise ValueError("unsupported fuse fault")
        first, second = part.nodes
        lines = [f"vfusez{index} {first} fusez{index} 0"]
        if fault != "open":
            resistance = _SHORT_OHM if fault == "short" else part.parameters["cold_resistance"]
            lines.append(f"rfusez{index} fusez{index} {second} {resistance:.17g}")
        return lines
