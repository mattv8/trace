import hashlib

import pytest

from tracecad import cosim, evidence, lab_rmt, pintrace
from tracecad.lab_garage import CHANNEL_GPIO, TRACE_SCENARIOS, capture_identity


def drive_from_trace(value, scenario, command_s, lead_out_s):
    return cosim.drive_from_trace(value, scenario, command_s, lead_out_s,
                                  channels=CHANNEL_GPIO, scenarios=TRACE_SCENARIOS)


def event(gpio, t_ns, drive):
    return {"gpio": gpio, "t_ns": t_ns, "drive": drive, "pull": "none",
            "source": "test", "timed_by": "peripheral"}


def trace(events=None, *, initial=None, resets=None, duration_ns=5_000_000_000, pins=None):
    pins = pins if pins is not None else [25, 27, 32]
    return pintrace.PinTrace.model_validate({
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "test", "method": "emulated-peripheral"},
        "duration_ns": duration_ns, "pins": pins,
        "initial": {str(pin): {"drive": (initial or {}).get(pin, "hiz"), "pull": "none"} for pin in pins},
        "events": sorted(events or [], key=lambda item: item["t_ns"]),
        "resets": resets or [], "audits": {}, "interventions": [], "circuit": None, "limitations": [],
    })


def pulse(gpio=25, start=1_000_000_000, end=1_250_000_000):
    return [event(gpio, start, "high"), event(gpio, end, "hiz")]


def test_door_alignment_and_other_channels_clipped_to_window():
    events = pulse() + pulse(27, 1_100_000_000, 1_200_000_000)
    events += pulse(32, 2_000_000_000, 2_100_000_000)
    drive = drive_from_trace(trace(events), "door", 0.5, 0.25)
    assert drive.intervals == {"door": [(0.5, 0.75)], "light": [(0.6, 0.7)], "lock": []}
    assert drive.pulse_ms == {"door": 250.0}
    assert drive.limitations == []


def test_lock_pulse_width_exact():
    drive = drive_from_trace(trace(pulse(32, 1_000_000_000, 3_200_000_000)), "lock", 0.5, 0.1)
    assert drive.pulse_ms == {"lock": 2200.0}
    assert drive.intervals["lock"] == [(0.5, 2.7)]


@pytest.mark.parametrize("scenario,trace_value,command,lead,reason", [
    ("other", trace(pulse()), 0.5, 0.2, "scenario"),
    ("door", trace(pulse(), pins=[25, 27]), 0.5, 0.2, "32"),
    ("light", trace(pulse()), 0.5, 0.2, "high"),
    ("door", trace(pulse()), 1.5, 0.2, "start"),
    ("door", trace(pulse(), duration_ns=1_300_000_000), 0.5, 0.2, "end"),
    ("door", trace(pulse(), initial={27: "unknown"}), 0.5, 0.2, "unknown"),
    ("door", trace(pulse(), resets=[{"t_ns": 1_100_000_000, "cause": "reset", "scope": "digital", "injected_by": "test"}]),
     0.5, 0.2, "reset"),
    ("door", trace(pulse() + pulse(25, 1_300_000_000, 1_400_000_000)), 0.5, 0.2, "multiple"),
    ("door", trace([event(25, 1_000_000_000, "high")]), 0.5, 0.0, "high"),
])
def test_invalid_trace_conditions_raise(scenario, trace_value, command, lead, reason):
    with pytest.raises(ValueError, match=reason):
        drive_from_trace(trace_value, scenario, command, lead)


def test_unknown_after_window_does_not_block():
    value = trace(pulse() + [event(27, 1_500_000_000, "unknown")])
    assert drive_from_trace(value, "door", 0.5, 0.1).pulse_ms == {"door": 250.0}


def test_low_in_window_adds_limitation():
    value = trace(pulse() + [event(27, 900_000_000, "low"), event(27, 1_100_000_000, "hiz")])
    drive = drive_from_trace(value, "door", 0.5, 0.1)
    assert "Driven-low intervals are modelled as high impedance with the pull-down." in drive.limitations


