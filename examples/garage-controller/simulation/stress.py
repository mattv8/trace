"""Supplemental exploratory stresses, not physical or manufacturing validation."""

import json
import math
from copy import deepcopy

from loader import (
    accessory_startup,
    apply_winding_resistance,
    bulk_storage_derating,
    check_controller,
    check_fuse_heating,
    power_bench,
    relay_bench,
    requested_releases,
    source,
)
from loader import load_design as core_design

from tracecad.circuits.garage.parts import ASSUMPTIONS, BULK_STORAGE, PARTS
from tracecad.sim.characterization.series import (
    Point,
    Series,
    independent_variants,
    resolve,
)
from tracecad.sim.connectivity import resolve_elements
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import buck
from tracecad.sim.loads import ESP32_CHIP

# The lower and the upper end of what Espressif publishes for a dual-core ESP32 with its radio off, at 80 and 240 MHz.
# Neither is a limit for the chip in a brown-out, for which nothing is published.
IDLE_MCU_A = ESP32_CHIP["modem_sleep_80mhz"].minimum_a
BUSY_MCU_A = ESP32_CHIP["modem_sleep_240mhz"].maximum_a
# Two metres of AWG 20 two-wire lead: 0.74 µH/m by Rosa's formula and 67 mohm/m, plus an assumed 0.1 ohm supply.
LEAD_H, LEAD_AND_SUPPLY_OHM = 1.5e-6, 0.23


# What 20 V leave behind fuse and diode 80 us after the last bounce of an insertion, seven time constants of its slowest
# corner. The 7 mA that still flow then take 0.33 V in the diode and 0.02 V in lead, contact and fuse. The margin of 0.65 V
# covers the spread of the diode.
INSERTED_V = 20.0 - 0.35 - 0.65


def remove_idle_relay_observations(bench: dict) -> None:
    """Keep the full-board deck while limiting transient raw-file size."""
    bench["probes"] = [probe for probe in bench["probes"]
                       if not probe["id"].endswith(("-led", "-contact"))]
    bench["assertions"] = [assertion for assertion in bench["assertions"]
                           if assertion["requirement"] != "relay-idle"]


def large_storage() -> dict:
    """Rail capacitors at the upper bias estimate, which keep the rail up longest."""
    return {ref: {"derating": bias.high} for ref, bias in BULK_STORAGE.items()}


def draw_mcu_current(bench: dict) -> None:
    """Replace the resistive rail load by an assumed 20 mA for the MCU and the typical current of the USB bridge.

    The bridge is assumed to draw its current from the rail although no USB cable is connected.
    """
    currents = {"mcu": IDLE_MCU_A, "bridge": PARTS["CP2102N"]["supply_current"].typ}
    bench["loads"] = [load for load in bench["loads"] if load["net"] != "3V3"] + [
        {"id": name, "net": "3V3", "current": {"kind": "dc", "value": amps, "knee_v": 1.8}}
        for name, amps in currents.items()]


def weak_start(releases: dict[str, str]) -> dict:
    """Start from 20 V behind 100 ohm, as in `tvs-disturbance`, but without its surge.

    The inrush of the converter pulls the input of U7 below its threshold for up to 10.6 us at a time. TI states twice how
    long such a dip has to last until U7 notices it: 20 us in table 6.6, which the model takes, and 9.9 us in figure 6-5,
    both at 5 % overdrive. A dip counts less while it is shallower, so neither value resets the board here. Behind
    110 ohm the shorter one does, again and again.
    """
    bench = power_bench("weak-start", [[0, 0], [0.01, 20], [0.11, 20]], [[0, 0], [0.11, 0]])
    bench["duration_s"] = 0.11
    remove_idle_relay_observations(bench)
    bench["probes"] += [{"id": "monitor", "kind": "voltage", "net": "MUX_PR1"}, {"id": "sense", "kind": "voltage", "net": "ACC_SENSE"}]
    bench["corners"] = [{"id": "nominal", "source_resistance_ohm": {"accessory": 100.0}}]
    if releases.get("tps3808g01") != "1":
        bench["corners"].append({**bench["corners"][0], "id": "fast-monitor", "parameters": {"U7": {"assertion_delay": 9.9e-6}}})
    bench["assertions"].append({"id": "rail-up-within-90-ms", "requirement": "stress-start", "probe": "rail",
                                "metric": "at", "at": 0.1, "minimum": 3.0, "maximum": 3.6})
    return bench


