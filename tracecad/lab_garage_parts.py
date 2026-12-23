"""Sourced electrical parameters for the garage controller lab model.

Datasheet limits live in PARTS; values no datasheet gives live in ASSUMPTIONS.
A missing limit is None and must make any check that depends on it unknown.
"""

import re
from typing import NamedTuple


class Limit(NamedTuple):
    min: float | None
    typ: float | None
    max: float | None
    unit: str
    source: str


class Assumption(NamedTuple):
    low: float
    nominal: float
    high: float
    unit: str
    rationale: str


_AQY = "Panasonic AQY21*S catalog ASCTB136E 202306, https://industry.panasonic.com/ac/cdn/e/control/relay/photomos/catalog/semi_eng_gu1a_aqy21_s.pdf"
_LMR = "TI LMR36510 datasheet SNVSBD7B, https://www.ti.com/lit/ds/symlink/lmr36510.pdf"
_TPS = "TI TPS2116 datasheet SLVSFG1A, https://www.ti.com/lit/ds/symlink/tps2116.pdf"
_AP = "Diodes AP2112 datasheet DS39724 Rev. 2-2, https://www.diodes.com/assets/Datasheets/AP2112.pdf"
_ESP = "Espressif ESP32-MINI-1 datasheet v1.8, https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf"
_IDF = "ESP-IDF v5.3 Kconfig.system, https://raw.githubusercontent.com/espressif/esp-idf/release/v5.3/components/esp_system/port/soc/esp32/Kconfig.system"
_SS110 = "Taiwan Semiconductor SS110 SPICE model 2023-05-04, https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/6458/SS110.txt"
_SMAJ = "Bourns SMAJ series REV. 09/20, https://www.bourns.com/docs/Product-Datasheets/SMAJ.pdf"
_CP = "Silicon Labs CP2102N datasheet Rev. 1.5, https://www.silabs.com/documents/public/data-sheets/cp2102n-datasheet.pdf"
_SRP = "Bourns SRP7028A REV. 11/26, https://www.bourns.com/docs/Product-Datasheets/SRP7028A.pdf"
_SUP = "TI TLV803E datasheet SLVSES2J, https://www.ti.com/lit/ds/symlink/tlv803e.pdf"
_SENSE = "TI TPS3808G01 sections 6.5–6.6, https://www.ti.com/lit/ds/symlink/tps3808.pdf"
_SHUNT = "Nexperia PMZ290UNE static characteristics, https://assets.nexperia.com/documents/data-sheet/PMZ290UNE.pdf"
_RC = "Yageo RC_L series datasheet V.14, https://yageogroup.com/content/Resource%20Library/Datasheet/PYU-RC_GROUP_51_ROHS_L.pdf"
_FUSE = "Littelfuse 466 series datasheet rev. 06/21/23, https://www.littelfuse.com/assetdocs/fuse-466-datasheet?assetguid=dbe9bcd7-6072-4adf-bf5b-d33e52a6b90f"

