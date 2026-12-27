"""Interpret the garage controller fixture's UART protocol."""

from collections import Counter

from .firmware import CHANNELS, CONTROLLER_CHECKS, CONTROLLER_PULSES, RELAY_PINS


def controller_report(output: bytes, expected_target: str) -> dict[str, object]:
    """Interpret only the controller fixture protocol, rejecting malformed events."""
    expected_checks = Counter({name: 1 for name in CONTROLLER_CHECKS})
    expected_checks.update({"busy": 3, "active": 3, "idle": 3})
    checks: Counter[str] = Counter()
    waits: dict[str, list[int]] = {}
    pulses: dict[int, list[int]] = {}
    targets: list[str] = []
    relay_pins = {str(pin) for pin in RELAY_PINS}
    valid = True
    for line in output.splitlines():
        if b"TRACE_" not in line:
            continue
        try:
            parts = line.decode("ascii").split()
            if (len(parts) == 2 and parts[0] == "TRACE_TARGET"
                    and parts[1] in {"native-rmt", "timed-fake-rmt"}):
                targets.append(parts[1])
            elif (len(parts) == 3 and parts[0] == "TRACE_CHECK"
                    and parts[1] in expected_checks and parts[2] in ("0", "1")):
                checks[parts[1]] += 1
                valid &= parts[2] == "1"
            elif (len(parts) == 4 and parts[0] == "TRACE_WAIT"
                  and parts[1] in CHANNELS
                  and all(len(value) <= 10 for value in parts[2:])):
                valid &= parts[1] not in waits
                waits[parts[1]] = [int(value) for value in parts[2:]]
            elif (len(parts) == 8 and parts[0] == "TRACE_PULSE"
                  and parts[1] in relay_pins
                  and all(len(value) <= 10 for value in parts[2:])):
                pin = int(parts[1])
                valid &= pin not in pulses
                pulses[pin] = [int(value) for value in parts[2:]]
            else:
                valid = False
        except (ValueError, UnicodeDecodeError):
            valid = False
    valid &= checks == expected_checks
    valid &= set(waits) == set(CHANNELS) and all(
        code == 0 and elapsed >= 0 for code, elapsed in waits.values()
    )
    expected = CONTROLLER_PULSES
    valid &= set(pulses) == set(expected)
    for pin, values in pulses.items():
        if pin not in expected or len(values) != 6:
            valid = False
            continue
        channel, ticks, low, planned = expected[pin]
        valid &= values[:5] == [channel, 250, ticks, low, planned]
        valid &= planned <= values[5] <= planned + 40000
    target = targets[0] if len(targets) == 1 else None
    valid &= target == expected_target and target == "timed-fake-rmt"
    model = {"native-rmt": "native-rmt/guest-driver",
             "timed-fake-rmt": "mock-rmt/guest-clock"}.get(target, "unknown")
    return {"pass": bool(valid), "checks": dict(checks), "waits": waits, "pulses": pulses,
            "target": target, "model": model,
            "measurement": "unsupported" if target == "native-rmt" else "mock" if target else "unknown"}
