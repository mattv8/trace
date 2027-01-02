"""Strict serialization for the QEMU firmware lab GPIO protocol."""

import re

from tracecad.firmware.models import (
    C6_TARGET,
    UART_BYTE_NS,
    Check,
    Scenario,
    validate_scenario,
)
from tracecad.firmware.pins import STM32F411_TARGET, target_gpios

_GPIO = set(range(20)) | {21, 22, 23, 25, 26, 27} | set(range(32, 40))
_C6_GPIO = set(range(24)) - {10, 11}
_NUMBER = re.compile(r"0|[1-9][0-9]*", re.ASCII)


def lab_script(scenario: Scenario, mcu: dict) -> str:
    """Serialize a validated scenario without inventing GPIO drivers."""
    validate_scenario(scenario, mcu)
    used = {item.gpio for item in scenario.inputs} | {
        item.gpio for item in scenario.checks if isinstance(item, Check)
    }
    used |= {int(pin) for pin in scenario.pulls}
    used |= {pin for link in scenario.feedback for pin in (link.input, link.output)}
    used |= {item.gpio for item in scenario.analog or []}
    target = mcu.get("target", "")
    supported = target_gpios(target) if target in (C6_TARGET, STM32F411_TARGET) else _GPIO
    if (not used <= supported
            or (target != C6_TARGET and any(link.output >= 34 for link in scenario.feedback))):
        raise ValueError("unsupported physical GPIO")
    inputs = sorted(scenario.inputs, key=lambda item: (item.at_ns, item.gpio))
    if any(item.at_ns >= scenario.end_ns for item in inputs):
        raise ValueError("input occurs at or after end")
    if len({(item.at_ns, item.gpio) for item in inputs}) != len(inputs):
        raise ValueError("duplicate input event")
    if len({link.input for link in scenario.feedback}) != len(scenario.feedback):
        raise ValueError("duplicate feedback driver")
    lines = [f"P {gpio} {value}" for gpio, value in
             sorted(scenario.pulls.items(), key=lambda item: int(item[0]))]
    lines += [f"F {link.output} {link.input} {link.delay_ns} {int(link.inverted)}"
              for link in sorted(scenario.feedback, key=lambda item: item.input)]
    lines += [f"I {item.at_ns} {item.gpio} {item.level}" for item in inputs]
    lines += [f"A {item.at_ns} {item.gpio} {item.mv}"
              for item in sorted(scenario.analog or [], key=lambda item: (item.at_ns, item.gpio))]
    lines += [f"U {item.at_ns + (index + 1) * UART_BYTE_NS} {byte}"
              for item in scenario.uart or [] for index, byte in enumerate(bytes.fromhex(item.hex))]
    return "".join(f"{line}\n" for line in lines)


def lab_events(text: str, end_ns: int) -> list[dict]:
    """Decode complete ordered lab events, retaining floating and unknown levels."""
    return [event for event, _ in _lab_records(text, end_ns)]


def _lab_records(text: str, end_ns: int, *, c6: bool = False,
                 allowed_gpios: frozenset[int] | None = None) -> list[tuple[dict, int | None]]:
    if not text.endswith("\n"):
        raise ValueError("incomplete lab event stream")
    lines = text.splitlines()
    if not lines or lines[0] != "trace-lab 1":
        raise ValueError("invalid lab event header")
    events = []
    previous = 0
    for line in lines[1:]:
        fields = line.split(" ")
        if c6 and fields[0] not in ("I", "T", "B"):
            raise ValueError("unsupported ESP32-C6 lab record")
        if c6 and fields[0] == "B":
            if len(fields) != 2 or not _NUMBER.fullmatch(fields[1]) or not previous <= int(fields[1]) < end_ns:
                raise ValueError("invalid ESP32-C6 application entry")
            previous = int(fields[1])
            events.append(({"at_ns": previous, "kind": "application"}, None))
            continue
        if fields[0] in ("U", "T"):
            if len(fields) != 3 or any(not _NUMBER.fullmatch(value) for value in fields[1:]):
                raise ValueError("invalid UART event")
            timestamp, byte = map(int, fields[1:])
            if timestamp < previous or timestamp >= end_ns or byte > 255:
                raise ValueError("invalid UART event value")
            previous = timestamp
            events.append(({"at_ns": timestamp, "kind": "uart-rx" if fields[0] == "U" else "uart-tx",
                            "byte": byte}, None))
            continue
        if (not fields or fields[0] not in ("I", "F", "A")
                or len(fields) != (5 if fields[0] == "F" else 4)):
            raise ValueError("invalid lab event")
        if fields[0] == "A":
            if any(not _NUMBER.fullmatch(value) for value in fields[1:]):
                raise ValueError("invalid lab event number")
            timestamp, pin, mv = map(int, fields[1:])
            if timestamp < previous or timestamp >= end_ns or not 32 <= pin <= 39 or mv > 3300:
                raise ValueError("invalid lab event value")
            previous = timestamp
            events.append(({"at_ns": timestamp, "kind": "analog", "pin": pin, "mv": mv}, None))
            continue
        if any(not _NUMBER.fullmatch(value) for value in fields[1:-1]):
            raise ValueError("invalid lab event number")
        numbers = [int(value) for value in fields[1:-1]]
        timestamp, *pins = numbers
        if (timestamp < previous or timestamp >= end_ns
                or any(pin not in (allowed_gpios if allowed_gpios is not None else (_C6_GPIO if c6 else _GPIO))
                       for pin in pins)
                or (fields[0] == "F" and pins[0] >= 34)
                or fields[-1] not in ("0", "1", "Z", "X")):
            raise ValueError("invalid lab event value")
        previous = timestamp
        level = fields[-1]
        events.append(({"at_ns": timestamp, "kind": "input" if fields[0] == "I" else "feedback",
                        "gpio": pins[-1], "level": int(level) if level in ("0", "1") else level},
                       pins[0] if fields[0] == "F" else None))
    return events