def idle_decay() -> dict:
    """The accessory supply fades over 150 ms, as in the built-in Lab, while the rail carries an explicit, assumed load."""
    bench = power_bench("idle-decay", [*accessory_startup(20.0), [0.25, 20.0], [0.4, 0.0], [0.5, 0.0]],
                        [[0.0, 0.0], [0.5, 0.0]])
    remove_idle_relay_observations(bench)
    draw_mcu_current(bench)
    bench["duration_s"] = 0.5
    late_reset = {"parameters": {"U6": {"threshold": PARTS["TLV803EA29"]["threshold"].min}}, "variations": large_storage()}
    bench["corners"] = [
        {"id": "nominal", "variations": bulk_storage_derating("nominal")},
        {"id": "late-reset", **deepcopy(late_reset)},
        {"id": "late-reset-busy", **deepcopy(late_reset), "load_scale": {"mcu": BUSY_MCU_A / IDLE_MCU_A}},
    ]
    # An unpowered board would spend zero time below minimum with EN high.
    bench["assertions"].append({"id": "rail-before-cutoff", "requirement": "supply", "probe": "rail", "metric": "at",
                                "at": 0.24, "minimum": 3.0, "maximum": 3.6})
    check_controller(bench, stays_on=False)
    return bench


def accessory_insertion() -> dict:
    """A live accessory lead is plugged into the unpowered board and bounces twice."""
    bench = power_bench("accessory-insertion", [[0.0, 0.0], [1.0, 0.0]], [[0.0, 0.0], [1.0, 0.0]])
    remove_idle_relay_observations(bench)
    live = {**source("accessory", "ACC_IN", 20.0, LEAD_AND_SUPPLY_OHM), "inductance_h": LEAD_H, "contact": {
        "closed_s": [[1e-5, 3e-5], [6e-5, 8e-5], [1.2e-4, 1.0]], "closed_ohm": 0.02, "open_ohm": 1e9,
        "transition_s": 1e-8}}
    bench["sources"] = [live if item["id"] == "accessory" else item for item in bench["sources"]]
    bench |= {"duration_s": 2e-4, "step_s": 5e-8, "corners": [
        {"id": "nominal"},
        {"id": "stiff-30v", "sources": {"accessory": 30.0}, "source_resistance_ohm": {"accessory": 0.05},
         "source_inductance_h": {"accessory": 0.4e-6}},
        {"id": "weak-supply", "source_resistance_ohm": {"accessory": 2.0}, "source_inductance_h": {"accessory": 5e-6}},
    ]}
    bench["assertions"] = [
        {"id": "insertion-arrived", "requirement": "insertion-condition", "probe": "protected", "metric": "last", "minimum": INSERTED_V},
        {"id": "insertion-i2t", "requirement": "stress-insertion", "probe": "fuse", "metric": "i2t",
         "maximum": 0.38 * PARTS["0466.750NR"]["melting_i2t"].typ},
        {"id": "converter-input", "requirement": "stress-insertion", "probe": "protected", "metric": "max",
         "maximum": PARTS["LMR36510A"]["input_voltage"].max},
    ]
    return bench


def usb_retention() -> dict:
    """USB powers the board; only leakage paths discharge the converter output that the accessory left charged.

    The converter's body diode keeps its input charged from there, one junction below the output.
    """
    stop = 6.0
    bench = power_bench("usb-retention", [[0.0, 0.0], [stop, 0.0]], [[0.0, 0.0], [0.002, 5.0], [stop, 5.0]])
    remove_idle_relay_observations(bench)
    bench |= {"duration_s": stop, "step_s": 1e-3, "initial_v": {"BUCK_3V3": 3.37, "ACC_PROTECTED": 2.81}, "corners": [
        {"id": "nominal", "variations": bulk_storage_derating("nominal")},
        {"id": "large-storage", "variations": large_storage()}]}
    bench["assertions"].append({"id": "buck-discharged", "requirement": "stress-retention", "probe": "buck",
                                "metric": "last", "maximum": 1.0})
    check_controller(bench)
    return bench


