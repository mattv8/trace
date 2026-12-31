"""Opt-in exploratory simulation of the garage-controller schematic.

The sources stand in for unmodelled MCU, USB bridge and wall-panel behavior.
They are not firmware execution or physical measurements.
"""

import argparse
import json
from copy import deepcopy

from tracecad.circuits.garage.parts import BULK_STORAGE, PARTS
from tracecad.cli import example
from tracecad.sim import models
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import versions

DEVICE_MODELS = {"K1": "aqy212sx", "K2": "aqy212sx", "K3": "aqy212sx", "F1": "fuse0466",
                 "D10": "ss110", "D11": "smaj33a", "U2": "lmr36510a", "U3": "tps2116",
                 "U5": "ap2112", "U6": "tlv803ea29", "U7": "tps3808g01"}
# The released models behind the results recorded before the current ones. Pass all of them to load_design to
# repeat such a run, or one of them to see what a single device changed.
EARLIER_MODELS = {"lmr36510a": "2", "tps2116": "2", "fuse0466": "1", "smaj33a": "1",
                  "aqy212sx": "1", "tlv803ea29": "1", "tps3808g01": "1"}
# Where the element settles at 25 °C and 75 % of the rated current, Littelfuse's limit for continuous loading. Its
# limit for 100 000 pulses at least 10 s apart, 22 % of the melting I²t, is 17 % of the melting rise.
FUSE_MELTING_LIMIT = 0.14
PORTS = {"D1", "J1", "J2", "J3", "SW1", "SW2", "U1", "U4"}
CHANNELS = {"door": ("GPIO25", "DOOR_A", "DOOR_B", "K1"),
            "light": ("GPIO27", "LIGHT_A", "LIGHT_B", "K2"),
            "lock": ("GPIO32", "LOCK_A", "LOCK_B", "K3")}
# Relay benches: a command holds its channel for the pulse, which the lock channel stretches to 2.2 s.
STEP_S = 5e-5
RELAY_PULSE_S = 0.25
LOCK_PULSE_S = 2.2
RELAY_TAIL_S = 0.04
OBSERVATION_S = 0.34
PULSE_SAMPLE_S = 0.02
PULSE_TOLERANCE_S = 0.003
END_MARGIN_S = 0.005
LED_ON_A = 0.003
CONTACT_CURRENT_A = 0.001
IDLE_CURRENT_A = 1e-6
STUCK_LIMIT_S = 0.25
GPIO_DRIVE_V = 3.3
GPIO_DRIVE_OHM = 25.0
WEAK_DRIVE_OHM = 33.0
STRONG_DRIVE_OHM = 16.5
# Power benches: the accessory and USB supplies, the cutoff event and the rail levels they are judged by.
ACCESSORY_V = 20.0
USB_V = 5.0
RUN_S = 0.4
EVENT_S = 0.25
RAIL_CHECK_S = 0.24
RAIL_MIN_V = 3.0
RAIL_MAX_V = 3.6
LOW_LEVEL_V = 0.6
HIGH_LEVEL_V = 2.475


# The input is up at 10 ms, U7 releases at 27 ms and U6 200 ms later, then EN charges. Every case starts its own event at 0.25 s.
RELEASED_BY_S = 0.249


def check_controller(bench: dict, *, released_by: float = RELEASED_BY_S, stays_on: bool = True) -> None:
    """The controller starts before the case does anything else, and keeps its supply unless the case takes it away."""
    supplied = {"id": "controller-supplied", "requirement": "supply", "probe": "rail", "metric": "at", "at": released_by, "minimum": 3.0, "maximum": 3.6}
    released = {"id": "controller-released", "requirement": "reset-levels", "probe": "en", "metric": "at", "at": released_by, "minimum": 2.475}
    holds = {"id": "supply-holds", "requirement": "supply", "probe": "rail", "metric": "min", "minimum": 3.0, "start": max(released_by, 0.25)}
    bench["assertions"] += [supplied, released, *([holds] if stays_on else [])]


def model_digest(kind: str, releases: dict[str, str]) -> str:
    """The digest of the named release, or of the current model."""
    if kind not in releases:
        return models.inspect(kind)["digest"]
    known, release = versions(kind), releases[kind]
    if release not in known:
        raise ValueError(f"{kind} has no release {release}; choose one of {', '.join(known)}")
    current = list(known)[-1]
    return models.inspect(kind)["digest"] if release == current else known[release]["digest"]