def test_capture_identity_uses_file_bytes():
    assert capture_identity() == {
        "kind": "capture", "method": "calculation", "sha256": hashlib.sha256(lab_rmt.CAPTURE.read_bytes()).hexdigest(),
    }


def test_capture_identity_accepts_exact_byte_snapshot():
    data = b"synthetic capture bytes"
    assert capture_identity(data) == {
        "kind": "capture", "method": "calculation", "sha256": hashlib.sha256(data).hexdigest(),
    }


def test_trace_identity_and_mismatch_and_mock():
    value = trace(pulse())
    sha = pintrace.digest(value)
    declared = evidence.StimulusInput(method="emulated-peripheral", sha256=sha, interventions=[])
    identity = cosim.trace_identity(value, declared)
    assert identity["kind"] == "pin-trace" and identity["sha256"] == sha
    assert identity["method"] == "emulated-peripheral" and not identity["steered"]
    with pytest.raises(ValueError, match="sha256"):
        cosim.trace_identity(value, evidence.StimulusInput(method="calculation", sha256="a" * 64, interventions=[]))
    with pytest.raises(ValueError, match="mock"):
        cosim.trace_identity(value, evidence.StimulusInput(method="mock", sha256=sha, interventions=[]))


def test_steered_trace_identity():
    value = trace(pulse())
    item = evidence.Intervention(id="auth", kind="guest-state", description="override",
                                 image_sha256="a" * 64, count=1, confirmed_by="observer")
    declared = evidence.StimulusInput(method="emulated-peripheral", sha256=pintrace.digest(value), interventions=[item])
    identity = cosim.trace_identity(value, declared)
    assert identity["steered"] and identity["interventions"] == ["auth"]
    assert evidence.STEERED_LABEL in identity["label"]


def test_extreme_time_raises_value_error():
    with pytest.raises(ValueError, match="command_s"):
        drive_from_trace(trace(pulse()), "door", 1e308, 0.1)


def test_initial_high_is_not_a_rising_edge():
    value = trace([event(25, 250_000_000, "hiz")], initial={25: "high"})
    with pytest.raises(ValueError, match="rising edge"):
        drive_from_trace(value, "door", 0.0, 0.1)


def test_rising_event_at_zero_is_an_edge():
    value = trace([event(25, 0, "high"), event(25, 250_000_000, "hiz")])
    assert drive_from_trace(value, "door", 0.0, 0.1).pulse_ms == {"door": 250.0}


def test_undeclared_trace_intervention_is_rejected():
    value = trace(pulse())
    intervention = evidence.Intervention(id="auth", kind="guest-state", description="override",
                                         image_sha256="a" * 64, count=1, confirmed_by="observer")
    value.interventions.append(intervention)
    declared = evidence.StimulusInput(method="emulated-peripheral", sha256=pintrace.digest(value), interventions=[])
    with pytest.raises(ValueError, match="intervention"):
        cosim.trace_identity(value, declared)


def test_trace_intervention_must_match_all_fields():
    value = trace(pulse())
    intervention = evidence.Intervention(id="auth", kind="guest-state", description="override",
                                         image_sha256="a" * 64, count=1, confirmed_by="observer")
    value.interventions.append(intervention)
    declared = evidence.StimulusInput(method="emulated-peripheral", sha256=pintrace.digest(value),
                                      interventions=[intervention.model_copy(update={"count": 2})])
    with pytest.raises(ValueError, match="intervention"):
        cosim.trace_identity(value, declared)
    declared.interventions = [intervention.model_copy()]
    assert cosim.trace_identity(value, declared)["steered"]


def test_trace_method_disagreement_is_rejected():
    value = trace(pulse())
    declared = evidence.StimulusInput(method="calculation", sha256=pintrace.digest(value), interventions=[])
    with pytest.raises(ValueError, match="method"):
        cosim.trace_identity(value, declared)


