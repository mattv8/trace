"""Canonical fault schedules and conservative relay-closure observations."""

import re
from collections.abc import Sequence
from itertools import islice
from typing import Literal, NamedTuple

from pydantic import Field, model_validator

from tracecad import evidence, pintrace
from tracecad.engine import Record
from tracecad.esp32 import scenarios, tap

_MAX_TIME = pintrace.MAX_DURATION_NS
# A scheduled time must fall inside the run, and no run ends later than the bound.
_MAX_TIMED_NS = _MAX_TIME - 1
_NUMBER = r"(?:0|[1-9][0-9]*)"
# The emulator's -icount shift, as the runner launches it. A busy CPU runs a timer at the first
# instruction boundary at or after its deadline, so the timer is up to 2**shift - 1 ns late.
_ICOUNT_SHIFT = 3
_MAX_FIRE_LATENESS_NS = 2**_ICOUNT_SHIFT - 1
# The emulator's scheduled-event device takes one entry per run; a run with two events is not something this version
# can make.
MAX_ENTRIES = 1


class TimeTrigger(Record):
    kind: Literal["time"] = "time"
    ns: int = Field(ge=1, le=_MAX_TIMED_NS)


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
                        "mwdt1-cpu", "rtcwdt-sys", "rtcwdt-rtc", "poweron"]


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


Action = Stall | Reset | Brownout | Poke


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
    elif isinstance(action, Brownout):
        text = "brownout"
    else:
        text = f"poke={action.target}={action.value}"
    return f"{start}:{text}"


def encode(faults: Sequence[Fault]) -> str:
    """Encode a validated schedule without shell or machine-property delimiters."""
    if not isinstance(faults, Sequence) or isinstance(faults, (str, bytes)):
        raise ValueError("invalid fault schedule")  # noqa: TRY004 - schedule contract
    try:
        snapshot = list(islice(faults, MAX_ENTRIES + 1))
        if len(snapshot) > MAX_ENTRIES or any(type(item) is not Fault for item in snapshot):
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
    elif match := re.fullmatch(r"reset=(dig|mwdt[01]-(?:sys|cpu)|rtcwdt-(?:sys|rtc)|poweron)", action_text):
        action = Reset(reset_kind=match[1])
    elif match := re.fullmatch(rf"poke=([a-z_.0-9]+)=({_NUMBER})", action_text):
        action = Poke(target=match[1], value=int(match[2]))
    else:
        raise ValueError("invalid action")
    return Fault(trigger=trigger, action=action)


def parse(text: str) -> list[Fault]:
    if type(text) is not str:
        raise ValueError("invalid fault schedule")
    if "en-low" in text:
        raise ValueError("the en-low action is retired: use reset=poweron")
    if not text:
        return []
    entries = text.split(";")
    if len(entries) > MAX_ENTRIES:
        raise ValueError("invalid fault schedule")
    try:
        faults = [_parse_entry(entry) for entry in entries]
        if encode(faults) != text:
            raise ValueError("noncanonical fault schedule")
        return faults
    except Exception as error:
        raise ValueError("invalid fault schedule") from error


# The matrix signal of each RMT channel: channel n drives signal RMT_SIGNAL_BASE + n (the fixture's pads 25, 27 and 32 are
# on signals 87, 88 and 89, and tools/esp32/qemu/README.md names channels 5 and 6 as signals 92 and 93).
RMT_SIGNAL_BASE = 87


