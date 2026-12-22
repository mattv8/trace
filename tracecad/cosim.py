"""Convert recorded GPIO traces to circuit-simulator drive intervals."""

import hashlib
import math
from collections.abc import Mapping
from types import MappingProxyType

from . import evidence, lab_rmt, pintrace
from .engine import Record
from .evidence import StimulusInput
from .pintrace import PinTrace, ResetEvent

CHANNEL_GPIO: Mapping[str, int] = MappingProxyType(dict(lab_rmt.PINS))
TRACE_SCENARIOS = ("door", "light", "lock")
# Reset scope names from tracecad/esp32/tap.py: one CPU or both CPUs, which leave the pads as they are in this model.
CPU_RESET_SCOPES = ("pro-cpu", "app-cpu", "cpus")
_NS_PER_SECOND = 1_000_000_000
_LOW_LIMITATION = "Driven-low intervals are modelled as high impedance with the pull-down."


class Drive(Record):
    intervals: dict[str, list[tuple[float, float]]]
    pulse_ms: dict[str, float]
    limitations: list[str]


def capture_identity(data: bytes | None = None) -> dict:
    if data is None:
        data = lab_rmt.CAPTURE.read_bytes()
    return {"kind": "capture", "method": "calculation",
            "sha256": hashlib.sha256(data).hexdigest()}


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


def drive_from_trace(trace: PinTrace, scenario: str, command_s: float, lead_out_s: float) -> Drive:
    if trace.duration_ns > CO_SIMULATION_MAX_NS:
        raise ValueError(f"Co-simulation accepts pin traces of at most 60 s; this trace runs "
                         f"{trace.duration_ns / 1_000_000_000:g} s and is refused rather than cut.")
    if scenario not in TRACE_SCENARIOS:
        raise ValueError(f"Unsupported scenario: {scenario}")
    command_ns = _seconds_to_ns(command_s, "command_s")
    lead_ns = _seconds_to_ns(lead_out_s, "lead_out_s")
    for channel, gpio in CHANNEL_GPIO.items():
        if gpio not in trace.pins:
            raise ValueError(f"Channel {channel} GPIO {gpio} is not listed in the trace.")
    scenario_gpio = CHANNEL_GPIO[scenario]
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
    for channel, gpio in CHANNEL_GPIO.items():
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
