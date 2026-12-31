import hashlib

import pytest

from tracecad import cosim, evidence, pintrace
from tracecad.circuits.garage import rmt as garage_rmt
from tracecad.circuits.garage.firmware import (
    FAULT_CASES,
    FAULT_TRIGGER,
    RELAY_PINS,
    TRIGGER_PIN,
)
from tracecad.circuits.garage.model import (
    CHANNEL_GPIO,
    TRACE_SCENARIOS,
    capture_identity,
)
from tracecad.esp32 import tap


def drive_from_trace(value, scenario, command_s, lead_out_s):
    return cosim.drive_from_trace(value, scenario, command_s, lead_out_s,
                                  channels=CHANNEL_GPIO, scenarios=TRACE_SCENARIOS)


def fault_timeline(value, declared, scenario, *, command_s, channels):
    return cosim.fault_timeline(
        value, declared, scenario, command_s=command_s, channels=channels,
        relay_pins=RELAY_PINS, trigger_pin=TRIGGER_PIN,
        schedules={name: f"{FAULT_TRIGGER}:{action}" for name, action in FAULT_CASES},
    )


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


def fault_declaration(value, case="A6-pro", action_ns=1_125_000_000):
    before = sum(event.t_ns < action_ns for event in value.events)
    item = evidence.Intervention(
        id=f"{case}-fault-0-stall", kind="environment",
        description=(f"scheduled schedule=gpio25=H+125000000:stall=pro observed_fault_ns={action_ns}"
                     f" fault_events_before={before} fault_events_inside=0"),
    )
    declared = evidence.StimulusInput(method="emulated-peripheral", sha256=pintrace.digest(value),
                                      interventions=[item])
    checks = [evidence.Check(name=name, status="pass", detail="observed") for name in (
        "runs", "complete", "modelled", "pins", "trace-digest", "fault", "fired", "trigger",
        "trigger-pad-high", "action-observed", "sequence")]
    scenario = evidence.Scenario(id=case, passed=True, checks=checks, pin_trace_sha256=declared.sha256,
                                 runs=3, reproducibility="shape")
    return declared, scenario


def a6_watchdog_trace(*, releases=(25,), pins=(25, 27, 32)):
    pads = [f"P 0 {gpio} Z N {'reset-pad' if gpio in (25, 27, 32) else 'gpio'} c"
            for gpio in range(40)]
    text = "\n".join(["trace-tap 1", *pads, "R 0 f 1 1", "P 1000000000 25 H N sig1 p",
                      "F 1125000000 0 begin", "F 1125000000 0 end", "R 1500000000 7 8 8",
                      *(f"P 1500000000 {gpio} Z N reset-pad c" for gpio in releases), ""])
    return tap.decode(text, pins=list(pins), duration_ns=5_000_000_000,
                      method="emulated-peripheral").trace


def test_fault_timeline_uses_supplied_scenario_schedules():
    value = a6_watchdog_trace()
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="does not name"):
        cosim.fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO,
                             relay_pins=(25, 27, 32), trigger_pin=25, schedules={})


def test_fault_timeline_uses_supplied_trigger_pin():
    value = trace(events=pulse(gpio=27))
    declared, scenario = fault_declaration(value)
    declared.interventions[0].description = declared.interventions[0].description.replace("gpio25", "gpio27")
    timeline = cosim.fault_timeline(
        value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO,
        relay_pins=(25, 27, 32), trigger_pin=27,
        schedules={"A6-pro": "gpio27=H+125000000:stall=pro"},
    )
    assert timeline.trigger_ns == 500_000_000
    assert timeline.action_ns == 625_000_000


def test_a6_watchdog_reset_pad_release_from_real_decoder():
    value = a6_watchdog_trace()
    declared, scenario = fault_declaration(value)
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert timeline.resets[0].cause == "TG1WDT_SYS"
    assert timeline.events[-1].source == "reset-pad"


def test_watchdog_release_accepts_tapped_non_channel_reset_pad_in_order():
    value = a6_watchdog_trace(releases=(26, 25), pins=(25, 26, 27, 32))
    declared, scenario = fault_declaration(value)
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert [(event.gpio, event.source) for event in timeline.events[-2:]] == [
        (26, "reset-pad"), (25, "reset-pad")]


