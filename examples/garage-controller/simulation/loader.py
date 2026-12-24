"""Opt-in exploratory simulation of the garage-controller schematic.

The sources stand in for unmodelled MCU, USB bridge and wall-panel behavior.
They are not firmware execution or physical measurements.
"""

import json
from copy import deepcopy

from tracecad.cli import example
from tracecad.lab_garage_parts import BULK_STORAGE, PARTS
from tracecad.sim import models
from tracecad.sim.contracts import SimulationSpec

DEVICE_MODELS = {"K1": "aqy212sx", "K2": "aqy212sx", "K3": "aqy212sx", "F1": "fuse0466",
                 "D10": "ss110", "D11": "smaj33a", "U2": "lmr36510a", "U3": "tps2116",
                 "U5": "ap2112", "U6": "tlv803ea29", "U7": "tps3808g01"}
# Recorded garage runs use version 2 of the buck model. Adopting version 3 changes their waveforms.
RELEASED = {"lmr36510a": "d412cf755438f6ffcadc7e2c03f1558c207eac08426e8911d33ce815ac2d59a0"}
PORTS = {"D1", "J1", "J2", "J3", "SW1", "SW2", "U1", "U4"}
CHANNELS = {"door": ("GPIO25", "DOOR_A", "DOOR_B", "K1"),
            "light": ("GPIO27", "LIGHT_A", "LIGHT_B", "K2"),
            "lock": ("GPIO32", "LOCK_A", "LOCK_B", "K3")}


def bindings(components: list[dict]) -> dict:
    result = {}
    for part in components:
        ref = part["ref"]
        parameters = {}
        if ref in DEVICE_MODELS:
            kind = DEVICE_MODELS[ref]
            pins = models.inspect(kind)["pin_map"]
        elif ref in PORTS:
            kind = "port"
            pins = {f"pad{pad}": pad for pad, net in part["pins"].items() if net}
        elif ref.startswith(("R", "C", "L")):
            kind = {"R": "resistor", "C": "capacitor", "L": "inductor"}[ref[0]]
            pins = {"p": "1", "n": "2"}
        elif ref in {"Q1", "Q2"}:
            kind, pins = "npn", {"b": "1", "e": "2", "c": "3"}
        elif ref == "Q3":
            kind, pins = "nmos", {"d": "3", "g": "1", "s": "2"}
            parameters = {"vto": 0.75, "kp": 1.36}
        else:
            raise ValueError(f"No simulation binding for {ref}")
        result[ref] = {"model": kind, "pin_map": pins, "digest": RELEASED.get(kind) or models.inspect(kind)["digest"]}
        if parameters:
            result[ref]["parameters"] = parameters
    return result


def source(name: str, net: str, value: float, resistance: float) -> dict:
    return {"id": name, "net": net, "kind": "dc", "value": value, "resistance_ohm": resistance}


def ramp(name: str, net: str, points: list[list[float]], resistance: float) -> dict:
    return {"id": name, "net": net, "kind": "pwl", "value": points[0][1],
            "points": points, "resistance_ohm": resistance}


def common_sources() -> list[dict]:
    sources = [source("accessory", "ACC_IN", 20.0, 0.1), source("usb", "USB_5V", 0.0, 0.25),
               source("dtr", "USB_DTR", 3.3, 25.0), source("rts", "USB_RTS", 3.3, 25.0)]
    for name, (gpio, a, b, _relay) in CHANNELS.items():
        sources.extend([source(f"gpio-{name}", gpio, 0.0, 1e9),
                        {**source(f"panel-{name}", a, 24.0, 2400.0), "return_net": b}])
    return sources


def common_loads() -> list[dict]:
    loads = [{"net": channel[2], "resistance_ohm": 1e9} for channel in CHANNELS.values()]
    # These unmodelled bridge and USB nets require DC references, not drive signals.
    loads.extend({"net": net, "resistance_ohm": 1e9} for net in ("USB_DP", "USB_DM", "UART_RX", "UART_TX"))
    loads.append({"net": "3V3", "resistance_ohm": 33.0})
    return loads


def relay_probes() -> list[dict]:
    return [{"id": f"{name}-{current}", "kind": "device_current", "ref": relay, "observable": current}
            for name, (_gpio, _a, _b, relay) in CHANNELS.items() for current in ("led", "contact")]


