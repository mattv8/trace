"""Convert recorded GPIO traces to circuit-simulator drive intervals."""

import math
import re
from collections.abc import Mapping, Sequence

from . import evidence, pintrace
from .engine import Record
from .evidence import StimulusInput
from .pintrace import PinEvent, PinState, PinTrace, Producer, ResetEvent

# Reset scope names from tracecad/esp32/tap.py: one CPU or both CPUs, which leave the pads as they are in this model.
CPU_RESET_SCOPES = ("pro-cpu", "app-cpu", "cpus")
_NS_PER_SECOND = 1_000_000_000
_LOW_LIMITATION = "Driven-low intervals are modelled as high impedance with the pull-down."


class Drive(Record):
    intervals: dict[str, list[tuple[float, float]]]
    pulse_ms: dict[str, float]
    limitations: list[str]


class FaultTimeline(Record):
    scenario_id: str
    identity: dict
    producer: Producer
    schedule: str
    start_ns: int
    duration_ns: int
    trigger_ns: int
    action_ns: int
    action_event_index: int
    action_events_inside: int
    channels: dict[str, int]
    initial: dict[str, PinState]
    initial_pins: dict[str, PinState]
    initial_sources: dict[str, str | None]
    events: list[PinEvent]
    resets: list[ResetEvent]
    interventions: list[evidence.Intervention]
    still_high: list[str]
    limitations: list[str]


def trace_identity(trace: PinTrace, declared: StimulusInput) -> dict:
    sha256 = pintrace.digest(trace)
    result = evidence.evaluate_stimulus("lab-stimulus", [declared])
    if declared.sha256 != sha256:
        raise ValueError(f"Declared sha256 does not match pin trace; gate blockers: {result.blockers}")
    if not result.passed:
        raise ValueError(f"Lab stimulus gate blocked: {result.blockers}")
    if declared.method != trace.producer.method:
        raise ValueError("Declared method does not match trace producer method.")
    if any(item not in declared.interventions for item in trace.interventions):
        raise ValueError("Trace contains an undeclared intervention.")
    return {"kind": "pin-trace", "method": declared.method, "sha256": sha256,
            "label": result.label, "steered": result.steered,
            "interventions": [item.id for item in declared.interventions]}


