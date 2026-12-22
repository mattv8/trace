"""Canonical fault schedules and conservative relay-closure observations."""

import re
from collections.abc import Sequence
from itertools import islice
from typing import Literal

from pydantic import Field, model_validator

from tracecad import evidence, pintrace
from tracecad.engine import Record
from tracecad.esp32 import scenarios, tap

_MAX_TIME = 60_000_000_000
_NUMBER = r"(?:0|[1-9][0-9]*)"


class TimeTrigger(Record):
    kind: Literal["time"] = "time"
    ns: int = Field(ge=0, le=_MAX_TIME)


class PadTrigger(Record):
    kind: Literal["pad"] = "pad"
    gpio: int = Field(ge=0, le=39)
    occurrence: int = Field(default=1, ge=1, le=16)
    offset_ns: int = Field(ge=0, le=_MAX_TIME)


class Stall(Record):
    kind: Literal["stall"] = "stall"
    cpu: Literal["pro", "app", "both"]


class Reset(Record):
    kind: Literal["reset"] = "reset"
    reset_kind: Literal["dig", "mwdt0-sys", "mwdt1-sys", "mwdt0-cpu",
                        "mwdt1-cpu", "rtcwdt-sys", "rtcwdt-rtc"]


class EnLow(Record):
    kind: Literal["en-low"] = "en-low"
    hold_ns: int = Field(ge=1, le=10_000_000_000)


class Brownout(Record):
    kind: Literal["brownout"] = "brownout"


class Poke(Record):
    kind: Literal["poke"] = "poke"
    target: str
    value: int

    @model_validator(mode="after")
    def _valid_target(self):
        match = re.fullmatch(r"(gpio\.(?:out|enable|out_sel)|rmt\.(?:idle_level|idle_enable|end_marker))\."
                             rf"({_NUMBER})", self.target)
        if match is None:
            raise ValueError("invalid poke target")
        target, index = match[1], int(match[2])
        maximum = 39 if target.startswith("gpio.") else 7
        value_max = 511 if target == "gpio.out_sel" else 0 if target == "rmt.end_marker" else 1
        if index > maximum or not 0 <= self.value <= value_max:
            raise ValueError("poke outside allowed range")
        return self


class AccessPoint(Record):
    kind: Literal["ap"] = "ap"
    state: Literal["off", "on"]


Action = Stall | Reset | EnLow | Brownout | Poke | AccessPoint


class Fault(Record):
    trigger: TimeTrigger | PadTrigger
    action: Action


def _entry(fault: Fault) -> str:
    trigger = fault.trigger
    if isinstance(trigger, TimeTrigger):
        start = f"t={trigger.ns}"
    else:
        occurrence = f"#{trigger.occurrence}" if trigger.occurrence != 1 else ""
        start = f"gpio{trigger.gpio}=H{occurrence}+{trigger.offset_ns}"
    action = fault.action
    if isinstance(action, Stall):
        text = f"stall={action.cpu}"
    elif isinstance(action, Reset):
        text = f"reset={action.reset_kind}"
    elif isinstance(action, EnLow):
        text = f"en-low={action.hold_ns}"
    elif isinstance(action, Brownout):
        text = "brownout"
    elif isinstance(action, Poke):
        text = f"poke={action.target}={action.value}"
    else:
        text = f"ap={action.state}"
    return f"{start}:{text}"


def encode(faults: Sequence[Fault]) -> str:
    """Encode a validated schedule without shell or machine-property delimiters."""
    if not isinstance(faults, Sequence) or isinstance(faults, (str, bytes)):
        raise ValueError("invalid fault schedule")  # noqa: TRY004 - schedule contract
    try:
        snapshot = list(islice(faults, 9))
        if len(snapshot) > 8 or any(type(item) is not Fault for item in snapshot):
            raise ValueError("invalid fault schedule")
        validated = [Fault.model_validate(item.model_dump(warnings=False)) for item in snapshot]
        return ";".join(_entry(item) for item in validated)
    except Exception as error:
        raise ValueError("invalid fault schedule") from error