@pytest.mark.parametrize("start,end,expected", [
    (400_000_000, 600_000_000, [(0.0, 0.1)]),
    (1_400_000_000, 1_600_000_000, [(0.9, 1.0)]),
    (300_000_000, 500_000_000, []),
    (1_500_000_000, 1_600_000_000, []),
])
def test_light_pulse_clipped_to_half_open_window(start, end, expected):
    value = trace(pulse() + pulse(27, start, end))
    assert drive_from_trace(value, "door", 0.5, 0.25).intervals["light"] == expected


def test_low_starting_before_window_is_reported():
    value = trace(pulse() + [event(27, 400_000_000, "low"), event(27, 600_000_000, "hiz")])
    assert "Driven-low intervals are modelled as high impedance with the pull-down." in (
        drive_from_trace(value, "door", 0.5, 0.25).limitations
    )


@pytest.mark.parametrize("time,blocked", [(500_000_000, True), (1_500_000_000, False)])
def test_reset_at_window_boundaries(time, blocked):
    value = trace(pulse(), resets=[{"t_ns": time, "cause": "reset", "scope": "digital", "injected_by": "test"}])
    if blocked:
        with pytest.raises(ValueError, match="reset"):
            drive_from_trace(value, "door", 0.5, 0.25)
    else:
        assert drive_from_trace(value, "door", 0.5, 0.25).pulse_ms == {"door": 250.0}


def reset(t_ns, scope, injected_by="firmware"):
    return {"t_ns": t_ns, "cause": "SW_CPU", "scope": scope, "injected_by": injected_by}


def cpu_limitations(drive):
    return [item for item in drive.limitations if "CPU reset" in item]


@pytest.mark.parametrize("scope", ["pro-cpu", "app-cpu", "cpus"])
def test_cpu_reset_inside_window_is_accepted_with_limitation(scope):
    value = trace(pulse(), resets=[reset(500_000_000, scope)])
    drive = drive_from_trace(value, "door", 0.5, 0.25)
    assert drive.pulse_ms == {"door": 250.0}
    assert cpu_limitations(drive) == [
        (f"A CPU reset ({scope}) at 500000000 ns lies inside the window; "
         "CPU resets do not reset the pads in this model.")]


@pytest.mark.parametrize("scope", ["digital", "power-on", "mask-5"])
def test_non_cpu_reset_inside_window_is_refused(scope):
    value = trace(pulse(), resets=[reset(500_000_000, scope)])
    with pytest.raises(ValueError, match="A reset occurs inside the window."):
        drive_from_trace(value, "door", 0.5, 0.25)


def test_cpu_reset_with_digital_reset_inside_window_is_refused():
    value = trace(pulse(), resets=[reset(500_000_000, "app-cpu"), reset(600_000_000, "digital")])
    with pytest.raises(ValueError, match="A reset occurs inside the window."):
        drive_from_trace(value, "door", 0.5, 0.25)


def test_two_cpu_resets_inside_window_share_one_limitation():
    value = trace(pulse(), resets=[reset(600_000_000, "app-cpu"), reset(500_000_000, "pro-cpu")])
    drive = drive_from_trace(value, "door", 0.5, 0.25)
    assert cpu_limitations(drive) == [
        ("CPU resets (pro-cpu at 500000000 ns, app-cpu at 600000000 ns) lie inside the window; "
         "CPU resets do not reset the pads in this model.")]


@pytest.mark.parametrize("time", [1_500_000_000, 100_000_000])
def test_cpu_reset_outside_window_adds_no_limitation(time):
    value = trace(pulse(), resets=[reset(time, "app-cpu")])
    assert cpu_limitations(drive_from_trace(value, "door", 0.5, 0.25)) == []


def test_unknown_beginning_at_window_end_is_accepted():
    value = trace(pulse() + [event(27, 1_500_000_000, "unknown")])
    assert drive_from_trace(value, "door", 0.5, 0.25).pulse_ms == {"door": 250.0}


def test_unknown_spanning_window_start_is_rejected():
    value = trace(pulse() + [event(27, 400_000_000, "unknown"), event(27, 600_000_000, "hiz")])
    with pytest.raises(ValueError, match="unknown"):
        drive_from_trace(value, "door", 0.5, 0.25)
