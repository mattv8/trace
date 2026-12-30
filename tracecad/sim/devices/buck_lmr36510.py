"""TI LMR36510A as a parameter set of the shared converter models, with the source of every value.

FACTS are datasheet limits. ASSUMPTIONS are values the datasheet does not state: each is derived
from a published curve or equation, or chosen, and carries a range. TI's simulation model SNVMBX9
Rev. A confirms the slope compensation and equals the upper ends of two ranges of the amplifier.
docs/buck-model.md compares the two models.
"""

from ..characterization.records import Assumption, Limit
from ..connectivity import Element
from . import buck_average, buck_controller, switching
from .buck_controller import Pins, number

_DOC = "TI LMR36510 datasheet SNVSBD7B, https://www.ti.com/lit/ds/symlink/lmr36510.pdf"
_FREQUENCY = Limit(340e3, 400e3, 460e3, "Hz", f"{_DOC} section 6.7, 400-kHz variant")
_SLOPE_FACTOR = 0.625  # M of equation 5: the smallest inductance without subharmonic oscillation is M VOUT / fSW.
_RAMP = 0.5 * _FREQUENCY.typ / _SLOPE_FACTOR  # Half the falling slope at that bound, 0.8 A per clock period.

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
        0.8 * _RAMP, _RAMP, 1.2 * _RAMP, "A/s",
        "Equation 5 gives the least inductance for avoiding subharmonic oscillation. Half the falling slope there is 0.8 A per "
        "clock period, or 0.32 A/us at 400 kHz. TI's simulation model SNVMBX9 Rev. A has 0.79 A per period, whatever its "
        "clock. The same is assumed for a part, so its slope in A/s grows with its clock. TI states no spread; 20 % is assumed, "
        "the relative spread of ISC in section 6.5."),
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
# Options since version 5 of the averaged and version 3 of the switching form. The upper ends are those of TI's simulation model.
RECOVERY = {
    "slope_recovery": Assumption(
        0.0, 0.0, 200.0, "pulses", "The command gets back what the slope compensation took off, averaged over this many earlier pulses. "
        "0, the default, gives nothing back. The datasheet does not say; TI's simulation model SNVMBX9 Rev. A has about 200 pulses, and "
        "the peak in figure 7-6 rises for about as long on one part."),
    "slope_after_period": Assumption(
        0.0, 0.0, 0.225, "ratio", "Share of the slope compensation that goes on when a pulse outlasts the clock period. 0, the default, "
        "ends it there. The datasheet does not say; TI's simulation model SNVMBX9 Rev. A has 0.225."),
}


def _record(assumptions: dict[str, Assumption]) -> dict:
    return {
        "part": "LMR36510A",
        "facts": {name: limit._asdict() for name, limit in (FACTS | RATINGS).items()},
        "assumptions": {name: assumption._asdict() for name, assumption in assumptions.items()},
    }


TYPICAL = ({name: limit.typ for name, limit in FACTS.items()}
           | {name: assumption.nominal for name, assumption in (ASSUMPTIONS | RECOVERY).items()})
CHARACTERIZATION = _record(ASSUMPTIONS | RECOVERY)
_VALUES_NOTE = ("LMR36510A values are datasheet typicals. Compensation and loss terms are derived from published curves, not "
                "disclosed by TI; vary them over the ranges in the characterization. The slope compensation is taken as 0.8 A "
                "per clock period at any clock: if you change the switching frequency, change slope_compensation (A/s) in proportion.")
_FALLING_LIMIT = "During a pulse the peak limit falls by slope_compensation times the on-time, for at most one clock period, "
_WEAKEST_LOAD = ("the lowest limits of section 6.5 and 0.8 A per period at 400 kHz, "
                 "the averaged form holds 3.3 V from 4.5 V within 1 % only up to about 0.92 A of load; equation 1, "
                 "for the low-side limit, gives 1.05 A.")
_FIXED_LIMIT_NOTE = (_FALLING_LIMIT + "and this model never gives that back. TI's simulation model SNVMBX9 Rev. A adds back what the "
                     "ramp took off in about 200 earlier pulses, averaged. Figure 7-6 shows a rise of similar duration on one part, "
                     "so a part may carry more than this model. With " + _WEAKEST_LOAD)
_LIMIT_NOTE = ("During a pulse the peak limit falls by slope_compensation times the on-time. By default that ends after one clock period "
               "and nothing gives it back. TI's simulation model SNVMBX9 Rev. A adds back what the ramp took off within the first clock "
               "period of about 200 earlier pulses, averaged, and its ramp goes on at 22.5 % beyond one period; slope_recovery 200 and "
               "slope_after_period 0.225 do the same here. Figure 7-6 shows a rise of similar duration on one part, so a part may carry "
               "more than the default. By default and with " + _WEAKEST_LOAD)