def check_releases(releases: dict[str, str]) -> None:
    """Refuse a release that would bind nothing, because its results would pass for those of the named model."""
    for kind in releases:
        if kind not in DEVICE_MODELS.values():
            raise ValueError(f"the fixture has no {kind}; choose from {', '.join(sorted(set(DEVICE_MODELS.values())))}")
        model_digest(kind, releases)


def bindings(components: list[dict], releases: dict[str, str] | None = None) -> dict:
    releases = releases or {}
    check_releases(releases)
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
        result[ref] = {"model": kind, "pin_map": pins, "digest": model_digest(kind, releases)}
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


def _relay_sources(name: str, mode: str, width: float) -> list[dict]:
    sources = common_sources()
    if mode == "command":
        return replace(sources, pulse(name, CHANNELS[name][0], width))
    if mode == "interrupted":
        return replace(sources, ramp("gpio-door", "GPIO25", [
            [0, 0], [0.01, 0], [0.010001, 3.3], [0.11, 3.3],
            [0.110001, 0], [0.16, 0], [0.160001, 3.3], [0.26, 3.3],
            [0.260001, 0], [0.34, 0]], GPIO_DRIVE_OHM))
    if mode == "stuck":
        return replace(sources, source("gpio-door", "GPIO25", GPIO_DRIVE_V, GPIO_DRIVE_OHM))
    return sources


def _relay_corners(name: str, mode: str) -> list[dict]:
    corners = [{"id": "nominal"}]
    if mode == "command":
        index = list(CHANNELS).index(name) + 1
        corners += [{"id": "weak-drive", "source_resistance_ohm": {f"gpio-{name}": WEAK_DRIVE_OHM},
                     "variations": {f"R{index}": {"tolerance_pct": 1.0}}},
                    {"id": "strong-drive", "source_resistance_ohm": {f"gpio-{name}": STRONG_DRIVE_OHM},
                     "variations": {f"R{index}": {"tolerance_pct": -1.0}}}]
    elif mode == "stuck":
        corners += [{"id": fault.replace("_", "-"), "faults": {"K1": fault}}
                    for fault in ("led_open", "contact_open", "contact_short")]
        corners[-1]["sources"] = {"gpio-door": 0.0}
    return corners


def _relay_assertions(name: str, mode: str, width: float, duration: float) -> list[dict]:
    assertions = []
    if mode == "command":
        assertions = [
            {"id": "led-on", "requirement": "relay-drive", "probe": f"{name}-led",
             "metric": "at", "at": PULSE_SAMPLE_S, "minimum": LED_ON_A},
            {"id": "contact-on", "requirement": "relay-contact", "probe": f"{name}-contact",
             "metric": "at", "at": PULSE_SAMPLE_S, "minimum": CONTACT_CURRENT_A},
            {"id": "contact-release", "requirement": "relay-contact", "probe": f"{name}-contact",
             "metric": "at", "at": duration - END_MARGIN_S, "maximum": IDLE_CURRENT_A},
            {"id": "command-duration", "requirement": "relay-contact", "probe": f"{name}-contact",
             "metric": "longest_above", "threshold": CONTACT_CURRENT_A,
             "minimum": width - PULSE_TOLERANCE_S, "maximum": width + PULSE_TOLERANCE_S},
            {"id": "one-closing", "requirement": "relay-contact", "probe": f"{name}-contact",
             "metric": "pulse_count", "threshold": CONTACT_CURRENT_A, "minimum": 1, "maximum": 1},
        ]
    elif mode == "idle":
        assertions = [{"id": f"{channel}-idle", "requirement": "relay-idle",
                       "probe": f"{channel}-contact", "metric": "peak_abs", "maximum": IDLE_CURRENT_A}
                      for channel in CHANNELS]
    elif mode == "interrupted":
        assertions = [{"id": "two-pulses", "requirement": "relay-contact", "probe": "door-contact",
                       "metric": "pulse_count", "threshold": CONTACT_CURRENT_A, "minimum": 2, "maximum": 2},
                      {"id": "contact-release", "requirement": "relay-contact", "probe": "door-contact",
                       "metric": "at", "at": duration - END_MARGIN_S, "maximum": IDLE_CURRENT_A}]
    elif mode == "stuck":
        assertions = [{"id": "closure-duration", "requirement": "stuck-closure",
                       "probe": "door-contact", "metric": "longest_above", "threshold": CONTACT_CURRENT_A,
                       "maximum": STUCK_LIMIT_S}]
    if mode != "idle":
        assertions += [
            {"id": f"{other}-stays-open", "requirement": "relay-idle", "probe": f"{other}-contact",
             "metric": "peak_abs", "maximum": IDLE_CURRENT_A}
            for other in CHANNELS if other != name
        ]
    return assertions


