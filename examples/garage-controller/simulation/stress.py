"""Supplemental exploratory stresses, not physical or manufacturing validation."""

import json
import math
import sys
from copy import deepcopy

from loader import (
    accessory_startup,
    apply_winding_resistance,
    bulk_storage_derating,
    power_bench,
    relay_bench,
    source,
)
from loader import load_design as core_design

from tracecad.garage_characterization import (
    Point,
    Series,
    independent_variants,
    resolve,
)
from tracecad.lab_garage_parts import ASSUMPTIONS
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import buck


def remove_idle_relay_observations(bench: dict) -> None:
    """Keep the full-board deck while limiting transient raw-file size."""
    bench["probes"] = [probe for probe in bench["probes"]
                       if not probe["id"].endswith(("-led", "-contact"))]
    bench["assertions"] = [assertion for assertion in bench["assertions"]
                           if assertion["requirement"] != "relay-idle"]


def load_design() -> dict:
    design = core_design()
    spec = design["simulation_spec"]
    spec["requirements"]["stress-handover"] = (
        "Assumed 3.0 V minimum after startup; checks repeated USB and accessory transitions "
        "with illustrative 0.5 ohm source and cable resistances."
    )
    spec["requirements"]["reset-latency"] += (
        " Stress corners use the supervisor minimum 2.871 V and buck minimum "
        "3.6 V rising / 3.1 V falling UVLO; loads are 6.6 or 33 ohm."
    )
    spec["requirements"]["stress-fuse"] = (
        "Illustrative 2 A peak current observation, not a validated fuse or wire rating."
    )
    spec["requirements"]["stress-usb"] = (
        "Assumed 5 V through 56 kohm CC pull-ups; VBUS divider expected near 3.4 V."
    )
    spec["requirements"]["stress-reverse"] = (
        "Assumed 1 mA reverse current limit; behavioural mux ideally blocks reverse current."
    )
    spec["requirements"]["stress-clamp"] = (
        "Illustrative current-limited 60 V, 1 ms pulse through 100 ohm; clamp current is not surge qualification."
    )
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
    benches = []
    for name, accessory, usb in stresses:
        for load, resistance in (("heavy", 6.6), ("light", 33.0)):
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
            benches.append(bench)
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
    benches.append(usb_only)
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
    benches.append(clamp)
    spec["requirements"]["stress-relay"] = (
        "Assumed GPIO pulse levels 3.0–3.6 V and illustrative 12–30 V panel sources; "
        "panel impedance 1.2–5 kilohm is not measured."
    )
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
    apply_winding_resistance(benches)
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


def sensitivity_design(inputs: list[tuple[Series, dict[str, float]]]) -> dict:
    """Add one-at-a-time input bounds to the existing door stress bench.

    Conditions describe the supplied point, not the entire transient. All runs
    remain exploratory; changing conditions can invalidate a constant parameter.
    """
    design = load_design()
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
        if series.parameter == "efficiency" and series.ref != "U2":
            raise ValueError("efficiency requires U2")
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
    if len(sys.argv) != 1:
        raise SystemExit("stress.py takes no arguments")
    print(json.dumps(load_design(), indent=2))
