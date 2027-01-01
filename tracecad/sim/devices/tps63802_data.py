"""Sourced TPS63802 data and assumptions for the averaged model."""

import math

from ..characterization.records import Assumption, Limit

_DOC = "TI TPS63802 datasheet SLVSEU9D, https://www.ti.com/lit/ds/symlink/tps63802.pdf"

FACTS: dict[str, Limit] = {
    "reference": Limit(0.495, 0.500, 0.505, "V", f"{_DOC} §8.5, VFB in PWM"),
    "uvlo_rising": Limit(1.6, 1.7, 1.79, "V", f"{_DOC} §8.5, VUVLO rising"),
    "uvlo_falling": Limit(1.2, 1.25, 1.29, "V", f"{_DOC} §8.5, VUVLO falling"),
    "enable_rising": Limit(1.07, 1.10, 1.13, "V", f"{_DOC} §8.5, VEN rising"),
    "enable_falling": Limit(0.97, 1.00, 1.03, "V", f"{_DOC} §8.5, VEN falling"),
    "mode_high_min": Limit(1.2, None, None, "V", f"{_DOC} §8.5, MODE minimum high-level input voltage"),
    "mode_low_max": Limit(None, None, 0.4, "V", f"{_DOC} §8.5, MODE maximum low-level input voltage"),
    "enable_delay": Limit(None, 321e-6, None, "s", f"{_DOC} §8.5, 3.6 V to 3.3 V at 25 °C"),
    "soft_start": Limit(None, 224e-6, None, "s", f"{_DOC} §8.5, first switching to PG at 3.5 A (used as ramp scale)"),
    "buck_high_resistance": Limit(None, 0.047, None, "ohm", f"{_DOC} §8.5, Q1 buck high-side RDS(on)"),
    "buck_low_resistance": Limit(None, 0.030, None, "ohm", f"{_DOC} §8.5, Q2 buck low-side RDS(on)"),
    "boost_high_resistance": Limit(None, 0.043, None, "ohm", f"{_DOC} §8.5, Q3 boost high-side RDS(on)"),
    "boost_low_resistance": Limit(None, 0.018, None, "ohm", f"{_DOC} §8.5, Q4 boost low-side RDS(on)"),
    "quiescent": Limit(None, 11e-6, None, "A", f"{_DOC} §8.5, idle at 3.6 V, 25 °C"),
    "shutdown": Limit(None, 45e-9, 600e-9, "A", f"{_DOC} §8.5, EN low at 3.6 V"),
    "buck_peak": Limit(None, 3.8, None, "A", f"{_DOC} §8.5, buck peak current limit"),
    "boost_peak": Limit(4.0, 5.0, 5.75, "A", f"{_DOC} §8.5, boost peak current limit, VIN >= 2.5 V"),
    "reverse_limit": Limit(None, 0.9, None, "A", f"{_DOC} §8.5, reverse peak magnitude at 5 V to 3.3 V"),
    "pg_rising": Limit(None, 0.95, None, "ratio", f"{_DOC} §8.5, PG rising threshold ratio"),
    "pg_falling": Limit(None, 0.90, None, "ratio", f"{_DOC} §8.5, PG falling threshold ratio"),
    "pg_low_voltage": Limit(None, None, 0.4, "V", f"{_DOC} §8.5, VOL at 1 mA"),
}

RATINGS: dict[str, Limit] = {
    "input_voltage": Limit(1.3, None, 5.5, "V", f"{_DOC} §8.3, above 1.8 V until PG"),
    "output_voltage": Limit(1.8, None, 5.2, "V", f"{_DOC} §8.3"),
    "inductance": Limit(0.37e-6, 0.47e-6, 0.57e-6, "H", f"{_DOC} §8.3, effective inductance"),
}

ASSUMPTIONS: dict[str, Assumption] = {
    "mode_rising": Assumption(0.8, 1.2, 1.2, "V", "Assumed upper transition endpoint for linear MODE interpolation, anchored to SLVSEU9D §8.5 VIH min."),
    "mode_falling": Assumption(0.4, 0.4, 0.8, "V", "Assumed lower transition endpoint for linear MODE interpolation, anchored to SLVSEU9D §8.5 VIL max."),
    "fpwm_quiescent": Assumption(0.002, 0.008, 0.020, "A", "Assumed forced-PWM switching bias loss current at light load; omitted in PFM."),
    "pg_resistance": Assumption(50.0, 100.0, 400.0, "ohm", "Open-drain PG pull-down resistance bounded by VOL <= 0.4 V at 1 mA."),
    "amplifier_gm": Assumption(1.5e-3, 2.5e-3, 4.0e-3, "A/V", "Assumed internal error-amplifier transconductance into compensation node (1 V = 1 A command)."),
    "amplifier_resistance": Assumption(5e6, 10e6, 20e6, "ohm", "Assumed error-amplifier DC output resistance giving high DC loop gain and sub-mV load regulation."),
    "compensation_resistance": Assumption(12e3, 20e3, 35e3, "ohm", "Assumed Type-II compensation zero resistor for >= 45 deg phase margin with 0.47 uH / 22 uF."),
    "compensation_capacitance": Assumption(0.5e-9, 1.0e-9, 2.0e-9, "F", "Assumed Type-II compensation integrating capacitor."),
    "compensation_hf_capacitance": Assumption(5e-12, 10e-12, 25e-12, "F", "Assumed high-frequency pole capacitor above loop crossover."),
    "current_gain": Assumption(0.5, 0.7, 1.2, "ohm", "Assumed inner averaged current-loop transresistance."),
    "crossover_band_v": Assumption(0.10, 0.20, 0.35, "V", "Assumed buck-to-boost duty crossover transition width around VIN = VOUT."),
}

