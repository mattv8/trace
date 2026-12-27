"""Validated, portable acceptance contracts for classic ESP32 fixtures."""

import hashlib
import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_PROFILE_BYTES = 65_536
MAX_DURATION_NS = 12_000_000_000
MAX_PULSE_SPAN_NS = 10_000_000_000
TICK_NS = 3_125
# Exclude UART0, integrated flash connections, absent pads and input-only GPIOs.
OUTPUT_PINS = frozenset((0, 2, 4, 5, *range(12, 16), 18, 19, *range(21, 24), *range(25, 28), 32, 33))
Name = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]


class ProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Pulse(ProfileModel):
    name: Annotated[Name, Field(max_length=50)]
    gpio: int
    channel: Annotated[int, Field(ge=0, le=7)]
    width_ns: Annotated[int, Field(gt=0, le=MAX_DURATION_NS)]

    @property
    def signal(self) -> int:
        return 87 + self.channel

    @model_validator(mode="after")
    def validate_pulse(self):
        if self.gpio not in OUTPUT_PINS or self.width_ns % TICK_NS:
            raise ValueError("invalid pulse pin or width")
        return self


class FaultCase(ProfileModel):
    id: Name
    action: Annotated[str, Field(min_length=1, max_length=128)]


class AcceptanceProfile(ProfileModel):
    version: Literal[1]
    target: Literal["native-rmt"]
    sources: Annotated[tuple[str, ...], Field(min_length=1, max_length=16)]
    pulses: Annotated[tuple[Pulse, ...], Field(min_length=1, max_length=8)]
    unused_pins: Annotated[tuple[int, ...], Field(max_length=32)]
    markers: Annotated[tuple[Name, ...], Field(min_length=1, max_length=64)]
    min_gap_ns: Annotated[int, Field(gt=0, le=MAX_DURATION_NS)]
    divider: Literal[250]
    trigger_gpio: int
    trigger_offset_ns: Annotated[int, Field(gt=0, le=MAX_DURATION_NS)]
    faults: Annotated[tuple[FaultCase, ...], Field(min_length=1, max_length=18)]

    @field_validator("version", "divider", mode="before")
    @classmethod
    def integer_literals(cls, value):
        if type(value) is not int:
            raise ValueError("expected integer")
        return value

    @property
    def sha256(self) -> str:
        data = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(data.encode()).hexdigest()

    @property
    def trigger(self) -> str:
        return f"gpio{self.trigger_gpio}=H+{self.trigger_offset_ns}"

    @model_validator(mode="after")
    def validate_contract(self):
        from . import faults

        if "src/main.cpp" not in self.sources or len(set(self.sources)) != len(self.sources):
            raise ValueError("sources must uniquely include src/main.cpp")
        for source in self.sources:
            parts = source.split("/")
            if (len(source) > 255 or not re.fullmatch(r"[A-Za-z0-9_.+/-]+", source)
                    or len(parts) < 2 or parts[0] not in ("src", "include")
                    or any(part in ("", ".", "..", ".git", ".pio") for part in parts)
                    or (parts[0] == "include" and not source.endswith((".h", ".hh", ".hpp", ".hxx")))
                    or not source.endswith((".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"))):
                raise ValueError("invalid source path")
        for values in ([pulse.name for pulse in self.pulses], [pulse.gpio for pulse in self.pulses],
                       [pulse.channel for pulse in self.pulses], self.unused_pins,
                       [fault.id for fault in self.faults]):
            if len(set(values)) != len(values):
                raise ValueError("duplicate profile entry")
        pins = {pulse.gpio for pulse in self.pulses}
        if not set(self.unused_pins) <= OUTPUT_PINS or pins.intersection(self.unused_pins):
            raise ValueError("invalid unused pins")
        pulse = next((item for item in self.pulses if item.gpio == self.trigger_gpio), None)
        if pulse is None or self.trigger_offset_ns >= pulse.width_ns:
            raise ValueError("trigger must be inside a pulse")
        minimum_pulse_span_ns = sum(item.width_ns for item in self.pulses) + self.min_gap_ns * (len(self.pulses) - 1)
        if self.min_gap_ns % TICK_NS or self.trigger_offset_ns % TICK_NS or minimum_pulse_span_ns > MAX_PULSE_SPAN_NS:
            raise ValueError("invalid timing")
        pulse_scenario_ids = {"profile-idle", "profile-sequence", *(f"profile-pulse-{item.name}" for item in self.pulses)}
        for fault in self.faults:
            if fault.id in pulse_scenario_ids:
                raise ValueError("fault ID collides with a pulse scenario")
            if "-fault-" in fault.id:
                raise ValueError("fault ID contains reserved intervention delimiter")
            schedule = f"{self.trigger}:{fault.action}"
            parsed = faults.parse(schedule)
            if len(parsed) != 1:
                raise ValueError("expected one canonical fault")
            action = parsed[0].action
            if isinstance(action, faults.Poke):
                target, number = action.target.rsplit(".", 1)
                declared = pins if target.startswith("gpio.") else {item.channel for item in self.pulses}
                if int(number) not in declared:
                    raise ValueError("poke target is not a declared output")
                if target == "rmt.end_marker" and int(number) != pulse.channel:
                    raise ValueError("end marker requires the trigger channel")
        return self


def _distinct_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def parse_profile(data: bytes) -> AcceptanceProfile:
    if type(data) is not bytes or len(data) > MAX_PROFILE_BYTES:
        raise ValueError("invalid profile size or type")
    try:
        json.loads(data, object_pairs_hook=_distinct_keys, parse_constant=_reject_constant)
        return AcceptanceProfile.model_validate_json(data)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ValueError("invalid acceptance profile") from error
