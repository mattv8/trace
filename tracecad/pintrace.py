"""Validated virtual GPIO traces and read helpers."""

import math
from itertools import groupby
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from .engine import Record
from .evidence import Intervention, Method, _json_loads
from .evidence import digest as evidence_digest

Drive = Literal["high", "low", "hiz", "unknown"]
Pull = Literal["none", "up", "down", "unknown"]
Gpio = Annotated[int, Field(ge=0, le=39)]
# The virtual-time bound of a pin trace and of a networked run. Tier A's launch and
# co-simulation keep their own 60 s limits.
MAX_DURATION_NS = 900_000_000_000
MAX_EVENTS = 10000
MAX_RESETS = 1024
MAX_INTERVENTIONS = 64
MAX_LIMITATIONS = 64
Time = Annotated[int, Field(ge=0, le=MAX_DURATION_NS)]
ResetScope = Literal["power-on", "digital", "pro-cpu", "app-cpu", "cpus"] | Annotated[str, Field(pattern=r"^mask-[0-9a-f]+$")]


class PinState(Record):
    drive: Drive
    pull: Pull


class PinEvent(PinState):
    t_ns: Time
    gpio: Gpio
    source: str
    timed_by: Literal["peripheral", "cpu"]


class ResetEvent(Record):
    t_ns: Time
    cause: str
    scope: ResetScope
    injected_by: Literal["firmware", "circuit", "test"]


class PinAudit(Record):
    register_writes: int = Field(ge=0)


class Producer(Record):
    backend: str
    method: Method


class Circuit(Record):
    design_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    settings: dict[str, Any]
    corner: str

    @field_validator("settings", mode="before")
    @classmethod
    def _json_settings(cls, value):
        def valid(item):
            if item is None or type(item) in (str, bool, int):
                return True
            if type(item) is float:
                return math.isfinite(item)
            if type(item) is list:
                return all(valid(element) for element in item)
            if type(item) is dict:
                return all(type(key) is str and valid(element) for key, element in item.items())
            return False

        if type(value) is not dict or not valid(value):
            raise ValueError("settings must contain finite JSON values and string keys")
        return value


class PinTrace(Record):
    schema_: Literal["trace.pin-trace/1"] = Field(alias="schema")
    time_base: Literal["virtual_ns"]
    producer: Producer
    duration_ns: Time
    pins: list[Gpio]
    initial: dict[str, PinState]
    events: list[PinEvent] = Field(max_length=MAX_EVENTS)
    resets: list[ResetEvent] = Field(max_length=MAX_RESETS)
    audits: dict[str, PinAudit]
    interventions: list[Intervention] = Field(max_length=MAX_INTERVENTIONS)
    circuit: Circuit | None
    limitations: list[str] = Field(max_length=MAX_LIMITATIONS)

    @model_validator(mode="after")
    def _validate_trace(self):
        pins = {str(pin) for pin in self.pins}
        if len(pins) != len(self.pins):
            raise ValueError("pins must be unique")
        if set(self.initial) != pins:
            raise ValueError("initial must cover exactly the listed pins")
        if not set(self.audits) <= pins:
            raise ValueError("audits must refer to listed pins")
        if any(str(event.gpio) not in pins for event in self.events):
            raise ValueError("events must refer to listed pins")
        if any(a.t_ns > b.t_ns for a, b in zip(self.events, self.events[1:])):
            raise ValueError("events must be sorted")
        if any(event.t_ns > self.duration_ns for event in (*self.events, *self.resets)):
            raise ValueError("events and resets must be within duration")
        if self.circuit is None and any(reset.injected_by == "circuit" for reset in self.resets):
            raise ValueError("circuit-injected reset requires circuit")
        return self


def digest(trace: PinTrace) -> str:
    return evidence_digest(trace)


def parse(text: str) -> PinTrace:
    return PinTrace.model_validate(_json_loads(text))


def shape_digest(trace: PinTrace) -> str:
    previous: dict[int, int] = {}
    events = []
    for event in trace.events:
        row = [event.gpio, event.drive, event.pull, event.source, event.timed_by]
        if event.timed_by == "peripheral":
            row.append(event.t_ns - previous.get(event.gpio, 0))
        previous[event.gpio] = event.t_ns
        events.append(row)
    high_widths = []
    for gpio in sorted(trace.pins):
        final_events = {event.t_ns: event for event in trace.events if event.gpio == gpio}
        widths = [
            end - start for start, end in intervals(trace, gpio)
            if end in final_events and final_events[end].drive != "high"
            and final_events[end].timed_by == "peripheral"
        ]
        high_widths.append([gpio, widths])
    return evidence_digest({
        "pins": trace.pins,
        "initial": {key: value.model_dump() for key, value in trace.initial.items()},
        "audits": {key: value.model_dump() for key, value in trace.audits.items()},
        "events": events,
        "resets": [[reset.cause, reset.scope, reset.injected_by] for reset in trace.resets],
        "high_widths": high_widths,
    })


def state_at(trace: PinTrace, gpio: int, t_ns: int) -> PinState:
    if not 0 <= t_ns <= trace.duration_ns:
        raise ValueError("time is outside trace duration")
    state = trace.initial[str(gpio)]
    for event in trace.events:
        if event.t_ns > t_ns:
            break
        if event.gpio == gpio:
            state = PinState(drive=event.drive, pull=event.pull)
    return PinState(drive=state.drive, pull=state.pull)


def intervals(trace: PinTrace, gpio: int, drive: str = "high") -> list[tuple[int, int]]:
    state = trace.initial[str(gpio)].drive
    start = 0 if state == drive else None
    result = []
    events = (event for event in trace.events if event.gpio == gpio)
    for timestamp, group in groupby(events, key=lambda event: event.t_ns):
        final = list(group)[-1].drive
        if state != drive and final == drive:
            start = timestamp
        elif state == drive and final != drive:
            if start is not None and start < timestamp:
                result.append((start, timestamp))
            start = None
        state = final
    if start is not None and start < trace.duration_ns:
        result.append((start, trace.duration_ns))
    return result


def untouched(trace: PinTrace, gpio: int) -> bool:
    if str(gpio) not in trace.initial:
        raise ValueError("gpio is not listed")
    audit = trace.audits.get(str(gpio))
    return audit is not None and audit.register_writes == 0 and not any(event.gpio == gpio for event in trace.events)