def test_simultaneous_duplicate_resets_reject_ambiguous_order():
    value = a6_watchdog_trace(releases=(26, 25), pins=(25, 26, 27, 32))
    value.resets.append(value.resets[0].model_copy())
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="ordering is ambiguous"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_watchdog_release_rejects_only_non_channel_reset_pad():
    value = a6_watchdog_trace(releases=(26,), pins=(25, 26, 27, 32))
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="ordering is ambiguous"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_watchdog_release_rejects_pad_outside_emulator_reset_mask():
    value = a6_watchdog_trace(releases=(25, 26), pins=(25, 26, 27, 32, 34))
    value.events[-1].gpio = 34
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="ordering is ambiguous"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


@pytest.mark.parametrize(("field", "replacement"), [
    ("source", "gpio"), ("drive", "low"), ("pull", "up"), ("timed_by", "peripheral"),
])
def test_watchdog_release_rejects_unproven_non_channel_event(field, replacement):
    value = a6_watchdog_trace(releases=(25, 26), pins=(25, 26, 27, 32))
    setattr(value.events[-1], field, replacement)
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="ordering is ambiguous"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_renamed_stall_accepts_watchdog_reset_pad_release():
    value = a6_watchdog_trace()
    declared, scenario = fault_declaration(value, case="renamed-stall")
    timeline = cosim.fault_timeline(
        value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO,
        relay_pins=RELAY_PINS, trigger_pin=TRIGGER_PIN,
        schedules={"renamed-stall": "gpio25=H+125000000:stall=pro"},
    )
    assert timeline.resets[0].cause == "TG1WDT_SYS"
    assert timeline.events[-1].source == "reset-pad"


def test_non_stall_refuses_firmware_watchdog_reset_pad_release():
    value = a6_watchdog_trace()
    declared, scenario = fault_declaration(value)
    intervention = declared.interventions[0]
    intervention.id = "A6-pro-fault-0-reset"
    intervention.description = intervention.description.replace("stall=pro", "reset=dig")
    with pytest.raises(ValueError, match="ordering is ambiguous"):
        cosim.fault_timeline(
            value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO,
            relay_pins=RELAY_PINS, trigger_pin=TRIGGER_PIN,
            schedules={"A6-pro": "gpio25=H+125000000:reset=dig"},
        )


@pytest.mark.parametrize("change", [
    "cause", "scope", "origin", "source", "drive", "pull", "timing", "duplicate", "early", "truncated",
])
def test_a6_watchdog_release_rejects_ambiguous_evidence(change):
    value = a6_watchdog_trace()
    reset_event, release = value.resets[0], value.events[-1]
    if change == "cause":
        reset_event.cause = "SW"
    elif change == "scope":
        reset_event.scope = "power-on"
    elif change == "origin":
        reset_event.injected_by = "test"
    elif change == "source":
        release.source = "gpio"
    elif change == "drive":
        release.drive = "low"
    elif change == "pull":
        release.pull = "up"
    elif change == "timing":
        release.timed_by = "peripheral"
    elif change == "duplicate":
        value.events.append(release.model_copy())
    elif change == "early":
        reset_event.t_ns = release.t_ns = 1_100_000_000
    else:
        value.limitations.append("tap truncated at end of run")
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_fault_timeline_keeps_all_edges_states_and_observed_action():
    value = trace(pulse() + pulse(25, 1_400_000_000, 1_600_000_000)
                  + [event(27, 1_100_000_000, "low")])
    declared, scenario = fault_declaration(value, action_ns=1_125_000_007)
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert timeline.start_ns == 500_000_000
    assert timeline.trigger_ns == 500_000_000
    assert timeline.action_ns == 625_000_007
    assert timeline.channels == CHANNEL_GPIO
    assert timeline.action_event_index == 2
    assert timeline.action_events_inside == 0
    assert [(item.t_ns, item.gpio, item.drive) for item in timeline.events] == [
        (500_000_000, 25, "high"), (600_000_000, 27, "low"),
        (750_000_000, 25, "hiz"), (900_000_000, 25, "high"), (1_100_000_000, 25, "hiz")]
    assert timeline.initial["door"].drive == "hiz"
    assert timeline.still_high == []