def _matching_write(fault: Fault, mark: tap.FaultMark | None, *, profile=None) -> tap.FaultWrite | None:
    """The write that confirms a poke. A GPIO register write is on its own pad. A pulse generator write confirms only
    when its pad's selector named the channel's signal at the pair (the record is an audit of the routing, not proof)."""
    if mark is None or not isinstance(fault.action, Poke):
        return None
    target, number = fault.action.target.rsplit(".", 1)
    if target.startswith("rmt."):
        signal = f"sig{RMT_SIGNAL_BASE + int(number)}"
        allowed = None if profile is None else {pulse.gpio for pulse in profile.pulses
                                                 if pulse.channel == int(number)}
        return next((write for write in mark.writes if write.field == "rmt" and write.source == signal
                     and (allowed is None or write.gpio in allowed)), None)
    field = target.split(".")[1]
    return next((write for write in mark.writes if write.field == field and write.gpio == int(number)), None)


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
    elif isinstance(action, Brownout):
        detail = "assert brownout"
    else:
        family, field, number = action.target.split(".")
        labels = {"out": "output", "enable": "output enable", "out_sel": "output selection",
                  "idle_level": "idle level", "idle_enable": "idle enable", "end_marker": "end marker"}
        target = f"GPIO {number}" if family == "gpio" else f"RMT channel {number}"
        detail = f"set {target} {labels[field]} to {action.value}"
    return f"{start}, {detail}."


def intervention(fault: Fault, index: int, *, image_sha256: str, mark: tap.FaultMark | None,
                 profile=None) -> evidence.Intervention:
    fault = Fault.model_validate(fault.model_dump(warnings=False))
    action = fault.action.kind
    fired = mark is not None and mark.index == index
    details = {"id": f"fault-{index}-{action}", "kind": "guest-state" if action == "poke" else "environment",
               "description": _description(fault)}
    if action == "poke":
        write = _matching_write(fault, mark if fired else None, profile=profile)
        details.update(image_sha256=image_sha256, count=int(fired),
                       confirmed_by=f"tap W GPIO{write.gpio} {write.field}" if write else None)
    return evidence.Intervention(**details)


class FaultRun(Record):
    # None when the launch's tap was not observed: an absent observation, never a fabricated trace.
    decoded: tap.Decoded | None
    status: Literal["ended", "exited", "timed-out"]


def _validate_mark(trace: pintrace.PinTrace, mark: tap.FaultMark) -> None:
    before = mark.events_before
    end = before + mark.events_inside
    # A fault fires strictly inside the run: never at time zero, never at or after the bound.
    if (mark.t_ns <= 0 or mark.t_ns >= trace.duration_ns or end > len(trace.events)
            or (before and trace.events[before - 1].t_ns > mark.t_ns)
            or (before < len(trace.events) and trace.events[before].t_ns < mark.t_ns)
            or any(event.t_ns != mark.t_ns for event in trace.events[before:end])
            or mark.resets_inside > sum(reset.t_ns == mark.t_ns for reset in trace.resets)):
        raise ValueError("fault mark does not match trace")


_WATCHED = evidence.FAULT_RELAY_PINS
# The most closure rows one scenario may hold: the record's bound (lab_evidence.check_record_bounds).
CLOSURE_ROWS_LIMIT = evidence.CLOSURE_ROWS_LIMIT
_POSSIBLE = evidence.FAULT_UNKNOWN_SUFFIX


def _usable_name(name: object) -> bool:
    """A fault name must be text that cannot be mistaken for a possible closure's suffix."""
    return isinstance(name, str) and bool(name.strip()) and not name.endswith(_POSSIBLE)


def _closure_row(name: str, span: list, duration_ns: int) -> evidence.Closure:
    start, gpio, end, _, possible = span
    return evidence.Closure(fault=f"{name}{_POSSIBLE}" if possible else name, gpio=gpio,
                            closure_ns=None if end is None else end - start, window_ns=duration_ns - start)


def closures(trace: pintrace.PinTrace, *, name: str, trigger_gpio: int,
             mark: tap.FaultMark, watched_pins: Sequence[int] = _WATCHED) -> list[evidence.Closure]:
    _validate_mark(trace, mark)
    if not _usable_name(name):
        raise ValueError("fault name is reserved for possible closures")
    gpios = {*watched_pins, trigger_gpio}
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
                            if index is not None and gpio != trigger_gpio and gpio in watched_pins), key=start_order)
    later = sorted((index for index, span in enumerate(spans)
                    if span[1] in watched_pins and span[3] >= mark.events_before), key=start_order)
    return [_closure_row(name, spans[index], trace.duration_ns)
            for index in [first, *open_at_begin, *later]]