def _parse_entry(text: str) -> Fault:
    trigger_text, action_text = text.split(":")
    match = re.fullmatch(rf"t=({_NUMBER})", trigger_text)
    if match:
        trigger = TimeTrigger(ns=int(match[1]))
    else:
        match = re.fullmatch(rf"gpio({_NUMBER})=H(?:#({_NUMBER}))?\+({_NUMBER})", trigger_text)
        if not match:
            raise ValueError("invalid trigger")
        trigger = PadTrigger(gpio=int(match[1]), occurrence=int(match[2] or "1"), offset_ns=int(match[3]))
    if action_text == "brownout":
        action = Brownout()
    elif match := re.fullmatch(r"stall=(pro|app|both)", action_text):
        action = Stall(cpu=match[1])
    elif match := re.fullmatch(r"reset=(dig|mwdt[01]-(?:sys|cpu)|rtcwdt-(?:sys|rtc))", action_text):
        action = Reset(reset_kind=match[1])
    elif match := re.fullmatch(rf"en-low=({_NUMBER})", action_text):
        action = EnLow(hold_ns=int(match[1]))
    elif match := re.fullmatch(rf"poke=([a-z_.0-9]+)=({_NUMBER})", action_text):
        action = Poke(target=match[1], value=int(match[2]))
    elif match := re.fullmatch(r"ap=(on|off)", action_text):
        action = AccessPoint(state=match[1])
    else:
        raise ValueError("invalid action")
    return Fault(trigger=trigger, action=action)


def parse(text: str) -> list[Fault]:
    if type(text) is not str:
        raise ValueError("invalid fault schedule")
    if not text:
        return []
    entries = text.split(";")
    if len(entries) > 8:
        raise ValueError("invalid fault schedule")
    try:
        faults = [_parse_entry(entry) for entry in entries]
        if encode(faults) != text:
            raise ValueError("noncanonical fault schedule")
        return faults
    except Exception as error:
        raise ValueError("invalid fault schedule") from error


def _matching_write(fault: Fault, mark: tap.FaultMark | None) -> tap.FaultWrite | None:
    if mark is None or not isinstance(fault.action, Poke):
        return None
    target, number = fault.action.target.rsplit(".", 1)
    field = target.split(".")[1] if target.startswith("gpio.") else "rmt"
    return next((write for write in mark.writes
                 if write.field == field and (field == "rmt" or write.gpio == int(number))), None)


def _description(fault: Fault) -> str:
    trigger = fault.trigger
    if isinstance(trigger, TimeTrigger):
        start = f"At {trigger.ns} ns"
    else:
        start = (f"After GPIO {trigger.gpio} becomes high for occurrence {trigger.occurrence}, "
                 f"wait {trigger.offset_ns} ns")
    action = fault.action
    if isinstance(action, Stall):
        detail = f"stall the {action.cpu} CPU"
    elif isinstance(action, Reset):
        detail = f"apply reset {action.reset_kind}"
    elif isinstance(action, EnLow):
        detail = f"hold EN low for {action.hold_ns} ns"
    elif isinstance(action, Brownout):
        detail = "assert brownout"
    elif isinstance(action, Poke):
        family, field, number = action.target.split(".")
        labels = {"out": "output", "enable": "output enable", "out_sel": "output selection",
                  "idle_level": "idle level", "idle_enable": "idle enable", "end_marker": "end marker"}
        target = f"GPIO {number}" if family == "gpio" else f"RMT channel {number}"
        detail = f"set {target} {labels[field]} to {action.value}"
    else:
        detail = f"turn the access point {action.state}"
    return f"{start}, {detail}."


def intervention(fault: Fault, index: int, *, image_sha256: str, mark: tap.FaultMark | None) -> evidence.Intervention:
    fault = Fault.model_validate(fault.model_dump(warnings=False))
    action = fault.action.kind
    fired = mark is not None and mark.index == index
    details = {"id": f"fault-{index}-{action}", "kind": "guest-state" if action == "poke" else "environment",
               "description": _description(fault)}
    if action == "poke":
        write = _matching_write(fault, mark if fired else None)
        details.update(image_sha256=image_sha256, count=int(fired),
                       confirmed_by=f"tap W GPIO{write.gpio} {write.field}" if write else None)
    return evidence.Intervention(**details)


class FaultRun(Record):
    decoded: tap.Decoded
    status: Literal["ended", "exited", "timed-out"]