def pulse(name: str, gpio: str, width: float) -> dict:
    start = 0.01
    end = start + 1e-6 + width
    return ramp(f"gpio-{name}", gpio, [[0.0, 0.0], [start, 0.0], [start + 1e-6, 3.3],
                                       [end, 3.3], [end + 1e-6, 0.0], [end + 0.02, 0.0]], 25.0)


def replace(sources: list[dict], replacement: dict) -> list[dict]:
    return [replacement if item["id"] == replacement["id"] else item for item in sources]


def relay_bench(name: str, mode: str) -> dict:
    sources = common_sources()
    width = 2.2 if name == "lock" else 0.25
    duration = width + 0.04 if mode == "command" else 0.34
    if mode == "command":
        gpio = CHANNELS[name][0]
        sources = replace(sources, pulse(name, gpio, width))
    elif mode == "interrupted":
        sources = replace(sources, ramp("gpio-door", "GPIO25", [
            [0, 0], [0.01, 0], [0.010001, 3.3], [0.11, 3.3],
            [0.110001, 0], [0.16, 0], [0.160001, 3.3], [0.26, 3.3],
            [0.260001, 0], [0.34, 0]], 25.0))
    elif mode == "stuck":
        sources = replace(sources, source("gpio-door", "GPIO25", 3.3, 25.0))
    corners = [{"id": "nominal"}]
    if mode == "command":
        corners += [{"id": "weak-drive", "source_resistance_ohm": {f"gpio-{name}": 33.0},
                     "variations": {f"R{list(CHANNELS).index(name) + 1}": {"tolerance_pct": 1.0}}},
                    {"id": "strong-drive", "source_resistance_ohm": {f"gpio-{name}": 16.5},
                     "variations": {f"R{list(CHANNELS).index(name) + 1}": {"tolerance_pct": -1.0}}}]
    elif mode == "stuck":
        corners += [{"id": fault.replace("_", "-"), "faults": {"K1": fault}}
                    for fault in ("led_open", "contact_open", "contact_short")]
        corners[-1]["sources"] = {"gpio-door": 0.0}
    bench_id = f"{name}-command" if mode == "command" else f"relay-{mode}"
    assertions = []
    if mode == "command":
        assertions = [
            {"id": "led-on", "requirement": "relay-drive", "probe": f"{name}-led",
             "metric": "at", "at": 0.02, "minimum": 0.003},
            {"id": "contact-on", "requirement": "relay-contact", "probe": f"{name}-contact",
             "metric": "at", "at": 0.02, "minimum": 0.001},
            {"id": "contact-release", "requirement": "relay-contact", "probe": f"{name}-contact",
             "metric": "at", "at": duration - 0.005, "maximum": 1e-6},
            {"id": "command-duration", "requirement": "relay-contact", "probe": f"{name}-contact",
             "metric": "longest_above", "threshold": 0.001, "minimum": width - 0.003,
             "maximum": width + 0.003},
        ]
        assertions += [
            {"id": f"{other}-stays-open", "requirement": "relay-idle", "probe": f"{other}-contact",
             "metric": "peak_abs", "maximum": 1e-6}
            for other in CHANNELS if other != name
        ]
    elif mode == "idle":
        assertions = [{"id": f"{channel}-idle", "requirement": "relay-idle",
                       "probe": f"{channel}-contact", "metric": "peak_abs", "maximum": 1e-6}
                      for channel in CHANNELS]
    elif mode == "interrupted":
        assertions = [{"id": "two-pulses", "requirement": "relay-contact", "probe": "door-contact",
                       "metric": "pulse_count", "threshold": 0.001, "minimum": 2, "maximum": 2}]
    elif mode == "stuck":
        assertions = [{"id": "closure-duration", "requirement": "stuck-closure",
                       "probe": "door-contact", "metric": "longest_above", "threshold": 0.001,
                       "maximum": 0.25}]
    return {"id": bench_id, "analysis": "tran", "duration_s": duration, "step_s": 5e-5,
            "sources": sources, "loads": common_loads(), "probes": relay_probes(), "corners": corners,
            "assertions": assertions}


def accessory_startup(voltage: float) -> list[list[float]]:
    """Ramp from a discharged circuit before observing powered transfer or decay."""
    return [[0.0, 0.0], [0.011, voltage]]


def bulk_storage_derating(corner: str) -> dict:
    """Use the same fixed 3.3 V bias points as the Lab transfer model."""
    return {ref: {"derating": getattr(bias, corner)} for ref, bias in BULK_STORAGE.items()}


