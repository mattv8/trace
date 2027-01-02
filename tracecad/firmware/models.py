"""Bounded digital scenarios and conservative observation evaluation."""

from itertools import pairwise
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tracecad.firmware.pins import (
    STM32F411_TARGET,
    format_pin,
    is_port_named_target,
    target_gpios,
)
from tracecad.firmware.refusals import Refusal

QUALIFICATION_NS = 60_000_000_000
QUALIFICATION_SECONDS = 120  # On the clock of the wall. Part of released evidence, so it is no setting.
LONGEST_NS = 2**53 - 1  # The largest whole number that the page and JSON keep exactly.
GPIO = Annotated[int, Field(strict=True, ge=0, le=127)]
Level = Annotated[int, Field(strict=True, ge=0, le=1)]
Time = Annotated[int, Field(strict=True, ge=0, le=LONGEST_NS)]
SerialText = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[\x20-\x7e]+$")]
UART_BYTE_NS = 86_806
C6_TARGET = "esp32-c6-mini-1-n4"
C6_LIMITATIONS = (
    "ESP32-C6 instruction emulation covers direct GPIO and UART0 TX. "
    "RF (Wi-Fi, Bluetooth, 802.15.4), USB protocol, advanced peripherals, "
    "LP CPU and circuit coupling are unsupported."
)
STM32F4_LIMITATIONS = (
    "STM32F411CEU6 instruction emulation in Renode covers direct GPIO on ports A, B, C and H and USART1 TX. "
    "Analog/ADC, timers/PWM, DMA, USB, I2C, SPI, EXTI edge timing guarantees, live mode and circuit coupling are unsupported."
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Input(StrictModel):
    at_ns: Time
    gpio: GPIO
    level: Level


class UartWrite(StrictModel):
    at_ns: Time
    uart: Annotated[int, Field(strict=True, ge=0, le=0)]
    baud: Annotated[int, Field(strict=True, ge=115200, le=115200)]
    hex: Annotated[str, Field(min_length=2, max_length=2048, pattern=r"^(?:[0-9a-f]{2})+$")]


class Analog(StrictModel):
    at_ns: Time
    gpio: Annotated[int, Field(strict=True, ge=32, le=39)]
    mv: Annotated[int, Field(strict=True, ge=0, le=3300)]


class Feedback(StrictModel):
    output: GPIO
    input: GPIO
    delay_ns: Time
    inverted: bool


class Check(StrictModel):
    kind: Literal["pulse", "quiet", "level"]
    gpio: GPIO
    level: Level = 1
    min_ns: Time | None = None
    max_ns: Time | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.kind != "pulse" and (self.min_ns is not None or self.max_ns is not None):
            raise ValueError("width bounds apply only to pulse checks")
        if self.min_ns is not None and self.max_ns is not None and self.min_ns > self.max_ns:
            raise ValueError("minimum pulse width exceeds maximum")
        return self


class SerialCheck(StrictModel):
    """Check UART regardless of observe_from_ns, from application entry on C6 and power-on on classic ESP32."""

    kind: Literal["serial"]
    contains: SerialText | None = Field(default=None, exclude_if=lambda value: value is None)
    excludes: SerialText | None = Field(default=None, exclude_if=lambda value: value is None)
    after_ns: Time | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_text(self):
        if (len(self.model_fields_set & {"contains", "excludes"}) != 1
                or (self.contains is None and self.excludes is None)):
            raise ValueError("exactly one serial text is required")
        return self


class SerialMatches:
    """Finds the texts of serial checks while the output passes. models.evaluate asks it as it asks the bytes."""

    def __init__(self, checks: list):
        texts = [check.contains or check.excludes for check in checks
                 if isinstance(check, SerialCheck) and check.after_ns is None]
        self._found = {text.encode("ascii"): False for text in texts}
        self._kept = max((len(text) for text in self._found), default=1) - 1
        self._tail = b""
        self._is_empty = True
        boundaries = {check.after_ns for check in checks if isinstance(check, SerialCheck) and check.after_ns is not None}
        self._timed = {boundary: SerialMatches([
            SerialCheck(kind="serial", contains=check.contains or check.excludes)
            for check in checks if isinstance(check, SerialCheck) and check.after_ns == boundary
        ]) for boundary in boundaries}
        self._verified = False

    def stored(self) -> dict:
        """What another process needs to go on asking."""
        return {"found": {text.decode("ascii"): is_found for text, is_found in self._found.items()},
                "tail": self._tail.hex(), "is_empty": self._is_empty,
                "timed": {str(key): value.stored() for key, value in self._timed.items()}, "verified": self._verified}

    @classmethod
    def restored(cls, stored: dict) -> "SerialMatches":
        matches = cls([])
        matches._found = {text.encode("ascii"): is_found for text, is_found in stored["found"].items()}
        matches._tail, matches._is_empty = bytes.fromhex(stored["tail"]), stored["is_empty"]
        matches._kept = max((len(text) for text in matches._found), default=1) - 1
        matches._timed = {int(key): cls.restored(value) for key, value in stored.get("timed", {}).items()}
        matches._verified = stored.get("verified", False)
        return matches

    def feed_timed(self, at_ns: int, byte: int) -> None:
        for boundary, matches in self._timed.items():
            if at_ns > boundary:
                matches.feed(bytes([byte]))

    def timed(self, after_ns: int):
        return self._timed.get(after_ns) if self._verified else None

    def feed(self, data: bytes) -> None:
        if not data:
            return
        self._is_empty = False
        window = self._tail + data
        for text, is_found in self._found.items():
            self._found[text] = is_found or text in window
        self._tail = window[-self._kept:] if self._kept else b""

    def restart(self) -> None:
        """A serial phrase cannot span two application boots."""
        self._tail = b""

    def __contains__(self, text: bytes) -> bool:
        return self._found[text]

    def __bool__(self) -> bool:
        return not self._is_empty

    def endswith(self, text: bytes) -> bool:
        return self._tail.endswith(text)


class Scenario(StrictModel):
    id: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")]
    end_ns: Annotated[int, Field(strict=True, ge=1, le=LONGEST_NS)]
    observe_from_ns: Time = 0
    inputs: Annotated[list[Input], Field(max_length=128)] = Field(default_factory=list)
    feedback: Annotated[list[Feedback], Field(max_length=16)] = Field(default_factory=list)
    pulls: dict[str, Level] = Field(default_factory=dict)
    checks: Annotated[list[Annotated[Check | SerialCheck, Field(discriminator="kind")]],
                      Field(max_length=128)] = Field(default_factory=list)
    analog: Annotated[list[Analog], Field(min_length=1, max_length=128)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    uart: Annotated[list[UartWrite], Field(min_length=1, max_length=64)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @property
    def input_pins(self) -> set[int]:
        return {item.gpio for item in self.inputs} | {int(pin) for pin in self.pulls}

    @model_validator(mode="after")
    def validate_times(self):
        if self.observe_from_ns >= self.end_ns:
            raise ValueError("observation window must start before scenario end")
        if any(item.at_ns >= self.end_ns for item in self.inputs):
            raise ValueError("input occurs at or after scenario end")
        if any(item.at_ns >= self.end_ns for item in self.analog or []):
            raise ValueError("analog input occurs at or after scenario end")
        if any(item.delay_ns > self.end_ns for item in self.feedback):
            raise ValueError("feedback delay exceeds scenario duration")
        writes = self.uart or []
        if sum(len(item.hex) // 2 for item in writes) > 1024:
            raise ValueError("too many UART bytes")
        previous_end = 0
        for item in writes:
            end = item.at_ns + len(item.hex) // 2 * UART_BYTE_NS
            if item.at_ns < previous_end or end >= self.end_ns:
                raise ValueError("overlapping or out-of-range UART write")
            previous_end = end
        if any(isinstance(check, SerialCheck) and check.after_ns is not None
               and (not writes or check.after_ns >= self.end_ns) for check in self.checks):
            raise ValueError("timed serial checks require UART input and a valid window")
        if any(not key.isascii() or not key.isdecimal() or str(int(key)) != key for key in self.pulls):
            raise ValueError("pull keys must be canonical GPIO numbers")
        return self


def _times(value: object):
    """Every time in a stored scenario, whatever part of it has one."""
    if isinstance(value, dict):
        for key, part in value.items():
            if key.endswith("_ns") and part is not None:
                yield part
            else:
                yield from _times(part)
    elif isinstance(value, list):
        for part in value:
            yield from _times(part)


def check_evidence(scenario: "Scenario | dict") -> None:
    """Refuse a scenario, or its stored text, that is too long to qualify anything."""
    stored = scenario.model_dump() if isinstance(scenario, Scenario) else scenario
    if stored.get("uart") or any(check.get("after_ns") is not None for check in stored.get("checks", [])):
        raise Refusal("timed-uart-experiment-only", "Timed UART scenarios can only run as experiments.")
    if any(time > QUALIFICATION_NS for time in _times(stored)):
        raise Refusal("too-long-to-qualify",
                      "Qualification runs last at most 60 s of chip time. Run this scenario as an experiment.")


def validate_scenario(scenario: Scenario, mcu: dict) -> None:
    pins = mcu.get("pins", {})
    target = mcu.get("target", "")
    if mcu.get("target") == C6_TARGET and (scenario.feedback or scenario.analog or scenario.uart):
        raise ValueError("ESP32-C6 does not support feedback, analog input or UART RX")
    if target == STM32F411_TARGET and (scenario.feedback or scenario.analog or scenario.uart):
        raise ValueError("STM32F4 does not support feedback, analog input or UART RX")
    digital_pins = {item.gpio for item in scenario.inputs} | {
        item.gpio for item in scenario.checks if isinstance(item, Check)
    }
    digital_pins |= {int(key) for key in scenario.pulls}
    digital_pins |= {pin for link in scenario.feedback for pin in (link.input, link.output)}
    used = digital_pins | {item.gpio for item in scenario.analog or []}
    if not used <= target_gpios(target):
        raise ValueError("unsupported physical GPIO")
    if any(str(pin) not in pins or not pins[str(pin)] for pin in used):
        raise ValueError("scenario refers to an unbound GPIO")

    drivers = [pins[str(item.gpio)] for item in scenario.inputs]
    drivers = set(drivers)
    for link in scenario.feedback:
        if link.output >= 34:
            raise ValueError("feedback output GPIO is input-only")
        source, target = pins[str(link.output)], pins[str(link.input)]
        if source == target or target in drivers:
            raise ValueError("conflicting feedback driver")
        drivers.add(target)

    input_pins_by_net: dict[str, set[int]] = {}
    input_levels: dict[tuple[int, int], int] = {}
    for item in scenario.inputs:
        input_pins_by_net.setdefault(pins[str(item.gpio)], set()).add(item.gpio)
        key = (item.gpio, item.at_ns)
        if key in input_levels:
            raise ValueError("duplicate simultaneous inputs")
        input_levels[key] = item.level
    if any(len(gpios) > 1 for gpios in input_pins_by_net.values()):
        raise ValueError("multiple scripted drivers on one net")
    if any(pins[str(check.gpio)] in drivers for check in scenario.checks if isinstance(check, Check)):
        raise ValueError("cannot assert firmware output on an externally driven net")
    pull_values: dict[str, int] = {}
    for gpio, value in scenario.pulls.items():
        net = pins[gpio]
        if net in pull_values and pull_values[net] != value:
            raise ValueError("conflicting pulls on one net")
        pull_values[net] = value
    analog_nets: dict[str, int] = {}
    analog_times: set[tuple[int, int]] = set()
    digital_nets = {pins[str(pin)] for pin in digital_pins}
    for item in scenario.analog or []:
        net = pins[str(item.gpio)]
        if net in digital_nets or (net in analog_nets and analog_nets[net] != item.gpio):
            raise ValueError("conflicting analog net")
        if (item.gpio, item.at_ns) in analog_times:
            raise ValueError("duplicate simultaneous analog inputs")
        analog_nets[net] = item.gpio
        analog_times.add((item.gpio, item.at_ns))


def _is_runtime_reset(event: dict) -> bool:
    # A bare zero-time reset is the legacy power-on marker. Stream omits that
    # marker and supplies provenance for real resets, including at time zero.
    return event.get("kind") == "reset" and event != {"kind": "reset", "at_ns": 0}


def _check_result(check: Check, events: list[dict], start_ns: int, end_ns: int | None, *, inputs_known: bool) -> dict:
    observations = []
    for event in events:
        kind = event.get("kind")
        if kind == "gpio" and event.get("gpio") == check.gpio:
            observations.append(event)
        elif _is_runtime_reset(event) or (
            kind == "unknown" and event.get("gpio") in (None, check.gpio)
        ):
            observations.append({"at_ns": event["at_ns"], "level": "X"})
    status, detail = "unknown", "insufficient observations"
    if check.kind == "level" and observations and end_ns is not None:
        last = observations[-1]
        if type(last.get("level")) is int and last["level"] in (0, 1):
            status = "pass" if last["level"] == check.level else "fail"
            detail = "observed final level"
    elif check.kind == "quiet" and observations:
        known = [item["level"] for item in observations if type(item.get("level")) is int and item["level"] in (0, 1)]
        if len(set(known)) > 1:
            status, detail = "fail", "observed transition"
        elif end_ns is not None and observations[0]["at_ns"] == start_ns and len(known) == len(observations):
            status, detail = "pass", "no observed transition"
    elif check.kind == "pulse":
        start = None
        start_known = False
        uncertain = not observations or observations[0]["at_ns"] != start_ns
        saw_known = False
        inactive = False
        if observations and observations[0].get("level") == check.level:
            start = observations[0]["at_ns"]
            uncertain = True
        for item in observations:
            level = item.get("level")
            if type(level) is int and level in (0, 1):
                saw_known = True
                inactive |= level != check.level
            elif level != "Z" or saw_known:
                uncertain = True
        for previous, current in pairwise(observations):
            if start is not None and check.max_ns is not None and current["at_ns"] - start > check.max_ns:
                return {"kind": check.kind, "gpio": check.gpio, "status": "fail", "detail": "pulse exceeds maximum width"}
            if any(type(item.get("level")) is not int or item["level"] not in (0, 1) for item in (previous, current)):
                start = None
                continue
            if previous["level"] != check.level and current["level"] == check.level:
                start = current["at_ns"]
                start_known = True
            elif start is not None and previous["level"] == check.level and current["level"] != check.level:
                width = current["at_ns"] - start
                too_long = check.max_ns is not None and width > check.max_ns
                too_short = start_known and check.min_ns is not None and width < check.min_ns
                if too_long or too_short:
                    return {"kind": check.kind, "gpio": check.gpio, "status": "fail", "detail": "pulse width outside bounds"}
                if start_known:
                    status, detail = "pass", "observed pulse within bounds"
                start = None
        if end_ns is None:
            status, detail = "unknown", "incomplete pulse observation"
        elif start is not None:
            if check.max_ns is not None and end_ns - start > check.max_ns:
                status, detail = "fail", "pulse exceeds maximum width"
            else:
                status, detail = "unknown", "pulse has not completed"
        elif uncertain:
            status, detail = "unknown", "pulse observation contains unknown state"
        elif status != "pass" and inactive and inputs_known:
            status, detail = "fail", "no pulse observed"
    return {"kind": check.kind, "gpio": check.gpio, "status": status, "detail": detail}


def _serial_result(check: SerialCheck, serial: bytes, *, complete: bool = True) -> dict:
    key = "contains" if check.contains is not None else "excludes"
    text = check.contains if check.contains is not None else check.excludes
    if check.after_ns is not None:
        serial = serial.timed(check.after_ns) if hasattr(serial, "timed") else None
        if serial is None:
            return {"kind": "serial", key: text, "after_ns": check.after_ns,
                    "status": "unknown", "detail": "timed serial trace is not verified"}
    encoded = text.encode("ascii")
    if encoded in serial:
        status = "pass" if key == "contains" else "fail"
        detail = f'"{text}" found in serial output'
    elif not complete or check.after_ns is None and (
        not serial or any(serial.endswith(encoded[:length]) for length in range(1, len(encoded)))
    ):
        status, detail = "unknown", f'"{text}" may be incomplete in serial output'
    else:
        status = "fail" if key == "contains" else "pass"
        detail = f'"{text}" not found in serial output'
    return {"kind": "serial", key: text, **({"after_ns": check.after_ns} if check.after_ns is not None else {}),
            "status": status, "detail": detail}


def _pull_intervals(events: list[dict], pins: set[int], start_ns: int) -> dict[int, tuple[int, int | None]]:
    """Keep the first uncertainty reaching observation, or the last before it. None means still open."""
    intervals: dict[int, tuple[int, int | None]] = {}
    for event in events:
        gpio = event.get("gpio")
        if type(gpio) is not int or gpio not in pins:
            continue
        begin, end = intervals.get(gpio, (None, None))
        if event.get("kind") == "unknown" and event.get("reason") == "undriven_pull":
            if begin is None or (end is not None and end < start_ns):
                intervals[gpio] = (event["at_ns"], None)
        elif (begin is not None and end is None and event.get("kind") == "gpio"
              and type(event.get("level")) is int and event["level"] in (0, 1)):
            intervals[gpio] = (begin, event["at_ns"])
    return intervals


def complete_c6_evidence(evidence: object, end_ns: int) -> bool:
    return (isinstance(evidence, dict) and type(evidence.get("app_ns")) is int
            and type(evidence.get("terminal_ns")) is int
            and 0 <= evidence["app_ns"] < evidence["terminal_ns"] == end_ns)


def _unmodeled_c6_inputs(scenario: Scenario, events: list[dict]) -> set[int]:
    """A command echo confirms the external drive, not the route the chip reads."""
    pins = scenario.input_pins
    unknown = set()
    for event in events:
        gpio = event.get("gpio")
        if gpio not in pins:
            continue
        if event["kind"] == "unknown" or event.get("level") == "X":
            unknown.add(gpio)
        elif event["kind"] == "gpio" and event["at_ns"] < scenario.observe_from_ns:
            unknown.discard(gpio)
    return unknown


def evaluate(scenario: Scenario, events: list[dict], *, serial: bytes = b"",
             inconclusive_feedback: bool = False, restarted: bool = False, c6_evidence: dict | None = None,
             target: str | None = None) -> dict:
    valid_events = [
        event for event in events
        if type(event.get("at_ns")) is int and 0 <= event["at_ns"] < scenario.end_ns
    ]
    invalid = len(valid_events) != len(events)
    valid_events.sort(key=lambda event: event["at_ns"])
    unknown_inputs = set()
    if c6_evidence is not None:
        unknown_inputs = _unmodeled_c6_inputs(scenario, valid_events)
        valid_events = [event for event in valid_events if not event.get("boot")]
    start_ns = scenario.observe_from_ns
    pins = {check.gpio for check in scenario.checks if isinstance(check, Check)}
    pull_intervals = _pull_intervals(valid_events, pins, start_ns)
    preceding = [event for event in valid_events if event["at_ns"] < start_ns]
    window = [event for event in valid_events if event["at_ns"] >= start_ns]
    states: dict[int, dict] = {}
    feedback_states: dict[int, dict] = {}
    for event in preceding:
        if _is_runtime_reset(event):
            states.clear()
        elif event.get("kind") == "gpio" and type(event.get("gpio")) is int:
            states[event["gpio"]] = event
        elif event.get("kind") == "unknown" and type(event.get("gpio")) is int:
            states[event["gpio"]] = {**event, "kind": "gpio", "level": "X"}
        elif event.get("kind") == "feedback":
            feedback_states[event.get("gpio")] = event
    boundary_feedback = {
        event.get("gpio") for event in window
        if event.get("kind") == "feedback" and event["at_ns"] == start_ns
    }
    missing_feedback = any(
        str(link.input) not in scenario.pulls
        and link.input not in feedback_states
        and link.input not in boundary_feedback
        for link in scenario.feedback
    )
    for gpio, (begin, end) in pull_intervals.items():
        if begin < start_ns and (end is None or end >= start_ns):
            states[gpio] = {"kind": "gpio", "gpio": gpio, "level": "X", "at_ns": start_ns}
    initial = [{**event, "at_ns": start_ns} for event in states.values()]
    initial.extend(
        {**event, "at_ns": start_ns} for gpio, event in feedback_states.items()
        if gpio not in boundary_feedback
    )
    window = initial + window
    feedback_sources = {link.output for link in scenario.feedback}
    undriven_source = next((
        event for event in valid_events
        if event.get("kind") == "unknown" and event.get("reason") == "undriven_pull"
        and type(event.get("gpio")) is int and event["gpio"] in feedback_sources
    ), None)
    uncertain = (
        inconclusive_feedback or missing_feedback or undriven_source is not None
        or invalid
        or any(
            (event.get("kind") == "unknown" and event.get("gpio") is None)
            or event.get("kind") not in ("gpio", "input", "feedback", "reset", "uart", "unknown", "analog")
            for event in valid_events
        )
        or any(_is_runtime_reset(event) for event in window)
        or any(
            event.get("kind") == "feedback"
            and (type(event.get("level")) is not int or event["level"] not in (0, 1))
            for event in window
        )
    )
    # Input uncertainty prevents judging a missing response, but a modeled output
    # can still prove a wrong final level or an overlong pulse at the terminal time.
    terminal_known = c6_evidence is None or (not uncertain and not restarted
                                            and complete_c6_evidence(c6_evidence, scenario.end_ns))
    complete = terminal_known and not unknown_inputs
    checks = []
    for item in scenario.checks:
        if isinstance(item, Check):
            modeled = c6_evidence is None or not any(
                event.get("gpio") == item.gpio and (event["kind"] == "unknown" or event.get("level") == "X")
                for event in window
            )
            end_ns = scenario.end_ns if terminal_known and modeled else None
            result = _check_result(item, window, start_ns, end_ns, inputs_known=not unknown_inputs)
        else:
            result = _serial_result(item, serial, complete=complete)
        if c6_evidence is not None:
            stm32 = target == STM32F411_TARGET
            chip = "STM32F4" if stm32 else "ESP32-C6"
            result.update(c6_evidence=c6_evidence, limitations=STM32F4_LIMITATIONS if stm32 else C6_LIMITATIONS)
            if c6_evidence.get("app_ns") is None:
                result.update(status="unknown", detail=f"{chip} application execution was not observed")
            elif unknown_inputs and result["status"] != "fail":
                pins_text = ", ".join(format_pin(target, gpio) for gpio in sorted(unknown_inputs))
                result.update(status="unknown", detail=f"Unmodeled {chip} input route: {pins_text}")
            elif not complete and result["status"] != "fail":
                result.update(status="unknown", detail=f"Incomplete {chip} application or chip-time observations")
        checks.append(result)
    for check in checks:
        if restarted and check["kind"] == "serial" and check["status"] == "pass":
            check.update(status="unknown", detail=f'{check["detail"]}; the firmware restarted during the run')
        if check["status"] == "pass" and "gpio" in check and any(
            event.get("kind") == "unknown" and event.get("gpio") == check["gpio"]
            for event in window
        ):
            check.update(status="unknown", detail="unmodeled GPIO observation")
    if uncertain:
        for check in checks:
            if check["status"] == "pass":
                detail = "unmodeled or incomplete observations"
                if undriven_source is not None:
                    name = (format_pin(target, undriven_source["gpio"]) if is_port_named_target(target or "")
                            else f'GPIO {undriven_source["gpio"]}')
                    detail += (f'; undriven pull on feedback source {name}'
                               f' at {undriven_source["at_ns"]} ns')
                if check["kind"] == "serial":
                    detail = f'{check["detail"]}; {detail}'
                check.update(status="unknown", detail=detail)
    for check in checks:
        gpio = check.get("gpio")
        if gpio in pull_intervals:
            begin, end = pull_intervals[gpio]
            ending = f"{end} ns" if end is not None else f"end of run ({scenario.end_ns} ns)"
            note = " (ended before observation)" if end is not None and end < start_ns else ""
            name = format_pin(target, gpio) if is_port_named_target(target or "") else f"GPIO {gpio}"
            check["detail"] += f"; {name} uncertainty from undriven pull, {begin} ns to {ending}{note}"
    statuses = {check["status"] for check in checks}
    status = "fail" if "fail" in statuses else "unknown" if not checks or "unknown" in statuses else "pass"
    return {"status": status, "checks": checks}