def powered_bridge() -> dict:
    """The auto-reset lines idle high, driven by a USB bridge that is itself powered from the 3V3 rail."""
    bench = power_bench("powered-bridge", [*accessory_startup(20.0), [0.4, 20.0]], [[0.0, 0.0], [0.002, 5.0], [0.4, 5.0]])
    remove_idle_relay_observations(bench)
    bench["sources"] = [item for item in bench["sources"] if item["id"] not in {"dtr", "rts"}]
    bench["pads"] = [{"id": line, "net": f"USB_{line.upper()}", "supply_net": "3V3", "return_net": "GND",
                      "high_ohm": 25.0, "low_ohm": 25.0, "edge_s": 1e-6, "states": [{"time_s": 0.0, "level": "1"}]}
                     for line in ("dtr", "rts")]
    bench["corners"] = [{"id": "nominal"}]
    bench["assertions"] += [{"id": f"{probe}-level", "requirement": "reset-levels", "probe": probe, "metric": "last",
                             "minimum": 2.475} for probe in ("en", "boot")]
    check_controller(bench)
    return bench


def _add_stress_requirements(spec: dict) -> None:
    """Name the stress checks, and what each one assumes, beside the core fixture's requirements."""
    spec["assumed_requirements"].extend([
        "stress-handover", "stress-fuse", "stress-reverse", "stress-usb", "stress-clamp", "stress-start", "stress-relay",
    ])
    spec["requirements"]["stress-handover"] = (
        "Assumed 3.0 V minimum after startup; checks repeated USB and accessory transitions "
        "with illustrative 0.5 ohm source and cable resistances."
    )
    spec["requirements"]["reset-latency"] += (
        " Stress corners use the supervisor minimum 2.871 V and buck minimum "
        "3.6 V rising / 3.1 V falling UVLO; loads are 6.6 or 33 ohm. The idle-decay bench draws the 20 to 68 mA "
        "that Espressif publishes for a running ESP32 without radio, and 9.5 mA for the USB bridge."
    )
    spec["requirements"]["stress-fuse"] = (
        "Illustrative 2 A peak current observation, not a validated fuse or wire rating."
    )
    spec["requirements"]["stress-usb"] = (
        "Assumed 5 V through 56 kohm CC pull-ups; VBUS divider expected near 3.4 V."
    )
    spec["requirements"]["stress-reverse"] = (
        "Assumed 1 mA reverse current limit into the unpowered accessory side."
    )
    spec["requirements"]["stress-clamp"] = (
        "Illustrative current-limited 60 V, 1 ms pulse through 100 ohm; clamp current is not surge qualification."
    )
    spec["requirements"]["stress-insertion"] = (
        "For 1000 pulses at least 10 s apart Littelfuse allows 38 % of the fuse's melting I²t each. The bench shows one "
        "insertion that bounces twice. The converter accepts 65 V. "
        "Lead and supply are assumptions: 2 m of AWG 20 on 0.1 ohm, a short lead on a stiff 30 V supply, and 2 ohm."
    )
    spec["requirements"]["insertion-condition"] = (
        "A condition of the case, not a limit of the design: the plugged voltage has arrived behind fuse and diode, less "
        "what they drop and a margin of 0.65 V. Without an insertion the other checks would pass too."
    )
    spec["requirements"]["stress-retention"] = (
        "Documents how long an unloaded BUCK_3V3 keeps its charge: 1 V is reached within 6 s, not within the "
        "150 ms assumed for usb-handover."
    )
    spec["requirements"]["stress-start"] = "3V3 has reached 3.0 V 90 ms after a supply behind 100 ohm is up."
    spec["requirements"]["stress-relay"] = (
        "Assumed GPIO pulse levels 3.0–3.6 V and illustrative 12–30 V panel sources; "
        "panel impedance 1.2–5 kilohm is not measured."
    )


