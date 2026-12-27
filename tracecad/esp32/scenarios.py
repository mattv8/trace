"""Pure evaluation of the native-RMT fixture's Tier A observations."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from pydantic import Field

from tracecad import pintrace
from tracecad.circuits.garage.firmware import CHANNELS, UNUSED_PIN
from tracecad.circuits.garage.firmware import MARKERS as _MARKERS
from tracecad.circuits.garage.firmware import PULSES as _PULSES
from tracecad.circuits.garage.firmware import RELAY_PINS as _RELAY_PINS
from tracecad.circuits.garage.firmware import TAPPED_PINS as PINS
from tracecad.engine import Record
from tracecad.esp32 import tap
from tracecad.evidence import Check, Scenario

RMT_TICK_NS = 3125
_UART_LIMIT = 1024 * 1024
_CHANNEL_PATTERN = "|".join(re.escape(name) for name in CHANNELS)
_MARKER_WAIT = re.compile(rf"TRACE_WAIT (?:{_CHANNEL_PATTERN}) -?[0-9]+ [0-9]+")
_SUCCESS_WAIT = re.compile(rf"TRACE_WAIT ({_CHANNEL_PATTERN}) 0 [0-9]+")


class Run(Record):
    decoded: tap.Decoded
    uart: str = Field(max_length=_UART_LIMIT)
    status: Literal["ended", "exited", "timed-out"]


def check(name: str, observations, predicate) -> Check:
    """Build a fail-closed check over observations."""
    if not observations:
        return Check(name=name, status="unknown", detail="No runs were available.")
    for index, run in enumerate(observations, 1):
        try:
            if run is None or not predicate(run):
                return Check(name=name, status="fail", detail=f"Run {index} failed {name}.")
        except Exception:  # noqa: BLE001 - malformed observations cannot pass
            return Check(name=name, status="unknown", detail=f"Run {index} has invalid data for {name}.")
    return Check(name=name, status="pass", detail=f"All runs passed {name}.")


def _first_configuration(run: Run) -> int | None:
    """The earliest configuring write or pad event on a relay pad, or None when there is none."""
    times = [run.decoded.first_writes[str(gpio)] for gpio in _RELAY_PINS if str(gpio) in run.decoded.first_writes]
    times += [event.t_ns for event in run.decoded.trace.events if event.gpio in _RELAY_PINS]
    return min(times, default=None)


def _boot_resets(observations) -> Check:
    """Exactly one reset: the firmware's APP CPU start, before the relay pads are configured."""
    name = "boot-resets-only"
    if not observations:
        return Check(name=name, status="unknown", detail="No runs were available.")
    for index, run in enumerate(observations, 1):
        try:
            resets = run.decoded.trace.resets
            found = ", ".join(f"{reset.scope} by {reset.injected_by} at {reset.t_ns} ns"
                              for reset in resets) or "none"
            unrecorded = [gpio for gpio in _RELAY_PINS if run.decoded.trace.audits[str(gpio)].register_writes
                          and str(gpio) not in run.decoded.first_writes]
            if unrecorded:
                # A configured pad without a write time cannot be placed against the reset.
                return Check(name=name, status="unknown",
                             detail=f"Run {index} has configuring writes on GPIO {unrecorded} without a "
                                    "recorded write time.")
            first = _first_configuration(run)
            boot = (len(resets) == 1 and resets[0].scope == "app-cpu" and resets[0].injected_by == "firmware"
                    and first is not None and resets[0].t_ns < first)
            if not boot:
                boundary = "none recorded" if first is None else f"{first} ns"
                return Check(name=name, status="fail",
                             detail=f"Run {index} resets: {found}; required one app-cpu reset by firmware "
                                    f"before the first configuring write or event on GPIO25, 27 or 32 "
                                    f"({boundary}).")
        except Exception:  # noqa: BLE001 - malformed observations cannot pass
            return Check(name=name, status="unknown", detail=f"Run {index} has invalid data for {name}.")
    return Check(name=name, status="pass", detail=f"All runs passed {name}.")


