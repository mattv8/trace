"""TI LMR36510A as a parameter set of the shared converter models, with the source of every value.

FACTS are datasheet limits. ASSUMPTIONS are values the datasheet does not state: each is derived
from a published curve or equation, or chosen, and carries a range. None of them was read from
TI's simulation model; docs/buck-model.md compares the two.
"""

from ..characterization.records import Assumption, Limit
from ..connectivity import Element
from . import buck_average, buck_controller, switching
from .buck_controller import Pins, number

_DOC = "TI LMR36510 datasheet SNVSBD7B, https://www.ti.com/lit/ds/symlink/lmr36510.pdf"
_FREQUENCY = Limit(340e3, 400e3, 460e3, "Hz", f"{_DOC} section 6.7, 400-kHz variant")
_SLOPE_FACTOR = 0.625  # M of equation 5: the smallest inductance without subharmonic oscillation is M VOUT / fSW.

FACTS = {
    "switching_frequency": _FREQUENCY,
    "reference": Limit(0.985, 1.0, 1.015, "V", f"{_DOC} section 6.5, VFB"),
    "peak_limit": Limit(1.6, 2.0, 2.4, "A", f"{_DOC} section 6.5, ISC"),
    "valley_limit": Limit(1.0, 1.3, 1.6, "A", f"{_DOC} section 6.5, ILS-LIMIT"),
    "zero_cross": Limit(None, 0.04, None, "A", f"{_DOC} section 6.5, IL-ZC"),
    "high_resistance": Limit(None, 0.245, 0.465, "ohm", f"{_DOC} section 6.5, RDS-ON-HS"),
    "low_resistance": Limit(None, 0.165, 0.310, "ohm", f"{_DOC} section 6.5, RDS-ON-LS"),
    "minimum_on": Limit(None, 92e-9, None, "s", f"{_DOC} section 6.6, tON-MIN"),
    "minimum_off": Limit(None, 80e-9, 102e-9, "s", f"{_DOC} section 6.6, tOFF-MIN"),
    "maximum_on": Limit(None, 7e-6, 12e-6, "s", f"{_DOC} section 6.6, tON-MAX"),
    "dead_time": Limit(None, 2e-9, None, "s", f"{_DOC} section 6.8, tD"),
    "soft_start": Limit(3e-3, 4.5e-3, 6e-3, "s", f"{_DOC} section 6.6, tSS"),
    "uvlo_rising": Limit(3.6, 3.8, 4.0, "V", f"{_DOC} section 6.5, VCC-UVLO; section 7.3.4 equates it with VIN"),
    "uvlo_falling": Limit(3.1, 3.3, 3.5, "V", f"{_DOC} section 6.5, VCC-UVLO; section 7.3.4 equates it with VIN"),
    "enable_rising": Limit(1.157, 1.231, 1.3, "V", f"{_DOC} section 6.5, VEN-VOUT-H"),
    "enable_falling": Limit(None, 1.121, None, "V", f"{_DOC} section 6.5, VEN-VOUT-H less VEN-VOUT-HYS"),
    "quiescent": Limit(None, 26e-6, 36e-6, "A", f"{_DOC} section 6.5, IQ-nonSW"),
    "shutdown": Limit(None, 5.3e-6, None, "A", f"{_DOC} section 6.5, ISD at 24 V"),
    "short_circuit_voltage": Limit(None, 0.4, None, "V", f"{_DOC} section 6.8, VHC"),
    "hiccup_on": Limit(None, 20e-3, None, "s", f"{_DOC} section 7.3.3"),
    "hiccup_off": Limit(None, 94e-3, None, "s", f"{_DOC} section 7.3.3, tHC"),
}
RATINGS = {
    "input_voltage": Limit(4.2, None, 65.0, "V", f"{_DOC} section 6.3"),
    "output_voltage": Limit(1.0, None, 28.0, "V", f"{_DOC} section 6.3"),
    "output_current": Limit(None, None, 1.0, "A", f"{_DOC} section 6.3"),
}
_TRANSIENTS = ("Least-squares fit of the loop to the 0.5 A to 1 A load transients in figures 8-17 and 8-19: "
               "22 A/V from FB to inductor current above a zero at 8.8 kHz.")
