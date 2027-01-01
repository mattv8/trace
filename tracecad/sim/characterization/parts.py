"""Datasheet limits in PARTS and model assumptions in PART_ASSUMPTIONS.

A missing limit is None and must make any check that depends on it unknown.
"""

from .records import Assumption, Limit

_AQY = "Panasonic AQY21*S catalog ASCTB136E 202306, https://industry.panasonic.com/ac/cdn/e/control/relay/photomos/catalog/semi_eng_gu1a_aqy21_s.pdf"
_LMR = "TI LMR36510 datasheet SNVSBD7B, https://www.ti.com/lit/ds/symlink/lmr36510.pdf"
_TPS = "TI TPS2116 datasheet SLVSFG1A, https://www.ti.com/lit/ds/symlink/tps2116.pdf"
_SWITCH = "TI SLVSFJ2B §§7.5, 9.3.3, https://www.ti.com/lit/ds/symlink/tps22950.pdf"
_CHARGER = "TI SLUS810N §§8.5, 9.3.4, https://www.ti.com/lit/ds/symlink/bq24074.pdf"
_AP = "Diodes AP2112 datasheet DS39724 Rev. 2-2, https://www.diodes.com/assets/Datasheets/AP2112.pdf"
_ESP = "Espressif ESP32-MINI-1 datasheet v1.8, https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf"
_IDF = "ESP-IDF v5.3 Kconfig.system, https://raw.githubusercontent.com/espressif/esp-idf/release/v5.3/components/esp_system/port/soc/esp32/Kconfig.system"
_SS110 = "Taiwan Semiconductor SS110 SPICE model 2023-05-04, https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/6458/SS110.txt"
_SMAJ = "Bourns SMAJ series REV. 09/20, https://www.bourns.com/docs/Product-Datasheets/SMAJ.pdf"
_CP = "Silicon Labs CP2102N datasheet Rev. 1.5, https://www.silabs.com/documents/public/data-sheets/cp2102n-datasheet.pdf"
_SRP = "Bourns SRP7028A REV. 11/26, https://www.bourns.com/docs/Product-Datasheets/SRP7028A.pdf"
_SUP = "TI TLV803E datasheet SLVSES2J, https://www.ti.com/lit/ds/symlink/tlv803e.pdf"
_SENSE = "TI TPS3808G01 sections 6.5–6.6, https://www.ti.com/lit/ds/symlink/tps3808.pdf"
_TPS3890 = "TI TPS3890 datasheet SLVSD65A, https://www.ti.com/lit/ds/symlink/tps3890.pdf"
_TPS63802 = "TI TPS63802 datasheet SLVSEU9D, https://www.ti.com/lit/ds/symlink/tps63802.pdf"
_SHUNT = "Nexperia PMZ290UNE static characteristics, https://assets.nexperia.com/documents/data-sheet/PMZ290UNE.pdf"
RC_SOURCE = "Yageo RC_L series datasheet V.14, https://yageogroup.com/content/Resource%20Library/Datasheet/PYU-RC_GROUP_51_ROHS_L.pdf"
_FUSE = "Littelfuse 466 series datasheet rev. 06/21/23, https://www.littelfuse.com/assetdocs/fuse-466-datasheet?assetguid=dbe9bcd7-6072-4adf-bf5b-d33e52a6b90f"