def _supply_stress_bench(name: str, accessory: list[list[float]], usb: list[list[float]], load: str, resistance: float) -> dict:
    """One accessory and USB profile under either the heavy or the light 3V3 load."""
    bench = power_bench(f"{name}-{load}", accessory, usb)
    remove_idle_relay_observations(bench)
    bench["duration_s"] = accessory[-1][0]
    for item in bench["loads"]:
        if item["net"] == "3V3":
            item["resistance_ohm"] = resistance
    bench["corners"] = [{
        "id": "low-threshold",
        "parameters": {"U6": {"threshold": 2.871},
                       "U2": {"uvlo_rising": 3.6, "uvlo_falling": 3.1}},
        "source_resistance_ohm": {"accessory": 0.5, "usb": 0.5},
        "variations": bulk_storage_derating("low" if load == "heavy" else "nominal"),
    }]
    bench["assertions"].append({
        "id": "fuse-peak", "requirement": "stress-fuse", "probe": "fuse",
        "metric": "peak_abs", "maximum": 2.0,
    })
    if name == "usb-transitions":
        bench["assertions"].append({
            "id": "handover-minimum", "requirement": "stress-handover", "probe": "rail",
            "metric": "min", "start": 0.2, "minimum": 3.0,
        })
    else:
        # An unpowered board would spend zero time below minimum with EN high.
        bench["assertions"].append({
            "id": "rail-before-cutoff", "requirement": "supply", "probe": "rail",
            "metric": "at", "at": 0.24, "minimum": 3.0, "maximum": 3.6,
        })
    check_controller(bench, stays_on=False)
    return bench


def _supply_stress_benches() -> list[dict]:
    """The decay and USB transition profiles, each under a heavy and a light load."""
    off = [[0.0, 0.0], [1.0, 0.0]]
    stresses = []
    for voltage in (12, 30):
        accessory = [*accessory_startup(voltage), [0.25, voltage], [0.85, 0.0], [1.0, 0.0]]
        stresses.append((f"decay-{voltage}v", accessory, off))
    stresses.append((
        "usb-transitions",
        [*accessory_startup(20.0), [0.35, 20.0], [0.350001, 0.0], [0.5, 0.0],
         [0.500001, 20.0], [0.8, 20.0]],
        [[0.0, 0.0], [0.22, 0.0], [0.220001, 5.0], [0.3, 5.0],
         [0.300001, 0.0], [0.32, 0.0], [0.320001, 5.0], [0.65, 5.0],
         [0.650001, 0.0], [0.8, 0.0]],
    ))
    return [_supply_stress_bench(name, accessory, usb, load, resistance)
            for name, accessory, usb in stresses
            for load, resistance in (("heavy", 6.6), ("light", 33.0))]


def _usb_only_bench() -> dict:
    """USB alone: the CC pull-ups, the VBUS divider and the reverse limit of the multiplexer."""
    usb_only = power_bench("usb-only", [[0, 0], [0.4, 0]], [[0, 0], [0.002, 5], [0.4, 5]])
    remove_idle_relay_observations(usb_only)
    usb_only["corners"] = [{"id": "nominal"}]
    usb_only["sources"].extend([
        source("cc1-pullup", "USB_CC1", 5.0, 56000.0),
        source("cc2-pullup", "USB_CC2", 5.0, 56000.0),
    ])
    usb_only["probes"].extend([
        {"id": "cc1", "kind": "voltage", "net": "USB_CC1"},
        {"id": "cc2", "kind": "voltage", "net": "USB_CC2"},
        {"id": "vbus-sense", "kind": "voltage", "net": "USB_VBUS_SENSE"},
        {"id": "mux-primary", "kind": "device_current", "ref": "U3", "observable": "primary"},
    ])
    usb_only["assertions"].extend([
        {"id": name, "requirement": "stress-usb", "probe": name, "metric": "last",
         "minimum": low, "maximum": high}
        for name, low, high in (("cc1", 0.35, 0.5), ("cc2", 0.35, 0.5),
                                ("vbus-sense", 3.2, 3.6))
    ])
    usb_only["assertions"].append({
        "id": "mux-primary-reverse", "requirement": "stress-reverse", "probe": "mux-primary",
        "metric": "min", "minimum": -0.001,
    })
    check_controller(usb_only)
    return usb_only


def _tvs_disturbance_bench() -> dict:
    """A 60 V pulse on the accessory input, which the TVS diode clamps."""
    clamp = power_bench(
        "tvs-disturbance",
        [[0, 0], [0.01, 20], [0.25, 20], [0.250001, 60], [0.251001, 60], [0.251002, 20], [0.4, 20]],
        [[0, 0], [0.4, 0]],
    )
    remove_idle_relay_observations(clamp)
    clamp["corners"] = [{"id": "nominal", "source_resistance_ohm": {"accessory": 100.0}}]
    clamp["probes"].append({"id": "tvs", "kind": "device_current", "ref": "D11", "observable": "junction"})
    clamp["assertions"].extend([
        {"id": "tvs-current", "requirement": "stress-clamp", "probe": "tvs",
         "metric": "min", "start": 0.25, "stop": 0.252, "maximum": -0.001},
        {"id": "protected-clamp", "requirement": "stress-clamp", "probe": "protected",
         "metric": "max", "minimum": 36.7, "maximum": 53.3},
        {"id": "fuse-peak", "requirement": "stress-fuse", "probe": "fuse",
         "metric": "peak_abs", "maximum": 2.0},
    ])
    # Through 100 ohm the controller starts later, and the surge has passed by then.
    check_controller(clamp, released_by=0.3)
    return clamp