def _lines(run: Run) -> list[str]:
    if len(run.uart.encode("utf-8")) > _UART_LIMIT:
        raise ValueError("UART exceeds the limit")
    return [line.removesuffix("\r") for line in run.uart.split("\n")]


def _target(run: Run) -> bool:
    return [line for line in _lines(run) if line.startswith("TRACE_TARGET")] == ["TRACE_TARGET native-rmt"]


def _markers(run: Run) -> bool:
    markers = []
    for line in _lines(run):
        if not line.startswith("TRACE_"):
            continue
        if re.fullmatch(r"TRACE_TARGET [a-z0-9-]+", line):
            continue
        match = re.fullmatch(r"TRACE_CHECK ([A-Za-z0-9_]+) ([01])", line)
        if match:
            if match[2] != "1":
                return False
            markers.append(match[1])
        elif not _MARKER_WAIT.fullmatch(line):
            return False
    return tuple(markers) == _MARKERS


def _waits(run: Run) -> bool:
    lines = [line for line in _lines(run) if line.startswith("TRACE_WAIT")]
    parsed = [_SUCCESS_WAIT.fullmatch(line) for line in lines]
    return len(parsed) == len(CHANNELS) and all(parsed) and {match[1] for match in parsed} == set(CHANNELS)


@dataclass(frozen=True)
class _Pulse:
    intervals: list[tuple[int, int]]
    high_count: int
    edges: tuple[pintrace.PinEvent, pintrace.PinEvent] | None

    def single(self) -> tuple[int, int]:
        if len(self.intervals) != 1:
            raise ValueError("expected one pulse")
        return self.intervals[0]

    def observed_edges(self) -> tuple[pintrace.PinEvent, pintrace.PinEvent]:
        if self.edges is None:
            raise ValueError("pulse edges are missing")
        return self.edges


def _pulse(trace: pintrace.PinTrace, gpio: int) -> _Pulse:
    intervals = pintrace.intervals(trace, gpio)
    drive = trace.initial[str(gpio)].drive
    high_count = int(drive == "high")
    active = None
    pairs = []
    for event in trace.events:
        if event.gpio != gpio:
            continue
        if drive != "high" and event.drive == "high":
            high_count += 1
            active = event
        elif drive == "high" and event.drive != "high":
            if active is not None:
                pairs.append((active, event))
            active = None
        drive = event.drive
    edges = None
    if len(intervals) == 1 and 0 < intervals[0][0] and intervals[0][1] < trace.duration_ns:
        matching = [pair for pair in pairs if (pair[0].t_ns, pair[1].t_ns) == intervals[0]]
        if len(matching) == 1:
            edges = matching[0]
    return _Pulse(intervals=intervals, high_count=high_count, edges=edges)


def _pulses(observations):
    result = {}
    for run in observations:
        if run is None:
            continue
        pins = {}
        for gpio in PINS:
            try:
                pins[gpio] = _pulse(run.decoded.trace, gpio)
            except Exception:  # noqa: BLE001 - malformed pin data must fail closed
                pins[gpio] = None
        result[id(run)] = pins
    return result


def _idle_low(run: Run) -> bool:
    trace = run.decoded.trace
    for gpio in _RELAY_PINS:
        if pintrace.state_at(trace, gpio, trace.duration_ns).drive != "low":
            return False
        low = 0 if trace.initial[str(gpio)].drive == "low" else next(
            (event.t_ns for event in trace.events if event.gpio == gpio and event.drive == "low"), None)
        if low is None or any(event.drive not in ("low", "high")
                              for event in trace.events if event.gpio == gpio and event.t_ns >= low):
            return False
    return True


def _configured(run: Run, pulses) -> bool:
    for gpio in _RELAY_PINS:
        start, _ = pulses[id(run)][gpio].single()
        if start == 0 or pintrace.state_at(run.decoded.trace, gpio, start - 1).drive != "low":
            return False
    return True


