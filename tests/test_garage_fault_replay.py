import shutil
from types import SimpleNamespace

import pytest

from tracecad.circuits.garage.fault_replay import (
    _contact_checks,
    _pad_events,
    run_fault,
)
from tracecad.circuits.garage.model import GarageSettings
from tracecad.cli import example
from tracecad.cosim import FaultTimeline
from tracecad.pintrace import PinEvent, PinState, Producer, ResetEvent


def timeline():
    initial = {pin: PinState(drive="hiz", pull="none") for pin in ("25", "27", "32")}
    events = [
        PinEvent(t_ns=t, gpio=25, drive=drive, pull="none", source="rmt", timed_by="peripheral")
        for t, drive in ((500_000_000, "high"), (700_000_000, "low"),
                         (800_000_000, "high"), (900_000_000, "hiz"))
    ]
    return FaultTimeline(
        scenario_id="A7-dig", identity={"sha256": "a" * 64}, producer=Producer(
            backend="qemu", method="emulated-peripheral"),
        schedule="gpio25=H+125000000:reset=dig", start_ns=0, duration_ns=1_000_000_000,
        trigger_ns=500_000_000, action_ns=625_000_000, action_event_index=1,
        action_events_inside=0, channels={"door": 25, "light": 27, "lock": 32},
        initial={name: initial[str(pin)] for name, pin in {"door": 25, "light": 27, "lock": 32}.items()},
        initial_pins=initial, initial_sources=dict.fromkeys(initial), events=events,
        resets=[ResetEvent(t_ns=625_000_000, cause="reset", scope="digital", injected_by="test")],
        interventions=[], still_high=[], limitations=[],
    )


def test_pad_events_preserve_edges_and_driven_low():
    events = _pad_events(timeline())
    assert [event["level"] for event in events if event["pin"] == "25"] == ["Z", 1, 0, 1, "Z"]
    assert [event["time_s"] for event in events if event["pin"] == "25"] == [0, 0.5, 0.7, 0.8, 0.9]


def test_ambiguous_and_over_budget_events_are_refused():
    trace = timeline()
    trace.events.insert(0, trace.events[0].model_copy(update={"t_ns": 0}))
    with pytest.raises(ValueError, match="ambiguous"):
        _pad_events(trace)
    trace = timeline()
    trace.duration_ns = 60_000_000_001
    with pytest.raises(ValueError, match="budget"):
        _pad_events(trace)


def test_unnormalized_settings_are_unavailable():
    result = run_fault({}, {"scenario": "door", "fault": "none"}, timeline())
    assert result["status"] == "unavailable"


@pytest.mark.parametrize(
    "spans,expected",
    [
        ([(0.5, 1.0)], "release not observed"),
        ([(0.5, 0.75)], "did not release"),
        ([(0.5, 0.6), (0.8, 0.9)], "activated after fault"),
    ],
)
def test_contact_findings_use_full_intervals(spans, expected):
    run = SimpleNamespace(corner="nominal", time=[0, 1],
                          contact=lambda name: spans if name == "door" else [])
    result = _contact_checks([run], timeline())
    assert result["status"] == "fail"
    assert expected in result["detail"]


def test_floating_pad_pull_is_refused():
    trace = timeline()
    trace.initial_pins["25"] = PinState(drive="hiz", pull="up")
    with pytest.raises(ValueError, match="pulls"):
        _pad_events(trace)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_real_replay_reports_reactivation_and_reset():
    result = run_fault(example("garage-controller"), GarageSettings(scenario="door").model_dump(), timeline())
    assert result["status"] == "simulated", result
    assert set(result["solver"]) == {"nominal", "low", "high"}
    assert result["fault"]["action_ns"] == 625_000_000
    assert result["fault"]["resets"][0]["scope"] == "digital"
    check = next(check for check in result["checks"] if check["name"] == "Recorded fault contacts")
    assert check["status"] == "fail"
    assert "activated after fault" in check["detail"]