ASSUMPTIONS = {
    "slope_compensation": Assumption(
        0.5 * _FREQUENCY.typ / _SLOPE_FACTOR, 0.5 * _FREQUENCY.typ / _SLOPE_FACTOR, _FREQUENCY.typ / _SLOPE_FACTOR, "A/s",
        "Equation 5 bounds the inductance that avoids subharmonic oscillation. Half the falling slope at that "
        "bound is the least ramp that does; the full falling slope is the upper end."),
    "current_gain": Assumption(1.0, 1.0, 1.0, "A/V", "Normalisation: only its product with the amplifier gain is observable."),
    "amplifier_gm": Assumption(20e-6, 22e-6, 34e-6, "A/V", _TRANSIENTS + " The product with 1 megohm is that gain."),
    "compensation_resistance": Assumption(1e6, 1e6, 1e6, "ohm", "Normalisation of the amplifier gain."),
    "compensation_capacitance": Assumption(17.5e-12, 18.1e-12, 30e-12, "F", _TRANSIENTS + " The zero with 1 megohm."),
    "compensation_hf_capacitance": Assumption(
        0.1e-12, 0.2e-12, 0.5e-12, "F", "Unpublished. Places a pole at 0.8 MHz, two octaves above any crossover."),
    "amplifier_resistance": Assumption(
        25e6, 57e6, 68e6, "ohm", "DC gain of 1250 A/V from the slope of load regulation above 0.3 A in figures 8-5 and 8-7."),
    "minimum_peak": Assumption(
        0.28, 0.40, 0.45, "A", "Closed-loop curve in figure 6-2; table 6.5 gives 0.28 A for the open-loop comparator."),
    "light_load_rise": Assumption(
        0.0045, 0.0054, 0.0060, "ratio", "No-load rise in figures 8-5, 8-7 and 8-9 less half of the calculated ripple."),
    "hiccup_delay": Assumption(
        3e-3, 4e-3, 5e-3, "s", "Width of the first current burst in figure 7-5, where a short meets a converter in "
        "regulation; one pixel is 1 ms. The later bursts follow a restart and last hiccup_on."),
    "overlap_time": Assumption(5.1e-9, 7.7e-9, 10.5e-9, "s", "Loss fit to figures 8-4, 8-6 and 8-8 above 0.3 A."),
    "switch_capacitance": Assumption(171e-12, 186e-12, 218e-12, "F", "Loss fit to figures 8-4, 8-6 and 8-8 above 0.3 A."),
    "gate_charge": Assumption(10.5e-9, 11.1e-9, 11.2e-9, "C", "Loss fit to figures 8-4, 8-6 and 8-8 above 0.3 A."),
    "diode_voltage": Assumption(0.6, 0.7, 0.9, "V", "Unpublished body-diode drop; conducts for two dead times only."),
    "forced_pwm": Assumption(0.0, 0.0, 0.0, "", "The A variant has diode emulation (section 4, FPWM: No)."),
}
TYPICAL = ({name: limit.typ for name, limit in FACTS.items()}
           | {name: assumption.nominal for name, assumption in ASSUMPTIONS.items()})
CHARACTERIZATION = {
    "part": "LMR36510A",
    "facts": {name: limit._asdict() for name, limit in (FACTS | RATINGS).items()},
    "assumptions": {name: assumption._asdict() for name, assumption in ASSUMPTIONS.items()},
}
LIMITATIONS = [
    ("LMR36510A values are datasheet typicals. Compensation, slope compensation and loss terms are derived from "
     "published curves, not disclosed by TI; vary them over the ranges in the characterization."),
    ("Between about 1.05 and 1.7 times the output voltage at half load, figure 7-10 shows a lower switching "
     "frequency than this model, which holds 400 kHz until the minimum off-time is reached."),
    "PG, VCC and BOOT are not functional; the bootstrap and internal supply are assumed present.",
]
# Both shared forms open with what kind of model they are and that their defaults describe no product.
AVERAGED_LIMITATIONS = [buck_average.LIMITATIONS[0], *LIMITATIONS, *buck_average.LIMITATIONS[2:]]
SWITCHING_LIMITATIONS = [switching.LIMITATIONS[0], *LIMITATIONS, *switching.LIMITATIONS[2:]]
TERMINALS = ("pgnd", "vin", "en", "pg", "fb", "vcc", "boot", "sw", "gnd")


def functional_pins(part: Element) -> Pins:
    pgnd, vin, enable, _pg, feedback, _vcc, _boot, switch, _pad = part.nodes
    return Pins(vin, pgnd, enable, feedback, switch)


def passive_pins(part: Element, index: int) -> list[str]:
    """Reference the pins without a model, and tie the thermal pad to the power ground it is bonded to."""
    pgnd, _vin, _enable, power_good, _feedback, vcc, boot, switch, pad = part.nodes
    lines = [f"rpgz{index} {power_good} {pgnd} 1g", f"rvccz{index} {vcc} {pgnd} 1g", f"rbootz{index} {boot} {switch} 1g"]
    return lines if pad == pgnd else [*lines, f"rpadz{index} {pad} {pgnd} {number(1e-3)}"]


class SwitchingLMR36510A:
    """Registry entry for the cycle-by-cycle form."""

    TERMINALS = TERMINALS
    CURRENTS = switching.CURRENTS
    FAULTS = ()
    DEFAULTS = switching.DEFAULTS | TYPICAL
    LIMITATIONS = SWITCHING_LIMITATIONS
    VERSIONS = {  # noqa: RUF012 - registry constant
        "1": {
            "digest": "edebb8d5d2a0dfc91bd330f0d4c7bc3c5e478995725a992110fa4e953b2d667c",
            "characterization": CHARACTERIZATION,
            "effects": ["tran"],
        },
    }

    @staticmethod
    def validate(parameters: dict) -> None:
        buck_controller.validate(parameters)

    @staticmethod
    def emit(part: Element, index: int, fault: str | None) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported converter fault")
        buck_controller.validate(part.parameters)
        parameters = SwitchingLMR36510A.DEFAULTS | part.parameters
        return [*switching.switching_lines(index, functional_pins(part), parameters), *passive_pins(part, index)]
