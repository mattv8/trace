"""Legacy garage firmware evidence policy."""

from types import MappingProxyType

from . import firmware

PULSE_CLAIM = ("The controller source, through the real IDF RMT driver, programs the modelled RMT and GPIO "
               "matrix so GPIO25/27 are high 250 ms and GPIO32 2200 ms, and GPIO26 is never configured")
PULSE_COMMON_CHECKS = ("runs", "complete", "modelled", "pins", "target", "boot-resets-only",
                       "trace-digest", "shape")
ONE_PULSE_CHECKS = ("one-pulse", "width", "peripheral-timed", "source", "uninterrupted", "returns-low")
PULSE_CHECKS = MappingProxyType({
    "A1": (*PULSE_COMMON_CHECKS, "gpio26-untouched", "never-high-outside-pulses", "idle-driven-low",
           "configured-before-pulse"),
    "A2": (*PULSE_COMMON_CHECKS, *ONE_PULSE_CHECKS),
    "A3": (*PULSE_COMMON_CHECKS, *ONE_PULSE_CHECKS),
    "A4": (*PULSE_COMMON_CHECKS, *ONE_PULSE_CHECKS),
    "A5": (*PULSE_COMMON_CHECKS, "markers", "waits", "order", "spacing"),
})

FAULT_ACTIONS = MappingProxyType({name: action.split("=", 1)[0] for name, action in firmware.FAULT_CASES})
RELAY_PINS = firmware.RELAY_PINS
TRIGGER_PIN = firmware.TRIGGER_PIN


def gpio_confirmation(scenario_id: str) -> str | None:
    action = dict(firmware.FAULT_CASES)[scenario_id]
    if not action.startswith("poke=gpio."):
        return None
    target = action.split("=", 2)[1]
    _, field, gpio = target.split(".")
    return f"tap W GPIO{gpio} {field}"
