"""Explicit, exploratory slices of legacy circuits; not a qualification adapter."""

import copy
import math

from tracecad.circuits.garage.parts import ASSUMPTIONS, PARTS
from tracecad.sim.models import resolve

_CHANNELS = {
    "door": ("R1", "R4", "K1", "13", "GPIO25", "DOOR_LED"),
    "light": ("R2", "R5", "K2", "15", "GPIO27", "LIGHT_LED"),
    "lock": ("R3", "R6", "K3", "11", "GPIO32", "LOCK_LED"),
}


def garage_drive(design: dict, channel: str) -> dict:
    """Extract the powered-on GPIO/PhotoMOS LED DC slice, not the full controller.

    A fixed 3.3 V ideal supply replaces the MCU and supply circuit. The relay
    output, pulse timing, faults, startup and other circuit effects are omitted.
    Corner parameters reproduce the legacy model at 25 C and 1% tolerance.
    This approximation is exploratory and cannot qualify the original design.
    """
    if not isinstance(channel, str) or channel not in _CHANNELS:
        raise ValueError("unknown garage channel")
    series, pull, relay, mcu_pin, gpio, led = _CHANNELS[channel]
    try:
        components = design["components"]
        parts = {part["ref"]: part for part in components}
        if len(parts) != len(components):
            raise ValueError("duplicate components")
        if "R_SIM_GPIO" in parts or any(
            "SIM_GPIO_RAIL" in part["pins"].values() for part in components
        ):
            raise ValueError("slice fixture conflicts with design")
        expected = {
            (series, "1"): gpio, (series, "2"): led,
            (pull, "1"): gpio, (pull, "2"): "GND",
            (relay, "1"): led, (relay, "2"): "GND",
            ("U1", mcu_pin): gpio,
        }
        if any(parts[ref]["pins"].get(pin) != net for (ref, pin), net in expected.items()):
            raise ValueError("changed channel wiring")
        endpoints = {(part["ref"], pin) for part in components for pin, net in part["pins"].items()
                     if net in {gpio, led}}
        if endpoints != {key for key, net in expected.items() if net in {gpio, led}}:
            raise ValueError("unexpected channel wiring")
        if parts[relay].get("mpn") != "AQY212SX" or parts["U1"].get("mpn") != "ESP32-MINI-1-N4":
            raise ValueError("changed channel parts")
        binding = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
        series_value = resolve(parts[series], binding)["parameters"]["value"]
        pull_value = resolve(parts[pull], binding)["parameters"]["value"]
    except (KeyError, TypeError) as exc:
        raise ValueError("missing channel wiring") from exc

    selected = [copy.deepcopy(parts[ref]) for ref in (series, pull, relay)]
    selected[2]["pins"] = {pin: selected[2]["pins"][pin] for pin in ("1", "2")}
    selected.append({"ref": "R_SIM_GPIO", "value": "25", "pins": {"1": "SIM_GPIO_RAIL", "2": gpio}})
    relay_data = PARTS["AQY212S"]
    slope = (relay_data["led_forward_voltage_50ma"].typ - relay_data["led_forward_voltage_5ma"].typ) / math.log(10)
    low_shift = relay_data["led_forward_voltage_50ma"].max - relay_data["led_forward_voltage_50ma"].typ
    corners = []
    for name, sign in (("nominal", 0), ("low", 1), ("high", -1)):
        shift = low_shift if name == "low" else 0
        saturation = 0.005 / math.exp((relay_data["led_forward_voltage_5ma"].typ + shift) / slope)
        corners.append({"id": name, "parameters": {
            series: {"value": series_value * (1 + sign * 0.01)},
            pull: {"value": pull_value * (1 - sign * 0.01)},
            relay: {"is": saturation, "n": slope / 0.025852},
            "R_SIM_GPIO": {"value": getattr(ASSUMPTIONS["gpio_output_resistance"], name)},
        }})
    return {
        "name": f"garage-{channel}-drive-slice",
        "notes": [("Exploratory powered-on LED input slice only; no relay contacts, supply dynamics, "
                   "firmware, transient or safety qualification.")],
        "components": selected,
        "simulation_spec": {
            "version": 1, "ground": "GND",
            "bindings": {
                series: binding, pull: copy.deepcopy(binding),
                relay: {"model": "diode", "pin_map": {"a": "1", "k": "2"}},
                "R_SIM_GPIO": copy.deepcopy(binding),
            },
            "testbenches": [{
                "id": "drive", "analysis": "op",
                "sources": [{"id": "rail", "net": "SIM_GPIO_RAIL", "kind": "dc", "value": 3.3}],
                "probes": [{"id": "gpio", "kind": "voltage", "net": gpio},
                           {"id": "led", "kind": "voltage", "net": led}],
                "corners": corners,
            }],
        },
    }
