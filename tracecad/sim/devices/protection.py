"""Exploratory diode and surge suppressor approximations."""

import math
from typing import ClassVar

from tracecad.lab_garage_parts import Assumption, Limit

from ..connectivity import Element
from .fuse import FUSE0466  # noqa: F401 - until the registry imports the fuse from its own module
from .thermal import heat_path

_REFERENCE_C = 25.0
_BOURNS = "Bourns SMAJ series datasheet, https://www.bourns.com/docs/Product-Datasheets/SMAJ.pdf"
_ST = "STMicroelectronics DS1251 rev. 15 table 2, https://www.st.com/resource/en/datasheet/smaj33a.pdf"
# Junction stress per unit of rated power, and time constant. Fitted to the Bourns pulse rating curve, where the
# rated power falls with the 0.44th power of the width. Rated pulses from 1 µs to 10 ms end at full stress within 3 %.
_JUNCTION = ((0.0805, 6.95e-7), (0.181, 1.11e-5), (0.714, 2.15e-4), (4.40, 6.07e-3))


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


def _forward_junction(index: int, cathode: str) -> list[str]:
    return [f".model tvsforwardz{index} d(is=1e-12 n=1.5)",
            f"dforwardz{index} junctionz{index} {cathode} tvsforwardz{index}"]


class TVS(_Protection):
    """A unidirectional suppressor of any make, from its breakdown, slope, heating and pulse rating.

    The stress is 1 when the junction is as hot as at the end of a rated pulse.
    """

    STATES: ClassVar[dict[str, str]] = {"stress": ""}
    DEFAULTS: ClassVar[dict[str, float]] = {"breakdown_voltage": 38.65, "dynamic_resistance": 0.43,
                                           "heating_rise": 10.7, "surge_power": 400.0, "breakdown_tempco": 1e-3}
    LIMITATIONS: ClassVar[list[str]] = [
        "The defaults describe an SMAJ33A. Declare every parameter for another suppressor.",
        ("Non-repetitive stress at 25 °C ambient, from the shape of the SMAJ pulse rating curve between 1 µs and "
         "10 ms. Derate the accepted stress for a hotter ambient."),
        "No junction capacitance, leakage or failure: a stress above 1 is beyond the rating, not a simulated short.",
    ]
    VERSIONS: ClassVar[dict[str, dict]] = {"1": {
        "states": STATES,
        "characterization": {"part": None, "facts": {}, "assumptions": {}},
    }}

    @staticmethod
    def context(part: Element, parts: list[Element], corner: dict) -> dict:
        return {"ambient_c": corner.get("temperature_c", _REFERENCE_C)}

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None, *, ambient_c: float = _REFERENCE_C) -> list[str]:
        cls.validate(part.parameters)
        if fault is not None:
            raise ValueError("unsupported suppressor fault")
        anode, cathode = part.nodes
        p, stress = part.parameters, f"stressz{index}"
        breakdown = p["breakdown_voltage"] * (1 + p["breakdown_tempco"] * (ambient_c - _REFERENCE_C))
        if breakdown <= 0:
            raise ValueError("ambient temperature is outside the suppressor model")
        reverse = f"-v(junctionz{index},{cathode})"
        return [
            f"vjunctionz{index} {anode} junctionz{index} 0",
            *_forward_junction(index, cathode),
            (f"bclampz{index} junctionz{index} {cathode} i=-max(0,({reverse}-{breakdown:.17g}"
             f"-{p['heating_rise']:.17g}*v({stress}))/{p['dynamic_resistance']:.17g})"),
            f"bheatz{index} 0 {stress} i=v(junctionz{index},{cathode})*i(vjunctionz{index})/{p['surge_power']:.17g}",
            *heat_path(stress, "0", _JUNCTION, f"z{index}"),
        ]


class SMAJ33A(TVS):
    """Bourns SMAJ33A. Version 1 uses the slope of a 1 ms surge for every pulse and does not heat."""

    LIMITATIONS: ClassVar[list[str]] = [
        ("Clamps at the published 69.3 V for 37.5 A (8/20 µs) and 53.3 V for 7.5 A (10/1000 µs) with the maximum "
         "breakdown voltage of 40.6 V; the default is the middle of its range."),
        ("The stress follows the published rating curve. The table's 8/20 µs current of 37.5 A is less strict and "
         "reaches a stress of 1.36."),
        *TVS.LIMITATIONS[1:],
    ]
    VERSIONS: ClassVar[dict[str, dict]] = {
        "1": {
            "digest": "8a0bd1769ad660a9f8527e2db7d99febde39f466d5dabcc4fa61474e90b7a382",
            "parameters": {"breakdown_voltage": 38.65, "dynamic_resistance": 1.95},
            "limitations": ["Piecewise linear reverse clamp; surge waveform, capacitance and heating not modeled."],
        },
        "2": {
            "states": TVS.STATES,
            "characterization": {
                "part": "SMAJ33A",
                "facts": {name: limit._asdict() for name, limit in {
                    "breakdown_voltage": Limit(36.7, None, 40.6, "V", f"{_BOURNS} p.2, 1 mA"),
                    "clamp_voltage_10_1000": Limit(None, None, 53.3, "V", f"{_BOURNS} p.2, 7.5 A"),
                    "clamp_voltage_8_20": Limit(None, None, 69.3, "V", f"{_BOURNS} p.2, 37.5 A"),
                    "surge_power": Limit(400.0, None, None, "W", f"{_BOURNS} p.1, 10/1000 µs"),
                    "breakdown_tempco": Limit(None, None, 1e-3, "1/K", f"{_ST}, the same type"),
                }.items()},
                "assumptions": {name: assumption._asdict() for name, assumption in {
                    "dynamic_resistance": Assumption(0.42, 0.43, 0.88, "ohm", (
                        "Slope left after heating explains the difference between the two published clamping "
                        f"voltages; 0.88 ohm is the total 8/20 µs slope in {_ST}.")),
                    "heating_rise": Assumption(7.0, 10.7, 11.5, "V", (
                        "Rise of the breakdown voltage at full stress, from the same two clamping voltages. "
                        "With 0.1 %/K it corresponds to about 270 K.")),
                }.items()},
            },
        },
    }

    @classmethod
    def validate(cls, parameters: dict) -> None:
        released = cls.VERSIONS["1"]["parameters"]
        super().validate({**cls.DEFAULTS, **parameters} if set(parameters) == set(released) else parameters)

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None, *, ambient_c: float = _REFERENCE_C) -> list[str]:
        if part.manifest.get("version") != "1":
            return super().emit(part, index, fault, ambient_c=ambient_c)
        cls.validate(part.parameters)
        if fault is not None:
            raise ValueError("unsupported SMAJ33A fault")
        a, k = part.nodes
        p = part.parameters
        return [
            f"vjunctionz{index} {a} junctionz{index} 0",
            *_forward_junction(index, k),
            (f"bclampz{index} junctionz{index} {k} "
             f"i=-max(0,(-v(junctionz{index},{k})-{p['breakdown_voltage']:.17g})"
             f"/{p['dynamic_resistance']:.17g})"),
        ]
