import math

import pytest

from tracecad.lab_garage import run_garage

PULSES = {"door": 120.0, "light": 80.0, "lock": 60.0}
DEFAULTS = {
    "scenario": "startup", "voltage": 20.0, "usb_voltage": 5.0,
    "load_ma": 100.0, "tolerance_pct": 5.0, "temperature_c": 25.0,
    "fault": "none",
}


def run(**changes):
    return run_garage({}, DEFAULTS | changes, PULSES)


def trace(report, name):
    return next(item["values"] for item in report["traces"] if item["name"] == name)


@pytest.mark.parametrize("scenario", [
    "startup", "door", "light", "lock", "brownout", "reset", "sweep",
    "usb", "both", "crash",
])
def test_scenarios_produce_bounded_finite_reports(scenario):
    report = run(scenario=scenario)
    assert report["status"] == "partial"
    assert len(report["x"]) <= 1001
    assert all(math.isfinite(value) for value in report["x"])
    assert all(len(t["values"]) == len(report["x"]) for t in report["traces"])
    assert all(math.isfinite(value) for t in report["traces"] for value in t["values"])
    assert any(check["status"] == "unknown" for check in report["checks"])


@pytest.mark.parametrize("channel", ["door", "light", "lock"])
def test_command_only_closes_requested_channel_for_supplied_pulse(channel):
    report = run(scenario=channel)
    for other in PULSES:
        values = trace(report, f"{other.upper()} contact")
        assert max(values) == (1 if other == channel else 0)
    on_times = [x for x, v in zip(report["x"], trace(report, f"{channel.upper()} GPIO"), strict=True) if v]
    assert on_times and max(on_times) - min(on_times) <= PULSES[channel]


def test_faults_open_led_and_fuse_prevent_contact():
    assert max(trace(run(scenario="door", fault="open_led"), "DOOR contact")) == 0
    assert max(trace(run(scenario="door", fault="open_fuse"), "3V3")) == 0
    assert max(trace(run(scenario="door", fault="open_fuse"), "DOOR contact")) == 0


def test_brownout_and_reset_force_outputs_off_and_reboot():
    for scenario in ("brownout", "reset"):
        report = run(scenario=scenario)
        states = trace(report, "MCU running")
        assert 1 in states and 0 in states
        assert states[-1] == 1
        for index, running in enumerate(states):
            if not running:
                assert trace(report, "DOOR GPIO")[index] == 0


def test_usb_priority_load_and_dropout():
    usb = run(scenario="usb")
    both = run(scenario="both")
    assert max(trace(usb, "USB_3V3")) > 3
    assert max(trace(both, "BUCK selected")) == 1
    assert max(trace(run(scenario="usb", usb_voltage=0), "3V3")) == 0
    assert max(trace(run(scenario="usb", load_ma=1000), "3V3")) < max(trace(usb, "3V3"))


def test_pulse_draw_changes_power_and_crash_ends_output():
    door = run(scenario="door")
    assert max(trace(door, "Load current demand")) > 100
    assert min(trace(door, "3V3")) < max(trace(door, "3V3"))
    crash = run(scenario="crash")
    assert max(trace(crash, "DOOR GPIO")) > 0
    assert trace(crash, "DOOR GPIO")[-1] == 0
    assert trace(crash, "MCU running")[-1] == 0


def test_sweep_and_tolerance_affect_rails():
    report = run(scenario="sweep", voltage=30)
    assert report["axis"] == "V"
    assert report["x"][0] == 0 and report["x"][-1] == 30
    assert trace(report, "3V3")[0] == 0
    assert max(trace(run(tolerance_pct=20, temperature_c=80), "3V3")) != max(
        trace(run(tolerance_pct=0, temperature_c=25), "3V3")
    )


def test_zero_and_subsample_pulses():
    zero = run_garage({}, DEFAULTS | {"scenario": "door"}, PULSES | {"door": 0})
    short = run_garage({}, DEFAULTS | {"scenario": "door"}, PULSES | {"door": 0.01})
    assert max(trace(zero, "DOOR contact")) == 0
    assert max(trace(short, "DOOR contact")) == 1