def _door_stress_benches() -> list[dict]:
    """The door relay under a stress, weak and strong GPIO drive, each with its panel and resistor tolerances."""
    benches = []
    for name, drive, panel, panel_resistance, gpio_resistance, tolerance in (
        ("stress", 3.3, 24.0, 2400.0, 25.0, 0.0),
        ("weak", 3.0, 12.0, 5000.0, 33.0, 1.0),
        ("strong", 3.6, 30.0, 1200.0, 16.5, -1.0),
    ):
        relay = relay_bench("door", "command")
        relay["id"] = f"door-{name}"
        for item in relay["sources"]:
            if item["id"] == "gpio-door":
                item["points"] = [[time, drive if value else 0.0] for time, value in item["points"]]
                item["resistance_ohm"] = gpio_resistance
            if item["id"] == "panel-door":
                item["value"] = panel
                item["resistance_ohm"] = panel_resistance
        relay["corners"] = [{"id": "nominal", "variations": {"R1": {"tolerance_pct": tolerance}}}]
        relay["assertions"][0]["requirement"] = "stress-relay"
        benches.append(relay)
    return benches


def _stress_benches(releases: dict[str, str]) -> list[dict]:
    """Every stress testbench, in the order the report lists them."""
    benches = _supply_stress_benches()
    benches.append(_usb_only_bench())
    benches.append(_tvs_disturbance_bench())
    benches += _door_stress_benches()
    benches += [weak_start(releases), idle_decay(), accessory_insertion(), usb_retention(), powered_bridge()]
    return benches


def load_design(releases: dict[str, str] | None = None) -> dict:
    """The stress fixture; `releases` selects released device models as in the core fixture."""
    releases = releases or {}
    design = core_design(releases)
    spec = design["simulation_spec"]
    _add_stress_requirements(spec)
    benches = _stress_benches(releases)
    apply_winding_resistance(benches)
    if releases.get("fuse0466") != "1":
        check_fuse_heating(benches, spec["requirements"])
    spec["testbenches"] = benches
    design["name"] = "garage-simulation-stress"
    design["simulation_spec"] = SimulationSpec.model_validate(spec).model_dump(exclude_none=True)
    return design


def example_inputs() -> list[tuple[Series, dict[str, float]]]:
    """Illustrative single-point estimates, not component measurements or curves."""
    cap = ASSUMPTIONS["ceramic_bias_derating"]
    gpio = ASSUMPTIONS["gpio_output_resistance"]
    return [
        (Series("capacitance_ratio", "C24", "CL10B105KO8NNNC", "ratio", "estimate",
                cap.rationale, "bias_v", {"temperature_c": 25.0},
                (Point(3.3, cap.nominal, cap.nominal - cap.low),)),
         {"bias_v": 3.3, "temperature_c": 25.0}),
        (Series("gpio_r", "U1", "ESP32-MINI-1-N4", "ohm", "estimate",
                gpio.rationale, "supply_v", {"current_a": 0.04, "temperature_c": 25.0,
                                             "drive_strength": 0.0},
                (Point(3.3, gpio.nominal, gpio.low - gpio.nominal),), quantity="source_resistance"),
         {"supply_v": 3.3, "current_a": 0.04, "temperature_c": 25.0, "drive_strength": 0.0}),
    ]


def takes_efficiency(design: dict) -> bool:
    """Whether the bound converter model imposes an efficiency instead of computing its losses."""
    converter = next(part for part in resolve_elements(design, {}) if part.ref == "U2")
    return "efficiency" in converter.parameters