DEFAULTS: dict[str, float] = {
    **{name: limit.typ for name, limit in FACTS.items() if limit.typ is not None},
    **{name: assumption.nominal for name, assumption in ASSUMPTIONS.items()},
}

BOUNDS: dict[str, tuple[float, float]] = {
    "reference": (0.45, 0.55),
    "uvlo_rising": (1.3, 2.2),
    "uvlo_falling": (1.0, 2.0),
    "enable_rising": (0.6, 2.0),
    "enable_falling": (0.4, 1.8),
    "mode_rising": (0.5, 2.5),
    "mode_falling": (0.1, 2.0),
    "enable_delay": (1e-6, 1e-2),
    "soft_start": (1e-5, 1e-1),
    "quiescent": (1e-7, 1e-2),
    "shutdown": (1e-10, 1e-3),
    "fpwm_quiescent": (0.0, 0.1),
    "buck_peak": (1.0, 8.0),
    "boost_peak": (1.0, 8.0),
    "reverse_limit": (0.1, 3.0),
    "pg_rising": (0.80, 0.99),
    "pg_falling": (0.70, 0.98),
    "pg_resistance": (10.0, 5000.0),
    "buck_high_resistance": (1e-3, 1.0),
    "buck_low_resistance": (1e-3, 1.0),
    "boost_high_resistance": (1e-3, 1.0),
    "boost_low_resistance": (1e-3, 1.0),
    "amplifier_gm": (1e-4, 2e-2),
    "amplifier_resistance": (1e5, 1e8),
    "compensation_resistance": (1e3, 2e5),
    "compensation_capacitance": (1e-11, 1e-6),
    "compensation_hf_capacitance": (1e-13, 1e-8),
    "current_gain": (0.2, 5.0),
    "crossover_band_v": (0.02, 1.0),
}

ORDERED: tuple[tuple[str, str], ...] = (
    ("uvlo_falling", "uvlo_rising"),
    ("enable_falling", "enable_rising"),
    ("mode_falling", "mode_rising"),
    ("pg_falling", "pg_rising"),
)


def validate_v2(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in BOUNDS or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid TPS63802 parameter: {name}")
        low, high = BOUNDS[name]
        if not low <= value <= high or not math.isfinite(value):
            raise ValueError(f"invalid TPS63802 parameter: {name} must be finite and between {low:g} and {high:g}")
    combined = DEFAULTS | parameters
    for lower, upper in ORDERED:
        if combined[lower] >= combined[upper]:
            raise ValueError(f"{lower} must be below {upper}")


CHARACTERIZATION: dict = {
    "part": "TPS63802DLAR",
    "facts": {name: limit._asdict() for name, limit in (FACTS | RATINGS).items()},
    "assumptions": {name: assumption._asdict() for name, assumption in ASSUMPTIONS.items()},
}

V2_LIMITATIONS: list[str] = [
    ("Averaged four-switch TPS63802DLAR behavioral model (TI SLVSEU9D) supporting op, tran, and ac; datasheet limits "
     "and behavioral assumptions are exposed in characterization and adjustable via parameters and corners."),
    ("Averages over switching cycles: no pulse-by-pulse ripple, PFM burst pattern, PFM switching losses (light-load "
     "efficiency is optimistic), switch-node ringing, EMI, thermal shutdown, overvoltage protection, PG 14 µs delay, "
     "FB bias current (100 nA max), or physical bench correlation. Use the separate analytical cycle calculation "
     "for ripple and peak inductor estimates, and keep max_step_s <= 0.2 µs for sharp load or enable transitions."),
    ("Current limiting applies datasheet peak ceilings to average inductor current with proportional droop and omits "
     "VIN < 2.5 V foldback; AC loop margins reflect the assumed continuous-conduction Type-II network, not PFM burst "
     "stability or a TI-disclosed loop. UVLO hysteresis follows SLVSEU9D §8.5 (1.7 V typ rising, 1.25 V typ falling); "
     "TI §8.3 requires VIN > 1.8 V until PG for guaranteed startup."),
    ("Without initial_v, an enabled converter starts settled; declare initial_v (or step EN from low) to simulate cold "
     "startup through enable_delay and soft_start. MODE high permits limited reverse current after startup; MODE low "
     "freewheels residual reverse current through the bridge resistance. Positive input current enters VIN; positive "
     "output current leaves VOUT. Verify the DLA0010A land pattern independently; model characterization and approval "
     "are separate from surrounding board qualification."),
]
