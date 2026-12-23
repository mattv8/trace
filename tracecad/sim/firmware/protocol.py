"""Trusted in-process firmware and electrical co-simulation interfaces."""

import math
import re
from copy import deepcopy
from typing import Literal, Protocol, TypedDict

LogicLevel = Literal[0, 1, "X", "Z"]
MAX_STEPS = 10_000
MAX_EVENTS = 100_000
FEEDBACK_CAPABILITIES = {"pin_feedback", "power_feedback", "reset_feedback"}


class Inputs(TypedDict):
    pins: dict[str, LogicLevel]
    power: bool
    reset: bool


class DriveEvent(TypedDict):
    pin: str
    time_s: float
    level: LogicLevel


class Capabilities(TypedDict):
    firmware: list[str]
    electrical: list[str]


class Scenario(TypedDict):
    target: str
    image_sha256: str
    pins: list[str]
    duration_s: float
    step_s: float
    initial_inputs: Inputs
    required_capabilities: Capabilities


class FirmwareAdapter(Protocol):
    target: str
    image_sha256: str
    capabilities: set[str]

    def step_until(self, time_s: float, inputs: dict) -> list[dict]: ...


class ElectricalAdapter(Protocol):
    capabilities: set[str]

    def advance_until(self, time_s: float, events: list[dict]) -> dict: ...


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError("Invalid co-simulation time")  # noqa: TRY004 - public API uses ValueError
    try:
        value = float(value)
    except OverflowError:
        raise ValueError("Invalid co-simulation time") from None
    if not math.isfinite(value):
        raise ValueError("Invalid co-simulation time")
    return value


def _level(value: object) -> bool:
    return (type(value) is int and value in (0, 1)) or value in ("X", "Z")


def _inputs(value: object, pins: set[str], *, timed: bool, time_s: float = 0) -> dict:
    keys = {"pins", "power", "reset"} | ({"time_s"} if timed else set())
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("Missing or unsupported electrical feedback")
    levels = value["pins"]
    if not isinstance(levels, dict) or set(levels) != pins or not all(
        _level(level) for level in levels.values()
    ):
        raise ValueError("Missing or invalid pin feedback")
    if type(value["power"]) is not bool or type(value["reset"]) is not bool:
        raise ValueError("Missing power or reset feedback")
    if timed and _number(value["time_s"]) != time_s:
        raise ValueError("Electrical adapter missed a synchronization point")
    return {"pins": dict(levels), "power": value["power"], "reset": value["reset"]}


def _events(value: object, pins: set[str], previous: float, current: float) -> list[dict]:
    if not isinstance(value, list) or len(value) > MAX_EVENTS:
        raise ValueError("Invalid firmware events")
    last = previous
    seen = set()
    events = []
    for event in value:
        if not isinstance(event, dict) or set(event) != {"pin", "time_s", "level"}:
            raise ValueError("Invalid firmware event")
        time_s = _number(event["time_s"])
        pin = event["pin"]
        if (
            not isinstance(pin, str)
            or pin not in pins
            or not _level(event["level"])
            or time_s < 0
            or time_s < last
            or time_s > current
            or (previous >= 0 and time_s <= previous)
            or (pin, time_s) in seen
        ):
            raise ValueError("Invalid or out-of-interval firmware event")
        seen.add((pin, time_s))
        last = time_s
        events.append({"pin": pin, "time_s": time_s, "level": event["level"]})
    return events


def couple(firmware: FirmwareAdapter, electrical: ElectricalAdapter, scenario: Scenario) -> dict:
    """Synchronize caller-injected trusted adapters; never load firmware images."""
    try:
        return _couple(firmware, electrical, scenario)
    except (KeyError, TypeError, AttributeError, OverflowError):
        raise ValueError("Invalid co-simulation request") from None


def _couple(firmware: FirmwareAdapter, electrical: ElectricalAdapter, scenario: Scenario) -> dict:
    if not isinstance(scenario, dict) or set(scenario) != {
        "target", "image_sha256", "pins", "duration_s", "step_s",
        "initial_inputs", "required_capabilities",
    }:
        raise ValueError("Invalid co-simulation scenario")
    target, digest = scenario["target"], scenario["image_sha256"]
    if (
        not isinstance(target, str)
        or not target
        or len(target) > 128
        or not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
        or firmware.target != target
        or firmware.image_sha256 != digest
    ):
        raise ValueError("Firmware identity mismatch")
    pin_list = scenario["pins"]
    if (
        not isinstance(pin_list, list)
        or not 1 <= len(pin_list) <= 128
        or any(not isinstance(pin, str) or not pin or len(pin) > 128 for pin in pin_list)
        or len(set(pin_list)) != len(pin_list)
    ):
        raise ValueError("Invalid co-simulation pins")
    pins = set(pin_list)
    duration, step = _number(scenario["duration_s"]), _number(scenario["step_s"])
    if duration <= 0 or step <= 0 or step > duration or duration / step > MAX_STEPS - 1:
        raise ValueError("Invalid co-simulation step budget")
    required = scenario["required_capabilities"]
    if not isinstance(required, dict) or set(required) != {"firmware", "electrical"}:
        raise ValueError("Invalid required capabilities")
    for name, adapter in (("firmware", firmware), ("electrical", electrical)):
        needed = required[name]
        if (
            not isinstance(needed, list)
            or len(needed) > 128
            or any(not isinstance(item, str) or not item or len(item) > 128 for item in needed)
            or not isinstance(adapter.capabilities, set)
            or not (set(needed) | FEEDBACK_CAPABILITIES) <= adapter.capabilities
        ):
            raise ValueError("Required co-simulation capability is unavailable")
    inputs = _inputs(scenario["initial_inputs"], pins, timed=False)
    result = {"events": [], "samples": [], "limitations": [
        ("One-step feedback latency and sampled electrical state are approximations; "
         "results are nonqualifying.")
    ]}
    previous = -1.0
    for index in range(math.ceil(duration / step) + 1):
        current = index * step
        if current >= duration or abs(current - duration) <= math.ulp(duration):
            current = duration
        if current <= previous:
            raise ValueError("Nonmonotonic synchronization time")
        events = _events(firmware.step_until(current, deepcopy(inputs)), pins, previous, current)
        if len(result["events"]) + len(events) > MAX_EVENTS:
            raise ValueError("Co-simulation event budget exceeded")
        feedback = electrical.advance_until(current, deepcopy(events))
        inputs = _inputs(feedback, pins, timed=True, time_s=current)
        result["events"].extend(events)
        result["samples"].append({"time_s": current, **deepcopy(inputs)})
        if current == duration:
            break
        previous = current
    return result
