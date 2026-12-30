"""Exploratory diode and surge suppressor approximations."""

import math
from typing import ClassVar

from ..characterization.records import Assumption, Limit
from ..connectivity import Element
from .thermal import RELTOL, heat_path, heat_source

_REFERENCE_C = 25.0
_BOURNS = "Bourns SMAJ series datasheet, https://www.bourns.com/docs/Product-Datasheets/SMAJ.pdf"
_ST = "STMicroelectronics DS1251 rev. 15 table 2, https://www.st.com/resource/en/datasheet/smaj33a.pdf"
# Stress index per unit of rated power, and time constant. Fitted to the Bourns pulse rating curve, where the rated
# power falls with the 0.44th power of the width, and to the continuous rating of 1 W. Rated pulses from 1 µs to 10 ms
# end at an index of 1 within 3 %; from there the slope is assumed to continue. It is no thermal path of a junction.
_PULSE_RATING = ((0.0801, 6.92e-7), (0.178, 1.09e-5), (0.664, 1.98e-4), (2.75, 3.99e-3), (16.9, 0.173), (93.1, 6.19))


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


class ReviewedTVS(_Protection):
    """A reviewed unidirectional clamp without an assumed pulse-survival curve."""

    PULSE_CURVE: ClassVar[tuple | None] = None
    STATES: ClassVar[dict[str, str]] = {}
    REQUIRES_MANUFACTURER: ClassVar[bool] = True
    TEST_CURRENT_A: ClassVar[float] = 1e-3

    @classmethod
    def validate(cls, parameters: dict) -> None:
        super().validate(parameters)
        if parameters["breakdown_voltage"] <= cls.TEST_CURRENT_A * parameters["dynamic_resistance"]:
            raise ValueError("suppressor knee must be positive")

    @staticmethod
    def context(part: Element, parts: list[Element], corner: dict) -> dict:
        return {"ambient_c": corner.get("temperature_c", _REFERENCE_C)}

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None, *, ambient_c: float = _REFERENCE_C) -> list[str]:
        cls.validate(part.parameters)
        if fault is not None:
            raise ValueError("unsupported suppressor fault")
        anode, cathode = part.nodes
        p = part.parameters
        breakdown = p["breakdown_voltage"] * (1 + p["breakdown_tempco"] * (ambient_c - _REFERENCE_C))
        knee = breakdown - cls.TEST_CURRENT_A * p["dynamic_resistance"]
        if not math.isfinite(knee) or knee <= 0:
            raise ValueError("ambient temperature is outside the suppressor model")
        return [
            f"vjunctionz{index} {anode} junctionz{index} 0",
            *_forward_junction(index, cathode),
            (f"bclampz{index} junctionz{index} {cathode} "
             f"i=-max(0,(-v(junctionz{index},{cathode})-{knee:.17g})/{p['dynamic_resistance']:.17g})"),
        ]


class SMF6_0A_TSC(ReviewedTVS):
    DEFAULTS: ClassVar[dict[str, float]] = {
        "breakdown_voltage": 7.02, "dynamic_resistance": 0.151, "breakdown_tempco": 6e-4,
    }
    LIMITATIONS: ClassVar[list[str]] = [
        ("Only Taiwan Semiconductor SMF6.0A in SOD-123FL is represented; other manufacturers or "
         "SOD-123W/SOD-123F packages require their own reviewed profile."),
        ("The 8/20 µs clamp and pulse-width survival or stress curve, including durations shorter than "
         "10/1000 µs, are unknown and unmodeled."),
        "Junction capacitance and reverse leakage below breakdown are unmodeled.",
        ("At 25 °C, parameter combinations where breakdown_voltage + 19.399 * dynamic_resistance exceeds 10.3 V "
         "leave the published 10/1000 µs clamp envelope."),
    ]
    VERSIONS: ClassVar[dict[str, dict]] = {"1": {
        "named_in_results": True,
        "states": {},
        "characterization": {
            "part": "SMF6.0A",
            "facts": {name: limit._asdict() for name, limit in {
                "standoff_voltage": Limit(None, None, 6.0, "V", "Taiwan Semiconductor SMF5.0A SERIES D2103 p.2, VRWM"),
                "breakdown_voltage": Limit(6.67, None, 7.37, "V", "Taiwan Semiconductor SMF5.0A SERIES D2103 p.2, VBR at IT = 1 mA, 25 °C"),
                "reverse_leakage_at_standoff": Limit(None, None, 800e-6, "A", "Taiwan Semiconductor SMF5.0A SERIES D2103 p.2, IR at VRWM = 6.0 V, 25 °C"),
                "clamp_voltage_10_1000": Limit(None, None, 10.3, "V", "Taiwan Semiconductor SMF5.0A SERIES D2103 p.2, VC at IPP = 19.4 A, 10/1000 µs"),
                "peak_pulse_current_10_1000": Limit(None, None, 19.4, "A", "Taiwan Semiconductor SMF5.0A SERIES D2103 p.2, IPP, 10/1000 µs"),
                "surge_power_10_1000": Limit(200.0, None, None, "W", "Taiwan Semiconductor SMF5.0A SERIES D2103 p.1, PPP, 10/1000 µs at 25 °C"),
                "operating_junction_temperature": Limit(-55.0, None, 150.0, "C", "Taiwan Semiconductor SMF5.0A SERIES D2103 p.1, TJ"),
            }.items()},
            "assumptions": {name: assumption._asdict() for name, assumption in {
                "dynamic_resistance": Assumption(0.120, 0.151, 0.151, "ohm", (
                    "Piecewise linear slope from VBR (6.67..7.37 V at 1 mA) to 10.3 V max clamp at 19.4 A "
                    "(10/1000 µs); R <= (10.3 - VBR) / 19.399 ohm. 0.151 ohm fits VBR,max.")),
                "breakdown_tempco": Assumption(3e-4, 6e-4, 9e-4, "1/K", (
                    "Typical low-voltage silicon avalanche temperature coefficient near 7 V; D2103 publishes no per-type αT.")),
            }.items()},
        },
    }}