def _deadline_ns(trigger: TimeTrigger | PadTrigger, trace: pintrace.PinTrace, mark: tap.FaultMark) -> int:
    # The trace counts every rise to driven high; the fault device counts only firmware or peripheral rises.
    # They agree when no reset returns this pad to high before the counted rise. If an extra reset rise moves
    # the selected deadline earlier by more than 7 ns, trigger fails; a difference of at most 7 ns can pass.
    if isinstance(trigger, TimeTrigger):
        return trigger.ns
    drive = trace.initial[str(trigger.gpio)].drive
    rises = []
    for event in trace.events[:mark.events_before]:
        if event.gpio == trigger.gpio:
            if drive != "high" and event.drive == "high":
                rises.append(event.t_ns)
            drive = event.drive
    if len(rises) < trigger.occurrence:
        raise ValueError("trigger pad did not rise before the action")
    return rises[trigger.occurrence - 1] + trigger.offset_ns


def _check_fire_time(trigger: TimeTrigger | PadTrigger, trace: pintrace.PinTrace, mark: tap.FaultMark) -> None:
    """Raise unless the action fired at its deadline or at most _MAX_FIRE_LATENESS_NS after it."""
    deadline = _deadline_ns(trigger, trace, mark)
    late = mark.t_ns - deadline
    if not 0 <= late <= _MAX_FIRE_LATENESS_NS:
        raise ValueError(f"fired {late} ns after its deadline of {deadline} ns; "
                         f"allowed 0 to {_MAX_FIRE_LATENESS_NS} ns")


# The decoded record a reset kind produces, as the tap reports it: the scope mask and the cause
# each CPU reports. A None cause means that CPU keeps its previous cause, which is not checked.
_CPUS_AND_DIGITAL = 0x7
_PRO_CPU = 0x1
_APP_CPU = 0x2
_WHOLE_DOMAIN = 0xF  # also resets the RTC


class _ResetRecord(NamedTuple):
    mask: int
    pro_cause: str | None
    app_cause: str | None


_RESET_RECORDS = {
    "dig": _ResetRecord(_CPUS_AND_DIGITAL, "SW", "SW"),
    "mwdt0-sys": _ResetRecord(_CPUS_AND_DIGITAL, "TG0WDT_SYS", "TG0WDT_SYS"),
    "mwdt1-sys": _ResetRecord(_CPUS_AND_DIGITAL, "TG1WDT_SYS", "TG1WDT_SYS"),
    "mwdt0-cpu": _ResetRecord(_PRO_CPU, "TGWDT_CPU", None),
    "mwdt1-cpu": _ResetRecord(_APP_CPU, None, "TGWDT_CPU"),
    "rtcwdt-sys": _ResetRecord(_CPUS_AND_DIGITAL, "RTCWDT_SYS", "RTCWDT_SYS"),
    "rtcwdt-rtc": _ResetRecord(_WHOLE_DOMAIN, "RTCWDT_RTC", "RTCWDT_RTC"),
    # The enable pin's reset: the whole chip including the RTC, POWERON for both CPUs.
    "poweron": _ResetRecord(_WHOLE_DOMAIN, "POWERON", "POWERON"),
}


def _reset_matches(reset: tap.FaultReset, kind: str) -> bool:
    expected = _RESET_RECORDS[kind]
    return (reset.mask == expected.mask
            and expected.pro_cause in (None, reset.pro_cause)
            and expected.app_cause in (None, reset.app_cause))


def _action_observed(fault: Fault, mark: tap.FaultMark, *, profile=None) -> bool:
    action = fault.action
    if isinstance(action, Reset):
        return len(mark.resets) == 1 and _reset_matches(mark.resets[0], action.reset_kind)
    # A reset inside the pair belongs to a reset action and to nothing else: no other action can cause one.
    if mark.resets:
        return False
    if isinstance(action, Poke):
        return _matching_write(fault, mark, profile=profile) is not None
    return True