PARTS: dict[str, dict[str, Limit]] = {
    "AQY212S": {
        "led_forward_voltage_5ma": Limit(None, 1.14, None, "V", f"{_AQY} p.2"),
        "led_forward_voltage_50ma": Limit(None, 1.25, 1.5, "V", f"{_AQY} p.2"),
        "led_operate_current": Limit(None, 0.9e-3, 3e-3, "A", f"{_AQY} p.2"),
        "led_turn_off_current": Limit(0.4e-3, 0.85e-3, None, "A", f"{_AQY} p.2"),
        "led_recommended_current": Limit(5e-3, None, 30e-3, "A", f"{_AQY} p.2"),
        "led_absolute_current": Limit(None, None, 50e-3, "A", f"{_AQY} p.1"),
        "on_resistance": Limit(None, 0.83, 2.5, "ohm", f"{_AQY} p.2"),
        "off_leakage": Limit(None, None, 1e-6, "A", f"{_AQY} p.2"),
        "turn_on_time": Limit(None, 0.65e-3, 2e-3, "s", f"{_AQY} p.2"),
        "turn_off_time": Limit(None, 0.08e-3, 0.2e-3, "s", f"{_AQY} p.2"),
        "load_voltage": Limit(None, None, 60.0, "V", f"{_AQY} p.1"),
        "load_current": Limit(None, None, 0.5, "A", f"{_AQY} p.1"),
    },
    "LMR36510A": {
        "input_voltage": Limit(4.2, None, 65.0, "V", f"{_LMR} section 6.3"),
        "uvlo_rising": Limit(3.6, 3.8, 4.0, "V", f"{_LMR} section 6.5"),
        "uvlo_falling": Limit(3.1, 3.3, 3.5, "V", f"{_LMR} section 6.5"),
        "feedback_voltage": Limit(0.985, 1.0, 1.015, "V", f"{_LMR} section 6.5"),
        "output_regulation": Limit(-0.015, 0.0, 0.025, "ratio", f"{_LMR} section 6.8"),
        "soft_start_time": Limit(3e-3, 4.5e-3, 6e-3, "s", f"{_LMR} section 6.6"),
        "current_limit": Limit(1.6, 2.0, 2.4, "A", f"{_LMR} section 6.5"),
        "output_current": Limit(None, None, 1.0, "A", f"{_LMR} section 6.3"),
        "maximum_duty": Limit(None, 0.98, None, "ratio", f"{_LMR} section 6.8"),
        "quiescent_current": Limit(None, 26e-6, 36e-6, "A", f"{_LMR} section 6.5"),
    },
    "PMZ290UNE": {
        "threshold": Limit(0.5, 0.75, 0.95, "V", _SHUNT),
        "on_resistance": Limit(None, 0.420, 0.620, "ohm", f"{_SHUNT}, VGS = 2.5 V"),
    },
    "TPS3808G01": {
        "power_on_reset": Limit(None, None, 0.8, "V", _SENSE),
        "threshold": Limit(0.405 * 0.98, 0.405, 0.405 * 1.02, "V", _SENSE),
        "hysteresis": Limit(None, 0.015, 0.03, "ratio", _SENSE),
        "release_delay": Limit(0.012, 0.020, 0.028, "s", _SENSE),
        "assert_delay": Limit(None, 20e-6, None, "s", _SENSE),
        "supply_voltage": Limit(1.7, None, 6.5, "V", _SENSE),
        "sink_resistance": Limit(None, None, 400, "ohm", f"{_SENSE}, 0.4 V at 1 mA"),
    },
    "TPS2116": {
        "priority_reference": Limit(0.92, 1.0, 1.08, "V", f"{_TPS} section 6.5"),
        "on_resistance": Limit(None, 0.040, 0.059, "ohm", f"{_TPS} section 6.5"),
        "soft_start_time": Limit(None, 1.3e-3, None, "s", f"{_TPS} section 6.6"),
        "switchover_time": Limit(None, 6.2e-6, None, "s", f"{_TPS} section 6.6"),
        "reverse_blocking_threshold": Limit(None, 0.042, 0.070, "V", f"{_TPS} section 6.5"),
        "input_voltage": Limit(1.6, None, 5.5, "V", f"{_TPS} section 6.3"),
        "continuous_current": Limit(None, None, 2.5, "A", f"{_TPS} section 6.1"),
    },
    "AP2112K-3.3": {
        "output_voltage": Limit(3.251, 3.3, 3.350, "V", f"{_AP} p.8"),
        "output_current": Limit(0.6, None, None, "A", f"{_AP} p.8"),
        "dropout_600ma": Limit(None, 0.25, 0.40, "V", f"{_AP} p.8"),
        "input_voltage": Limit(2.5, None, 6.0, "V", f"{_AP} p.3"),
    },
    "ESP32-MINI-1": {
        "supply_voltage": Limit(3.0, 3.3, 3.6, "V", f"{_ESP} tables 13 and 14"),
        "brownout_threshold": Limit(2.38, 2.43, 2.48, "V", f"{_IDF} (default level 0)"),
        "enable_low": Limit(None, None, 0.6, "V", f"{_ESP} table 15"),
        "enable_high_ratio": Limit(0.75, None, None, "ratio of VDD", f"{_ESP} table 15"),
        "enable_low_time": Limit(50e-6, None, None, "s", f"{_ESP} table 9"),
        "supply_stable_before_enable": Limit(50e-6, None, None, "s", f"{_ESP} table 9"),
        "output_high_ratio": Limit(0.8, None, None, "ratio of VDD", f"{_ESP} table 15"),
        "source_current": Limit(None, 40e-3, None, "A", f"{_ESP} table 15"),
    },
    "SS110": {
        "saturation_current": Limit(None, 17.007e-6, None, "A", _SS110),
        "emission_coefficient": Limit(None, 2.0865, None, "", _SS110),
        "series_resistance": Limit(None, 88.792e-3, None, "ohm", _SS110),
        "reverse_voltage": Limit(None, None, 100.0, "V", _SS110),
    },
    "SMAJ33A": {
        "breakdown_voltage": Limit(36.7, None, 40.6, "V", f"{_SMAJ} p.2"),
        "clamp_voltage": Limit(None, None, 53.3, "V", f"{_SMAJ} p.2 (7.5 A, 10/1000 us)"),
    },
    "CP2102N": {
        "supply_current": Limit(None, 9.5e-3, 13.7e-3, "A", f"{_CP} table 3.2"),
    },
    "SRP7028A-220M": {
        "dc_resistance": Limit(None, 0.165, 0.190, "ohm", _SRP),
        "saturation_current": Limit(None, 3.5, None, "A", _SRP),
        "inductance_tolerance": Limit(None, 0.2, None, "ratio", _SRP),
    },
    "TLV803EA29": {
        "threshold": Limit(2.871, 2.93, 2.989, "V", f"{_SUP} section 7.5 (2.93 V +/-2 %)"),
        "hysteresis": Limit(0.009, 0.012, 0.015, "ratio", f"{_SUP} section 7.5"),
        "release_delay": Limit(0.130, 0.200, 0.270, "s", f"{_SUP} section 7.6 (delay variant A)"),
        "power_on_reset_voltage": Limit(None, None, 0.7, "V", f"{_SUP} section 7.5"),
        "output_low_resistance": Limit(None, None, 150.0, "ohm", f"{_SUP} section 7.5 (0.3 V at 2 mA)"),
    },
    "RT0402": {
        "temperature_coefficient": Limit(None, None, 25e-6, "1/K",
            "Yageo RT0402BRD, https://yageogroup.com/component-documentation/download/specsheet/RT0402BRD07100KL"
            " and https://yageogroup.com/component-documentation/download/specsheet/RT0402BRD0742K2L"),
    },
    "RC0402": {
        "temperature_coefficient": Limit(None, None, 100e-6, "1/K", _RC),
    },
    "0466.750NR": {
        "cold_resistance": Limit(None, 0.106, None, "ohm", _FUSE),
        "rated_current": Limit(None, None, 0.75, "A", _FUSE),
        "melting_i2t": Limit(None, 0.0276, None, "A2s", _FUSE),
    },
}