class TVS(_Protection):
    """A unidirectional suppressor of any make, from its breakdown, slope, heating and pulse rating.

    The stress is an index: 1 at the end of a rated pulse of any width. It is neither a junction temperature nor a
    prediction that a part survives.
    """

    STATES: ClassVar[dict[str, str]] = {"stress": ""}
    RELTOL = RELTOL
    DEFAULTS: ClassVar[dict[str, float]] = {"breakdown_voltage": 38.65, "dynamic_resistance": 0.43,
                                           "heating_rise": 10.7, "surge_power": 400.0, "breakdown_tempco": 1e-3}
    LIMITATIONS: ClassVar[list[str]] = [
        "The defaults describe an SMAJ33A. Declare every parameter for another suppressor.",
        ("The stress is an index fitted to the pulse rating curve of the Bourns SMAJ series between 1 µs and 10 ms, and "
         "continued to its continuous rating. A part of another package has a curve of its own, so its index is an "
         "illustration until that curve has been compared."),
        ("Up to 1, a single pulse at 25 °C stays within the published rating. The index is neither a junction temperature "
         "nor a prediction that the part survives. The datasheet rates no repeated pulses."),
        "No junction capacitance, leakage or failure is modelled.",
    ]
    VERSIONS: ClassVar[dict[str, dict]] = {"1": {
        "states": STATES,
        "characterization": {"part": None, "facts": {}, "assumptions": {}},
    }}

    @staticmethod
    def context(part: Element, parts: list[Element], corner: dict) -> dict:
        return {"ambient_c": corner.get("temperature_c", _REFERENCE_C), "starts_cold": corner.get("starts_cold", False)}

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None, *, ambient_c: float = _REFERENCE_C,
             starts_cold: bool = False) -> list[str]:
        cls.validate(part.parameters)
        if fault is not None:
            raise ValueError("unsupported suppressor fault")
        anode, cathode = part.nodes
        p, stress = part.parameters, f"stressz{index}"
        breakdown = p["breakdown_voltage"] * (1 + p["breakdown_tempco"] * (ambient_c - _REFERENCE_C))
        if breakdown <= 0:
            raise ValueError("ambient temperature is outside the suppressor model")
        reverse = f"-v(junctionz{index},{cathode})"
        power = f"max(v(junctionz{index},{cathode})*i(vjunctionz{index}),0)/{p['surge_power']:.17g}"
        # A passive part only ever warms itself. Without both limits a heat state thousands of kelvin below ambient
        # is a second solution: the breakdown voltage turns negative, and the clamp delivers the power that cools it.
        return [
            f"vjunctionz{index} {anode} junctionz{index} 0",
            *_forward_junction(index, cathode),
            (f"bclampz{index} junctionz{index} {cathode} i=-max(0,({reverse}-{breakdown:.17g}"
             f"-{p['heating_rise']:.17g}*max(v({stress}),0))/{p['dynamic_resistance']:.17g})"),
            heat_source(stress, power, f"z{index}", starts_cold=starts_cold),
            *heat_path(stress, _PULSE_RATING, f"z{index}"),
        ]


class SMAJ33A(TVS):
    """Bourns SMAJ33A. Version 1 uses the slope of a 1 ms surge for every pulse and does not heat."""

    LIMITATIONS: ClassVar[list[str]] = [
        ("Clamps at the published 69.3 V for 37.5 A (8/20 µs) and 53.3 V for 7.5 A (10/1000 µs) with the maximum "
         "breakdown voltage of 40.6 V; the default is the middle of its range."),
        ("The stress is an index fitted to the published pulse rating curve between 1 µs and 10 ms, and continued to the "
         "continuous rating. The table's 8/20 µs current of 37.5 A is less strict and reaches 1.36."),
        *TVS.LIMITATIONS[2:],
    ]
    VERSIONS: ClassVar[dict[str, dict]] = {
        "1": {
            "digest": "8a0bd1769ad660a9f8527e2db7d99febde39f466d5dabcc4fa61474e90b7a382",
            "known_fault": ("It takes the clamping slope of a 1 ms surge for every pulse, so a short surge clamps far too "
                            "high, and it never shows that a surge exceeds its rating."),
            "cured_by": "2",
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
                        "Rise of the breakdown voltage at a stress of 1, from the same two clamping voltages.")),
                }.items()},
            },
        },
    }

    @classmethod
    def validate(cls, parameters: dict) -> None:
        released = cls.VERSIONS["1"]["parameters"]
        super().validate({**cls.DEFAULTS, **parameters} if set(parameters) == set(released) else parameters)

    @classmethod
    def emit(cls, part: Element, index: int, fault: str | None, *, ambient_c: float = _REFERENCE_C,
             starts_cold: bool = False) -> list[str]:
        if part.manifest.get("version") != "1":
            return super().emit(part, index, fault, ambient_c=ambient_c, starts_cold=starts_cold)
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