# What the action check's detail says: what the pair alone shows, and what the record inside it adds.
_ACTION_DETAIL = {
    "reset": "The pair alone shows the scheduler's boundaries. The reset record inside it, with the declared kind's scope "
             "and causes, is the action's evidence.",
    "poke": "The pair alone shows the scheduler's boundaries. A GPIO write inside it, on the declared pad, is the action's "
            "evidence; a pulse generator write is evidence only on a pad routed to the channel's signal at the pair.",
    "scheduler": "The pair alone shows the scheduler's boundaries: scheduler evidence, not an independent CPU halt, "
                 "or brown-out response measurement. A reset inside it contradicts the action.",
}


def _action_detail(action) -> str:
    if isinstance(action, Reset):
        return _ACTION_DETAIL["reset"]
    if isinstance(action, Poke):
        return _ACTION_DETAIL["poke"]
    return _ACTION_DETAIL["scheduler"]


def closures_agree(found_by_run: Sequence[Sequence[evidence.Closure] | None]) -> bool:
    """Whether every run gave a closure list and every list agrees with the first run's in length and, position by
    position, in fault name, pin, and whether the closure ended. Times are not compared. This does not establish
    ordering of resets and fault boundaries; the sequence check handles that."""
    if not found_by_run or any(found is None for found in found_by_run):
        return False
    first = found_by_run[0]
    return all(len(found) == len(first) and all(
        (a.fault, a.gpio, a.closure_ns is None) == (b.fault, b.gpio, b.closure_ns is None)
        for a, b in zip(found, first)) for found in found_by_run)


def _complete_observation(run: FaultRun | None) -> bool:
    """Whether a run's observation is the whole run: it ended, and its tap was read in full."""
    return run is not None and run.decoded is not None and run.status == "ended" and not (
        run.decoded.truncated or run.decoded.dropped_tail)


def _complete_check(runs: Sequence[FaultRun | None]) -> evidence.Check:
    """Every run ended and its tap was read in full. A run with no tap is not complete."""
    return evidence.Check(name="complete", status="pass" if runs and all(
        _complete_observation(run) for run in runs) else "fail",
        detail="Every run must end and have its tap read in full; a run with no tap is not complete.")


def _modelled_check(runs: Sequence[FaultRun | None]) -> evidence.Check:
    """An observed unmodelled write fails in any run. Without one, a run whose observation is incomplete, or missing,
    leaves the check unknown: the absence of a write is not shown by a tap that may be cut short."""
    detail = "An observed unmodelled write fails; without one, an incomplete or missing observation is unknown."
    if not runs:
        return evidence.Check(name="modelled", status="unknown", detail=detail)
    if any(run is not None and run.decoded is not None and run.decoded.unmodelled for run in runs):
        return evidence.Check(name="modelled", status="fail", detail=detail)
    if all(_complete_observation(run) for run in runs):
        return evidence.Check(name="modelled", status="pass", detail=detail)
    return evidence.Check(name="modelled", status="unknown", detail=detail)


def _sequences_agree(runs: Sequence[FaultRun | None]) -> bool:
    """Whether every run has its tap's fault sequence and every sequence equals the first run's, in order. Shape does
    not see where a reset or a boundary lies among the relay changes; the fault sequence does."""
    sequences = [run.decoded.sequence if run is not None and run.decoded is not None else None for run in runs]
    return bool(sequences) and all(
        item is not None and item.count("F0 begin") == 1 and item.count("F0 end") == 1
        and item.index("F0 begin") < item.index("F0 end") and item == sequences[0]
        for item in sequences)