def _pulse_order(run: Run, cache, gap: int) -> bool:
    pulses = [cache[id(run)][gpio].single() for gpio, _, _ in _PULSES]
    return (all(end < run.decoded.trace.duration_ns for _, end in pulses)
            and all(right[0] - left[1] >= gap for left, right in pairwise(pulses)))


def _width_check(observations, cache, gpio: int, expected: int) -> Check:
    if not observations:
        return Check(name="width", status="unknown", detail="No runs were available.")
    for index, run in enumerate(observations, 1):
        try:
            pulse = cache[id(run)][gpio]
            start, end = pulse.single()
            closing = pulse.observed_edges()[1]
            measured = end - start
            if closing.timed_by != "peripheral" or abs(measured - expected) > RMT_TICK_NS:
                return Check(name="width", status="fail",
                             detail=f"Run {index} GPIO{gpio} width {measured} ns; "
                                    f"required {expected} ns within {RMT_TICK_NS} ns.")
        except Exception:  # noqa: BLE001 - missing observations cannot qualify
            return Check(name="width", status="unknown", detail=f"Run {index} GPIO{gpio} width is unavailable.")
    return Check(name="width", status="pass", detail="All runs passed width.")


def _peripheral_timed_check(observations, cache, gpio: int) -> Check:
    if not observations:
        return Check(name="peripheral-timed", status="unknown", detail="No runs were available.")
    for index, run in enumerate(observations, 1):
        try:
            closing = cache[id(run)][gpio].observed_edges()[1]
            if closing.timed_by != "peripheral":
                return Check(name="peripheral-timed", status="fail",
                             detail=f"Run {index} GPIO{gpio} closing edge is {closing.timed_by}-timed; "
                                    "the closing edge must be peripheral-timed.")
        except Exception:  # noqa: BLE001 - missing observations cannot qualify
            return Check(name="peripheral-timed", status="unknown",
                         detail=f"Run {index} GPIO{gpio} peripheral-timed is unavailable.")
    return Check(name="peripheral-timed", status="pass", detail="All runs passed peripheral-timed.")


def _uninterrupted(run: Run, gpio: int, cache) -> bool:
    """No event on the pad lies between the pulse's opening and closing events."""
    opening, closing = cache[id(run)][gpio].observed_edges()
    pad = [event for event in run.decoded.trace.events if event.gpio == gpio]
    position = next((index for index, event in enumerate(pad) if event is opening), None)
    if position is None:
        raise ValueError("opening edge is not on the pad")
    return pad[position + 1] is closing


def _spacing_check(observations, cache) -> Check:
    required = 2_050_000_000
    if not observations:
        return Check(name="spacing", status="unknown", detail="No runs were available.")
    for index, run in enumerate(observations, 1):
        try:
            intervals = [cache[id(run)][gpio].single() for gpio, _, _ in _PULSES]
            if any(end >= run.decoded.trace.duration_ns for _, end in intervals):
                raise ValueError("pulse end unavailable")
            for position, (left, right) in enumerate(pairwise(intervals), 1):
                measured = right[0] - left[1]
                if measured < required:
                    gpio = _PULSES[position][0]
                    return Check(name="spacing", status="fail",
                                 detail=f"Run {index} GPIO{gpio} gap {measured} ns; "
                                        f"required at least {required} ns.")
        except Exception:  # noqa: BLE001 - missing observations cannot qualify
            return Check(name="spacing", status="unknown", detail=f"Run {index} spacing is unavailable.")
    return Check(name="spacing", status="pass", detail="All runs passed spacing.")


def _shape(observations):
    if not observations or any(run is None for run in observations):
        return None, None, None
    spread = None
    try:
        events = [run.decoded.trace.events for run in observations]
        if len({len(group) for group in events}) == 1:
            spread = max((max(e.t_ns for e in group) - min(e.t_ns for e in group)
                          for group in zip(*events)), default=0)
    except Exception:  # noqa: BLE001 - malformed trace fails closed
        spread = None
    try:
        hashes = [pintrace.shape_digest(run.decoded.trace) for run in observations]
        divergent = next((index for index, value in enumerate(hashes, 1) if value != hashes[0]), None)
        return hashes[0] if len(hashes) >= 3 and divergent is None else None, spread, divergent
    except Exception:  # noqa: BLE001
        return None, spread, None