def relay_bench(name: str, mode: str) -> dict:
    width = LOCK_PULSE_S if name == "lock" else RELAY_PULSE_S
    duration = width + RELAY_TAIL_S if mode == "command" else OBSERVATION_S
    bench_id = f"{name}-command" if mode == "command" else f"relay-{mode}"
    return {"id": bench_id, "analysis": "tran", "duration_s": duration, "step_s": STEP_S,
            "sources": _relay_sources(name, mode, width), "loads": common_loads(), "probes": relay_probes(),
            "corners": _relay_corners(name, mode), "assertions": _relay_assertions(name, mode, width, duration)}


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
        "id": name, "analysis": "tran", "duration_s": 1.0 if name == "slow-decay" else 0.4, "step_s": STEP_S,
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


def check_fuse_heating(benches: list[dict], requirements: dict[str, str]) -> None:
    """Judge the fuse by the heat of its element, beside the older comparison of its I2t.

    The published melting I2t holds for pulses up to 1 ms. Over a slow decay the element loses most of its heat, so the
    older check exceeds its limit there although the element stays cool. Both stay in the report.
    """
    for bench in benches:
        if any(check["id"] == "fuse-i2t" for check in bench["assertions"]):
            bench["probes"].append({"id": "fuse-melting", "kind": "device_state", "ref": "F1", "observable": "melting"})
            bench["assertions"].append({"id": "fuse-margin", "requirement": "fuse-heat", "probe": "fuse-melting", "metric": "max",
                                        "maximum": FUSE_MELTING_LIMIT})
    requirements["fuse"] = (
        "Compare simulated I²t with the typical 0.0276 A²s that melt the fuse in a pulse of up to 1 ms. A longer event "
        "can exceed this limit without melting the element; fuse-heat judges that.")
    requirements["fuse-heat"] = (
        "At 25 °C the fuse element stays below 14 % of its melting rise. That is where 75 % of the rated current leads, "
        "Littelfuse's limit for continuous loading; 100 000 pulses at least 10 s apart may reach 17 %.")


def apply_winding_resistance(benches: list[dict]) -> None:
    resistance = PARTS["SRP7028A-220M"]["dc_resistance"]
    for bench in benches:
        for corner in bench["corners"]:
            variations = corner.setdefault("variations", {})
            variations["L1"] = {"esr_ohm": resistance.max if corner["id"] in {"derated", "low-threshold"} else resistance.typ}


def _base_benches() -> list[dict]:
    """The relay and power benches, with the auto-reset bench last."""
    steady = [*accessory_startup(ACCESSORY_V), [RUN_S, ACCESSORY_V]]
    off = [[0.0, 0.0], [RUN_S, 0.0]]
    usb_on = [[0.0, 0.0], [0.002, USB_V], [RUN_S, USB_V]]
    benches = [relay_bench(name, "command") for name in CHANNELS]
    benches += [relay_bench("door", mode) for mode in ("idle", "interrupted", "stuck")]
    benches += [
        power_bench("input-reverse", [[0.0, -30.0], [RUN_S, -30.0]], off),
        power_bench("input-inrush", [[0.0, 0.0], [0.001, 0.0], [0.001001, ACCESSORY_V], [RUN_S, ACCESSORY_V]], off),
        power_bench("startup", [[0.0, 0.0], [0.001, 0.0], [0.011, ACCESSORY_V], [RUN_S, ACCESSORY_V]], off),
        power_bench("usb-handover", [*accessory_startup(ACCESSORY_V), [EVENT_S, ACCESSORY_V], [0.250001, 0.0], [RUN_S, 0.0]], usb_on),
        power_bench("brownout", [*accessory_startup(ACCESSORY_V), [EVENT_S, ACCESSORY_V], [0.250001, 0.0], [RUN_S, 0.0]], off),
        power_bench("slow-decay", [*accessory_startup(ACCESSORY_V), [EVENT_S, ACCESSORY_V], [0.85, 0.0], [1.0, 0.0]],
                    [[0.0, 0.0], [1.0, 0.0]]),
        power_bench("auto-reset", steady, usb_on),
    ]
    return benches