def test_accessory_dropout_and_usb_fallback_on_open_fuse():
    assert max(trace(run(voltage=0), "3V3")) == 0
    report = run(scenario="both", fault="open_fuse")
    assert max(trace(report, "BUCK selected")) == 0
    assert max(trace(report, "3V3")) > 3


def test_solver_current_drives_power_and_contact(monkeypatch):
    import tracecad.lab_garage as garage

    monkeypatch.setattr(garage.shutil, "which", lambda _: "/ngspice")
    monkeypatch.setattr(garage.lab_bridge, "solve_led",
                        lambda x, volts, resistance: [4.0 if v else 0.0 for v in volts])
    report = run(scenario="door")
    assert max(trace(report, "DOOR LED current")) == 4.0
    assert max(trace(report, "Load current demand")) == 104.0
    assert max(trace(report, "DOOR contact")) == 1


def test_solver_failure_never_reports_contact_pass(monkeypatch):
    import tracecad.lab_garage as garage

    monkeypatch.setattr(garage.shutil, "which", lambda _: "/ngspice")
    monkeypatch.setattr(garage.lab_bridge, "solve_led", lambda *args: None)
    report = run(scenario="door")
    check = next(c for c in report["checks"] if c["name"] == "Modeled commanded contact")
    assert check["status"] == "unknown"


def test_independent_pulse_spec_and_interrupted_command():
    report = run(scenario="door")
    check = next(c for c in report["checks"] if c["name"] == "Command pulse width")
    assert check["status"] == "fail"
    report = run_garage({}, DEFAULTS | {"scenario": "reset"}, {"door": 500.0})
    gpio = trace(report, "DOOR GPIO")
    assert any(v for t, v in zip(report["x"], gpio, strict=True) if t < 200)
    assert not any(v for t, v in zip(report["x"], gpio, strict=True) if t >= 200)


@pytest.mark.parametrize(("channel", "width"), [("door", 250), ("light", 250), ("lock", 2200)])
def test_spec_pulse_width_and_other_outputs(channel, width):
    report = run_garage({}, DEFAULTS | {"scenario": channel}, PULSES | {channel: width})
    assert next(c for c in report["checks"] if c["name"] == "Command pulse width")["status"] == "pass"
    for other in set(PULSES) - {channel}:
        assert not any(trace(report, f"{other.upper()} GPIO"))
        assert not any(trace(report, f"{other.upper()} contact"))


@pytest.mark.parametrize("scenario", ["reset", "brownout"])
def test_interruption_during_command_cannot_reactivate(scenario):
    report = run_garage({}, DEFAULTS | {"scenario": scenario}, {"door": 500})
    for name in ("DOOR GPIO", "DOOR contact"):
        values = trace(report, name)
        assert any(v for t, v in zip(report["x"], values, strict=True) if t < 200)
        assert not any(v for t, v in zip(report["x"], values, strict=True) if t >= 200)


def test_sweep_never_calls_solver(monkeypatch):
    import tracecad.lab_garage as garage

    def unexpected(*args):
        pytest.fail("sweep called solver")

    monkeypatch.setattr(garage.lab_bridge, "solve_led", unexpected)
    run(scenario="sweep")


def test_unconverged_solver_is_unknown(monkeypatch):
    import tracecad.lab_garage as garage

    monkeypatch.setattr(garage.shutil, "which", lambda _: "/ngspice")
    calls = iter([4.0, 8.0, 4.0, 8.0])

    def oscillating_solver(x, volts, resistance):
        current = next(calls)
        return [current if v else 0.0 for v in volts]

    monkeypatch.setattr(garage.lab_bridge, "solve_led", oscillating_solver)
    report = run(scenario="door")
    assert "not converged" in report["engine"]
    assert next(c for c in report["checks"] if c["name"] == "Modeled commanded contact")["status"] == "unknown"