def _seconds_to_ns(value: float, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 60 or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite time between 0 and 60 seconds.")
    return round(value * _NS_PER_SECOND)


def _overlaps(interval: tuple[int, int], start: int, end: int) -> bool:
    return interval[0] < end and interval[1] > start


def _cpu_reset_limitation(resets: list[ResetEvent]) -> str:
    ordered = sorted(resets, key=lambda reset: reset.t_ns)
    note = "CPU resets do not reset the pads in this model."
    if len(ordered) == 1:
        reset = ordered[0]
        return f"A CPU reset ({reset.scope}) at {reset.t_ns} ns lies inside the window; {note}"
    described = ", ".join(f"{reset.scope} at {reset.t_ns} ns" for reset in ordered)
    return f"CPU resets ({described}) lie inside the window; {note}"


CO_SIMULATION_MAX_NS = 60_000_000_000


_FAULT_OBSERVATION_CHECKS = (
    "runs", "complete", "modelled", "pins", "trace-digest", "fault", "fired", "trigger",
    "trigger-pad-high", "action-observed", "sequence",
)


def fault_timeline(trace: PinTrace, declared: StimulusInput, scenario: evidence.Scenario, *,
                   command_s: float, channels: Mapping[str, int], relay_pins: Sequence[int],
                   trigger_pin: int, schedules: Mapping[str, str]) -> FaultTimeline:
    """Validate a selected recorded fault and retain its full remaining pin history."""
    from .esp32 import faults, tap

    trace = PinTrace.model_validate(trace.model_dump(by_alias=True))
    scenario = evidence.Scenario.model_validate(scenario.model_dump(by_alias=True))
    identity = trace_identity(trace, declared)
    if declared.method != "emulated-peripheral":
        raise ValueError("Fault replay requires emulated-peripheral evidence.")
    if trace.duration_ns > CO_SIMULATION_MAX_NS:
        raise ValueError("Fault trace exceeds the 60 s co-simulation bound.")
    schedule = schedules.get(scenario.id)
    if schedule is None or scenario.pin_trace_sha256 != identity["sha256"]:
        raise ValueError("Selected fault scenario does not name this trace.")
    if not evidence.MIN_FAULT_RUNS <= scenario.runs <= evidence.MAX_FAULT_RUNS:
        raise ValueError("Fault observation has an invalid run count.")
    for name in _FAULT_OBSERVATION_CHECKS:
        checks = [check for check in scenario.checks if check.name == name]
        if len(checks) != 1 or checks[0].status != "pass":
            raise ValueError(f"Fault observation check {name} is missing, ambiguous or not passing.")
    (fault,) = faults.parse(schedule)
    if not isinstance(fault.trigger, faults.PadTrigger) or (fault.trigger.gpio, fault.trigger.occurrence) != (trigger_pin, 1):
        raise ValueError("Unsupported fault trigger.")
    action = fault.action.kind
    matching = [item for item in declared.interventions if item.id.startswith(f"{scenario.id}-fault-")]
    expected_kind = "guest-state" if action == "poke" else "environment"
    if (len(matching) != 1 or matching[0].id != f"{scenario.id}-fault-0-{action}"
            or matching[0].kind != expected_kind):
        raise ValueError("Fault intervention is missing or ambiguous.")
    match = re.search(
        r" schedule=([^ ]+) observed_fault_ns=(0|[1-9][0-9]*)"
        r" fault_events_before=(0|[1-9][0-9]*) fault_events_inside=(0|[1-9][0-9]*)$",
        matching[0].description,
    )
    if not match or match.group(1) != schedule:
        raise ValueError("Fault schedule or observed action metadata is missing or invalid.")
    action_ns = int(match.group(2))
    before, inside = int(match.group(3)), int(match.group(4))
    mark = tap.FaultMark(index=0, t_ns=action_ns, events_before=before, events_inside=inside)
    faults._validate_mark(trace, mark)
    if len(set(channels.values())) != len(channels) or set(channels.values()) != set(relay_pins):
        raise ValueError("Channels must uniquely cover all fault relay GPIOs.")
    if any(gpio not in trace.pins for gpio in channels.values()):
        raise ValueError("A channel GPIO is missing from the trace.")
    trigger_events = [event for event in trace.events if event.gpio == trigger_pin]
    if trace.initial[str(trigger_pin)].drive == "high":
        raise ValueError(f"GPIO{trigger_pin} has no known first rising edge.")
    rising = next((event.t_ns for event in trigger_events if event.drive == "high"), None)
    if rising is None:
        raise ValueError(f"GPIO{trigger_pin} has no known first rising edge.")
    before_rise = [event for event in trigger_events if event.t_ns <= rising]
    if len({event.drive for event in before_rise if event.t_ns == rising}) != 1:
        raise ValueError(f"GPIO{trigger_pin} has ambiguous transitions at its first rising edge.")
    prior = [event for event in trigger_events if event.t_ns < rising]
    previous_drive = prior[-1].drive if prior else trace.initial[str(trigger_pin)].drive
    if previous_drive == "unknown":
        raise ValueError(f"GPIO{trigger_pin} is unknown before its first rising edge.")
    if not 0 <= action_ns - rising - fault.trigger.offset_ns <= faults._MAX_FIRE_LATENESS_NS \
            or action_ns >= trace.duration_ns:
        raise ValueError("Observed action time is inconsistent with the trigger schedule.")
    start = rising - _seconds_to_ns(command_s, "command_s")
    if start < 0:
        raise ValueError("Window start precedes trace time zero.")
    initial_pins = {gpio: state.model_copy() for gpio, state in trace.initial.items()}
    initial_sources = dict.fromkeys(initial_pins)
    for event in trace.events:
        if event.t_ns >= start:
            break
        initial_pins[str(event.gpio)] = PinState(drive=event.drive, pull=event.pull)
        initial_sources[str(event.gpio)] = event.source
    initial = {name: initial_pins[str(gpio)] for name, gpio in channels.items()}
    events = [event.model_copy(update={"t_ns": event.t_ns - start}) for event in trace.events
              if event.t_ns >= start]
    action_event_index = before - (len(trace.events) - len(events))
    if action_event_index < 0:
        raise ValueError("Fault event boundary precedes the replay window.")
    if any(state.drive == "unknown" or state.pull == "unknown" for state in initial.values()) or any(
            (event.drive == "unknown" or event.pull == "unknown") and event.gpio in channels.values()
            for event in events):
        raise ValueError("A relay pin has an unknown drive or pull in the fault window.")
    resets = [reset.model_copy(update={"t_ns": reset.t_ns - start}) for reset in trace.resets
              if reset.t_ns >= start]
    if any(reset.scope not in (*CPU_RESET_SCOPES, "digital", "power-on") for reset in resets):
        raise ValueError("A reset has an unknown scope in the fault window.")
    events_by_time = {}
    for index, event in enumerate(events):
        events_by_time.setdefault(event.t_ns, []).append((index, event))
    reset_counts = {}
    for reset in resets:
        reset_counts[reset.t_ns] = reset_counts.get(reset.t_ns, 0) + 1
    for reset in resets:
        coincident = events_by_time.get(reset.t_ns, [])
        if not coincident:
            continue
        owned = (isinstance(fault.action, faults.Reset) and reset.t_ns == action_ns - start
                 and reset.injected_by == "test" and reset_counts[reset.t_ns] == 1
                 and any(event.gpio in channels.values() for _, event in coincident)
                 and all(action_event_index <= index < action_event_index + inside
                         and (event.gpio not in channels.values() or event.drive in ("low", "hiz"))
                         for index, event in coincident))
        watchdog_owned = (
            isinstance(fault.action, faults.Stall)
            and trace.producer.backend == "qemu-esp32" and not trace.limitations
            and reset.t_ns > action_ns - start and reset.scope == "digital"
            and reset.cause in ("TG0WDT_SYS", "TG1WDT_SYS", "RTCWDT_SYS")
            and reset.injected_by == "firmware" and reset_counts[reset.t_ns] == 1
            and len({event.gpio for _, event in coincident}) == len(coincident)
            and any(event.gpio in channels.values() for _, event in coincident)
            and all(event.gpio in tap._RESET_PADS and event.source == "reset-pad"
                    and event.drive == "hiz" and event.pull == "none" and event.timed_by == "cpu"
                    for _, event in coincident)
        )
        if not (owned or watchdog_owned):
            raise ValueError("Reset and GPIO event ordering is ambiguous at the same timestamp.")
    still_high = [name for name, gpio in channels.items()
                  if pintrace.state_at(trace, gpio, trace.duration_ns).drive == "high"]
    return FaultTimeline(scenario_id=scenario.id, identity=identity, producer=trace.producer,
                         schedule=schedule, start_ns=start, duration_ns=trace.duration_ns - start,
                         trigger_ns=rising - start, action_ns=action_ns - start,
                         action_event_index=action_event_index, action_events_inside=inside,
                         channels=dict(channels), initial=initial,
                         initial_pins=initial_pins, initial_sources=initial_sources, events=events, resets=resets,
                         interventions=declared.interventions, still_high=still_high, limitations=trace.limitations)


def drive_from_trace(trace: PinTrace, scenario: str, command_s: float, lead_out_s: float, *,
                     channels: Mapping[str, int], scenarios: Sequence[str]) -> Drive:
    if trace.duration_ns > CO_SIMULATION_MAX_NS:
        raise ValueError(f"Co-simulation accepts pin traces of at most 60 s; this trace runs "
                         f"{trace.duration_ns / 1_000_000_000:g} s and is refused rather than cut.")
    if scenario not in scenarios:
        raise ValueError(f"Unsupported scenario: {scenario}")
    command_ns = _seconds_to_ns(command_s, "command_s")
    lead_ns = _seconds_to_ns(lead_out_s, "lead_out_s")
    for channel, gpio in channels.items():
        if gpio not in trace.pins:
            raise ValueError(f"Channel {channel} GPIO {gpio} is not listed in the trace.")
    scenario_gpio = channels[scenario]
    high = pintrace.intervals(trace, scenario_gpio)
    if not high:
        raise ValueError(f"Scenario {scenario} never goes high.")
    rising, falling = high[0]
    if rising == 0 and trace.initial[str(scenario_gpio)].drive == "high":
        raise ValueError(f"Scenario {scenario} begins high without a known rising edge.")
    if falling == trace.duration_ns and pintrace.state_at(trace, scenario_gpio, falling).drive == "high":
        raise ValueError(f"Scenario {scenario} is still high at the end of the trace.")
    window_start, window_end = rising - command_ns, falling + lead_ns
    if window_start < 0:
        raise ValueError("Window start precedes trace time zero.")
    if window_end > trace.duration_ns:
        raise ValueError("Window end exceeds trace duration.")
    inside = [reset for reset in trace.resets if window_start <= reset.t_ns < window_end]
    if any(reset.scope not in CPU_RESET_SCOPES for reset in inside):
        raise ValueError("A reset occurs inside the window.")
    if sum(_overlaps(interval, window_start, window_end) for interval in high) != 1:
        raise ValueError(f"Scenario {scenario} has multiple high intervals inside the window.")

    drives = {}
    limitations = list(trace.limitations)
    if inside:
        limitations.append(_cpu_reset_limitation(inside))
    for channel, gpio in channels.items():
        if any(_overlaps(interval, window_start, window_end) for interval in pintrace.intervals(trace, gpio, "unknown")):
            raise ValueError(f"Channel {channel} GPIO {gpio} is unknown inside the window.")
        if (_LOW_LIMITATION not in limitations
                and any(_overlaps(interval, window_start, window_end)
                        for interval in pintrace.intervals(trace, gpio, "low"))):
            limitations.append(_LOW_LIMITATION)
        drives[channel] = [
            ((max(start, window_start) - window_start) / _NS_PER_SECOND,
             (min(end, window_end) - window_start) / _NS_PER_SECOND)
            for start, end in pintrace.intervals(trace, gpio)
            if _overlaps((start, end), window_start, window_end)
        ]
    return Drive(intervals=drives, pulse_ms={scenario: (falling - rising) / 1_000_000}, limitations=limitations)