def scenario(scenario_id: str, name: str, fault: Fault, runs: Sequence[FaultRun], *, profile=None) -> evidence.Scenario:
    """Evaluate decoder-produced runs; their sequence metadata is not independently reconstructed here."""
    try:
        validated = Fault.model_validate(fault.model_dump(warnings=False)) if type(fault) is Fault else None
    except Exception:  # noqa: BLE001 - malformed fault cannot qualify
        validated = None
    if validated is not None and isinstance(validated.trigger, TimeTrigger):
        raise ValueError("time triggers are not accepted for fault scenarios")
    digital_reset = bool(profile is not None and validated is not None and isinstance(validated.action, Reset)
                         and _RESET_RECORDS[validated.action.reset_kind].mask & _CPUS_AND_DIGITAL
                         == _CPUS_AND_DIGITAL)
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
    watched = _WATCHED if profile is None else tuple(pulse.gpio for pulse in profile.pulses)
    pins = scenarios.PINS if profile is None else scenarios._profile_pins(profile)
    common, digest, shape, spread = scenarios.common_observation_checks(normalized, pins=pins)
    common = [_modelled_check(normalized) if item.name == "modelled"
              else _complete_check(normalized) if item.name == "complete" else item for item in common]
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
            _check_fire_time(validated.trigger, trace, mark)
            trigger_checks.append(True)
        except Exception:  # noqa: BLE001 - a missed or mistimed firing cannot qualify
            trigger_checks.append(False)
        try:
            action_seen = _action_observed(validated, mark, profile=profile)
            if digital_reset:
                drives = {gpio: trace.initial[str(gpio)].drive for gpio in watched}
                for event in trace.events[:mark.events_before]:
                    if event.gpio in drives:
                        drives[event.gpio] = event.drive
                inside = trace.events[mark.events_before:mark.events_before + mark.events_inside]
                released = {event.gpio for event in inside if event.timed_by == "cpu" and (
                    (event.source == "reset-pad" and event.drive == "hiz" and event.pull == "none")
                    or (event.source == "reset-oe" and event.drive == "hiz" and event.pull in ("up", "down", "unknown"))
                    or (event.source == "hold" and event.drive == "unknown" and event.pull == "unknown"))}
                action_seen = action_seen and validated.trigger.gpio in released and all(
                    gpio in released for gpio, drive in drives.items() if drive == "high")
            action_checks.append(action_seen)
        except Exception:  # noqa: BLE001 - unreadable action evidence cannot qualify
            action_checks.append(False)
        try:
            found = closures(trace, name=name, trigger_gpio=validated.trigger.gpio, mark=mark, watched_pins=watched)
            pad_checks.append(True)
            observed.append(found)
        except Exception:  # noqa: BLE001
            pad_checks.append(False)
            observed.append(None)
    action_detail = _action_detail(validated.action) if validated else ""
    if digital_reset:
        action_detail += " A profile digital-domain reset must also release or make active pulse pads unknown."
    checks = [*common, evidence.Check(name="fault", status="pass" if validated and _usable_name(name) else "fail",
                                     detail="The declared fault must be valid."),
              scenarios.check("fired", fire_checks, lambda value: value is True),
              scenarios.check("trigger", trigger_checks, lambda value: value is True),
              scenarios.check("trigger-pad-high", pad_checks, lambda value: value is True).model_copy(
                  update={"detail": "The trigger pad must have an open closure, including an unknown pad state."}),
              scenarios.check("action-observed", action_checks, lambda value: value is True).model_copy(
                  update={"detail": action_detail})]
    checks.append(evidence.Check(name="closures-agree", status="pass" if closures_agree(observed) else "fail",
                                 detail="Closures must agree across runs in order, pin, name and whether they ended; "
                                        "the stored times are the first run's."))
    rows = len(observed[0]) if observed and observed[0] is not None else 0
    rows_fit = rows <= CLOSURE_ROWS_LIMIT
    checks.append(evidence.Check(name="closure-rows", status="pass" if rows_fit else "fail",
                                 detail=f"A record holds at most {CLOSURE_ROWS_LIMIT} closure rows per scenario; "
                                         f"the first run has {rows}."))
    checks.append(evidence.Check(name="sequence", status="pass" if _sequences_agree(normalized) else "fail",
                                 detail="The order of the fault's boundaries, resets and relay pin changes must agree "
                                        "across runs."))
    return evidence.Scenario(id=scenario_id, passed=all(item.status == "pass" for item in checks),
                             checks=checks, pin_trace_sha256=digest, runs=len(raw),
                             reproducibility="shape", shape_sha256=shape,
                             cpu_time_spread_ns=spread,
                             # A first run that did not end, or whose tap was cut short, publishes no rows.
                             closures=observed[0] if observed and observed[0] is not None
                             and _complete_observation(normalized[0]) and rows_fit else [])