def power_bench(name: str, accessory: list[list[float]], usb: list[list[float]]) -> dict:
    sources = common_sources()
    if name != "auto-reset":
        for line in ("dtr", "rts"):
            sources = replace(sources, source(line, f"USB_{line.upper()}", 0, 1e9))
    sources = replace(sources, ramp("accessory", "ACC_IN", accessory, 0.1))
    sources = replace(sources, ramp("usb", "USB_5V", usb, 0.25))
    return {
        "id": name, "analysis": "tran", "duration_s": 1.0 if name == "slow-decay" else 0.4, "step_s": 5e-5,
        "sources": sources, "loads": [
            {**load, "resistance_ohm": 6.6} if name == "slow-decay" and load["net"] == "3V3" else load
            for load in common_loads()
        ],
        "probes": [{"id": name, "kind": "voltage", "net": net}
                   for name, net in (("rail", "3V3"), ("en", "EN"), ("boot", "BOOT"),
                                     ("protected", "ACC_PROTECTED"), ("usb", "USB_5V"),
                                     ("buck", "BUCK_3V3"))]
        + [{"id": "fuse", "kind": "device_current", "ref": "F1", "observable": "fuse"}]
        + [probe for probe in relay_probes() if probe["observable"] == "contact"],
        "corners": [{"id": "nominal", "variations": bulk_storage_derating("nominal")},
                    {"id": "derated", "variations": {**bulk_storage_derating("low"),
                                                       "C10": {"derating": 0.4},
                                                       "C24": {"derating": 0.5},
                                                       "R10": {"tolerance_pct": -0.1},
                                                       "R11": {"tolerance_pct": 0.1}}}],
        "assertions": [
            {"id": "supply-maximum", "requirement": "supply", "probe": "rail",
             "metric": "max", "maximum": 3.6},
            {"id": "below-minimum-enabled", "requirement": "reset-latency", "probe": "rail",
             "metric": "below_while_enabled", "threshold": 3.0, "reference": "en",
             "reference_threshold": 0.6, "maximum": 0.001},
            {"id": "fuse-i2t", "requirement": "fuse", "probe": "fuse",
             "metric": "i2t", "maximum": 0.0276},
        ] + [{"id": f"{channel}-idle", "requirement": "relay-idle",
              "probe": f"{channel}-contact", "metric": "peak_abs", "maximum": 1e-6}
             for channel in CHANNELS],
    }


def apply_winding_resistance(benches: list[dict]) -> None:
    resistance = PARTS["SRP7028A-220M"]["dc_resistance"]
    for bench in benches:
        for corner in bench["corners"]:
            variations = corner.setdefault("variations", {})
            variations["L1"] = {"esr_ohm": resistance.max if corner["id"] in {"derated", "low-threshold"} else resistance.typ}