def test_fault_timeline_identifies_open_end_and_rejects_unknown():
    value = trace([event(25, 1_000_000_000, "high")])
    declared, scenario = fault_declaration(value)
    assert fault_timeline(value, declared, scenario, command_s=0.5,
                                channels=CHANNEL_GPIO).still_high == ["door"]
    bad = trace([event(25, 1_000_000_000, "high"), event(27, 2_000_000_000, "unknown")])
    declared, scenario = fault_declaration(bad)
    with pytest.raises(ValueError, match="unknown"):
        fault_timeline(bad, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_fault_timeline_rejects_missing_metadata_and_failed_checks():
    value = trace(pulse())
    declared, scenario = fault_declaration(value)
    declared.interventions[0].description = "old record"
    with pytest.raises(ValueError, match="metadata"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    declared, scenario = fault_declaration(value)
    next(check for check in scenario.checks if check.name == "complete").status = "unknown"
    with pytest.raises(ValueError, match="complete"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_fault_timeline_preserves_reset_scope_and_event_source():
    value = trace(pulse(), resets=[reset(1_125_000_000, "digital", "test")])
    declared, scenario = fault_declaration(value)
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert timeline.resets[0].scope == "digital"
    assert timeline.resets[0].t_ns == timeline.action_ns
    assert timeline.events[0].source == "test"


def test_fault_timeline_keeps_non_relay_pin_events_and_declarations():
    value = trace(pulse() + [event(26, 1_100_000_000, "low")], pins=[25, 26, 27, 32])
    declared, scenario = fault_declaration(value)
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert timeline.initial_pins["26"].drive == "hiz"
    assert any(item.gpio == 26 for item in timeline.events)
    assert timeline.interventions == declared.interventions


def test_fault_timeline_retains_unknown_on_unmapped_recorded_pin():
    value = trace(pulse(), pins=[25, 26, 27, 32], initial={26: "unknown"})
    declared, scenario = fault_declaration(value)
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert timeline.initial_pins["26"].drive == "unknown"


def test_fault_timeline_retains_last_known_source_at_window_start():
    value = trace([event(27, 100_000_000, "low"), *pulse()])
    declared, scenario = fault_declaration(value)
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert timeline.initial_sources["27"] == "test"
    assert timeline.initial_sources["25"] is None
    assert timeline.initial["light"].drive == "low"


def test_fault_timeline_accepts_unknown_boot_state_resolved_before_window():
    value = trace([event(25, 100_000_000, "low"), *pulse()], initial={25: "unknown"})
    declared, scenario = fault_declaration(value)
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert timeline.initial["door"].drive == "low"


def test_fault_timeline_retains_event_positions_at_observed_action():
    value = trace([*pulse(), event(27, 1_125_000_000, "low"), event(32, 1_125_000_000, "low")])
    declared, scenario = fault_declaration(value)
    declared.interventions[0].description = declared.interventions[0].description.replace(
        "fault_events_inside=0", "fault_events_inside=1")
    timeline = fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)
    assert timeline.action_event_index == 1
    assert timeline.action_events_inside == 1
    assert timeline.events[timeline.action_event_index].gpio == 27
    assert timeline.events[timeline.action_event_index + 1].gpio == 32


def test_fault_timeline_rejects_inconsistent_action_boundary():
    value = trace(pulse())
    declared, scenario = fault_declaration(value)
    declared.interventions[0].description = declared.interventions[0].description.replace(
        "fault_events_before=1", "fault_events_before=99")
    with pytest.raises(ValueError, match="fault mark"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_fault_timeline_rejects_simultaneous_first_gpio_transitions():
    value = trace([event(25, 1_000_000_000, "high"), event(25, 1_000_000_000, "low"),
                   *pulse(25, 1_010_000_000, 1_250_000_000)])
    declared, scenario = fault_declaration(value, action_ns=1_135_000_000)
    with pytest.raises(ValueError, match="ambiguous"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


@pytest.mark.parametrize("scope", ["mask-5", "mask-0"])
def test_fault_timeline_rejects_unknown_reset_scope(scope):
    value = trace(pulse(), resets=[reset(1_125_000_000, scope, "test")])
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="reset"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_fault_timeline_rejects_reset_event_order_ambiguity():
    value = trace([event(25, 1_000_000_000, "high"), event(25, 1_125_000_000, "low")],
                  resets=[reset(1_125_000_000, "digital", "test")])
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="ambiguous"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_fault_timeline_rejects_reset_order_ambiguity_on_other_pins():
    value = trace([*pulse(), event(26, 1_125_000_000, "low")], pins=[25, 26, 27, 32],
                  resets=[reset(1_125_000_000, "digital", "test")])
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="ambiguous"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


@pytest.mark.parametrize("position", ["before", "after", "high", "firmware"])
def test_a7_coincident_reset_rejects_unowned_or_ambiguous_changes(position):
    event_drive = "high" if position == "high" else "hiz"
    value = trace([event(25, 1_000_000_000, "high"), event(25, 1_125_000_000, event_drive)],
                  resets=[reset(1_125_000_000, "digital", "firmware" if position == "firmware" else "test")])
    declared, scenario = fault_declaration(value)
    scenario.id = "A7-dig"
    item = declared.interventions[0]
    item.id = "A7-dig-fault-0-reset"
    before = 2 if position == "before" else 1
    inside = 0 if position in ("before", "after") else 1
    item.description = (f"scheduled schedule=gpio25=H+125000000:reset=dig observed_fault_ns=1125000000"
                        f" fault_events_before={before} fault_events_inside={inside}")
    with pytest.raises(ValueError, match="ambiguous"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_fault_timeline_rejects_unobserved_relay_initial_state():
    value = trace(pulse(), initial={27: "unknown"})
    declared, scenario = fault_declaration(value)
    with pytest.raises(ValueError, match="unknown"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


def test_fault_timeline_rejects_wrong_scenario_trace_binding():
    value = trace(pulse())
    declared, scenario = fault_declaration(value)
    scenario.pin_trace_sha256 = "a" * 64
    with pytest.raises(ValueError, match="scenario"):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=CHANNEL_GPIO)


@pytest.mark.parametrize("change", ["time", "schedule", "duplicate", "missing-gpio", "initial-high"])
def test_fault_timeline_refuses_ambiguous_or_inconsistent_inputs(change):
    value = trace(pulse(), initial={25: "high"} if change == "initial-high" else None)
    declared, scenario = fault_declaration(value, action_ns=1_124_999_999 if change == "time" else 1_125_000_000)
    if change == "schedule":
        declared.interventions[0].description = "schedule=gpio25=H+1:stall=pro observed_fault_ns=1125000000"
    if change == "duplicate":
        declared.interventions.append(declared.interventions[0])
    channels = {"door": 25, "light": 39} if change == "missing-gpio" else CHANNEL_GPIO
    with pytest.raises(ValueError):
        fault_timeline(value, declared, scenario, command_s=0.5, channels=channels)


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
        "kind": "capture", "method": "calculation", "sha256": hashlib.sha256(garage_rmt.CAPTURE.read_bytes()).hexdigest(),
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


@pytest.mark.parametrize("bad", [True, False, "1", None, float("nan"), float("inf"), -1, 61])
@pytest.mark.parametrize("field", ["command_s", "lead_out_s"])
def test_invalid_time_types_and_bounds_are_rejected(bad, field):
    values = {"command_s": 0.5, "lead_out_s": 0.1, field: bad}
    with pytest.raises(ValueError, match=field):
        drive_from_trace(trace(pulse()), "door", **values)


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
    [limitation] = cpu_limitations(drive)
    assert all(token in limitation for token in (scope, "500000000", "window", "do not reset", "pads"))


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
    [limitation] = cpu_limitations(drive)
    assert all(token in limitation for token in ("pro-cpu", "500000000", "app-cpu", "600000000", "window", "do not reset", "pads"))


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
