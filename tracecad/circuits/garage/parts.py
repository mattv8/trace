"""Board assumptions and part rows; shared datasheet limits live in simulation characterization."""

import re

from tracecad.sim.characterization.parts import PART_ASSUMPTIONS, PARTS, RC_SOURCE
from tracecad.sim.characterization.records import Assumption

ASSUMPTIONS: dict[str, Assumption] = {
    "accessory_decay_time": Assumption(0.15, 0.15, 0.15, "s", "Accessory supply decay on power loss is unmeasured; a slow ramp exercises operation in buck dropout, unlike the 1 us edge of the brownout scenario."),
    "accessory_source_resistance": Assumption(1.0, 0.1, 0.02, "ohm", "Accessory supply impedance is unmeasured; the range brackets a weak and a stiff source."),
    "usb_cable_resistance": Assumption(0.25, 0.25, 0.25, "ohm", "Typical cable and connector resistance."),
    "buck_efficiency": PART_ASSUMPTIONS["buck_efficiency"],
    "buck_current_loop_gain": PART_ASSUMPTIONS["buck_current_loop_gain"],
    "buck_proportional_gain": PART_ASSUMPTIONS["buck_proportional_gain"],
    "buck_integral_gain": PART_ASSUMPTIONS["buck_integral_gain"],
    "ceramic_bias_derating": Assumption(0.5, 0.7, 1.0, "ratio", "Effective capacitance under bias is assumed where no part-specific estimate is available."),
    "input_ceramic_bias_derating": Assumption(0.4, 0.6, 1.0, "ratio", "DC-bias curves of the 100 V input capacitors were not obtained."),
    "mux_priority_hysteresis": PART_ASSUMPTIONS["mux_priority_hysteresis"],
    "ldo_current_limit": PART_ASSUMPTIONS["ldo_current_limit"],
    "gpio_output_resistance": Assumption(33.0, 25.0, 16.5, "ohm", "Derived from VOH >= 0.8 VDD at 40 mA; default drive strength is undocumented, so the low corner doubles it."),
    "boot_delay": Assumption(50e-3, 50e-3, 50e-3, "s", "Bootloader and application start time is firmware dependent."),
    "fixture_voltage": Assumption(24.0, 24.0, 24.0, "V", "Test load on each contact; the real wall panel is unmeasured."),
    "fixture_resistance": Assumption(2400.0, 2400.0, 2400.0, "ohm", "Test load on each contact; the real wall panel is unmeasured."),
    "rail_trace_resistance": Assumption(0.095, 0.076, 0.06, "ohm", "3V3 feed from the mux to the module: 46 mm of 0.30 mm track in 35 um copper, plus 25 % in the low corner for temperature and plating tolerance."),
    "reset_latency_limit": Assumption(1e-3, 1e-3, 1e-3, "s", "Longest the MCU may run below 3.0 V while a supply collapses: supervisor propagation plus EN capacitor discharge with margin."),
    "tvs_dynamic_resistance": PART_ASSUMPTIONS["tvs_dynamic_resistance"],
}


# Murata Electrical Characteristics Data, fig. 4, 120 Hz / 0.5 Vrms.
# Approximate the 3.3 V point, then apply the marked ±20% as a sensitivity
# range. These are typical DC-bias curves, not guaranteed transient limits.
_MURATA = "https://pim.murata.com/en-us/pim/details?partNum="
_BULK_220 = Assumption(0.32, 0.40, 0.48, "ratio", _MURATA + "GRM31CR60J227ME11L")
_BULK_100 = Assumption(0.424, 0.53, 0.636, "ratio", _MURATA + "GRM31CR61A107MEA8L")
BULK_STORAGE = {"C16": _BULK_220, "C17": _BULK_100, "C25": _BULK_220, "C28": _BULK_220}
FEEDFORWARD = Assumption(0.9, 1.0, 1.1, "ratio", "C27 ±10%; assume negligible bias loss at 2.3 V.")
ROUTED_FEED = Assumption(0.11325, 0.0906, 0.07248, "ohm",
                         "U3.7–U1.3 DC estimate at 35 µm copper, 25 µm plating; +25% / −20% spread assumed.")


def part_row(ref: str) -> dict:
    parts = {
        "U1": ("MCU reset and RMT replay", "behavioral", "ESP32-MINI-1"),
        "U2": ("Averaged buck regulator", "behavioral", "LMR36510A"),
        "U3": ("Power mux", "behavioral", "TPS2116"),
        "U4": ("Supply current only", "behavioral", "CP2102N"),
        "U5": ("Linear regulator", "behavioral", "AP2112K-3.3"),
        "U6": ("Reset supervisor", "behavioral", "TLV803EA29"),
        "U7": ("Accessory supervisor", "behavioral", "TPS3808G01"),
        "Q3": ("USB-controlled divider shunt", "spice", "PMZ290UNE"),
        "D10": ("Schottky diode", "spice", "SS110"),
        "D11": ("TVS diode", "spice", "SMAJ33A"),
        "F1": ("Fuse resistance", "spice", "0466.750NR"),
        "L1": ("Inductor", "spice", "SRP7028A-220M"),
    }
    absent = {"R20", "R21", "R24", "R25", "R26", "C11", "C12"}
    model, fidelity, part, source = "Not simulated", "unsupported", None, "No model"
    if ref in {"K1", "K2", "K3"}:
        model, fidelity, part = "PhotoMOS LED and contact", "behavioral", "AQY212S"
    elif ref in parts:
        model, fidelity, part = parts[ref]
    elif ref in absent:
        part = None
    elif re.fullmatch(r"R\d+", ref):
        model, fidelity, part = "Resistor", "spice", "RC0402"
    elif re.fullmatch(r"C\d+", ref):
        model, fidelity = "Capacitor at its marked value with assumed DC-bias derating", "spice"
        source = "Marked value; " + ASSUMPTIONS["ceramic_bias_derating"].rationale
        if ref in BULK_STORAGE:
            source = f"Supervised board: typical bias curve at 3.3 V, {BULK_STORAGE[ref].rationale}. Original: assumed."
        elif ref == "C27":
            source = FEEDFORWARD.rationale
    elif ref == "SW1":
        model, fidelity, source = "Ideal reset switch", "behavioral", "Ideal switch"
    if part:
        source = next(iter(PARTS[part].values())).source
    if ref in {"R10", "R11"}:
        source = f"RT-series feedback pair: {PARTS['RT0402']['temperature_coefficient'].source}. Original RC pair: {RC_SOURCE}"
    return {"ref": ref, "model": model, "fidelity": fidelity, "source": source}