def load_design() -> dict:
    """Return the full example with an opt-in exploratory specification."""
    design = example("garage-controller")
    design["name"] = "garage-simulation-full"
    steady = [*accessory_startup(20.0), [0.4, 20.0]]
    off = [[0.0, 0.0], [0.4, 0.0]]
    usb_on = [[0.0, 0.0], [0.002, 5.0], [0.4, 5.0]]
    benches = [relay_bench(name, "command") for name in CHANNELS]
    benches += [relay_bench("door", mode) for mode in ("idle", "interrupted", "stuck")]
    benches += [
        power_bench("input-reverse", [[0.0, -30.0], [0.4, -30.0]], off),
        power_bench("input-inrush", [[0.0, 0.0], [0.001, 0.0], [0.001001, 20.0], [0.4, 20.0]], off),
        power_bench("startup", [[0.0, 0.0], [0.001, 0.0], [0.011, 20.0], [0.4, 20.0]], off),
        power_bench("usb-handover", [*accessory_startup(20.0), [0.25, 20.0], [0.250001, 0.0], [0.4, 0.0]], usb_on),
        power_bench("brownout", [*accessory_startup(20.0), [0.25, 20.0], [0.250001, 0.0], [0.4, 0.0]], off),
        power_bench("slow-decay", [*accessory_startup(20.0), [0.25, 20.0], [0.85, 0.0], [1.0, 0.0]],
                    [[0.0, 0.0], [1.0, 0.0]]),
        power_bench("auto-reset", steady, usb_on),
    ]
    reset = benches.pop()
    by_name = {bench["id"]: bench for bench in benches}
    by_name["slow-decay"]["corners"][1]["parameters"] = {
        "U2": {"uvlo_falling": PARTS["LMR36510A"]["uvlo_falling"].min,
               "uvlo_rising": PARTS["LMR36510A"]["uvlo_rising"].min},
        "U3": {"on_resistance": PARTS["TPS2116"]["on_resistance"].max},
        "U6": {"threshold": PARTS["TLV803EA29"]["threshold"].min},
    }
    for mode, levels in (("idle", {}), ("both-low", {"dtr": 0.0, "rts": 0.0}),
                         ("boot-select", {"dtr": 0.0}), ("reset-request", {"rts": 0.0})):
        bench = deepcopy(reset)
        bench["id"] = "auto-reset" if mode == "idle" else f"auto-reset-{mode}"
        bench["corners"] = [{"id": "nominal", "sources": levels}]
        for probe, low in (("en", mode == "reset-request"), ("boot", mode == "boot-select")):
            bound = {"maximum": 0.6} if low else {"minimum": 2.475}
            bench["assertions"].append({"id": f"{probe}-level", "requirement": "reset-levels",
                                        "probe": probe, "metric": "last", **bound})
        benches.append(bench)
    by_name["input-reverse"]["assertions"].append(
        {"id": "reverse-protection", "requirement": "reverse", "probe": "protected",
         "metric": "peak_abs", "maximum": 1.0})
    for name in ("startup", "input-inrush"):
        by_name[name]["assertions"].append(
            {"id": "nominal-rail", "requirement": "supply", "probe": "rail", "metric": "last",
             "minimum": 3.0, "maximum": 3.6})
    for name in ("brownout", "slow-decay"):
        by_name[name]["assertions"].extend([
            {"id": "rail-before-cutoff", "requirement": "supply", "probe": "rail", "metric": "at",
             "at": 0.24, "minimum": 3.0, "maximum": 3.6},
            {"id": "rail-off", "requirement": "supply", "probe": "rail", "metric": "last", "maximum": 0.6},
            {"id": "reset-asserted", "requirement": "reset-levels", "probe": "en", "metric": "last", "maximum": 0.6},
        ])
    by_name["usb-handover"]["assertions"].extend([
        {"id": "handover-minimum", "requirement": "supply", "probe": "rail", "metric": "min",
         "start": 0.24, "stop": 0.3, "minimum": 3.0},
        {"id": "handover-before", "requirement": "supply", "probe": "rail", "metric": "at",
         "at": 0.24, "minimum": 3.0, "maximum": 3.6},
        {"id": "handover-after", "requirement": "supply", "probe": "rail", "metric": "last",
         "minimum": 3.0, "maximum": 3.6},
        {"id": "usb-present", "requirement": "supply", "probe": "usb", "metric": "last",
         "minimum": 4.5, "maximum": 5.1},
        {"id": "buck-before", "requirement": "supply", "probe": "buck", "metric": "at",
         "at": 0.24, "minimum": 3.0, "maximum": 3.6},
        {"id": "buck-after", "requirement": "supply", "probe": "buck", "metric": "last",
         "maximum": 1.0},
    ])
    apply_winding_resistance(benches)
    requirements = {
        "relay-drive": "AQY212S maximum specified operate current is 3 mA; GPIO drive is assumed.",
        "relay-contact": "Illustrative 24 V, 2.4 kilohm wall-panel fixture; panel is unmeasured.",
        "relay-idle": "Illustrative 1 microampere off-current threshold; GPIOs are high impedance.",
        "stuck-closure": "Illustrative 250 ms limit to expose sustained closure, not an approved safety requirement.",
        "supply": "ESP32 rail 3.0–3.6 V when powered. Assumed discharge targets: rail ≤0.6 V, buck ≤1 V.",
        "reset-latency": "Assumed maximum 1 ms with rail below 3 V and EN above 0.6 V.",
        "fuse": "Compare simulated I²t with typical 0.0276 A²s melting value; not a fuse trip model.",
        "reverse": "Assumed protection check under a steady -30 V accessory input.",
        "reset-levels": "EN and BOOT levels during cutoff or idealized DTR and RTS drive.",
    }
    spec = {"version": 1, "ground": "GND", "bindings": bindings(design["components"]),
            "requirements": requirements, "testbenches": benches}
    design["simulation_spec"] = SimulationSpec.model_validate(spec).model_dump(exclude_none=True)
    return design


if __name__ == "__main__":
    print(json.dumps(load_design(), indent=2))