def _set_slow_decay_parameters(bench: dict) -> None:
    """The derated corner of the slow decay uses the converter, switch and supervisor minimums."""
    bench["corners"][1]["parameters"] = {
        "U2": {"uvlo_falling": PARTS["LMR36510A"]["uvlo_falling"].min,
               "uvlo_rising": PARTS["LMR36510A"]["uvlo_rising"].min},
        "U3": {"on_resistance": PARTS["TPS2116"]["on_resistance"].max},
        "U6": {"threshold": PARTS["TLV803EA29"]["threshold"].min},
    }


def _auto_reset_variants(reset: dict) -> list[dict]:
    """The auto-reset bench under each state of the DTR and RTS lines."""
    variants = []
    for mode, levels in (("idle", {}), ("both-low", {"dtr": 0.0, "rts": 0.0}),
                         ("boot-select", {"dtr": 0.0}), ("reset-request", {"rts": 0.0})):
        bench = deepcopy(reset)
        bench["id"] = "auto-reset" if mode == "idle" else f"auto-reset-{mode}"
        bench["corners"] = [{"id": "nominal", "sources": levels}]
        for probe, low in (("en", mode == "reset-request"), ("boot", mode == "boot-select")):
            bound = {"maximum": LOW_LEVEL_V} if low else {"minimum": HIGH_LEVEL_V}
            bench["assertions"].append({"id": f"{probe}-level", "requirement": "reset-levels",
                                        "probe": probe, "metric": "last", **bound})
        check_controller(bench)
        if mode == "reset-request":
            bench["assertions"] = [check for check in bench["assertions"] if check["id"] != "controller-released"]
            bench["assertions"].append({"id": "controller-held-in-reset", "requirement": "reset-levels", "probe": "en",
                                        "metric": "max", "maximum": LOW_LEVEL_V})
        variants.append(bench)
    return variants


def _add_power_checks(by_name: dict[str, dict]) -> None:
    """Add the reverse, controller, rail, reset and discharge checks to the power benches."""
    by_name["input-reverse"]["assertions"].append(
        {"id": "reverse-protection", "requirement": "reverse", "probe": "protected",
         "metric": "peak_abs", "maximum": 1.0})
    by_name["input-reverse"]["assertions"].append(
        {"id": "controller-stays-off", "requirement": "supply", "probe": "rail", "metric": "peak_abs", "maximum": LOW_LEVEL_V})
    for name in ("startup", "input-inrush", "usb-handover", "brownout", "slow-decay"):
        check_controller(by_name[name], stays_on=name not in ("brownout", "slow-decay"))
    for name in ("startup", "input-inrush"):
        by_name[name]["assertions"].append(
            {"id": "nominal-rail", "requirement": "supply", "probe": "rail", "metric": "last",
             "minimum": RAIL_MIN_V, "maximum": RAIL_MAX_V})
    for name in ("brownout", "slow-decay"):
        by_name[name]["assertions"].extend([
            {"id": "rail-before-cutoff", "requirement": "supply", "probe": "rail", "metric": "at",
             "at": RAIL_CHECK_S, "minimum": RAIL_MIN_V, "maximum": RAIL_MAX_V},
            {"id": "rail-off", "requirement": "discharge", "probe": "rail", "metric": "last", "maximum": LOW_LEVEL_V},
            {"id": "reset-asserted", "requirement": "reset-levels", "probe": "en", "metric": "last", "maximum": LOW_LEVEL_V},
        ])
    by_name["usb-handover"]["assertions"].extend([
        {"id": "handover-minimum", "requirement": "supply", "probe": "rail", "metric": "min",
         "start": RAIL_CHECK_S, "stop": 0.3, "minimum": RAIL_MIN_V},
        {"id": "handover-before", "requirement": "supply", "probe": "rail", "metric": "at",
         "at": RAIL_CHECK_S, "minimum": RAIL_MIN_V, "maximum": RAIL_MAX_V},
        {"id": "handover-after", "requirement": "supply", "probe": "rail", "metric": "last",
         "minimum": RAIL_MIN_V, "maximum": RAIL_MAX_V},
        {"id": "usb-present", "requirement": "supply", "probe": "usb", "metric": "last",
         "minimum": 4.5, "maximum": 5.1},
        {"id": "buck-before", "requirement": "supply", "probe": "buck", "metric": "at",
         "at": RAIL_CHECK_S, "minimum": RAIL_MIN_V, "maximum": RAIL_MAX_V},
        {"id": "buck-after", "requirement": "discharge", "probe": "buck", "metric": "last",
         "maximum": 1.0},
    ])