ASSUMPTIONS: dict[str, Assumption] = {
    "accessory_decay_time": Assumption(0.15, 0.15, 0.15, "s", "Accessory supply decay on power loss is unmeasured; a slow ramp exercises operation in buck dropout, unlike the 1 us edge of the brownout scenario."),
    "accessory_source_resistance": Assumption(1.0, 0.1, 0.02, "ohm", "Accessory supply impedance is unmeasured; the range brackets a weak and a stiff source."),
    "usb_cable_resistance": Assumption(0.25, 0.25, 0.25, "ohm", "Typical cable and connector resistance."),
    "buck_efficiency": Assumption(0.8, 0.8, 0.8, "ratio", "TI publishes efficiency only as a graph; affects input current only."),
    "buck_current_loop_gain": Assumption(2.0, 2.0, 2.0, "ohm", "Averaged current-mode model constant, not a TI value."),
    "buck_proportional_gain": Assumption(6.9, 6.9, 6.9, "A/V", "Averaged loop crossover near 5 kHz; loop stability is not assessed."),
    "buck_integral_gain": Assumption(21.6e3, 21.6e3, 21.6e3, "A/(V s)", "Averaged loop zero near 500 Hz; loop stability is not assessed."),
    "ceramic_bias_derating": Assumption(0.5, 0.7, 1.0, "ratio", "Effective capacitance under bias is assumed where no part-specific estimate is available."),
    "input_ceramic_bias_derating": Assumption(0.4, 0.6, 1.0, "ratio", "DC-bias curves of the 100 V input capacitors were not obtained."),
    "mux_priority_hysteresis": Assumption(0.004, 0.004, 0.004, "V", "TI confirms PR1 has no hysteresis; 4 mV is the smallest the solver handles reliably."),
    "ldo_current_limit": Assumption(0.6, 0.6, 0.6, "A", "Only the guaranteed output current is tabulated; foldback is not modelled."),
    "gpio_output_resistance": Assumption(33.0, 25.0, 16.5, "ohm", "Derived from VOH >= 0.8 VDD at 40 mA; default drive strength is undocumented, so the low corner doubles it."),
    "boot_delay": Assumption(50e-3, 50e-3, 50e-3, "s", "Bootloader and application start time is firmware dependent."),
    "fixture_voltage": Assumption(24.0, 24.0, 24.0, "V", "Test load on each contact; the real wall panel is unmeasured."),
    "fixture_resistance": Assumption(2400.0, 2400.0, 2400.0, "ohm", "Test load on each contact; the real wall panel is unmeasured."),
    "rail_trace_resistance": Assumption(0.095, 0.076, 0.06, "ohm", "3V3 feed from the mux to the module: 46 mm of 0.30 mm track in 35 um copper, plus 25 % in the low corner for temperature and plating tolerance."),
    "reset_latency_limit": Assumption(1e-3, 1e-3, 1e-3, "s", "Longest the MCU may run below 3.0 V while a supply collapses: supervisor propagation plus EN capacitor discharge with margin."),
    "tvs_dynamic_resistance": Assumption(1.95, 1.95, 1.95, "ohm", "Derived from the breakdown and 10/1000 us clamp points."),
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
        source = f"RT-series feedback pair: {PARTS['RT0402']['temperature_coefficient'].source}. Original RC pair: {_RC}"
    return {"ref": ref, "model": model, "fidelity": fidelity, "source": source}