def sensitivity_design(inputs: list[tuple[Series, dict[str, float]]], releases: dict[str, str] | None = None) -> dict:
    """Add one-at-a-time input bounds to the existing door stress bench.

    Conditions describe the supplied point, not the entire transient. All runs
    remain exploratory; changing conditions can invalidate a constant parameter.
    """
    design = load_design(releases)
    bench = next(b for b in design["simulation_spec"]["testbenches"] if b["id"] == "door-stress")
    sources = {source["id"]: source for source in bench["sources"]}
    accessory = sources["accessory"]["value"]
    gpio_supply = max(value for _, value in sources["gpio-door"]["points"])
    resistance = next(load["resistance_ohm"] for load in bench["loads"] if load["net"] == "3V3")
    cap_bias = {
        "C10": accessory, "C18": accessory, "C20": sources["usb"]["value"], "C14": 0.0, "C21": 0.0,
        **dict.fromkeys(("C16", "C17", "C15", "C25", "C26", "C22", "C23",
                         "C24"), 3.3),
    }
    resolved = {}
    for series, conditions in inputs:
        if series.parameter not in {"capacitance_ratio", "efficiency", "gpio_r"}:
            raise ValueError(f"unsupported sensitivity parameter: {series.parameter}")
        if series.parameter == "efficiency":
            if series.ref != "U2":
                raise ValueError("efficiency requires U2")
            if not takes_efficiency(design):
                raise ValueError("the bound converter model computes its efficiency; "
                                 "select release 2 of lmr36510a to impose one")
        if series.parameter == "gpio_r" and series.ref != "U1":
            raise ValueError("GPIO resistance requires U1")
        if series.parameter == "capacitance_ratio" and (
            design["simulation_spec"]["bindings"].get(series.ref, {}).get("model") != "capacitor"
        ):
            raise ValueError("capacitor has no capacitor model binding")
        expected = {"temperature_c": 25.0}
        if series.parameter == "capacitance_ratio":
            if series.ref not in cap_bias:
                raise ValueError("unsupported capacitor operating condition")
            expected["bias_v"] = cap_bias[series.ref]
        elif series.parameter == "efficiency":
            if accessory <= 0:
                raise ValueError("efficiency requires a powered input condition")
            expected.update(input_v=accessory, output_v=3.3, load_a=3.3 / resistance)
        else:
            expected["supply_v"] = gpio_supply
        if any(not isinstance(conditions.get(key), (int, float)) or
               not math.isclose(conditions[key], value, rel_tol=1e-9, abs_tol=1e-12)
               for key, value in expected.items()):
            raise ValueError(f"{series.ref} operating condition does not match the stress bench")
        item = resolve(series, design, conditions)
        key = series.ref if series.parameter == "capacitance_ratio" else f"{series.ref}-{series.parameter}"
        if key in resolved:
            raise ValueError("duplicate sensitivity parameter")
        resolved[key] = item
    if not resolved:
        raise ValueError("at least one sensitivity input required")
    nominal = {key: item.value for key, item in resolved.items()}
    variants = [("sensitivity-nominal", nominal), *independent_variants(resolved, nominal)]
    base = bench["corners"][0]
    for name, values in variants:
        corner = deepcopy(base)
        corner["id"] = name
        corner["temperature_c"] = 25.0
        for key, value in values.items():
            item = resolved[key]
            if item.parameter == "capacitance_ratio":
                corner.setdefault("variations", {})[item.ref] = {"derating": value}
            elif item.parameter == "efficiency":
                buck.validate({"efficiency": value})
                corner.setdefault("parameters", {}).setdefault("U2", {})["efficiency"] = value
            else:
                corner.setdefault("source_resistance_ohm", {})["gpio-door"] = value
        bench["corners"].append(corner)
    design.setdefault("notes", []).append(
        "Sensitivity estimates are constant over the transient, not qualification or measurements; "
        "operating conditions may change. GPIO current and drive strength are supplied declarations, "
        "not controlled by this bench. Inputs: " + "; ".join(
            f"{key}: {item.value:g} ± {item.uncertainty:g} {item.unit}, "
            f"{item.provenance}, {item.source}, conditions={item.conditions}"
            for key, item in resolved.items()
        )
    )
    design["simulation_spec"] = SimulationSpec.model_validate(
        design["simulation_spec"]
    ).model_dump(exclude_none=True)
    return design


if __name__ == "__main__":
    print(json.dumps(load_design(requested_releases("Print the garage stress fixture.")), indent=2))