PARTS: dict[str, dict[str, Limit]] = {
    "TPS63802DLAR": {
        "input_voltage": Limit(1.3, None, 5.5, "V", f"{_TPS63802} §8.3, above 1.8 V until PG"),
        "output_voltage": Limit(1.8, None, 5.2, "V", f"{_TPS63802} §8.3"),
        "inductance": Limit(0.37e-6, 0.47e-6, 0.57e-6, "H", f"{_TPS63802} §8.3, effective"),
        "reference": Limit(0.495, 0.5, 0.505, "V", f"{_TPS63802} §8.5, PWM"),
        "enable": Limit(1.07, 1.1, 1.13, "V", f"{_TPS63802} §8.5, rising"),
        "enable_delay": Limit(None, 321e-6, None, "s", f"{_TPS63802} §8.5, 3.6 V to 3.3 V at 25 °C"),
        "quiescent": Limit(None, 11e-6, None, "A", f"{_TPS63802} §8.5, idle at 3.6 V, 25 °C"),
        "buck_peak": Limit(None, 3.8, None, "A", f"{_TPS63802} §8.5"),
        "boost_peak": Limit(4, 5, 5.75, "A", f"{_TPS63802} §8.5, VIN ≥ 2.5 V"),
        "pg_rising": Limit(None, 0.95, None, "ratio", f"{_TPS63802} §8.5"),
        "pg_falling": Limit(None, 0.90, None, "ratio", f"{_TPS63802} §8.5"),
    },
    "TPS22950C": {
        "current_at_19k2": Limit(0.034, 0.050, 0.066, "A", _SWITCH),
        "input_voltage": Limit(1.8, None, 5.5, "V", _SWITCH),
    },
    "BQ24074": {
        "usb100": Limit(None, 0.095, None, "A", _CHARGER),
        "usb_input_regulation": Limit(None, 4.5, None, "V", _CHARGER),
        "precharge_transition": Limit(None, 3, None, "V", _CHARGER),
        "fast_charge_factor": Limit(797, 890, 975, "A ohm", _CHARGER),
        "supplement_drop": Limit(None, 0.04, None, "V", _CHARGER),
    },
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
    "TPS389001DSER": {
        "threshold": Limit(1.1385, 1.15, 1.1615, "V", f"{_TPS3890} sections 5 and 7.5, VITN ±1 %"),
        "hysteresis": Limit(0.00325, 0.00575, 0.00825, "ratio", f"{_TPS3890} section 7.5"),
        "supply_voltage": Limit(1.5, None, 5.5, "V", f"{_TPS3890} section 7.3"),
        "power_on_reset": Limit(None, None, 0.8, "V", f"{_TPS3890} section 7.5, 15 µA"),
        "ct_capacitance": Limit(0, None, 22e-6, "F", f"{_TPS3890} section 7.3"),
        "ct_current": Limit(0.9e-6, 1.15e-6, 1.35e-6, "A", f"{_TPS3890} section 7.5"),
        "ct_threshold": Limit(1.17, 1.23, 1.29, "V", f"{_TPS3890} section 7.5"),
        "ct_pulldown": Limit(None, 200, None, "ohm", f"{_TPS3890} sections 7.5 and 8.3.1"),
        "assertion_delay": Limit(None, 18e-6, None, "s", f"{_TPS3890} section 7.6, 3.3 V, CT open, 5 % overdrive"),
        "release_delay": Limit(None, 25e-6, None, "s", f"{_TPS3890} sections 7.6 and 8.3.1, CT open"),
        "startup_delay": Limit(None, 325e-6, None, "s", f"{_TPS3890} section 7.6"),
        "mr_delay": Limit(None, 250e-9, None, "s", f"{_TPS3890} section 7.6"),
        "output_low_resistance": Limit(None, None, 125, "ohm", f"{_TPS3890} section 7.5, 0.25 V at 2 mA, VDD ≥ 2.7 V"),
        "output_leakage": Limit(None, None, 250e-9, "A", f"{_TPS3890} section 7.5, 5.5 V"),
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
        "supply_current": Limit(None, 9.5e-3, 13.7e-3, "A", f"{_CP} table 3.2, typical at 115200 baud and at 3 Mbaud; no maximum"),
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
        "temperature_coefficient": Limit(None, None, 100e-6, "1/K", RC_SOURCE),
    },
    "0466.750NR": {
        "cold_resistance": Limit(None, 0.106, None, "ohm", _FUSE),
        "rated_current": Limit(None, None, 0.75, "A", _FUSE),
        "melting_i2t": Limit(None, 0.0276, None, "A2s", _FUSE),
    },
}

PART_ASSUMPTIONS: dict[str, Assumption] = {
    "tps63802_current_gain": Assumption(0.7, 0.7, 0.7, "ohm", "Assumed bridge current-loop gain for an averaged 0.47 µH stage."),
    "tps63802_feedback_gain": Assumption(240, 240, 240, "A/V", "Finite proportional gain; loaded output has a static error."),
    "tps63802_current_ramp": Assumption(224e-6, 224e-6, 224e-6, "s", "Use TI's typical time to PG at 3.5 A as a ramp scale only."),
    "tps3890_assertion_delay": Assumption(8e-6, 18e-6, 18e-6, "s", (
        "Fixed delay and minimum dip duration; the 5.5 V and 3.3 V typical delays in SLVSD65A section 7.6 "
        "bound the adjustment, not the device timing.")),
    "tps3890_sink_resistance": Assumption(100, 125, 625, "ohm", (
        "Constant resistance from the three VOL test points in SLVSD65A section 7.5; not a transistor curve.")),
    "buck_efficiency": Assumption(0.8, 0.8, 0.8, "ratio", "TI publishes efficiency only as a graph; affects input current only."),
    "buck_current_loop_gain": Assumption(2.0, 2.0, 2.0, "ohm", "Averaged current-mode model constant, not a TI value."),
    "buck_proportional_gain": Assumption(6.9, 6.9, 6.9, "A/V", "Averaged loop crossover near 5 kHz; loop stability is not assessed."),
    "buck_integral_gain": Assumption(21.6e3, 21.6e3, 21.6e3, "A/(V s)", "Averaged loop zero near 500 Hz; loop stability is not assessed."),
    "mux_priority_hysteresis": Assumption(0.004, 0.004, 0.004, "V", "TI confirms PR1 has no hysteresis; 4 mV is the smallest the solver handles reliably."),
    "ldo_current_limit": Assumption(0.6, 0.6, 0.6, "A", "Only the guaranteed output current is tabulated; foldback is not modelled."),
    "tvs_dynamic_resistance": Assumption(1.95, 1.95, 1.95, "ohm", "Derived from the breakdown and 10/1000 us clamp points."),
}
