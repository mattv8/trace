"""The virtual-time limits: one bound for pin traces, the tap, the fault schedule and networked runs;
Tier A's launch and co-simulation keep their own 60 s limit."""

from pathlib import Path

import pytest

from tracecad import cosim, pintrace
from tracecad.circuits.garage.model import CHANNEL_GPIO, TRACE_SCENARIOS
from tracecad.esp32 import emulator, faults, netrun, tap

SECOND = 1_000_000_000
NETWORK_LIMIT = 900 * SECOND
TIER_A_LIMIT = 60 * SECOND


def trace_of(duration_ns):
    return pintrace.PinTrace.model_validate({
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "qemu-esp32", "method": "emulated-peripheral"},
        "duration_ns": duration_ns, "pins": [25, 26, 27, 32],
        "initial": {str(pin): {"drive": "low", "pull": "none"} for pin in (25, 26, 27, 32)},
        "events": [], "resets": [], "audits": {}, "interventions": [], "circuit": None, "limitations": [],
    })


def tap_text_with(event_ns):
    initial = [f"P 0 {gpio} X N none c" for gpio in range(40)]
    return "\n".join(["trace-tap 1", *initial, "R 0 f 1 1", f"P {event_ns} 25 H N sig87 p", ""])


def test_a_pin_trace_may_run_for_900_seconds_and_no_longer():
    assert trace_of(NETWORK_LIMIT).duration_ns == NETWORK_LIMIT
    with pytest.raises(ValueError):
        trace_of(NETWORK_LIMIT + 1)


def test_the_tap_decoder_accepts_an_event_at_800_seconds_of_a_900_second_run():
    decoded = tap.decode(tap_text_with(800 * SECOND), pins=(25, 26, 27, 32), duration_ns=NETWORK_LIMIT,
                         method="emulated-peripheral")
    assert decoded.trace.events[0].t_ns == 800 * SECOND
    with pytest.raises(ValueError):
        tap.decode(tap_text_with(800 * SECOND), pins=(25, 26, 27, 32), duration_ns=NETWORK_LIMIT + 1,
                   method="emulated-peripheral")


def test_the_networked_run_decoder_accepts_the_full_limit():
    decoded = tap.decode(tap_text_with(850 * SECOND), pins=(25, 26, 27, 32), duration_ns=NETWORK_LIMIT,
                         method="emulated-system")
    assert decoded.trace.duration_ns == NETWORK_LIMIT


def test_the_fault_schedule_accepts_a_time_below_the_limit_and_refuses_the_limit():
    # A timed trigger must be at least 1 ns and less than the bound: nothing fires at the bound.
    assert faults.TimeTrigger(ns=NETWORK_LIMIT - 1).ns == NETWORK_LIMIT - 1
    with pytest.raises(ValueError):
        faults.TimeTrigger(ns=NETWORK_LIMIT)
    with pytest.raises(ValueError):
        faults.TimeTrigger(ns=NETWORK_LIMIT + 1)


def test_a_networked_plan_accepts_a_900_second_bound_and_no_more():
    plan = netrun.Plan(scenario="hello", end_ns=NETWORK_LIMIT, ntp_silent=True, controls=(),
                       device_host="demo-sensor.local", ssid="x", manifest_target="demo-sensor")
    assert plan.end_ns == NETWORK_LIMIT
    with pytest.raises(ValueError):
        netrun.Plan(scenario="hello", end_ns=NETWORK_LIMIT + 1, ntp_silent=True, controls=(),
                    device_host="demo-sensor.local", ssid="x", manifest_target="demo-sensor")


def test_the_networked_wall_limit_for_900_seconds_is_1620_seconds():
    assert netrun.wall_limit_s(NETWORK_LIMIT) == 1620


def test_tier_a_launch_keeps_its_60_second_bound(tmp_path):
    assert emulator.Launch(workdir=Path(tmp_path), end_ns=TIER_A_LIMIT).end_ns == TIER_A_LIMIT
    with pytest.raises(ValueError):
        emulator.Launch(workdir=Path(tmp_path), end_ns=TIER_A_LIMIT + 1)


def test_co_simulation_refuses_a_trace_longer_than_60_seconds_with_a_clear_error():
    with pytest.raises(ValueError, match="60 s") as error:
        cosim.drive_from_trace(trace_of(120 * SECOND), "door", 0.5, 0.1, channels=CHANNEL_GPIO, scenarios=TRACE_SCENARIOS)
    assert "120" in str(error.value)


def test_co_simulation_accepts_a_60_second_trace_and_reaches_the_pulse_check():
    with pytest.raises(ValueError, match="never goes high"):
        cosim.drive_from_trace(trace_of(TIER_A_LIMIT), "door", 0.5, 0.1, channels=CHANNEL_GPIO, scenarios=TRACE_SCENARIOS)