def _requirement_notes() -> dict[str, str]:
    """What each requirement named by the benches means, and what it assumes."""
    return {
        "relay-drive": "AQY212S maximum specified operate current is 3 mA; GPIO drive is assumed.",
        "relay-contact": "Illustrative 24 V, 2.4 kilohm wall-panel fixture; panel is unmeasured.",
        "relay-idle": "Illustrative 1 microampere off-current threshold; GPIOs are high impedance.",
        "stuck-closure": "Illustrative 250 ms limit to expose sustained closure, not an approved safety requirement.",
        "supply": "ESP32 rail 3.0–3.6 V when powered.",
        "discharge": "Assumed discharge targets: rail ≤0.6 V, buck ≤1 V.",
        "reset-latency": "Assumed maximum 1 ms with rail below 3 V and EN above 0.6 V.",
        "fuse": "Compare simulated I²t with typical 0.0276 A²s melting value; not a fuse trip model.",
        "reverse": "Assumed protection check under a steady -30 V accessory input.",
        "reset-levels": "EN and BOOT levels during cutoff or idealized DTR and RTS drive, and the release after a start.",
    }


def load_design(releases: dict[str, str] | None = None) -> dict:
    """Return the full example with an opt-in exploratory specification.

    `releases` maps model names to released versions. Every other device uses its current model.
    """
    releases = releases or {}
    design = example("garage-controller")
    design["name"] = "garage-simulation-full"
    benches = _base_benches()
    reset = benches.pop()
    by_name = {bench["id"]: bench for bench in benches}
    _set_slow_decay_parameters(by_name["slow-decay"])
    benches += _auto_reset_variants(reset)
    _add_power_checks(by_name)
    apply_winding_resistance(benches)
    requirements = _requirement_notes()
    bound = bindings(design["components"], releases)
    if bound != bindings(design["components"], EARLIER_MODELS):
        # The current converter and multiplexer take 1.7 times as long per step, and holding a relay for 2.2 s
        # needs no 50 µs steps: 0.2 ms moves the measured command by less than 5 µs of the 3 ms it may be off.
        by_name["lock-command"]["step_s"] = 2e-4
    if releases.get("fuse0466") != "1":
        check_fuse_heating(benches, requirements)
    spec = {"version": 1, "ground": "GND", "bindings": bound,
            "requirements": requirements,
            "assumed_requirements": ["relay-contact", "relay-idle", "stuck-closure", "reset-latency", "discharge", "reverse"],
            "testbenches": benches}
    design["simulation_spec"] = SimulationSpec.model_validate(spec).model_dump(exclude_none=True)
    return design


def requested_releases(description: str) -> dict[str, str]:
    """Device releases named on the command line."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--model", action="append", default=[], metavar="NAME=VERSION",
                        help="bind a released model instead of the current one, for example tps2116=2")
    releases = dict(item.partition("=")[::2] for item in parser.parse_args().model)
    try:
        check_releases(releases)
    except (KeyError, ValueError) as error:
        parser.error(str(error))
    return releases


if __name__ == "__main__":
    print(json.dumps(load_design(requested_releases("Print the garage simulation fixture.")), indent=2))