def _validate_mark(trace: pintrace.PinTrace, mark: tap.FaultMark) -> None:
    before = mark.events_before
    end = before + mark.events_inside
    if (mark.t_ns > trace.duration_ns or end > len(trace.events)
            or (before and trace.events[before - 1].t_ns > mark.t_ns)
            or (before < len(trace.events) and trace.events[before].t_ns < mark.t_ns)
            or any(event.t_ns != mark.t_ns for event in trace.events[before:end])
            or mark.resets_inside > sum(reset.t_ns == mark.t_ns for reset in trace.resets)):
        raise ValueError("fault mark does not match trace")


_WATCHED = (25, 27, 32)
_POSSIBLE = " (pad state unknown)"


def _usable_name(name: object) -> bool:
    """A fault name must be text that cannot be mistaken for a possible closure's suffix."""
    return isinstance(name, str) and not name.endswith(_POSSIBLE)


def _closure_row(name: str, span: list, duration_ns: int) -> evidence.Closure:
    start, gpio, end, _, possible = span
    return evidence.Closure(fault=f"{name}{_POSSIBLE}" if possible else name, gpio=gpio,
                            closure_ns=None if end is None else end - start, window_ns=duration_ns - start)


def closures(trace: pintrace.PinTrace, *, name: str, trigger_gpio: int,
             mark: tap.FaultMark) -> list[evidence.Closure]:
    _validate_mark(trace, mark)
    if not _usable_name(name):
        raise ValueError("fault name is reserved for possible closures")
    gpios = {*_WATCHED, trigger_gpio}
    if not gpios.issubset(trace.pins):
        raise ValueError("missing pin")
    if any(trace.initial[str(gpio)].drive == "high" for gpio in gpios):
        raise ValueError("closure started before observation")
    active: dict[int, int | None] = {gpio: None for gpio in gpios}
    previous = {gpio: trace.initial[str(gpio)].drive for gpio in gpios}
    spans: list[list] = []  # [start_ns, gpio, end_ns or None, position, possible]
    begun = None
    for position, event in enumerate(trace.events):
        if position == mark.events_before:
            begun = dict(active)
        gpio = event.gpio
        if gpio not in active:
            continue
        if active[gpio] is None:
            if event.drive == "high":
                active[gpio] = len(spans)
                spans.append([event.t_ns, gpio, None, position, False])
            elif (event.drive == "unknown" and previous[gpio] in ("low", "hiz")
                  and position >= mark.events_before):
                active[gpio] = len(spans)
                spans.append([event.t_ns, gpio, None, position, True])
        elif event.drive in ("low", "hiz"):
            spans[active[gpio]][2] = event.t_ns
            active[gpio] = None
        previous[gpio] = event.drive
    if begun is None:
        begun = dict(active)
    first = begun[trigger_gpio]
    if first is None:
        raise ValueError("trigger closure unavailable")
    def start_order(index: int) -> tuple[int, int]:
        return spans[index][0], spans[index][1]

    open_at_begin = sorted((index for gpio, index in begun.items()
                            if index is not None and gpio != trigger_gpio and gpio in _WATCHED), key=start_order)
    later = sorted((index for index, span in enumerate(spans)
                    if span[1] in _WATCHED and span[3] >= mark.events_before), key=start_order)
    return [_closure_row(name, spans[index], trace.duration_ns)
            for index in [first, *open_at_begin, *later]]


def _trigger_matches(trace: pintrace.PinTrace, trigger: PadTrigger, mark: tap.FaultMark) -> bool:
    drive = trace.initial[str(trigger.gpio)].drive
    rises = []
    for event in trace.events[:mark.events_before]:
        if event.gpio == trigger.gpio:
            if drive != "high" and event.drive == "high":
                rises.append(event.t_ns)
            drive = event.drive
    return len(rises) >= trigger.occurrence and rises[trigger.occurrence - 1] + trigger.offset_ns == mark.t_ns