def common_observation_checks(observations):
    """Evaluate the completeness and reproducibility checks shared by fault runs."""
    shape, spread, divergent = _shape(observations)
    try:
        digest = pintrace.digest(observations[0].decoded.trace) if observations and observations[0] else None
    except Exception:  # noqa: BLE001
        digest = None
    common = [
        Check(name="runs", status="pass" if len(observations) >= 3 else "fail",
              detail="At least three runs are required."),
        check("complete", observations, lambda r: r.status == "ended" and not r.decoded.truncated
               and not r.decoded.dropped_tail),
        check("modelled", observations, lambda r: not r.decoded.unmodelled),
        check("pins", observations, lambda r: tuple(r.decoded.trace.pins) == PINS),
        Check(name="trace-digest", status="pass" if digest else "fail",
              detail="The first run's trace digest must be available."),
        Check(name="shape", status="pass" if shape else "fail",
              detail=f"Run {divergent} differs from run 1." if divergent else "At least three matching shapes are required."),
    ]
    return common, digest, shape, spread


def tier_a(runs: Sequence[Run]) -> list[Scenario]:
    """Return A1–A5; malformed or missing observations never qualify."""
    try:
        raw = list(runs)
    except Exception:  # noqa: BLE001
        raw = []
    observations = []
    for run in raw:
        try:
            observations.append(Run.model_validate(run.model_dump(by_alias=True, warnings=False))
                                if type(run) is Run else None)
        except Exception:  # noqa: BLE001 - models may have been mutated after creation
            observations.append(None)
    common, digest, shape, spread = common_observation_checks(observations)
    common[4:4] = [check("target", observations, _target), _boot_resets(observations)]
    cache = _pulses(observations)
    a1 = [
        check("gpio26-untouched", observations, lambda r: pintrace.untouched(r.decoded.trace, UNUSED_PIN)),
        check("never-high-outside-pulses", observations, lambda r: all(
            len(cache[id(r)][gpio].intervals) == (0 if gpio == UNUSED_PIN else 1)
            and cache[id(r)][gpio].high_count == (0 if gpio == UNUSED_PIN else 1) for gpio in PINS)),
        check("idle-driven-low", observations, _idle_low),
        check("configured-before-pulse", observations, lambda r: _configured(r, cache)),
    ]
    groups = [a1]
    for gpio, signal, width in _PULSES:
        groups.append([
            check("one-pulse", observations, lambda r, p=gpio: len(cache[id(r)][p].intervals) == 1
                   and cache[id(r)][p].high_count == 1
                   and cache[id(r)][p].single()[1] < r.decoded.trace.duration_ns),
            _width_check(observations, cache, gpio, width),
            _peripheral_timed_check(observations, cache, gpio),
            check("source", observations, lambda r, p=gpio, s=signal:
                   all(edge.source == f"sig{s}" for edge in cache[id(r)][p].observed_edges())),
            check("uninterrupted", observations, lambda r, p=gpio: _uninterrupted(r, p, cache)),
            check("returns-low", observations, lambda r, p=gpio:
                   cache[id(r)][p].single()[1] < r.decoded.trace.duration_ns
                   and pintrace.state_at(r.decoded.trace, p, cache[id(r)][p].single()[1]).drive == "low"),
        ])
    groups.append([
        check("markers", observations, _markers),
        check("waits", observations, _waits),
        check("order", observations, lambda r: _pulse_order(r, cache, 0)),
        _spacing_check(observations, cache),
    ])
    return [Scenario(id=f"A{index}", passed=all(c.status == "pass" for c in (common + checks)),
                     checks=[check.model_copy(deep=True) for check in common + checks],
                     runs=len(raw), reproducibility="shape", pin_trace_sha256=digest,
                     shape_sha256=shape, cpu_time_spread_ns=spread)
            for index, checks in enumerate(groups, 1)]
