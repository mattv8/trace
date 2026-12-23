"""Experimental open-loop replay of a validated recorded fault."""

import math

from . import lab_garage as garage
from .cosim import FaultTimeline
from .lab_garage import solve_pads

_NS = 1_000_000_000
_MAX_EVENTS = 4096
_LEVELS = {"high": 1, "low": 0, "hiz": "Z"}


def _level(state) -> int | str:
    if state.drive == "hiz" and state.pull != "none":
        raise ValueError("Floating pads with internal pulls cannot be represented by this solver.")
    return _LEVELS[state.drive]


def _pad_events(timeline: FaultTimeline) -> list[dict]:
    if timeline.channels != dict(garage.CHANNEL_GPIO):
        raise ValueError("Fault relay mapping does not match the garage.")
    if not 0 < timeline.duration_ns <= 60 * _NS:
        raise ValueError("Fault replay duration is outside the solver budget.")
    pins = {str(gpio) for gpio in timeline.channels.values()}
    events = []
    for pin in sorted(pins, key=int):
        state = timeline.initial_pins[pin]
        events.append({"pin": pin, "time_s": 0.0, "level": _level(state)})
    last = 0
    seen = {(event["pin"], 0) for event in events}
    for event in timeline.events:
        if not last <= event.t_ns <= timeline.duration_ns:
            raise ValueError("Fault pin events are not ordered within the replay.")
        last = event.t_ns
        pin = str(event.gpio)
        if pin not in pins:
            continue
        key = (pin, event.t_ns)
        if key in seen:
            raise ValueError("Simultaneous transitions of one relay pad are ambiguous.")
        seen.add(key)
        events.append({"pin": pin, "time_s": event.t_ns / _NS, "level": _level(event)})
    if len(events) > _MAX_EVENTS:
        raise ValueError("Fault replay exceeds the solver event budget.")
    return sorted(events, key=lambda event: event["time_s"])


def _contact_checks(runs: list, timeline: FaultTimeline) -> dict:
    fault = timeline.action_ns / _NS
    relay = garage.PARTS["AQY212S"]
    release = garage._limit(relay["turn_off_time"].max) + 0.0005
    allowance = garage._limit(relay["turn_on_time"].max) + release
    failures = [f"{name} GPIO still high at end" for name in timeline.still_high]
    details = []
    for run in runs:
        for name in garage._CHANNELS:
            spans = run.contact(name)
            if spans and name != "door":
                failures.append(f"{run.corner}: unintended {name} contact closure")
            for start, end in spans:
                ended = end < run.time[-1]
                details.append(f"{run.corner} {name}: {start:.6f}–{end:.6f} s"
                               + ("" if ended else " (still closed at end)"))
                if not ended:
                    failures.append(f"{run.corner}: {name} release not observed")
                if end - start > garage._PULSE_SPEC_S[name] + allowance:
                    failures.append(f"{run.corner}: {name} contact pulse overlong")
            after = [start for start, _ in spans if start > fault]
            if after:
                failures.append(f"{run.corner}: {name} contact activated after fault at {after[0]:.6f} s")
            pin = timeline.channels[name]
            for event in timeline.events:
                if event.gpio != pin or event.drive == "high":
                    continue
                moment = event.t_ns / _NS
                for start, end in spans:
                    if start <= moment < end and end > moment + release:
                        failures.append(f"{run.corner}: {name} contact did not release within {release:.6f} s"
                                        f" of GPIO release at {moment:.6f} s")
    return {"name": "Recorded fault contacts", "status": "fail" if failures else "unknown",
            "detail": "; ".join(failures + details)[:4000] or "No contact closure observed; release cannot be assessed."}


def run_fault(design: dict, settings: dict, timeline: FaultTimeline) -> dict:
    """Replay a validated timeline without feeding circuit state back to firmware."""
    try:
        normalized = garage.GarageSettings.model_validate(settings).model_dump()
        if normalized != settings or settings["scenario"] != "door" or settings["fault"] != "none":
            raise ValueError("Fault replay requires normalized door settings without a circuit fault.")
        if not isinstance(timeline, FaultTimeline):
            raise TypeError("A validated fault timeline is required.")
        if not 0 <= timeline.trigger_ns <= timeline.action_ns < timeline.duration_ns:
            raise ValueError("Fault action timing is unavailable.")
        events = _pad_events(timeline)
        runs = []
        for corner in garage.CORNERS:
            data = solve_pads(design, settings, corner, events, timeline.duration_ns / _NS)
            time = data["time"]
            # With uic the first point is the first integration step after zero.
            if (len(time) < 2 or not 0 <= time[0] <= 5e-4
                    or not math.isclose(time[-1], timeline.duration_ns / _NS, abs_tol=1e-9)):
                raise ValueError("Solver did not cover the complete recorded window.")
            runs.append(garage._Run(corner, data, garage._parameters(design, settings, corner)))
        nominal = runs[0]
        indexes = garage._sample_indexes(nominal)
        checks = [
            garage._evaluate("Supply rail", garage._check_rail, runs, settings),
            garage._evaluate("Reset sequencing", garage._check_sequencing, runs, settings),
            garage._evaluate("Component stress", garage._check_stress, runs),
            garage._evaluate("Inactive outputs", garage._check_inactive, runs, settings,
                             {"door": garage._PULSE_SPEC_S["door"] * 1000}),
            garage._evaluate("Recorded fault contacts", _contact_checks, runs, timeline),
        ]
        if timeline.scenario_id == "A8":
            checks.append({"name": "Brownout response", "status": "unknown",
                           "detail": "The recorded fault does not model the physical brownout supply disturbance."})
        return {
            "status": "simulated", "engine": "ngspice", "axis": "ms",
            "solver": {run.corner: {"method": getattr(run.data, "method", "unknown"),
                                    "version": getattr(run.data, "version", "unknown")} for run in runs},
            "x": [nominal.time[index] * 1000 for index in indexes],
            "traces": garage._traces(nominal, indexes), "events": garage._events(nominal), "checks": checks,
            "stimulus": timeline.identity, "qualifying": False,
            "fault": {"scenario_id": timeline.scenario_id, "schedule": timeline.schedule,
                      "action_ns": timeline.action_ns, "trigger_ns": timeline.trigger_ns,
                      "start_ns": timeline.start_ns, "identity": timeline.identity,
                      "producer": timeline.producer.model_dump(),
                      "action_event_index": timeline.action_event_index,
                      "action_events_inside": timeline.action_events_inside,
                      "initial_pins": {pin: state.model_dump() for pin, state in timeline.initial_pins.items()},
                      "initial_sources": timeline.initial_sources,
                      "recorded_events": [event.model_dump() for event in timeline.events],
                      "interventions": [item.model_dump() for item in timeline.interventions],
                      "resets": [reset.model_dump() for reset in timeline.resets],
                      "still_high": timeline.still_high},
            "limitations": garage._limitations(settings, nominal.p) + timeline.limitations + [
                "Experimental open-loop replay; the emulator did not respond to the circuit. Not qualification.",
                "MCU running and reset sequencing describe the supply model, not the guest's recorded resets.",
                "Pad edges take 1 ns numerically. Driven low uses the same estimated resistance as driven high.",
                "Contact intervals ending at the trace boundary do not establish a release.",
            ],
        }
    except (garage.LabUnavailable, ValueError, KeyError, TypeError, AttributeError) as error:
        return garage._unavailable(settings, f"Fault replay unavailable: {error}")