def _trigger_released_inside(gpio: int, trace: pintrace.PinTrace, mark: tap.FaultMark) -> bool:
    """While a closure is open on the trigger pad at begin, EN low must release it inside the pair."""
    open_closure = trace.initial[str(gpio)].drive == "high"
    for event in trace.events[:mark.events_before]:
        if event.gpio == gpio and event.drive in ("high", "low", "hiz"):
            open_closure = event.drive == "high"
    if not open_closure:
        return True
    end = mark.events_before + mark.events_inside
    for position in range(mark.events_before, len(trace.events)):
        event = trace.events[position]
        if event.gpio == gpio and event.drive in ("low", "hiz"):
            return position < end
    return False


def _action_observed(fault: Fault, mark: tap.FaultMark, trace: pintrace.PinTrace) -> bool:
    action = fault.action
    if isinstance(action, Reset):
        return bool(mark.resets)
    if isinstance(action, EnLow):
        released = [reset for reset in trace.resets if reset.t_ns == mark.t_ns + action.hold_ns]
        return (len(released) == 1 and released[0].cause == "POWERON" and released[0].scope == "power-on"
                and _trigger_released_inside(fault.trigger.gpio, trace, mark))
    if isinstance(action, Poke):
        return _matching_write(fault, mark) is not None
    return True


def scenario(scenario_id: str, name: str, fault: Fault, runs: Sequence[FaultRun]) -> evidence.Scenario:
    try:
        validated = Fault.model_validate(fault.model_dump(warnings=False)) if type(fault) is Fault else None
    except Exception:  # noqa: BLE001 - malformed fault cannot qualify
        validated = None
    if validated is not None and isinstance(validated.trigger, TimeTrigger):
        raise ValueError("time triggers are not accepted for fault scenarios")
    try:
        raw = list(runs)
    except Exception:  # noqa: BLE001
        raw = []
    normalized = []
    for run in raw:
        try:
            normalized.append(FaultRun.model_validate(run.model_dump(by_alias=True, warnings=False))
                              if type(run) is FaultRun else None)
        except Exception:  # noqa: BLE001
            normalized.append(None)
    common, digest, shape, spread = scenarios.common_observation_checks(normalized)
    fire_checks, pad_checks, trigger_checks, action_checks, observed = [], [], [], [], []
    for run in normalized:
        try:
            if run is None or validated is None:
                raise ValueError("missing observation")
            marks = run.decoded.faults
            if len(marks) != 1 or marks[0].index != 0:
                raise ValueError("missing fault mark")
            mark = marks[0]
            trace = run.decoded.trace
            _validate_mark(trace, mark)
            fire_checks.append(True)
        except Exception:  # noqa: BLE001
            fire_checks.append(False)
            pad_checks.append(None)
            trigger_checks.append(None)
            action_checks.append(None)
            observed.append(None)
            continue
        try:
            trigger_checks.append(_trigger_matches(trace, validated.trigger, mark))
        except Exception:  # noqa: BLE001
            trigger_checks.append(False)
        try:
            action_checks.append(_action_observed(validated, mark, trace))
        except Exception:  # noqa: BLE001 - unreadable action evidence cannot qualify
            action_checks.append(False)
        try:
            found = closures(trace, name=name, trigger_gpio=validated.trigger.gpio, mark=mark)
            pad_checks.append(True)
            observed.append(found)
        except Exception:  # noqa: BLE001
            pad_checks.append(False)
            observed.append(None)
    equal = bool(observed) and all(item is not None and item == observed[0] for item in observed)
    checks = [*common, evidence.Check(name="fault", status="pass" if validated and _usable_name(name) else "fail",
                                     detail="The declared fault must be valid."),
              scenarios.check("fired", fire_checks, lambda value: value is True),
              scenarios.check("trigger", trigger_checks, lambda value: value is True),
              scenarios.check("trigger-pad-high", pad_checks, lambda value: value is True),
              scenarios.check("action-observed", action_checks, lambda value: value is True)]
    checks.append(evidence.Check(name="closures-equal", status="pass" if equal else "fail",
                                 detail="Closure observations must agree across runs."))
    return evidence.Scenario(id=scenario_id, passed=all(item.status == "pass" for item in checks),
                             checks=checks, pin_trace_sha256=digest, runs=len(raw),
                             reproducibility="shape", shape_sha256=shape,
                             cpu_time_spread_ns=spread,
                             closures=observed[0] if observed and observed[0] is not None else [])