_AVERAGED_RECOVERY_NOTE = ("With slope_recovery or slope_after_period the averaged form reads the input voltage and the diode drop of its "
                           "pulse formulas through a lag of a tenth of a clock period, which keeps the solver from stopping. Settled values "
                           "are the same. An input that moves within that time reaches the pulses late: when the input fell from 5.25 V "
                           "to 3.7 V for 0.4 us, the lowest output moved by 3 mV. With forced_pwm these options are not qualified in "
                           "dropout or with a reverse current.")
_FREQUENCY_NOTE = ("Between about 1.05 and 1.7 times the output voltage at half load, figure 7-10 shows a lower switching "
                   "frequency than this model, which holds 400 kHz until the minimum off-time is reached.")
_PINS_NOTE = "PG, VCC and BOOT are not functional; the bootstrap and internal supply are assumed present."
LIMITATIONS = [_VALUES_NOTE, _LIMIT_NOTE, _FREQUENCY_NOTE, _PINS_NOTE]


def _form_limitations(shared: list[str], notes: list[str]) -> list[str]:
    """Both shared forms open with what kind of model they are and that their defaults describe no product. These notes replace the second."""
    return [shared[0], *notes, *shared[2:]]


AVERAGED_LIMITATIONS = _form_limitations(buck_average.LIMITATIONS, [*LIMITATIONS[:2], _AVERAGED_RECOVERY_NOTE, *LIMITATIONS[2:]])
SWITCHING_LIMITATIONS = _form_limitations(switching.LIMITATIONS, LIMITATIONS)

# What the earlier releases of both forms were recorded with. By default the current versions write the same circuits.
_WIDE_SLOPE = Assumption(
    _RAMP, _RAMP, 2 * _RAMP, "A/s",
    "Equation 5 bounds the inductance that avoids subharmonic oscillation. Half the falling slope at that "
    "bound is the least ramp that does; the full falling slope is the upper end.")
_WIDE_NOTE = ("LMR36510A values are datasheet typicals. Compensation, slope compensation and loss terms are derived from "
              "published curves, not disclosed by TI; vary them over the ranges in the characterization.")


def _without_recovery(defaults: dict) -> dict:
    return {name: value for name, value in defaults.items() if name not in RECOVERY}


def fixed_limit_release(shared: list[str], defaults: dict) -> dict:
    """The record of a release that could not give the slope compensation back."""
    return {
        "parameters": _without_recovery(defaults),
        "characterization": _record(ASSUMPTIONS),
        "limitations": _form_limitations(shared, [_VALUES_NOTE, _FIXED_LIMIT_NOTE, _FREQUENCY_NOTE, _PINS_NOTE]),
    }


def wide_slope_release(shared: list[str], defaults: dict) -> dict:
    """The record of a release whose range of the slope compensation reached twice TI's value, and the later advice."""
    return {
        "parameters": _without_recovery(defaults),
        "characterization": _record(ASSUMPTIONS | {"slope_compensation": _WIDE_SLOPE}),
        "limitations": _form_limitations(shared, [_WIDE_NOTE, _FREQUENCY_NOTE, _PINS_NOTE]),
        "limitation_correction": {
            "visual_kind": "converter_slope",
            "message": ("Correction to the range of the slope compensation: its upper end is 1.6 A per clock period at 400 kHz, "
                        "twice the 0.80 A that follow from equation 5. TI's simulation model SNVMBX9 Rev. A has 0.79 A. "
                        "TI states no tolerance. " + _FIXED_LIMIT_NOTE),
            "replacements": {_WIDE_NOTE: f"{_VALUES_NOTE} {_FIXED_LIMIT_NOTE}"},
        },
    }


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
            "effects": ["tran"],
            **wide_slope_release(switching.LIMITATIONS, DEFAULTS),
        },
        "2": {
            "digest": "92f865df5e5791e7c6c9661ad08a3ed44c56f4194f6ccb49af53b09150c9a612",
            "effects": ["tran"],
            "named_in_results": True,
            **fixed_limit_release(switching.LIMITATIONS, DEFAULTS),
        },
        "3": {
            "digest": "2c3e375b5d449457213f545d07c1241f161debd67d93e64d71a750cef37b30b1",
            "characterization": CHARACTERIZATION,
            "effects": ["tran"],
            "named_in_results": True,
        },
    }

    @staticmethod
    def validate(parameters: dict) -> None:
        buck_controller.validate(parameters)

    @staticmethod
    def context(part: Element, parts: list[Element], corner: dict) -> dict:
        """The output of the converter where the bench declares its voltage. Any other voltage there says nothing about the past."""
        output = buck_controller.output_node(functional_pins(part).switch, parts, corner)
        return {"output": output if output in corner.get("held_nodes", frozenset()) else None}

    @staticmethod
    def emit(part: Element, index: int, fault: str | None, *, output: str | None = None) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported converter fault")
        buck_controller.validate(part.parameters)
        parameters = SwitchingLMR36510A.DEFAULTS | part.parameters
        return [*switching.switching_lines(index, functional_pins(part), parameters, output), *passive_pins(part, index)]
